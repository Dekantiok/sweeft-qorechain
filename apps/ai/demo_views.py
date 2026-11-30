"""One-click judge demo: seeded negotiation + settlement on Diana.

Runs a fully seeded negotiation + settlement using DEMO accounts only
(index 1 seller, index 11 buyer — already funded, PQ registered).
No judge wallet is involved and no judge funds move.

Honest framing (also in the JSON response):
  * These are team-run demo wallets on Diana testnet. The seller quote
    signature is produced with server custody (see below) — this is
    NOT how real users sign (real users sign wallet-side in QoreX).
  * The response's ``note`` says so verbatim.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from datetime import timedelta

from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET

logger = logging.getLogger(__name__)

DEMO_SELLER_INDEX = 1
DEMO_BUYER_INDEX = 11

# Verbatim honest framing required in responses.
DEMO_NOTE = "demo accounts (team-run), not a judge user"

# Demo-only server custody marker (testnet only).
DEMO_CUSTODY_NOTE = (
    "demo custody, testnet-only: the seller ML-DSA-87 signature was produced "
    "server-side from the team-run demo seller key. Real users sign "
    "wallet-side in QoreX; the server never signs for them."
)


def _mnemonic() -> str:
    value = os.getenv("SWEEFT_DEPLOYER_MNEMONIC", "").strip().strip("\x22").strip("\x27")
    if not value:
        raise RuntimeError(
            "SWEEFT_DEPLOYER_MNEMONIC missing — demo custody needs the team mnemonic"
        )
    return value


def _unified(index: int):
    """Derive unified account (same derivation as tools/qor_lib.account)."""
    from qorsdk import derive_unified_account

    return derive_unified_account(_mnemonic(), index=index)


def _seller_index_for(evm_address: str) -> int | None:
    """Resolve a team seller's mnemonic index from their EVM address.

    The v11 inventory was created by several team wallets (idx 2-5, ...),
    while the original demo assumed seller idx1 only. The team mnemonic is
    server-side in this demo path, so any team seller's key can sign —
    resolve which index owns the listing instead of hardcoding idx1.
    """
    want = (evm_address or "").lower()
    if not want:
        return None
    for i in range(0, 64):
        try:
            if _unified(i).evm.lower() == want:
                return i
        except Exception:
            continue
    return None


def _marketplace():
    """Web3 contract handle for SweeftMarketplace (reads)."""
    from integrations.qorechain.client import get_evm_client
    from integrations.qorechain.contracts import artifact_path, contract_address
    from integrations.qorechain.contracts_base import load_abi, make_contract

    address = contract_address("SweeftMarketplace")
    if not address:
        raise RuntimeError("SWEEFT_MARKETPLACE_ADDRESS not configured")
    w3 = get_evm_client()
    market = make_contract(w3, address, load_abi(artifact_path("SweeftMarketplace")))
    return w3, market, address


def _pick_demo_listing(seller_unified=None):
    """Cheapest ACTIVE team-seller listing (DB), any team seller.

    Originally idx1-only; the v11 inventory spans several team wallets, so
    the picker now takes the cheapest active listing from ANY team seller
    (judge wallets are never seeded, so any DB seller is team-run). The
    actual signing key is resolved per-listing via `_seller_index_for`.
    Zero-price rows (DB projection artefacts) are skipped — they cannot be
    quoted. Cheapest-first keeps the repeatable demo cheap and deterministic.
    """
    from apps.marketplace.models import Listing

    listing = (
        Listing.objects.filter(
            status=Listing.Status.ACTIVE,
            price_uqor__gt=0,
        )
        .order_by("price_uqor", "on_chain_id")
        .first()
    )
    if listing is not None:
        return listing
    # Fallback to case-insensitive just in case storage case differs.
    return (
        Listing.objects.filter(
            status=Listing.Status.ACTIVE,
            seller__evm_address__iexact=seller_evm_lc,
            price_uqor__gt=0,
        )
        .order_by("price_uqor", "on_chain_id")
        .first()
    )


def _create_fresh_demo_listing(seller_unified, marketplace_address):
    """Fallback when no ACTIVE seeded listing exists: create one on chain.

    Creates a fresh native listing via integrations/qorechain/
    native_relayer.native_call (createListing, seller idx1), then inserts
    the matching DB projection row. Returns (listing, create_tx_hash).
    """
    from integrations.qorechain.native_relayer import native_call

    price_uqor = 60_000  # 0.06 QOR demo asking
    price_wei = price_uqor * 10**12
    metadata = {
        "title": "Demo negotiation item",
        "description": "Team-run demo listing for the one-click judge demo.",
        "category": "digital",
        "seller_index": DEMO_SELLER_INDEX,
        "seed": "demo-run",
        "sweeft_metadata_version": 1,
    }
    raw = json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode()
    digest = "0x" + hashlib.sha256(raw).hexdigest()
    uri = "https://sweeft-qorechain.onrender.com/static/metadata/listings/demo-run.json"

    tx_hash = native_call(
        account_index=DEMO_SELLER_INDEX,
        to_evm=marketplace_address,
        fn_name="createListing",
        contract_name="SweeftMarketplace",
        args_list=[price_wei, 1, uri, bytes.fromhex(digest[2:])],
        value_wei=0,
    )

    # Read back the new on-chain id (listingCount - 1).
    w3, market, _ = _marketplace()
    new_id = int(market.functions.listingCount().call()) - 1

    from apps.marketplace.models import Listing
    from apps.participants.models import Participant

    seller = Participant.objects.filter(evm_address__iexact=seller_unified.evm).first()
    if seller is None:
        seller = Participant.objects.create(
            display_name=f"Demo seller idx{DEMO_SELLER_INDEX}",
            evm_address=seller_unified.evm.lower(),
            qor_address=seller_unified.cosmos,
            wallet_linked_at=timezone.now(),
        )
    listing = Listing.objects.create(
        on_chain_id=new_id,
        seller=seller,
        title=metadata["title"],
        description=metadata["description"],
        price_uqor=price_uqor,
        quantity=1,
        status=Listing.Status.ACTIVE,
        metadata_uri=uri,
        metadata_hash=digest,
        delivery_type="digital",
        created_tx=tx_hash,
    )
    return listing, tx_hash


def _ensure_demo_mandate(listing):
    """Create/load the demo SellerAgentMandate (migrate-safe).

    Floor = 60% of asking, target = 85% of asking, auto_accept=True.
    Creates the row if missing; reactivates an expired/paused one in place
    (keeping its stored floor/target). Never leaks floor/target to buyers —
    the demo response only exposes the desk quote (target) price.
    """
    from apps.ai.models import SellerAgentMandate

    existing = (
        SellerAgentMandate.objects.filter(listing=listing, seller=listing.seller)
        .order_by("-created_at")
        .first()
    )
    if existing is not None:
        now = timezone.now()
        if (
            existing.state != SellerAgentMandate.State.ACTIVE
            or existing.expires_at < now
        ):
            existing.state = SellerAgentMandate.State.ACTIVE
            existing.expires_at = now + timedelta(days=30)
            existing.save(update_fields=["state", "expires_at", "updated_at"])
        return existing

    asking_uqor = int(listing.price_uqor or 0)
    floor_uqor = int(round(asking_uqor * 0.60))
    target_uqor = int(round(asking_uqor * 0.85))
    mandate = SellerAgentMandate.objects.create(
        listing=listing,
        seller=listing.seller,
        floor_uqor=floor_uqor,
        target_uqor=target_uqor,
        strategy=SellerAgentMandate.Strategy.BALANCED,
        max_rounds=5,
        auto_accept=True,
        state=SellerAgentMandate.State.ACTIVE,
        expires_at=timezone.now() + timedelta(days=30),
    )
    return mandate


def _sign_demo_quote(seller_unified, message: bytes) -> bytes:
    """Server custody for DEMO sellers only — sign with their ML-DSA-87 key.

    Same pattern the seeded e2e used before the wallet-side change:
    qorsdk.pqc_sign over the exact buildQuoteMessage bytes. Testnet-only,
    demo wallets only. Real users sign wallet-side in QoreX.
    """
    from qorsdk import pqc_sign

    # DEMO CUSTODY (testnet-only): the team-run demo seller key signs here.
    return pqc_sign(seller_unified.pqc.secret_key, message)


def _settle_via_evm(buyer_unified, marketplace_address, listing_id: int,
                     delivery_deadline: int, quote_price_wei: int,
                     expires_at: int, metadata_hash: bytes, signature: bytes) -> str:
    """Demo-only fallback settlement (testnet, team-run wallets) via tools/qor_lib.

    Browser users never take this path: they sign via QoreX native and the
    Cosmos lane invokes the same contracts. This fallback exists only because
    Diana currently rejects payable cross-VM (``funds`` > 0) and
    purchaseWithQuote needs msg.value == quotePrice. It opens the demo
    buyer's authorization window (demo tooling only), then sends the call.

    Returns the tx hash hex string.
    """
    import sys
    from pathlib import Path

    repo = Path(__file__).resolve().parent.parent.parent
    tools = repo / "tools"
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    if str(repo) not in sys.path:
        sys.path.insert(0, str(repo))
    import qor_lib as lib  # type: ignore

    w3 = lib.get_w3()
    market = lib.contract(w3, "SweeftMarketplace")
    # Demo tooling only: ensure the demo buyer's authorization window is live
    # (browser users never use windows — native needs none). Best-effort when
    # the native REST lane is unreachable (e.g. Render's sandbox cannot
    # resolve the REST host while the EVM RPC resolves fine): the window state
    # (opened with 17280 blocks of headroom) is long-lived on-chain, and the
    # tx reverts honestly if it ever closes.
    try:
        lib.ensure_evm_window(
            buyer_unified,
            blocks=17280,
            max_txs=500,
            max_value=200_000_000,
            min_txs=10,
            min_value=quote_price_wei // 10**12 + 1,
        )
    except Exception as exc:  # noqa: BLE001 — REST down: rely on the long-lived window
        import logging as _logging

        _logging.getLogger(__name__).warning(
            "demo-run: window ensure skipped (REST unreachable: %s); "
            "sending on the standing window, chain will revert if closed",
            exc,
        )
    result = lib.send_evm_expect_success(
        w3,
        buyer_unified,
        market.functions.purchaseWithQuote(
            listing_id, delivery_deadline, quote_price_wei, expires_at, metadata_hash, signature
        ),
        value=quote_price_wei,
        gas=2_000_000,
    )
    return result["hash"]


def _error_text(exc: BaseException) -> str:
    """Best-effort text of an exception incl. HTTP response body + chain.

    httpx's HTTPStatusError str() is only the generic
    "Server error '500 ... for url ..." line; the chain's
    "cannot transfer funds" detail lives in the response body, and
    qorsdk errors may be wrapped with __cause__/__context__.
    """
    parts: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        parts.append(f"{type(current).__name__}: {current}")
        response = getattr(current, "response", None)
        body = getattr(response, "text", None)
        if isinstance(body, str) and body:
            parts.append(body)
        current = getattr(current, "__cause__", None) or getattr(
            current, "__context__", None
        )
    return "\n".join(parts)


def _native_funds_unsupported(exc: BaseException) -> bool:
    """True when Diana rejects payable cross-VM with `funds`.

    The chain rule (verified live on Diana): a MsgCrossVMCall into the EVM
    lane cannot carry funds — simulation fails with
    "the evm lane cannot transfer funds; send them separately:
    invalid cross-VM message". purchaseWithQuote is payable
    (msg.value == quotePrice), so the native lane cannot settle it;
    the EVM lane (tools/qor_lib) is the only settlement path.
    """
    text = _error_text(exc)
    return "cannot transfer funds" in text or "invalid cross-VM message" in text


def _native_transport_failed(exc: BaseException) -> bool:
    """True when the native REST lane is unreachable (DNS/connect).

    Some deploy environments (e.g. Render's sandbox) cannot resolve the
    QoreChain REST host while the EVM RPC resolves fine. In that case the
    native attempt can never succeed and must route to the EVM fallback
    immediately instead of burning retries.
    """
    text = _error_text(exc)
    return any(
        marker in text
        for marker in (
            "Name or service not known",
            "Errno -2",
            "gaierror",
            "ConnectError",
            "Failed to establish a new connection",
            "Failed to connect",
            "NewConnectionError",
            "Max retries exceeded",
        )
    )


def _run_demo_settlement(listing, mandate, seller_unified, buyer_unified):
    """Negotiate → sign → settle. Returns (tx_hash, desk_quote_qor).

    Settlement goes through the native relayer (MsgCrossVMCall,
    integrations/qorechain/native_relayer.native_call) with
    purchaseWithQuote from buyer idx11. The ABI bytes argument is encoded
    via eth_abi in native_relayer._encode_calldata — verified supported
    for the dynamic `bytes` signature type.

    However, Diana rejects payable cross-VM (`funds` > 0) with
    "invalid cross-VM message: the evm lane cannot transfer funds"
    (see _native_funds_unsupported). purchaseWithQuote needs
    msg.value == quotePrice, so a native payable settlement always
    fails at simulate. Fall back to the EVM lane via tools/qor_lib
    send_evm_expect_success (after opening the buyer window) in that
    deterministic case. Other native errors get up to 2 honest retries
    (fresh nonce + fresh signature each attempt); on persistent failure
    the exact error is raised and no tx hash is fabricated.
    """
    from integrations.qorechain.native_relayer import native_call

    from .services.seller_agent import evaluate_offer

    asking_uqor = int(listing.price_uqor or 0)
    target_uqor = int(mandate.target_uqor or 0)
    desk_price_qor = round(target_uqor / 1_000_000, 6)

    decision = evaluate_offer(listing, target_uqor, rounds_used=0)
    if decision.get("status") != "accepted":
        raise RuntimeError(f"demo negotiation not accepted: {decision}")

    quote_price_wei = target_uqor * 10**12
    if quote_price_wei <= 0 or quote_price_wei > asking_uqor * 10**12:
        raise RuntimeError(
            f"demo quote {quote_price_wei} outside asking {asking_uqor * 10**12}"
        )
    metadata_hash_hex = str(listing.metadata_hash or "")
    if not metadata_hash_hex.startswith("0x") or len(metadata_hash_hex) != 66:
        raise RuntimeError("demo listing has no on-chain metadata hash to pin")
    metadata_hash = bytes.fromhex(metadata_hash_hex[2:])

    w3, market, marketplace_address = _marketplace()
    buyer_evm = w3.to_checksum_address(buyer_unified.evm)

    last_error: Exception | None = None
    # Initial attempt + 2 honest retries = 3 total (transient errors only;
    # the deterministic funds error falls back on first sight).
    for attempt in range(3):
        now_ts = int(time.time())
        delivery_deadline = now_ts + 7 * 24 * 3600  # vault window: 1d..90d
        expires_at = now_ts + 24 * 3600
        signature: bytes | None = None
        try:
            nonce = int(
                market.functions.quoteNonce(listing.on_chain_id, buyer_evm).call()
            )
            message = bytes(
                market.functions.buildQuoteMessage(
                    listing.on_chain_id,
                    buyer_evm,
                    quote_price_wei,
                    expires_at,
                    nonce,
                ).call()
            )
            # DEMO CUSTODY (testnet-only): team-run demo seller signs server-side.
            signature = _sign_demo_quote(seller_unified, message)

            # Native cross-VM settlement. `signature` is dynamic `bytes`
            # per the SweeftMarketplace ABI; native_relayer encodes it
            # via eth_abi (selector + eth_abi.encode(types, args)), which
            # handles `bytes` natively — attempted first per spec.
            tx_hash = native_call(
                account_index=DEMO_BUYER_INDEX,
                to_evm=marketplace_address,
                fn_name="purchaseWithQuote",
                contract_name="SweeftMarketplace",
                args_list=[
                    int(listing.on_chain_id),
                    delivery_deadline,
                    quote_price_wei,
                    expires_at,
                    metadata_hash,
                    signature,
                ],
                value_wei=quote_price_wei,
            )
            return tx_hash, desk_price_qor
        except Exception as exc:  # noqa: BLE001 — retried honestly below
            last_error = exc
            logger.warning(
                "demo-run attempt %d failed for listing %s: %s",
                attempt + 1,
                listing.on_chain_id,
                exc,
            )
            if _native_funds_unsupported(exc) or _native_transport_failed(exc):
                # Deterministic (funds rule or unreachable REST lane): no
                # retry will succeed. Fall back to the EVM lane immediately.
                if signature is None:
                    raise RuntimeError(
                        f"native payable unsupported ({exc}); EVM fallback "
                        "aborted before a signature could be built"
                    ) from exc
                logger.warning(
                    "demo-run: native lane unusable (%s); "
                    "falling back to EVM lane",
                    exc,
                )
                try:
                    tx_hash = _settle_via_evm(
                        buyer_unified,
                        marketplace_address,
                        int(listing.on_chain_id),
                        delivery_deadline,
                        quote_price_wei,
                        expires_at,
                        metadata_hash,
                        signature,
                    )
                    return tx_hash, desk_price_qor
                except Exception as fb_exc:  # noqa: BLE001
                    raise RuntimeError(
                        f"native payable unsupported ({exc}); EVM fallback "
                        f"failed: {fb_exc}"
                    ) from fb_exc
            if attempt < 2:
                time.sleep(3)
                continue
            break

    raise RuntimeError(
        f"demo settlement failed after 2 retries; last error: {last_error}"
    )


@require_GET
def demo_run_info(request):
    """GET /api/ai/demo-run/ — explain the demo (no auth, no spending)."""
    try:
        from integrations.qorechain.client import get_network

        explorer = get_network().explorer_url
    except Exception:  # pragma: no cover - never fail the info page
        explorer = "https://explore.qore.network"
    return JsonResponse(
        {
            "ok": True,
            "demo": True,
            "description": (
                "One-click judge demo: AI negotiation + settlement on Diana "
                "using team-run demo wallets (seller idx1, buyer idx11). "
                "No judge wallet, no judge funds."
            ),
            "method": "POST /api/ai/demo-run/",
            "note": DEMO_NOTE,
            "custody": DEMO_CUSTODY_NOTE,
            "explorer": explorer,
        }
    )


def demo_run(request):
    """POST /api/ai/demo-run/ — run the seeded negotiation + settlement.

    No auth required (demo wallets only). Returns JSON with the real
    settlement tx hash, or the exact error after 2 honest retries — never a
    fabricated hash. (Native payable is chain-rejected; the operative lane
    is EVM via the fallback — see _run_demo_settlement.)
    """
    if request.method == "GET":
        return demo_run_info(request)
    if request.method != "POST":
        return JsonResponse({"ok": False, "error": "POST required"}, status=405)

    try:
        buyer_unified = _unified(DEMO_BUYER_INDEX)
    except Exception as exc:  # invalid/malformed mnemonic, unregistered key, ...
        return JsonResponse(
            {
                "ok": False,
                "error": f"demo accounts unavailable: {type(exc).__name__}: {exc}",
                "note": DEMO_NOTE,
            },
            status=503,
        )

    from apps.marketplace.models import Listing

    try:
        _, _, marketplace_address = _marketplace()
        listing = _pick_demo_listing()
        # The DB projection lags EVM-lane changes (already-sold listings keep
        # a stale ACTIVE row). Walk candidates cheapest-first, verifying
        # on-chain status per pick: stale-sold rows are corrected locally and
        # skipped; a genuinely active listing is used.
        _STATUS_DB = {2: Listing.Status.SOLD, 3: Listing.Status.CANCELLED}
        w3, market, _ = _marketplace()
        tries = 0
        seller_unified = None
        while listing is not None and tries < 20:
            tries += 1
            on_chain = market.functions.getListing(listing.on_chain_id).call()
            on_chain_status = int(on_chain[3])  # 1 = Active, 2 = Sold, 3 = Cancelled
            if on_chain_status == 1:
                seller_idx = _seller_index_for(listing.seller.evm_address if listing.seller else "")
                if seller_idx is not None:
                    seller_unified = _unified(seller_idx)
                    break
                # Listing belongs to a wallet outside the team mnemonic —
                # cannot sign for it; skip honestly.
            if on_chain_status in _STATUS_DB:
                listing.status = _STATUS_DB[on_chain_status]
                listing.save(update_fields=["status"])
            listing = _pick_demo_listing()
            seller_unified = None
        if listing is None or tries >= 20 or seller_unified is None:
            # No usable seeded listing. Creating one needs the native lane
            # (MsgCrossVMCall), which is unreachable from sandboxes whose
            # egress blocks the Cosmos REST host — surface that honestly
            # instead of a raw DNS error.
            try:
                listing, _create_tx = _create_fresh_demo_listing(
                    _unified(DEMO_SELLER_INDEX), marketplace_address
                )
                seller_unified = _unified(DEMO_SELLER_INDEX)
            except Exception as exc:  # noqa: BLE001 — native lane down
                text = str(exc)
                if any(m in text for m in ("Name or service not known", "Errno -2", "gaierror", "ConnectError", "Failed to connect")):
                    return JsonResponse(
                        {
                            "ok": False,
                            "error": "catalog still seeding and the native lane is unreachable from this host — refresh the page in a few minutes and try again",
                            "note": DEMO_NOTE,
                        },
                        status=503,
                    )
                raise
        mandate = _ensure_demo_mandate(listing)

        tx_hash, desk_price_qor = _run_demo_settlement(
            listing, mandate, seller_unified, buyer_unified
        )
    except RuntimeError as exc:
        logger.exception("demo-run failed")
        return JsonResponse(
            {"ok": False, "error": str(exc), "note": DEMO_NOTE}, status=502
        )
    except Exception as exc:  # noqa: BLE001 — surface honestly, never fabricate
        logger.exception("demo-run failed (unexpected)")
        return JsonResponse(
            {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "note": DEMO_NOTE,
            },
            status=502,
        )

    try:
        from integrations.qorechain.client import get_network

        explorer_url = get_network().explorer_tx(tx_hash)
        proof_url = f"/proof/tx/{tx_hash}/"
    except Exception:  # pragma: no cover
        explorer_url = "https://explore.qore.network"
        proof_url = f"/proof/tx/{tx_hash}/"

    return JsonResponse(
        {
            "ok": True,
            "listing_id": int(listing.on_chain_id),
            "desk_quote_price_qor": desk_price_qor,
            "decided": "accepted",
            "tx_hash": tx_hash,
            # The QoreChain explorer only indexes the Cosmos lane, so its
            # /tx/ deep link cannot resolve our EVM settlements. /proof/tx/
            # decodes the EVM receipt directly — that is the primary proof.
            "proof_url": proof_url,
            "explorer_url": explorer_url,
            "note": DEMO_NOTE,
            "custody": DEMO_CUSTODY_NOTE,
        }
    )
