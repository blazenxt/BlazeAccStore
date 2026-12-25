import asyncio
import json
import time
from typing import Any, Callable, Coroutine, Optional
import httpx

import db
from services.countries import country_info

# cache_key -> (soft_expiry, hard_expiry, data)
_cache: dict[str, tuple[float, float, Any]] = {}
_refreshing: set[str] = set()
_client: Optional[httpx.AsyncClient] = None


def _http_client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(25.0, connect=8.0),
            follow_redirects=True,
            limits=httpx.Limits(max_connections=40, max_keepalive_connections=20, keepalive_expiry=60.0),
        )
    return _client


async def close_client() -> None:
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
        _client = None


def _get_cached(key: str) -> tuple[Any, bool]:
    """Returns (data_or_None, needs_background_refresh)."""
    entry = _cache.get(key)
    if not entry:
        return None, False
    soft_exp, hard_exp, data = entry
    now = time.time()
    if now > hard_exp:
        return None, False
    return data, (now > soft_exp)


def _set_cached(key: str, data: Any, soft_ttl: int = 60, hard_ttl: Optional[int] = None) -> Any:
    now = time.time()
    h = hard_ttl if hard_ttl is not None else max(soft_ttl * 4, soft_ttl + 120)
    _cache[key] = (now + soft_ttl, now + h, data)
    return data


def _trigger_bg_refresh(key: str, coro_factory: Callable[[], Coroutine[Any, Any, Any]]) -> None:
    if key in _refreshing:
        return
    _refreshing.add(key)

    async def _runner() -> None:
        try:
            await coro_factory()
        except Exception:
            pass
        finally:
            _refreshing.discard(key)

    try:
        asyncio.create_task(_runner())
    except RuntimeError:
        _refreshing.discard(key)


def clear_cache() -> None:
    _cache.clear()
    _refreshing.clear()


def invalidate_offer(offer_id: str) -> None:
    oid_s = str(offer_id)
    for k in [k for k in _cache if k.startswith(f"cheap:detail:{oid_s}:")]:
        _cache.pop(k, None)
    for k, entry in list(_cache.items()):
        if k.startswith("cheap:offers:") and isinstance(entry[2], dict):
            items = entry[2].get("items") or []
            filtered = [it for it in items if str(it.get("item_id")) != oid_s]
            if len(filtered) != len(items):
                entry[2]["items"] = filtered


async def _cfg() -> tuple[str, str, float, float]:
    s = await db.get_all_settings()
    base = s.get("cheap_api_base", "https://cheap-api.godhosting.online/v1").rstrip("/")
    key = s.get("cheap_api_key", "").strip()
    markup_pct = float(s.get("cheap_markup_pct", "0") or 0)
    markup_inr = float(s.get("cheap_markup_inr", "0") or 0)
    return base, key, markup_pct, markup_inr


def apply_markup(base_inr: float, markup_pct: float, markup_inr: float) -> float:
    return round(max(0.0, base_inr * (1.0 + markup_pct / 100.0) + markup_inr), 2)


def _extract_price(item: dict) -> float:
    if item.get("price_paise") is not None:
        return float(item["price_paise"]) / 100.0
    if item.get("from_paise") is not None:
        return float(item["from_paise"]) / 100.0
    if item.get("price") is not None:
        return float(item["price"])
    if item.get("amount_paise") is not None:
        return float(item["amount_paise"]) / 100.0
    if item.get("amount") is not None:
        return float(item["amount"])
    return 0.0


