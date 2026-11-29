#!/usr/bin/env python3
"""Re-verify every recorded Sweeft transaction against Diana (no writes).

Reads every release_tx / create_tx / fund_tx (plus refund_tx) from Escrow rows
and every created_tx from Listing rows, plus hardcoded known tx hashes from
docs (focus on tx hashes, not Stage 7/8 PDF report IDs), and calls
verify_transaction() from apps/blockchain/services/verify.py for each EVM hash.

Prints PASS/FAIL per section and a summary line "N passed, M failed".
Exit code is non-zero on any failure. No writes (read-only RPC + DB reads).

Usage: .venv/bin/python tools/reverify.py
"""

from __future__ import annotations

import os
import re
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

# Django setup (read-only DB access for Escrow/Listing hashes).
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
os.environ.setdefault("DJANGO_SECRET_KEY", "reverify-local")
import django  # noqa: E402

django.setup()

RPC = os.getenv("QORECHAIN_EVM_RPC_URL", "https://evm-testnet.qore.host")
REST = os.getenv("QORECHAIN_REST_URL", "https://api-testnet.qore.host")

# v9 stack (live since 27 Nov 2026), from docs/deployments.md — kept for the
# bytecode section (backward compat with the drill page's "reverify" claim).
CONTRACTS = {
    "SweeftOracleRegistry": "0x35720a83daaa400ae404b20b3769d9afc56253fc",
    "SweeftVault": "0x21b8a243bf96340ebe5b78b296004f1bf76862ce",
    "SweeftMarketplace": "0x1d60eb9325a9c3da7b95f21171a2187b1480fb55",
    "SweeftDisputeBoard": "0x7f7c0f74f86dcc49e8373d2c140dfa5213b08001",
    "SweeftDAO2": "0x428370F58AbF859672EB4516ce81cF58EcDAC91A",
}

# v9 end-to-end releases (full hashes in docs/deployments.md)
V9_RELEASE_TXS = [
    "0xd24afb1680f59de25bc22a0385bbd32d98f57d5838be35863f7e7dd6149118a8",
    "0x0320db17d37d8f446e2d4a9ecc47c7fb885a011b8e42b2732ed95d2ec38f3617",
]

# v10 discounted quote settlement (listing #2: 0.06 -> 0.05 QOR, nonce 0).
# Full hash from DB escrow #0 create_tx (docs only carry the prefix 0xb1ddf102…).
QUOTE_TX = "0xb1ddf102d2bc65061ecfb231ce5fa3e1a023608c0c7b05c0b302a28a3aa6345b"

# Keeper attack log + deployments.md attack sims: REFUSED (status 0) on purpose.
ATTACK_TXS = {
    "0x531f3ba7561f669e0480f7124cebbe5a41425a998282e48d4618eb8cd92d0a66",
    "0xafde26a0345a35f26a9d231b289682a0069ead63465efd900f22b04394956361",
    "0x10e2fb73ea43e311bb7ed67391a2a5bb7fbee7a6380788ac0c9e695526a16825",
}


def _norm(value: str | None) -> str | None:
    if not value:
        return None
    v = value.strip()
    if not v:
        return None
    return v if v.startswith("0x") else f"0x{v}"


def _is_evm_hash(value: str | None) -> bool:
    return bool(value and re.fullmatch(r"0x[0-9a-fA-F]{64}", value))


def db_hashes() -> dict[str, list[str]]:
    """Every release/create/fund (+refund) tx from Escrow + created_tx from Listing."""
    from apps.escrow.models import Escrow
    from apps.marketplace.models import Listing

    sections: dict[str, list[str]] = {
        "Escrow release_tx": [],
        "Escrow create_tx": [],
        "Escrow fund_tx": [],
        "Escrow refund_tx": [],
        "Listing created_tx": [],
    }
    for row in Escrow.objects.values_list("release_tx", "create_tx", "fund_tx", "refund_tx"):
        for key, value in zip(
            ("Escrow release_tx", "Escrow create_tx", "Escrow fund_tx", "Escrow refund_tx"),
            row,
        ):
            normed = _norm(value)
            if _is_evm_hash(normed):
                sections[key].append(normed)  # type: ignore[union-attr]
    for (created_tx,) in Listing.objects.values_list("created_tx"):
        normed = _norm(created_tx)
        if _is_evm_hash(normed):
            sections["Listing created_tx"].append(normed)  # type: ignore[union-attr]
    # Deduplicate within each section (create_tx == fund_tx for atomic funding).
    for key in sections:
        sections[key] = sorted(set(sections[key]))
    return sections


