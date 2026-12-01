"""Native-lane (MsgCrossVMCall) transaction layer for QoreChain.

Routes a call from the native lane into an EVM contract as a single
``MsgCrossVMCall`` (``target_vm="evm"``), signed hybrid (secp256k1 +
ML-DSA-87) by the mnemonic-derived account at a given index — the same
derivation ``tools.qor_lib.account(idx)`` uses (``derive_unified_account``).

No EVM window is needed on the native lane: the transaction is built,
hybrid-signed and broadcast directly on the Cosmos REST endpoint.

This module is additive — it does not touch ``contracts/`` or the existing
EVM-lane ``send_evm`` callers in ``tools/qor_lib.py``.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from eth_abi import abi as eth_abi
from eth_utils import to_checksum_address

load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

from qorsdk import (
    broadcast_and_wait,
    build_cross_vm_call,
    build_register_pqc_key,
    derive_unified_account,
    fetch_pqc_status,
    sign_proof_of_possession,
)
from qorsdk.gas import DEFAULT_GAS_PRICE, auto_fee
from qorsdk.rest import RestClient
from qorsdk.sign_eth import sign_classical_eth, sign_hybrid_eth
from qorsdk.tx import broadcast, hybrid_sign_and_broadcast

from integrations.qorechain.client import sanitize_url

REST_URL = sanitize_url(
    os.getenv("QORECHAIN_REST_URL", "https://api-testnet.qore.host"),
    "https://api-testnet.qore.host",
)
CHAIN_ID = os.getenv("QORECHAIN_CHAIN_ID", "qorechain-diana").strip().strip("\r").strip()

# 1 QOR = 10^18 wei = 10^6 uqor.
_WEI_PER_UQOR = 10**12

_ABI_DIR = Path(__file__).resolve().parent / "abi"


def _mnemonic() -> str:
    value = os.getenv("SWEEFT_DEPLOYER_MNEMONIC", "").strip().strip("\x22").strip("\x27")
    if not value:
        raise RuntimeError(
            "SWEEFT_DEPLOYER_MNEMONIC missing in .env — run tools/qor_account.py new"
        )
    return value


def unified_account(account_index: int):
    """Derive the unified (native+EVM+PQC) account at ``account_index``.

    Same derivation as ``tools.qor_lib.account(idx)``:
    ``derive_unified_account(mnemonic, index=idx)``.
    """
    return derive_unified_account(_mnemonic(), index=account_index)


def _account_info(address: str) -> dict | None:
    response = httpx.get(
        f"{REST_URL}/cosmos/auth/v1beta1/accounts/{address}", timeout=20
    )
    if response.status_code == 404:
        return None
    response.raise_for_status()
    account_data = response.json()["account"]
    base = account_data.get("base_account", account_data)
    return {
        "account_number": int(base["account_number"]),
        "sequence": int(base["sequence"]),
    }


def _evm_pqc_status(unified) -> dict | None:
    """PQC registration via the EVM ``pqcKeyStatus`` precompile (0x…0a02).

    Fallback for networks where the native REST API is unreachable but the
    EVM RPC works (e.g. Render's sandbox resolves evm-testnet but not
    api-testnet): an already-registered key is verifiable on-chain.
    Returns {"registered": bool} or None when the precompile is unreachable.
    """
    try:
        from apps.blockchain.services.verify import _read_key
        from integrations.qorechain.client import get_evm_client

        registered, proven, _algo, _pubkey = _read_key(get_evm_client(), unified.cosmos)
        return {"registered": bool(registered and proven)}
    except Exception:  # noqa: BLE001 — caller degrades with the REST error
        return None


def ensure_pqc_registered(unified) -> None:
    """Register the account's ML-DSA-87 key if it has none yet.

    Mirrors ``tools.qor_lib.ensure_pqc_registered`` (classical enrollment
    tx, then wait until the sequence advances so the next tx uses the
    fresh sequence). When the native REST API is unreachable, falls back
    to the on-chain EVM ``pqcKeyStatus`` precompile for the status check.
    """
    try:
        status = fetch_pqc_status(REST_URL, unified.cosmos)
    except Exception as rest_exc:  # noqa: BLE001 — REST down must not block natives on EVM-only networks
        status = _evm_pqc_status(unified)
        if status is None:
            raise RuntimeError(
                f"PQC key status check failed via {rest_exc} "
                f"(REST {REST_URL} unreachable, EVM fallback unavailable)"
            ) from rest_exc
    if status.get("registered"):
        return
    info = _account_info(unified.cosmos)
    if info is None:
        raise RuntimeError(f"{unified.cosmos} has no funds — fund it first")
    proof = sign_proof_of_possession(
        chain_id=CHAIN_ID, account=unified.cosmos, keypair=unified.pqc
    )
    register = build_register_pqc_key(
        sender=unified.cosmos,
        dilithium_pubkey=unified.pqc.public_key,
        ecdsa_pubkey=unified.public_key,
        key_type="hybrid",
        proof_of_possession=proof,
    )
    built = sign_classical_eth(
        account=unified,
        chain_id=CHAIN_ID,
        account_number=info["account_number"],
        messages=[register],
        fee={"amount": [{"denom": "uqor", "amount": "60000"}], "gas": "600000"},
        sequence=info["sequence"],
    )
    response = broadcast(REST_URL, built.tx_raw_bytes)
    print(f"    PQ key registered: {_check_broadcast(response)}")
    for _ in range(12):
        time.sleep(3)
        latest = _account_info(unified.cosmos)
        if latest and latest["sequence"] > info["sequence"]:
            return


def _check_broadcast(response: Any) -> str:
    tx_response = (
        response.get("tx_response") if isinstance(response, dict) else None
    ) or response
    if not isinstance(tx_response, dict):
        raise RuntimeError(f"unexpected broadcast response: {response!r}")
    code = int(tx_response.get("code", 0))
    tx_hash = tx_response.get("txhash", "?")
    if code != 0:
        raw = str(tx_response.get("raw_log", ""))[:500]
        raise RuntimeError(f"native tx rejected (code {code}): {raw}")
    return str(tx_hash)


def _function_entry(contract_name: str, fn_name: str) -> dict:
    path = _ABI_DIR / f"{contract_name}.json"
    if not path.exists():
        raise FileNotFoundError(f"ABI not found: {path}")
    payload = json.loads(path.read_text())
    abi_list = payload["abi"] if isinstance(payload, dict) else payload
    for entry in abi_list:
        if entry.get("type") == "function" and entry.get("name") == fn_name:
            return entry
    raise KeyError(f"{fn_name} not in ABI {path}")


def _canonical_type(param_type: str) -> str:
    # uint -> uint256, int -> int256 (Solidity canonicalization).
    if param_type in ("uint", "int"):
        return param_type + "256"
    return param_type


def _encode_calldata(
    contract_name: str, fn_name: str, args_list: list | None
) -> bytes:
    """ABI-encode ``fn_name(*args_list)`` using the bundled ABI."""
    entry = _function_entry(contract_name, fn_name)
    inputs = entry.get("inputs", [])
    types = [_canonical_type(i["type"]) for i in inputs]
    # Canonical signature uses canonical types (contract_name may differ in
    # case; the ABI entry name is authoritative).
    signature = f"{fn_name}({','.join(types)})"
    from eth_utils import keccak

    selector = keccak(text=signature)[:4]
    # Normalize address-typed args to checksummed form.
    normalized = []
    for param, value in zip(inputs, args_list or []):
        if _canonical_type(param["type"]) == "address" and isinstance(value, str):
            normalized.append(to_checksum_address(value))
        else:
            normalized.append(value)
    return selector + eth_abi.encode(types, normalized)


def native_call(
    account_index: int,
    to_evm: str,
    fn_name: str,
    contract_name: str,
    args_list: list | None = None,
    value_wei: int = 0,
) -> str:
    """Send one native-lane ``MsgCrossVMCall`` into an EVM contract.

    Builds EVM calldata via eth_abi for ``fn_name`` from
    ``integrations/qorechain/abi/<Contract>.json``, wraps it in a native
    ``MsgCrossVMCall`` (``target_vm="evm"``, ``funds`` in uqor equal to
    ``value_wei``), hybrid-signs via ``qorsdk`` (``hybrid_sign_and_broadcast``)
    and waits for inclusion via ``broadcast_and_wait``. The signer is the
    mnemonic-derived account at ``account_index`` (``derive_unified_account``,
    same as ``qor_lib.account(idx)``). No EVM window is opened — the native
    lane does not need one.

    Returns the native tx hash (hex string).
    """
    unified = unified_account(account_index)
    try:
        ensure_pqc_registered(unified)
    except RuntimeError as exc:
        # Self-diagnosing: include the base URL so a bad env value (e.g. a
        # CR pasted into Render, or the wrong host) is visible in the error.
        raise RuntimeError(f"PQC key status check failed via {REST_URL}: {exc}") from exc

    info = _account_info(unified.cosmos)
    if info is None:
        raise RuntimeError(f"{unified.cosmos} has no funds — fund it first")

    calldata = _encode_calldata(contract_name, fn_name, args_list)
    funds: list[dict[str, str]] = []
    if value_wei:
        uqor = value_wei // _WEI_PER_UQOR
        if uqor <= 0:
            raise ValueError(
                f"value_wei={value_wei} is below 1 uqor (smallest native unit)"
            )
        funds = [{"denom": "uqor", "amount": str(uqor)}]

    # The chain enforces source_vm != target_vm. A native-lane sender is the
    # Cosmos lane, i.e. "cosmwasm" here; the SDK also documents source_vm as
    # ignored by the chain (origin is derived from execution context), but
    # Diana v10 still validates it, so it must differ from "evm".
    message = build_cross_vm_call(
        sender=unified.cosmos,
        source_vm="cosmwasm",
        target_vm="evm",
        target_contract=to_evm,
        funds=funds,
        payload=calldata,
    )

    def build(version, fee):
        return sign_hybrid_eth(
            account=unified,
            chain_id=CHAIN_ID,
            account_number=info["account_number"],
            messages=[message],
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

    included = broadcast_and_wait(
        broadcast_once, RestClient(REST_URL), timeout=120.0, poll_interval=2.0
    )
    if included.code != 0:
        raise RuntimeError(
            f"cross-VM tx {included.tx_hash} failed (code {included.code}): "
            f"{(included.raw_log or '')[:500]}"
        )
    return included.tx_hash


def native_call_result(tx_hash: str) -> dict:
    """Fetch the committed result of a native tx (gas + cross-VM responses)."""
    from qorsdk import decode_cross_vm_responses, get_tx

    response = get_tx(RestClient(REST_URL), tx_hash)
    results = decode_cross_vm_responses(response)
    tx_response = (
        response.get("tx_response", {}) if isinstance(response, dict) else {}
    )
    return {
        "gas_used": tx_response.get("gas_used"),
        "code": tx_response.get("code", 0),
        "cross_vm": [
            {
                "message_id": r.message_id,
                "executed": r.executed,
                "gas_used": r.gas_used,
                "data_hex": r.data.hex(),
            }
            for r in results
        ],
    }
