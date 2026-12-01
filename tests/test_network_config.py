"""Network config hardening: URL sanitizing + chain-authoritative testnet check.

A dashboard field occasionally ends up holding two assignments (e.g.
``QORECHAIN_REST_URL=https://api-testnet.qore.host, QORECHAIN_EVM_RPC_URL =
https://…``). Every chain read must survive that: take the first URL token
instead of failing with ``Failed to parse: Host … contains invalid
character ' '``.

Run with: python manage.py test tests.test_network_config
"""

from __future__ import annotations

import os
from unittest import mock

from django.test import SimpleTestCase

from integrations.qorechain.client import (
    get_network,
    is_testnet_network,
    sanitize_url,
)


class SanitizeUrlTests(SimpleTestCase):
    def test_clean_url_passes_through(self):
        self.assertEqual(
            sanitize_url("https://api-testnet.qore.host", "https://default.invalid"),
            "https://api-testnet.qore.host",
        )

    def test_pasted_second_assignment_is_dropped(self):
        polluted = (
            "https://api-testnet.qore.host, "
            "QORECHAIN_EVM_RPC_URL = https://evm-testnet.qore.host"
        )
        self.assertEqual(
            sanitize_url(polluted, "https://default.invalid"),
            "https://api-testnet.qore.host",
        )

    def test_blank_falls_back_to_default(self):
        self.assertEqual(sanitize_url("   ", "https://default.invalid"), "https://default.invalid")
        self.assertEqual(sanitize_url(None, "https://default.invalid"), "https://default.invalid")

    def test_garbage_without_url_passes_through_for_loud_failure(self):
        # No URL token at all: keep the raw value so the failure stays loud
        # instead of silently pointing at a default chain.
        self.assertEqual(sanitize_url("not-a-url", "https://default.invalid"), "not-a-url")


class NetworkFromEnvTests(SimpleTestCase):
    def test_polluted_rest_url_is_sanitized(self):
        env = {
            "QORECHAIN_REST_URL": (
                "https://api-testnet.qore.host, "
                "QORECHAIN_EVM_RPC_URL = https://evm-testnet.qore.host"
            ),
        }
        with mock.patch.dict(os.environ, env):
            self.assertEqual(get_network().rest_url, "https://api-testnet.qore.host")

    def test_chain_id_decides_not_the_label(self):
        with mock.patch.dict(
            os.environ,
            {"QORECHAIN_NETWORK": "mainnet", "QORECHAIN_CHAIN_ID": "qorechain-diana"},
        ):
            self.assertTrue(is_testnet_network())
        with mock.patch.dict(
            os.environ,
            {"QORECHAIN_NETWORK": "testnet", "QORECHAIN_CHAIN_ID": "qorechain-vladi"},
        ):
            self.assertFalse(is_testnet_network())
