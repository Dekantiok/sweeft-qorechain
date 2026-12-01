"""Relayer key-separation guards.

Run with: python manage.py test tests.test_relayer_guard
"""

from __future__ import annotations

import os
from unittest import mock

from django.test import SimpleTestCase

from integrations.qorechain import window


class RelayerGuardTests(SimpleTestCase):
    def test_relayer_refuses_mainnet(self):
        env = {
            "QORECHAIN_NETWORK": "mainnet",
            "QORECHAIN_CHAIN_ID": "qorechain-vladi",
            "RELAYER_MNEMONIC": "x",
        }
        with mock.patch.dict(os.environ, env):
            with self.assertRaises(RuntimeError):
                window.relayer_account()

    def test_relayer_refuses_mainnet_despite_testnet_label(self):
        # The chain id is authoritative: a "testnet" label on a mainnet
        # chain must still refuse.
        env = {
            "QORECHAIN_NETWORK": "testnet",
            "QORECHAIN_CHAIN_ID": "qorechain-vladi",
            "RELAYER_MNEMONIC": "x",
        }
        with mock.patch.dict(os.environ, env):
            with self.assertRaises(RuntimeError) as ctx:
                window.relayer_account()
        self.assertIn("testnet-only", str(ctx.exception))

    def test_relayer_allows_diana_despite_wrong_label(self):
        # Regression: a mislabeled QORECHAIN_NETWORK must not disable the
        # Diana testnet (chain id decides).
        from integrations.qorechain.client import is_testnet_network

        with mock.patch.dict(
            os.environ,
            {"QORECHAIN_NETWORK": "mainnet", "QORECHAIN_CHAIN_ID": "qorechain-diana"},
        ):
            self.assertTrue(is_testnet_network())

    def test_relayer_requires_its_own_mnemonic(self):
        # The deployer mnemonic (owner keys) must never substitute for the
        # low-privilege relayer account.
        env = {"QORECHAIN_NETWORK": "testnet", "SWEEFT_DEPLOYER_MNEMONIC": "abandon abandon"}
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("RELAYER_MNEMONIC", None)
            with self.assertRaises(RuntimeError) as ctx:
                window.relayer_account()
        self.assertIn("RELAYER_MNEMONIC", str(ctx.exception))

    def test_demo_carrier_testnet_only(self):
        from apps.logistics import carriers

        env = {"QORECHAIN_NETWORK": "mainnet", "QORECHAIN_CHAIN_ID": "qorechain-vladi"}
        with mock.patch.dict(os.environ, env):
            with self.assertRaises(ValueError):
                carriers.demo_carrier_keypair()
