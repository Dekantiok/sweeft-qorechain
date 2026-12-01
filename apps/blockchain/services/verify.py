"""Public transaction verification — real on-chain checks, no mocks.

Given any Diana transaction hash, decode what it did and verify Sweeft's
post-quantum gates against live chain state:

- buyer ML-DSA-87 authorization (release/refund signature re-verified with
  `qorsdk.pqc_verify` under the buyer's chain-registered key; nonce
  reconstructed around the current one post-settlement)
- carrier signature validity (v2 domain message rebuilt + verified)
- verifier signature + registration status (keyVersion pin, isVerifier)
- escrow settlement state and credit recipients (fee split from events)
"""

from __future__ import annotations

import logging
import re

from eth_abi import abi

from integrations.qorechain.client import get_network

logger = logging.getLogger(__name__)

_ATTEST_CARRIER = ["uint256", "string", "string", "bytes32", "uint64", "uint64", "bytes"]
_ATTEST_VERIFIER = ["uint256", "address", "bytes32", "uint64", "uint64", "bytes"]
_RELEASE = ["uint256", "bytes"]
_RESOLVE = ["uint256", "bool"]
_PURCHASE_WITH_QUOTE = ["uint256", "uint64", "uint256", "uint64", "bytes"]
_PURCHASE = ["uint256", "uint64", "uint256", "bytes32"]


def _w3():
    from web3 import Web3

    network = get_network()
    return Web3(Web3.HTTPProvider(network.evm_rpc_url, request_kwargs={"timeout": 15}))


def _vault(w3):
    import os

    from integrations.qorechain.contracts import artifact_path
    from integrations.qorechain.contracts_base import load_abi, make_contract

    address = os.getenv("SWEEFT_VAULT_ADDRESS", "")
    if not address:
        return None
    return make_contract(w3, address, load_abi(artifact_path("SweeftVault")))


def _marketplace(w3):
    import os

    from integrations.qorechain.contracts import artifact_path
    from integrations.qorechain.contracts_base import load_abi, make_contract

    address = os.getenv("SWEEFT_MARKETPLACE_ADDRESS", "")
    if not address:
        return None
    return make_contract(w3, address, load_abi(artifact_path("SweeftMarketplace")))


def _registry(w3):
    import os

    from integrations.qorechain.contracts import artifact_path
    from integrations.qorechain.contracts_base import load_abi, make_contract

    address = os.getenv("SWEEFT_ORACLE_REGISTRY_ADDRESS", "")
    if not address:
        return None
    return make_contract(w3, address, load_abi(artifact_path("SweeftOracleRegistry")))


def _read_key(w3, address: str) -> tuple[bool, bool, int, bytes]:
    """(registered, proven, algorithmId, pubkey) via the PQC precompile."""
    try:
        target = w3.to_checksum_address(address)
    except Exception:
        from qorsdk.address import bech32_to_hex

        target = "0x" + bech32_to_hex(address).lower().replace("0x", "")
    selector = w3.keccak(text="pqcKeyStatus(address)").hex().replace("0x", "")[:8]
    padded = target.lower().replace("0x", "").rjust(64, "0")
    data = w3.eth.call(
        {
            "to": "0x0000000000000000000000000000000000000a02",
            "data": "0x" + selector + padded,
        }
    )
    registered, algo, pubkey, proven = abi.decode(["bool", "uint8", "bytes", "bool"], data)
    return bool(registered), bool(proven), int(algo), bytes(pubkey)


def _pq_verify(pubkey: bytes, signature: bytes, message: bytes) -> bool:
    from qorsdk import pqc_verify

    try:
        return bool(pqc_verify(pubkey, message, signature))
    except Exception:
        return False


def _selector_of(w3, signature_text: str) -> str:
    # bytes(...).hex() never carries a 0x prefix (HexBytes.hex() does on
    # older hexbytes), so this matches data[2:10] on every web3 version.
    return bytes(w3.keccak(text=signature_text)[:4]).hex().lower()


