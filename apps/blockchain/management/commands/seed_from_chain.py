"""Management command: seed the local projection from chain (demo bootstrap).

Sets each contract cursor to `--from-block` (default: the current stack's
deployment block) and runs the full indexer sync. Idempotent: processed
events are deduplicated by (tx_hash, log_index), so re-running only fetches
new blocks. This is how a fresh demo database (sqlite, no history) gets its
marketplace listings and escrows on first boot.

Usage:
    python manage.py seed_from_chain --from-block 10773353
"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.blockchain.services.indexer import CONTRACTS, sync_all


class Command(BaseCommand):
    help = "Bootstrap the projection from a chain block (fresh demo DBs)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--from-block",
            type=int,
            required=True,
            help="Block to start indexing from (deployment block of the current stack)",
        )
        parser.add_argument(
            "--retries",
            type=int,
            default=3,
            help="Retry the sync this many times with backoff (demo boot RPCs are flaky)",
        )

    def handle(self, *args, **options):
        from apps.blockchain.models import IndexerCursor

        from_env = __import__("os").getenv("SWEEFT_INDEX_FROM_BLOCK")
        from_block = options["from_block"]
        if from_env and int(from_env) != from_block:
            self.stdout.write(
                self.style.WARNING(
                    f"SWEEFT_INDEX_FROM_BLOCK={from_env} differs from --from-block={from_block}; "
                    "using --from-block"
                )
            )

        # Fail loudly on missing addresses: a demo with no contracts
        # configured would otherwise boot with an empty marketplace.
        from integrations.qorechain.contracts import ADDRESS_ENV, contract_address

        missing = [ADDRESS_ENV[name] for name in CONTRACTS if not contract_address(name)]
        if missing:
            from django.core.management.base import CommandError

            raise CommandError(
                "seed_from_chain: no address configured for "
                + ", ".join(sorted(set(missing)))
                + " — set them in the environment (see render.yaml)"
            )

        # Native-lane ingestion uses a single Cosmos-block cursor; the old
        # per-contract EVM cursors no longer exist.
        from apps.blockchain.services.native_sync import NATIVE_CURSOR

        cursor, _ = IndexerCursor.objects.get_or_create(contract_name=NATIVE_CURSOR)
        cursor.last_processed_block = min(cursor.last_processed_block or 0, from_block)
        if cursor.last_processed_block < from_block:
            cursor.last_processed_block = from_block
        cursor.save(update_fields=["last_processed_block", "updated_at"])
        self.stdout.write(f"cursor {NATIVE_CURSOR:24s} -> {from_block}")

        import time

        results: dict = {}
        total = 0
        attempts = max(1, options["retries"])
        for attempt in range(1, attempts + 1):
            try:
                results = sync_all()
                total = sum(results.values())
            except Exception as exc:  # RPC down or rate-limited: back off, retry
                results, total = {}, 0
                self.stdout.write(self.style.WARNING(f"attempt {attempt}: sync raised {exc}"))
            if total > 0:
                break
            if attempt < attempts:
                delay = min(60, attempt * 15)
                self.stdout.write(
                    self.style.WARNING(
                        f"attempt {attempt}: 0 events handled, retrying in {delay}s"
                    )
                )
                time.sleep(delay)
        for name, count in results.items():
            self.stdout.write(f"{name:24s} {count} event(s) handled")
        if total == 0:
            try:
                from integrations.qorechain.client import get_evm_client

                head = get_evm_client().eth.block_number
            except Exception:
                head = "unknown"
            self.stdout.write(
                self.style.ERROR(
                    f"WARNING: seed handled 0 events (chain head {head}) — "
                    "the demo will be empty. Check RPC reachability and "
                    "SWEEFT_INDEX_FROM_BLOCK, then redeploy."
                )
            )

        # Backfill display titles for demo fixture listings whose placeholder
        # URIs can never verify: chain URI basename -> catalog entry.
        from apps.blockchain.services.indexer import _catalog_entry
        from apps.marketplace.models import Listing

        backfilled = 0
        for listing in Listing.objects.filter(title__startswith="Listing #"):
            try:
                from apps.blockchain.services.indexer import _contract

                contract = _contract("SweeftMarketplace")
                if contract is None:
                    break
                on_chain = contract.functions.getListing(listing.on_chain_id).call()
                entry = _catalog_entry(on_chain[4])
                if entry.get("title"):
                    listing.title = entry["title"]
                    if entry.get("description"):
                        listing.description = entry["description"]
                    listing.save(update_fields=["title", "description"])
                    backfilled += 1
            except Exception as exc:
                self.stdout.write(self.style.WARNING(f"title backfill skipped for #{listing.on_chain_id}: {exc}"))
        if backfilled:
            self.stdout.write(self.style.SUCCESS(f"backfilled {backfilled} demo listing title(s)"))

        self.stdout.write(self.style.SUCCESS(f"seed complete ({total} events)"))
