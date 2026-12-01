"""Event indexer - the chain is the source of truth; PostgreSQL is a cache.

Primary ingestion path: native-lane (Cosmos ``MsgCrossVMCall``) via
:mod:`apps.blockchain.services.native_sync` — native txs emit no EVM logs,
so ``eth_getLogs`` can never see them. Live activity is native-only.

The EVM ``eth_getLogs`` path (:func:`sync_contract`) is kept as *read-only
historical backfill only* for EVM-lane transactions (the pre-native catalog
and any EVM-lane history the native scan cannot see). It only reads logs;
it changes no submission path. :func:`sync_evm_backfill` drives it for demo
seeding (``seed_from_chain``) on fresh databases (e.g. Render's ephemeral
SQLite). :func:`sync_all` remains native-only for live refresh.

Records each event exactly once (unique tx_hash + log_index) and projects
the state into Django models via
:mod:`apps.blockchain.services.projections`.
This module owns cursor state only (EVM cursors here, native cursor in
``native_sync``); event->row handlers live in ``projections``. Names
re-exported here (``_contract``, ``_participant_for``, ``_catalog_entry``,
``HANDLERS``) are kept for existing callers (``seed_from_chain``,
escrow views).
"""

from __future__ import annotations

import logging

from django.db import transaction

from apps.blockchain.models import IndexerCursor, ProcessedEvent
from apps.blockchain.services.native_sync import sync_native_calls  # noqa: F401  (re-exported)
from apps.blockchain.services.projections import (  # noqa: F401  (re-exported)
    HANDLERS,
    _catalog_entry,
    _contract,
    _participant_for,
    _wei_to_uqor,
    reconcile_escrows_from_chain,
)
from integrations.qorechain.client import get_evm_client
from integrations.qorechain.events import fetch_events

logger = logging.getLogger(__name__)


# Active stack (v8). SweeftDAO is superseded by DAO2 and only indexed on
# explicit request (include_legacy=True) for historical backfill.
ACTIVE_CONTRACTS = ["SweeftMarketplace", "SweeftVault", "SweeftOracleRegistry", "SweeftDAO2", "SweeftDisputeBoard"]
LEGACY_CONTRACTS = ["SweeftDAO"]
CONTRACTS = ACTIVE_CONTRACTS  # default sync set (back-compat alias)

# Blocks to stay behind the tip when indexing (public RPC replica lag).
HEAD_LAG_BLOCKS = 8

# Contracts whose live activity is indexed natively (Cosmos lane). Must
# mirror native_sync.NATIVE_CONTRACTS.
NATIVE_FIRST_CONTRACTS = ["SweeftMarketplace", "SweeftVault"]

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
# EVM backfill (read-only historical logs) + native sync entry points
# ---------------------------------------------------------------------------


def _fetch_chunk_with_retry(contract, event_name: str, start: int, end: int, retries: int = 3) -> list:
    """Fetch one chunk, retrying transient RPC failures (429/timeout/empty-page hops).

    The public RPC can drop or short-circuit a range under load; treating the
    first error as the final word would lose history the caller never
    retries. Back off (2s, 5s…) and retry before surfacing failure.
    """
    import time

    last_exc: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            return fetch_events(contract, event_name, start, end)
        except Exception as exc:  # noqa: BLE001 — transient RPC errors expected on shared egress
            last_exc = exc
            logger.warning("eth_getLogs %s [%s-%s] failed (attempt %d): %s", event_name, start, end, attempt + 1, exc)
            time.sleep(min(30, 2 * (attempt + 1)))
    raise last_exc  # type: ignore[misc]


