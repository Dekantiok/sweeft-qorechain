"""Tests for GET /api/marketplace/<id>/buy-check/ (purchase preflight).

Run with: python manage.py test tests.test_buy_check
"""

from unittest import mock

from django.test import TestCase

from apps.marketplace.models import Listing
from apps.participants.models import Participant


class BuyCheckTests(TestCase):
    def setUp(self):
        self.seller = Participant.objects.create(
            display_name="Seller", evm_address="0xseller", qor_address="qor1seller"
        )
        self.listing = Listing.objects.create(
            on_chain_id=31,
            seller=self.seller,
            title="Lamp",
            price_uqor=50_000,
            status=Listing.Status.ACTIVE,
            metadata_hash="0x" + "cd" * 32,
        )

    def _login(self, evm):
        session = self.client.session
        session["wallet_account"] = {"evm": evm, "qor": "qor1x", "method": "qorex"}
        session.save()

    def _chain(self, status=1, w3=None):
        market = mock.MagicMock()
        market.functions.getListing.return_value.call.return_value = [
            "0xseller", 50_000, 1, status, "uri", "0x" + "cd" * 32, 0, 0, "", 0,
        ]
        return market

    def test_missing_listing_404(self):
        self.assertEqual(self.client.get("/api/marketplace/999/buy-check/").status_code, 404)

    def test_self_buy_refused(self):
        self._login("0xseller")
        r = self.client.get("/api/marketplace/31/buy-check/")
        self.assertEqual(r.status_code, 403)
        self.assertIn("own listing", r.json()["error"])

    def test_active_listing_ok(self):
        self._login("0xbuyer")
        market = self._chain(status=1)
        with (
            mock.patch("integrations.qorechain.client.get_evm_client"),
            mock.patch("integrations.qorechain.contracts.contract_address", return_value="0xabc"),
            mock.patch("integrations.qorechain.contracts_base.make_contract", return_value=market),
        ):
            r = self.client.get("/api/marketplace/31/buy-check/")
        self.assertEqual(r.status_code, 200, r.content[:200])
        self.assertTrue(r.json()["ok"])

    def test_sold_on_chain_409_and_row_corrected(self):
        self._login("0xbuyer")
        market = self._chain(status=2)
        with (
            mock.patch("integrations.qorechain.client.get_evm_client"),
            mock.patch("integrations.qorechain.contracts.contract_address", return_value="0xabc"),
            mock.patch("integrations.qorechain.contracts_base.make_contract", return_value=market),
        ):
            r = self.client.get("/api/marketplace/31/buy-check/")
        self.assertEqual(r.status_code, 409)
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.status, Listing.Status.SOLD)

    def test_factory_mismatch_409(self):
        self._login("0xbuyer")
        market = self._chain(status=1)
        market.functions.depositFactory.return_value.call.return_value = (
            "0x000000000000000000000000000000000000dEaD"
        )
        with (
            mock.patch("integrations.qorechain.client.get_evm_client"),
            mock.patch("integrations.qorechain.contracts.contract_address", return_value="0xabc"),
            mock.patch("integrations.qorechain.contracts_base.make_contract", return_value=market),
        ):
            r = self.client.get("/api/marketplace/31/buy-check/")
        self.assertEqual(r.status_code, 409, r.content[:200])
        self.assertIn("deposit factory", r.json()["error"])

    def test_buyer_key_unregistered_409(self):
        self._login("0xbuyer")
        market = self._chain(status=1)
        market.functions.depositFactory.return_value.call.return_value = (
            "0xe40Ad347deFda0C18e1484cEeEA910439B9A9C9c"
        )
        with (
            mock.patch("integrations.qorechain.client.get_evm_client"),
            mock.patch("integrations.qorechain.contracts.contract_address", return_value="0xabc"),
            mock.patch("integrations.qorechain.contracts_base.make_contract", return_value=market),
            mock.patch(
                "apps.participants.wallet._pqc_status_via_precompile",
                return_value={"registered": False, "possession_proven": False},
            ),
        ):
            r = self.client.get("/api/marketplace/31/buy-check/")
        self.assertEqual(r.status_code, 409, r.content[:200])
        self.assertIn("ML-DSA-87", r.json()["error"])

    def test_buyer_key_proven_passes(self):
        self._login("0xbuyer")
        market = self._chain(status=1)
        market.functions.depositFactory.return_value.call.return_value = (
            "0xe40Ad347deFda0C18e1484cEeEA910439B9A9C9c"
        )
        with (
            mock.patch("integrations.qorechain.client.get_evm_client"),
            mock.patch("integrations.qorechain.contracts.contract_address", return_value="0xabc"),
            mock.patch("integrations.qorechain.contracts_base.make_contract", return_value=market),
            mock.patch(
                "apps.participants.wallet._pqc_status_via_precompile",
                # Exactly the shape the real helper returns (and what
                # qorsdk.fetch_pqc_status uses): possession_proven, not proven.
                return_value={"registered": True, "possession_proven": True, "pubkey": "a2V5"},
            ),
        ):
            r = self.client.get("/api/marketplace/31/buy-check/")
        self.assertEqual(r.status_code, 200, r.content[:200])
        self.assertEqual(r.json()["buyer_key"], {"registered": True, "proven": True})

    def test_buyer_key_registered_but_unproven_409(self):
        self._login("0xbuyer")
        market = self._chain(status=1)
        market.functions.depositFactory.return_value.call.return_value = (
            "0xe40Ad347deFda0C18e1484cEeEA910439B9A9C9c"
        )
        with (
            mock.patch("integrations.qorechain.client.get_evm_client"),
            mock.patch("integrations.qorechain.contracts.contract_address", return_value="0xabc"),
            mock.patch("integrations.qorechain.contracts_base.make_contract", return_value=market),
            mock.patch(
                "apps.participants.wallet._pqc_status_via_precompile",
                return_value={"registered": True, "possession_proven": False, "pubkey": "a2V5"},
            ),
        ):
            r = self.client.get("/api/marketplace/31/buy-check/")
        self.assertEqual(r.status_code, 409, r.content[:200])
        self.assertIn("registered but not proven", r.json()["error"])
        self.assertEqual(r.json()["buyer_key"], {"registered": True, "proven": False})
