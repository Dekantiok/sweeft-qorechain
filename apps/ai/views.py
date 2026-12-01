"""AI views — chat page plus the JSON chat API the page calls."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from decimal import Decimal

from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from apps.ai.models import Conversation, Mandate, Message, SellerAgentMandate
from apps.participants.models import Participant

from .services.orchestrator import run_chat

logger = logging.getLogger(__name__)


def _participant_for(request) -> Participant | None:
    """Participant for the connected wallet, provisioned on first use.

    A freshly connected wallet may have no row yet (the indexer only creates
    rows for wallets it has seen on chain). Without provisioning, the landing
    page would keep showing Connect wallet and the budget form would 401.
    """
    account = request.session.get("wallet_account") or {}
    wallet = account.get("evm", "")
    if not wallet:
        return None
    participant = Participant.objects.filter(evm_address__iexact=wallet).first()
    if participant is None and account.get("qor"):
        participant = Participant.objects.filter(qor_address__iexact=account["qor"]).first()
    if participant is None:
        participant = Participant.objects.create(
            display_name=f"Wallet {wallet[:6]}...{wallet[-4:]}",
            evm_address=wallet.lower(),
            qor_address=account.get("qor") or None,
            wallet_linked_at=timezone.now(),
        )
    return participant


def assistant_context(request) -> dict:
    """Chat data for the landing page assistant section."""
    participant = _participant_for(request)
    conversations = []
    recent_messages = []
    if participant:
        conversations = list(participant.conversations.all()[:10])
        recent_messages = list(
            Message.objects.filter(conversation__participant=participant).select_related("conversation").order_by("-created_at")[:40]
        )[::-1]
    return {
        "conversations": conversations,
        "recent_messages": recent_messages,
        # Session is the source of truth for connection, not the participant
        # row, so a connected wallet never sees the Connect prompt again.
        "wallet_attached": bool((request.session.get("wallet_account") or {}).get("evm")),
        "api_ready": bool(__import__("os").getenv("MODEL_API_KEY")),
    }


def assistant(request):
    """The assistant lives on the landing page now."""
    from django.shortcuts import redirect

    return redirect("/#ai-assistant")


def _create_active_mandate(participant, *, per_tx: int, daily: int, days: int, autopilot: bool):
    """Create/activate a buyer mandate, pausing any previous active one."""
    from apps.ai.services.tools import _active_mandate

    wallet = (participant.evm_address or "").lower()
    previous = _active_mandate(wallet)
    if previous:
        previous.state = previous.State.PAUSED
        previous.save(update_fields=["state"])

    return Mandate.objects.create(
        owner=participant,
        agent_label="sweeft-buyer",
        per_tx_limit_uqor=per_tx,
        daily_limit_uqor=daily,
        state=Mandate.State.ACTIVE,
        autopilot_allowed=bool(autopilot),
        expires_at=timezone.now() + timedelta(days=days),
    )


@require_POST
def mandate_set(request):
    """Create/activate a spending mandate for the connected wallet (QOR caps)."""
    participant = _participant_for(request)
    if not participant:
        return JsonResponse({"error": "connect your wallet first"}, status=401)

    try:
        per_tx = int(Decimal(request.POST.get("per_tx_qor", "0")) * 1_000_000)
        daily = int(Decimal(request.POST.get("daily_qor", "0")) * 1_000_000)
        days = int(request.POST.get("days", "7"))
    except Exception:
        return JsonResponse({"error": "caps must be numbers"}, status=400)
    if per_tx <= 0 or daily < per_tx or days < 1 or days > 90:
        return JsonResponse(
            {"error": "per-tx must be > 0, daily >= per-tx, duration 1-90 days"},
            status=400,
        )

    mandate = _create_active_mandate(
        participant, per_tx=per_tx, daily=daily, days=days,
        autopilot=bool(request.POST.get("autopilot_allowed")),
    )
    return JsonResponse({"ok": True, "mandate_id": mandate.pk, "per_tx_qor": per_tx / 1_000_000, "daily_qor": daily / 1_000_000})


@require_POST
def mandate_pause_revoke(request, mandate_id: int, action: str):
    """Pause (stops spending, resumable) or revoke (terminal) a mandate."""
    participant = _participant_for(request)
    if not participant:
        return JsonResponse({"error": "connect your wallet first"}, status=401)
    mandate = Mandate.objects.filter(pk=mandate_id, owner=participant).first()
    if not mandate:
        return JsonResponse({"error": "mandate not found"}, status=404)
    if action == "pause":
        mandate.state = Mandate.State.PAUSED
    elif action == "resume":
        mandate.state = Mandate.State.ACTIVE
    elif action == "revoke":
        mandate.state = Mandate.State.REVOKED
    else:
        return JsonResponse({"error": "unknown action"}, status=400)
    mandate.save(update_fields=["state"])
    return JsonResponse({"ok": True, "state": mandate.state})


def _parse_json_body(request):
    try:
        return json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return {}


@require_POST
def seller_mandate_set(request):
    """Set a seller-agent mandate for the connected wallet's own listing.

    Accepts JSON or form fields: listing_id, floor_qor/floor_uqor,
    target_qor/target_uqor, strategy, max_rounds, auto_accept, days.
    Floor/target are never echoed back.
    """
    from apps.marketplace.models import Listing

    participant = _participant_for(request)
    if not participant:
        return JsonResponse({"error": "connect your wallet first"}, status=401)

    data = _parse_json_body(request)
    if not data and request.POST:
        data = dict(request.POST)

    def _get(key, *alts):
        for k in (key, *alts):
            if data.get(k) not in (None, ""):
                return data.get(k)
        return None

    try:
        listing_id = int(_get("listing_id", "listing_id"))
    except (TypeError, ValueError):
        return JsonResponse({"error": "listing_id is required"}, status=400)

    listing = Listing.objects.filter(on_chain_id=listing_id).first()
    if not listing:
        return JsonResponse({"error": "listing not found"}, status=404)
    if listing.seller_id != participant.id:
        return JsonResponse({"error": "not your listing"}, status=403)

    try:
        if _get("floor_uqor"):
            floor_uqor = int(_get("floor_uqor"))
        else:
            floor_uqor = int(Decimal(str(_get("floor_qor", "0"))) * 1_000_000)
        if _get("target_uqor"):
            target_uqor = int(_get("target_uqor"))
        elif _get("target_qor"):
            target_uqor = int(Decimal(str(_get("target_qor"))) * 1_000_000)
        else:
            target_uqor = floor_uqor
    except Exception:
        return JsonResponse({"error": "floor/target must be numbers"}, status=400)

    if floor_uqor <= 0 or target_uqor < floor_uqor:
        return JsonResponse({"error": "floor must be > 0 and target >= floor"}, status=400)

    try:
        max_rounds = int(_get("max_rounds") or 5)
    except (TypeError, ValueError):
        return JsonResponse({"error": "max_rounds must be a number"}, status=400)
    if max_rounds < 1 or max_rounds > 20:
        return JsonResponse({"error": "max_rounds must be 1-20"}, status=400)

    strategy = str(_get("strategy") or SellerAgentMandate.Strategy.BALANCED).lower()
    if strategy not in {c.value for c in SellerAgentMandate.Strategy}:
        return JsonResponse({"error": "unknown strategy"}, status=400)

    raw_auto = _get("auto_accept")
    auto_accept = raw_auto is True or str(raw_auto).lower() in ("1", "true", "yes", "on", "y") if raw_auto is not None else True
    # Default: auto-accept ON for a fresh seller mandate so negotiations
    # can auto-accept; callers may pass auto_accept=false to disable.
    try:
        days = int(_get("days") or 30)
    except (TypeError, ValueError):
        return JsonResponse({"error": "days must be a number"}, status=400)
    if days < 1 or days > 365:
        return JsonResponse({"error": "days must be 1-365"}, status=400)

    # Supersede any previous active mandate for this listing+seller.
    previous = SellerAgentMandate.objects.filter(
        listing=listing, seller=participant, state=SellerAgentMandate.State.ACTIVE
    )
    previous.update(state=SellerAgentMandate.State.PAUSED)

    mandate = SellerAgentMandate.objects.create(
        listing=listing,
        seller=participant,
        floor_uqor=floor_uqor,
        target_uqor=target_uqor,
        strategy=strategy,
        max_rounds=max_rounds,
        auto_accept=bool(auto_accept),
        state=SellerAgentMandate.State.ACTIVE,
        expires_at=timezone.now() + timedelta(days=days),
    )
    return JsonResponse(
        {
            "ok": True,
            "mandate_id": mandate.pk,
            "listing_id": listing.on_chain_id,
            "state": mandate.state,
            "strategy": mandate.strategy,
            "max_rounds": mandate.max_rounds,
            "auto_accept": mandate.auto_accept,
            "expires_at": mandate.expires_at.isoformat(),
        }
    )


@require_GET
def seller_mandate_status(request, listing_id: int):
    """Status of the seller-agent mandate for a listing (no floor/target leak)."""
    from apps.marketplace.models import Listing

    listing = Listing.objects.filter(on_chain_id=int(listing_id)).first()
    if not listing:
        return JsonResponse({"error": "listing not found"}, status=404)
    mandate = (
        SellerAgentMandate.objects.filter(listing=listing, seller=listing.seller)
        .order_by("-created_at")
        .first()
    )
    if mandate is None:
        return JsonResponse(
            {"ok": True, "listing_id": listing.on_chain_id, "state": "none", "active": False}
        )
    if mandate.state == SellerAgentMandate.State.ACTIVE and mandate.expires_at < timezone.now():
        mandate.state = SellerAgentMandate.State.EXPIRED
        mandate.save(update_fields=["state", "updated_at"])
    return JsonResponse(
        {
            "ok": True,
            "listing_id": listing.on_chain_id,
            "mandate_id": mandate.pk,
            "state": mandate.state,
            "active": mandate.state == SellerAgentMandate.State.ACTIVE,
            "strategy": mandate.strategy,
            "max_rounds": mandate.max_rounds,
            "auto_accept": mandate.auto_accept,
            "expires_at": mandate.expires_at.isoformat(),
        }
    )


@require_GET
def seller_quote(request, listing_id: int):
    """Build a seller quote for purchaseWithQuote (buyer wallet required)."""
    from apps.marketplace.models import Listing

    participant = _participant_for(request)
    if not participant:
        return JsonResponse({"error": "connect your wallet first"}, status=401)
    listing = Listing.objects.filter(on_chain_id=int(listing_id)).first()
    if not listing:
        return JsonResponse({"error": "listing not found"}, status=404)
    try:
        price_uqor = int(float(request.GET.get("price_qor", "0")) * 1e6)
    except (TypeError, ValueError):
        price_uqor = 0
    if price_uqor <= 0:
        # Default to current asking price (accepted outcome of negotiation).
        price_uqor = int(listing.price_uqor or 0)
    from .services.seller_agent import build_quote

    quote = build_quote(listing, participant.evm_address, price_uqor)
    if quote.get("ok"):
        # If the seller already wallet-signed this exact message, include it.
        mandate = SellerAgentMandate.objects.filter(
            listing=listing, seller__evm_address__iexact=listing.seller.evm_address
        ).order_by("-created_at").first()
        if mandate and mandate.quote_signature_hex and mandate.quote_message_hex == quote.get("message_hex"):
            quote["signature_hex"] = mandate.quote_signature_hex
            quote["needs_seller_signature"] = False
    return JsonResponse(quote)


@require_POST
def seller_quote_sign(request, listing_id: int):
    """Submit the seller's wallet-side quote signature (seller wallet only)."""
    from apps.marketplace.models import Listing

    participant = _participant_for(request)
    if not participant:
        return JsonResponse({"error": "connect your wallet first"}, status=401)
    listing = Listing.objects.filter(on_chain_id=int(listing_id)).first()
    if not listing:
        return JsonResponse({"error": "listing not found"}, status=404)
    if (listing.seller.evm_address or "").lower() != participant.evm_address.lower():
        return JsonResponse({"error": "only the seller may sign this quote"}, status=403)
    data = _parse_json_body(request)
    from .services.seller_agent import submit_seller_signature

    return JsonResponse(submit_seller_signature(
        listing, participant.evm_address,
        data.get("message_hex", ""), data.get("signature_hex", "")))


