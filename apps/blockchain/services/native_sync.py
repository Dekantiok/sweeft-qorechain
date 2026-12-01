"""Native-lane (MsgCrossVMCall) ingestion for the indexer.

QoreChain executes a ``MsgCrossVMCall`` against the EVM contracts, but the
execution emits *no* EVM logs: the Cosmos tx result carries only the EVM
function's return data (``MsgCrossVMCallResponse.data``) - verified on Diana
v10, where a ``createListing`` via the native lane updates EVM state yet
leaves the EVM blocks empty (no ``ListingCreated`` log retrievable via
``eth_getLogs``). EVM log entries therefore cannot be replayed for native
transactions.

Instead, this module *synthesizes* the equivalent projection events from
immutable on-chain inputs: the call's calldata (function + args), the
cross-VM response's return data, the call's ``funds`` (msg.value in uqor),
and the tx sender (mapped to its EVM address, which is also the EVM
``msg.sender``). Functions also read post-call state via ``eth_call`` (e.g. a
purchase's seller/price, an escrow's buyer/amount, a dispute's panel/timings,
a proposal's voting deadline) where the event carries data absent from
calldata+return. One native call may synthesize several events (e.g.
``openDispute`` also raises the Vault dispute; ``release`` also collects
fees, pays logistics and accrues credits) - each gets a distinct
``log_index``. The synthesized events use the same handler interface as the
projection handlers in :mod:`apps.blockchain.services.projections` and are
deduplicated by ``ProcessedEvent(tx_hash, log_index)``.

Discovery: tx event search (``/cosmos/tx/v1beta1/txs``) is unavailable on
Diana (returns ``query cannot be empty`` for every filter), so blocks are
scanned via ``/cosmos/base/tendermint/v1beta1/blocks/{height}``; a tx's
hash is ``sha256(tx_bytes)`` and the committed tx is fetched from
``/cosmos/tx/v1beta1/txs/{hash}``, mirroring the task spec.

This module is the *only* ingestion path: the former EVM ``eth_getLogs``
sync has been removed entirely (native txs emit no EVM logs, so it could
never observe them).
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path

from django.db import transaction

from apps.blockchain.models import IndexerCursor, ProcessedEvent
from apps.blockchain.services.projections import HANDLERS, _contract
from integrations.qorechain.contracts import ADDRESS_ENV, contract_address

logger = logging.getLogger(__name__)

# Cursor name for the native-lane scan (last processed Cosmos block height).
NATIVE_CURSOR = "NativeCalls"

# Blocks to stay behind the Cosmos tip before scanning.
HEAD_LAG_BLOCKS = 8

# Every indexed contract is covered natively (see indexer.EVENTS).
NATIVE_CONTRACTS = [
    "SweeftMarketplace",
    "SweeftVault",
    "SweeftOracleRegistry",
    "SweeftDAO2",
    "SweeftDAO",
    "SweeftDisputeBoard",
]
CROSSVM_MSG_TYPE = "/qorechain.crossvm.v1.MsgCrossVMCall"

_ABI_DIR = Path(__file__).resolve().parent.parent.parent.parent / "integrations" / "qorechain" / "abi"

_WEI_PER_UQOR = 10**12
_ZERO = "0x" + "0" * 40


@dataclass(frozen=True)
class NativeEvent:
    """A synthesized projection event (same interface the handlers expect)."""

    contract: str  # contract name, e.g. "SweeftMarketplace"
    event: str  # event name, e.g. "ListingCreated"
    args: dict
    block_number: int
    tx_hash: str
    log_index: int

    @property
    def key(self) -> str:
        return f"{self.tx_hash}:{self.log_index}"


# ---------------------------------------------------------------------------
# ABI helpers
# ---------------------------------------------------------------------------


def _load_abi(contract_name: str) -> list:
    payload = json.loads((_ABI_DIR / f"{contract_name}.json").read_text())
    return payload["abi"] if isinstance(payload, dict) else payload


def _canonical(param_type: str) -> str:
    return param_type + "256" if param_type in ("uint", "int") else param_type


def _selector_index(abi: list) -> dict:
    """Map 4-byte selector -> function ABI entry (canonical signature)."""
    from eth_utils import keccak

    index = {}
    for entry in abi:
        if entry.get("type") != "function":
            continue
        types = [_canonical(i["type"]) for i in entry.get("inputs", [])]
        signature = f"{entry['name']}({','.join(types)})"
        index[keccak(text=signature)[:4]] = entry
    return index


def _decode_call(calldata: bytes, selectors: dict):
    """Return (function entry, {arg_name: value}) for calldata."""
    from eth_abi import abi as eth_abi

    entry = selectors.get(calldata[:4])
    if entry is None:
        return None, {}
    types = [_canonical(i["type"]) for i in entry.get("inputs", [])]
    values = eth_abi.decode(types, calldata[4:])
    names = [i["name"] for i in entry.get("inputs", [])]
    return entry, dict(zip(names, values))


def _decode_return(entry: dict, data: bytes) -> tuple:
    if not data:
        return ()
    outputs = [_canonical(o["type"]) for o in entry.get("outputs", [])]
    if not outputs:
        return ()
    from eth_abi import abi as eth_abi

    return eth_abi.decode(outputs, data)


def _evm_sender(bech32_sender: str) -> str:
    """Map a native (bech32) sender to its EVM address (same account hash)."""
    from qorsdk.address import bech32_to_hex

    return bech32_to_hex(bech32_sender)


def _value_wei(msg: dict) -> int:
    """msg.value in wei, recovered from the MsgCrossVMCall ``funds`` (uqor)."""
    total = 0
    for coin in msg.get("funds") or []:
        if isinstance(coin, dict) and coin.get("denom", "uqor") == "uqor":
            try:
                total += int(coin.get("amount", 0)) * _WEI_PER_UQOR
            except (TypeError, ValueError):
                continue
    # Defensive: some encodings may carry a plain value field.
    if total == 0 and msg.get("value"):
        try:
            total = int(msg["value"])
        except (TypeError, ValueError):
            pass
    return total


# ---------------------------------------------------------------------------
# Shared read-back helpers
# ---------------------------------------------------------------------------
# Event tuples are (contract_name, event_name, args), ordered as the EVM
# execution would have emitted them. Handlers consume only documented keys;
# secondary fee/credit events mirror SweeftVault._settleRelease/_credit*.


def _vault_escrow(escrow_id: int):
    return _contract("SweeftVault").functions.getEscrow(int(escrow_id)).call()


def _fee_for(escrow) -> int:
    """Vault._feeForAmount(amount - logisticsAmount, feeBpsSnapshot)."""
    goods = int(escrow[2]) - int(escrow[12])
    bps = int(escrow[17])
    return (goods * bps) // 10_000 if bps else 0


def _settlement_events(escrow_id: int, escrow=None) -> list:
    """CreditsAccrued / FeeCollected / LogisticsPaid from _settleRelease.

    Field positions follow SweeftVault.Escrow: buyer 0, seller 1, amount 2,
    logisticsPartner 11, logisticsAmount 12, feeBpsSnapshot 17,
    treasurySnapshot 18, carrierDelivered 22. Those fields are immutable
    after escrow creation, so post-call read-back equals EVM-time values.
    """
    if escrow is None:
        escrow = _vault_escrow(escrow_id)
    buyer, seller = escrow[0], escrow[1]
    amount = int(escrow[2])
    partner, logistics_amount = escrow[11], int(escrow[12])
    treasury_snapshot = escrow[18]
    carrier_delivered = bool(escrow[22])
    goods = amount - logistics_amount
    fee = _fee_for(escrow)
    events: list = []

    # _creditCarrier
    if logistics_amount and partner and partner.lower() != _ZERO:
        if carrier_delivered:
            events.append(("SweeftVault", "CreditsAccrued", {"account": partner, "amount": logistics_amount}))
            events.append(
                ("SweeftVault", "LogisticsPaid", {"escrowId": int(escrow_id), "partner": partner, "amount": logistics_amount})
            )
        else:
            events.append(("SweeftVault", "CreditsAccrued", {"account": buyer, "amount": logistics_amount}))
            # LogisticsHeld is not an indexed event - no handler exists.

    # _creditFees
    if fee:
        treasury_share = (fee * 7000) // 10_000
        dispute_share = fee - treasury_share
        try:
            board = _contract("SweeftVault").functions.disputeBoard().call()
        except Exception:
            board = contract_address("SweeftDisputeBoard") or _ZERO
        if not board or board.lower() == _ZERO:
            treasury_share, dispute_share = fee, 0
        if treasury_share:
            events.append(("SweeftVault", "CreditsAccrued", {"account": treasury_snapshot, "amount": treasury_share}))
        if dispute_share:
            events.append(("SweeftVault", "CreditsAccrued", {"account": board, "amount": dispute_share}))
        events.append(
            (
                "SweeftVault",
                "FeeCollected",
                {"escrowId": int(escrow_id), "treasuryShare": treasury_share, "disputeShare": dispute_share},
            )
        )

    # _credit(seller, goods - fee)
    seller_amount = goods - fee
    if seller_amount:
        events.append(("SweeftVault", "CreditsAccrued", {"account": seller, "amount": seller_amount}))
    return events


def _vault_resolve_events(escrow_id: int, release_to_seller: bool, escrow=None) -> list:
    """Vault.resolveDispute's secondary events + DisputeResolved itself."""
    if escrow is None:
        escrow = _vault_escrow(escrow_id)
    if release_to_seller:
        fee = _fee_for(escrow)
        return _settlement_events(escrow_id, escrow) + [
            ("SweeftVault", "DisputeResolved", {"escrowId": int(escrow_id), "releaseToSeller": True, "fee": fee})
        ]
    return [
        ("SweeftVault", "CreditsAccrued", {"account": escrow[0], "amount": int(escrow[2])}),
        ("SweeftVault", "DisputeResolved", {"escrowId": int(escrow_id), "releaseToSeller": False, "fee": 0}),
    ]


