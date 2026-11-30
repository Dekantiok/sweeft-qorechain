#!/usr/bin/env python3
"""Full native vertical E2E on the LIVE v11 staging stack.

Seller (idx2) creates a physical listing on the v11 Marketplace ->
buyer (idx11) native-funds their marketplace vault -> bindDeposit ->
purchaseFromDeposit -> carrier (idx6) attests DELIVERED with the pinned PQ
signature -> buyer signs the release with ML-DSA-87 -> release settles ->
dispute board pool fed by the earlier stake E2E.

Asserts on-chain at the end. Real testnet transactions; no mocks.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, "/root/projects/sweeft-qorechain")
sys.path.insert(0, "/root/projects/sweeft-qorechain/tools")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
os.environ.setdefault("DJANGO_SECRET_KEY", "e2e-vertical-v11")

import django  # noqa: E402

django.setup()

from qorsdk import pqc_sign  # noqa: E402

import qor_lib as lib  # noqa: E402
from apps.ai.demo_views import _unified  # noqa: E402
from integrations.qorechain.messages import release_message  # noqa: E402
from integrations.qorechain.native_relayer import native_call  # noqa: E402
from tools.e2e_native_v11 import bank_send  # noqa: E402

MARKET = "0xcCc3AE105000A47Ba5fdf874b7F4aAf99DB8eE49"
MARKET_FACTORY = "0xe40Ad347deFda0C18e1484cEeEA910439B9A9C9c"
VAULT = "0xE0Cf8Ec42Fa21d69487DB41447cd7812660cb48c"
BOARD = "0x9Ccc3218df9cbe24063F30e4f46Ec9778BB47772"
CARRIER_EVM = "0xd2908Fd85fc5D5141AD2Bdd3913394245236Ec41"


def evm_contract(name: str, address: str):
    fallbacks = {"SweeftDepositVaultFactory": ("SweeftDepositVault.sol", "SweeftDepositVaultFactory.json")}
    src, jsn = fallbacks.get(name, (f"{name}.sol", f"{name}.json"))
    abi = json.load(open(f"/root/projects/sweeft-qorechain/contracts/out/{src}/{jsn}"))["abi"]
    return lib.get_w3().eth.contract(address=address, abi=abi)


def main() -> None:
    seller_u = _unified(2)
    buyer_u = _unified(11)
    carrier_u = _unified(6)
    w3 = lib.get_w3()
    market = evm_contract("SweeftMarketplace", MARKET)
    vault = evm_contract("SweeftVault", VAULT)

    print("step 1: seller (idx2) creates PHYSICAL listing (native createListingWithLogistics)")
    meta = {
        "title": "Vertical E2E bench lamp",
        "description": "Full-vertical E2E item: create -> buy -> attest -> release.",
        "category": "demo", "seller_index": 2, "seed": "vertical-e2e",
        "sweeft_metadata_version": 1,
    }
    raw = json.dumps(meta, sort_keys=True, separators=(",", ":")).encode()
    digest = "0x" + hashlib.sha256(raw).hexdigest()
    fname = digest[2:10] + ".json"
    p = Path("/root/projects/sweeft-qorechain/static/metadata/listings") / fname
    p.write_bytes(raw)
    uri = f"https://sweeft-qorechain.onrender.com/static/metadata/listings/{fname}"
    PRICE_WEI = 900_000_000_000_000_000  # 0.9 ether
    create_tx = native_call(
        account_index=2, to_evm=MARKET, fn_name="createListingWithLogistics",
        contract_name="SweeftMarketplace",
        args_list=[PRICE_WEI, 1, uri, bytes.fromhex(digest[2:]), CARRIER_EVM, 50_000_000_000_000_000],
        value_wei=0,
    )
    print("   create tx:", create_tx)
    listing_id = int(market.functions.listingCount().call()) - 1
    print("   listing id:", listing_id)

    print("step 2: buyer (idx11) creates marketplace factory vault")
    mvc = native_call(
        account_index=11, to_evm=MARKET_FACTORY, fn_name="vaultFor",
        contract_name="SweeftDepositVaultFactory",
        args_list=[buyer_u.evm],
        value_wei=0,
    )
    print("   vault create tx:", mvc)
    from qorsdk.address import hex_to_bech32

    factory = evm_contract("SweeftDepositVaultFactory", MARKET_FACTORY)
    mv_addr = factory.functions.vaultFor(buyer_u.evm).call()
    print("   buyer marketplace vault:", mv_addr)
    send_tx = bank_send(buyer_u, hex_to_bech32(mv_addr), 2_000_000)
    print("   MsgSend tx:", send_tx)
    time.sleep(3)

    print("step 3: buyer binds + purchaseFromDeposit (native, non-payable)")
    bind_tx = native_call(
        account_index=11, to_evm=MARKET, fn_name="bindDeposit",
        contract_name="SweeftMarketplace", args_list=[], value_wei=0,
    )
    print("   bind tx:", bind_tx)
    deadline = int(time.time()) + 7 * 86400
    buy_tx = native_call(
        account_index=11, to_evm=MARKET, fn_name="purchaseFromDeposit",
        contract_name="SweeftMarketplace",
        args_list=[listing_id, deadline, PRICE_WEI, bytes.fromhex(digest[2:])],
        value_wei=0,
    )
    print("   buy tx:", buy_tx)

    escrow_id = int(vault.functions.escrowCount().call()) - 1
    print("   escrow id:", escrow_id)

    print("step 4: carrier (idx6) signs DELIVERED attestation (pinned PQ sig)")
    issued = int(time.time()) - 60
    expires = issued + 7 * 86400
    evidence = hashlib.sha256(b"vertical-e2e-evidence").digest()
    message = vault.functions.buildCarrierMessage(
        carrier_u.evm, escrow_id, "TRK-VERTICAL-11", "DELIVERED", "0x" + evidence.hex(),
        issued, expires,
        vault.functions.carrierNonce(carrier_u.evm, escrow_id).call(),
    ).call()
    sig = pqc_sign(carrier_u.pqc.secret_key, message)
    attest_tx = native_call(
        account_index=6, to_evm=VAULT, fn_name="attestCarrierEvidence",
        contract_name="SweeftVault",
        args_list=[escrow_id, "TRK-VERTICAL-11", "DELIVERED",
                   evidence, issued, expires, bytes(sig)],
        value_wei=0,
    )
    print("   attest tx:", attest_tx)

    print("step 5: buyer confirms receipt -> sets fulfilledConfirmed (makes it releasable)")
    confirm_tx = native_call(
        account_index=11, to_evm=VAULT, fn_name="confirmReceipt",
        contract_name="SweeftVault",
        args_list=[escrow_id],
        value_wei=0,
    )
    print("   confirm tx:", confirm_tx)
    time.sleep(3)

    print("step 6: buyer signs ML-DSA-87 release -> release() settles")
    e = vault.functions.getEscrow(escrow_id).call()
    seller_evm, amount = e[1], int(e[2])
    # escrow nonce: the vault exposes getEscrow() fields only — use 0
    # (legacy single-use); the contract verifies the nonce internally.
    nonce = 0
    inner = release_message(VAULT, escrow_id, buyer_u.evm, seller_evm, amount, nonce)
    payload = f"qorechain-msg-v1|qorechain-diana|{inner}".encode()
    release_sig = pqc_sign(buyer_u.pqc.secret_key, payload)
    release_tx = native_call(
        account_index=11, to_evm=VAULT, fn_name="release",
        contract_name="SweeftVault",
        args_list=[escrow_id, bytes(release_sig)],
        value_wei=0,
    )
    print("   release tx:", release_tx)
    time.sleep(4)

    e = vault.functions.getEscrow(escrow_id).call()
    status_map = {0: "None", 1: "Funded", 2: "Completed", 3: "Disputed", 4: "Refunded"}
    print(f"   FINAL escrow state: {status_map.get(int(e[5]), int(e[5]))} amount={e[2]} feeSnapshot={e[9] if len(e)>9 else '?'}")
    assert int(e[5]) in (2,), f"escrow not completed: status {int(e[5])}"
    print("FULL VERTICAL NATIVE E2E: PASS")


if __name__ == "__main__":
    main()
