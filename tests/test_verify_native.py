"""Public verifier: native-lane (Cosmos) transactions.

Every wallet action is a Cosmos MsgCrossVMCall, invisible to the EVM RPC.
The verifier must decode those via the shared REST+RPC reader and run the
same PQ-gate checks — a bare native hash like the buyer's purchase must
verify instead of reporting "not found on Diana EVM RPC".

Run with: python manage.py test tests.test_verify_native
"""

from __future__ import annotations

import base64
from unittest import mock

from django.test import SimpleTestCase
from eth_abi import encode
from eth_utils import keccak


def _payload(sig: str, types: list, values: list) -> str:
    selector = keccak(text=sig)[:4]
    return base64.b64encode(selector + encode(types, values)).decode()


def _native_tx(messages: list, memo: str = "") -> dict:
    return {
        "tx": {"body": {"messages": messages, "memo": memo}},
        "tx_response": {"txhash": "AA" * 32, "code": 0, "height": "11089186"},
    }


def _crossvm(sender: str, target: str, payload_b64: str) -> dict:
    return {
        "@type": "/qorechain.crossvm.v1.MsgCrossVMCall",
        "sender": sender,
        "target_contract": target,
        "payload": payload_b64,
    }


class NativeVerifyTests(SimpleTestCase):
    def test_native_purchase_from_deposit_verifies(self):
        from apps.blockchain.services import verify as verify_mod

        market_addr = "0xcCc3AE105000A47Ba5fdf874b7F4aAf99DB8eE49"
        payload = _payload(
            "purchaseFromDeposit(uint256,uint64,uint256,bytes32)",
            ["uint256", "uint64", "uint256", "bytes32"],
            [48, 1796723460, 24_000 * 10**12, b"\x11" * 32],
        )
        native = _native_tx(
            [_crossvm("qor1buyer", market_addr, payload)],
            memo="purchaseFromDeposit",
        )
        market = mock.MagicMock()
        market.address = market_addr
        market.functions.getListing.return_value.call.return_value = [
            "0xSeller", 24_000 * 10**12, 0, 2,
        ]

        with (
            mock.patch(
                "apps.participants.wallet._fetch_login_tx", return_value=native
            ),
            mock.patch.object(verify_mod, "_vault", return_value=None),
            mock.patch.object(verify_mod, "_marketplace", return_value=market),
        ):
            result = verify_mod.verify_transaction("AA" * 32)

        self.assertEqual(result["lane"], "native")
        self.assertEqual(result["kind"], "purchase_from_deposit")
        self.assertEqual(result["listing_id"], 48)
        self.assertEqual(result["status"], 1)
        self.assertEqual(result["settlement"]["listing_status"], 2)
        self.assertTrue(result["checks"]["listing_sold_on_chain"])
        self.assertNotIn("error", result)

    def test_native_bank_send_is_described(self):
        from apps.blockchain.services import verify as verify_mod

        native = _native_tx(
            [
                {
                    "@type": "/cosmos.bank.v1beta1.MsgSend",
                    "from_address": "qor1a",
                    "to_address": "qor1b",
                    "amount": [{"denom": "uqor", "amount": "30000"}],
                }
            ],
            memo="deposit purchaseFromDeposit",
        )
        with mock.patch(
            "apps.participants.wallet._fetch_login_tx", return_value=native
        ):
            result = verify_mod.verify_transaction("BB" * 32)

        self.assertEqual(result["kind"], "native bank send")
        self.assertEqual(result["from"], "qor1a")
        self.assertEqual(result["to"], "qor1b")

    def test_unknown_hash_keeps_the_evm_error(self):
        from apps.blockchain.services import verify as verify_mod

        w3 = mock.MagicMock()
        w3.eth.get_transaction.side_effect = Exception("not found")
        with (
            mock.patch(
                "apps.participants.wallet._fetch_login_tx", return_value=None
            ),
            mock.patch.object(verify_mod, "_w3", return_value=w3),
        ):
            result = verify_mod.verify_transaction("CC" * 32)
        self.assertEqual(result["error"], "transaction not found on Diana EVM RPC")

    def test_evm_vault_path_passes_the_selector(self):
        """Regression: verify_transaction referenced an undefined `selector`
        for EVM-lane Vault txs (NameError before any check ran)."""
        from apps.blockchain.services import verify as verify_mod

        vault_addr = "0xE0Cf8Ec42Fa21d69487DB41447cd7812660cb48c"
        data = "0x" + keccak(text="confirmReceipt(uint256)")[:4].hex() + encode(
            ["uint256"], [6]
        ).hex()
        w3 = mock.MagicMock()
        w3.to_checksum_address.side_effect = lambda x: x
        tx = {"to": vault_addr, "input": data, "from": "0xbuyer"}
        receipt = {"blockNumber": 9, "status": 1, "gasUsed": 1, "logs": []}
        w3.eth.get_transaction.return_value = tx
        w3.eth.get_transaction_receipt.return_value = receipt
        vault = mock.MagicMock()
        vault.address = vault_addr
        market = mock.MagicMock()
        market.address = "0xMarket"
        seen = {}

        def fake_verify(w3_, vault_, result_, data_, selector_):
            seen["selector"] = selector_
            return result_

        with (
            mock.patch(
                "apps.participants.wallet._fetch_login_tx", return_value=None
            ),
            mock.patch.object(verify_mod, "_w3", return_value=w3),
            mock.patch.object(verify_mod, "_vault", return_value=vault),
            mock.patch.object(verify_mod, "_marketplace", return_value=market),
            mock.patch.object(
                verify_mod, "_verify_vault_tx", side_effect=fake_verify
            ),
        ):
            verify_mod.verify_transaction("0x" + "DD" * 32)
        self.assertEqual(seen["selector"], data[2:10].lower())