def _board_dispute(dispute_id: int):
    """getDispute: escrowId 0, raiser 1, openedAt 2, joinEndsAt 3, votingEndsAt 4,
    unlockAt 5, state 6, panelSelected 7, releaseToSeller 8, votesForRelease 9,
    votesForRefund 10, memberCount 11, bond 12, rewardPerVoter 13, members 14."""
    return _contract("SweeftDisputeBoard").functions.getDispute(int(dispute_id)).call()


def _board_appeal(dispute_id: int):
    """appealInfo: appealSelected 0, release 1, votesForRelease 2, votesForRefund 3,
    appealMemberCount 4, appealBond 5, appealRewardPerVoter 6, appealVotingEndsAt 7,
    appealMembers 8."""
    return _contract("SweeftDisputeBoard").functions.appealInfo(int(dispute_id)).call()


def _slashed_events(dispute_id: int, members, count: int, round_: int) -> list:
    """Slashed for drawn members who never voted (record-only handler).

    The exact slash amount is not recoverable post-hoc (stake already
    reduced); the handler consumes only ``account``, so amount is 0 -
    same convention as the pre-existing CreditsWithdrawn synthesis.
    """
    board = _contract("SweeftDisputeBoard")
    out = []
    for member in list(members)[: int(count)]:
        if not member or member.lower() == _ZERO:
            continue
        try:
            voted = board.functions.hasVoted(int(dispute_id), member).call()
        except Exception:
            voted = True
        if not voted:
            out.append(("SweeftDisputeBoard", "Slashed", {"account": member, "amount": 0, "round": round_}))
    return out


