"""Native-lane (MsgCrossVMCall) ingestion for the indexer.

QoreChain executes a ``MsgCrossVMCall`` against the EVM contracts, but the
execution emits *no* EVM logs: the Cosmos tx result carries only the EVM
function's return data (``MsgCrossVMCallResponse.data``) — verified on Diana
v10, where a ``createListing`` via the native lane updates EVM state yet
leaves the EVM blocks empty (no ``ListingCreated`` log retrievable via
``eth_getLogs``). EVM log entries therefore cannot be replayed for native
transactions.

Instead, this module *synthesizes* the equivalent projection events from
immutable on-chain inputs: the call's calldata (function + args), the
cross-VM response's return data, and the tx sender (mapped to its EVM
address, which is also the EVM ``msg.sender``). A small set of functions
also read post-call state via ``eth_call`` (e.g. a purchase's seller/price,
an escrow's buyer/amount) where the event carries data absent from
calldata+return. The synthesized events use the same handler interface as
:func:`apps.blockchain.services.indexer.sync_contract` and are deduplicated
by ``ProcessedEvent(tx_hash, log_index)``, so the native lane and the EVM
sync never double-process (they use disjoint tx hashes by construction; the
constraint additionally guards re-runs of this sync).

Discovery: tx event search (``/cosmos/tx/v1beta1/txs``) is unavailable on
Diana (returns ``query cannot be empty`` for every filter), so blocks are
scanned via ``/cosmos/base/tendermint/v1beta1/blocks/{height}``; a tx's
hash is ``sha256(tx_bytes)`` and the committed tx is fetched from
``/cosmos/tx/v1beta1/txs/{hash}``, mirroring the task spec.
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

# Only these contracts' native calls are indexed (Marketplace + Vault).
NATIVE_CONTRACTS = ["SweeftMarketplace", "SweeftVault"]

CROSSVM_MSG_TYPE = "/qorechain.crossvm.v1.MsgCrossVMCall"

_ABI_DIR = Path(__file__).resolve().parent.parent.parent.parent / "integrations" / "qorechain" / "abi"


@dataclass(frozen=True)
class NativeEvent:
    """A synthesized projection event with the same interface as ChainEvent."""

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


# ---------------------------------------------------------------------------
# Event synthesis: (contract, function) -> event builder
#
# Each builder receives (call_args, return_values, evm_sender) and returns
# (event_name, event_args) or None to skip. Only functions whose events are
# fully reconstructible from calldata + return data (+ eth_call read-back
# where noted) are listed; everything else is ignored (see module docstring
# and ``SUPPORTED`` limits in the report).
# ---------------------------------------------------------------------------


def _listing_created(call_args, ret, sender):
    return "ListingCreated", {
        "listingId": int(ret[0]),
        "seller": sender,
        "price": int(call_args["price"]),
        "quantity": int(call_args["quantity"]),
        "metadataHash": call_args["metadataHash"],
    }


def _listing_cancelled(call_args, ret, sender):
    return "ListingCancelled", {"listingId": int(call_args["listingId"])}


def _listing_price_updated(call_args, ret, sender):
    return "ListingPriceUpdated", {
        "listingId": int(call_args["listingId"]),
        "price": int(call_args["price"]),
    }


def _listing_purchased(call_args, ret, sender):
    # seller/price are not in calldata; read them back from listing state.
    listing = _contract("SweeftMarketplace").functions.getListing(int(call_args["listingId"])).call()
    return "ListingPurchased", {
        "listingId": int(call_args["listingId"]),
        "escrowId": int(ret[0]),
        "buyer": sender,
        "seller": listing[0],
        "price": int(listing[1]),
    }


def _escrow_created(call_args, ret, sender):
    return "EscrowCreated", {
        "escrowId": int(ret[0]),
        "buyer": call_args["buyer"],
        "seller": call_args["seller"],
        "amount": int(call_args["amount"]),
        "deliveryDeadline": int(call_args["deliveryDeadline"]),
    }


def _escrow_funded(call_args, ret, sender):
    vault = _contract("SweeftVault")
    escrow = vault.functions.getEscrow(int(call_args["escrowId"])).call()
    return "EscrowFunded", {
        "escrowId": int(call_args["escrowId"]),
        "buyer": escrow[0],
        "amount": int(escrow[2]),
    }


def _marked_delivered(call_args, ret, sender):
    vault = _contract("SweeftVault")
    escrow = vault.functions.getEscrow(int(call_args["escrowId"])).call()
    return "MarkedDelivered", {"escrowId": int(call_args["escrowId"]), "seller": escrow[1]}


def _receipt_confirmed(call_args, ret, sender):
    vault = _contract("SweeftVault")
    escrow = vault.functions.getEscrow(int(call_args["escrowId"])).call()
    return "ReceiptConfirmed", {"escrowId": int(call_args["escrowId"]), "buyer": escrow[0]}


def _evidence_attested(call_args, ret, sender):
    return "EvidenceAttested", {
        "escrowId": int(call_args["escrowId"]),
        "verifier": call_args["verifier"],
        "evidenceHash": call_args["evidenceHash"],
    }


def _funds_released(call_args, ret, sender):
    # The event's nonce is the one just consumed; escrowNonce read-back after
    # the call returns the next unused nonce, so pass back - 1 (the handler
    # stores arg + 1, i.e. the next unused nonce).
    vault = _contract("SweeftVault")
    escrow = vault.functions.getEscrow(int(call_args["escrowId"])).call()
    nonce = int(vault.functions.escrowNonce(int(call_args["escrowId"])).call()) - 1
    return "FundsReleased", {
        "escrowId": int(call_args["escrowId"]),
        "seller": escrow[1],
        "amount": int(escrow[2]),
        "nonce": nonce,
    }


def _escrow_refunded(call_args, ret, sender):
    vault = _contract("SweeftVault")
    escrow = vault.functions.getEscrow(int(call_args["escrowId"])).call()
    nonce = int(vault.functions.escrowNonce(int(call_args["escrowId"])).call()) - 1
    return "EscrowRefunded", {
        "escrowId": int(call_args["escrowId"]),
        "buyer": escrow[0],
        "amount": int(escrow[2]),
        "nonce": nonce,
    }


def _dispute_raised(call_args, ret, sender):
    return "DisputeRaised", {"escrowId": int(call_args["escrowId"]), "raisedBy": sender}


def _dispute_resolved(call_args, ret, sender):
    # fee is not derivable from calldata; the handler does not consume it.
    return "DisputeResolved", {
        "escrowId": int(call_args["escrowId"]),
        "releaseToSeller": bool(call_args["releaseToSeller"]),
        "fee": 0,
    }


def _carrier_attested(call_args, ret, sender):
    return "CarrierAttested", {
        "escrowId": int(call_args["escrowId"]),
        "carrier": sender,
        "payloadHash": call_args["evidenceHash"],
        "status": call_args["status"],
        "trackingNumber": call_args["trackingNumber"],
    }


def _carrier_registered(call_args, ret, sender):
    return "CarrierRegistered", {
        "carrier": call_args["carrier"],
        "providerId": call_args["providerId"],
    }


def _carrier_removed(call_args, ret, sender):
    return "CarrierRemoved", {"carrier": call_args["carrier"]}


def _credits_withdrawn(call_args, ret, sender):
    # Amount is not observable after withdrawal (credits read back as spent);
    # the handler is a record-only noop, so 0 is safe.
    return "CreditsWithdrawn", {"account": sender, "amount": 0}


_BUILDERS = {
    ("SweeftMarketplace", "createListing"): _listing_created,
    ("SweeftMarketplace", "createListingWithLogistics"): _listing_created,
    ("SweeftMarketplace", "cancelListing"): _listing_cancelled,
    ("SweeftMarketplace", "updatePrice"): _listing_price_updated,
    ("SweeftMarketplace", "purchase"): _listing_purchased,
    ("SweeftMarketplace", "purchaseWithQuote"): _listing_purchased,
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
    """MsgCrossVMCall messages in a committed tx that target indexed contracts."""
    targets = {contract_address(name).lower(): name for name in NATIVE_CONTRACTS if contract_address(name)}
    out = []
    for msg in (tx.get("body") or {}).get("messages") or []:
        if msg.get("@type") != CROSSVM_MSG_TYPE:
            continue
        name = targets.get(str(msg.get("target_contract", "")).lower())
        if name:
            out.append({**msg, "contract_name": name})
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
    for index, (msg, result) in enumerate(zip(messages, results)):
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
        event_name, args = builder(call_args, ret, _evm_sender(msg["sender"]))
        events.append(
            NativeEvent(
                contract=contract_name,
                event=event_name,
                args=args,
                block_number=height,
                tx_hash=tx_hash,
                log_index=index,
            )
        )
    return events


# ---------------------------------------------------------------------------
# Sync entry point
# ---------------------------------------------------------------------------


def sync_native_calls(max_blocks: int | None = None) -> int:
    """Process new native-lane (MsgCrossVMCall) events into projections.

    Scans Cosmos blocks after the ``NativeCalls`` cursor, synthesizes
    projection events per cross-VM call, and invokes the same handlers as
    the EVM sync. Returns the number of events handled. The cursor never
    advances past a failed event's block, so failures retry on the next run.

    Note: a fresh cursor starts at the tip (no 50k-block backfill — each
    block is one REST call). Backfill by setting
    ``IndexerCursor(contract_name="NativeCalls", last_processed_block=N)``.
    """
    addresses = {contract_address(name): name for name in NATIVE_CONTRACTS if contract_address(name)}
    if not addresses:
        logger.warning("Sweeft contracts not deployed — skipping native sync")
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
                for event in _events_for_tx(rest, tx_hash, height, selectors):
                    handler = HANDLERS.get((event.contract, event.event))
                    try:
                        # Same atomic record+project pattern as sync_contract:
                        # a handler failure rolls back the record for retry.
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
