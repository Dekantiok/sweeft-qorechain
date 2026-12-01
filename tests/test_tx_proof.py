"""Receipt proof page: hash normalization for native txs.

The AI-buyer confirm step lowercases the wallet's bare native hash, and
wallets/users paste 0x-prefixed variants. The proof lookup must strip the
prefix and retry case variants instead of rendering an empty page.

Run with: python manage.py test tests.test_tx_proof
"""

from __future__ import annotations

from unittest import mock

from django.test import TestCase


class TxProofNormalizationTests(TestCase):
    def _get(self, tx_hash):
        return self.client.get(f"/proof/tx/{tx_hash}/")

    def test_lowercase_bare_native_hash_renders_record(self):
        payload = {"tx_response": {"code": 0}, "tx": {"body": {"messages": []}}}
        with mock.patch(
            "apps.blockchain.views_proof._cosmos_tx", return_value=payload
        ) as fetch:
            r = self._get("aa" * 32)
        self.assertEqual(r.status_code, 200)
        fetch.assert_called_once_with("aa" * 32)
        self.assertContains(r, "Native-lane record")

    def test_prefixed_hash_is_stripped_before_lookup(self):
        with mock.patch(
            "apps.blockchain.views_proof._cosmos_tx", return_value=None
        ) as fetch:
            with mock.patch(
                "apps.blockchain.views_proof._evm_tx", return_value=None
            ):
                r = self._get("0x" + "BB" * 32)
        self.assertEqual(r.status_code, 200)
        # Cosmos tried bare (exact, then case variants); EVM tried 0x form.
        self.assertEqual(fetch.call_args_list[0].args, ("BB" * 32,))

    def test_case_variants_are_retried(self):
        calls = []

        def fake_fetch(h):
            calls.append(h)
            return {"tx_response": {"code": 0}, "tx": {"body": {"messages": []}}} if h == "CC" * 32 else None

        with mock.patch("apps.blockchain.views_proof._cosmos_tx", side_effect=fake_fetch):
            r = self._get("cc" * 32)
        self.assertEqual(r.status_code, 200)
        self.assertIn("cc" * 32, calls)
        self.assertIn("CC" * 32, calls)
        self.assertContains(r, "Native-lane record")