# ---------------------------------------------------------------------------
# Event synthesis: (contract, function) -> event builder
#
# Each builder receives (call_args, return_values, evm_sender, value_wei,
# contract_name) and returns a list of (contract, event_name, event_args) in
# EVM emission order. Functions whose events are not indexed (no handler)
# are omitted from _BUILDERS.
# ---------------------------------------------------------------------------


def _listing_created(call_args, ret, sender, value, _contract_name):
    return [
        (
            "SweeftMarketplace",
            "ListingCreated",
            {
                "listingId": int(ret[0]),
                "seller": sender,
                "price": int(call_args["price"]),
                "quantity": int(call_args["quantity"]),
                "metadataHash": call_args["metadataHash"],
            },
        )
    ]


def _listing_cancelled(call_args, ret, sender, value, _contract_name):
    return [("SweeftMarketplace", "ListingCancelled", {"listingId": int(call_args["listingId"])})]


def _listing_price_updated(call_args, ret, sender, value, _contract_name):
    return [
        (
            "SweeftMarketplace",
            "ListingPriceUpdated",
            {"listingId": int(call_args["listingId"]), "price": int(call_args["price"])},
        )
    ]


def _listing_purchased(call_args, ret, sender, value, _contract_name):
    """Synthesize a marketplace purchase, including the escrow it created.

    Every marketplace purchase path (payable or deposit-funded) calls
    ``vault.createEscrowWithLogistics`` *inside* the marketplace call. Native
    ``MsgCrossVMCall`` execution emits no EVM logs, so the native lane sees
    only the outer marketplace call: without synthesizing the vault's
    ``EscrowCreated``/``EscrowFunded`` here, the buyer has an Order but no
    Escrow row and cannot open the page to confirm receipt or release.
    """
    listing_id = int(call_args["listingId"])
    listing = _contract("SweeftMarketplace").functions.getListing(listing_id).call()
    if not ret:
        # No return data means the call reverted; nothing to project.
        return []
    escrow_id = int(ret[0])

    # Read the escrow back for the authoritative parties/amount/deadline.
    # The native unit (uqor) value is 0 on the deposit path, so msg.value is
    # not a usable amount there; fall back to the call's own price fields.
    try:
        escrow = _vault_escrow(escrow_id)
        buyer, seller = escrow[0], escrow[1]
        amount, deadline = int(escrow[2]), int(escrow[3])
    except Exception:
        logger.exception("could not read escrow %s after purchase", escrow_id)
        buyer, seller = sender, listing[0]
        amount = int(value) or int(call_args.get("quotePrice") or listing[1])
        deadline = int(call_args["deliveryDeadline"])

    # ListingPurchased first so its handler creates the Order with the
    # listing attached; EscrowCreated then links that same Order.
    return [
        (
            "SweeftMarketplace",
            "ListingPurchased",
            {
                "listingId": listing_id,
                "escrowId": escrow_id,
                "buyer": buyer,
                "seller": seller,
                "price": amount,
            },
        ),
        (
            "SweeftVault",
            "EscrowCreated",
            {
                "escrowId": escrow_id,
                "buyer": buyer,
                "seller": seller,
                "amount": amount,
                "deliveryDeadline": deadline,
            },
        ),
        (
            "SweeftVault",
            "EscrowFunded",
            {"escrowId": escrow_id, "buyer": buyer, "amount": amount},
        ),
    ]


def _escrow_created(call_args, ret, sender, value, _contract_name):
    events = [
        (
            "SweeftVault",
            "EscrowCreated",
            {
                "escrowId": int(ret[0]),
                "buyer": call_args["buyer"],
                "seller": call_args["seller"],
                "amount": int(call_args["amount"]),
                "deliveryDeadline": int(call_args["deliveryDeadline"]),
            },
        )
    ]
    # createEscrow{value: amount} also emits EscrowFunded in the same call.
    amount = int(call_args["amount"])
    if value and value == amount:
        events.append(
            ("SweeftVault", "EscrowFunded", {"escrowId": int(ret[0]), "buyer": call_args["buyer"], "amount": amount})
        )
    return events


def _escrow_funded(call_args, ret, sender, value, _contract_name):
    escrow = _vault_escrow(int(call_args["escrowId"]))
    return [
        ("SweeftVault", "EscrowFunded", {"escrowId": int(call_args["escrowId"]), "buyer": escrow[0], "amount": int(escrow[2])})
    ]


