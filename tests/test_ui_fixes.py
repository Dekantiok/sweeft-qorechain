"""UI regression tests: dispute visibility, title projection, button states.

Run: .venv/bin/python manage.py test tests.test_ui_fixes
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.test import TestCase


class DisputeVisibilityTests(TestCase):
    def _setup(self):
        from apps.commerce.models import Order
        from apps.escrow.models import Escrow
        from apps.participants.models import Participant

        self.buyer = Participant.objects.create(
            evm_address="0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", qor_address="qor1buyer"
        )
        self.seller = Participant.objects.create(
            evm_address="0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb", qor_address="qor1seller"
        )
        order = Order.objects.create(
            reference="SW-000001",
            buyer=self.buyer,
            seller=self.seller,
            quantity=1,
            unit_price_uqor=100_000_000,
            total_uqor=100_000_000,
            state=Order.State.FUNDED,
        )
        from datetime import datetime, timedelta

        self.escrow = Escrow.objects.create(
            order=order,
            on_chain_id=1,
            buyer=self.buyer,
            seller=self.seller,
            amount_uqor=100_000_000,
            delivery_deadline=datetime.now() + timedelta(days=1),
            state=Escrow.State.FUNDED,
        )

    def test_third_party_sees_no_dispute_button(self):
        """A connected wallet that is neither party must not see Raise dispute."""
        self._setup()
        response = self.client.get("/escrow/1/")
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertNotIn('id="dispute-button" class', content)
        self.assertIn("Only this escrow", content)

    def test_buyer_sees_dispute_button(self):
        """The buyer (and seller) see the Raise dispute button."""
        self._setup()
        session = self.client.session
        session["wallet_account"] = {"evm": "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
        session.save()
        response = self.client.get("/escrow/1/")
        self.assertContains(response, "dispute-button")
        self.assertContains(response, "Raise dispute")

    def test_confirmed_escrow_hides_confirm_button(self):
        """After receipt, confirm is replaced with a done badge."""
        from apps.escrow.models import Escrow

        self._setup()
        self.escrow.state = Escrow.State.RELEASE_ELIGIBLE
        self.escrow.save(update_fields=["state", "updated_at"])
        session = self.client.session
        session["wallet_account"] = {"evm": "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
        session.save()
        with patch(
            "apps.escrow.views.escrow_state",
            return_value={
                "status": 1,
                "amount_wei": 10**20,
                "confirmed": True,
                "delivered": True,
                "attested": True,
                "release_eligible": True,
            },
        ):
            response = self.client.get("/escrow/1/")
        self.assertContains(response, "Receipt confirmed")
        self.assertNotContains(response, "id=\"confirm-button\"")


class MetadataResolutionTests(TestCase):
    def test_local_metadata_short_circuits_fetch(self):
        """Indexer resolves a fresh listing title from local disk, no HTTP."""
        from apps.blockchain.services.projections import _fetch_verified_metadata

        with tempfile.TemporaryDirectory() as tmp:
            import json
            import hashlib
            from django.conf import settings

            meta = {"title": "My test item", "description": "d"}
            raw = json.dumps(meta, sort_keys=True).encode()
            digest = hashlib.sha256(raw).hexdigest()
            d = Path(tmp) / "listing-metadata"
            d.mkdir()
            (d / f"{digest}.json").write_bytes(raw)
            with patch.object(settings, "MEDIA_ROOT", tmp):
                got = _fetch_verified_metadata(
                    "http://unreachable.example/x.json", "0x" + digest
                )
            self.assertEqual(got.get("title"), "My test item")


class DashboardMineTests(TestCase):
    def test_connected_user_sees_mine_by_default(self):
        """Logged-in dashboard defaults to the user's rows; all-toggle exists."""
        session = self.client.session
        session["wallet_account"] = {"evm": "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}
        session.save()
        response = self.client.get("/dashboard/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Your activity")
        self.assertContains(response, "Show all activity")
