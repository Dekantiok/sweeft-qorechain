"""AI Buyer trial tests (find/prepare/confirm) — judge-wallet flow.

Run with: python manage.py test tests.test_ai_buyer
Chain reads (getListing status) are mocked; DB behavior (mandate caps,
self-buy refusal, PLANNED accounting) is exercised for real.
"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest import mock

from django.test import Client, TestCase
from django.utils import timezone

from apps.ai.models import AgentAction, Mandate
from apps.marketplace.models import Listing
from apps.participants.models import Participant


class AiBuyerTests(TestCase):
    def setUp(self):
        self.buyer = Participant.objects.create(
            display_name="Judge Buyer", evm_address="0xjudgebuyer", qor_address="qor1judgeb"
        )
        self.seller = Participant.objects.create(
            display_name="Seller", evm_address="0xsaseller", qor_address="qor1sas"
        )
        self.listing = Listing.objects.create(
            on_chain_id=77,
            seller=self.seller,
            title="Desk lamp",
            description="Brass lamp, warm light",
            price_uqor=50_000,  # 0.05 QOR
            quantity=1,
            status=Listing.Status.ACTIVE,
            metadata_hash="0x" + "cd" * 32,
        )
        self.expensive = Listing.objects.create(
            on_chain_id=78,
            seller=self.seller,
            title="Diamond watch",
            description="Shiny",
            price_uqor=500_000_000,  # 500 QOR
            quantity=1,
            status=Listing.Status.ACTIVE,
            metadata_hash="0x" + "ef" * 32,
        )
        self._login(self.client, self.buyer)

    def _login(self, client, participant):
        session = client.session
        session["wallet_account"] = {
            "evm": participant.evm_address,
            "qor": participant.qor_address,
            "method": "evm",
        }
        session.save()

    def _active_listing_mock(self, status=1):
        w3 = mock.MagicMock()
        w3.to_checksum_address.side_effect = lambda x: x
        market = mock.MagicMock()
        market.functions.getListing.return_value.call.return_value = [
            "0xsaseller", 50_000, 1, status, "uri", "0x" + "cd" * 32, 0, 0, "", 0
        ]
        return w3, market

    def test_find_requires_wallet(self):
        anon = Client()
        r = anon.post(
            "/api/ai/ai-buyer/find/",
            data=json.dumps({"query": "lamp"}),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 401)

    def test_find_sets_budget_and_filters_by_caps(self):
        r = self.client.post(
            "/api/ai/ai-buyer/find/",
            data=json.dumps(
                {"query": "lamp", "per_tx_qor": 0.10, "daily_qor": 0.50, "days": 7}
            ),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["mandate"]["per_tx_qor"] == 0.1)
        self.assertEqual(len(data["candidates"]), 1)
        self.assertTrue(data["candidates"][0]["within_caps"])

    def test_find_marks_over_cap_candidates(self):
        r = self.client.post(
            "/api/ai/ai-buyer/find/",
            data=json.dumps(
                {"query": "watch", "per_tx_qor": 0.10, "daily_qor": 0.50}
            ),
            content_type="application/json",
        )
        data = r.json()
        self.assertEqual(len(data["candidates"]), 1)
        self.assertFalse(data["candidates"][0]["within_caps"])

    def test_prepare_refuses_without_mandate(self):
        r = self.client.post(
            "/api/ai/ai-buyer/prepare/",
            data=json.dumps({"listing_id": 77}),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 402)

    def test_prepare_refuses_self_listing(self):
        Mandate.objects.create(
            owner=self.buyer, per_tx_limit_uqor=1_000_000,
            daily_limit_uqor=5_000_000, state=Mandate.State.ACTIVE,
            expires_at=timezone.now() + timedelta(days=7),
        )
        own = Listing.objects.create(
            on_chain_id=79, seller=self.buyer, title="My own lamp",
            price_uqor=1_000, status=Listing.Status.ACTIVE,
            metadata_hash="0x" + "ab" * 32,
        )
        r = self.client.post(
            "/api/ai/ai-buyer/prepare/",
            data=json.dumps({"listing_id": own.on_chain_id}),
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 403)

    def test_prepare_over_cap_refused(self):
        Mandate.objects.create(
            owner=self.buyer, per_tx_limit_uqor=10_000,  # 0.01 QOR
            daily_limit_uqor=50_000, state=Mandate.State.ACTIVE,
            expires_at=timezone.now() + timedelta(days=7),
        )
        r = self.client.post(
            "/api/ai/ai-buyer/prepare/",
            data=json.dumps({"listing_id": 77}),  # costs 0.05
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 402)

    def test_prepare_returns_wallet_spec_and_planned_action(self):
        Mandate.objects.create(
            owner=self.buyer, per_tx_limit_uqor=1_000_000,
            daily_limit_uqor=5_000_000, state=Mandate.State.ACTIVE,
            expires_at=timezone.now() + timedelta(days=7),
        )
        w3, market = self._active_listing_mock(status=1)
        with (
            mock.patch("integrations.qorechain.client.get_evm_client", return_value=w3),
            mock.patch("integrations.qorechain.contracts.contract_address", return_value="0x7843a4e21a3B73A53299A01322AB5367C6Af85E9"),
            mock.patch("integrations.qorechain.contracts_base.make_contract", return_value=market),
        ):
            r = self.client.post(
                "/api/ai/ai-buyer/prepare/",
                data=json.dumps({"listing_id": 77}),
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 200, r.content.decode()[:300])
        data = r.json()
        self.assertEqual(data["spec"]["fn"], "purchaseFromDeposit")
        # Non-payable split-fund: the spec funds via deposit vault, never tx value.
        self.assertIn("factory", data["spec"])
        self.assertIn("amount_uqor", data["spec"])
        self.assertEqual(data["spec"]["contract"], "SweeftMarketplace")
        action = AgentAction.objects.get(pk=data["action_id"])
        self.assertEqual(action.outcome, AgentAction.Outcome.PLANNED)
        self.assertEqual(action.payload["amount_uqor"], 50_000)

    def test_prepare_refuses_buyer_without_pq_key(self):
        Mandate.objects.create(
            owner=self.buyer, per_tx_limit_uqor=1_000_000,
            daily_limit_uqor=5_000_000, state=Mandate.State.ACTIVE,
            expires_at=timezone.now() + timedelta(days=7),
        )
        w3, market = self._active_listing_mock(status=1)
        with (
            mock.patch("integrations.qorechain.client.get_evm_client", return_value=w3),
            mock.patch("integrations.qorechain.contracts.contract_address", return_value="0x7843a4e21a3B73A53299A01322AB5367C6Af85E9"),
            mock.patch("integrations.qorechain.contracts_base.make_contract", return_value=market),
            mock.patch(
                "apps.participants.wallet._pqc_status_via_precompile",
                return_value={"registered": False, "possession_proven": False},
            ),
        ):
            r = self.client.post(
                "/api/ai/ai-buyer/prepare/",
                data=json.dumps({"listing_id": 77}),
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 409, r.content.decode()[:300])
        self.assertIn("ML-DSA-87", r.json()["error"])

    def test_prepare_accepts_buyer_with_proven_pq_key(self):
        Mandate.objects.create(
            owner=self.buyer, per_tx_limit_uqor=1_000_000,
            daily_limit_uqor=5_000_000, state=Mandate.State.ACTIVE,
            expires_at=timezone.now() + timedelta(days=7),
        )
        w3, market = self._active_listing_mock(status=1)
        with (
            mock.patch("integrations.qorechain.client.get_evm_client", return_value=w3),
            mock.patch("integrations.qorechain.contracts.contract_address", return_value="0x7843a4e21a3B73A53299A01322AB5367C6Af85E9"),
            mock.patch("integrations.qorechain.contracts_base.make_contract", return_value=market),
            mock.patch(
                "apps.participants.wallet._pqc_status_via_precompile",
                return_value={"registered": True, "possession_proven": True, "pubkey": "a2V5"},
            ),
        ):
            r = self.client.post(
                "/api/ai/ai-buyer/prepare/",
                data=json.dumps({"listing_id": 77}),
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 200, r.content.decode()[:300])

    def test_prepare_stale_sold_listing_corrected(self):
        Mandate.objects.create(
            owner=self.buyer, per_tx_limit_uqor=1_000_000,
            daily_limit_uqor=5_000_000, state=Mandate.State.ACTIVE,
            expires_at=timezone.now() + timedelta(days=7),
        )
        w3, market = self._active_listing_mock(status=2)  # sold on chain
        with (
            mock.patch("integrations.qorechain.client.get_evm_client", return_value=w3),
            mock.patch("integrations.qorechain.contracts.contract_address", return_value="0x7843a4e21a3B73A53299A01322AB5367C6Af85E9"),
            mock.patch("integrations.qorechain.contracts_base.make_contract", return_value=market),
        ):
            r = self.client.post(
                "/api/ai/ai-buyer/prepare/",
                data=json.dumps({"listing_id": 77}),
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 409)
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.status, Listing.Status.SOLD)

    def test_confirm_marks_executed(self):
        Mandate.objects.create(
            owner=self.buyer, per_tx_limit_uqor=1_000_000,
            daily_limit_uqor=5_000_000, state=Mandate.State.ACTIVE,
            expires_at=timezone.now() + timedelta(days=7),
        )
        action = AgentAction.objects.create(
            mandate=Mandate.objects.get(owner=self.buyer),
            action="ai_buyer.prepare",
            payload={"amount_uqor": 50_000},
            outcome=AgentAction.Outcome.PLANNED,
        )
        with mock.patch("apps.ai.views._tx_verification_error", return_value=None):
            r = self.client.post(
                "/api/ai/ai-buyer/confirm/",
                data=json.dumps(
                    {"action_id": action.pk, "tx_hash": "0x" + "aa" * 32}
                ),
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 200, r.content.decode()[:300])
        action.refresh_from_db()
        self.assertEqual(action.outcome, AgentAction.Outcome.EXECUTED)
        self.assertTrue(r.json()["proof_url"].startswith("/proof/tx/"))

    def test_confirm_rejects_unverified_tx(self):
        Mandate.objects.create(
            owner=self.buyer, per_tx_limit_uqor=1_000_000,
            daily_limit_uqor=5_000_000, state=Mandate.State.ACTIVE,
            expires_at=timezone.now() + timedelta(days=7),
        )
        action = AgentAction.objects.create(
            mandate=Mandate.objects.get(owner=self.buyer),
            action="ai_buyer.prepare",
            payload={"amount_uqor": 50_000},
            outcome=AgentAction.Outcome.PLANNED,
        )
        with mock.patch(
            "apps.ai.views._tx_verification_error",
            return_value="transaction not found on chain",
        ):
            r = self.client.post(
                "/api/ai/ai-buyer/confirm/",
                data=json.dumps(
                    {"action_id": action.pk, "tx_hash": "0x" + "ab" * 32}
                ),
                content_type="application/json",
            )
        self.assertEqual(r.status_code, 409)
        action.refresh_from_db()
        self.assertEqual(action.outcome, AgentAction.Outcome.PLANNED)
        self.assertEqual(action.tx_hash, "")

    def test_integrate_page_renders(self):
        r = self.client.get("/integrate/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "REST API")
        self.assertContains(r, "MCP")

    def test_judge_can_use_ai_buyer_more_than_once(self):
        """End-to-end envelope of the judge path, twice: budget → find →
        prepare (sign) → confirm, with daily-cap accounting across buys,
        and a third buy refused when it would breach the daily cap."""
        Mandate.objects.create(
            owner=self.buyer, per_tx_limit_uqor=200_000,  # 0.20
            daily_limit_uqor=300_000,                      # 0.30
            state=Mandate.State.ACTIVE,
            expires_at=timezone.now() + timedelta(days=7),
        )
        second = Listing.objects.create(
            on_chain_id=80, seller=self.seller, title="Second lamp",
            price_uqor=50_000, status=Listing.Status.ACTIVE,
            metadata_hash="0x" + "cd" * 32,  # matches the mocked on-chain hash
        )
        w3, market = self._active_listing_mock(status=1)

        def _prepare_and_confirm(listing_id):
            with (
                mock.patch("integrations.qorechain.client.get_evm_client", return_value=w3),
                mock.patch("integrations.qorechain.contracts.contract_address", return_value="0x7843a4e21a3B73A53299A01322AB5367C6Af85E9"),
                mock.patch("integrations.qorechain.contracts_base.make_contract", return_value=market),
            ):
                r = self.client.post(
                    "/api/ai/ai-buyer/prepare/",
                    data=json.dumps({"listing_id": listing_id}),
                    content_type="application/json",
                )
            self.assertEqual(r.status_code, 200, r.content.decode()[:300])
            prep = r.json()
            with mock.patch("apps.ai.views._tx_verification_error", return_value=None):
                r2 = self.client.post(
                    "/api/ai/ai-buyer/confirm/",
                    data=json.dumps(
                        {"action_id": prep["action_id"], "tx_hash": "0x" + "bb" * 32}
                    ),
                    content_type="application/json",
                )
            self.assertEqual(r2.status_code, 200, r2.content.decode()[:300])
            return r2.json()

        first = _prepare_and_confirm(77)
        self.assertIn("proof_url", first)
        second_buy = _prepare_and_confirm(second.on_chain_id)

        # Third buy would spend 0.15 > 0.30 daily cap (0.05+0.05 spent... adjust:
        # two buys spent 0.10; add expensive-enough cheap listing at 0.22.
        third = Listing.objects.create(
            on_chain_id=81, seller=self.seller, title="Third lamp",
            price_uqor=220_000, status=Listing.Status.ACTIVE,
            metadata_hash="0x" + "cc" * 32,
        )
        with (
            mock.patch("integrations.qorechain.client.get_evm_client", return_value=w3),
            mock.patch("integrations.qorechain.contracts.contract_address", return_value="0x7843a4e21a3B73A53299A01322AB5367C6Af85E9"),
            mock.patch("integrations.qorechain.contracts_base.make_contract", return_value=market),
        ):
            r3 = self.client.post(
                "/api/ai/ai-buyer/prepare/",
                data=json.dumps({"listing_id": third.on_chain_id}),
                content_type="application/json",
            )
        self.assertEqual(r3.status_code, 402)  # 0.10 spent + 0.22 > 0.30 daily

        # Per-tx cap still enforced independently of daily lookups.
        big = Listing.objects.create(
            on_chain_id=82, seller=self.seller, title="Watch",
            price_uqor=500_000, status=Listing.Status.ACTIVE,
            metadata_hash="0x" + "dd" * 32,
        )
        with (
            mock.patch("integrations.qorechain.client.get_evm_client", return_value=w3),
            mock.patch("integrations.qorechain.contracts.contract_address", return_value="0x7843a4e21a3B73A53299A01322AB5367C6Af85E9"),
            mock.patch("integrations.qorechain.contracts_base.make_contract", return_value=market),
        ):
            r4 = self.client.post(
                "/api/ai/ai-buyer/prepare/",
                data=json.dumps({"listing_id": big.on_chain_id}),
                content_type="application/json",
            )
        self.assertEqual(r4.status_code, 402)

        # Accounting invariant: exactly the two confirms are EXECUTED.
        self.assertEqual(
            AgentAction.objects.filter(
                outcome=AgentAction.Outcome.EXECUTED
            ).count(),
            2,
        )
