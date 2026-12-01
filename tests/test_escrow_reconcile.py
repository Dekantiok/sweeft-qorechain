"""Escrow reconciliation from the Vault (missing projection rows).

The v11 deposit purchase creates its escrow inside the marketplace call, so
native-lane ingestion never sees `EscrowCreated`. These tests pin the repair
path: read `getEscrow` directly, create Order + Escrow, and let the buyer act.

Run with: python manage.py test tests.test_escrow_reconcile
"""

from __future__ import annotations

from unittest import mock

from django.test import Client, TestCase

from apps.blockchain.services import projections
from apps.commerce.models import Order
from apps.escrow.models import Escrow
from apps.marketplace.models import Listing
from apps.participants.models import Participant

ZERO = "0x" + "0" * 40


def _zero_escrow():
    row = [None] * 23
    row[0] = ZERO
    row[1] = ZERO
    row[2] = 0
    row[3] = 0
    row[5] = 0
    row[11] = ZERO
    row[12] = 0
    row[15] = b"\x00" * 32
    row[18] = ZERO
    return tuple(row)


def _escrow(
    buyer,
    seller,
    amount_wei,
    *,
    deadline=1796723460,
    created_at=0,
    status=1,
    delivered=False,
    confirmed=False,
    attested=False,
    released=False,
    partner=ZERO,
    logistics=0,
):
    row = [None] * 23
    row[0] = buyer
    row[1] = seller
    row[2] = amount_wei
    row[3] = deadline
    row[4] = created_at
    row[5] = status
    row[6] = delivered
    row[7] = confirmed
    row[8] = attested
    row[9] = released
    row[10] = ZERO
    row[11] = partner
    row[12] = logistics
    row[13] = False
    row[14] = 0
    row[15] = b"\x00" * 32
    row[16] = ZERO
    row[17] = 200
    row[18] = ZERO
    row[19] = ""
    row[20] = 0
    row[21] = 0
    row[22] = False
    return tuple(row)


