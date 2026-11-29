"""Management command: project native-lane (MsgCrossVMCall) calls."""

from django.core.management.base import BaseCommand

from apps.blockchain.services.native_sync import sync_native_calls


class Command(BaseCommand):
    help = (
        "Index new MsgCrossVMCall (native-lane) transactions for the Sweeft "
        "contracts into the local projection (idempotent)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--max-blocks", type=int, default=None, help="Limit the scan window")

    def handle(self, *args, **options):
        count = sync_native_calls(max_blocks=options["max_blocks"])
        self.stdout.write(f"NativeCalls {count} event(s) handled")
        self.stdout.write(self.style.SUCCESS("native sync complete"))