@require_POST
def chat(request):
    """One chat turn: persist the message, run the model+tools, persist the reply."""
    try:
        payload = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid JSON body"}, status=400)

    user_message = str(payload.get("message", "")).strip()
    if not user_message:
        return JsonResponse({"error": "message is required"}, status=400)
    if len(user_message) > 2000:
        return JsonResponse({"error": "message too long (max 2000 chars)"}, status=400)

    wallet = (request.session.get("wallet_account") or {}).get("evm", "")
    participant = _participant_for(request)

    conversation = None
    if participant:
        conversation_id = payload.get("conversation_id")
        if conversation_id:
            conversation = Conversation.objects.filter(pk=conversation_id, participant=participant).first()
        if conversation is None:
            conversation = Conversation.objects.create(participant=participant, title=user_message[:60])
            if not conversation.title:
                conversation.title = user_message[:60]

    history = []
    if conversation:
        tuples = list(Message.objects.filter(conversation=conversation).order_by("created_at").values_list("role", "content"))
        tuples = tuples[-10:] if len(tuples) > 10 else tuples
        history = [{"role": role, "content": content} for role, content in tuples]
        Message.objects.create(conversation=conversation, role=Message.Role.USER, content=user_message)

    try:
        result = run_chat(user_message, wallet=(wallet or None), history=history)
    except Exception as exc:  # pragma: no cover
        logger.exception("AI chat failed")
        return JsonResponse({"error": f"AI service error: {exc}"}, status=502)

    if conversation:
        Message.objects.create(
            conversation=conversation,
            role=Message.Role.ASSISTANT,
            content=result["text"],
            tool_payload={"tool_calls": result.get("tool_calls", [])},
        )
        conversation.save(update_fields=["updated_at"])

    return JsonResponse(
        {
            "ok": True,
            "text": result["text"],
            "tool_calls": result.get("tool_calls", []),
            "conversation_id": conversation.pk if conversation else None,
        }
    )


