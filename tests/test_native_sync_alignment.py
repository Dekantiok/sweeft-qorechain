import base64
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase
from eth_abi import encode
from eth_utils import keccak

from apps.blockchain.services import native_sync


class CrossVmResponseAlignmentTests(SimpleTestCase):
    """A filtered indexed call must use its own response, not the first one."""

    def _listing_selectors(self):
        abi = native_sync._load_abi("SweeftMarketplace")
        return {"SweeftMarketplace": native_sync._selector_index(abi)}

    def _create_listing_payload(self):
        selector = keccak(text="createListing(uint256,uint64,string,bytes32)")[:4]
        args = encode(
            ["uint256", "uint64", "string", "bytes32"],
            [1, 1, "https://sweeft.local/metadata/1.json", b"\x00" * 32],
        )
        return base64.b64encode(selector + args).decode()

    def test_indexed_message_uses_its_own_response(self):
        indexed = {
            "@type": native_sync.CROSSVM_MSG_TYPE,
            "target_contract": "0xmarket",
            "payload": self._create_listing_payload(),
            "sender": "qor1sender",
        }
        unindexed = {
            "@type": native_sync.CROSSVM_MSG_TYPE,
            "target_contract": "0xother",
            "payload": base64.b64encode(b"\xde\xad\xbe\xef").decode(),
            "sender": "qor1sender",
        }
        response = {"tx": {"body": {"messages": [unindexed, indexed]}}}

        # The unindexed call has a response too. It must not be mistaken for
        # the response to the following createListing call.
        results = [
            SimpleNamespace(executed=True, data=b"", message_id=0),
            SimpleNamespace(executed=True, data=encode(["uint256"], [7]), message_id=1),
        ]

        with (
            mock.patch("qorsdk.get_tx", return_value=response),
            mock.patch("qorsdk.decode_cross_vm_responses", return_value=results),
            mock.patch.object(
                native_sync,
                "contract_address",
                side_effect=lambda name: "0xmarket" if name == "SweeftMarketplace" else None,
            ),
            mock.patch.object(native_sync, "_evm_sender", return_value="0xsender"),
        ):
            events = native_sync._events_for_tx(
                None, "0xhash", 10, self._listing_selectors()
            )

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event, "ListingCreated")
        self.assertEqual(events[0].args["listingId"], 7)

    def test_missing_response_is_skipped_not_mispaired(self):
        indexed = {
            "@type": native_sync.CROSSVM_MSG_TYPE,
            "target_contract": "0xmarket",
            "payload": self._create_listing_payload(),
            "sender": "qor1sender",
        }
        response = {"tx": {"body": {"messages": [indexed]}}}

        with (
            mock.patch("qorsdk.get_tx", return_value=response),
            mock.patch("qorsdk.decode_cross_vm_responses", return_value=[]),
            mock.patch.object(
                native_sync,
                "contract_address",
                side_effect=lambda name: "0xmarket" if name == "SweeftMarketplace" else None,
            ),
        ):
            events = native_sync._events_for_tx(
                None, "0xhash", 10, self._listing_selectors()
            )

        self.assertEqual(events, [])