class ReconcileEscrowsTests(TestCase):
    def setUp(self):
        self.buyer = Participant.objects.create(
            display_name="Buyer", evm_address="0x1111111111111111111111111111111111111111"
        )
        self.seller = Participant.objects.create(
            display_name="Seller", evm_address="0x2222222222222222222222222222222222222222"
        )
        self.listing = Listing.objects.create(
            on_chain_id=150,
            seller=self.seller,
            title="Chess clock digital",
            price_uqor=67_000,
            quantity=0,
            status=Listing.Status.SOLD,
            metadata_hash="0x" + "cd" * 32,
        )

    def _vault(self, rows: dict[int, tuple], count: int | None = None, listings=None):
        vault = mock.MagicMock()
        vault.functions.escrowCount.return_value.call.return_value = (
            len(rows) if count is None else count
        )

        def get_escrow(escrow_id):
            result = mock.MagicMock()
            result.call.return_value = rows.get(int(escrow_id), _zero_escrow())
            return result

        vault.functions.getEscrow.side_effect = get_escrow
        # Listing refresh / timestamp disambiguation (marketplace side).
        default_listing = (
            self.seller.evm_address,
            67_000 * 10**12,
            0,
            2,  # Sold
            "",
            b"\x00" * 32,
            0,
            0,
            ZERO,
            0,
        )
        listing_rows = listings or {}

        def get_listing(listing_id):
            result = mock.MagicMock()
            result.call.return_value = listing_rows.get(
                int(listing_id), default_listing
            )
            return result

        vault.functions.getListing.side_effect = get_listing
        return vault

    def test_missing_escrow_is_projected_and_linked(self):
        rows = {
            i: _zero_escrow() for i in range(7)
        }
        rows[6] = _escrow(
            self.buyer.evm_address,
            self.seller.evm_address,
            67_000 * 10**12,
        )
        vault = self._vault(rows)
        with mock.patch.object(projections, "_contract", return_value=vault):
            created = projections.reconcile_escrows_from_chain()

        self.assertEqual(created, 1)
        escrow = Escrow.objects.get(on_chain_id=6)
        self.assertEqual(escrow.buyer_id, self.buyer.id)
        self.assertEqual(escrow.seller_id, self.seller.id)
        self.assertEqual(int(escrow.amount_uqor), 67_000)
        self.assertEqual(escrow.state, Escrow.State.FUNDED)
        self.assertEqual(escrow.order.listing_id, self.listing.id)
        self.assertEqual(escrow.order.state, Order.State.FUNDED)

        # Idempotent: the next pass finds the row and does not re-create it.
        with mock.patch.object(projections, "_contract", return_value=vault):
            self.assertEqual(projections.reconcile_escrows_from_chain(), 0)
        self.assertEqual(Escrow.objects.count(), 1)

    def test_targeted_reconcile_skips_escrow_count(self):
        rows = {6: _escrow(self.buyer.evm_address, self.seller.evm_address, 67_000 * 10**12)}
        vault = self._vault(rows)
        with mock.patch.object(projections, "_contract", return_value=vault):
            created = projections.reconcile_escrows_from_chain(escrow_ids=[6])
        self.assertEqual(created, 1)
        vault.functions.escrowCount.assert_not_called()
        self.assertTrue(Escrow.objects.filter(on_chain_id=6).exists())

    def test_unused_escrow_id_is_skipped(self):
        vault = self._vault({}, count=8)
        with mock.patch.object(projections, "_contract", return_value=vault):
            self.assertEqual(projections.reconcile_escrows_from_chain(escrow_ids=[99]), 0)
        self.assertEqual(Escrow.objects.count(), 0)

    def test_matched_listing_state_is_refreshed_from_chain(self):
        # After an ephemeral DB rebuild the listing can read Active even
        # though the native purchase sold it: chain is authoritative.
        self.listing.status = Listing.Status.ACTIVE
        self.listing.quantity = 1
        self.listing.save(update_fields=["status", "quantity"])
        rows = {6: _escrow(self.buyer.evm_address, self.seller.evm_address, 67_000 * 10**12)}
        vault = self._vault(rows)
        with mock.patch.object(projections, "_contract", return_value=vault):
            projections.reconcile_escrows_from_chain(escrow_ids=[6])
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.status, Listing.Status.SOLD)
        self.assertEqual(self.listing.quantity, 0)

    def test_duplicate_price_listings_use_the_purchase_timestamp(self):
        # Demo data repeats seller+price. The purchase stamps block.timestamp
        # on the escrow (createdAt) and the listing (updatedAt); that pair is
        # the unambiguous link.
        Listing.objects.create(
            on_chain_id=74,
            seller=self.seller,
            title="Duplicate lamp",
            price_uqor=67_000,
            quantity=1,
            status=Listing.Status.ACTIVE,
            metadata_hash="0x" + "ab" * 32,
        )
        rows = {
            6: _escrow(
                self.buyer.evm_address,
                self.seller.evm_address,
                67_000 * 10**12,
                created_at=1796118694,
            )
        }

        def listing_row(listing_id):
            sold = int(listing_id) == 150
            return (
                self.seller.evm_address,
                67_000 * 10**12,
                0 if sold else 1,
                2 if sold else 1,
                "",
                b"\x00" * 32,
                0,
                1796118694 if sold else 1796045847,
                ZERO,
                0,
            )

        vault = self._vault(
            rows, listings={150: listing_row(150), 74: listing_row(74)}
        )
        with mock.patch.object(projections, "_contract", return_value=vault):
            projections.reconcile_escrows_from_chain(escrow_ids=[6])
        escrow = Escrow.objects.get(on_chain_id=6)
        self.assertEqual(escrow.order.listing_id, self.listing.id)

    def test_order_listing_is_relinked_on_a_later_pass(self):
        # A render before the seed has indexed listings links nothing; the
        # next reconcile pass heals the display title.
        self.listing.delete()
        rows = {6: _escrow(self.buyer.evm_address, self.seller.evm_address, 67_000 * 10**12)}
        vault = self._vault(rows)
        with mock.patch.object(projections, "_contract", return_value=vault):
            projections.reconcile_escrows_from_chain(escrow_ids=[6])
        escrow = Escrow.objects.get(on_chain_id=6)
        self.assertIsNone(escrow.order.listing_id)

        listing = Listing.objects.create(
            on_chain_id=150,
            seller=self.seller,
            title="Chess clock digital",
            price_uqor=67_000,
            quantity=0,
            status=Listing.Status.SOLD,
            metadata_hash="0x" + "cd" * 32,
        )
        with mock.patch.object(projections, "_contract", return_value=vault):
            projections.reconcile_escrows_from_chain(escrow_ids=[6])
        escrow.refresh_from_db()
        self.assertEqual(escrow.order.listing_id, listing.id)

    def test_released_escrow_maps_to_completed(self):
        rows = {
            3: _escrow(
                self.buyer.evm_address,
                self.seller.evm_address,
                900_000 * 10**12,
                status=2,
                confirmed=True,
                attested=True,
                released=True,
            )
        }
        vault = self._vault(rows)
        with mock.patch.object(projections, "_contract", return_value=vault):
            projections.reconcile_escrows_from_chain(escrow_ids=[3])
        escrow = Escrow.objects.get(on_chain_id=3)
        self.assertEqual(escrow.state, Escrow.State.COMPLETED)
        self.assertEqual(escrow.order.state, Order.State.COMPLETED)

    def test_escrow_page_projects_a_missing_row_on_demand(self):
        rows = {6: _escrow(self.buyer.evm_address, self.seller.evm_address, 67_000 * 10**12)}
        vault = self._vault(rows)
        live = {
            "status": 1,
            "delivered": False,
            "confirmed": False,
            "attested": False,
            "release_eligible": False,
            "pqc_nonce": 0,
            "amount_wei": 67_000 * 10**12,
        }
        client = Client()
        session = client.session
        session["wallet_account"] = {
            "evm": self.buyer.evm_address,
            "qor": "qor1buyer",
            "method": "qorex",
        }
        session.save()

        with (
            mock.patch.object(projections, "_contract", return_value=vault),
            mock.patch("apps.escrow.views.escrow_state", return_value=live),
            mock.patch("apps.escrow.views.vault_credits", return_value=0),
        ):
            response = client.get("/escrow/6/")

        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertContains(response, "Confirm receipt")
        self.assertContains(response, "Chess clock digital")
        self.assertTrue(Escrow.objects.filter(on_chain_id=6).exists())
