"""AI-buyer find serves only chain-active listings.

The DB lags the chain (especially after an ephemeral-DB rebuild), so the
picker must re-check its shortlist against the contract: sold rows are
healed in place and never offered, and the judge stops hitting
"no longer active on chain" at prepare time.

Run with: python manage.py test tests.test_ai_find_refresh
"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from apps.ai.models import Mandate
from apps.marketplace.models import Listing
from apps.participants.models import Participant


class FindRefreshTests(TestCase):
    def setUp(self):
        self.buyer = Participant.objects.create(
            display_name="Buyer", evm_address="0xbuyer", qor_address="qor1buyer"
        )
        self.seller = Participant.objects.create(
            display_name="Seller", evm_address="0xseller", qor_address="qor1seller"
        )
        Mandate.objects.create(
            owner=self.buyer, per_tx_limit_uqor=1_000_000,
            daily_limit_uqor=5_000_000, state=Mandate.State.ACTIVE,
            expires_at=timezone.now() + timedelta(days=7),
        )
        session = self.client.session
        session["wallet_account"] = {
            "evm": self.buyer.evm_address,
            "qor": self.buyer.qor_address,
            "method": "qorex",
        }
        session.save()
        self.live = Listing.objects.create(
            on_chain_id=201, seller=self.seller, title="Live lamp",
            price_uqor=50_000, quantity=1,
            status=Listing.Status.ACTIVE, metadata_hash="0x" + "cd" * 32,
        )
        self.stale = Listing.objects.create(
            on_chain_id=202, seller=self.seller, title="Sold lamp",
            price_uqor=60_000, quantity=1,
            status=Listing.Status.ACTIVE, metadata_hash="0x" + "ef" * 32,
        )

    def test_find_drops_chain_sold_listings_and_heals_them(self):
        market = mock.MagicMock()

        def get_listing(listing_id):
            call = mock.MagicMock()
            status = 1 if int(listing_id) == 201 else 2
            call.call.return_value = ["0xseller", 50_000, 1, status, "", b"\x00" * 32, 0, 0, "", 0]
            return call

        market.functions.getListing.side_effect = get_listing
        with (
            mock.patch("integrations.qorechain.client.get_evm_client"),
            mock.patch(
                "integrations.qorechain.contracts.contract_address",
                return_value="0xmarket",
            ),
            mock.patch(
                "integrations.qorechain.contracts_base.make_contract",
                return_value=market,
            ),
        ):
            r = self.client.post(
                "/api/ai/ai-buyer/find/",
                data=json.dumps({"query": "lamp"}),
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 200, r.content[:300])
        ids = [c["listing_id"] for c in r.json()["candidates"]]
        self.assertEqual(ids, [201])
        self.stale.refresh_from_db()
        self.assertEqual(self.stale.status, Listing.Status.SOLD)

    def test_find_serves_db_rows_when_chain_is_unreachable(self):
        with mock.patch(
            "integrations.qorechain.contracts.contract_address",
            return_value=None,
        ):
            r = self.client.post(
                "/api/ai/ai-buyer/find/",
                data=json.dumps({"query": "lamp"}),
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 200, r.content[:300])
        ids = sorted(c["listing_id"] for c in r.json()["candidates"])
        self.assertEqual(ids, [201, 202])
