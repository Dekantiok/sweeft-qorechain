"""Demo-carrier endpoints must stay behind escrow-party auth.

The demo carrier signs and relays on behalf of the shipment, so triggering it
is a privileged (and gas-spending) action, not a public read.
"""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from apps.commerce.models import Order
from apps.escrow.models import Escrow
from apps.logistics.models import Shipment
from apps.participants.models import Participant


class LogisticsAuthTests(TestCase):
    def setUp(self):
        cache.clear()
        self.buyer = Participant.objects.create(
            display_name="Buyer", evm_address="0xlogbuyer", qor_address="qor1logb"
        )
        self.seller = Participant.objects.create(
            display_name="Seller", evm_address="0xlogseller", qor_address="qor1logs"
        )
        self.stranger = Participant.objects.create(
            display_name="Stranger", evm_address="0xlogstranger", qor_address="qor1logx"
        )
        order = Order.objects.create(
            buyer=self.buyer, seller=self.seller, unit_price_uqor=100, total_uqor=100
        )
        self.escrow = Escrow.objects.create(
            on_chain_id=91,
            order=order,
            buyer=self.buyer,
            seller=self.seller,
            amount_uqor=100_000,
            delivery_deadline=timezone.now() + timedelta(days=7),
        )
        self.shipment = Shipment.objects.create(
            escrow=self.escrow,
            tracking_number="LOG-TEST-1",
            carrier="demo",
            status="DELIVERED",
            simulated=True,
        )
        self.client = Client()

    def _login(self, participant):
        session = self.client.session
        session["wallet_account"] = {
            "evm": participant.evm_address,
            "qor": participant.qor_address,
            "method": "evm",
        }
        session.save()

    def test_carrier_attest_requires_wallet(self):
        r = self.client.post("/api/logistics/escrow/91/attest/", data="{}", content_type="application/json")
        self.assertEqual(r.status_code, 401)

    def test_carrier_attest_rejects_non_party(self):
        self._login(self.stranger)
        r = self.client.post("/api/logistics/escrow/91/attest/", data="{}", content_type="application/json")
        self.assertEqual(r.status_code, 403)

    def test_verification_payload_rejects_non_party(self):
        self._login(self.stranger)
        r = self.client.post(
            "/api/logistics/verification/payload/",
            data='{"escrow_id": "91"}',
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 403)

    def test_shipment_event_requires_wallet(self):
        r = self.client.post(
            f"/api/logistics/shipments/{self.shipment.pk}/events/",
            data='{"status": "DELIVERED"}',
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 401)

    def test_shipment_event_allows_escrow_party_when_unassigned(self):
        self._login(self.buyer)
        event = mock.MagicMock(status="DELIVERED")
        with mock.patch("apps.logistics.carriers.get_carrier") as get_carrier:
            get_carrier.return_value.advance.return_value = event
            r = self.client.post(
                f"/api/logistics/shipments/{self.shipment.pk}/events/",
                data='{"status": "DELIVERED"}',
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 200, r.content.decode()[:300])
        self.assertEqual(r.json()["status"], "DELIVERED")
