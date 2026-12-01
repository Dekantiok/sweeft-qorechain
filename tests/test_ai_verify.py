"""AI-buyer tx verification: native read via the shared login-tx reader.

The confirm step must accept a committed native purchase even when the
REST gateway is unreachable from the app host (consensus RPC fallback),
and must keep crediting only the connected wallet's own txs.

Run with: python manage.py test tests.test_ai_verify
"""

from __future__ import annotations

from unittest import mock

from django.test import TestCase

from apps.ai.views import _tx_verification_error
from apps.participants.models import Participant


def _native_ok(sender: str, code: int = 0) -> dict:
    return {
        "tx": {"body": {"messages": [{"@type": "/qorechain.crossvm.v1.MsgCrossVMCall", "sender": sender}]}},
        "tx_response": {"txhash": "AA" * 32, "code": code},
    }


class TxVerificationTests(TestCase):
    def setUp(self):
        self.buyer = Participant.objects.create(
            display_name="Buyer", evm_address="0xbuyer", qor_address="qor1buyer"
        )

    def test_native_success_accepts_own_tx(self):
        with mock.patch(
            "apps.participants.wallet._fetch_login_tx",
            return_value=_native_ok("qor1buyer"),
        ):
            self.assertIsNone(_tx_verification_error("AA" * 32, self.buyer))

    def test_native_success_attenuates_to_rpc_shape(self):
        # Consensus-RPC fallback normalises unknown messages to @type only:
        # no sender info means no sender check, but existence+code still hold.
        data = {
            "tx": {"body": {"messages": [{"@type": "/qorechain.crossvm.v1.MsgCrossVMCall"}]}},
            "tx_response": {"txhash": "AA" * 32, "code": 0},
        }
        with mock.patch(
            "apps.participants.wallet._fetch_login_tx", return_value=data
        ):
            self.assertIsNone(_tx_verification_error("AA" * 32, self.buyer))

    def test_native_failure_code_is_reported(self):
        with mock.patch(
            "apps.participants.wallet._fetch_login_tx",
            return_value=_native_ok("qor1buyer", code=14),
        ):
            err = _tx_verification_error("AA" * 32, self.buyer)
        self.assertIn("code 14", err)

    def test_foreign_sender_is_rejected(self):
        with mock.patch(
            "apps.participants.wallet._fetch_login_tx",
            return_value=_native_ok("qor1someoneelse"),
        ):
            err = _tx_verification_error("AA" * 32, self.buyer)
        self.assertIn("not sent by your wallet", err)

    def test_unreadable_chain_reports_read_error(self):
        from apps.participants.wallet import _ChainReadError

        with mock.patch(
            "apps.participants.wallet._fetch_login_tx",
            side_effect=_ChainReadError("rest boom; rpc boom"),
        ):
            with mock.patch(
                "integrations.qorechain.client.get_evm_client",
                side_effect=RuntimeError("evm down"),
            ):
                err = _tx_verification_error("AA" * 32, self.buyer)
        self.assertIn("could not be verified", err)
        self.assertIn("rest boom", err)
