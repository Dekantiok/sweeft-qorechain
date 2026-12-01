"""On-chain login proof tests (QoreX signAndBroadcast path).

A rotated ML-DSA-87 key cannot log in through QoreX's `signArbitrary`: that
path keeps signing with the pre-rotation key. The login therefore proves
possession with a one-uqor self-transfer whose memo carries the challenge
nonce. These tests pin the preparation and the on-chain checks.
"""

from __future__ import annotations

import base64
import json
import os
from datetime import datetime, timezone
from unittest import mock

from django.test import Client, SimpleTestCase, TestCase

from apps.participants import wallet as wallet_module

QOR = "qor1qlyzv77f0hxnt93zy299sdfgug2fpzqpr4lp8m"
TX_HASH = "AB" * 32


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _chain_tx(
    *,
    memo: str = "",
    code: int = 0,
    from_address: str = QOR,
    to_address: str = QOR,
    amount: str = "1",
    timestamp: str | None = None,
) -> dict:
    return {
        "tx": {
            "body": {
                "memo": memo,
                "messages": [
                    {
                        "@type": "/cosmos.bank.v1beta1.MsgSend",
                        "from_address": from_address,
                        "to_address": to_address,
                        "amount": [{"denom": "uqor", "amount": amount}],
                    }
                ],
            }
        },
        "tx_response": {
            "txhash": TX_HASH,
            "code": code,
            "height": "11073462",
            "timestamp": timestamp or _now_iso(),
        },
    }


