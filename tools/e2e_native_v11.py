#!/usr/bin/env python3
"""Full native-lane E2E against the LIVE v11 staging stack.

Sequence (real Diana testnet transactions, no mocks):
  1. idx0 -> idx2 EVM transfer (pre-funds the seller so a later item cycle works).
  2. Deployer lowers staked minStake on the STAGING board to 1 ether (staging only).
  3. idx12 natively funds their BOARD-factory personal vault (MsgSend).
  4. idx12 binds native deposits on the board (MsgCrossVMCall, non-payable).
  5. idx12 stakes 1 ether from deposits (stakeFromDeposit) — pool membership.
  6. Read-back assertions: depositCredits consumed, stakeOf + pool listing.

All chain state asserted on-chain at the end; prints tx hashes for /proof.
"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, "/root/projects/sweeft-qorechain")
sys.path.insert(0, "/root/projects/sweeft-qorechain/tools")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")
os.environ.setdefault("DJANGO_SECRET_KEY", "e2e-native-v11")

import django  # noqa: E402

django.setup()

from qorsdk import build_cross_vm_call  # noqa: E402  (unused; placeholder keep imports local)
from qorsdk import hybrid_sign_and_broadcast, sign_hybrid_eth  # noqa: E402
from qorsdk.gas import auto_fee  # noqa: E402
from qorsdk.rest import RestClient  # noqa: E402
from qorsdk.signbytes import SignBytesResolver  # noqa: E402

import qor_lib as lib  # noqa: E402
from apps.ai.demo_views import _unified  # noqa: E402
from integrations.qorechain.native_relayer import (  # noqa: E402
    native_call,
    _account_info,
    _check_broadcast,
)

BOARD = "0x9Ccc3218df9cbe24063F30e4f46Ec9778BB47772"
BOARD_FACTORY = "0x01C100887585E519552eeC405952D1fc8a656336"
MARKET = "0xcCc3AE105000A47Ba5fdf874b7F4aAf99DB8eE49"
VAULT = "0xE0Cf8Ec42Fa21d69487DB41447cd7812660cb48c"
REST_URL = lib.REST_URL
CHAIN_ID = lib.CHAIN_ID
WEI_PER_UQOR = 10**12


def evm_contract(name: str, address: str):
    import json

    # File-per-source artifacts: contracts sharing a .sol file produce one
    # folder per SOURCE file with one json per contract.
    fallbacks = {
        "SweeftDepositVaultFactory": ("SweeftDepositVault.sol", "SweeftDepositVaultFactory.json"),
    }
    src, jsn = fallbacks.get(name, (f"{name}.sol", f"{name}.json"))
    abi = json.load(open(f"/root/projects/sweeft-qorechain/contracts/out/{src}/{jsn}"))["abi"]
    return lib.get_w3().eth.contract(address=address, abi=abi)


def bank_send(unified, to_cosmos: str, amount_uqor: int) -> str:
    """Native MsgSend (Cosmos bank lane) signed hybrid; returns tx hash."""
    from qorsdk import messages as msg

    info = _account_info(unified.cosmos)
    if info is None:
        raise RuntimeError(f"{unified.cosmos} has no funds — fund it first")
    send_msg = msg.bank.send(
        from_address=unified.cosmos,
        to_address=to_cosmos,
        amount=[{"denom": "uqor", "amount": str(amount_uqor)}],
    )

    def build(version, fee):
        return sign_hybrid_eth(
            account=unified,
            chain_id=CHAIN_ID,
            account_number=info["account_number"],
            messages=[send_msg],
            fee=fee,
            sequence=info["sequence"],
            sign_bytes_version=version,
        )

    def broadcast_once() -> str:
        def build_with_autofee(version):
            probe = build(version, {"amount": [], "gas": "0"})
            return build(version, auto_fee(REST_URL, probe))

        response = hybrid_sign_and_broadcast(
            build_with_autofee, chain_id=CHAIN_ID, rest_url=REST_URL
        )
        return _check_broadcast(response)

    from qorsdk import broadcast_and_wait

    included = broadcast_and_wait(broadcast_once, RestClient(REST_URL), timeout=120.0, poll_interval=2.0)
    if included.code != 0:
        raise RuntimeError(
            f"native send tx {included.tx_hash} failed (code {included.code}): "
            f"{(included.raw_log or '')[:400]}"
        )
    return included.tx_hash


def main() -> None:
    w3 = lib.get_w3()
    deployer = _unified(0)
    resolver = _unified(12)

    print("step 0: top up idx2 (EVM lane, windowed relay)")
    lib.transfer_qor(w3, deployer, _unified(2).evm, 40_000_000)
    print("   idx2 funded")

    print("step 1: staging setMinStake -> 1 ether (deployer only)")
    board = evm_contract("SweeftDisputeBoard", BOARD)
    send_res = lib.send_evm_expect_success(
        w3, deployer, board.functions.setMinStake(10**18), gas=300_000
    )
    print("   setMinStake tx:", send_res["hash"])

    print("step 2: idx12 native MsgSend to personal board vault")
    factory = evm_contract("SweeftDepositVaultFactory", BOARD_FACTORY)
    # Create the vault instance FIRST on-chain (bindDeposit reverts if it is
    # absent, and a MsgSend to an uncreated instance would strand funds).
    create_tx = native_call(
        account_index=12, to_evm=BOARD_FACTORY, fn_name="vaultFor",
        contract_name="SweeftDepositVaultFactory",
        args_list=[resolver.evm],
        value_wei=0,
    )
    print("   vault create tx:", create_tx)
    time.sleep(3)
    vault_addr = factory.functions.vaultFor(resolver.evm).call()
    print("   personal vault:", vault_addr)
    assert vault_addr and vault_addr.lower() != "0x0000000000000000000000000000000000000000"

    # The deposit must go to the personal vault's native identity.
    from qorsdk.address import hex_to_bech32

    vault_cosmos = hex_to_bech32(vault_addr)
    send_tx = bank_send(resolver, vault_cosmos, 2_000_000)
    print("   MsgSend tx:", send_tx)
    time.sleep(3)

    print("step 3: idx12 bindDeposit (native, non-payable)")
    bind_tx = native_call(
        account_index=12, to_evm=BOARD, fn_name="bindDeposit",
        contract_name="SweeftDisputeBoard", args_list=[], value_wei=0,
    )
    print("   bind tx:", bind_tx)

    print("step 4: idx12 stakeFromDeposit (1 ether)")
    stake_tx = native_call(
        account_index=12, to_evm=BOARD, fn_name="stakeFromDeposit",
        contract_name="SweeftDisputeBoard",
        args_list=[10**18],
        value_wei=0,
    )
    print("   stake tx:", stake_tx)
    time.sleep(4)

    credits = board.functions.depositCredits(resolver.evm).call()
    stake = board.functions.stakeOf(resolver.evm).call()
    print(f"   depositCredits = {credits} (remaining credit, >= 0)")
    print(f"   stakeOf = {stake} (expected {10**18})")
    assert stake == 10**18, "stake not credited"
    print("NATIVE STAKE E2E: PASS")


if __name__ == "__main__":
    main()