def _zero_hex(b32: bytes) -> str:
    return "0x" + b32.hex().rjust(64, "0")[2:]


def verify_transaction(tx_hash: str) -> dict:
    w3 = _w3()
    clean = (tx_hash or "").strip()
    bare = clean[2:] if clean.lower().startswith("0x") else clean
    # Native lane first: every wallet action (purchase, confirm, release) is
    # a Cosmos MsgCrossVMCall, invisible to the EVM RPC.
    native = None
    if re.fullmatch(r"[0-9A-Fa-f]{64}", bare or ""):
        try:
            from apps.participants.wallet import _fetch_login_tx

            native = _fetch_login_tx(bare)
        except Exception:
            logger.exception("native lane read failed during verification")
            native = None
    if native is not None:
        try:
            return _verify_native_tx(w3, clean, native)
        except Exception as exc:
            logger.exception("native verification pipeline failed")
            return {
                "error": f"{type(exc).__name__}: {str(exc)[:160]}",
                "tx_hash": clean,
                "lane": "native",
            }
    try:
        tx = w3.eth.get_transaction(tx_hash)
        receipt = w3.eth.get_transaction_receipt(tx_hash)
    except Exception:
        return {"error": "transaction not found on Diana EVM RPC", "tx_hash": tx_hash}

    vault = _vault(w3)
    market = _marketplace(w3)
    raw_input = tx.get("input", "0x") or "0x"
    # web3 returns HexBytes; normalize to 0x-hex string for decoding.
    if isinstance(raw_input, (bytes, bytearray)):
        data = "0x" + bytes(raw_input).hex()
    else:
        data = str(raw_input)
        if not data.startswith("0x"):
            data = "0x" + data
    try:
        to_addr = w3.to_checksum_address(tx["to"]) if tx.get("to") else None
    except Exception:
        to_addr = None
    if to_addr is None or (
        (vault is None or to_addr != vault.address)
        and (market is None or to_addr != market.address)
    ):
        return {
            "error": "not a Sweeft contract transaction",
            "tx_hash": tx_hash,
            "to": tx.get("to"),
        }

    result: dict = {
        "tx_hash": tx_hash,
        "from": tx.get("from"),
        "to": tx.get("to"),
        "block": receipt["blockNumber"],
        "status": int(receipt["status"]),
        "gas_used": int(receipt["gasUsed"]),
        "kind": "unknown Sweeft call",
        "checks": {},
        "events": _decode_events(vault, receipt),
        "settlement": None,
    }

    if market is not None and to_addr == market.address:
        result["events"] = _decode_events(vault, receipt) + _decode_events(
            market,
            receipt,
            names=(
                "ListingCreated",
                "ListingPurchased",
                "ListingCancelled",
                "ListingPriceUpdated",
            ),
        )
        return _verify_marketplace_tx(w3, market, result, data)
    return _verify_vault_tx(w3, vault, result, data, data[2:10].lower())


_CROSSVM_TYPE = "/qorechain.crossvm.v1.MsgCrossVMCall"
_BANK_SEND_TYPE = "/cosmos.bank.v1beta1.MsgSend"


def _evm_hex_from_sender(sender: str) -> str:
    """Map a bech32 account to its EVM hex (same account hash)."""
    try:
        from qorsdk.address import bech32_to_hex

        return "0x" + bech32_to_hex(sender).lower().replace("0x", "")
    except Exception:
        return sender