def _marked_delivered(call_args, ret, sender, value, _contract_name):
    escrow = _vault_escrow(int(call_args["escrowId"]))
    return [("SweeftVault", "MarkedDelivered", {"escrowId": int(call_args["escrowId"]), "seller": escrow[1]})]


def _receipt_confirmed(call_args, ret, sender, value, _contract_name):
    escrow = _vault_escrow(int(call_args["escrowId"]))
    return [("SweeftVault", "ReceiptConfirmed", {"escrowId": int(call_args["escrowId"]), "buyer": escrow[0]})]


def _evidence_attested(call_args, ret, sender, value, _contract_name):
    return [
        (
            "SweeftVault",
            "EvidenceAttested",
            {"escrowId": int(call_args["escrowId"]), "verifier": call_args["verifier"], "evidenceHash": call_args["evidenceHash"]},
        )
    ]


def _funds_released(call_args, ret, sender, value, _contract_name):
    # The event's nonce is the one just consumed; escrowNonce read-back after
    # the call returns the next unused nonce, so pass back - 1 (the handler
    # stores arg + 1, i.e. the next unused nonce).
    escrow = _vault_escrow(int(call_args["escrowId"]))
    nonce = int(_contract("SweeftVault").functions.escrowNonce(int(call_args["escrowId"])).call()) - 1
    events = [
        (
            "SweeftVault",
            "FundsReleased",
            {"escrowId": int(call_args["escrowId"]), "seller": escrow[1], "amount": int(escrow[2]), "nonce": nonce},
        )
    ]
    return events + _settlement_events(int(call_args["escrowId"]), escrow)


def _escrow_refunded(call_args, ret, sender, value, _contract_name):
    escrow = _vault_escrow(int(call_args["escrowId"]))
    nonce = int(_contract("SweeftVault").functions.escrowNonce(int(call_args["escrowId"])).call()) - 1
    return [
        (
            "SweeftVault",
            "EscrowRefunded",
            {"escrowId": int(call_args["escrowId"]), "buyer": escrow[0], "amount": int(escrow[2]), "nonce": nonce},
        ),
        ("SweeftVault", "CreditsAccrued", {"account": escrow[0], "amount": int(escrow[2])}),
    ]


def _dispute_raised(call_args, ret, sender, value, _contract_name):
    return [("SweeftVault", "DisputeRaised", {"escrowId": int(call_args["escrowId"]), "raisedBy": sender})]


def _dispute_resolved(call_args, ret, sender, value, _contract_name):
    release = bool(call_args["releaseToSeller"])
    return _vault_resolve_events(int(call_args["escrowId"]), release)


def _carrier_attested(call_args, ret, sender, value, _contract_name):
    return [
        (
            "SweeftVault",
            "CarrierAttested",
            {
                "escrowId": int(call_args["escrowId"]),
                "carrier": sender,
                "payloadHash": call_args["evidenceHash"],
                "status": call_args["status"],
                "trackingNumber": call_args["trackingNumber"],
            },
        )
    ]


def _carrier_registered(call_args, ret, sender, value, _contract_name):
    return [
        ("SweeftVault", "CarrierRegistered", {"carrier": call_args["carrier"], "providerId": call_args["providerId"]})
    ]


def _carrier_removed(call_args, ret, sender, value, _contract_name):
    return [("SweeftVault", "CarrierRemoved", {"carrier": call_args["carrier"]})]


def _credits_withdrawn(call_args, ret, sender, value, _contract_name):
    # Amount is not observable after withdrawal (credits read back as spent);
    # the handler is a record-only noop, so 0 is safe.
    return [("SweeftVault", "CreditsWithdrawn", {"account": sender, "amount": 0})]


# --- SweeftDisputeBoard ----------------------------------------------------


def _board_staked(call_args, ret, sender, value, _contract_name):
    board = _contract("SweeftDisputeBoard")
    total = int(board.functions.stakeOf(sender).call())
    amount = int(value) if value else 0
    return [("SweeftDisputeBoard", "Staked", {"account": sender, "amount": amount, "total": total})]


def _board_withdraw_stake(call_args, ret, sender, value, _contract_name):
    # Handler zeroes the profile regardless of amount; post-call stake is 0.
    return [("SweeftDisputeBoard", "StakeWithdrawn", {"account": sender, "amount": 0})]


def _board_open_dispute(call_args, ret, sender, value, _contract_name):
    dispute_id = int(ret[0])
    dispute = _board_dispute(dispute_id)
    escrow_id = int(dispute[0])
    board_addr = contract_address("SweeftDisputeBoard") or sender
    return [
        # Board internally calls vault.raiseDispute first.
        ("SweeftVault", "DisputeRaised", {"escrowId": escrow_id, "raisedBy": board_addr}),
        (
            "SweeftDisputeBoard",
            "DisputeOpened",
            {
                "disputeId": dispute_id,
                "escrowId": escrow_id,
                "raiser": dispute[1],
                "joinEndsAt": int(dispute[3]),
                "votingEndsAt": int(dispute[4]),
                "bond": int(dispute[12]) if int(dispute[12]) else int(value),
            },
        ),
    ]


def _board_checkpoint_seed(call_args, ret, sender, value, _contract_name):
    return [
        (
            "SweeftDisputeBoard",
            "SeedCheckpointed",
            {"disputeId": int(call_args["disputeId"]), "round": 1, "seed": ret[0] if ret else b"\x00" * 32},
        )
    ]