@require_POST
def ai_buyer_find(request):
    """AI Buyer trial, step 1: set budget (optionally) + search candidates.

    Deterministic and wallet-signed: the AI only ever *recommends*;
    a judge's QoreX signature performs the purchase. Search is a
    straightforward DB query — no LLM is trusted. Never moves money.
    POST JSON: {query?, per_tx_qor?, daily_qor?, days?, autopilot_allowed?}
    """
    from django.db.models import Q

    from apps.ai.services.tools import _active_mandate, _daily_spend_uqor, tool_check_mandate
    from apps.marketplace.models import Listing

    participant = _participant_for(request)
    if not participant:
        return JsonResponse({"error": "connect your wallet first"}, status=401)

    data = _parse_json_body(request)
    if not data and request.POST:
        data = dict(request.POST)

    def _get(key, *alts):
        for k in (key, *alts):
            if data.get(k) not in (None, ""):
                return data.get(k)
        return None

    # Optional: set/confirm the budget first.
    mandate_error = None
    if _get("per_tx_qor", "per_tx", "budget_per_tx_qor") is not None:
        try:
            per_tx = int(Decimal(str(_get("per_tx_qor", "per_tx", "budget_per_tx_qor"))) * 1_000_000)
            daily = int(Decimal(str(_get("daily_qor", "daily", "budget_daily_qor") or per_tx)) * 1_000_000)
            days = int(_get("days") or 7)
        except Exception:
            return JsonResponse({"error": "caps must be numbers"}, status=400)
        if per_tx <= 0 or daily < per_tx or days < 1 or days > 90:
            return JsonResponse(
                {"error": "per-tx must be > 0, daily >= per-tx, duration 1-90 days"},
                status=400,
            )
        mandate = _create_active_mandate(
            participant, per_tx=per_tx, daily=daily, days=days,
            autopilot=str(_get("autopilot_allowed")).lower() in ("1", "true", "yes", "on") if _get("autopilot_allowed") is not None else False,
        )

    wallet = (request.session.get("wallet_account") or {}).get("evm", "")
    mandate = _active_mandate(wallet)
    if mandate is not None and mandate.expires_at < timezone.now():
        mandate_error = "mandate expired — set a new budget"
        mandate = None

    query = str(_get("query", "q") or "").strip()
    candidates = Listing.objects.filter(
        status=Listing.Status.ACTIVE, price_uqor__gt=0
    ).exclude(seller=participant)
    if query:
        candidates = candidates.filter(
            Q(title__icontains=query) | Q(description__icontains=query)
        )
    candidates = list(
        candidates.select_related("seller", "category").order_by("price_uqor", "on_chain_id")[:10]
    )
    # The DB lags the chain (especially after an ephemeral-DB rebuild), so a
    # picker built on rows alone offers sold listings and the judge only
    # learns at prepare time. Re-check the shortlist against the contract
    # and serve only what is still Active; stale rows are healed in place.
    candidates = _drop_sold_candidates(candidates)

    out = []
    for listing in candidates:
        price_qor = int(listing.price_uqor or 0) / 1_000_000
        caps = tool_check_mandate("purchase", price_qor, wallet=wallet)
        out.append({
            "listing_id": listing.on_chain_id,
            "title": listing.title or f"Listing #{listing.on_chain_id}",
            "price_qor": price_qor,
            "price_uqor": int(listing.price_uqor or 0),
            "seller_short": (listing.seller.evm_address or "")[:10] + "…",
            "seller_evm": listing.seller.evm_address,
            "delivery_type": listing.delivery_type or "digital",
            "quantity": int(listing.quantity or 1),
            "within_caps": bool(caps.get("within_caps")),
            "caps_reason": None if caps.get("within_caps") else caps.get("reason"),
            "detail_url": f"/marketplace/{listing.on_chain_id}/",
            "has_metadata_hash": bool(listing.metadata_hash and str(listing.metadata_hash).startswith("0x") and len(str(listing.metadata_hash)) == 66),
        })

    response = {
        "ok": True,
        "wallet": wallet,
        "query": query,
        "candidates": out,
        "participant": {
            "id": participant.pk, "display_name": participant.display_name,
        },
    }
    if mandate is not None:
        response["mandate"] = {
            "id": mandate.pk,
            "per_tx_qor": int(mandate.per_tx_limit_uqor) / 1_000_000,
            "daily_qor": int(mandate.daily_limit_uqor) / 1_000_000,
            "daily_spent_qor": _daily_spend_uqor(mandate) / 1_000_000,
            "autopilot_allowed": bool(mandate.autopilot_allowed),
            "expires_at": mandate.expires_at.isoformat(),
        }
    else:
        response["mandate"] = None
        response["budget_required"] = mandate_error or "no active mandate — set a budget to enable buying"
    return JsonResponse(response)