def _verify_native_tx(w3, tx_hash: str, native: dict) -> dict:
    """Decode a Cosmos-lane tx and run the same PQ-gate checks as the EVM lane.

    The cross-VM payload is the exact EVM calldata, so the vault/marketplace
    decoders below apply unchanged; only reads (eth_call) touch the EVM RPC.
    """
    import base64

    response = native.get("tx_response") or {}
    body = (native.get("tx") or {}).get("body") or {}
    try:
        code = int(response.get("code"))
    except (TypeError, ValueError):
        code = None
    messages = body.get("messages") or []
    if not isinstance(messages, list):
        messages = []

    result: dict = {
        "tx_hash": tx_hash,
        "lane": "native",
        "block": response.get("height"),
        "status": 1 if code == 0 else 0,
        "memo": body.get("memo") or "",
        "message_count": len(messages),
        "kind": "native transaction",
        "checks": {},
        "events": [],
        "settlement": None,
    }

    crossvm = [
        m
        for m in messages
        if isinstance(m, dict) and m.get("@type") == _CROSSVM_TYPE
    ]
    if not crossvm:
        sends = [
            m
            for m in messages
            if isinstance(m, dict) and m.get("@type") == _BANK_SEND_TYPE
        ]
        if sends:
            first = sends[0]
            result.update(
                {
                    "kind": "native bank send",
                    "from": first.get("from_address"),
                    "to": first.get("to_address"),
                    "settlement": {"amount": first.get("amount")},
                }
            )
            return result
        kinds = sorted(
            {str(m.get("@type", "")).split(".")[-1] for m in messages if isinstance(m, dict)}
        )
        result["kind"] = "native " + (kinds[0] if kinds else "transaction")
        senders = sorted(
            {str(m.get("sender") or "") for m in messages if isinstance(m, dict) and m.get("sender")}
        )
        if senders:
            result["from"] = senders[0]
        return result

    msg = crossvm[0]
    sender_hex = _evm_hex_from_sender(str(msg.get("sender") or ""))
    target = str(msg.get("target_contract") or "")
    try:
        data = "0x" + base64.b64decode(msg.get("payload") or "").hex()
    except Exception:
        data = "0x"
    try:
        to_addr = w3.to_checksum_address(target) if target else None
    except Exception:
        to_addr = None
    result.update({"from": sender_hex, "to": to_addr or target})
    if len(crossvm) > 1:
        result["kind"] = f"native batch ({len(crossvm)} calls, showing the first)"

    vault = _vault(w3)
    market = _marketplace(w3)
    if market is not None and to_addr is not None and to_addr == market.address:
        return _verify_marketplace_tx(w3, market, result, data)
    if vault is not None and to_addr is not None and to_addr == vault.address:
        return _verify_vault_tx(w3, vault, result, data, data[2:10])
    result["kind"] = "other native contract call"
    return result