def _board_checkpoint_appeal_seed(call_args, ret, sender, value, _contract_name):
    return [
        (
            "SweeftDisputeBoard",
            "SeedCheckpointed",
            {"disputeId": int(call_args["disputeId"]), "round": 2, "seed": ret[0] if ret else b"\x00" * 32},
        )
    ]


def _board_select_panel(call_args, ret, sender, value, _contract_name):
    dispute_id = int(call_args["disputeId"])
    dispute = _board_dispute(dispute_id)
    # An opportunistic SeedCheckpointed may also fire inside selectPanel;
    # there is no view for drawSeed, so it cannot be faithfully
    # reconstructed and - being a record-only handler - is skipped.
    return [
        (
            "SweeftDisputeBoard",
            "PanelSelected",
            {"disputeId": dispute_id, "members": list(dispute[14]), "count": int(dispute[11])},
        )
    ]


def _board_cast_vote(call_args, ret, sender, value, _contract_name):
    dispute_id = int(call_args["disputeId"])
    events = [
        (
            "SweeftDisputeBoard",
            "ResolverVoted",
            {"disputeId": dispute_id, "resolver": sender, "releaseToSeller": bool(call_args["releaseToSeller"])},
        )
    ]
    dispute = _board_dispute(dispute_id)
    # State 2 == Resolved: this vote reached the 2-of-3 majority.
    if int(dispute[6]) == 2:
        events += _slashed_events(dispute_id, dispute[14], int(dispute[11]), 1)
        events.append(
            (
                "SweeftDisputeBoard",
                "DisputeDecisionRecorded",
                {"disputeId": dispute_id, "releaseToSeller": bool(dispute[8]), "finalizeAfter": int(dispute[5])},
            )
        )
    return events


def _board_resolve_expired(call_args, ret, sender, value, _contract_name):
    dispute_id = int(call_args["disputeId"])
    dispute = _board_dispute(dispute_id)
    events = _slashed_events(dispute_id, dispute[14], int(dispute[11]), 1)
    events.append(
        (
            "SweeftDisputeBoard",
            "DisputeDecisionRecorded",
            {"disputeId": dispute_id, "releaseToSeller": bool(dispute[8]), "finalizeAfter": int(dispute[5])},
        )
    )
    return events


def _board_finalize(call_args, ret, sender, value, _contract_name):
    dispute_id = int(call_args["disputeId"])
    dispute = _board_dispute(dispute_id)
    escrow_id, release = int(dispute[0]), bool(dispute[8])
    # Board internally settles via vault.resolveDispute.
    return _vault_resolve_events(escrow_id, release) + [
        ("SweeftDisputeBoard", "DisputeSettled", {"disputeId": dispute_id, "escrowId": escrow_id, "releaseToSeller": release})
    ]


def _board_appeal(call_args, ret, sender, value, _contract_name):
    dispute_id = int(call_args["disputeId"])
    dispute = _board_dispute(dispute_id)
    appeal = _board_appeal(dispute_id)
    return [
        (
            "SweeftDisputeBoard",
            "AppealOpened",
            {
                "disputeId": dispute_id,
                "escrowId": int(dispute[0]),
                "appellant": sender,
                "votingEndsAt": int(appeal[7]),
                "bond": int(appeal[5]) if int(appeal[5]) else int(value),
            },
        )
    ]


def _board_draw_appeal_panel(call_args, ret, sender, value, _contract_name):
    dispute_id = int(call_args["disputeId"])
    appeal = _board_appeal(dispute_id)
    return [
        (
            "SweeftDisputeBoard",
            "AppealPanelSelected",
            {"disputeId": dispute_id, "members": list(appeal[8]), "count": int(appeal[4])},
        )
    ]


def _board_finalize_appeal_events(dispute_id: int, dispute, appeal) -> list:
    """AppealResolved + DisputeSettled (+ Vault settlement) for a Final dispute."""
    escrow_id, release = int(dispute[0]), bool(dispute[8])
    # The original first decision is overwritten on-chain at finalize, so
    # `overturned` (handler-ignored) is recovered from the projected row
    # written by DisputeDecisionRecorded, falling back to False.
    overturned = False
    try:
        from apps.governance.models import Dispute

        row = Dispute.objects.filter(on_chain_id=int(dispute_id)).first()
        if row is not None and row.release_to_seller is not None:
            overturned = bool(row.release_to_seller) != release
    except Exception:
        overturned = False
    events = _slashed_events(dispute_id, appeal[8], int(appeal[4]), 2)
    events += _vault_resolve_events(escrow_id, release)
    events.append(
        ("SweeftDisputeBoard", "AppealResolved", {"disputeId": dispute_id, "releaseToSeller": release, "overturned": overturned})
    )
    events.append(
        ("SweeftDisputeBoard", "DisputeSettled", {"disputeId": dispute_id, "escrowId": escrow_id, "releaseToSeller": release})
    )
    return events


def _board_cast_appeal_vote(call_args, ret, sender, value, _contract_name):
    dispute_id = int(call_args["disputeId"])
    events = [
        (
            "SweeftDisputeBoard",
            "AppealResolverVoted",
            {"disputeId": dispute_id, "resolver": sender, "releaseToSeller": bool(call_args["releaseToSeller"])},
        )
    ]
    dispute = _board_dispute(dispute_id)
    # State 4 == Final: this vote reached the 3-of-5 majority.
    if int(dispute[6]) == 4:
        appeal = _board_appeal(dispute_id)
        events += _board_finalize_appeal_events(dispute_id, dispute, appeal)
    return events


