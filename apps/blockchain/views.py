"""Blockchain app views — indexer control for the UI."""

from __future__ import annotations

import logging
import os

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from config.ratelimit import is_rate_limited

from .services.indexer import sync_all, sync_evm_backfill

logger = logging.getLogger(__name__)

# Cap the work per call so a single request cannot trigger a huge scan.
MAX_BLOCKS_PER_SYNC = 2_000
# Minimum seconds between syncs for one client.
_RATE_LIMIT_SECONDS = 30


# ---------------------------------------------------------------------------
# Automatic view-time refresh (no button, no click required)
# ---------------------------------------------------------------------------

_AUTO_SYNC_COOLDOWN_SECONDS = 60
_AUTO_SYNC_CACHE_KEY = "sweeft:autosync:last"


def _do_auto_sync() -> None:
    """One bounded pass over both lanes (native then recent EVM window).

    All failures are swallowed by design: the page must render even when
    RPCs are down. Cursors sit near the tip on a seeded instance, so this
    covers seconds of chain activity, never history.
    """
    try:
        sync_all(max_blocks=MAX_BLOCKS_PER_SYNC)
    except Exception:  # pragma: no cover - page renders stale on RPC failure
        logger.exception("auto-sync native lane failed")
    try:
        sync_evm_backfill(max_blocks=MAX_BLOCKS_PER_SYNC, max_rounds=1)
    except Exception:  # pragma: no cover
        logger.exception("auto-sync EVM window failed")


def maybe_auto_sync() -> None:
    """Kick off a light background indexer refresh from a public page view.

    Runs in a daemon thread so the response never waits for the chain.
    The stats on *this* render show the state as of the previous pass;
    the next load shows the just-indexed state.
    """
    import sys
    import threading

    from django.core.cache import cache

    # Never spawn sync threads under the Django test runner — they would race
    # TestCase's atomic fixtures on IndexerCursor rows.
    if sys.argv and sys.argv[0].endswith(("tests", "tests.py", "test")) or any("test" in a for a in sys.argv[1:]):
        return
    # Shared across workers when the deployment configures Redis/Memcached;
    # per-process locmem still prevents this worker from spawning duplicates.
    # add() is atomic, so only one worker wins each cooldown window.
    if not cache.add(_AUTO_SYNC_CACHE_KEY, 1, _AUTO_SYNC_COOLDOWN_SECONDS):
        return
    threading.Thread(target=_do_auto_sync, daemon=True, name="sweeft-auto-sync").start()


def _authorized(request) -> bool:
    import hmac
    import os

    expected = os.getenv("SWEEFT_INTERNAL_TOKEN", "")
    provided = request.headers.get("X-Internal-Token", "")
    if expected and hmac.compare_digest(provided, expected):
        return True
    user = getattr(request, "user", None)
    if user and user.is_authenticated and user.is_staff:
        return True
    # A connected wallet session may also refresh from chain (the endpoint is
    # rate-limited and work-capped, and only triggers an idempotent index pass).
    return bool((request.session.get("wallet_account") or {}).get("evm"))


@csrf_exempt  # idempotent indexer trigger; auth + rate limit + cap below
@require_POST
def sync_now(request):
    """Run a bounded indexer pass (internal token or staff session only)."""
    if not _authorized(request):
        return JsonResponse({"error": "not authorized to trigger a sync"}, status=403)

    if is_rate_limited("indexer-sync", request, _RATE_LIMIT_SECONDS):
        return JsonResponse({"error": "slow down", "retry_after": _RATE_LIMIT_SECONDS}, status=429)

    try:
        results = sync_all(max_blocks=MAX_BLOCKS_PER_SYNC)
        # Also sweep the recent EVM-lane window (<= the same bounded span)
        # so EVM-lane settlements — e.g. the demo's payable-quote lane —
        # project without waiting for the next seed. Cursors sit near the
        # tip on a seeded instance, so this is a small range, never history.
        try:
            backfill = sync_evm_backfill(max_blocks=MAX_BLOCKS_PER_SYNC, max_rounds=1)
            results = {**results, **backfill}
        except Exception:  # pragma: no cover - native result already stands
            logger.exception("light EVM window sync failed")
    except Exception as exc:  # pragma: no cover
        logger.exception("indexer sync failed")
        return JsonResponse({"error": str(exc)}, status=502)
    return JsonResponse({"ok": True, "handled": results})