def _verify_vault_tx(w3, vault, result: dict, data: str, selector: str) -> dict:
    if vault is None:
        return result
    kind, args = _decode_call(w3, vault, data, selector)
    result["kind"] = kind
    if args is None:
        return result
    escrow_id = int(args[0]) if kind != "create_escrow" else None
    result["escrow_id"] = escrow_id

    try:
        state = vault.functions.getEscrow(escrow_id).call()
        result["settlement"] = {
            "escrow_status": int(state[5]),
            "buyer": state[0],
            "seller": state[1],
        }
        if kind in ("release", "refund"):
            result["checks"].update(_verify_buyer_authorization(w3, vault, args, kind == "refund"))
            buyer = state[0]
            seller = state[1]
            result["settlement"]["recipients"] = {
                "seller": seller,
                "seller_credit_wei": _credit(w3, vault, seller),
                "buyer_credit_wei": _credit(w3, vault, buyer),
            }
        elif kind == "attest_carrier":
            result["checks"].update(_verify_carrier_authorization(w3, vault, args))
        elif kind == "attest_verifier":
            result["checks"].update(_verify_verifier_authorization(w3, vault, args))
        elif kind == "confirm_receipt":
            # Escrow struct: 7=fulfilledConfirmed.
            result["checks"]["receipt_confirmed_on_chain"] = bool(state[7])
        elif kind == "mark_delivered":
            # Escrow struct: 6=delivered.
            result["checks"]["delivered_on_chain"] = bool(state[6])
    except Exception as exc:
        logger.exception("verification pipeline failed")
        result["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"

    return result


def _decode_market_call(w3, data: str):
    """Decode a marketplace call; returns (kind, decoded args or None)."""
    try:
        raw = bytes.fromhex(data[10:])
        selector = data[2:10].lower()
    except Exception:
        return "undecodable", None
    candidates = [
        ("purchase_with_quote", _PURCHASE_WITH_QUOTE, _selector_of(w3, "purchaseWithQuote(uint256,uint64,uint256,uint64,bytes)")),
        ("purchase", _PURCHASE, _selector_of(w3, "purchase(uint256,uint64,uint256,bytes32)")),
        ("purchase_from_deposit", _PURCHASE, _selector_of(w3, "purchaseFromDeposit(uint256,uint64,uint256,bytes32)")),
        ("purchase_with_quote_from_deposit", _PURCHASE_WITH_QUOTE, _selector_of(w3, "purchaseWithQuoteFromDeposit(uint256,uint64,uint256,uint64,bytes)")),
        ("bind_deposit", [], _selector_of(w3, "bindDeposit()")),
    ]
    for name, types, sig in candidates:
        if sig == selector:
            try:
                return name, abi.decode(types, raw)
            except Exception:
                return name, None
    # Non-settlement marketplace calls still contribute kind + selector info.
    simple = {
        "create_listing": "createListing(uint256,uint64,string,bytes32)",
        "purchase": "purchase(uint256,uint64,uint256,bytes32)",
        "cancel_listing": "cancelListing(uint256)",
        "update_price": "updatePrice(uint256,uint256)",
    }
    for name, sig_text in simple.items():
        if _selector_of(w3, sig_text) == selector:
            return name, ()
    return "other Marketplace call", None


def _verify_marketplace_tx(w3, market, result: dict, data: str) -> dict:
    """Decode + verify a SweeftMarketplace transaction.

    For ``purchaseWithQuote`` this re-verifies the seller's ML-DSA-87 quote
    end-to-end the same way Vault releases are re-verified: read the Citon
    listing state, rebuild ``buildQuoteMessage``, and check the presented
    signature against the seller's chain-registered PQC key (`pqcKeyStatus`
    → PQC verify in Python).
    """
    kind, args = _decode_market_call(w3, data)
    result["kind"] = kind
    if args is None:
        return result
    if kind in (
        "purchase",
        "purchase_from_deposit",
        "purchase_with_quote_from_deposit",
    ):
        # Plain/deposit purchase: no PQ quote to re-check, but the listing
        # terms it settled at are worth showing (price + sold state).
        listing_id = int(args[0])
        result["listing_id"] = listing_id
        try:
            state = market.functions.getListing(listing_id).call()
            result["settlement"] = {
                "listing_status": int(state[3]),
                "seller": state[0],
                "agreed_price_wei": int(args[2]),
            }
            result["checks"]["listing_sold_on_chain"] = int(state[3]) == 2
        except Exception as exc:
            logger.exception("marketplace verification pipeline failed")
            result["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        return result
    if kind != "purchase_with_quote":
        return result
    listing_id = int(args[0])
    result["listing_id"] = listing_id
    try:
        state = market.functions.getListing(listing_id).call()
        seller = state[0]
        result["settlement"] = {
            "listing_status": int(state[3]),
            "seller": seller,
            "quote_price_wei": int(args[2]),
            "expires_at": int(args[3]),
            "buyer_tx_from": result.get("from"),
        }
        result["checks"].update(_verify_quote_authorization(w3, market, args, result.get("from")))
    except Exception as exc:
        logger.exception("marketplace verification pipeline failed")
        result["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    return result


def _verify_quote_authorization(w3, market, args, buyer_tx_from: str | None) -> dict:
    """Re-check the seller ML-DSA-87 quote for a purchaseWithQuote call."""
    listing_id, _deadline, price_wei, expires_at, signature = args
    signature = bytes(signature)
    listing_id = int(listing_id)
    price_wei = int(price_wei)
    expires_at = int(expires_at)

    state = market.functions.getListing(listing_id).call()
    seller = state[0]
    registered, proven, _algo, pubkey = _read_key(w3, seller)

    authorized = False
    used_nonce = None
    if seller and buyer_tx_from:
        buyer = w3.to_checksum_address(buyer_tx_from)
        nonce_now = int(market.functions.quoteNonce(listing_id, buyer).call())
        for attempt in (nonce_now - 1, nonce_now, nonce_now + 1):
            if attempt < 0:
                continue
            try:
                message = market.functions.buildQuoteMessage(
                    listing_id, buyer, price_wei, expires_at, attempt
                ).call()
            except Exception:
                continue
            if _pq_verify(pubkey, signature, message):
                authorized = True
                used_nonce = attempt
                break

    return {
        "seller_ml_dsa_registered": bool(registered and proven),
        "seller_ml_dsa_quote_signature": authorized,
        "signature_nonce": used_nonce,
        "signature_present": len(signature) >= 4000,
    }


def _decode_call(w3, vault, data, selector):
    """Decode the vault call; returns (kind, decoded args or None)."""
    try:
        raw = bytes.fromhex(data[10:])
    except Exception:
        return "undecodable", None
    candidates = [
        ("release", _RELEASE, _selector_of(w3, "release(uint256,bytes)")),
        ("refund", _RELEASE, _selector_of(w3, "refundAfterDeadline(uint256,bytes)")),
        ("attest_carrier", _ATTEST_CARRIER, _selector_of(w3, "attestCarrierEvidence(uint256,string,string,bytes32,uint64,uint64,bytes)")),
        ("attest_verifier", _ATTEST_VERIFIER, _selector_of(w3, "attestEvidence(uint256,address,bytes32,uint64,uint64,bytes)")),
        ("resolve_dispute", _RESOLVE, _selector_of(w3, "resolveDispute(uint256,bool)")),
        ("confirm_receipt", ["uint256"], _selector_of(w3, "confirmReceipt(uint256)")),
        ("mark_delivered", ["uint256"], _selector_of(w3, "markDelivered(uint256)")),
        ("fund_escrow", ["uint256"], _selector_of(w3, "fundEscrow(uint256)")),
    ]
    for name, types, sig in candidates:
        if sig == selector:
            try:
                return name, abi.decode(types, raw)
            except Exception:
                return name, None
    return "other Vault call", None


def _credit(w3, vault, who: str) -> int:
    try:
        return int(vault.functions.credits(w3.to_checksum_address(who)).call())
    except Exception:
        return -1


def _verify_buyer_authorization(w3, vault, args, is_refund: bool) -> dict:
    from integrations.qorechain.messages import release_message, refund_message

    escrow_id, signature = args[0], bytes(args[1])
    state = vault.functions.getEscrow(escrow_id).call()
    buyer, seller, amount = state[0], state[1], int(state[2])
    recipient = buyer if is_refund else seller
    nonce_now = int(vault.functions.escrowNonce(escrow_id).call())
    registered, proven, _algo, pubkey = _read_key(w3, buyer)

    authorized = False
    used_nonce = None
    for attempt in (nonce_now - 1, nonce_now, nonce_now + 1):
        if attempt < 0:
            continue
        message = (
            refund_message(vault.address, escrow_id, buyer, recipient, amount, attempt)
            if is_refund
            else release_message(vault.address, escrow_id, buyer, recipient, amount, attempt)
        )
        payload = f"qorechain-msg-v1|qorechain-diana|{message}".encode()
        if _pq_verify(pubkey, signature, payload):
            authorized = True
            used_nonce = attempt
            break

    return {
        "buyer_ml_dsa_registered": bool(registered and proven),
        "buyer_ml_dsa_signature": authorized,
        "signature_nonce": used_nonce,
        "signature_present": len(signature) >= 4000,
    }


def _verify_carrier_authorization(w3, vault, args) -> dict:
    escrow_id, tracking, status, evidence_hash, issued_at, expires_at, signature = args
    signature = bytes(signature)
    evidence_hash = bytes(evidence_hash)
    state = vault.functions.getEscrow(escrow_id).call()
    # Escrow struct: 11=logisticsPartner, 19=carrierStatus, 22=carrierDelivered
    partner = state[11] if len(state) > 11 else None
    is_carrier = False
    try:
        is_carrier = bool(vault.functions.isCarrier(w3.to_checksum_address(partner)).call()) if partner else False
    except Exception:
        pass
    registered, proven, _algo, pubkey = _read_key(w3, partner or "0x0000000000000000000000000000000000000000")
    try:
        nonce_now = int(vault.functions.carrierNonce(w3.to_checksum_address(partner), escrow_id).call()) if partner else 0
    except Exception:
        nonce_now = 0

    authorized = False
    used_nonce = None
    if partner:
        for attempt in (nonce_now - 1, nonce_now, nonce_now + 1):
            if attempt < 0:
                continue
            try:
                message = vault.functions.buildCarrierMessage(
                    w3.to_checksum_address(partner),
                    escrow_id,
                    tracking,
                    status,
                    evidence_hash,
                    issued_at,
                    expires_at,
                    attempt,
                ).call()
            except Exception:
                continue
            if _pq_verify(pubkey, signature, message):
                authorized = True
                used_nonce = attempt
                break

    checks = {
        "carrier_registered_proven": bool(registered and proven),
        "carrier_signature": authorized,
        "carrier_is_registered_carrier": is_carrier,
        "carrier_nonce": used_nonce,
        "carrier_status_on_chain": str(state[19]) if len(state) > 19 else None,
        "carrier_delivered_on_chain": bool(state[22]) if len(state) > 22 else False,
    }
    return checks


def _verify_verifier_authorization(w3, vault, args) -> dict:
    escrow_id, verifier, evidence_hash, issued_at, expires_at, signature = args
    signature = bytes(signature)
    evidence_hash = bytes(evidence_hash)
    registry = _registry(w3)
    registered, proven, algo, pubkey = _read_key(w3, verifier)
    try:
        nonce_now = int(vault.functions.verifierNonce(w3.to_checksum_address(verifier), escrow_id).call())
    except Exception:
        nonce_now = 0

    # Pinned key version from the registry is authoritative (not the
    # precompile algo id, though they coincide at 1=ML-DSA-87).
    pinned_version = algo
    verifier_active = None
    if registry is not None:
        try:
            verifier_active = bool(registry.functions.isVerifier(w3.to_checksum_address(verifier)).call())
            pinned_version = int(registry.functions.keyVersion(w3.to_checksum_address(verifier)).call())
        except Exception:
            pass

    authorized = False
    used_nonce = None
    for attempt in (nonce_now - 1, nonce_now, nonce_now + 1):
        if attempt < 0:
            continue
        try:
            message = vault.functions.buildVerifierMessage(
                w3.to_checksum_address(verifier),
                pinned_version,
                escrow_id,
                evidence_hash,
                issued_at,
                expires_at,
                attempt,
            ).call()
        except Exception:
            continue
        if _pq_verify(pubkey, signature, message):
            authorized = True
            used_nonce = attempt
            break

    checks = {
        "verifier_registered": bool(registered and proven),
        "verifier_signature": authorized,
        "verifier_active": verifier_active,
        "verifier_key_version_pinned": pinned_version,
        "verifier_nonce": used_nonce,
    }
    return checks


def _decode_events(vault, receipt, names=None) -> list:
    events = []
    logs = receipt.get("logs", []) or []
    for name in names or ("FundsReleased", "FeeCollected", "DisputeResolved", "CarrierAttested", "EvidenceAttested"):
        try:
            kind = getattr(vault.events, name, None)
            if kind is None:
                continue
            for raw_log in logs:
                try:
                    log = kind().process_log(raw_log)
                except Exception:
                    continue
                args = dict(log["args"])
                entry = {"type": name}
                for key in ("escrowId", "seller", "buyer", "amount", "nonce", "treasuryShare", "disputeShare"):
                    if key in args:
                        entry[key] = str(args[key])
                events.append(entry)
        except Exception:
            pass
    return events