class LoginTxPreparationTests(TestCase):
    def _challenge(self, client: Client) -> dict:
        response = client.get("/api/wallet/challenge/", {"address": QOR})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_prepares_one_uqor_self_send_with_nonce_memo(self):
        client = Client()
        challenge = self._challenge(client)

        response = client.post(
            "/api/wallet/login-tx/",
            data=json.dumps({}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["memo"], f"sweeft-login:{challenge['nonce']}")
        self.assertEqual(body["messages"][0]["typeUrl"], "/cosmos.bank.v1beta1.MsgSend")
        self.assertEqual(body["amount_uqor"], "1")
        self.assertEqual(body["gasLimit"], 200_000)

    def test_requires_a_challenge(self):
        response = Client().post(
            "/api/wallet/login-tx/",
            data=json.dumps({}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("challenge", response.json()["error"].lower())


class LoginTxVerificationTests(TestCase):
    def setUp(self):
        self.client = Client()
        response = self.client.get("/api/wallet/challenge/", {"address": QOR})
        self.assertEqual(response.status_code, 200)
        self.challenge = response.json()

    def _verify(self, tx_hash: str = TX_HASH) -> object:
        return self.client.post(
            "/api/wallet/verify/",
            data=json.dumps(
                {
                    "method": "qorex_tx",
                    "address": QOR,
                    "message": self.challenge["message"],
                    "tx_hash": tx_hash,
                }
            ),
            content_type="application/json",
        )

    def test_valid_self_send_logs_in(self):
        payload = _chain_tx(memo=f"sweeft-login:{self.challenge['nonce']}")
        with mock.patch.object(wallet_module, "_fetch_login_tx", return_value=payload):
            response = self._verify()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["ok"])
        self.assertEqual(response.json()["qor"], QOR)
        # Single use: the challenge is gone.
        with mock.patch.object(wallet_module, "_fetch_login_tx", return_value=payload):
            replay = self._verify()
        self.assertEqual(replay.status_code, 400)

    def test_wrong_memo_is_rejected_and_burns_the_challenge(self):
        payload = _chain_tx(memo="sweeft-login:someone-else")
        with mock.patch.object(wallet_module, "_fetch_login_tx", return_value=payload):
            response = self._verify()

        self.assertEqual(response.status_code, 401)
        self.assertIn("challenge", response.json()["error"].lower())
        # A definitive failure leaves no reusable challenge behind.
        with mock.patch.object(wallet_module, "_fetch_login_tx", return_value=payload):
            retry = self._verify()
        self.assertEqual(retry.status_code, 400)

    def test_failed_transaction_is_not_a_login(self):
        payload = _chain_tx(memo=f"sweeft-login:{self.challenge['nonce']}", code=14)
        with mock.patch.object(wallet_module, "_fetch_login_tx", return_value=payload):
            response = self._verify()

        self.assertEqual(response.status_code, 401)
        self.assertIn("code 14", response.json()["error"])

    def test_must_be_a_self_transfer(self):
        payload = _chain_tx(
            memo=f"sweeft-login:{self.challenge['nonce']}",
            to_address="qor1qllredukchkke7zm0fl5pqws6h4uk8ewd28m7v",
        )
        with mock.patch.object(wallet_module, "_fetch_login_tx", return_value=payload):
            response = self._verify()

        self.assertEqual(response.status_code, 401)

    def test_must_send_exactly_one_uqor(self):
        payload = _chain_tx(memo=f"sweeft-login:{self.challenge['nonce']}", amount="2")
        with mock.patch.object(wallet_module, "_fetch_login_tx", return_value=payload):
            response = self._verify()

        self.assertEqual(response.status_code, 401)

    def test_transient_chain_read_keeps_the_challenge_retryable(self):
        with mock.patch.object(
            wallet_module,
            "_fetch_login_tx",
            side_effect=wallet_module._ChainReadError("upstream timeout"),
        ):
            response = self._verify()

        self.assertEqual(response.status_code, 503)
        self.assertTrue(response.json()["retryable"])

        # The transaction is still there; a retry with a working read logs in.
        payload = _chain_tx(memo=f"sweeft-login:{self.challenge['nonce']}")
        with mock.patch.object(wallet_module, "_fetch_login_tx", return_value=payload):
            retry = self._verify()
        self.assertEqual(retry.status_code, 200, retry.content)

    def test_old_transaction_is_rejected(self):
        payload = _chain_tx(
            memo=f"sweeft-login:{self.challenge['nonce']}",
            timestamp="2020-01-01T00:00:00Z",
        )
        # Call the checker directly with an ancient challenge so the freshness
        # rule (not the challenge window) is what rejects the transaction.
        with mock.patch.object(wallet_module, "_fetch_login_tx", return_value=payload):
            ok, reason, retryable, detail = wallet_module._verify_login_tx(
                QOR, TX_HASH, self.challenge["nonce"], 0
            )

        self.assertFalse(ok)
        self.assertFalse(retryable)
        self.assertEqual(detail, "")
        self.assertIn("too old", reason)

    def test_rpc_fallback_logs_in_when_rest_is_unreachable(self):
        payload = _chain_tx(memo=f"sweeft-login:{self.challenge['nonce']}")
        with (
            mock.patch.object(
                wallet_module,
                "_fetch_login_tx_rest",
                side_effect=ConnectionError("REST host refused the connection"),
            ),
            mock.patch.object(wallet_module, "_fetch_login_tx_rpc", return_value=payload),
        ):
            response = self._verify()

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["ok"])

    def test_both_reads_failing_reports_a_short_detail(self):
        with (
            mock.patch.object(
                wallet_module,
                "_fetch_login_tx_rest",
                side_effect=ConnectionError("REST host refused the connection"),
            ),
            mock.patch.object(
                wallet_module,
                "_fetch_login_tx_rpc",
                side_effect=TimeoutError("RPC host timed out"),
            ),
        ):
            response = self._verify()

        self.assertEqual(response.status_code, 503)
        body = response.json()
        self.assertTrue(body["retryable"])
        self.assertIn("rest", body["detail"])
        self.assertIn("rpc", body["detail"])
        self.assertIn("refused", body["detail"])


class RpcTxNormalisationTests(SimpleTestCase):
    def test_tx_search_result_is_normalised_to_the_rest_shape(self):
        from cosmpy.protos.cosmos.bank.v1beta1.tx_pb2 import MsgSend
        from cosmpy.protos.cosmos.base.v1beta1.coin_pb2 import Coin
        from cosmpy.protos.cosmos.tx.v1beta1.tx_pb2 import Tx, TxBody
        from google.protobuf.any_pb2 import Any

        nonce = "abc123"
        send = MsgSend(
            from_address=QOR,
            to_address=QOR,
            amount=[Coin(denom="uqor", amount="1")],
        )
        tx = Tx(
            body=TxBody(
                messages=[Any(type_url="/cosmos.bank.v1beta1.MsgSend", value=send.SerializeToString())],
                memo=f"sweeft-login:{nonce}",
            )
        )
        rpc_result = {
            "txs": [
                {
                    "hash": TX_HASH,
                    "height": "123",
                    "tx_result": {"code": 0},
                    "tx": base64.b64encode(tx.SerializeToString()).decode(),
                }
            ]
        }

        def fake_call(method, params, timeout=15):
            if method == "tx_search":
                return rpc_result
            if method == "block":
                return {"block": {"header": {"time": "2026-12-01T08:51:03.483341264Z"}}}
            raise AssertionError(method)

        with mock.patch.object(wallet_module, "_rpc_call", side_effect=fake_call):
            data = wallet_module._fetch_login_tx_rpc(TX_HASH)

        self.assertEqual(data["tx_response"]["txhash"], TX_HASH)
        self.assertEqual(data["tx_response"]["code"], 0)
        self.assertEqual(data["tx_response"]["timestamp"], "2026-12-01T08:51:03.483341264Z")
        self.assertEqual(data["tx"]["body"]["memo"], f"sweeft-login:{nonce}")
        message = data["tx"]["body"]["messages"][0]
        self.assertEqual(message["@type"], "/cosmos.bank.v1beta1.MsgSend")
        self.assertEqual(message["amount"], [{"denom": "uqor", "amount": "1"}])


class ChainTimeTests(SimpleTestCase):
    def test_nanosecond_timestamps_are_parsed_on_python_310(self):
        parsed = wallet_module._parse_chain_time("2026-12-01T08:51:03.483341264Z")
        self.assertIsNotNone(parsed)

    def test_malformed_timestamp_is_rejected(self):
        self.assertIsNone(wallet_module._parse_chain_time("not a timestamp"))


class NetworkConfigTests(SimpleTestCase):
    def test_blank_url_env_falls_back_to_the_public_default(self):
        from integrations.qorechain.client import get_network

        with mock.patch.dict(
            os.environ,
            {
                "QORECHAIN_REST_URL": "",
                "QORECHAIN_RPC_URL": "   ",
                "QORECHAIN_EVM_RPC_URL": "",
                "QORECHAIN_EVM_CHAIN_ID": "",
            },
        ):
            network = get_network()

        self.assertEqual(network.rest_url, "https://api-testnet.qore.host")
        self.assertEqual(network.rpc_url, "https://rpc-testnet.qore.host")
        self.assertEqual(network.evm_rpc_url, "https://evm-testnet.qore.host")
        self.assertEqual(network.evm_chain_id, 9800)
