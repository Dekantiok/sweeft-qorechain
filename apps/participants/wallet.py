"""Wallet login — connect by proving ownership of a QoreChain account.

Flow (the same shape as the reference app, adapted to QoreChain):
  1. GET  /api/wallet/challenge/?address=...  → server issues a one-time message
  2. The wallet signs it — QoreX with its ML-DSA-87 key (signArbitrary).
     The Cosmos lane invokes the same contracts; no EVM windows required.
     (A legacy personal_sign verification path is kept for API compatibility
     only and is not offered in the UI.)
  3. POST /api/wallet/verify/                 → server verifies the signature
  4. The Django session remembers the account; the nav renders connected state.

QoreX signatures are verified against the account's **registered on-chain
ML-DSA-87 key**, so a login proves post-quantum key possession — not just a
classical signature.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import secrets
import time
from datetime import datetime, timezone

import requests
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST

from integrations.qorechain.client import get_network

logger = logging.getLogger(__name__)

SESSION_KEY = "wallet_account"

#: Challenges are single-use and short-lived.
CHALLENGE_TTL_SECONDS = 300

#: A login can also be proven by a tiny on-chain self-transfer. This is the
#: only signing path current QoreX builds expose to a dApp (`signAndBroadcast`);
#: their `signArbitrary` keeps signing with the pre-rotation key, so a wallet
#: that rotates its ML-DSA-87 key can never log in through a message signature.
LOGIN_TX_MEMO_PREFIX = "sweeft-login:"
LOGIN_TX_AMOUNT_UQOR = "1"
LOGIN_TX_MAX_AGE_SECONDS = 900


def current_wallet(request) -> dict | None:
    """The connected wallet from the session, if any."""
    return request.session.get(SESSION_KEY)


@require_GET
def challenge(request):
    address = request.GET.get("address", "").strip()
    if not address:
        return JsonResponse({"error": "address is required"}, status=400)

    nonce = secrets.token_hex(16)
    network = get_network()
    issued = int(time.time())
    expires = issued + CHALLENGE_TTL_SECONDS
    domain = request.get_host()
    message = (
        f"Sweeft login\n"
        f"domain: {domain}\n"
        f"address: {address}\n"
        f"chain-id: {network.chain_id}\n"
        f"nonce: {nonce}\n"
        f"issued: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(issued))}\n"
        f"expires: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(expires))}"
    )
    request.session["wallet_challenge"] = {
        "message": message,
        "address": address.lower(),
        "issued_at": issued,
        "domain": domain,
        "nonce": nonce,
    }
    return JsonResponse({"message": message, "nonce": nonce, "chain_id": network.chain_id, "expires_in": CHALLENGE_TTL_SECONDS})


@require_POST
def login_tx(request):
    """Prepare the on-chain login proof for the current challenge.

    QoreX current builds refuse `signArbitrary` (and its implementation keeps
    using the pre-rotation key after a PQ rotation), so a message signature is
    not a usable login proof. `signAndBroadcast` *is* the supported path and
    signs with the wallet's active key. This endpoint prepares a one-uqor
    self-transfer carrying the challenge nonce in its memo; the wallet signs
    it, the chain verifies the hybrid ML-DSA-87 layer, and `verify` checks the
    committed transaction. The one uqor returns to the same account; only the
    network fee is spent.
    """
    stored = request.session.get("wallet_challenge") or {}
    address = (stored.get("address") or "").strip()
    nonce = (stored.get("nonce") or "").strip()
    issued_at = stored.get("issued_at")
    if not address or not nonce or not issued_at:
        return JsonResponse({"error": "no login challenge — press connect again"}, status=400)
    if not address.startswith("qor1"):
        return JsonResponse({"error": "the on-chain login proof needs a qor1 account"}, status=400)
    if (time.time() - float(issued_at)) > CHALLENGE_TTL_SECONDS:
        request.session.pop("wallet_challenge", None)
        return JsonResponse({"error": "challenge expired — press connect again"}, status=400)

    from qorsdk import messages as qormsg

    send_msg = qormsg.bank.send(
        from_address=address,
        to_address=address,
        amount=[{"denom": "uqor", "amount": LOGIN_TX_AMOUNT_UQOR}],
    )
    value_b64 = base64.b64encode(send_msg.value.SerializeToString()).decode()
    return JsonResponse(
        {
            "chain_id": get_network().chain_id,
            "messages": [{"typeUrl": send_msg.type_url, "value": value_b64}],
            "memo": f"{LOGIN_TX_MEMO_PREFIX}{nonce}",
            "gasLimit": 200_000,
            "amount_uqor": LOGIN_TX_AMOUNT_UQOR,
            "fee_hint_uqor": "30000",
        }
    )


class _ChainReadError(RuntimeError):
    """The login transaction could not be read; safe to retry."""


#: The public gateways front the chain with a bot filter; a bare SDK agent is
#: refused from some data-centre egresses. A plain, honest agent gets through.
_CHAIN_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "Sweeft/1.0 (+https://sweeft-qorechain.onrender.com)",
}


def _short_error(exc: Exception) -> str:
    text = str(exc).strip().replace("\n", " ")
    return f"{type(exc).__name__}: {text[:120]}" if text else type(exc).__name__


def _fetch_login_tx_rest(tx_hash: str) -> dict | None:
    """Read a tx through the Cosmos REST gateway (None when not indexed)."""
    url = f"{get_network().rest_url.rstrip('/')}/cosmos/tx/v1beta1/txs/{tx_hash}"
    response = requests.get(url, timeout=15, headers=_CHAIN_HEADERS)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    return response.json()


def _rpc_call(method: str, params: dict, timeout: float = 15) -> dict:
    """One Tendermint JSON-RPC call. Raises on transport or RPC errors."""
    response = requests.post(
        get_network().rpc_url.rstrip("/"),
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        timeout=timeout,
        headers=_CHAIN_HEADERS,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("error"):
        raise RuntimeError(str(payload["error"])[:160])
    return payload.get("result") or {}


def _fetch_login_tx_rpc(tx_hash: str) -> dict | None:
    """Read a tx through the consensus RPC and normalise it to the REST shape.

    The REST gateway sits behind Cloudflare and its transaction index can be
    unreachable from an app host even while the chain itself is healthy. The
    consensus RPC indexes the same transaction by hash, so it is the fallback.
    """
    result = _rpc_call(
        "tx_search",
        {
            "query": f"tx.hash='{tx_hash}'",
            "prove": False,
            "page": "1",
            "per_page": "1",
            "order_by": "desc",
        },
    )
    entries = result.get("txs") or []
    if not entries:
        return None
    entry = entries[0]
    if str(entry.get("hash") or "").upper() != tx_hash.upper():
        return None

    from cosmpy.protos.cosmos.bank.v1beta1.tx_pb2 import MsgSend
    from cosmpy.protos.cosmos.tx.v1beta1.tx_pb2 import Tx

    tx = Tx.FromString(base64.b64decode(entry.get("tx") or ""))
    messages: list[dict] = []
    for any_msg in tx.body.messages:
        if any_msg.type_url == "/cosmos.bank.v1beta1.MsgSend":
            send = MsgSend.FromString(any_msg.value)
            messages.append(
                {
                    "@type": any_msg.type_url,
                    "from_address": send.from_address,
                    "to_address": send.to_address,
                    "amount": [
                        {"denom": coin.denom, "amount": coin.amount} for coin in send.amount
                    ],
                }
            )
        else:
            messages.append({"@type": any_msg.type_url})

    height = entry.get("height")
    try:
        block = _rpc_call("block", {"height": str(height)})
        timestamp = ((block.get("block") or {}).get("header") or {}).get("time") or ""
    except Exception as exc:  # the tx is found; a missing clock is not fatal
        logger.warning("block time read failed for login tx %s: %s", tx_hash, _short_error(exc))
        timestamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    return {
        "tx": {"body": {"memo": tx.body.memo, "messages": messages}},
        "tx_response": {
            "txhash": entry.get("hash"),
            "code": (entry.get("tx_result") or {}).get("code"),
            "height": height,
            "timestamp": timestamp,
        },
    }


def _fetch_login_tx(tx_hash: str) -> dict | None:
    """Read one committed transaction by native hash (None when not found).

    REST first (fast, indexed), consensus RPC second. Only when *neither*
    backend answers is the read treated as a transient failure; a backend that
    answers "not found" is authoritative and lets the caller retry shortly.
    """
    if not re.fullmatch(r"[0-9A-Fa-f]{64}", tx_hash or ""):
        return None
    problems: list[str] = []
    reached_any = False
    for label, reader in (("rest", _fetch_login_tx_rest), ("rpc", _fetch_login_tx_rpc)):
        try:
            data = reader(tx_hash)
        except Exception as exc:  # network hiccup, 5xx, malformed JSON
            problems.append(f"{label} {_short_error(exc)}")
            logger.warning("login tx read via %s failed for %s: %s", label, tx_hash, _short_error(exc))
            continue
        reached_any = True
        if data is not None:
            return data
        problems.append(f"{label} not found")
    if reached_any:
        return None
    raise _ChainReadError("; ".join(problems)[:300])


def _parse_chain_time(value: str) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    text = value.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        # Python 3.10 accepts at most six fractional digits; the consensus RPC
        # reports nanoseconds. Trim the fraction instead of rejecting the tx.
        trimmed = re.sub(r"(\.\d{6})\d+", r"\1", text)
        try:
            return datetime.fromisoformat(trimmed).timestamp()
        except ValueError:
            return None


def _verify_login_tx(
    address: str, tx_hash: str, nonce: str, issued_at: float
) -> tuple[bool, str, bool, str]:
    """Check a committed self-transfer that carries the login nonce.

    Returns ``(ok, reason, retryable, detail)``. A transaction is accepted only
    when the chain committed it successfully, it is fresh, its memo is exactly
    this challenge, and it is a one-uqor bank send from the challenged account
    back to itself. The chain has already verified the hybrid signature
    (including the ML-DSA-87 layer), so a successful, correctly-memoed
    self-send proves possession of the wallet's *current* registered key.
    The fourth value is a short read-failure hint for diagnostics; the wallet
    only ever shows the generic reason above it.
    """
    if not re.fullmatch(r"[0-9A-Fa-f]{64}", tx_hash or ""):
        return False, "the wallet did not return a valid transaction hash", False, ""
    if not nonce:
        return False, "this challenge has no nonce — press connect again", False, ""

    try:
        data = _fetch_login_tx(tx_hash)
    except _ChainReadError as exc:
        logger.warning("login tx %s could not be read: %s", tx_hash, exc)
        return (
            False,
            "could not read the login transaction from the chain — try again",
            True,
            str(exc)[:200],
        )
    if not data:
        return False, "the login transaction is not on-chain yet — try again in a moment", True, ""

    tx = data.get("tx") or {}
    response = data.get("tx_response") or {}
    if (response.get("txhash") or "").upper() != tx_hash.upper():
        return False, "the chain returned a different transaction", False, ""
    try:
        code = int(response.get("code"))
    except (TypeError, ValueError):
        code = None
    if code != 0:
        return False, (
            f"the login transaction was rejected on-chain (code {code}) — "
            "the network fee was spent, but the 1 uqor returned to your account"
        ), False, ""

    committed_at = _parse_chain_time(response.get("timestamp"))
    now = time.time()
    if committed_at is None:
        return False, "the chain did not report when the login transaction committed", True, ""
    if committed_at < float(issued_at) - 120:
        return False, "the login transaction predates this challenge — press connect again", False, ""
    if committed_at > now + 120 or (now - committed_at) > LOGIN_TX_MAX_AGE_SECONDS:
        return False, "the login transaction is too old — press connect again", False, ""

    body = tx.get("body") or {}
    if body.get("memo") != f"{LOGIN_TX_MEMO_PREFIX}{nonce}":
        return False, "the login transaction does not carry this challenge", False, ""

    messages = body.get("messages") or []
    if len(messages) != 1:
        return False, "the login transaction must contain exactly one message", False, ""
    message = messages[0]
    if message.get("@type") != "/cosmos.bank.v1beta1.MsgSend":
        return False, "the login transaction is not a bank transfer", False, ""
    if (message.get("from_address") or "").lower() != address.lower():
        return False, "the login transaction came from a different account", False, ""
    if (message.get("to_address") or "").lower() != address.lower():
        return False, "the login transaction must be a self-transfer", False, ""
    amounts = message.get("amount") or []
    if (
        len(amounts) != 1
        or amounts[0].get("denom") != "uqor"
        or str(amounts[0].get("amount")) != LOGIN_TX_AMOUNT_UQOR
    ):
        return False, "the login transaction amount must be exactly 1 uqor", False, ""
    return True, "", False, ""


def _pqc_status_via_precompile(address: str) -> dict:
    """Read the PQC key status through the Ethereum precompile.

    Same registry the REST endpoint reads, via `eth_call` to
    `pqcKeyStatus(address)` at 0x...0a02 (testnet only).
    """
    from eth_abi import abi

    from integrations.qorechain.client import get_evm_client
    from qorsdk.address import bech32_to_hex

    w3 = get_evm_client()
    try:
        target = w3.to_checksum_address(address)
    except Exception:
        target = "0x" + bech32_to_hex(address).lower().replace("0x", "")

    selector = w3.keccak(text="pqcKeyStatus(address)").hex().replace("0x", "")[:8]
    padded = target.lower().replace("0x", "").rjust(64, "0")

    data = w3.eth.call(
        {
            "to": "0x0000000000000000000000000000000000000a02",
            "data": "0x" + selector + padded,
        }
    )
    registered, _algo, pubkey, proven = abi.decode(["bool", "uint8", "bytes", "bool"], data)

    import base64 as _b64

    return {
        "registered": bool(registered),
        "pubkey": _b64.b64encode(pubkey).decode(),
        "possession_proven": bool(proven),
    }


def _verify_qorex(address: str, message: str, signature_pq_b64: str, message_signature_json: str | None = None) -> tuple[bool, str]:
    """Verify a QoreX message signature against the registered ML-DSA-87 key.

    Preferred path uses the official QoreSign library — verify_message over the
    full hybrid signature (classical + PQ). Fallback keeps an ML-DSA-only check
    for clients that only send the PQ part. This function is total: every
    malformed input shape returns (False, reason), never raises — a wallet
    login must never 500.
    """
    try:
        import qorsdk
        from qorsdk.address import bech32_to_hex, hex_to_bech32
    except Exception:
        return False, "server is missing the QoreChain SDK"

    # The REST key lookup only accepts the bech32 (qor1...) form — mobile
    # wallets sometimes hand us the hex form, which 400s. Normalise first.
    if address.lower().startswith("0x"):
        try:
            address = hex_to_bech32(address)
        except Exception:
            return False, "invalid QoreChain address"

    # Key lookup: REST first, then the precompile fallback. Both are retried
    # once — transient RPC hiccups on the demo egressOtherwise look like an
    # unregistered key to the user.
    #
    # The SDK caches positive REST answers per (rest_url, address) for the
    # life of the worker process. A key rotation therefore verifies against
    # the OLD key until the cache is dropped — so a signature mismatch
    # retries once with a fresh read before it is reported as a failure.
    network = get_network()

    def _read_status():
        status = None
        for attempt in range(2):
            try:
                status = qorsdk.fetch_pqc_status(network.rest_url, address)
                break
            except Exception as exc:
                logger.warning("REST pqc status read failed (%s); retrying", str(exc)[:80])
        if status is None:
            try:
                status = _pqc_status_via_precompile(address)
            except Exception as exc:
                logger.exception("precompile pqc status read failed")
                return None, "could not read the account's key from the chain — try again (transient RPC error; press Connect again)"
        return status, ""

    def _verify_against(status):
        if not status.get("registered"):
            return False, "this account has no ML-DSA-87 key registered — open QoreX and register one first", False

        public_key_b64 = status.get("pubkey") or (status.get("account") or {}).get("public_key")
        if not public_key_b64:
            return False, "the registered key could not be read", False
        try:
            public_key = base64.b64decode(public_key_b64, validate=True)
        except Exception:
            try:
                public_key = base64.b64decode(public_key_b64)
            except Exception:
                return False, "malformed key encoding", False
        if not len(public_key):
            return False, "malformed key encoding", False
        # Name the exact chain key the signature is checked against: after a
        # rotation the wallet may sign with a different key, and comparing
        # this fingerprint with QoreX's key details settles it instantly.
        # (The registered key is public on-chain data — REST serves it openly.)
        import hashlib as _hashlib

        _digest = _hashlib.sha256(bytes(public_key)).hexdigest()
        _tag = f" (chain key {_digest[:8]}…{_digest[-8:]})"

        if message_signature_json:
            try:
                from qoresign import message_signature_from_json, verify_message

                sig_obj = message_signature_from_json(message_signature_json)
                verify_message(network.chain_id, address.lower(), message.encode(), sig_obj, public_key, True)
            except Exception as exc:
                return False, f"QoreSign verification failed: {str(exc)[:160]}{_tag}", True
            try:
                bech32_to_hex(address)
            except Exception:
                return False, "invalid qor1 address", False
            return True, "", False

        payload = f"qorechain-msg-v1|{network.chain_id}|{message}".encode()
        try:
            # Mobile wallets sometimes send unpadded base64; restore padding.
            cleaned = (signature_pq_b64 or "").strip()
            cleaned += "=" * (-len(cleaned) % 4)
            signature = base64.b64decode(cleaned, validate=True)
        except Exception:
            return False, "malformed signature encoding", False
        try:
            verified = qorsdk.pqc_verify(public_key, payload, signature)
        except Exception:
            verified = False
        if not verified:
            return False, f"signature does not match the registered key{_tag}", True

        try:
            bech32_to_hex(address)  # validates the address shape
        except Exception:
            return False, "invalid qor1 address", False
        return True, "", False

    status, err = _read_status()
    if status is None:
        return False, err
    ok, reason, retryable = _verify_against(status)
    if ok or not retryable:
        return ok, reason
    # Signature mismatch against a cached answer: the wallet may have rotated
    # since this worker cached the old key. Drop the cache, re-read live, retry once.
    try:
        qorsdk.clear_pqc_status_cache()
    except Exception:
        pass
    status, err = _read_status()
    if status is None:
        return False, err
    ok, reason, _ = _verify_against(status)
    return ok, reason


def _verify_evm(address: str, message: str, signature_hex: str) -> tuple[bool, str]:
    """Legacy (API-only) personal_sign verification; the UI is QoreX-only."""
    try:
        from eth_account import Account
        from eth_account.messages import encode_defunct
    except Exception:
        return False, "server is missing eth-account"

    try:
        recovered = Account.recover_message(encode_defunct(text=message), signature=signature_hex)
    except Exception:
        return False, "malformed signature"

    if recovered.lower() != address.lower():
        return False, "signature does not match the address"
    return True, ""


@require_POST
def verify(request):
    try:
        payload = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid JSON body"}, status=400)

    method = payload.get("method", "evm")
    address = (payload.get("address") or "").strip()
    message = payload.get("message") or ""
    stored = request.session.get("wallet_challenge") or {}

    if not address or not message:
        return JsonResponse({"error": "address and message are required"}, status=400)
    if message != stored.get("message") or address.lower() != stored.get("address"):
        return JsonResponse({"error": "challenge mismatch — press connect again"}, status=400)

    # Single-use + expiry: a challenge cannot be replayed or used late.
    issued_at = stored.get("issued_at")
    if not issued_at or (time.time() - float(issued_at)) > CHALLENGE_TTL_SECONDS:
        request.session.pop("wallet_challenge", None)
        return JsonResponse({"error": "challenge expired — press connect again"}, status=400)

    retryable = False
    detail = ""
    if method == "qorex_tx":
        ok, reason, retryable, detail = _verify_login_tx(
            address,
            str(payload.get("tx_hash") or "").strip(),
            str(stored.get("nonce") or ""),
            float(issued_at),
        )
    elif method == "qorex":
        full_sig = payload.get("message_signature") or payload.get("signature_json")
        if full_sig is not None and not isinstance(full_sig, str):
            full_sig = json.dumps(full_sig)
        ok, reason = _verify_qorex(address, message, payload.get("signature_pq_b64", ""), full_sig)
    elif method == "evm":
        ok, reason = _verify_evm(address, message, payload.get("signature", ""))
    else:
        ok, reason = False, "unknown method"

    if not ok:
        logger.warning("wallet verify failed (%s) for %s: %s", method, address, reason)
        # A chain read that failed is not the user's fault: keep the challenge
        # so a successful transaction can be checked again without paying a
        # second network fee.
        if retryable:
            failure = {"error": reason, "retryable": True}
            if detail:
                # Short transport hint (public chain endpoints only); lets a
                # deploy be diagnosed without shell access to the app host.
                failure["detail"] = detail
            return JsonResponse(failure, status=503)
        # Do not leave a usable challenge behind on a failed attempt.
        request.session.pop("wallet_challenge", None)
        return JsonResponse({"error": reason}, status=401)

    # Normalise both address forms for display and future actions. Mobile
    # wallets sometimes send the "other" form (qor1 via EVM path or 0x via
    # QoreX); convert robustly instead of crashing (HTTP 500).
    from qorsdk.address import bech32_to_hex, hex_to_bech32

    try:
        if address.lower().startswith("qor1"):
            evm = "0x" + bech32_to_hex(address).lower().replace("0x", "")
            qor = address
        elif address.lower().startswith("0x"):
            evm = address
            qor = hex_to_bech32(address)
        else:
            return JsonResponse({"error": "unrecognized address format (want 0x… or qor1…)"}, status=400)
    except Exception:
        return JsonResponse({"error": "could not convert the address form — try again"}, status=400)

    # Rotate the session key on login to prevent fixation.
    request.session.cycle_key()
    request.session[SESSION_KEY] = {"evm": evm, "qor": qor, "method": method}
    request.session.pop("wallet_challenge", None)
    return JsonResponse({"ok": True, "evm": evm, "qor": qor, "method": method})


def _mobile_message(code: str) -> str:
    issued = int(time.time())
    expires = issued + CHALLENGE_TTL_SECONDS
    network = get_network()
    return (
        f"Sweeft mobile login\n"
        f"code: {code}\n"
        f"chain-id: {network.chain_id}\n"
        f"issued: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(issued))}\n"
        f"expires: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(expires))}"
    )


@require_GET
def mobile_start(request):
    """Desktop: create a phone-login session; returns its URL + code."""
    from .models import MobileLoginSession

    code = secrets.token_urlsafe(9)
    expires = int(time.time()) + CHALLENGE_TTL_SECONDS
    session = MobileLoginSession.objects.create(
        code=code, message=_mobile_message(code))
    url = request.build_absolute_uri(f"/wallet/mobile/{code}/")
    qr_svg = ""
    try:
        from qrcode import QRCode
        from qrcode.image.svg import SvgImage

        qr = QRCode(image_factory=SvgImage, box_size=6, border=2)
        qr.add_data(url)
        qr.make(fit=True)
        qr_svg = qr.make_image().to_string().decode()
    except Exception:
        qr_svg = ""
    return JsonResponse({"code": code, "url": url, "qr_svg": qr_svg, "expires_in": CHALLENGE_TTL_SECONDS})


@require_GET
def mobile_challenge(request, code: str):
    """Phone: fetch the login message for a mobile session."""
    from .models import MobileLoginSession

    try:
        session = MobileLoginSession.objects.get(code=code)
    except MobileLoginSession.DoesNotExist:
        return JsonResponse({"error": "session not found"}, status=404)
    return JsonResponse({"message": session.message})


@require_GET
def mobile_status(request, code: str):
    """Desktop: poll until the phone session verifies, then link the session."""
    from .models import MobileLoginSession

    try:
        session = MobileLoginSession.objects.get(code=code)
    except MobileLoginSession.DoesNotExist:
        return JsonResponse({"error": "session not found"}, status=404)
    if session.status == MobileLoginSession.Status.VERIFIED:
        request.session.cycle_key()
        request.session[SESSION_KEY] = {
            "evm": session.evm_address, "qor": session.qor_address, "method": session.method}
        return JsonResponse({"ok": True, "status": "verified"})
    if session.status == MobileLoginSession.Status.EXPIRED:
        return JsonResponse({"ok": False, "status": "expired"})
    return JsonResponse({"ok": False, "status": "pending"})


@require_POST
def mobile_verify(request, code: str):
    """Phone: submit the wallet signature for a mobile session."""
    from .models import MobileLoginSession

    try:
        session = MobileLoginSession.objects.get(code=code)
    except MobileLoginSession.DoesNotExist:
        return JsonResponse({"error": "session not found"}, status=404)
    try:
        payload = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid JSON body"}, status=400)
    method = payload.get("method", "qorex")
    address = (payload.get("address") or "").strip()
    from qorsdk.address import bech32_to_hex, hex_to_bech32

    if method == "qorex":
        ok, reason = _verify_qorex(address, session.message,
                                   payload.get("signature_pq_b64", ""),
                                   payload.get("message_signature"))
    else:
        ok, reason = _verify_evm(address, session.message, payload.get("signature", ""))
    if not ok:
        return JsonResponse({"error": reason}, status=401)
    try:
        if address.lower().startswith("qor1"):
            evm = "0x" + bech32_to_hex(address).lower().replace("0x", "")
            qor = address
        else:
            evm = address
            qor = hex_to_bech32(address)
    except Exception:
        return JsonResponse({"error": "could not convert the address form"}, status=400)
    session.address = address
    session.evm_address = evm
    session.qor_address = qor
    session.method = method
    session.status = MobileLoginSession.Status.VERIFIED
    session.save(update_fields=["address", "evm_address", "qor_address", "method", "status", "updated_at"])
    return JsonResponse({"ok": True})


@require_POST
def address_convert(request):
    """Convert between qor1 and 0x forms (used for qor1-first input fields)."""
    try:
        payload = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid JSON body"}, status=400)
    address = (payload.get("address") or "").strip()
    from qorsdk.address import bech32_to_hex, hex_to_bech32

    try:
        if address.lower().startswith("qor1"):
            return JsonResponse({"qor": address, "evm": "0x" + bech32_to_hex(address).lower().replace("0x", "")})
        if address.lower().startswith("0x"):
            return JsonResponse({"evm": address, "qor": hex_to_bech32(address)})
    except Exception:
        return JsonResponse({"error": "invalid address"}, status=400)
    return JsonResponse({"error": "want qor1… or 0x…"}, status=400)


@require_POST
def logout(request):
    request.session.pop(SESSION_KEY, None)
    return JsonResponse({"ok": True})


# ---------------------------------------------------------------------------
# Native (Cosmos) transaction preparation
#
# Server-prepared, client-signed pattern: the browser (QoreX) owns the keys,
# so the server only *prepares* a ``MsgCrossVMCall`` for the connected
# wallet's account; ``window.qorex.native.signAndBroadcast`` signs and
# broadcasts it. This is the default (and only) path for every browser
# on-chain action — the Cosmos lane invokes the same contracts; no EVM
# windows required (see ``SweeftWallet.sendNativeBySpec``).
# ---------------------------------------------------------------------------

#: Conservative gas limit when chain simulation is unavailable (see
#: ``_probe_gas_limit``); the wallet may still simulate at signing time.
_FALLBACK_GAS_LIMIT = 1_000_000


def _fetch_account_info(address: str) -> dict | None:
    """Account number + sequence for ``address`` (None when not on chain)."""
    from integrations.qorechain.native_relayer import _account_info

    return _account_info(address)


def _probe_gas_limit_for_bank_send(from_qor: str, amount_uqor: str) -> int:
    """Gas limit for a plain native MsgSend.

    The server does not simulate (that would need REST); the wallet may
    locally simulate at signing time. The figure only needs to be generous
    enough for a small bank transfer, mirroring the existing fallback.
    """
    return 200_000


def _funds_from_payload(value_qor) -> tuple[list[dict[str, str]], str | None]:
    """Convert a ``value_qor`` payload field into MsgCrossVMCall ``funds``.

    1 QOR = 10^18 wei = 10^6 uqor, so a value must use at most 6 decimal
    places. Returns ``(funds, None)`` or ``([], error_message)``.
    """
    if value_qor is None or value_qor == "":
        return [], None
    if isinstance(value_qor, bool):
        return [], "value_qor must be a number"
    from decimal import Decimal, InvalidOperation

    try:
        dec = Decimal(str(value_qor))
    except (InvalidOperation, ValueError):
        return [], "value_qor must be a number"
    if dec < 0:
        return [], "value_qor must be >= 0"
    uqor = dec * 10**6
    if uqor != uqor.to_integral_value():
        return [], "value_qor must convert to whole uqor units (max 6 decimal places)"
    if uqor == 0:
        return [], None
    return [{"denom": "uqor", "amount": str(int(uqor))}], None


def _coerce_args(entry: dict, args: list) -> tuple[list | None, str | None]:
    """Coerce JSON args into ABI-encodeable values for ``entry``.

    JSON cannot distinguish ``uint64`` from ``uint256`` or hex ``bytes32``
    from plain strings, so each value is converted per its declared ABI
    type. Returns ``(normalized_args, None)`` or ``(None, error_message)``.
    """
    from eth_utils import to_checksum_address

    inputs = entry.get("inputs", [])
    if len(args) != len(inputs):
        return None, f"expected {len(inputs)} args for {entry['name']}, got {len(args)}"
    normalized: list = []
    for param, value in zip(inputs, args):
        ptype = param["type"]
        canon = {"uint": "uint256", "int": "int256"}.get(ptype, ptype)
        name = param.get("name") or ptype
        if canon == "address":
            if not isinstance(value, str):
                return None, f"arg {name}: address must be a string"
            try:
                normalized.append(to_checksum_address(value.strip()))
            except Exception:
                return None, f"arg {name}: invalid address"
        elif canon.startswith("uint") or canon.startswith("int"):
            if isinstance(value, bool) or value is None:
                return None, f"arg {name}: expected an integer"
            try:
                ivalue = int(value, 16) if isinstance(value, str) and value.strip().lower().startswith("0x") else int(value)
            except (ValueError, TypeError):
                return None, f"arg {name}: expected an integer"
            bits = int(canon[4:] if canon.startswith("uint") else canon[3:])
            if canon.startswith("uint") and not 0 <= ivalue < 2**bits:
                return None, f"arg {name}: out of range for {canon}"
            if canon.startswith("int") and not -(2 ** (bits - 1)) <= ivalue < 2 ** (bits - 1):
                return None, f"arg {name}: out of range for {canon}"
            normalized.append(ivalue)
        elif canon == "bool":
            if not isinstance(value, bool):
                return None, f"arg {name}: expected a boolean"
            normalized.append(value)
        elif canon == "string":
            if not isinstance(value, str):
                return None, f"arg {name}: expected a string"
            normalized.append(value)
        elif canon.startswith("bytes"):
            if not isinstance(value, str):
                return None, f"arg {name}: {canon} must be a hex string"
            text = value.strip().lower()
            if text.startswith("0x"):
                text = text[2:]
            try:
                raw = bytes.fromhex(text)
            except ValueError:
                return None, f"arg {name}: invalid hex for {canon}"
            if canon != "bytes":
                size = int(canon[5:])
                if len(raw) != size:
                    return None, f"arg {name}: {canon} must be {size} bytes"
            normalized.append(raw)
        else:
            return None, f"arg {name}: unsupported ABI type {ptype}"
    return normalized, None


def _probe_gas_limit(*, to_evm: str, calldata: bytes, funds: list[dict[str, str]]) -> int:
    """Simulate a cross-VM call and return its gas limit (``auto_fee``).

    The server cannot sign for the user, and the chain refuses unsigned
    simulation ("no signatures supplied"), so the probe is signed by the
    server's own deployer account (index 0, ``SWEEFT_DEPLOYER_MNEMONIC``) —
    exactly like the relayer signs its own calls. Gas depends on the
    contract execution, not on which account signs, so the estimate applies
    to the caller's message. The probe bytes are discarded, never broadcast.

    Raises on any failure; the caller falls back to ``_FALLBACK_GAS_LIMIT``.
    """
    import os

    from qorsdk import build_cross_vm_call, derive_unified_account
    from qorsdk.gas import auto_fee
    from qorsdk.sign_eth import sign_hybrid_eth
    from qorsdk.signbytes import SignBytesResolver

    from integrations.qorechain.native_relayer import CHAIN_ID, REST_URL, _account_info

    mnemonic = os.getenv("SWEEFT_DEPLOYER_MNEMONIC", "").strip().strip("\x22").strip("\x27")
    if not mnemonic:
        raise RuntimeError("SWEEFT_DEPLOYER_MNEMONIC missing — cannot simulate")
    deployer = derive_unified_account(mnemonic, index=0)
    info = _account_info(deployer.cosmos)
    if info is None:
        raise RuntimeError("deployer account not found on chain")
    version = SignBytesResolver().resolve(CHAIN_ID, rest_url=REST_URL)
    probe_msg = build_cross_vm_call(
        sender=deployer.cosmos,
        source_vm="cosmwasm",
        target_vm="evm",
        target_contract=to_evm,
        funds=funds,
        payload=calldata,
    )
    probe = sign_hybrid_eth(
        account=deployer,
        chain_id=CHAIN_ID,
        account_number=info["account_number"],
        messages=[probe_msg],
        fee={"amount": [], "gas": "0"},
        sequence=info["sequence"],
        sign_bytes_version=version,
    )
    fee = auto_fee(REST_URL, probe)
    return int(fee["gas"])


@require_GET
def deposit_vault_address(request):
    """Read the connected wallet's personal deposit vault for one master.

    GET params: ``factory`` (SweeftDepositVaultFactory address),
    ``master`` (Vault/Board/... address the factory is bound to).
    Returns ``{"vault": "0x…"}`` — 0x0 when the wallet hasn't created its
    vault yet (the browser then calls ``factory.vaultFor(self)`` once).
    """
    from django.http import JsonResponse

    wallet = current_wallet(request)
    if not wallet or not wallet.get("evm"):
        return JsonResponse({"error": "wallet not connected"}, status=401)
    factory_addr = (request.GET.get("factory") or "").strip()
    if not factory_addr or len(factory_addr) != 42:
        return JsonResponse({"error": "factory must be a 0x address"}, status=400)
    try:
        from integrations.qorechain.client import get_evm_client
        from integrations.qorechain.contracts import artifact_path
        from integrations.qorechain.contracts_base import load_abi, make_contract

        w3 = get_evm_client()
        factory = make_contract(w3, w3.to_checksum_address(factory_addr), load_abi(artifact_path("SweeftDepositVaultFactory")))
        addr = factory.functions.vaultOf(w3.to_checksum_address(wallet["evm"])).call()
        try:
            from qorsdk.address import hex_to_bech32

            vault_qor = hex_to_bech32(addr) if addr and int(addr, 16) else ""
            if addr and int(addr, 16) and not vault_qor:
                raise ValueError("bech32 conversion returned empty")
        except Exception:
            import logging as _logging

            _logging.getLogger(__name__).exception("deposit vault qor conversion failed")
            vault_qor = ""
        try:
            vault_balance_wei = w3.eth.get_balance(w3.to_checksum_address(addr)) if addr and int(addr, 16) else 0
        except Exception:
            vault_balance_wei = 0
        return JsonResponse({"vault": addr, "vault_qor": vault_qor, "vault_balance_wei": str(vault_balance_wei)})
    except Exception as exc:  # noqa: BLE001 — surfacing honest chain errors
        return JsonResponse({"error": f"vault lookup failed: {exc}"}, status=502)


@require_POST
def native_prepare(request):
    """Prepare a native-lane ``MsgCrossVMCall`` for the connected wallet.

    Body: ``{to_evm, fn_name, contract_name, args?, value_qor?, memo?}`` —
    ``contract_name`` names a bundled ABI in ``integrations/qorechain/abi/``
    and ``args`` are positional JSON values for ``fn_name``.

    The message ``sender`` is always the session wallet's qor address —
    never a client-supplied field — so a prepared message can only be
    signed by its owner. Returns ``{chain_id, messages: [{typeUrl, value}],
    memo, gasLimit, gas_estimated, sender, to, fn, calldata}`` for
    ``window.qorex.native.signAndBroadcast``. 401 when no wallet is connected.
    """
    wallet = current_wallet(request)
    if not wallet or not wallet.get("qor"):
        return JsonResponse({"error": "wallet not connected"}, status=401)
    try:
        payload = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid JSON body"}, status=400)

    to_evm = (payload.get("to_evm") or "").strip()
    fn_name = (payload.get("fn_name") or "").strip()
    contract_name = (payload.get("contract_name") or "").strip()
    args = payload.get("args", [])
    memo = payload.get("memo", "") or ""
    kind = str(payload.get("kind") or "").strip()

    # Bank-send variant: prepare a plain native transfer instead of a
    # cross-VM call. This is the user-funded deposit leg of the v11 split
    # flow (their funds land in a personal deposit vault over the native
    # bank lane, which *does* support funds, unlike CrossVM).
    if kind == "bank_send":
        to_qor = (payload.get("to_qor") or payload.get("to_evm") or "").strip()
        if to_qor and not to_qor.startswith("qor1"):
            try:
                from qorsdk.address import hex_to_bech32

                to_qor = hex_to_bech32(to_qor)
            except Exception:
                pass
        amount_uqor = str((payload.get("amount_uqor") or "")).strip()
        if not to_qor.startswith("qor1") or not amount_uqor.isdigit() or int(amount_uqor) <= 0:
            return JsonResponse(
                {"error": "bank_send needs a qor1 to_qor and positive integer amount_uqor"},
                status=400,
            )
        from qorsdk import messages as qormsg

        qor_sender = wallet["qor"]
        send_msg = qormsg.bank.send(
            from_address=qor_sender,
            to_address=to_qor,
            amount=[{"denom": "uqor", "amount": amount_uqor}],
        )
        value_b64 = base64.b64encode(send_msg.value.SerializeToString()).decode()
        try:
            gas_limit = _probe_gas_limit_for_bank_send(qor_sender, amount_uqor)
            gas_estimated = True
        except Exception:
            logger.exception("native prepare: bank-send gas estimate failed, using fallback")
            gas_limit = _FALLBACK_GAS_LIMIT
            gas_estimated = False

        return JsonResponse(
            {
                "chain_id": get_network().chain_id,
                "messages": [{"typeUrl": send_msg.type_url, "value": value_b64}],
                "memo": memo,
                "gasLimit": gas_limit,
                "gas_estimated": gas_estimated,
                "kind": "bank_send",
                "sender": qor_sender,
                "to": to_qor,
                "amount_uqor": amount_uqor,
            }
        )

    if not to_evm or not fn_name or not contract_name:
        return JsonResponse({"error": "to_evm, fn_name and contract_name are required"}, status=400)
    try:
        from eth_utils import to_checksum_address

        to_evm = to_checksum_address(to_evm)
    except Exception:
        return JsonResponse({"error": "to_evm must be a valid 0x address"}, status=400)
    if not isinstance(args, list):
        return JsonResponse({"error": "args must be a JSON array"}, status=400)
    if not isinstance(memo, str) or len(memo) > 512:
        return JsonResponse({"error": "memo must be a string of at most 512 characters"}, status=400)

    funds, funds_error = _funds_from_payload(payload.get("value_qor"))
    if funds_error:
        return JsonResponse({"error": funds_error}, status=400)

    from integrations.qorechain.native_relayer import _encode_calldata, _function_entry

    try:
        entry = _function_entry(contract_name, fn_name)
    except FileNotFoundError:
        return JsonResponse({"error": f"unknown contract_name: {contract_name}"}, status=400)
    except KeyError:
        return JsonResponse({"error": f"{fn_name} is not a function in {contract_name}"}, status=400)

    normalized, args_error = _coerce_args(entry, args)
    if args_error:
        return JsonResponse({"error": args_error}, status=400)
    try:
        calldata = _encode_calldata(contract_name, fn_name, normalized)
    except Exception as exc:
        return JsonResponse({"error": f"could not ABI-encode call: {str(exc)[:200]}"}, status=400)

    qor = wallet["qor"]
    try:
        account_info = _fetch_account_info(qor)
        account_check = "checked"
    except Exception as exc:  # noqa: BLE001 — REST may be unreachable (e.g. Render sandbox DNS)
        # The pre-check only proves the account exists; QoreX verifies the
        # message at signing time, so an unreachable REST must never hard-fail.
        logger.exception("native prepare: account read failed, continuing without pre-check")
        account_info = {"account_number": 0, "sequence": 0}
        account_check = "unverified"
    if account_info is None:
        return JsonResponse({"error": "connected account not found on chain (no funds?)"}, status=400)

    from qorsdk import build_cross_vm_call

    message = build_cross_vm_call(
        sender=qor,
        source_vm="cosmwasm",
        target_vm="evm",
        target_contract=to_evm,
        funds=funds,
        payload=calldata,
    )
    value_b64 = base64.b64encode(message.value.SerializeToString()).decode()

    try:
        gas_limit = _probe_gas_limit(to_evm=to_evm, calldata=calldata, funds=funds)
        gas_estimated = True
    except Exception:
        logger.exception("native prepare: gas simulation failed, using fallback gas limit")
        gas_limit = _FALLBACK_GAS_LIMIT
        gas_estimated = False

    return JsonResponse(
        {
            "chain_id": get_network().chain_id,
            "messages": [{"typeUrl": message.type_url, "value": value_b64}],
            "memo": memo,
            "gasLimit": gas_limit,
            "gas_estimated": gas_estimated,
            "account_check": account_check,
            "sender": qor,
            "to": to_evm,
            "fn": fn_name,
            "calldata": "0x" + calldata.hex(),
        }
    )
