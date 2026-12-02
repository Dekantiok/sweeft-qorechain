"""Marketplace views — discovery over the indexed on-chain listings."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path

from django.conf import settings
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET, require_POST

from .models import Category, Listing

logger = logging.getLogger(__name__)


def home(request):
    """Landing page: live strip is indexed data only (chain reads are cached)."""
    from django.db.models import Sum

    from apps.blockchain.views import maybe_auto_sync

    maybe_auto_sync()

    from apps.escrow.models import Escrow

    recent = Listing.objects.filter(status=Listing.Status.ACTIVE).select_related("seller", "category")[:6]
    completed = Escrow.objects.filter(state=Escrow.State.COMPLETED)
    released = completed.aggregate(total=Sum("amount_uqor"))["total"] or 0

    from apps.ai.views import assistant_context

    context = {
        "recent_listings": recent,
        "wallet_attached": bool(request.session.get("wallet_account")),
        "stats": {
            "listings_live": Listing.objects.filter(status=Listing.Status.ACTIVE).count(),
            "escrows_settled": completed.count(),
            "released_qor": f"{int(released) / 1_000_000:.4f}".rstrip("0").rstrip("."),
        },
    }
    context.update(assistant_context(request))
    return render(request, "marketplace/home.html", context)


def listing_list(request):
    from apps.blockchain.views import maybe_auto_sync

    maybe_auto_sync()

    listings = Listing.objects.select_related("seller", "category")

    query = request.GET.get("q", "").strip()
    category = request.GET.get("category", "").strip()
    status = request.GET.get("status", "active").strip()

    if query:
        listings = listings.filter(Q(title__icontains=query) | Q(description__icontains=query))
    if category:
        listings = listings.filter(category__slug=category)
    if status and status != "all":
        listings = listings.filter(status=status)

    return render(
        request,
        "marketplace/list.html",
        {
            "listings": listings,
            "categories": Category.objects.all(),
            "query": query,
            "active_category": category,
            "active_status": status,
        },
    )


def listing_detail(request, listing_id: int):
    listing = get_object_or_404(
        Listing.objects.select_related("seller", "category"), on_chain_id=listing_id
    )
    import os

    wallet = request.session.get("wallet_account") or {}
    # Note: the session value is a dict ("evm", "qor", ...), never a string;
    # calling .lower() on it crashed every connected-wallet detail view.
    is_seller = bool(
        wallet.get("evm")
        and listing.seller
        and wallet["evm"].lower() == (listing.seller.evm_address or "").lower()
    )
    return render(
        request,
        "marketplace/detail.html",
        {
            "listing": listing,
            "marketplace_address": os.getenv("SWEEFT_MARKETPLACE_ADDRESS", ""),
            "marketplace_factory_address": os.getenv("SWEEFT_MARKETPLACE_DEPOSIT_FACTORY_ADDRESS", "") or "0xe40Ad347deFda0C18e1484cEeEA910439B9A9C9c",
            "is_seller": is_seller,
            "wallet_evm": str(wallet.get("evm") or ""),
        },
    )


def listing_new(request):
    """Seller form: metadata is stored hash-anchored, then published on-chain."""
    import os

    demo_carrier_address = ""
    try:
        from apps.logistics.carriers import demo_carrier_keypair

        _, _, demo_carrier_address = demo_carrier_keypair()
    except Exception:
        pass

    return render(
        request,
        "marketplace/new.html",
        {
            "marketplace_address": os.getenv("SWEEFT_MARKETPLACE_ADDRESS", ""),
            "demo_carrier_address": demo_carrier_address,
        },
    )


@require_GET
def buy_check(request, listing_id: int):
    """Preflight for the wallet Buy button: on-chain truth before signing.

    The DB projection lags EVM-lane sales, so a listing can look ACTIVE
    locally while already Sold on-chain — spending into that reverts with
    an opaque cross-VM error. This endpoint reads the contract directly
    and refuses with a copyable reason instead. Never moves funds.
    """
    from django.http import JsonResponse

    from .models import Listing

    listing = Listing.objects.filter(on_chain_id=listing_id).first()
    if listing is None:
        return JsonResponse({"ok": False, "error": "listing not found"}, status=404)

    wallet = (request.session.get("wallet_account") or {}).get("evm", "") or ""
    seller_evm = (listing.seller.evm_address or "") if listing.seller else ""
    if wallet and seller_evm and wallet.lower() == seller_evm.lower():
        return JsonResponse(
            {"ok": False, "error": "cannot buy your own listing — switch wallets or pick another item", "code": "self_buy"},
            status=403,
        )

    try:
        from integrations.qorechain.client import get_evm_client
        from integrations.qorechain.contracts import artifact_path, contract_address
        from integrations.qorechain.contracts_base import load_abi, make_contract

        w3 = get_evm_client()
        market_addr = contract_address("SweeftMarketplace")
        if not market_addr:
            raise RuntimeError("SWEEFT_MARKETPLACE_ADDRESS not configured")
        market = make_contract(w3, market_addr, load_abi(artifact_path("SweeftMarketplace")))
        on_chain = market.functions.getListing(int(listing_id)).call()
        status = int(on_chain[3])
        if status != 1:
            listing.status = Listing.Status.SOLD if status == 2 else Listing.Status.CANCELLED
            listing.save(update_fields=["status"])
            return JsonResponse(
                {
                    "ok": False,
                    "error": f"listing #{listing_id} is no longer active on chain (sold or cancelled) — pick another item",
                    "code": "stale",
                },
                status=409,
            )
        # v11 split-fund wiring: the marketplace must point at the factory
        # the browser will fund through — otherwise bindDeposit pulls from
        # a vault the master never reads and the spend reverts opaquely.
        import os as _os

        expected_factory = (
            _os.getenv("SWEEFT_MARKETPLACE_DEPOSIT_FACTORY_ADDRESS", "")
            or "0xe40Ad347deFda0C18e1484cEeEA910439B9A9C9c"
        )
        try:
            wired_factory = market.functions.depositFactory().call()
        except Exception:
            wired_factory = None
        if (
            isinstance(wired_factory, str)
            and wired_factory.startswith("0x")
            and wired_factory.lower() != expected_factory.lower()
        ):
            return JsonResponse(
                {
                    "ok": False,
                    "error": (
                        "marketplace deposit factory is not wired as expected "
                        f"(on-chain {wired_factory}, expected {expected_factory}) — "
                        "bindDeposit would revert; contact the operator"
                    ),
                    "code": "factory",
                },
                status=409,
            )
        # Carrier precheck: escrow creation reverts with NotCarrier when
        # the listing's logistics partner is set but no longer registered.
        try:
            partner = on_chain[8] if len(on_chain) > 9 else None
            fee = int(on_chain[9]) if len(on_chain) > 9 else 0
            if partner and str(partner).lower() not in ("0x" + "0" * 40,) and fee > 0:
                import os as _os2

                from integrations.qorechain.contracts_base import (
                    artifact_path as _artifact_path,
                )

                vault_addr = _os2.getenv("SWEEFT_VAULT_ADDRESS", "")
                if vault_addr:
                    from integrations.qorechain.contracts_base import (
                        load_abi as _load_abi,
                    )
                    from integrations.qorechain.contracts_base import (
                        make_contract as _make,
                    )

                    vault = _make(w3, vault_addr, _load_abi(_artifact_path("SweeftVault")))
                    if not vault.functions.isCarrier(w3.to_checksum_address(partner)).call():
                        return JsonResponse(
                            {
                                "ok": False,
                                "error": f"listing's carrier {partner} is no longer registered — the seller must update the listing before it can be bought",
                                "code": "carrier",
                            },
                            status=409,
                        )
        except Exception:
            pass  # unreadable — the spend will surface the real revert
        # Buyer PQ key: vault escrow creation requires a registered AND
        # proven ML-DSA-87 key — without it purchaseFromDeposit reverts
        # with GuardianKeyNotRegistered/Proven (opaque crossvm 14). Fail
        # fast here with a copyable reason instead.
        buyer_key = {"registered": None, "proven": None}
        if wallet:
            try:
                from apps.participants.wallet import _pqc_status_via_precompile

                st = _pqc_status_via_precompile(wallet)
                # The precompile helper (and qorsdk.fetch_pqc_status) name this
                # field ``possession_proven``. Reading ``proven`` here always
                # answered False and refused every buyer, proven or not.
                buyer_key = {
                    "registered": bool(st.get("registered")),
                    "proven": bool(st.get("possession_proven")),
                }
                if not st.get("registered"):
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": "your wallet has no ML-DSA-87 key registered on chain — open QoreX and register/prove it first, then retry",
                            "code": "buyer_key",
                            "buyer_key": buyer_key,
                        },
                        status=409,
                    )
                if not st.get("possession_proven"):
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": "your wallet's ML-DSA-87 key is registered but not proven — prove possession in QoreX first, then retry",
                            "code": "buyer_key_unproven",
                            "buyer_key": buyer_key,
                        },
                        status=409,
                    )
            except Exception:
                pass  # chain read failed — leave buyer_key unknown, spend will surface it
        return JsonResponse(
            {
                "ok": True,
                "listing_id": int(listing_id),
                "price_uqor": str(int(on_chain[1])),
                "seller_evm": on_chain[0],
                "on_chain_status": "Active",
                "deposit_factory": expected_factory,
                "buyer_key": buyer_key,
            }
        )
    except JsonResponse:
        raise
    except Exception as exc:  # noqa: BLE001 — chain read failure is a refusal, not a 500
        return JsonResponse({"ok": False, "error": f"on-chain check failed: {exc}"}, status=502)


@require_POST
def api_metadata(request):
    """Store listing metadata JSON; return the URI and the SHA-256 the chain will carry.

    The hash is computed over the exact stored bytes, so a buyer can fetch the
    file and verify it against the on-chain hash.
    """
    try:
        payload = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid JSON body"}, status=400)

    # Require a connected wallet; the seller identity comes from the session,
    # never from client-supplied JSON.
    wallet = (request.session.get("wallet_account") or {}).get("evm", "").lower()
    if not wallet:
        return JsonResponse({"error": "connect your wallet first"}, status=401)

    title = str(payload.get("title", "")).strip()
    if not title:
        return JsonResponse({"error": "title is required"}, status=400)

    metadata = {
        "title": title[:200],
        "description": str(payload.get("description", ""))[:4000],
        "category": str(payload.get("category", "")).strip()[:80],
        "seller_evm": wallet,
        "created_at": int(time.time()),
        "sweeft_metadata_version": 1,
    }

    raw = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(raw).hexdigest()

    directory = Path(settings.MEDIA_ROOT) / "listing-metadata"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{digest}.json").write_bytes(raw)

    uri = request.build_absolute_uri(f"{settings.MEDIA_URL}listing-metadata/{digest}.json")
    return JsonResponse({"uri": uri, "hash": "0x" + digest, "metadata": metadata})