def sync_contract(name: str, *, max_blocks: int | None = None) -> int:
    """Process new EVM-lane events for one contract. Returns events handled.

    Read-only backfill for EVM-lane history the native scan cannot see.
    Idempotent via ProcessedEvent (tx_hash, log_index).

    Cursor discipline is per 9k chunk (not per-whole-range): each chunk's
    events are fully applied, then the cursor commits to that chunk's end.
    A flaky RPC, a handler failure or a boot timeout can therefore only
    lose/redo one small chunk — never skip history wholesale again.
    """
    from integrations.qorechain.events import MAX_BLOCK_RANGE

    contract = _contract(name)
    if contract is None:
        logger.warning("contract %s not deployed — skipping", name)
        return 0

    w3 = get_evm_client()
    latest = w3.eth.block_number
    # Index only up to a few blocks behind the tip: public RPC replicas can
    # lag slightly, and a receipt's block may not yet be visible to a lagging
    # replica's eth_blockNumber — indexing to the tip would skip events.
    latest = max(0, latest - HEAD_LAG_BLOCKS)
    cursor, _ = IndexerCursor.objects.get_or_create(
        contract_name=name, defaults={"contract_address": contract.address, "last_processed_block": 0}
    )
    if cursor.contract_address and cursor.contract_address != contract.address:
        # Contract redeployed: start from its deployment block. (A blank
        # address must NOT clobber the from-block seed_from_chain set.)
        cursor.contract_address = contract.address
        cursor.last_processed_block = max(0, latest - 50_000)
        cursor.save(update_fields=["contract_address", "last_processed_block", "updated_at"])

    if cursor.last_processed_block == 0:
        cursor.last_processed_block = max(0, latest - 50_000)

    start = cursor.last_processed_block + 1
    if start > latest:
        return 0
    if max_blocks:
        latest = min(latest, start + max_blocks - 1)

    handled = 0
    chunk_start = start
    while chunk_start <= latest:
        chunk_end = min(chunk_start + MAX_BLOCK_RANGE - 1, latest)
        chunk_failed = False
        for event_name in EVENTS.get(name, []):
            try:
                fetched = _fetch_chunk_with_retry(contract, event_name, chunk_start, chunk_end)
            except Exception:
                # Chunk-level RPC failure: stop here; the cursor stays at the
                # previous chunk end and a later run retries this chunk whole.
                chunk_failed = True
                logger.exception("chunk %s [%s-%s] fetch exhausted retries", event_name, chunk_start, chunk_end)
                break
            for event in fetched:
                handler = HANDLERS.get((name, event_name))
                try:
                    # The processed-event record and the projection commit
                    # together: a handler failure rolls back the record so
                    # the event is retried.
                    with transaction.atomic():
                        _, created = ProcessedEvent.objects.get_or_create(
                            tx_hash=event.tx_hash,
                            log_index=event.log_index,
                            defaults={
                                "contract_name": name,
                                "event_name": event_name,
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
                    # Handler failure: rollback happened atomically; do NOT
                    # advance into this chunk for this event type — stop the
                    # chunk and let the next run redo it from its start.
                    chunk_failed = True
                    logger.exception("handler failed for %s.%s (%s)", name, event_name, event.key)
                    break
            if chunk_failed:
                break
        if chunk_failed:
            # Cursor remains at the previous committed chunk end.
            logger.warning("chunk [%s-%s] for %s failed; cursor held at %s", chunk_start, chunk_end, name, cursor.last_processed_block)
            return handled
        cursor.last_processed_block = chunk_end
        cursor.save(update_fields=["last_processed_block", "updated_at"])
        chunk_start = chunk_end + 1
    return handled


def sync_evm_backfill(*, max_blocks: int | None = None, max_rounds: int = 15, include_legacy: bool = False) -> dict:
    """Catch up every contract's EVM-lane history (read-only backfill).

    Loops until no cursor advances further; a single pass caps at
    ``max_blocks`` per contract (public RPC limits ``eth_getLogs``). One
    contract's RPC failure must not abort the whole sync or the demo boot
    seed — other contracts continue and callers can retry (Render boot
    deploys have flaky shared egress; 429s are common).
    """
    names = list(CONTRACTS) + (list(LEGACY_CONTRACTS) if include_legacy else [])
    results: dict = {name: 0 for name in names}
    for _ in range(max_rounds):
        before = {c.contract_name: c.last_processed_block for c in IndexerCursor.objects.all()}
        for name in names:
            try:
                results[name] += sync_contract(name, max_blocks=max_blocks)
            except Exception:
                logger.exception("sync failed for %s (RPC unavailable?)", name)
        after = {c.contract_name: c.last_processed_block for c in IndexerCursor.objects.all()}
        if after == before:
            break
    return results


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
        handled = sync_native_calls(max_blocks=max_blocks)
        # Repair escrows that exist on chain but not in the projection, e.g.
        # v11 deposit purchases whose internal vault call emits no native
        # event, or rows predating a builder. Cheap (one escrowCount read)
        # and idempotent; never let a chain hiccup fail the sync.
        try:
            reconcile_escrows_from_chain()
        except Exception:
            logger.exception("escrow reconciliation failed (chain read?)")
        return {"NativeCalls": handled}
    except Exception:
        logger.exception("native sync failed (REST unavailable?)")
        return {"NativeCalls": 0}


def sync_all(*, max_blocks: int | None = None, **_ignored) -> dict:
    """Catch up the projection — native lane only (live refresh path).

    This is the sole ingestion path for live activity. Historical EVM-lane
    backfill lives in :func:`sync_evm_backfill` (used by ``seed_from_chain``
    on fresh databases). Legacy keyword arguments from the old EVM
    signature (``max_rounds``, ``include_legacy``, ``run_native_first``)
    are accepted and ignored so existing callers keep working.
    """
    return sync_all_native(max_blocks=max_blocks)
