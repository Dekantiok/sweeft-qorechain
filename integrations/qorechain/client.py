"""QoreChain network configuration and low-level clients.

All chain access in Sweeft goes through this package. Business logic must not
talk to RPC endpoints directly — use `integrations.qorechain.contracts` for
reads, and prepare transactions for the user's wallet (the server never
signs for users).
"""

from __future__ import annotations

import functools
import logging
import os
import re
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class QoreChainNetwork:
    """Immutable network configuration."""

    network: str
    chain_id: str
    evm_chain_id: int
    rest_url: str
    rpc_url: str
    evm_rpc_url: str
    explorer_url: str
    pqc_verify_address: str
    pqc_key_status_address: str

    def explorer_tx(self, tx_hash: str) -> str:
        """Explorer URL for a transaction, if the explorer indexes its lane.

        The QoreChain explorer's ``/tx/`` pipeline only indexes the Cosmos
        lane: EVM hashes fail there (``0x`` prefix is invalid hex to the
        Cosmos index; bare EVM hashes return ``tx not found``). For EVM
        (``0x``-prefixed) transactions, route judges to our own
        ``/proof/tx/<hash>/`` page instead — it decodes the EVM receipt
        directly. Bare (Cosmos) hashes keep the explorer deep link.
        """
        h = (tx_hash or "").strip()
        if h.startswith("0x") or h.startswith("0X"):
            return self.explorer_url
        return f"{self.explorer_url}/tx/{h}"

    def explorer_address(self, address: str) -> str:
        return f"{self.explorer_url}/account/{address}"


def _env_text(name: str, default: str) -> str:
    """Read a string env var, treating an empty/whitespace value as unset.

    Dashboard env vars are sometimes created blank (or left from a template);
    an empty URL would otherwise turn into a relative request and fail with an
    immediate ``MissingSchema`` instead of using the public default.
    """
    return (os.getenv(name) or "").strip() or default


def _env_int(name: str, default: int) -> int:
    text = (os.getenv(name) or "").strip()
    try:
        return int(text) if text else default
    except ValueError:
        return default


_URL_RE = re.compile(r"https?://[^\s,;\"'<>]+")


def sanitize_url(value: str | None, default: str = "") -> str:
    """Return the first URL in ``value``, guarding against pasted-var junk.

    A dashboard field occasionally ends up holding two assignments (e.g.
    ``https://api-testnet.qore.host, QORECHAIN_EVM_RPC_URL = https://…``);
    ``requests`` then fails with ``Failed to parse: Host … contains invalid
    character ' '``. Take the first URL token so one bad field cannot take
    down every chain read; clean values pass through untouched.
    """
    text = (value or "").strip()
    if not text:
        return default
    if " " in text or "," in text or ";" in text:
        match = _URL_RE.search(text)
        if match:
            clean = match.group(0).rstrip(",;)")
            if clean != text:
                logger.warning("QoreChain URL had extra text; using %s", clean)
            return clean
    return text


def _env_url(name: str, default: str) -> str:
    """Read a URL env var, tolerating a second assignment pasted into it."""
    return sanitize_url(_env_text(name, default), default)


def get_network() -> QoreChainNetwork:
    """Return the configured QoreChain network (testnet by default)."""
    return QoreChainNetwork(
        network=_env_text("QORECHAIN_NETWORK", "testnet"),
        chain_id=_env_text("QORECHAIN_CHAIN_ID", "qorechain-diana"),
        evm_chain_id=_env_int("QORECHAIN_EVM_CHAIN_ID", 9800),
        rest_url=_env_url("QORECHAIN_REST_URL", "https://api-testnet.qore.host"),
        rpc_url=_env_url("QORECHAIN_RPC_URL", "https://rpc-testnet.qore.host"),
        evm_rpc_url=_env_url("QORECHAIN_EVM_RPC_URL", "https://evm-testnet.qore.host"),
        explorer_url=_env_url("QORECHAIN_EXPLORER_URL", "https://explore.qore.network"),
        pqc_verify_address=os.getenv(
            "QORECHAIN_PQC_VERIFY_ADDRESS", "0x0000000000000000000000000000000000000a01"
        ),
        pqc_key_status_address=os.getenv(
            "QORECHAIN_PQC_KEY_STATUS_ADDRESS", "0x0000000000000000000000000000000000000a02"
        ),
    )


#: Cosmos chain ids that are testnets (relayer/demo keys may operate there).
TESTNET_CHAIN_IDS = frozenset({"qorechain-diana"})
#: Cosmos chain ids that are mainnets (testnet-only keys must never touch them).
MAINNET_CHAIN_IDS = frozenset({"qorechain-vladi"})


def is_testnet_network(network: "QoreChainNetwork | None" = None) -> bool:
    """True when the configured chain is a testnet.

    The chain id is authoritative, not the free-form ``QORECHAIN_NETWORK``
    label: a dashboard mislabel (e.g. ``mainnet`` next to
    ``qorechain-diana``) must not disable testnet operation, and a
    ``testnet`` label must never authorize a mainnet chain id.
    """
    net = network if network is not None else get_network()
    chain = (net.chain_id or "").strip()
    if chain in MAINNET_CHAIN_IDS:
        return False
    if chain in TESTNET_CHAIN_IDS:
        return True
    return net.network == "testnet"


@functools.lru_cache(maxsize=1)
def get_evm_client():
    """Return a cached Web3 client for server-side contract reads.

    This is NOT user transport: browser users sign via QoreX native
    (``MsgCrossVMCall`` on the Cosmos lane invokes the same contracts; no EVM
    windows required). Callers must never send signed transactions from the
    server for user operations. Value transfer on the contract lane is
    value in wei; native value is uqor (1 QOR = 10^12 wei). Deploy/relayer
    scripts use their own keys.
    """
    from web3 import Web3

    network = get_network()
    # Explicit timeout so a slow public RPC fails fast instead of hanging a
    # page render (views fall back to indexed DB state on error).
    return Web3(Web3.HTTPProvider(network.evm_rpc_url, request_kwargs={"timeout": 10}))
