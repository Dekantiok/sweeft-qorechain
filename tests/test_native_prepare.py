"""Tests for POST /api/wallet/native/prepare/ (server-prepared MsgCrossVMCall).

Chain reads (account info, gas simulation) are patched at the wallet module
seam; message construction and ABI encoding run for real.
"""

import base64

from django.test import TestCase
from unittest.mock import patch

WALLET_QOR = "qor1etuzhk8tmpmrfmakzzhx8fau788r4jrapjkzlp"
WALLET_EVM = "0xcaF82Bd8EBd87634eFb610aE63a7bCf1CE3ac87D"
MARKETPLACE = "0x1234567890123456789012345678901234567890"
URL = "/api/wallet/native/prepare/"


def _decode_message(body: dict):
    from qorsdk.proto.qorechain.crossvm.v1.tx_pb2 import MsgCrossVMCall

    msg = MsgCrossVMCall()
    msg.ParseFromString(base64.b64decode(body["messages"][0]["value"]))
    return msg


class NativePrepareTests(TestCase):
    def setUp(self):
        session = self.client.session
        session["wallet_account"] = {"evm": WALLET_EVM, "qor": WALLET_QOR, "method": "qorex"}
        session.save()

    def _prepare(self, payload, *, account_info="default", gas="default"):
        account_info = {"account_number": 7, "sequence": 3} if account_info == "default" else account_info
        gas_exc = gas if isinstance(gas, BaseException) else None
        patches = [
            patch("apps.participants.wallet._fetch_account_info", return_value=account_info),
            patch("apps.participants.wallet._probe_gas_limit",
                  side_effect=gas_exc, return_value=None if gas_exc else (250_000 if gas == "default" else gas)),
        ]
        for p in patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in patches])
        return self.client.post(URL, payload, content_type="application/json")

    def test_requires_connected_wallet(self):
        self.client.session.flush()
        resp = self.client.post(URL, {}, content_type="application/json")
        self.assertEqual(resp.status_code, 401)

    def test_happy_path_shape_and_sender(self):
        resp = self._prepare({
            "to_evm": MARKETPLACE,
            "fn_name": "createListing",
            "contract_name": "SweeftMarketplace",
            # string numbers + plain hex bytes32 exercise arg coercion
            "args": ["1000000000000000000", "5", "ipfs://meta", "0x" + "ab" * 32],
            "memo": "listing",
            "sender": "qor1attacker0000000000000000000000000000000",
        })
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(body["messages"][0]["typeUrl"], "/qorechain.crossvm.v1.MsgCrossVMCall")
        self.assertEqual(body["gasLimit"], 250_000)
        self.assertTrue(body["gas_estimated"])
        self.assertEqual(body["memo"], "listing")
        self.assertEqual(body["chain_id"], "qorechain-diana")

        msg = _decode_message(body)
        # Sender is the session wallet, never the client-supplied field.
        self.assertEqual(msg.sender, WALLET_QOR)
        self.assertEqual(msg.target_vm, "evm")
        self.assertEqual(msg.target_contract, MARKETPLACE)
        self.assertEqual(len(msg.funds), 0)

        # Calldata: selector + ABI round-trip of the coerced args.
        from eth_abi import abi as eth_abi
        from eth_utils import keccak

        payload = bytes(msg.payload)
        self.assertEqual(payload, bytes.fromhex(body["calldata"][2:]))
        expected_selector = keccak(text="createListing(uint256,uint64,string,bytes32)")[:4]
        self.assertEqual(payload[:4], expected_selector)
        decoded = eth_abi.decode((["uint256", "uint64", "string", "bytes32"]), payload[4:])
        self.assertEqual(decoded, (10**18, 5, "ipfs://meta", bytes.fromhex("ab" * 32)))

    def test_value_qor_becomes_uqor_funds(self):
        resp = self._prepare({
            "to_evm": MARKETPLACE,
            "fn_name": "purchase",
            "contract_name": "SweeftMarketplace",
            "args": [1, 3600, "2000000000000000000", "0x" + "cd" * 32],
            "value_qor": "1.5",
        })
        self.assertEqual(resp.status_code, 200, resp.content)
        msg = _decode_message(resp.json())
        self.assertEqual(len(msg.funds), 1)
        self.assertEqual(msg.funds[0].denom, "uqor")
        self.assertEqual(msg.funds[0].amount, "1500000")

    def test_value_qor_rejects_sub_uqor_precision(self):
        resp = self._prepare({
            "to_evm": MARKETPLACE,
            "fn_name": "purchase",
            "contract_name": "SweeftMarketplace",
            "args": [1, 3600, 1, "0x" + "cd" * 32],
            "value_qor": "0.0000001",  # 0.1 uqor
        })
        self.assertEqual(resp.status_code, 400)
        self.assertIn("value_qor", resp.json()["error"])

    def test_gas_simulation_failure_falls_back(self):
        resp = self._prepare({
            "to_evm": MARKETPLACE,
            "fn_name": "purchase",
            "contract_name": "SweeftMarketplace",
            "args": [1, 3600, 1, "0x" + "cd" * 32],
        }, gas=RuntimeError("down"))
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertFalse(body["gas_estimated"])
        self.assertEqual(body["gasLimit"], 1_000_000)

    def test_unknown_contract_and_function_400(self):
        resp = self._prepare({"to_evm": MARKETPLACE, "fn_name": "purchase",
                              "contract_name": "Nope", "args": []})
        self.assertEqual(resp.status_code, 400)
        resp = self._prepare({"to_evm": MARKETPLACE, "fn_name": "nope",
                              "contract_name": "SweeftMarketplace", "args": []})
        self.assertEqual(resp.status_code, 400)

    def test_bad_to_evm_and_arg_count_400(self):
        resp = self._prepare({"to_evm": "qor1abc", "fn_name": "purchase",
                              "contract_name": "SweeftMarketplace", "args": []})
        self.assertEqual(resp.status_code, 400)
        resp = self._prepare({"to_evm": MARKETPLACE, "fn_name": "purchase",
                              "contract_name": "SweeftMarketplace", "args": [1, 2]})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("expected 4 args", resp.json()["error"])

    def test_account_not_on_chain_400(self):
        resp = self._prepare({"to_evm": MARKETPLACE, "fn_name": "purchase",
                              "contract_name": "SweeftMarketplace",
                              "args": [1, 3600, 1, "0x" + "cd" * 32]},
                             account_info=None)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("not found on chain", resp.json()["error"])

    def test_rest_transport_failure_is_degraded_not_500(self):
        # Render's sandbox cannot resolve the native REST host: the account
        # read raises (DNS) instead of returning None. The prepare endpoint
        # must degrade gracefully (fallback gas limit, flagged unverified)
        # and still return the wallet spec — never a bare 500.
        with patch(
            "apps.participants.wallet._fetch_account_info",
            side_effect=ConnectionError("[Errno -2] Name or service not known"),
        ), patch(
            "apps.participants.wallet._probe_gas_limit",
            side_effect=RuntimeError("down"),
        ):
            resp = self.client.post(URL, {
                "to_evm": MARKETPLACE,
                "fn_name": "purchase",
                "contract_name": "SweeftMarketplace",
                "args": [1, 3600, 1, "0x" + "cd" * 32],
            }, content_type="application/json")
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertEqual(body["account_check"], "unverified")
        self.assertFalse(body["gas_estimated"])