@require_POST
def ai_buyer_prepare(request):
    """AI Buyer trial, step 2: prepare the purchase for the judge's wallet.

    Re-checks mandate + caps + on-chain listing state, then returns the
    exact native-lane call for QoreX to sign — and nothing else. A
    PLANNED AgentAction is recorded so the daily cap cannot be bypassed
    before the judge signs. It never signs or moves funds.
    POST JSON: {listing_id}
    """
    import time

    from integrations.qorechain.client import get_network
    from apps.ai.models import AgentAction, SellerAgentMandate
    from apps.ai.services.tools import _active_mandate, tool_check_mandate
    from apps.marketplace.models import Listing

    participant = _participant_for(request)
    if not participant:
        return JsonResponse({"error": "connect your wallet first"}, status=401)

    data = _parse_json_body(request)
    if not data and request.POST:
        data = dict(request.POST)
    try:
        listing_id = int(data.get("listing_id"))
    except (TypeError, ValueError):
        return JsonResponse({"error": "listing_id is required"}, status=400)

    wallet = (request.session.get("wallet_account") or {}).get("evm", "")
    listing = Listing.objects.filter(on_chain_id=listing_id).first()
    if listing is None:
        return JsonResponse({"error": "listing not found"}, status=404)
    if listing.seller_id == participant.id:
        return JsonResponse({"error": "cannot buy your own listing"}, status=403)

    mandate = _active_mandate(wallet)
    if mandate is None:
        return JsonResponse({"error": "no active mandate — set a budget first"}, status=402)
    if mandate.expires_at < timezone.now():
        return JsonResponse({"error": "mandate expired — set a new budget"}, status=402)

    asking_uqor = int(listing.price_uqor or 0)
    ask_price_qor = asking_uqor / 1_000_000
    caps = tool_check_mandate("purchase", ask_price_qor, wallet=wallet)
    if not caps.get("within_caps"):
        return JsonResponse({"error": caps.get("reason") or "outside mandate caps"}, status=402)

    # On-chain truth check (DB rows lag EVM-lane sales): the listing must
    # still be ACTIVE according to the contract.
    try:
        from integrations.qorechain.contracts import artifact_path, contract_address
        from integrations.qorechain.contracts_base import load_abi, make_contract
        from integrations.qorechain.client import get_evm_client

        w3 = get_evm_client()
        market_addr = contract_address("SweeftMarketplace")
        if not market_addr:
            raise RuntimeError("SWEEFT_MARKETPLACE_ADDRESS not configured")
        market = make_contract(w3, market_addr, load_abi(artifact_path("SweeftMarketplace")))
        on_chain = market.functions.getListing(listing_id).call()
        if int(on_chain[3]) != 1:  # 1 = Active
            # Correct the stale row so the picker doesn't keep offering it.
            listing.status = Listing.Status.SOLD if int(on_chain[3]) == 2 else Listing.Status.CANCELLED
            listing.save(update_fields=["status"])
            return JsonResponse(
                {"error": f"listing {listing_id} is no longer active on chain (status {on_chain[3]})"},
                status=409,
            )
    except JsonResponse:
        raise
    except Exception as exc:  # noqa: BLE001 — chain read failure is a refusal, not a 500
        return JsonResponse({"error": f"on-chain listing check failed: {exc}"}, status=502)

    # Buyer PQ key preflight: vault escrow creation requires a registered
    # AND proven ML-DSA-87 key — without it purchaseFromDeposit reverts
    # with GuardianKeyNotRegistered/Proven (opaque crossvm 14). Fail fast.
    try:
        from apps.participants.wallet import _pqc_status_via_precompile

        buyer_status = _pqc_status_via_precompile(wallet)
        if not buyer_status.get("registered"):
            return JsonResponse(
                {"error": "your wallet has no ML-DSA-87 key registered on chain — open QoreX and register/prove it first, then retry"},
                status=409,
            )
        if not buyer_status.get("possession_proven"):
            return JsonResponse(
                {"error": "your wallet's ML-DSA-87 key is registered but not proven — prove possession in QoreX first, then retry"},
                status=409,
            )
    except Exception:
        pass  # chain read failed (incl. mocked clients in tests) — the spend surfaces the real revert

    # Prefer a usable seller-signed quote (purchaseWithQuoteFromDeposit at a
    # discount) when the seller agent has signed one for this buyer; otherwise
    # plain purchaseFromDeposit at the asking price. BOTH are non-payable:
    # the money moves from the buyer's deposit credits (bound from their
    # personal vault first), never as tx funds — the chain rejects payable
    # cross-VM, so the payable twins can never settle from a wallet.
    import os as _os

    fn = "purchaseFromDeposit"
    args_list: list = []
    value_qor = ask_price_qor
    value_wei = asking_uqor * 10**12
    quote: dict = {"used": False}
    factory_addr = (
        _os.getenv("SWEEFT_MARKETPLACE_DEPOSIT_FACTORY_ADDRESS", "")
        or "0xe40Ad347deFda0C18e1484cEeEA910439B9A9C9c"
    )
    meta_hash = str(listing.metadata_hash or "")
    if not meta_hash.startswith("0x") or len(meta_hash) != 66:
        return JsonResponse(
            {"error": "listing has no on-chain metadata hash to pin — cannot be bought safely"},
            status=400,
        )
    raw_meta_hash = on_chain[5]
    if isinstance(raw_meta_hash, (bytes, bytearray)):
        chain_meta_hash = "0x" + bytes(raw_meta_hash).hex()
    elif isinstance(raw_meta_hash, str):
        chain_meta_hash = (
            raw_meta_hash if raw_meta_hash.startswith("0x") else "0x" + raw_meta_hash
        )
    else:
        chain_meta_hash = "0x" + bytes(raw_meta_hash).hex()
    if meta_hash.lower() != chain_meta_hash.lower():
        return JsonResponse(
            {"error": "listing metadata changed on chain since review — refresh before buying"},
            status=409,
        )
    seller_mandate = (
        SellerAgentMandate.objects.filter(
            listing=listing, seller=listing.seller,
            state=SellerAgentMandate.State.ACTIVE,
        )
        .order_by("-created_at")
        .first()
    )
    if seller_mandate is not None and seller_mandate.quote_signature_hex:
        from .services.seller_agent import build_quote

        prospect = build_quote(listing, wallet, asking_uqor)
        if prospect.get("ok") and seller_mandate.quote_message_hex == prospect.get("message_hex"):
            # A quote that expires mid-flow (4 wallet popups) reverts with
            # QuoteExpired as an opaque crossvm 14 — require a margin.
            if int(prospect.get("expires_at") or 0) <= int(time.time()) + 5 * 60:
                prospect = {"ok": False, "error": "quote expires too soon"}
            if not prospect.get("ok"):
                pass  # stale/expiring quote — fall through to plain purchase
            else:
                # Re-check caps at the negotiated/desk price too.
                qcaps = tool_check_mandate(
                    "purchase", int(prospect["price_uqor"]) / 1_000_000, wallet=wallet
                )
                if qcaps.get("within_caps"):
                    fn = "purchaseWithQuoteFromDeposit"
                    nonce = int(market.functions.quoteNonce(listing_id, w3.to_checksum_address(wallet)).call())
                    message = bytes(
                        market.functions.buildQuoteMessage(
                            listing_id, w3.to_checksum_address(wallet),
                            int(prospect["price_uqor"]) * 10**12, int(prospect["expires_at"]), nonce,
                        ).call()
                    )
                    args_list = [
                        listing_id,
                        int(time.time()) + 7 * 86400,
                        str(int(prospect["price_uqor"]) * 10**12),
                        int(prospect["expires_at"]),
                        "0x" + prospect["signature_hex"],
                    ]
                    value_qor = int(prospect["price_uqor"]) / 1_000_000
                    value_wei = int(prospect["price_uqor"]) * 10**12
                    quote = {"used": True, "price_qor": value_qor, "nonce": nonce}
    if fn == "purchaseFromDeposit":
        args_list = [
            listing_id,
            int(time.time()) + 7 * 86400,
            str(value_wei),  # string: >js safe-int range
            meta_hash,
        ]

    amount_uqor = value_wei // 10**12
    action = AgentAction.objects.create(
        mandate=mandate,
        action="ai_buyer.prepare",
        payload={"amount_uqor": amount_uqor, "listing_id": listing_id, "fn": fn},
        outcome=AgentAction.Outcome.PLANNED,
        detail=f"AI buyer trial prepared listing #{listing_id} via {fn}",
    )

    network = get_network()
    return JsonResponse({
        "ok": True,
        "action_id": action.pk,
        "spec": {
            "to": market_addr,
            "factory": factory_addr,
            "fn": fn,
            "args": args_list,
            "value_qor": str(round(value_qor, 6)),
            "amount_uqor": str(amount_uqor),
            "contract": "SweeftMarketplace",
            "memo": f"AI buyer purchase #{listing_id} (mandate #{mandate.pk})",
        },
        "checks": {
            "mandate_id": mandate.pk,
            "within_caps": True,
            "on_chain_status": "Active",
            "quote": quote,
            "network": network.chain_id,
        },
    })