def known_hashes() -> list[str]:
    """Hardcoded known tx hashes from docs (tx hashes only, not report IDs)."""
    hashes = set(V9_RELEASE_TXS) | {QUOTE_TX} | ATTACK_TXS
    # Docs proofs: deployment inventory + keeper attack log (full 0x hashes).
    for name in ("tx-inventory.md", "keeper-2026-11-23.md"):
        text = (REPO / "docs" / "proofs" / name).read_text()
        hashes.update(re.findall(r"0x[0-9a-f]{64}", text))
    # Deployments doc: v9 full hashes already in V9_RELEASE_TXS; v5/v6 full
    # hashes that are present verbatim (truncated 0x… hashes won't match).
    text = (REPO / "docs" / "deployments.md").read_text()
    hashes.update(re.findall(r"0x[0-9a-f]{64}", text))
    return sorted(h for h in hashes if _is_evm_hash(h))


def _expected_status(tx_hash: str) -> int:
    return 0 if tx_hash.lower() in ATTACK_TXS else 1


def _checks_pass(result: dict) -> tuple[bool, str]:
    """PQ signature gate per Vault call kind (empty checks = nothing to assert)."""
    kind = result.get("kind", "")
    checks = result.get("checks", {}) or {}
    if kind in ("release", "refund"):
        ok = bool(checks.get("buyer_ml_dsa_signature"))
        return ok, f"buyer_ml_dsa_signature={ok}"
    if kind == "attest_carrier":
        ok = bool(checks.get("carrier_signature"))
        return ok, f"carrier_signature={ok}"
    if kind == "attest_verifier":
        ok = bool(checks.get("verifier_signature"))
        return ok, f"verifier_signature={ok}"
    return True, f"kind={kind}"


def _receipt(w3, tx_hash: str):
    """get_transaction_receipt with retries (Diana RPC resets under load)."""
    last: Exception | None = None
    for attempt in range(3):
        try:
            return w3.eth.get_transaction_receipt(tx_hash)
        except Exception as exc:  # noqa: BLE001 - retry any transient RPC error
            last = exc
            time.sleep(0.5 * (attempt + 1))
    raise last  # type: ignore[misc]


def _cosmos_native_code(tx_hash: str) -> int | None:
    """Native-lane (MsgCrossVMCall) txs are not on the EVM RPC; look them up
    on Cosmos REST and return tx_response.code, or None if not found."""
    import requests

    raw = tx_hash[2:] if tx_hash.startswith("0x") else tx_hash
    try:
        resp = requests.get(f"{REST}/cosmos/tx/v1beta1/txs/{raw}", timeout=15)
        if resp.status_code != 200:
            return None
        return int(resp.json().get("tx_response", {}).get("code", -1))
    except Exception:
        return None


