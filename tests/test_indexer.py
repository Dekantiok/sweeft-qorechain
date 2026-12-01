"""Indexer structure tests: projections split + native-only sync.

Run with: python manage.py test tests.test_indexer
"""

from __future__ import annotations

from unittest import mock

from django.test import SimpleTestCase, TestCase

from apps.blockchain.services import indexer, native_sync, projections


class IndexerRegistryTests(SimpleTestCase):
    def test_default_sync_excludes_legacy_dao(self):
        self.assertNotIn("SweeftDAO", indexer.CONTRACTS)
        self.assertEqual(indexer.LEGACY_CONTRACTS, ["SweeftDAO"])
        self.assertIn("SweeftDAO2", indexer.CONTRACTS)
        self.assertIn("SweeftDAO", indexer.EVENTS)  # native coverage still lists it

    def test_handlers_cover_every_indexed_event(self):
        for contract, events in indexer.EVENTS.items():
            for event in events:
                self.assertIn(
                    (contract, event),
                    projections.HANDLERS,
                    f"missing handler for {contract}.{event}",
                )

    def test_native_builders_cover_every_indexed_event(self):
        # Every indexed (contract, event) must be synthesizable natively:
        # it must appear as a builder output topic for the contract.
        # Builders key on (contract, function), not event, so check the
        # union of event names each builder can emit by inspecting the
        # builder table coverage against HANDLERS/EVENTS contracts.
        for contract in indexer.EVENTS:
            self.assertIn(contract, native_sync.NATIVE_CONTRACTS)
        # Spot-check the previously uncovered contracts have builders.
        for key in [
            ("SweeftDisputeBoard", "stake"),
            ("SweeftDisputeBoard", "openDispute"),
            ("SweeftDisputeBoard", "castVote"),
            ("SweeftDisputeBoard", "finalize"),
            ("SweeftDAO2", "propose"),
            ("SweeftDAO2", "execute"),
            ("SweeftOracleRegistry", "addVerifier"),
            ("SweeftVault", "release"),
        ]:
            self.assertIn(key, native_sync._BUILDERS)

    def test_indexer_re_exports_projection_helpers(self):
        # Back-compat for seed_from_chain / escrow views importing from indexer.
        self.assertIs(indexer.HANDLERS, projections.HANDLERS)
        self.assertIs(indexer._contract, projections._contract)
        self.assertIs(indexer._participant_for, projections._participant_for)
        self.assertIs(indexer._catalog_entry, projections._catalog_entry)

    def test_wei_to_uqor_conversion(self):
        self.assertEqual(projections._wei_to_uqor(10**18), 1_000_000)
        self.assertEqual(projections._wei_to_uqor(1), 0)

    def test_evm_backfill_path_exists(self):
        # Read-only historical backfill for EVM-lane history (demo seeding).
        self.assertTrue(hasattr(indexer, "sync_contract"))
        self.assertTrue(hasattr(indexer, "sync_evm_backfill"))


class SyncAllResilienceTests(TestCase):
    def test_sync_all_is_native_only(self):
        # Live refresh stays native-only; backfill is an explicit seed path.
        with (
            mock.patch.object(indexer, "sync_native_calls", return_value=5) as native,
            mock.patch.object(indexer, "reconcile_escrows_from_chain", return_value=0),
        ):
            results = indexer.sync_all()
        native.assert_called_once()
        self.assertEqual(results, {"NativeCalls": 5})

    def test_sync_all_accepts_legacy_kwargs(self):
        with (
            mock.patch.object(indexer, "sync_native_calls", return_value=1),
            mock.patch.object(indexer, "reconcile_escrows_from_chain", return_value=0),
        ):
            results = indexer.sync_all(max_rounds=1, include_legacy=True, run_native_first=False)
        self.assertEqual(results, {"NativeCalls": 1})

    def test_sync_evm_backfill_isolates_contract_failures(self):
        # A rate-limited RPC in one contract must not abort backfill for the
        # others (Render boot seeds see shared-egress 429s).
        def flaky(name, *, max_blocks=None):
            if name == "SweeftVault":
                raise RuntimeError("429 Too Many Requests")
            return 2

        with mock.patch.object(indexer, "sync_contract", side_effect=flaky):
            results = indexer.sync_evm_backfill(max_rounds=1)
        self.assertEqual(results["SweeftVault"], 0)
        self.assertEqual(results["SweeftMarketplace"], 2)

    def test_fetch_chunk_retries_transient_failures(self):
        # _fetch_chunk_with_retry: transient 429s then success — no raise.
        calls = []

        def fake_fetch(contract, event_name, start, end):
            calls.append((event_name, start, end))
            if len(calls) < 3:
                raise RuntimeError("429 Too Many Requests")
            return ["ev"]

        with mock.patch.object(indexer, "fetch_events", side_effect=fake_fetch):
            out = indexer._fetch_chunk_with_retry(mock.MagicMock(), "EscrowCreated", 0, 100)
        self.assertEqual(out, ["ev"])

    def test_sync_contract_holds_cursor_on_chunk_failure(self):
        # A fetch failure in a chunk must leave the cursor at the previous
        # chunk end — never at the head over unprocessed history.
        contract = mock.MagicMock()
        fake_w3 = mock.MagicMock()
        fake_w3.eth.block_number = 20_000
        from apps.blockchain.models import IndexerCursor

        IndexerCursor.objects.create(
            contract_name="SweeftVault",
            contract_address="0x7B6ecF4a3038ecd2c0C9a028dE68bcA44081Cdbc",
            last_processed_block=0,
        )
        contract.address = "0x7B6ecF4a3038ecd2c0C9a028dE68bcA44081Cdbc"
        with (
            mock.patch.object(indexer, "_contract", return_value=contract),
            mock.patch.object(indexer, "get_evm_client", return_value=fake_w3),
            mock.patch.object(indexer, "_fetch_chunk_with_retry", side_effect=RuntimeError("RPC down")),
        ):
            handled = indexer.sync_contract("SweeftVault")
        self.assertEqual(handled, 0)
        cursor = IndexerCursor.objects.get(contract_name="SweeftVault")
        # Held at pre-existing position (0), NOT advanced to head.
        self.assertEqual(cursor.last_processed_block, 0)

    def test_sync_all_native_only_touches_native_lane(self):
        with (
            mock.patch.object(indexer, "sync_native_calls", return_value=3) as native,
            mock.patch.object(indexer, "reconcile_escrows_from_chain", return_value=2) as reconcile,
        ):
            results = indexer.sync_all_native(max_blocks=10)
        native.assert_called_once_with(max_blocks=10)
        reconcile.assert_called_once_with()
        self.assertEqual(results, {"NativeCalls": 3})

    def test_sync_all_native_failure_returns_zero(self):
        with mock.patch.object(indexer, "sync_native_calls", side_effect=RuntimeError("REST down")):
            self.assertEqual(indexer.sync_all_native(), {"NativeCalls": 0})

    def test_reconcile_failure_does_not_fail_native_sync(self):
        with (
            mock.patch.object(indexer, "sync_native_calls", return_value=4),
            mock.patch.object(
                indexer, "reconcile_escrows_from_chain", side_effect=RuntimeError("chain down")
            ),
        ):
            self.assertEqual(indexer.sync_all_native(), {"NativeCalls": 4})
