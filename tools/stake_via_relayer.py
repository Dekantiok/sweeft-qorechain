#!/usr/bin/env python3
"""Stake via the EVM window lane (team custody, testnet-only).

Why this exists: Diana's native lane cannot carry funds on a
``MsgCrossVMCall`` into the EVM lane (chain: "the evm lane cannot transfer
funds"), so any payable call — :func:`SweeftDisputeBoard.stake`,
``purchaseWithQuote`` — must settle through an authorized EVM window.
This script does exactly that from the team mnemonic's resolver wallet:

    .venv/bin/python tools/stake_via_relayer.py --index 12 --amount-qor 20

The wallet needs >= amount + gas (minStake = 20 ether). Top it up from
https://dashboard.qorechain.io/faucet if needed. The stake event lands on
chain; the demo DB picks it up on the next event backfill (seed/sync).
"""
from __future__ import annotations

import argparse
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "tools"))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
os.environ.setdefault("DJANGO_SECRET_KEY", "stake-relay")

import django  # noqa: E402

django.setup()

import qor_lib as lib  # noqa: E402
from apps.ai.demo_views import _unified  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", type=int, default=12,
                        help="team mnemonic derivation index (resolver wallet)")
    parser.add_argument("--amount-qor", type=float, default=20.0)
    parser.add_argument("--network", default="testnet",
                        choices=("testnet", "mainnet"), help="capped to testnet")
    args = parser.parse_args()
    if args.network != "testnet":
        raise SystemExit("testnet only")

    unified = _unified(args.index)
    w3 = lib.get_w3()
    board = lib.contract(w3, os.getenv("SWEEFT_DISPUTE_BOARD_ADDRESS", "").strip()
                         and "SweeftDisputeBoard" or "SweeftDisputeBoard")
    amount_wei = int(round(args.amount_qor * 10**18))
    balance = w3.eth.get_balance(unified.evm if hasattr(unified, "evm") else unified.evm_address
                                 if hasattr(unified, "evm_address") else unified_evm(unified))
    print(f"resolver idx{args.index} balance: {balance / 1e18} QOR (need {args.amount_qor} + gas)")
    if balance < amount_wei + 1_000_000_000_000_000:  # crude reserve for gas
        raise SystemExit(
            "insufficient funds for stake + gas — top up at "
            "https://dashboard.qorechain.io/faucet"
        )
    lib.ensure_evm_window(
        unified, blocks=90 * 24 * 3600 // 5, max_txs=200,
        max_value=amount_wei // 10**12 + 1,
        min_txs=5, min_value=amount_wei // 10**12,
    )
    result = lib.send_evm_expect_success(
        w3, unified,
        board.functions.stake(),
        value=amount_wei, gas=500_000,
    )
    print(f"staked {args.amount_qor} QOR — tx: "
          f"https://explore.qore.network/tx/{result['hash']}")

    # Immediately sync the new stake (both lanes: EVM backfill for the Staked
    # event, which the native scan cannot see).
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
    from apps.blockchain.services.indexer import sync_all_native, sync_evm_backfill

    try:
        print("EVM backfill:", sync_evm_backfill())
    except Exception as exc:  # noqa: BLE001
        print(f"EVM backfill failed (stake still valid on-chain): {exc}")
    try:
        print("native sync:", sync_all_native())
    except Exception as exc:  # noqa: BLE001
        print(f"native sync failed (non-blocking): {exc}")


def unified_evm(unified) -> str:
    return getattr(unified, "evm", None) or getattr(unified, "evm_address")


if __name__ == "__main__":
    main()
