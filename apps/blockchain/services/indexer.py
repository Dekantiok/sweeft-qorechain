"""Event indexer - the chain is the source of truth; PostgreSQL is a cache.

The *only* ingestion path is the native lane (Cosmos ``MsgCrossVMCall``)
via :mod:`apps.blockchain.services.native_sync`: native txs emit no EVM
logs, so an ``eth_getLogs`` pass could never see them. The former EVM sync
(``sync_contract`` / ``fetch_events``) has been removed entirely.

Records each event exactly once (unique tx_hash + log_index) and projects
the state into Django models via
:mod:`apps.blockchain.services.projections`.

This module owns cursor state only (in ``native_sync``); event->row handlers
live in ``projections``. Names re-exported here (``_contract``,
``_participant_for``, ``_catalog_entry``, ``HANDLERS``) are kept for existing
callers (``seed_from_chain``, escrow views).
"""

from __future__ import annotations

import logging

from apps.blockchain.services.native_sync import sync_native_calls  # noqa: F401  (re-exported)
from apps.blockchain.services.projections import (  # noqa: F401  (re-exported)
    HANDLERS,
    _catalog_entry,
    _contract,
    _participant_for,
    _wei_to_uqor,
)

logger = logging.getLogger(__name__)


# Active stack (v8). SweeftDAO is superseded by DAO2 and only indexed
# natively when its address is configured (see native_sync.NATIVE_CONTRACTS).
ACTIVE_CONTRACTS = ["SweeftMarketplace", "SweeftVault", "SweeftOracleRegistry", "SweeftDAO2", "SweeftDisputeBoard"]
LEGACY_CONTRACTS = ["SweeftDAO"]
CONTRACTS = ACTIVE_CONTRACTS  # default sync set (back-compat alias)

# Blocks to stay behind the tip when indexing (kept for compatibility).
HEAD_LAG_BLOCKS = 8

EVENTS = {
    "SweeftMarketplace": ["ListingCreated", "ListingPurchased", "ListingCancelled", "ListingPriceUpdated"],
    "SweeftVault": [
        "EscrowCreated",
        "EscrowFunded",
        "MarkedDelivered",
        "ReceiptConfirmed",
        "EvidenceAttested",
        "FundsReleased",
        "EscrowRefunded",
        "DisputeRaised",
        "DisputeResolved",
        "FeeCollected",
        "CarrierAttested",
        "CarrierRegistered",
        "CarrierRemoved",
        "LogisticsPaid",
        "CreditsAccrued",
        "CreditsWithdrawn",
    ],
    "SweeftOracleRegistry": ["VerifierAdded", "VerifierRemoved"],
    "SweeftDAO": ["ProposalCreated", "VoteCast", "ProposalExecuted", "ProposalRejected"],
    "SweeftDAO2": [
        "ProposalCreated",
        "VoteCast",
        "ProposalExecuted",
        "ProposalRejected",
        "ProposalCancelled",
        "ProposalExpired",
        "ProposalFailed",
        "ProposalVetoed",
    ],
    "SweeftDisputeBoard": [
        "Staked",
        "StakeWithdrawn",
        "DisputeOpened",
        "PanelSelected",
        "ResolverVoted",
        "DisputeDecisionRecorded",
        "SeedCheckpointed",
        "AppealOpened",
        "AppealPanelSelected",
        "AppealResolverVoted",
        "AppealResolved",
        "DisputeSettled",
        "RewardClaimed",
        "Slashed",
    ],
}


# ---------------------------------------------------------------------------
# Sync entry point (native-only)
# ---------------------------------------------------------------------------


def sync_all_native(*, max_blocks: int | None = None) -> dict:
    """Native-lane-only sync (Cosmos ``MsgCrossVMCall`` -> projections).

    Runs :func:`apps.blockchain.services.native_sync.sync_native_calls`
    exactly once: it scans Cosmos blocks after the ``NativeCalls`` cursor
    and synthesizes projection events for every contract in
    ``native_sync.NATIVE_CONTRACTS`` in that single pass. Never touches
    ``eth_getLogs``. Returns ``{"NativeCalls": n}``; on failure (contracts
    undeployed, REST unreachable) returns 0 so callers / boot never block
    on the native lane.
    """
    try:
        return {"NativeCalls": sync_native_calls(max_blocks=max_blocks)}
    except Exception:
        logger.exception("native sync failed (REST unavailable?)")
        return {"NativeCalls": 0}


def sync_all(*, max_blocks: int | None = None, **_ignored) -> dict:
    """Catch up the projection - native lane only.

    This is the sole ingestion path (the EVM ``eth_getLogs`` backfill has
    been removed). Legacy keyword arguments from the old EVM signature
    (``max_rounds``, ``include_legacy``, ``run_native_first``) are accepted
    and ignored so existing callers keep working.
    """
    return sync_all_native(max_blocks=max_blocks)