async def _request(
    method: str,
    path: str,
    params: Optional[dict] = None,
    json_body: Optional[dict] = None,
    timeout: float = 25.0,
) -> dict[str, Any]:
    base, key, _, _ = await _cfg()
    if not key:
        raise RuntimeError("CHEAP_API_KEY_MISSING")
    headers = {
        "X-API-Key": key,
        "Authorization": f"Bearer {key}",
        "Accept": "application/json",
    }
    client = _http_client()
    attempts = 2 if method.upper() == "GET" else 1
    last_err: Optional[Exception] = None
    for attempt in range(attempts):
        try:
            resp = await client.request(
                method,
                f"{base}{path}",
                headers=headers,
                params=params,
                json=json_body,
                timeout=timeout,
            )
            break
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_err = exc
            if attempt + 1 < attempts:
                await close_client()
                client = _http_client()
                continue
            msg = str(exc).strip() or f"{exc.__class__.__name__} (supplier API slow/unreachable)"
            raise RuntimeError(msg) from exc
    else:
        raise RuntimeError(str(last_err) or "Network error")
    try:
        data = resp.json()
    except Exception:
        data = {"detail": resp.text}
    if resp.status_code >= 400:
        msg = data.get("detail") or data.get("error") or data.get("message") or resp.text
        if isinstance(msg, dict):
            msg = msg.get("message") or json.dumps(msg)
        raise RuntimeError(str(msg))
    return data


async def get_supplier_wallet(force: bool = False) -> dict[str, Any]:
    if not force:
        cached, stale = _get_cached("cheap:wallet")
        if cached is not None:
            if stale:
                _trigger_bg_refresh("cheap:wallet", lambda: get_supplier_wallet(force=True))
            return cached
    data = await _request("GET", "/wallet", timeout=10.0)
    return _set_cached("cheap:wallet", data, soft_ttl=30, hard_ttl=300)


def _tier_origin_param(tier: str, filters: dict[str, str]) -> Optional[str]:
    if filters.get("origin") and filters["origin"] != "any":
        return filters["origin"].lower()
    if tier == "cheap":
        return "phishing,stealer,resale,brute"
    if tier == "good":
        return "autoreg,self_registration,personal"
    return None


def _build_filter_params(tier: str, filters: dict[str, str]) -> dict[str, Any]:
    params: dict[str, Any] = {}
    origin = _tier_origin_param(tier, filters)
    if origin:
        params["origin"] = origin
    if filters.get("spam") in ("no", "free"):
        params["spam"] = "no"
    elif filters.get("spam") in ("yes", "blocked"):
        params["spam"] = "has"
    elif filters.get("spam") == "unknown":
        params["spam"] = "unknown"
    if filters.get("premium") == "yes":
        params["premium"] = "true"
    elif filters.get("premium") == "no":
        params["premium"] = "false"
    if filters.get("email") == "yes":
        params["email_linked"] = "true"
    elif filters.get("email") == "no":
        params["email_linked"] = "false"
    if filters.get("keyword"):
        params["q"] = filters["keyword"]
    return params


async def fetch_countries(tier: str, filters: dict[str, str], sort_mode: str = "price_asc", force: bool = False) -> list[dict]:
    _, _, markup_pct, markup_inr = await _cfg()
    cache_key = f"cheap:countries:{tier}:{sorted(filters.items())}:{sort_mode}:{markup_pct}:{markup_inr}"
    if not force:
        cached, stale = _get_cached(cache_key)
        if cached is not None:
            if stale:
                flt_copy = dict(filters)
                _trigger_bg_refresh(cache_key, lambda: fetch_countries(tier, flt_copy, sort_mode, force=True))
            return cached

    params = _build_filter_params(tier, filters)
    params["sort"] = {"az": "name", "price_asc": "price", "price_desc": "price"}.get(sort_mode, "price")
    data = await _request("GET", "/catalog/countries", params=params)
    raw_items = data.get("items") or []
    result = []
    for it in raw_items:
        count = int(it.get("count") or 0)
        if count <= 0:
            continue
        code = (it.get("code") or "").upper()
        iso, cname, flag, dial = country_info(code)
        base_price = _extract_price(it)
        if base_price <= 0:
            continue
        final_price = apply_markup(base_price, markup_pct, markup_inr)
        raw_dial = str(it.get("dial") or "").lstrip("+")
        dial_str = f"+{raw_dial}" if raw_dial else dial
        result.append({
            "code": iso,
            "name": it.get("name") or cname,
            "flag": it.get("flag") or flag,
            "dial": dial_str,
            "stock": count,
            "min_price_inr": final_price,
        })

    if sort_mode == "price_desc":
        result.sort(key=lambda c: -c["min_price_inr"])
    elif sort_mode == "az":
        result.sort(key=lambda c: c["name"])
    else:
        result.sort(key=lambda c: (c["min_price_inr"], c["name"]))

    return _set_cached(cache_key, result, soft_ttl=90, hard_ttl=600)


