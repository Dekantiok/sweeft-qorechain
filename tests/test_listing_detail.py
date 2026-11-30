"""Listing HTML detail regression: wallet sessions are dicts, not strings.

Run with: python manage.py test tests.test_listing_detail
"""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from apps.marketplace.models import Listing
from apps.participants.models import Participant


class ListingDetailTests(TestCase):
    def setUp(self):
        self.seller = Participant.objects.create(
            display_name="Seller", evm_address="0xseller", qor_address="qor1seller"
        )
        self.listing = Listing.objects.create(
            on_chain_id=42,
            seller=self.seller,
            title="Desk lamp",
            description="Brass lamp",
            price_uqor=50_000,
            quantity=1,
            status=Listing.Status.ACTIVE,
            metadata_hash="0x" + "cd" * 32,
        )

    def _login(self, participant):
        session = self.client.session
        session["wallet_account"] = {
            "evm": participant.evm_address,
            "qor": participant.qor_address,
            "method": "evm",
        }
        session.save()

    def test_detail_renders_anonymous(self):
        r = self.client.get("/marketplace/42/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Desk lamp")

    def test_detail_renders_with_stranger_wallet(self):
        stranger = Participant.objects.create(
            display_name="Stranger", evm_address="0xstranger"
        )
        self._login(stranger)
        r = self.client.get("/marketplace/42/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Desk lamp")

    def test_detail_renders_with_seller_wallet(self):
        self._login(self.seller)
        r = self.client.get("/marketplace/42/")
        self.assertEqual(r.status_code, 200)

    def test_detail_404_unknown_id(self):
        self.assertEqual(self.client.get("/marketplace/999/").status_code, 404)