def verify_one(tx_hash: str, w3, verify_transaction) -> tuple[bool, str]:
    """Call verify_transaction() for one EVM hash; return (ok, detail)."""
    expected = _expected_status(tx_hash)
    result = None
    for attempt in range(2):
        try:
            result = verify_transaction(tx_hash)
            break
        except Exception as exc:
            if attempt == 0:
                continue
            # Contract-creation txs (tx["to"] is None) make verify_transaction's
            # to_checksum_address check raise TypeError("Exactly one of the
            # passed values..."). Those are deployment txs, not Vault calls —
            # fall back to the receipt-status check so they still PASS.
            if "Exactly one of the passed values" in str(exc):
                try:
                    receipt = _receipt(w3, tx_hash)
                except Exception as exc2:
                    return False, f"receipt unreachable: {exc2}"
                status = int(receipt["status"])
                if status == expected:
                    return True, f"contract-creation tx status={status} block={receipt['blockNumber']}"
                return False, f"contract-creation tx status={status}, expected {expected}"
            return False, f"verify_transaction raised {type(exc).__name__}: {str(exc)[:120]}"
    if result is None:
        return False, "verify_transaction raised (retried)"
    error = result.get("error", "")
    if error == "transaction not found on Diana EVM RPC":
        # EVM RPC is occasionally flaky on long runs — retry twice before
        # concluding the tx is missing.
        for _ in range(2):
            time.sleep(0.5)
            try:
                result = verify_transaction(tx_hash)
                error = result.get("error", "")
            except Exception:
                continue
            if error != "transaction not found on Diana EVM RPC":
                break
    if error == "transaction not found on Diana EVM RPC":
        # Native-lane listings (created_tx is a Cosmos hash) live on the
        # Cosmos lane, not the EVM RPC — verify via Cosmos REST instead.
        # Cosmos success is tx_response.code == 0 (EVM receipt status 1).
        # Native-lane hashes in the DB are successful listings, so expect 0.
        code = _cosmos_native_code(tx_hash)
        if code == 0:
            return True, f"native-lane tx code={code} via Cosmos REST"
        if code is not None:
            return False, f"native-lane tx code={code}, expected 0"
        return False, "not found on Diana EVM RPC or Cosmos REST"
    if error == "not a SweeftVault transaction":
        # verify_transaction only decodes Vault calls; fall back to the
        # receipt-status check so Marketplace / deployment txs still PASS.
        try:
            receipt = _receipt(w3, tx_hash)
        except Exception as exc:
            return False, f"receipt unreachable: {exc}"
        status = int(receipt["status"])
        if status == expected:
            return True, f"non-Vault tx status={status} block={receipt['blockNumber']}"
        return False, f"non-Vault tx status={status}, expected {expected}"
    if error:
        return False, f"error: {error}"
    status = int(result.get("status", -1))
    if status != expected:
        return False, f"status={status}, expected {expected}"
    ok, detail = _checks_pass(result)
    if not ok:
        return False, f"PQ gate failed ({detail})"
    return True, f"status={status} block={result.get('block')} {detail}"


def main() -> int:
    from web3 import Web3

    from apps.blockchain.services.verify import verify_transaction

    w3 = Web3(Web3.HTTPProvider(RPC, request_kwargs={"timeout": 15}))

    sections: dict[str, list[str]] = db_hashes()
    sections["Known docs hashes (hardcoded)"] = known_hashes()

    total_passed = total_failed = 0
    for section, hashes in sections.items():
        sec_passed = sec_failed = 0
        print(f"\n## {section} ({len(hashes)} unique hashes)")
        for tx_hash in hashes:
            ok, detail = verify_one(tx_hash, w3, verify_transaction)
            if ok:
                sec_passed += 1
                print(f"PASS {tx_hash} {detail}")
            else:
                sec_failed += 1
                print(f"FAIL {tx_hash} {detail}")
        print(f"[{section}] {sec_passed} passed, {sec_failed} failed")
        total_passed += sec_passed
        total_failed += sec_failed

    # Contract bytecode section (kept from the original reverify).
    sec_passed = sec_failed = 0
    print(f"\n## Contract bytecode ({len(CONTRACTS)} contracts)")
    for name, address in CONTRACTS.items():
        try:
            code = w3.eth.get_code(Web3.to_checksum_address(address))
        except Exception as exc:
            print(f"FAIL {name} unreachable: {exc}")
            sec_failed += 1
            continue
        if len(code) > 2:
            sec_passed += 1
            print(f"PASS {name} bytecode present ({len(code)} bytes)")
        else:
            sec_failed += 1
            print(f"FAIL {name} no bytecode at {address}")
    print(f"[Contract bytecode] {sec_passed} passed, {sec_failed} failed")
    total_passed += sec_passed
    total_failed += sec_failed

    print(f"\n{total_passed} passed, {total_failed} failed")
    return 1 if total_failed else 0


if __name__ == "__main__":
    sys.exit(main())