def _offers_cache_key(tier: str, country_code: str, page: int, filters: dict[str, str], per_page: int, markup_pct: float, markup_inr: float) -> str:
    return f"cheap:offers:{tier}:{country_code}:{page}:{per_page}:{sorted(filters.items())}:{markup_pct}:{markup_inr}"


async def has_cached_offers(
    tier: str,
    country_code: str,
    page: int,
    filters: dict[str, str],
    per_page: int = 16,
) -> bool:
    _, _, markup_pct, markup_inr = await _cfg()
    cached, _ = _get_cached(_offers_cache_key(tier, country_code, page, filters, per_page, markup_pct, markup_inr))
    return cached is not None


async def fetch_country_offers(
    tier: str,
    country_code: str,
    page: int,
    filters: dict[str, str],
    per_page: int = 16,
    force: bool = False,
) -> dict[str, Any]:
    _, _, markup_pct, markup_inr = await _cfg()
    cache_key = _offers_cache_key(tier, country_code, page, filters, per_page, markup_pct, markup_inr)
    if not force:
        cached, stale = _get_cached(cache_key)
        if cached is not None:
            if stale:
                flt_copy = dict(filters)
                _trigger_bg_refresh(cache_key, lambda: fetch_country_offers(tier, country_code, page, flt_copy, per_page, force=True))
            return cached

    params = _build_filter_params(tier, filters)
    params.update({
        "country": country_code.upper(),
        "page": page,
        "per_page": per_page,
        "sort": "price_asc",
    })
    data = await _request("GET", "/catalog", params=params, timeout=20.0)
    raw_items = data.get("items") or []
    parsed = []
    for it in raw_items:
        if it.get("available") is False:
            continue
        base_price = _extract_price(it)
        if base_price <= 0:
            continue
        final_price = apply_markup(base_price, markup_pct, markup_inr)
        parsed.append({
            "item_id": str(it["offer_id"]),
            "country_code": (it.get("country") or country_code).upper(),
            "price_inr": final_price,
            "base_price_inr": base_price,
            "origin": it.get("origin_label") or (it.get("origin") or "Unknown").title(),
            "spam": bool(it.get("spam_block")),
            "premium": bool(it.get("premium")),
            "twofa": bool(it.get("two_fa")),
            "has_email": bool(it.get("email_linked")),
        })

    total_items = int(data.get("total") or data.get("total_count") or len(parsed))
    total_pages = max(1, (total_items + per_page - 1) // per_page)
    min_price = min((i["price_inr"] for i in parsed), default=0.0)
    res = {
        "items": parsed,
        "total_items": total_items,
        "total_pages": total_pages,
        "min_price_inr": min_price,
    }
    return _set_cached(cache_key, res, soft_ttl=15, hard_ttl=45)


async def fetch_offer_detail(offer_id: str, force: bool = False) -> dict[str, Any]:
    _, _, markup_pct, markup_inr = await _cfg()
    cache_key = f"cheap:detail:{offer_id}:{markup_pct}:{markup_inr}"
    if not force:
        cached, stale = _get_cached(cache_key)
        if cached is not None:
            if stale:
                _trigger_bg_refresh(cache_key, lambda: fetch_offer_detail(offer_id, force=True))
            return cached
    data = await _request("GET", f"/catalog/{offer_id}", timeout=15.0)
    it = data.get("item") or data.get("offer") or data.get("account") or data
    if it.get("available") is False:
        raise RuntimeError("Account no longer available")
    base_price = _extract_price(it)
    final_price = apply_markup(base_price, markup_pct, markup_inr)
    cc = (it.get("country") or "US").upper()
    iso, cname, flag, dial = country_info(cc)
    raw_dial = str(it.get("dial_code") or "").lstrip("+")
    dial_str = f"+{raw_dial}" if raw_dial else dial
    return _set_cached(cache_key, {
        "item_id": str(it.get("offer_id") or offer_id),
        "country_code": iso,
        "country_name": it.get("country_name") or cname,
        "flag": it.get("country_flag") or flag,
        "dial": dial_str,
        "price_inr": final_price,
        "base_price_inr": base_price,
        "origin": it.get("origin_label") or (it.get("origin") or "Unknown").title(),
        "listed_at": str(it.get("listed_at") or ""),
        "last_seen": str(it.get("account_last_seen") or ""),
        "days_offline": int(it.get("days_offline") or 0),
        "premium": bool(it.get("premium")),
        "premium_until_date": str(it.get("premium_until_date") or ""),
        "channels": int(it.get("channels") or 0),
        "groups": int(it.get("groups") or it.get("chats") or 0),
        "admin": int(it.get("admins") or 0),
        "spam": bool(it.get("spam_block")),
        "spam_state": str(it.get("spam_state") or ""),
        "twofa": bool(it.get("two_fa")),
        "has_email": bool(it.get("email_linked")),
        "active_sessions": int(it["active_sessions"]) if it.get("active_sessions") is not None else None,
    }, soft_ttl=10, hard_ttl=30)


async def check_offer_health(offer_id: str) -> dict[str, Any]:
    return await _request("GET", f"/catalog/{offer_id}/health", timeout=10.0)


def _extract_order_id(obj: dict) -> str:
    return str(obj.get("order_id") or obj.get("id") or obj.get("order_no") or "").strip()


def _extract_creds(obj: dict) -> tuple[str, str, str]:
    creds = obj.get("credentials") if isinstance(obj.get("credentials"), dict) else {}
    phone = str(
        creds.get("login") or creds.get("phone") or obj.get("phone") or obj.get("login") or ""
    ).strip()
    if phone and not phone.startswith("+") and phone.lstrip("+").isdigit():
        phone = "+" + phone
    password = str(
        creds.get("password") or creds.get("two_fa") or obj.get("password") or ""
    ).strip()
    session_str = str(
        creds.get("session") or creds.get("string_session") or obj.get("session") or ""
    ).strip()
    return phone, password, session_str


async def place_order(offer_id: str, user_id: int, max_base_price: Optional[float] = None) -> dict[str, Any]:
    health = await check_offer_health(offer_id)
    if not health.get("buyable", True):
        invalidate_offer(offer_id)
        raise RuntimeError("Session not healthy — please pick another account.")

    body: dict[str, Any] = {
        "offer_id": int(offer_id) if str(offer_id).isdigit() else offer_id,
        "idempotency_key": f"blz-{user_id}-{offer_id}-{int(time.time())}",
    }
    if max_base_price is not None:
        body["max_price"] = round(float(max_base_price) * 1.02 + 0.5, 2)

    try:
        data = await _request("POST", "/orders", json_body=body, timeout=45.0)
    except Exception:
        invalidate_offer(offer_id)
        raise
    clear_cache()
    order = data.get("order") if isinstance(data.get("order"), dict) else data
    order_no = _extract_order_id(order) or _extract_order_id(data)
    phone, password, session_str = _extract_creds(order)
    if not phone:
        p2, pw2, s2 = _extract_creds(data)
        phone = phone or p2
        password = password or pw2
        session_str = session_str or s2

    status = str(order.get("status") or data.get("status") or "").lower()
    if order_no and not phone and status not in ("failed", "refunded", "cancelled", "canceled"):
        for attempt in range(6):
            try:
                det = await _request("GET", f"/orders/{order_no}")
                d_obj = det.get("order") if isinstance(det.get("order"), dict) else det
                status = str(d_obj.get("status") or status).lower()
                p_d, pw_d, s_d = _extract_creds(d_obj)
                phone = phone or p_d
                password = password or pw_d
                session_str = session_str or s_d
                if status in ("failed", "refunded", "cancelled", "canceled"):
                    raise RuntimeError(f"Order {status} by supplier")
            except RuntimeError:
                raise
            except Exception:
                pass
            if not phone:
                try:
                    rev = await _request("POST", f"/orders/{order_no}/reveal", json_body={})
                    p3, pw3, s3 = _extract_creds(rev)
                    phone = phone or p3
                    password = password or pw3
                    session_str = session_str or s3
                except Exception:
                    pass
            if not phone:
                try:
                    lg = await _request("GET", f"/orders/{order_no}/login")
                    p4, pw4, s4 = _extract_creds(lg)
                    phone = phone or p4
                    password = password or pw4
                    session_str = session_str or s4
                except Exception:
                    pass
            if phone:
                break
            await asyncio.sleep(min(1.5 + attempt * 0.5, 3.0))

    if status in ("refunded", "failed", "cancelled", "canceled"):
        raise RuntimeError(f"Order {status} by supplier")

    return {
        "order_no": order_no,
        "phone": phone,
        "password": password,
        "session": session_str,
        "dc_id": order.get("dc_id") or data.get("dc_id") or "",
        "raw": data,
    }


async def place_bulk_order(
    country_code: str,
    count: int,
    tier: str,
    filters: dict[str, str],
) -> dict[str, Any]:
    _, _, markup_pct, markup_inr = await _cfg()
    body: dict[str, Any] = {
        "country": country_code.upper(),
        "count": max(1, min(15, int(count))),
        "min_price": 1.0,
        "max_price": 5000.0,
        "spam": "no" if filters.get("spam") == "no" else ("has" if filters.get("spam") == "yes" else "any"),
        "use_stored": False,
        "use_live": True,
    }
    origin = _tier_origin_param(tier, filters)
    if origin:
        body["origin"] = origin
    if filters.get("premium") == "yes":
        body["premium"] = True
    elif filters.get("premium") == "no":
        body["premium"] = False

    data = await _request("POST", "/orders/bulk", json_body=body, timeout=60.0)
    clear_cache()
    raw_orders = data.get("orders") or []
    parsed_orders = []
    for o in raw_orders:
        phone, password, session_str = _extract_creds(o)
        base_p = _extract_price(o)
        parsed_orders.append({
            "order_no": _extract_order_id(o),
            "phone": phone,
            "password": password,
            "session": session_str,
            "base_price_inr": base_p,
            "price_inr": apply_markup(base_p, markup_pct, markup_inr) if base_p > 0 else 0.0,
        })
    return {
        "orders": parsed_orders,
        "raw": data,
    }


async def get_order_otp(order_no: str, wait: int = 25) -> dict[str, Any]:
    for method, path, params, body in [
        ("GET", f"/orders/{order_no}/otp", {"wait": wait}, None),
        ("POST", f"/orders/{order_no}/otp", {"wait": wait}, {"wait": wait}),
    ]:
        try:
            data = await _request(method, path, params=params, json_body=body, timeout=max(35.0, wait + 12.0))
            cur = data.get("data") if isinstance(data.get("data"), dict) else data
            code = str(
                cur.get("code") or cur.get("otp") or cur.get("login_code") or cur.get("telegram_code") or ""
            ).strip()
            if not code and isinstance(cur.get("codes"), list) and cur["codes"]:
                first = cur["codes"][0]
                code = str(first.get("code") or first.get("otp") if isinstance(first, dict) else first).strip()
            if code:
                return {"ok": True, "code": code}
            return {"ok": False, "message": "No login code yet. Enter the phone in Telegram, request the code, wait 5-10s, then tap Get OTP again."}
        except Exception:
            continue
    return {"ok": False, "message": "No login code yet. Enter the phone in Telegram, request the code, wait 5-10s, then tap Get OTP again."}


async def download_order_session(order_no: str) -> tuple[bytes, str]:
    base, key, _, _ = await _cfg()
    headers = {"X-API-Key": key, "Authorization": f"Bearer {key}"}
    client = _http_client()
    resp = await client.get(f"{base}/orders/{order_no}/session", headers=headers, timeout=25.0)
    if resp.status_code >= 400:
        raise RuntimeError(resp.text[:200])
    ct = resp.headers.get("content-type", "")
    if "application/json" in ct:
        data = resp.json()
        content = data.get("session") or data.get("string_session") or data.get("content") or ""
        fname = data.get("filename") or f"{order_no}.session.txt"
        return str(content).encode("utf-8"), fname
    fname = f"{order_no}.session"
    cd = resp.headers.get("content-disposition", "")
    if "filename=" in cd:
        fname = cd.split("filename=")[-1].strip(' "\'')
    return resp.content, fname


async def list_supplier_topups(limit: int = 6) -> dict[str, Any]:
    return await _request("GET", "/wallet/topups", params={"limit": limit}, timeout=12.0)


async def get_supplier_topup(topup_id: int) -> dict[str, Any]:
    return await _request("GET", f"/wallet/topups/{topup_id}", timeout=12.0)


async def create_fampay_topup(
    amount_inr: float,
    method_id: Optional[int] = None,
    vpa: Optional[str] = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"amount_inr": round(float(amount_inr), 2)}
    if method_id is not None:
        body["method_id"] = int(method_id)
    if vpa:
        body["vpa"] = vpa
    return await _request("POST", "/wallet/topups/fampay", json_body=body, timeout=15.0)


async def check_fampay_topup(topup_id: int) -> dict[str, Any]:
    data = await _request("POST", f"/wallet/topups/{topup_id}/fampay/check", json_body={}, timeout=20.0)
    if str(data.get("status") or "").lower() == "paid":
        _cache.pop("cheap:wallet", None)
    return data


async def verify_upi_topup(topup_id: int, utr: str) -> dict[str, Any]:
    clean_utr = utr.strip()
    try:
        data = await _request("POST", f"/wallet/topups/{topup_id}/verify", json_body={"utr": clean_utr}, timeout=20.0)
    except Exception:
        data = await _request("POST", f"/wallet/topups/{topup_id}/utr", json_body={"utr": clean_utr}, timeout=20.0)
    if str(data.get("status") or "").lower() == "paid":
        _cache.pop("cheap:wallet", None)
    return data


async def create_crypto_topup(amount_inr: float, network: str = "bep20") -> dict[str, Any]:
    body = {"amount_inr": round(float(amount_inr), 2), "network": network}
    return await _request("POST", "/wallet/topups/crypto", json_body=body, timeout=15.0)


async def submit_crypto_txid(topup_id: int, txid: str) -> dict[str, Any]:
    return await _request(
        "POST",
        f"/wallet/topups/{topup_id}/crypto/txid",
        json_body={"txid": txid.strip()},
        timeout=15.0,
    )


async def fetch_topup_qr_bytes(topup_id: int) -> Optional[bytes]:
    base, key, _, _ = await _cfg()
    if not key:
        return None
    headers = {"X-API-Key": key, "Authorization": f"Bearer {key}"}
    client = _http_client()
    try:
        resp = await client.get(f"{base}/wallet/topups/{topup_id}/qr.png", headers=headers, timeout=15.0)
        if resp.status_code == 200 and resp.content:
            return resp.content
    except Exception:
        pass
    return None