def _board_resolve_appeal_expired(call_args, ret, sender, value, _contract_name):
    dispute_id = int(call_args["disputeId"])
    dispute = _board_dispute(dispute_id)
    appeal = _board_appeal(dispute_id)
    return _board_finalize_appeal_events(dispute_id, dispute, appeal)


def _board_claim_reward(call_args, ret, sender, value, _contract_name):
    dispute_id = int(call_args["disputeId"])
    board = _contract("SweeftDisputeBoard")
    try:
        amount = int(board.functions.resolverReward(dispute_id, sender).call())
    except Exception:
        amount = 0
    try:
        round_ = int(board.functions.memberRound(dispute_id, sender).call())
    except Exception:
        round_ = 1
    return [
        ("SweeftDisputeBoard", "RewardClaimed", {"disputeId": dispute_id, "resolver": sender, "amount": amount, "round": round_})
    ]


# --- SweeftOracleRegistry --------------------------------------------------


def _oracle_add_verifier(call_args, ret, sender, value, _contract_name):
    return [("SweeftOracleRegistry", "VerifierAdded", {"verifier": call_args["verifier"]})]


def _oracle_remove_verifier(call_args, ret, sender, value, _contract_name):
    return [("SweeftOracleRegistry", "VerifierRemoved", {"verifier": call_args["verifier"]})]


# --- SweeftDAO2 ------------------------------------------------------------
# getProposal: proposer 0, target 1, callData 2, descriptionHash 3, title 4,
# createdAt 5, votingEndsAt 6, executeAfter 7, forVotes 8, againstVotes 9,
# abstainVotes 10, state 11 (None 0, Open 1, Executed 2, Rejected 3,
# Cancelled 4, Expired 5, Failed 6, Vetoed 7).


def _dao2_propose(call_args, ret, sender, value, _contract_name):
    proposal_id = int(ret[0])
    proposal = _contract("SweeftDAO2").functions.getProposal(proposal_id).call()
    target, call_data = proposal[1], proposal[2]
    critical = False
    try:
        if call_data and len(call_data) >= 4:
            critical = bool(
                _contract("SweeftDAO2").functions.criticalCalls(target, bytes(call_data[:4])).call()
            )
    except Exception:
        critical = False
    return [
        (
            "SweeftDAO2",
            "ProposalCreated",
            {
                "proposalId": proposal_id,
                "proposer": sender,
                "target": target,
                "title": proposal[4],
                "votingEndsAt": int(proposal[6]),
                "executeAfter": int(proposal[7]),
                "critical": critical,
                "callData": call_data,
            },
        )
    ]


def _dao2_cast_vote(call_args, ret, sender, value, _contract_name):
    return [
        (
            "SweeftDAO2",
            "VoteCast",
            {"proposalId": int(call_args["proposalId"]), "voter": sender, "choice": int(call_args["choice"])},
        )
    ]


def _dao2_execute(call_args, ret, sender, value, _contract_name):
    proposal_id = int(call_args["proposalId"])
    proposal = _contract("SweeftDAO2").functions.getProposal(proposal_id).call()
    state = int(proposal[11])
    result = ret[0] if ret else b""
    if state == 3:
        return [("SweeftDAO2", "ProposalRejected", {"proposalId": proposal_id})]
    if state == 6:
        return [("SweeftDAO2", "ProposalFailed", {"proposalId": proposal_id, "reason": result})]
    return [("SweeftDAO2", "ProposalExecuted", {"proposalId": proposal_id, "result": result})]


def _dao2_veto(call_args, ret, sender, value, _contract_name):
    return [("SweeftDAO2", "ProposalVetoed", {"proposalId": int(call_args["proposalId"]), "guardian": sender})]


def _dao2_cancel(call_args, ret, sender, value, _contract_name):
    return [("SweeftDAO2", "ProposalCancelled", {"proposalId": int(call_args["proposalId"])})]


def _dao2_expire(call_args, ret, sender, value, _contract_name):
    return [("SweeftDAO2", "ProposalExpired", {"proposalId": int(call_args["proposalId"])})]


# --- SweeftDAO (legacy) ----------------------------------------------------
# getProposal: proposer 0, target 1, callData 2, descriptionHash 3, title 4,
# createdAt 5, votingEndsAt 6, forVotes 7, againstVotes 8, state 9.


def _dao_propose(call_args, ret, sender, value, _contract_name):
    proposal_id = int(ret[0])
    proposal = _contract("SweeftDAO").functions.getProposal(proposal_id).call()
    return [
        (
            "SweeftDAO",
            "ProposalCreated",
            {
                "proposalId": proposal_id,
                "proposer": sender,
                "title": proposal[4],
                "votingEndsAt": int(proposal[6]),
                "target": proposal[1],
                "callData": proposal[2],
            },
        )
    ]


def _dao_cast_vote(call_args, ret, sender, value, _contract_name):
    return [
        (
            "SweeftDAO",
            "VoteCast",
            {"proposalId": int(call_args["proposalId"]), "voter": sender, "choice": int(call_args["choice"])},
        )
    ]


