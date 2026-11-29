"""Management command: native-lane-only sync (no eth_getLogs).

Runs the Cosmos-lane (MsgCrossVMCall) ingestion for every indexed Sweeft
contract. This is the only ingestion path.
"""

from django.core.management.base import BaseCommand

from apps.blockchain.services.indexer import sync_all_native


class Command(BaseCommand):
    help = "Index native-lane (MsgCrossVMCall) transactions only — no EVM eth_getLogs (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument("--max-blocks", type=int, default=None, help="Limit the scan window")

    def handle(self, *args, **options):
        results = sync_all_native(max_blocks=options["max_blocks"])
        for name, count in results.items():
            self.stdout.write(f"{name:24s} {count} event(s) handled")
        self.stdout.write(self.style.SUCCESS("native-only sync complete"))
