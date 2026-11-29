from unittest import mock

from django.test import TestCase


class VerifyPageTests(TestCase):
    def test_verify_page_renders_form_without_tx(self):
        resp = self.client.get("/verify/")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Public PQ verification")

    def test_verify_page_invalid_tx_does_not_500(self):
        resp = self.client.get("/verify/", {"tx": "0x" + "00" * 32})
        self.assertEqual(resp.status_code, 200)

    def test_verify_page_renders_decoded_events(self):
        """Regression: `e|dictsort:""` raised IndexError on any non-empty
        events list (Django _property_resolver does arg[0] on "")."""
        fake_result = {
            "tx_hash": "0x84faffae2324ba1ec62718a5ea5a35d1010398f039dfbf4266ac49bd06e45139",
            "kind": "release",
            "block": 10916420,
            "status": 1,
            "from": "0xbuyer",
            "to": "0xvault",
            "escrow_id": 1,
            "checks": {"buyer_ml_dsa_signature": True},
            "settlement": {
                "escrow_status": 2,
                "buyer": "0xbuyer",
                "seller": "0xseller",
                "recipients": {"seller": "0xseller", "seller_credit_wei": 98000},
            },
            "events": [
                {"type": "FundsReleased", "escrowId": "1", "seller": "0xseller", "amount": "100000"},
                {"type": "FeeCollected", "escrowId": "1", "amount": "2000"},
            ],
        }
        with mock.patch(
            "apps.blockchain.services.verify.verify_transaction", return_value=fake_result
        ):
            resp = self.client.get(
                "/verify/",
                {"tx": "0x84faffae2324ba1ec62718a5ea5a35d1010398f039dfbf4266ac49bd06e45139"},
            )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "FundsReleased")
        self.assertContains(resp, "escrowId")
        self.assertContains(resp, "FeeCollected")

    def test_verify_page_renders_event_without_optional_fields(self):
        fake_result = {
            "tx_hash": "0x" + "ab" * 32,
            "kind": "release",
            "block": 1,
            "status": 1,
            "from": "0xbuyer",
            "to": "0xvault",
            "checks": {},
            "settlement": None,
            "events": [{"type": "FundsReleased"}],
        }
        with mock.patch(
            "apps.blockchain.services.verify.verify_transaction", return_value=fake_result
        ):
            resp = self.client.get("/verify/", {"tx": "0x" + "ab" * 32})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "FundsReleased")

    def test_verify_route_named(self):
        from django.urls import reverse

        self.assertEqual(reverse("blockchain:verify"), "/verify/")