def _dao_execute(call_args, ret, sender, value, _contract_name):
    proposal_id = int(call_args["proposalId"])
    proposal = _contract("SweeftDAO").functions.getProposal(proposal_id).call()
    result = ret[0] if ret else b""
    if int(proposal[9]) == 3:
        return [("SweeftDAO", "ProposalRejected", {"proposalId": proposal_id})]
    return [("SweeftDAO", "ProposalExecuted", {"proposalId": proposal_id, "result": result})]


_BUILDERS = {
    ("SweeftMarketplace", "createListing"): _listing_created,
    ("SweeftMarketplace", "createListingWithLogistics"): _listing_created,
    ("SweeftMarketplace", "cancelListing"): _listing_cancelled,
    ("SweeftMarketplace", "updatePrice"): _listing_price_updated,
    ("SweeftMarketplace", "purchase"): _listing_purchased,
    ("SweeftMarketplace", "purchaseWithQuote"): _listing_purchased,
    # v11 deposit-funded twins: the vault escrow is created inside the
    # marketplace call, so the builder synthesizes it from getEscrow.
    ("SweeftMarketplace", "purchaseFromDeposit"): _listing_purchased,
    ("SweeftMarketplace", "purchaseWithQuoteFromDeposit"): _listing_purchased,
    ("SweeftVault", "createEscrow"): _escrow_created,
    ("SweeftVault", "createEscrowWithLogistics"): _escrow_created,
    ("SweeftVault", "fundEscrow"): _escrow_funded,
    ("SweeftVault", "markDelivered"): _marked_delivered,
    ("SweeftVault", "confirmReceipt"): _receipt_confirmed,
    ("SweeftVault", "attestEvidence"): _evidence_attested,
    ("SweeftVault", "release"): _funds_released,
    ("SweeftVault", "refundAfterDeadline"): _escrow_refunded,
    ("SweeftVault", "raiseDispute"): _dispute_raised,
    ("SweeftVault", "resolveDispute"): _dispute_resolved,
    ("SweeftVault", "attestCarrierEvidence"): _carrier_attested,
    ("SweeftVault", "registerCarrier"): _carrier_registered,
    ("SweeftVault", "removeCarrier"): _carrier_removed,
    ("SweeftVault", "withdrawCredits"): _credits_withdrawn,
    ("SweeftDisputeBoard", "stake"): _board_staked,
    ("SweeftDisputeBoard", "withdrawStake"): _board_withdraw_stake,
    ("SweeftDisputeBoard", "openDispute"): _board_open_dispute,
    ("SweeftDisputeBoard", "checkpointSeed"): _board_checkpoint_seed,
    ("SweeftDisputeBoard", "checkpointAppealSeed"): _board_checkpoint_appeal_seed,
    ("SweeftDisputeBoard", "selectPanel"): _board_select_panel,
    ("SweeftDisputeBoard", "castVote"): _board_cast_vote,
    ("SweeftDisputeBoard", "resolveExpired"): _board_resolve_expired,
    ("SweeftDisputeBoard", "finalize"): _board_finalize,
    ("SweeftDisputeBoard", "appeal"): _board_appeal,
    ("SweeftDisputeBoard", "drawAppealPanel"): _board_draw_appeal_panel,
    ("SweeftDisputeBoard", "castAppealVote"): _board_cast_appeal_vote,
    ("SweeftDisputeBoard", "resolveAppealExpired"): _board_resolve_appeal_expired,
    ("SweeftDisputeBoard", "claimReward"): _board_claim_reward,
    ("SweeftOracleRegistry", "addVerifier"): _oracle_add_verifier,
    ("SweeftOracleRegistry", "removeVerifier"): _oracle_remove_verifier,
    ("SweeftDAO2", "propose"): _dao2_propose,
    ("SweeftDAO2", "castVote"): _dao2_cast_vote,
    ("SweeftDAO2", "execute"): _dao2_execute,
    ("SweeftDAO2", "veto"): _dao2_veto,
    ("SweeftDAO2", "cancel"): _dao2_cancel,
    ("SweeftDAO2", "expireProposal"): _dao2_expire,
    ("SweeftDAO", "propose"): _dao_propose,
    ("SweeftDAO", "castVote"): _dao_cast_vote,
    ("SweeftDAO", "execute"): _dao_execute,
}


# ---------------------------------------------------------------------------
# Cosmos REST discovery
# ---------------------------------------------------------------------------


def _rest_client():
    from qorsdk.rest import RestClient

    from integrations.qorechain.native_relayer import REST_URL

    return RestClient(REST_URL)


def _latest_height(rest) -> int:
    return int(rest.get("/cosmos/base/node/v1beta1/status")["height"])


def _block_tx_hashes(rest, height: int) -> list[str]:
    """Tx hashes (uppercase hex) committed at ``height`` (empty if none)."""
    block = rest.get(f"/cosmos/base/tendermint/v1beta1/blocks/{height}").get("block", {})
    txs = (block.get("data") or {}).get("txs") or []
    return [hashlib.sha256(base64.b64decode(t)).hexdigest().upper() for t in txs]


