"""Tests for GET /api/wallet/deposit-vault/ (vault address + qor identity).

Run with: python manage.py test tests.test_deposit_vault
"""

from django.test import TestCase
from unittest.mock import MagicMock, patch


class DepositVaultTests(TestCase):
    def _login(self, evm="0x1111111111111111111111111111111111111111"):
        session = self.client.session
        session["wallet_account"] = {"evm": evm, "qor": "qor1test", "method": "qorex"}
        session.save()

    def test_requires_wallet(self):
        r = self.client.get("/api/wallet/deposit-vault/?factory=0x1234567890123456789012345678901234567890")
        self.assertEqual(r.status_code, 401)

    def test_rejects_bad_factory(self):
        self._login()
        r = self.client.get("/api/wallet/deposit-vault/?factory=nope")
        self.assertEqual(r.status_code, 400)

    def test_returns_vault_and_qor(self):
        self._login()
        factory = MagicMock()
        factory.functions.vaultOf.return_value.call.return_value = (
            "0x2222222222222222222222222222222222222222"
        )
        with (
            patch("integrations.qorechain.client.get_evm_client") as get_w3,
            patch("integrations.qorechain.contracts_base.make_contract", return_value=factory),
        ):
            get_w3.return_value.to_checksum_address.side_effect = lambda x: x
            r = self.client.get(
                "/api/wallet/deposit-vault/?factory=0x3333333333333333333333333333333333333333"
            )
        self.assertEqual(r.status_code, 200, r.content[:200])
        body = r.json()
        self.assertEqual(body["vault"], "0x2222222222222222222222222222222222222222")
        # The whole point of the endpoint: a usable native identity, or an
        # explicit failure — never a silent empty string the client must guess.
        self.assertTrue(body["vault_qor"].startswith("qor1"), body)
        self.assertIn("vault_balance_wei", body)

    def test_zero_vault_still_returns_shape(self):
        self._login()
        factory = MagicMock()
        factory.functions.vaultOf.return_value.call.return_value = (
            "0x0000000000000000000000000000000000000000"
        )
        with patch("integrations.qorechain.client.get_evm_client") as get_w3:
            get_w3.return_value.to_checksum_address.side_effect = lambda x: x
            with patch("integrations.qorechain.contracts_base.make_contract", return_value=factory):
                r = self.client.get(
                    "/api/wallet/deposit-vault/?factory=0x3333333333333333333333333333333333333333"
                )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["vault_qor"], "")