def _drop_sold_candidates(candidates: list) -> list:
    """Keep only listings the contract still shows as Active.

    Reads are fanned out over a small thread pool so one slow public RPC
    cannot stall the picker; any listing whose status cannot be read is
    kept (fail-open — prepare re-checks anyway). Stale rows are corrected
    in place so the next picker, page, and API call stop offering them.
    """
    if not candidates:
        return candidates
    try:
        from integrations.qorechain.client import get_evm_client
        from integrations.qorechain.contracts import artifact_path, contract_address
        from integrations.qorechain.contracts_base import load_abi, make_contract

        from apps.marketplace.models import Listing

        market_addr = contract_address("SweeftMarketplace")
        if not market_addr:
            return candidates
        market = make_contract(
            get_evm_client(), market_addr, load_abi(artifact_path("SweeftMarketplace"))
        )
    except Exception:
        logger.exception("candidate status refresh unavailable")
        return candidates

    import concurrent.futures

    def _on_chain_status(listing) -> tuple | None:
        try:
            return (listing, int(market.functions.getListing(int(listing.on_chain_id)).call()[3]))
        except Exception:
            return (listing, None)

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            checked = list(pool.map(_on_chain_status, candidates, timeout=40))
    except Exception:
        logger.exception("candidate status refresh failed")
        return candidates

    fresh = []
    for listing, status in checked:
        if status is None or status == 1:
            fresh.append(listing)
            continue
        try:
            listing.status = (
                Listing.Status.SOLD if status == 2 else Listing.Status.CANCELLED
            )
            listing.save(update_fields=["status"])
        except Exception:
            logger.exception("could not heal stale listing %s", listing.on_chain_id)
    return fresh