def _crossvm_messages(tx: dict) -> list[dict]:
    """MsgCrossVMCall messages in a committed tx that target indexed contracts.

    Each returned message keeps ``crossvm_index``: its position among *all*
    MsgCrossVMCall messages, including calls to unindexed contracts. Responses
    are returned one per CrossVM call in message order, so this index is what
    lets ``_events_for_tx`` pair a filtered message with its own response.
    """
    targets = {contract_address(name).lower(): name for name in NATIVE_CONTRACTS if contract_address(name)}
    out = []
    crossvm_index = 0
    for msg in (tx.get("body") or {}).get("messages") or []:
        if msg.get("@type") != CROSSVM_MSG_TYPE:
            continue
        name = targets.get(str(msg.get("target_contract", "")).lower())
        if name:
            out.append({**msg, "contract_name": name, "crossvm_index": crossvm_index})
        crossvm_index += 1
    return out


def _events_for_tx(rest, tx_hash: str, height: int, selectors: dict) -> list[NativeEvent]:
    """Fetch one committed tx and synthesize projection events for it."""
    from qorsdk import decode_cross_vm_responses, get_tx

    response = get_tx(rest, tx_hash)
    tx = response.get("tx", {}) if isinstance(response, dict) else {}
    messages = _crossvm_messages(tx)
    if not messages:
        return []
    results = decode_cross_vm_responses(response)
    events: list[NativeEvent] = []
    log_index = 0
    for msg in messages:
        response_index = msg["crossvm_index"]
        if response_index >= len(results):
            logger.warning(
                "native tx %s: no cross-VM response for message %s (got %s responses)",
                tx_hash,
                response_index,
                len(results),
            )
            continue
        result = results[response_index]
        if not result.executed:
            continue
        contract_name = msg["contract_name"]
        calldata = base64.b64decode(msg.get("payload", ""))
        entry, call_args = _decode_call(calldata, selectors[contract_name])
        if entry is None:
            continue
        builder = _BUILDERS.get((contract_name, entry["name"]))
        if builder is None:
            continue
        ret = _decode_return(entry, result.data)
        synthesized = builder(call_args, ret, _evm_sender(msg["sender"]), _value_wei(msg), contract_name)
        for ev_contract, ev_name, ev_args in synthesized:
            events.append(
                NativeEvent(
                    contract=ev_contract,
                    event=ev_name,
                    args=ev_args,
                    block_number=height,
                    tx_hash=tx_hash,
                    log_index=log_index,
                )
            )
            log_index += 1
    return events


# ---------------------------------------------------------------------------
# Sync entry point
# ---------------------------------------------------------------------------


def sync_native_calls(max_blocks: int | None = None) -> int:
    """Process new native-lane (MsgCrossVMCall) events into projections.

    Scans Cosmos blocks after the ``NativeCalls`` cursor, synthesizes
    projection events per cross-VM call, and invokes the same handlers as the
    projection layer. Returns the number of events handled. The cursor never
    advances past a failed event's block, so failures retry on the next run.

    Note: a fresh cursor starts at the tip (no 50k-block backfill - each
    block is one REST call). Backfill by setting
    ``IndexerCursor(contract_name="NativeCalls", last_processed_block=N)``.
    """
    addresses = {contract_address(name): name for name in NATIVE_CONTRACTS if contract_address(name)}
    if not addresses:
        logger.warning("Sweeft contracts not deployed - skipping native sync")
        return 0

    selectors = {name: _selector_index(_load_abi(name)) for name in addresses.values()}
    rest = _rest_client()
    try:
        latest = max(0, _latest_height(rest) - HEAD_LAG_BLOCKS)
        cursor, _ = IndexerCursor.objects.get_or_create(contract_name=NATIVE_CURSOR)
        if cursor.last_processed_block == 0:
            cursor.last_processed_block = latest
            cursor.save(update_fields=["last_processed_block", "updated_at"])

        start = cursor.last_processed_block + 1
        if start > latest:
            return 0
        if max_blocks:
            latest = min(latest, start + max_blocks - 1)

        handled = 0
        first_failed_block: int | None = None
        for height in range(start, latest + 1):
            for tx_hash in _block_tx_hashes(rest, height):
                try:
                    tx_events = _events_for_tx(rest, tx_hash, height, selectors)
                except Exception:
                    logger.exception("native synthesis failed for tx %s at block %s", tx_hash, height)
                    if first_failed_block is None or height < first_failed_block:
                        first_failed_block = height
                    continue
                for event in tx_events:
                    handler = HANDLERS.get((event.contract, event.event))
                    try:
                        # Atomic record+project: a handler failure rolls back
                        # the record for retry.
                        with transaction.atomic():
                            _, created = ProcessedEvent.objects.get_or_create(
                                tx_hash=event.tx_hash,
                                log_index=event.log_index,
                                defaults={
                                    "contract_name": event.contract,
                                    "event_name": event.event,
                                    "block_number": event.block_number,
                                    "payload": {k: str(v) for k, v in event.args.items()},
                                },
                            )
                            if not created:
                                continue
                            if handler:
                                handler(event)
                        handled += 1
                    except Exception:
                        logger.exception("native handler failed for %s.%s (%s)", event.contract, event.event, event.key)
                        if first_failed_block is None or event.block_number < first_failed_block:
                            first_failed_block = event.block_number
            if first_failed_block is not None and first_failed_block < height:
                break

        cursor.last_processed_block = (
            first_failed_block - 1 if first_failed_block is not None else latest
        )
        cursor.save(update_fields=["last_processed_block", "updated_at"])
        return handled
    finally:
        rest.close()
