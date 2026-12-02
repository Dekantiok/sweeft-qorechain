"""Event projections - pure handlers that turn chain events into DB rows.

Split from :mod:`apps.blockchain.services.indexer` (which owns cursor
management and fetching) so handler logic can be unit-tested and reviewed
independently of sync mechanics. Handlers must be replay-safe: the indexer
records a ProcessedEvent and the projection in one transaction, and retries
on failure.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone as dt_timezone
from pathlib import Path

from apps.commerce.models import Order
from apps.escrow.models import Escrow
from apps.marketplace.models import Listing
from apps.participants.models import Participant
from apps.reputation.models import ReputationEvent, ReputationProfile
from integrations.qorechain.client import get_evm_client
from integrations.qorechain.contracts import artifact_path, contract_address
from integrations.qorechain.contracts_base import load_abi, make_contract

logger = logging.getLogger(__name__)


def _contract(name: str):
    address = contract_address(name)
    if not address:
        return None
    w3 = get_evm_client()
    return make_contract(w3, address, load_abi(artifact_path(name)))


def _participant_for(address: str) -> Participant:
    """Get or create the participant row for a chain address (indexer-managed)."""
    address = address.lower()
    participant = Participant.objects.filter(evm_address__iexact=address).first()
    if participant:
        return participant

    try:
        from qorsdk.address import hex_to_bech32

        qor_address = hex_to_bech32(address)
    except Exception:
        qor_address = None

    short = f"{address[:6]}…{address[-4:]}"
    return Participant.objects.create(
        display_name=f"Chain account {short}",
        qor_address=qor_address,
        evm_address=address,
    )


def _wei_to_uqor(value: int) -> int:
    """EVM lane is 18-decimals; the native unit (uqor) is 6 — 1 QOR = 10^12 wei."""
    return int(value) // 10**12


# Demo catalog: display titles for the well-known fixture listings whose
# metadata URIs are placeholders (sweeft.example). Only used when the live
# fetch below fails — user-submitted metadata (hash-verified) always wins,
# and editing a title in the UI is never overwritten (backfill checks for
# the "Listing #N" placeholder).
DEMO_CATALOG = {
    "demo-laptop": {
        "title": "MacBook Pro 14",
        "description": "14-inch laptop, used in excellent condition. Ships with charger; battery health 92%.",
    },
    "demo-funded": {
        "title": "Ergonomic Desk Lamp",
        "description": "Adjustable brass desk lamp with warm LED. Ships tracked within 2 days.",
    },
    "demo-eligible": {
        "title": "Mechanical Keyboard",
        "description": "Hot-swappable 75% mechanical keyboard, silent linear switches, QMK/VIA support.",
    },
    "demo-keyboard": {
        "title": "Mechanical Keyboard",
        "description": "Hot-swappable 75% mechanical keyboard, silent linear switches.",
    },
    "demo-lamp": {
        "title": "Brass Desk Lamp",
        "description": "Vintage-style brass desk lamp, rewired and tested.",
    },
    "demo-4": {
        "title": "Smart Speaker",
        "description": "Voice-controlled smart speaker, tested with post-quantum-signed payments.",
    },
    "demo-5": {
        "title": "Wireless Earbuds",
        "description": "Noise-cancelling wireless earbuds, battery 80%.",
    },
    "demo-6": {
        "title": "4K Monitor",
        "description": "27-inch 4K display, color-calibrated, minor desk wear.",
    },
}

# Seed-catalog fallback (tools/seed_marketplace_100.py): the same product
# table, keyed by slug, used until the Render static path is live.
_SEED_PRODUCTS = [
    ("physical", "Wireless Noise-Cancelling Headphones", "Over-ear Bluetooth 5.3 headphones with 40h battery, sealed in box."),
    ("physical", "Mechanical Keyboard 75%", "Hot-swappable 75% keyboard, silent linear switches, QMK/VIA."),
    ("physical", "Ergonomic Desk Lamp", "Adjustable brass desk lamp with warm dimmable LED."),
    ("physical", "Portable USB-C Hub", "7-in-1 hub: HDMI 4K, 2xUSB-C PD 100W, SD reader."),
    ("physical", "Laptop Stand Aluminium", "Foldable CNC aluminium stand, fits 10-16 inch laptops."),
    ("physical", "Ceramic Pour-Over Set", "Hand-glazed ceramic dripper + carafe, 600ml."),
    ("physical", "Trail Backpack 25L", "Water-resistant roll-top backpack with padded 15in sleeve."),
    ("physical", "Smart Plug 4-Pack", "Wi-Fi smart plugs with energy monitoring, voice assistant ready."),
    ("physical", "Leather Card Wallet", "Full-grain leather bifold, RFID shielding, 8 card slots."),
    ("physical", "Desk Organiser Oak", "Solid oak desk organiser with cable routing and phone dock."),
    ("digital", "Software Licence Pro Key", "One-year pro licence for photo editing suite, delivered by email."),
    ("digital", "UI Kit Design Assets", "480 component Figma kit with auto-layout and tokens."),
    ("digital", "E-book: Quantum Safety", "120-page ebook on post-quantum migration, PDF + EPUB."),
    ("digital", "Game Key Steam", "Sealed activation key for indie adventure, delivered in-chat."),
    ("digital", "Music Sample Pack", "2GB royalty-free sample pack, WAV 24-bit."),
    ("digital", "Notion Template Bundle", "10 productivity templates with setup guide."),
    ("digital", "Icon Pack 2000", "2000 SVG icons, SaaS-ready, MIT licence."),
    ("digital", "Video LUTs Collection", "35 cinematic LUTs for DaVinci/Premiere."),
    ("digital", "Data Analysis Course", "6h video course: Python + pandas + stats, lifetime access."),
    ("digital", "Fonts Family Display", "Display serif family, 8 weights, OTF/WOFF2."),
    ("service", "Smart-Contract Audit", "Solidity security review with written report, 5-day turnaround."),
    ("service", "Logo Design Package", "3 logo concepts + source files, 2 revision rounds."),
    ("service", "Website Security Audit", "Web app security audit with remediation call."),
    ("service", "Tutoring: Cryptography", "Two 90-min sessions on ML-KEM / ML-DSA fundamentals."),
    ("service", "Resume Review + Mock Interview", "CV rewrite and one mock interview session."),
    ("service", "Motion Graphics Intro", "Animated logo intro, 5s, 4K render."),
    ("service", "Containerisation Workshop", "Half-day Docker/K8s workshop for a team of 4."),
    ("service", "Data Pipeline Setup", "ETL pipeline setup with documentation."),
    ("service", "Translations EN-DE", "10,000-word technical translation, native speaker."),
    ("service", "Voiceover Recording", "30 min studio voiceover, broadcast quality."),
]
for _n in range(100):
    _cat, _t, _d = _SEED_PRODUCTS[_n % len(_SEED_PRODUCTS)]
    DEMO_CATALOG[f"seed-{_n:03d}-{_cat}"] = {"title": _t, "description": _d}


def _catalog_entry(uri: str) -> dict:
    """Fallback product info for demo fixture listings (display-only)."""
    base = (uri or "").rsplit("/", 1)[-1].removesuffix(".json")
    return DEMO_CATALOG.get(base, {})


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------


def _local_metadata(expected_hash_hex: str) -> dict:
    """Read listing metadata written by this instance's /api metadata endpoint.

    Self-fetching the absolute URI over HTTP routinely fails on ephemeral
    hosts (origin not booted yet, host mapping), which loses the title.
    The bytes on disk are the same bytes whose hash is on-chain.
    """
    try:
        from django.conf import settings

        digest = expected_hash_hex.lower().removeprefix("0x")
        path = Path(settings.MEDIA_ROOT) / "listing-metadata" / f"{digest}.json"
        raw = path.read_bytes()
        if "0x" + hashlib.sha256(raw).hexdigest() != expected_hash_hex.lower():
            return {}
        return json.loads(raw)
    except Exception:
        return {}


def _fetch_verified_metadata(uri: str, expected_hash_hex: str, *, timeout: int = 8) -> dict:
    """Fetch listing metadata and verify it against the on-chain hash.

    Local files first (the instance that created the listing), then HTTP.
    Returns {} when both fail or the bytes do not hash to the anchored
    value — a mismatched listing keeps its placeholder title and is never
    presented as verified content.
    """
    local = _local_metadata(expected_hash_hex)
    if local.get("title"):
        return local
    if not uri:
        return {}
    try:
        import requests

        response = requests.get(uri, timeout=timeout)
        response.raise_for_status()
        raw = response.content
        digest = "0x" + hashlib.sha256(raw).hexdigest()
        if digest.lower() != expected_hash_hex.lower():
            logger.warning("metadata hash mismatch for %s (expected %s)", uri, expected_hash_hex)
            return {}
        return json.loads(raw)
    except Exception:
        logger.exception("could not fetch listing metadata from %s", uri)
        return {}


def _handle_listing_created(event) -> dict:
    args = event.args
    metadata_hash = "0x" + bytes(args["metadataHash"]).hex()

    # The event doesn't carry the URI; read it from the contract, then fetch
    # and verify the description against the hash the event carries.
    metadata = {}
    metadata_uri = ""
    logistics_partner = ""
    logistics_fee = 0
    try:
        listing_contract = _contract("SweeftMarketplace")
        if listing_contract is not None:
            on_chain = listing_contract.functions.getListing(int(args["listingId"])).call()
            metadata_uri = on_chain[4]
            # Catalog slugs (demo fixtures + seeded products) resolve locally
            # with no HTTP fetch — critical on Render where the URI points at
            # the app's own not-yet-booted origin (104 × 8s wedges the seed).
            catalog = _catalog_entry(metadata_uri)
            if catalog.get("title"):
                metadata = catalog
            else:
                metadata = _fetch_verified_metadata(metadata_uri, metadata_hash)
            # v4 struct: [seller, price, qty, status, uri, hash, createdAt, updatedAt, partner, fee]
            if len(on_chain) > 9:
                logistics_partner = on_chain[8] or ""
                logistics_fee = _wei_to_uqor(on_chain[9])
    except Exception:
        logger.exception("could not load listing metadata")

    # Demo fixture listings point at placeholder URIs that can never verify;
    # fall back to the display catalog so the marketplace shows real product
    # names. Hash-verified metadata above always takes precedence.
    if not metadata.get("title"):
        metadata = _catalog_entry(metadata_uri)

    title = str(metadata.get("title") or f"Listing #{args['listingId']}")[:200]
    listing = Listing.objects.filter(on_chain_id=int(args["listingId"])).first()
    # Never downgrade a resolved title on a later (re)sync.
    if listing is not None and not listing.title.startswith("Listing #") and title.startswith("Listing #"):
        title = listing.title

    listing, created = Listing.objects.update_or_create(
        on_chain_id=int(args["listingId"]),
        defaults={
            "seller": _participant_for(args["seller"]),
            "title": title,
            "description": str(metadata.get("description") or ""),
            "price_uqor": _wei_to_uqor(args["price"]),
            "quantity": int(args["quantity"]),
            "status": Listing.Status.ACTIVE,
            "metadata_hash": metadata_hash,
            "created_tx": event.tx_hash,
            "created_block": event.block_number,
            "logistics_partner_address": logistics_partner,
            "logistics_fee_uqor": logistics_fee,
            "delivery_type": "physical" if logistics_partner else "digital",
        },
    )
    return {"listing_id": listing.on_chain_id, "created": created}


def _handle_listing_purchased(event) -> dict:
    args = event.args
    listing = Listing.objects.filter(on_chain_id=int(args["listingId"])).first()
    buyer = _participant_for(args["buyer"])
    seller = _participant_for(args["seller"])
    escrow_id = int(args["escrowId"])
    price = _wei_to_uqor(args["price"])

    order, _ = Order.objects.get_or_create(
        reference=f"SW-{escrow_id:06d}",
        defaults={
            "listing": listing,
            "buyer": buyer,
            "seller": seller,
            "quantity": 1,
            "unit_price_uqor": price,
            "total_uqor": price,
            "state": Order.State.ESCROW_CREATED,
        },
    )

    if listing:
        listing.quantity = max(listing.quantity - 1, 0)
        if listing.quantity == 0:
            listing.status = Listing.Status.SOLD
        listing.save(update_fields=["quantity", "status", "updated_at"])

    return {"escrow_id": escrow_id, "order": order.reference}


def _handle_listing_cancelled(event) -> dict:
    listing = Listing.objects.filter(on_chain_id=int(event.args["listingId"])).first()
    if listing:
        listing.status = Listing.Status.CANCELLED
        listing.save(update_fields=["status", "updated_at"])
    return {"listing_id": event.args["listingId"]}


def _handle_listing_price_updated(event) -> dict:
    listing = Listing.objects.filter(on_chain_id=int(event.args["listingId"])).first()
    if listing:
        listing.price_uqor = _wei_to_uqor(event.args["price"])
        listing.save(update_fields=["price_uqor", "updated_at"])
    return {"listing_id": event.args["listingId"]}


def _handle_escrow_created(event) -> dict:
    args = event.args
    escrow_id = int(args["escrowId"])
    buyer = _participant_for(args["buyer"])
    seller = _participant_for(args["seller"])
    amount = _wei_to_uqor(args["amount"])

    order = Order.objects.filter(reference=f"SW-{escrow_id:06d}").first()
    if order is None:
        order = Order.objects.create(
            reference=f"SW-{escrow_id:06d}",
            buyer=buyer,
            seller=seller,
            quantity=1,
            unit_price_uqor=amount,
            total_uqor=amount,
            state=Order.State.ESCROW_CREATED,
        )

    escrow, created = Escrow.objects.update_or_create(
        on_chain_id=escrow_id,
        defaults={
            "order": order,
            "buyer": buyer,
            "seller": seller,
            "amount_uqor": amount,
            "delivery_deadline": datetime.fromtimestamp(int(args["deliveryDeadline"]), tz=dt_timezone.utc),
            "create_tx": event.tx_hash,
        },
    )
    # Hydrate logistics fields from the Vault struct (v4 appends them at the end)
    try:
        vault_c = _contract("SweeftVault")
        if vault_c is not None:
            on_chain = vault_c.functions.getEscrow(escrow_id).call()
            if len(on_chain) > 11:
                escrow.logistics_partner_address = on_chain[11] or ""
                escrow.logistics_amount_uqor = _wei_to_uqor(on_chain[12])
                escrow.delivery_type = "physical" if on_chain[11] else "digital"
                escrow.save(update_fields=["logistics_partner_address", "logistics_amount_uqor", "delivery_type"])
    except Exception:
        logger.exception("could not load logistics allocation for escrow %s", escrow_id)
    return {"escrow_id": escrow_id, "created": created}


def _handle_escrow_funded(event) -> dict:
    escrow = Escrow.objects.filter(on_chain_id=int(event.args["escrowId"])).first()
    if escrow:
        escrow.state = Escrow.State.FUNDED
        escrow.fund_tx = event.tx_hash
        escrow.save(update_fields=["state", "fund_tx", "updated_at"])
        escrow.order.state = Order.State.FUNDED
        escrow.order.save(update_fields=["state", "updated_at"])
    return {"escrow_id": event.args["escrowId"]}


def _escrow_state_from_chain(on_chain) -> str:
    """Map the Vault struct's status/flags to the projection's state."""
    status = int(on_chain[5])
    if bool(on_chain[9]) or status == 2:  # released / Completed
        return Escrow.State.COMPLETED
    if status == 3:
        return Escrow.State.CANCELLED
    if status == 4:
        return Escrow.State.REFUNDED
    if status == 5:
        return Escrow.State.DISPUTED
    if bool(on_chain[7]) or bool(on_chain[8]):  # confirmed / attested
        return Escrow.State.RELEASE_ELIGIBLE
    if bool(on_chain[6]):
        return Escrow.State.DELIVERED
    if status == 1:
        return Escrow.State.FUNDED
    return Escrow.State.CREATED


def _order_state_for_escrow(state: str) -> str:
    if state == Escrow.State.COMPLETED:
        return Order.State.COMPLETED
    if state in (Escrow.State.CANCELLED, Escrow.State.REFUNDED):
        return Order.State.CANCELLED
    if state == Escrow.State.CREATED:
        return Order.State.ESCROW_CREATED
    return Order.State.FUNDED


def _listing_for_escrow(seller, amount_uqor: int, created_at: int | None = None):
    """Best-effort listing link for a reconciled escrow (display metadata).

    Escrows do not store their listing id on-chain, and demo data can hold
    several listings from the same seller at the same price. Match on
    seller+price first; when that is ambiguous, use the exact block timestamp
    the purchase stamped on both the escrow (createdAt) and the listing
    (updatedAt). Only a single unambiguous match is linked.
    """
    rows = list(
        Listing.objects.filter(
            seller__evm_address__iexact=seller.evm_address,
            price_uqor=amount_uqor,
        ).order_by("-on_chain_id")[:20]
    )
    if len(rows) == 1:
        return rows[0]
    if not rows or created_at is None:
        return None
    market = _contract("SweeftMarketplace")
    if market is None:
        return None
    matches = []
    for listing in rows:
        try:
            on_chain = market.functions.getListing(int(listing.on_chain_id)).call()
        except Exception:
            continue
        if int(on_chain[7]) == int(created_at):
            matches.append(listing)
    return matches[0] if len(matches) == 1 else None


def _refresh_listing_from_chain(listing) -> None:
    """Sync one listing's status/quantity from the marketplace.

    A native purchase is invisible to the EVM backfill, so after an ephemeral
    DB rebuild the listing can still read Active even though the chain sold
    it. Only called for listings tied to reconciled escrows (a handful).
    """
    try:
        market = _contract("SweeftMarketplace")
        if market is None:
            return
        on_chain = market.functions.getListing(int(listing.on_chain_id)).call()
        status = int(on_chain[3])
        quantity = int(on_chain[2])
        new_status = {
            1: Listing.Status.ACTIVE,
            2: Listing.Status.SOLD,
            3: Listing.Status.CANCELLED,
        }.get(status, listing.status)
        fields = []
        if listing.status != new_status:
            listing.status = new_status
            fields.append("status")
        if listing.quantity != quantity:
            listing.quantity = quantity
            fields.append("quantity")
        if fields:
            fields.append("updated_at")
            listing.save(update_fields=fields)
    except Exception:
        logger.exception("could not refresh listing %s from chain", listing.on_chain_id)


def _project_escrow_from_chain(contract, escrow_id: int) -> bool:
    """Create the Order/Escrow rows for one on-chain escrow, if missing."""
    on_chain = contract.functions.getEscrow(int(escrow_id)).call()
    buyer_address, seller_address = on_chain[0], on_chain[1]
    amount_wei = int(on_chain[2])
    zero = "0x" + "0" * 40
    if not buyer_address or buyer_address.lower() == zero or amount_wei <= 0:
        return False  # unused escrow id

    buyer = _participant_for(buyer_address)
    seller = _participant_for(seller_address)
    amount_uqor = _wei_to_uqor(amount_wei)
    state = _escrow_state_from_chain(on_chain)
    order_state = _order_state_for_escrow(state)

    listing = _listing_for_escrow(
        seller, amount_uqor, created_at=int(on_chain[4])
    )
    if listing is not None:
        _refresh_listing_from_chain(listing)
        listing.refresh_from_db()
    order, _ = Order.objects.get_or_create(
        reference=f"SW-{int(escrow_id):06d}",
        defaults={
            "listing": listing,
            "buyer": buyer,
            "seller": seller,
            "quantity": 1,
            "unit_price_uqor": amount_uqor,
            "total_uqor": amount_uqor,
            "state": order_state,
        },
    )
    update_fields = []
    if order.listing_id is None and listing is not None:
        order.listing = listing
        update_fields.append("listing")
    if order.state != order_state:
        order.state = order_state
        update_fields.append("state")
    if update_fields:
        update_fields.append("updated_at")
        order.save(update_fields=update_fields)

    partner = on_chain[11] or ""
    payload = on_chain[15]
    if isinstance(payload, (bytes, bytearray)):
        payload_hash = "0x" + payload.hex()
    else:
        payload_hash = str(payload or "")

    _, created = Escrow.objects.get_or_create(
        on_chain_id=int(escrow_id),
        defaults={
            "order": order,
            "buyer": buyer,
            "seller": seller,
            "amount_uqor": amount_uqor,
            "delivery_deadline": datetime.fromtimestamp(
                int(on_chain[3]), tz=dt_timezone.utc
            ),
            "delivery_type": (
                Escrow.DeliveryType.PHYSICAL
                if partner and partner.lower() != zero
                else Escrow.DeliveryType.DIGITAL
            ),
            "logistics_partner_address": "" if partner.lower() == zero else partner,
            "logistics_amount_uqor": _wei_to_uqor(int(on_chain[12])),
            "carrier_attested": bool(on_chain[13]),
            "carrier_payload_hash": payload_hash,
            "state": state,
        },
    )
    return created


def _relink_reconciled_orders(contract) -> int:
    """Attach a listing to reconciled orders that lacked one at creation.

    A render before the boot seed has indexed listings creates the escrow
    with ``listing=None``. This pass (idempotent) links the title on the next
    sync. It only touches rows this module created (``create_tx`` blank);
    indexed/direct escrows keep their authoritative order.
    """
    linked = 0
    rows = Escrow.objects.select_related("order", "seller").filter(
        order__listing__isnull=True, create_tx=""
    )
    for escrow in rows:
        try:
            created_at = int(
                contract.functions.getEscrow(int(escrow.on_chain_id)).call()[4]
            )
        except Exception:
            created_at = None
        listing = _listing_for_escrow(
            escrow.seller, int(escrow.amount_uqor), created_at=created_at
        )
        if listing is None:
            continue
        order = escrow.order
        order.listing = listing
        order.save(update_fields=["listing", "updated_at"])
        _refresh_listing_from_chain(listing)
        linked += 1
    return linked


def reconcile_escrows_from_chain(*, escrow_ids=None, max_escrows: int = 100) -> int:
    """Fill missing Escrow rows from the Vault (chain is authoritative).

    The v11 deposit-funded purchases execute ``createEscrowWithLogistics``
    inside the marketplace call, so their escrow events never reach the
    native lane. This reconcile pass reads ``escrowCount`` and projects any
    escrow id absent from the database directly from ``getEscrow``. It is
    idempotent and also repairs any historical gap (e.g. an escrow indexed
    before its builder existed).

    Pass ``escrow_ids`` for a targeted on-demand repair (escrow detail view);
    no ``escrowCount`` read happens in that mode.
    """
    contract = _contract("SweeftVault")
    if contract is None:
        return 0

    if escrow_ids is None:
        try:
            count = int(contract.functions.escrowCount().call())
        except Exception:
            logger.exception("could not read vault escrowCount")
            return 0
        candidates = range(0, max(0, count))
    else:
        candidates = [int(i) for i in escrow_ids]

    cap = max(0, int(max_escrows))
    if escrow_ids is None:
        existing = set(Escrow.objects.values_list("on_chain_id", flat=True))
        missing = [i for i in candidates if i not in existing][:cap]
    else:
        wanted = list(candidates)
        existing = set(
            Escrow.objects.filter(on_chain_id__in=wanted).values_list(
                "on_chain_id", flat=True
            )
        )
        missing = [i for i in wanted if i not in existing][:cap]

    created = 0
    for escrow_id in missing:
        try:
            if _project_escrow_from_chain(contract, escrow_id):
                created += 1
        except Exception:
            logger.exception("could not reconcile escrow %s from chain", escrow_id)
    linked = _relink_reconciled_orders(contract)
    if created or linked:
        logger.info(
            "reconciled %s escrow(s) from chain, linked %s order(s)", created, linked
        )
    return created


def _handle_marked_delivered(event) -> dict:
    escrow = Escrow.objects.filter(on_chain_id=int(event.args["escrowId"])).first()
    if escrow:
        escrow.state = Escrow.State.DELIVERED
        escrow.save(update_fields=["state", "updated_at"])
    return {"escrow_id": event.args["escrowId"]}


def _handle_receipt_confirmed(event) -> dict:
    escrow = Escrow.objects.filter(on_chain_id=int(event.args["escrowId"])).first()
    if escrow:
        escrow.state = Escrow.State.RELEASE_ELIGIBLE
        escrow.save(update_fields=["state", "updated_at"])
    return {"escrow_id": event.args["escrowId"]}


def _handle_evidence_attested(event) -> dict:
    escrow = Escrow.objects.filter(on_chain_id=int(event.args["escrowId"])).first()
    if escrow:
        escrow.state = Escrow.State.RELEASE_ELIGIBLE
        escrow.save(update_fields=["state", "updated_at"])
        ReputationEvent.objects.get_or_create(
            escrow=escrow,
            participant=escrow.seller,
            kind=ReputationEvent.Kind.FULFILMENT_VERIFIED,
            defaults={"on_chain_tx": event.tx_hash},
        )
        _recompute(escrow.seller)
    return {"escrow_id": event.args["escrowId"]}


def _handle_funds_released(event) -> dict:
    args = event.args
    escrow = Escrow.objects.filter(on_chain_id=int(args["escrowId"])).first()
    if escrow:
        escrow.state = Escrow.State.COMPLETED
        escrow.release_tx = event.tx_hash
        # v5 emitted `pqcNonce`, v6 emits `nonce` (the nonce just consumed).
        escrow.pqc_nonce = int(args.get("pqcNonce", args.get("nonce", 0))) + 1
        escrow.save(update_fields=["state", "release_tx", "pqc_nonce", "updated_at"])
        escrow.order.state = Order.State.COMPLETED
        escrow.order.save(update_fields=["state", "updated_at"])

        for participant in (escrow.buyer, escrow.seller):
            ReputationEvent.objects.get_or_create(
                escrow=escrow,
                participant=participant,
                kind=ReputationEvent.Kind.ESCROW_COMPLETED,
                defaults={"on_chain_tx": event.tx_hash},
            )
            _recompute(participant)
    return {"escrow_id": args["escrowId"]}


def _handle_escrow_refunded(event) -> dict:
    args = event.args
    escrow = Escrow.objects.filter(on_chain_id=int(args["escrowId"])).first()
    if escrow:
        escrow.state = Escrow.State.REFUNDED
        escrow.refund_tx = event.tx_hash
        # v5 emitted `pqcNonce`, v6 emits `nonce` (the nonce just consumed).
        escrow.pqc_nonce = int(args.get("pqcNonce", args.get("nonce", 0))) + 1
        escrow.save(update_fields=["state", "refund_tx", "pqc_nonce", "updated_at"])
        escrow.order.state = Order.State.CANCELLED
        escrow.order.save(update_fields=["state", "updated_at"])
        ReputationEvent.objects.get_or_create(
            escrow=escrow,
            participant=escrow.buyer,
            kind=ReputationEvent.Kind.ESCROW_REFUNDED,
            defaults={"on_chain_tx": event.tx_hash},
        )
    return {"escrow_id": args["escrowId"]}


def _recompute(participant: Participant) -> None:
    profile, _ = ReputationProfile.objects.get_or_create(participant=participant)
    completed = ReputationEvent.objects.filter(
        participant=participant, kind=ReputationEvent.Kind.ESCROW_COMPLETED
    ).count()
    refunded = ReputationEvent.objects.filter(
        participant=participant, kind=ReputationEvent.Kind.ESCROW_REFUNDED
    ).count()
    verified = ReputationEvent.objects.filter(
        participant=participant, kind=ReputationEvent.Kind.FULFILMENT_VERIFIED
    ).count()

    profile.total_transactions = completed + refunded
    profile.successful_transactions = completed
    profile.cancelled_transactions = refunded
    profile.verified_fulfilments = verified
    profile.recompute_trust_score()
    profile.save()


# ---------------------------------------------------------------------------
# Fees and disputes
# ---------------------------------------------------------------------------


def _handle_fee_collected(event) -> dict:
    args = event.args
    escrow = Escrow.objects.filter(on_chain_id=int(args["escrowId"])).first()
    if escrow:
        escrow.fee_treasury_uqor = _wei_to_uqor(args["treasuryShare"])
        escrow.fee_dispute_uqor = _wei_to_uqor(args["disputeShare"])
        escrow.save(update_fields=["fee_treasury_uqor", "fee_dispute_uqor", "updated_at"])
    return {"escrow_id": args["escrowId"]}


def _handle_vault_dispute_raised(event) -> dict:
    escrow = Escrow.objects.filter(on_chain_id=int(event.args["escrowId"])).first()
    if escrow:
        escrow.state = Escrow.State.DISPUTED
        escrow.save(update_fields=["state", "updated_at"])
    return {"escrow_id": event.args["escrowId"]}


def _handle_dispute_resolved(event) -> dict:
    """Vault-side resolution (board settlement). Completions count for Cred."""
    args = event.args
    escrow = Escrow.objects.filter(on_chain_id=int(args["escrowId"])).first()
    if escrow is None:
        return {"escrow_id": args["escrowId"]}
    release = bool(args["releaseToSeller"])

    escrow.state = Escrow.State.COMPLETED if release else Escrow.State.REFUNDED
    escrow.save(update_fields=["state", "updated_at"])
    escrow.order.state = Order.State.COMPLETED if release else Order.State.CANCELLED
    escrow.order.save(update_fields=["state", "updated_at"])

    if release:
        for participant in (escrow.buyer, escrow.seller):
            ReputationEvent.objects.get_or_create(
                escrow=escrow,
                participant=participant,
                kind=ReputationEvent.Kind.ESCROW_COMPLETED,
                defaults={"on_chain_tx": event.tx_hash, "note": "dispute resolution"},
            )
            _recompute(participant)
    else:
        ReputationEvent.objects.get_or_create(
            escrow=escrow,
            participant=escrow.buyer,
            kind=ReputationEvent.Kind.ESCROW_REFUNDED,
            defaults={"on_chain_tx": event.tx_hash, "note": "dispute resolution"},
        )
        _recompute(escrow.buyer)
    return {"escrow_id": args["escrowId"], "release_to_seller": release}


def _handle_staked(event) -> dict:
    from apps.governance.models import ResolverProfile

    participant = _participant_for(event.args["account"])
    profile, _ = ResolverProfile.objects.get_or_create(participant=participant)
    profile.staked_uqor = _wei_to_uqor(event.args["total"])
    profile.save(update_fields=["staked_uqor", "updated_at"])
    return {"resolver": event.args["account"]}


def _handle_stake_withdrawn(event) -> dict:
    from apps.governance.models import ResolverProfile

    participant = Participant.objects.filter(evm_address__iexact=event.args["account"].lower()).first()
    if participant:
        profile, _ = ResolverProfile.objects.get_or_create(participant=participant)
        profile.staked_uqor = 0
        profile.save(update_fields=["staked_uqor", "updated_at"])
    return {"resolver": event.args["account"]}


def _handle_dispute_opened(event) -> dict:
    from datetime import datetime, timezone as dt_timezone

    from apps.governance.models import Dispute

    args = event.args
    escrow = Escrow.objects.filter(on_chain_id=int(args["escrowId"])).first()
    if escrow is None:
        return {"dispute_id": args["disputeId"]}

    dispute, _ = Dispute.objects.update_or_create(
        on_chain_id=int(args["disputeId"]),
        defaults={
            "escrow": escrow,
            "raiser": _participant_for(args["raiser"]),
            "joining_ends_at": datetime.fromtimestamp(int(args["joinEndsAt"]), tz=dt_timezone.utc),
            "voting_ends_at": datetime.fromtimestamp(int(args["votingEndsAt"]), tz=dt_timezone.utc),
            "opened_tx": event.tx_hash,
        },
    )
    # Escrow state is driven by the Vault's own events (DisputeRaised /
    # DisputeResolved) — do not touch it here or a replay could revert a
    # resolved escrow back to Disputed.
    return {"dispute_id": dispute.on_chain_id}


def _add_panel_members(dispute, members, offset: int) -> None:
    from apps.governance.models import DisputeMember

    zero = "0x" + "0" * 40
    for position, resolver in enumerate(members):
        if not resolver or resolver.lower() == zero:
            continue
        DisputeMember.objects.get_or_create(
            dispute=dispute,
            participant=_participant_for(resolver),
            defaults={"position": offset + position},
        )


def _handle_panel_selected(event) -> dict:
    from apps.governance.models import Dispute

    args = event.args
    dispute = Dispute.objects.filter(on_chain_id=int(args["disputeId"])).first()
    if dispute:
        dispute.panel_selected = True
        dispute.save(update_fields=["panel_selected", "updated_at"])
        _add_panel_members(dispute, args["members"], 0)
    return {"dispute_id": args["disputeId"]}


def _handle_dispute_decision_recorded(event) -> dict:
    from datetime import datetime, timezone as dt_timezone

    from apps.governance.models import Dispute

    args = event.args
    dispute = Dispute.objects.filter(on_chain_id=int(args["disputeId"])).first()
    if dispute:
        dispute.state = Dispute.State.RESOLVED
        dispute.release_to_seller = bool(args["releaseToSeller"])
        dispute.appeal_ends_at = datetime.fromtimestamp(int(args["finalizeAfter"]), tz=dt_timezone.utc)
        dispute.decision_tx = event.tx_hash
        dispute.save(
            update_fields=["state", "release_to_seller", "appeal_ends_at", "decision_tx", "updated_at"]
        )
    return {"dispute_id": args["disputeId"]}


def _handle_appeal_opened(event) -> dict:
    from datetime import datetime, timezone as dt_timezone

    from apps.governance.models import Dispute

    args = event.args
    dispute = Dispute.objects.filter(on_chain_id=int(args["disputeId"])).first()
    if dispute:
        dispute.state = Dispute.State.APPEALED
        dispute.appeal_bond_wei = int(args["bond"])
        dispute.appeal_voting_ends_at = datetime.fromtimestamp(
            int(args["votingEndsAt"]), tz=dt_timezone.utc
        )
        dispute.save(
            update_fields=[
                "state",
                "appeal_bond_wei",
                "appeal_voting_ends_at",
                "updated_at",
            ]
        )
    return {"dispute_id": args["disputeId"]}


def _handle_appeal_panel_selected(event) -> dict:
    from apps.governance.models import Dispute

    args = event.args
    dispute = Dispute.objects.filter(on_chain_id=int(args["disputeId"])).first()
    if dispute:
        _add_panel_members(dispute, args["members"], 10)
    return {"dispute_id": args["disputeId"]}


def _handle_appeal_voted(event) -> dict:
    from apps.governance.models import Dispute, DisputeMember

    args = event.args
    dispute = Dispute.objects.filter(on_chain_id=int(args["disputeId"])).first()
    if dispute:
        member = DisputeMember.objects.filter(
            dispute=dispute,
            participant__evm_address__iexact=args["resolver"].lower(),
            position__gte=10,
        ).first()
        if member:
            member.vote_release = bool(args["releaseToSeller"])
            member.save(update_fields=["vote_release"])
        # Recount for replay safety.
        dispute.appeal_votes_for_release = dispute.members.filter(
            position__gte=10, vote_release=True
        ).count()
        dispute.appeal_votes_for_refund = dispute.members.filter(
            position__gte=10, vote_release=False
        ).count()
        dispute.save(
            update_fields=[
                "appeal_votes_for_release",
                "appeal_votes_for_refund",
                "updated_at",
            ]
        )
    return {"dispute_id": args["disputeId"]}


def _handle_appeal_resolved(event) -> dict:
    from apps.governance.models import Dispute

    args = event.args
    dispute = Dispute.objects.filter(on_chain_id=int(args["disputeId"])).first()
    if dispute:
        dispute.release_to_seller = bool(args["releaseToSeller"])
        dispute.save(update_fields=["release_to_seller", "updated_at"])
    return {"dispute_id": args["disputeId"]}


def _handle_resolver_voted(event) -> dict:
    from apps.governance.models import Dispute, DisputeMember

    args = event.args
    dispute = Dispute.objects.filter(on_chain_id=int(args["disputeId"])).first()
    if dispute:
        member = DisputeMember.objects.filter(
            dispute=dispute,
            participant__evm_address__iexact=args["resolver"].lower(),
            position__lt=10,
        ).first()
        if member:
            member.vote_release = bool(args["releaseToSeller"])
            member.save(update_fields=["vote_release"])
        # Recount instead of incrementing — handlers must be replay-safe.
        first_panel = dispute.members.filter(position__lt=10)
        dispute.votes_for_release = first_panel.filter(vote_release=True).count()
        dispute.votes_for_refund = first_panel.filter(vote_release=False).count()
        dispute.save(update_fields=["votes_for_release", "votes_for_refund", "updated_at"])
    return {"dispute_id": args["disputeId"]}


def _handle_dispute_settled(event) -> dict:
    from apps.governance.models import Dispute

    args = event.args
    dispute = Dispute.objects.filter(on_chain_id=int(args["disputeId"])).first()
    if dispute:
        dispute.state = Dispute.State.FINAL
        dispute.release_to_seller = bool(args["releaseToSeller"])
        dispute.settled_tx = event.tx_hash
        dispute.save(update_fields=["state", "release_to_seller", "settled_tx", "updated_at"])
    return {"dispute_id": args["disputeId"]}


def _handle_reward_claimed(event) -> dict:
    from django.db.models import Sum

    from apps.governance.models import Dispute, DisputeMember, ResolverProfile

    args = event.args
    dispute = Dispute.objects.filter(on_chain_id=int(args["disputeId"])).first()
    if dispute:
        member = DisputeMember.objects.filter(
            dispute=dispute, participant__evm_address__iexact=args["resolver"].lower()
        ).first()
        if member:
            member.claimed = True
            member.claimed_uqor = _wei_to_uqor(args["amount"])
            member.save(update_fields=["claimed", "claimed_uqor"])

        profile, _ = ResolverProfile.objects.get_or_create(participant=_participant_for(args["resolver"]))
        # Recompute from member claims — replay-safe.
        total = (
            DisputeMember.objects.filter(participant=profile.participant, claimed=True).aggregate(
                total=Sum("claimed_uqor")
            )["total"]
            or 0
        )
        profile.rewards_claimed_uqor = total
        profile.save(update_fields=["rewards_claimed_uqor", "updated_at"])
    return {"dispute_id": args["disputeId"]}


# ---------------------------------------------------------------------------
# Governance proposals
# ---------------------------------------------------------------------------

_ADD_VERIFIER_SELECTOR = "0x7065cb48"  # addVerifier(address)
_REMOVE_VERIFIER_SELECTOR = "0xfcec1d9b"  # removeVerifier(address)


def _proposal_kind(call_data: str) -> str:
    from apps.governance.models import Proposal

    if call_data.startswith(_ADD_VERIFIER_SELECTOR):
        return Proposal.Kind.VERIFIER_APPROVAL
    if call_data.startswith(_REMOVE_VERIFIER_SELECTOR):
        return Proposal.Kind.VERIFIER_REMOVAL
    return Proposal.Kind.OTHER


def _handle_proposal_created(event, *, has_target: bool) -> dict:
    from datetime import datetime, timezone as dt_timezone

    from apps.governance.models import Proposal

    args = event.args
    proposal_id = int(args["proposalId"])

    call_data = args.get("callData", "") if has_target else ""
    call_data_hex = "0x" + bytes(call_data).hex() if isinstance(call_data, (bytes, bytearray)) else str(call_data)

    proposal, _ = Proposal.objects.update_or_create(
        on_chain_id=proposal_id,
        defaults={
            "proposer": _participant_for(args["proposer"]),
            "kind": _proposal_kind(call_data_hex) if call_data_hex.startswith("0x") and len(call_data_hex) > 2 else Proposal.Kind.OTHER,
            "title": args.get("title", f"Proposal #{proposal_id}"),
            "description": "",
            "voting_ends_at": datetime.fromtimestamp(int(args["votingEndsAt"]), tz=dt_timezone.utc),
            "payload": {
                "target": args.get("target", ""),
                "call_data": call_data_hex,
                "description_hash": "",
            },
            "state": Proposal.State.OPEN,
        },
    )
    return {"proposal_id": proposal.on_chain_id}


def _handle_proposal_voted(event) -> dict:
    from apps.governance.models import Proposal, Vote

    args = event.args
    proposal = Proposal.objects.filter(on_chain_id=int(args["proposalId"])).first()
    if proposal and "voter" in args:
        choice = {1: Vote.Choice.FOR, 2: Vote.Choice.AGAINST, 3: Vote.Choice.ABSTAIN}.get(
            int(args["choice"]), Vote.Choice.ABSTAIN
        )
        Vote.objects.get_or_create(
            proposal=proposal,
            voter=_participant_for(args["voter"]),
            defaults={"choice": choice},
        )
    return {"proposal_id": args["proposalId"]}


def _handle_proposal_executed(event) -> dict:
    from apps.governance.models import Proposal

    proposal = Proposal.objects.filter(on_chain_id=int(event.args["proposalId"])).first()
    if proposal:
        proposal.state = Proposal.State.EXECUTED
        proposal.execution_tx = event.tx_hash
        proposal.save(update_fields=["state", "execution_tx"])
    return {"proposal_id": event.args["proposalId"]}


def _handle_proposal_rejected(event) -> dict:
    from apps.governance.models import Proposal

    proposal = Proposal.objects.filter(on_chain_id=int(event.args["proposalId"])).first()
    if proposal:
        proposal.state = Proposal.State.REJECTED
        proposal.save(update_fields=["state"])
    return {"proposal_id": event.args["proposalId"]}


def _handle_proposal_terminal(state):
    """Build a replay-safe handler that marks a proposal in a terminal state."""

    def _handle(event) -> dict:
        from apps.governance.models import Proposal

        proposal = Proposal.objects.filter(on_chain_id=int(event.args["proposalId"])).first()
        if proposal:
            proposal.state = state
            proposal.save(update_fields=["state"])
        return {"proposal_id": event.args["proposalId"]}

    return _handle


def _handle_carrier_attested(event) -> dict:
    args = event.args
    escrow = Escrow.objects.filter(on_chain_id=int(args["escrowId"])).first()
    if escrow:
        escrow.carrier_attested = True
        escrow.carrier_payload_hash = "0x" + bytes(args["payloadHash"]).hex()
        escrow.save(update_fields=["carrier_attested", "carrier_payload_hash", "updated_at"])
        # Also count as fulfilment evidence (same reputation hook as oracle)
        ReputationEvent.objects.get_or_create(
            escrow=escrow,
            participant=escrow.seller,
            kind=ReputationEvent.Kind.FULFILMENT_VERIFIED,
            defaults={"on_chain_tx": event.tx_hash, "note": "carrier attestation"},
        )
        _recompute(escrow.seller)
    return {"escrow_id": args["escrowId"]}

def _handle_carrier_registered(event) -> dict:
    return {"carrier": event.args.get("carrier")}

def _handle_seed_checkpointed(event) -> dict:
    return {"dispute_id": event.args.get("disputeId"), "round": event.args.get("round")}

def _handle_carrier_removed(event) -> dict:
    return {"carrier": event.args.get("carrier")}

def _handle_logistics_paid(event) -> dict:
    return {"escrow_id": event.args.get("escrowId")}

def _handle_credits_noop(event) -> dict:
    # Credits are read live from the Vault (relayer.vault_credits) and never
    # projected: recording them here would duplicate on-chain state in the DB.
    # The handler exists so every fetched event has an explicit disposition
    # instead of silently falling through.
    return {"account": event.args.get("account"), "amount": event.args.get("amount")}


def _handle_registry_noop(event) -> dict:
    # Verifier membership is read live from the registry
    # (relayer.is_verifier / Vault._isVerifier); the board's Slashed event
    # is likewise informational — the resulting stake change arrives as a
    # StakeWithdrawn (or is settled in DisputeSettled). Record-only.
    return {"account": event.args.get("account") or event.args.get("verifier")}

HANDLERS = {
    ("SweeftMarketplace", "ListingCreated"): _handle_listing_created,
    ("SweeftMarketplace", "ListingPurchased"): _handle_listing_purchased,
    ("SweeftMarketplace", "ListingPriceUpdated"): _handle_listing_price_updated,
    ("SweeftMarketplace", "ListingCancelled"): _handle_listing_cancelled,
    ("SweeftVault", "EscrowCreated"): _handle_escrow_created,
    ("SweeftVault", "CarrierAttested"): _handle_carrier_attested,
    ("SweeftVault", "CarrierRegistered"): _handle_carrier_registered,
    ("SweeftVault", "CarrierRemoved"): _handle_carrier_removed,
    ("SweeftVault", "LogisticsPaid"): _handle_logistics_paid,
    ("SweeftVault", "EscrowFunded"): _handle_escrow_funded,
    ("SweeftVault", "MarkedDelivered"): _handle_marked_delivered,
    ("SweeftVault", "ReceiptConfirmed"): _handle_receipt_confirmed,
    ("SweeftVault", "EvidenceAttested"): _handle_evidence_attested,
    ("SweeftVault", "FundsReleased"): _handle_funds_released,
    ("SweeftVault", "EscrowRefunded"): _handle_escrow_refunded,
    ("SweeftVault", "DisputeRaised"): _handle_vault_dispute_raised,
    ("SweeftVault", "DisputeResolved"): _handle_dispute_resolved,
    ("SweeftVault", "FeeCollected"): _handle_fee_collected,
    ("SweeftVault", "CreditsAccrued"): _handle_credits_noop,
    ("SweeftVault", "CreditsWithdrawn"): _handle_credits_noop,
    ("SweeftDisputeBoard", "Staked"): _handle_staked,
    ("SweeftDisputeBoard", "StakeWithdrawn"): _handle_stake_withdrawn,
    ("SweeftDisputeBoard", "DisputeOpened"): _handle_dispute_opened,
    ("SweeftDisputeBoard", "PanelSelected"): _handle_panel_selected,
    ("SweeftDisputeBoard", "ResolverVoted"): _handle_resolver_voted,
    ("SweeftDisputeBoard", "DisputeDecisionRecorded"): _handle_dispute_decision_recorded,
    ("SweeftDisputeBoard", "SeedCheckpointed"): _handle_seed_checkpointed,
    ("SweeftDisputeBoard", "AppealOpened"): _handle_appeal_opened,
    ("SweeftDisputeBoard", "AppealPanelSelected"): _handle_appeal_panel_selected,
    ("SweeftDisputeBoard", "AppealResolverVoted"): _handle_appeal_voted,
    ("SweeftDisputeBoard", "AppealResolved"): _handle_appeal_resolved,
    ("SweeftDisputeBoard", "DisputeSettled"): _handle_dispute_settled,
    ("SweeftDisputeBoard", "RewardClaimed"): _handle_reward_claimed,
    ("SweeftDisputeBoard", "Slashed"): _handle_registry_noop,
    ("SweeftOracleRegistry", "VerifierAdded"): _handle_registry_noop,
    ("SweeftOracleRegistry", "VerifierRemoved"): _handle_registry_noop,
    ("SweeftDAO", "ProposalCreated"): lambda e: _handle_proposal_created(e, has_target=False),
    ("SweeftDAO", "VoteCast"): _handle_proposal_voted,
    ("SweeftDAO", "ProposalExecuted"): _handle_proposal_executed,
    ("SweeftDAO", "ProposalRejected"): _handle_proposal_rejected,
    ("SweeftDAO2", "ProposalCreated"): lambda e: _handle_proposal_created(e, has_target=True),
    ("SweeftDAO2", "VoteCast"): _handle_proposal_voted,
    ("SweeftDAO2", "ProposalExecuted"): _handle_proposal_executed,
    ("SweeftDAO2", "ProposalRejected"): _handle_proposal_rejected,
    ("SweeftDAO2", "ProposalCancelled"): _handle_proposal_terminal("cancelled"),
    ("SweeftDAO2", "ProposalExpired"): _handle_proposal_terminal("expired"),
    ("SweeftDAO2", "ProposalFailed"): _handle_proposal_terminal("failed"),
    ("SweeftDAO2", "ProposalVetoed"): _handle_proposal_terminal("vetoed"),
}