def _tx_verification_error(tx_hash: str, participant: Participant) -> str | None:
    """Return why `tx_hash` cannot be credited to this wallet, or None.

    The judge's browser signs on the native (Cosmos) lane, whose hashes are
    bare hex; EVM-lane fallbacks are ``0x``-prefixed. The native record is
    read through the shared login-tx reader (REST first, consensus RPC
    ``tx_search`` second, so an unreachable REST gateway alone cannot fail
    verification), then the EVM receipt. A tx must exist, have succeeded,
    and have been sent by the connected account before daily-cap accounting
    trusts it.
    """
    bare_hash = tx_hash[2:] if tx_hash.startswith("0x") else tx_hash
    native_error = ""
    try:
        from apps.participants.wallet import _ChainReadError, _fetch_login_tx

        data = _fetch_login_tx(bare_hash)
    except _ChainReadError as exc:
        native_error = str(exc)[:200]
        data = None
    except Exception as exc:  # noqa: BLE001 — malformed hash etc: fall to EVM lane
        native_error = f"{type(exc).__name__}: {str(exc)[:160]}"
        data = None

    if data:
        tx_response = data.get("tx_response") or {}
        try:
            code = int(tx_response.get("code"))
        except (TypeError, ValueError):
            code = None
        if code != 0:
            return f"transaction failed on chain (code {code})"
        messages = (
            ((data.get("tx") or {}).get("body") or {}).get("messages") or []
        )
        senders = {
            str(m.get("sender") or m.get("from_address") or "").lower()
            for m in messages
            if isinstance(m, dict)
        }
        senders.discard("")
        if senders and participant.qor_address:
            if participant.qor_address.lower() not in senders:
                return "transaction was not sent by your wallet"
        return None
    elif not native_error:
        native_error = "not found"

    # EVM lane (payable/legacy or a wallet that used MetaMask instead of QoreX).
    try:
        from integrations.qorechain.client import get_evm_client

        w3 = get_evm_client()
        evm_hash = tx_hash if tx_hash.startswith("0x") else "0x" + tx_hash
        tx = w3.eth.get_transaction(evm_hash)
        receipt = w3.eth.get_transaction_receipt(evm_hash)
        if not tx or not receipt:
            return "transaction not found on chain"
        if int(receipt["status"]) != 1:
            return "transaction reverted on chain"
        sender = str(tx.get("from") or "").lower()
        if sender and participant.evm_address and sender != participant.evm_address.lower():
            return "transaction was not sent by your wallet"
        return None
    except Exception as exc:  # noqa: BLE001 — any read failure is unverifiable
        if native_error:
            return f"transaction could not be verified: {native_error}"
        return f"transaction not found on chain ({str(exc)[:120]})"


