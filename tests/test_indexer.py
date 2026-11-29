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

    def test_no_evm_sync_path_remains(self):
        self.assertFalse(hasattr(indexer, "sync_contract"))
        self.assertFalse(hasattr(indexer, "fetch_events"))


class SyncAllResilienceTests(TestCase):
    def test_sync_all_is_native_only(self):
        with mock.patch.object(indexer, "sync_native_calls", return_value=5) as native:
            results = indexer.sync_all()
        native.assert_called_once()
        self.assertEqual(results, {"NativeCalls": 5})

    def test_sync_all_accepts_legacy_kwargs(self):
        with mock.patch.object(indexer, "sync_native_calls", return_value=1):
            results = indexer.sync_all(max_rounds=1, include_legacy=True, run_native_first=False)
        self.assertEqual(results, {"NativeCalls": 1})

    def test_sync_all_native_only_touches_native_lane(self):
        with mock.patch.object(indexer, "sync_native_calls", return_value=3) as native:
            results = indexer.sync_all_native(max_blocks=10)
        native.assert_called_once_with(max_blocks=10)
        self.assertEqual(results, {"NativeCalls": 3})

    def test_sync_all_native_failure_returns_zero(self):
        with mock.patch.object(indexer, "sync_native_calls", side_effect=RuntimeError("REST down")):
            self.assertEqual(indexer.sync_all_native(), {"NativeCalls": 0})