@require_POST
def ai_buyer_confirm(request):
    """AI Buyer trial, step 3: record the judge's signed tx hash.

    POST JSON: {action_id, tx_hash} — marks the PLANNED action EXECUTED so
    daily-cap accounting matches reality. Nothing is moved here; the tx
    already happened in the judge's wallet. The hash is checked against the
    chain (existence, success, sender) before it can consume daily budget.
    """
    import re

    from apps.ai.models import AgentAction

    participant = _participant_for(request)
    if not participant:
        return JsonResponse({"error": "connect your wallet first"}, status=401)
    data = _parse_json_body(request)
    if not data and request.POST:
        data = dict(request.POST)
    try:
        action_id = int(data.get("action_id"))
    except (TypeError, ValueError):
        return JsonResponse({"error": "action_id is required"}, status=400)
    tx_hash = str(data.get("tx_hash") or "").strip().lower()
    if not re.fullmatch(r"(0x)?[0-9a-f]{64}", tx_hash):
        return JsonResponse({"error": "tx_hash must be a 64-char hex hash"}, status=400)

    action = (
        AgentAction.objects.filter(pk=action_id, mandate__owner=participant).first()
    )
    if action is None:
        return JsonResponse({"error": "action not found"}, status=404)
    if action.outcome != AgentAction.Outcome.PLANNED:
        return JsonResponse({"error": "action was already confirmed"}, status=409)
    problem = _tx_verification_error(tx_hash, participant)
    if problem:
        return JsonResponse({"error": problem}, status=409)
    action.outcome = AgentAction.Outcome.EXECUTED
    action.tx_hash = tx_hash
    action.save(update_fields=["outcome", "tx_hash"])
    return JsonResponse({
        "ok": True,
        "action_id": action.pk,
        "tx_hash": tx_hash,
        "proof_url": f"/proof/tx/{tx_hash}/",
        "verify_url": f"/verify/?tx={tx_hash}",
    })


@require_GET
def conversation_detail(request, conversation_id: int):
    """Return one conversation's messages (for the page's local history links)."""
    participant = _participant_for(request)
    if not participant:
        return JsonResponse({"error": "connect your wallet first"}, status=401)
    conversation = Conversation.objects.filter(pk=conversation_id, participant=participant).first()
    if not conversation:
        return JsonResponse({"error": "not found"}, status=404)
    messages = Message.objects.filter(conversation=conversation).order_by("created_at")
    return JsonResponse(
        {
            "id": conversation.pk,
            "title": conversation.title,
            "messages": [
                {"role": m.role, "content": m.content, "tool_payload": m.tool_payload} for m in messages
            ],
        }
    )
