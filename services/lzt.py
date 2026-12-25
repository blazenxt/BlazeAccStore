import time
from typing import Any, Optional
import httpx

import db
from services.countries import country_info

BASE_URL = "https://api.lzt.market"

# Simple in-memory cache: key -> (expires_at, data)
_cache: dict[str, tuple[float, Any]] = {}


def _get_cached(key: str) -> Any:
    entry = _cache.get(key)
    if entry and entry[0] > time.time():
        return entry[1]
    return None


def _set_cached(key: str, data: Any, ttl: int = 90) -> Any:
    _cache[key] = (time.time() + ttl, data)
    return data


def clear_cache() -> None:
    _cache.clear()


def _to_inr(price: float, currency: str, rub_to_inr: float, usd_to_inr: float, markup_pct: float) -> float:
    cur = (currency or "rub").lower()
    if cur == "usd":
        base = price * usd_to_inr
    elif cur == "inr":
        base = price
    else:
        base = price * rub_to_inr
    return round(base * (1.0 + markup_pct / 100.0), 2)


def _origin_label(raw_origin: str) -> str:
    mapping = {
        "autoreg": "Autoreg",
        "self_registration": "Autoreg",
        "phishing": "Phishing",
        "stealer": "Stealer",
        "resale": "Resale",
        "brute": "Brute",
        "personal": "Personal",
        "retreive": "Retrieve",
    }
    return mapping.get((raw_origin or "").lower(), (raw_origin or "Unknown").title())


async def _request(method: str, path: str, params: Optional[dict] = None, json_data: Optional[dict] = None) -> dict:
    token = await db.get_setting("lzt_token", "")
    if not token:
        raise RuntimeError("LZT_TOKEN_MISSING")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    async with httpx.AsyncClient(timeout=25.0) as client:
        resp = await client.request(method, f"{BASE_URL}{path}", headers=headers, params=params, json=json_data)
        if resp.status_code == 401:
            raise RuntimeError("LZT_TOKEN_INVALID")
        data = resp.json()
        if resp.status_code >= 400 or "errors" in data:
            errs = data.get("errors") or [resp.text]
            raise RuntimeError(f"LZT_API_ERROR: {errs}")
        return data


async def get_rate_cfg() -> tuple[float, float, float]:
    s = await db.get_all_settings()
    rub = float(s.get("lzt_rub_to_inr", "1.08"))
    usd = float(s.get("lzt_usd_to_inr", "86.0"))
    markup = float(s.get("lzt_markup_pct", "35"))
    return rub, usd, markup


async def fetch_country_summary(
    server_tier: str,
    filters: dict[str, str],
) -> list[dict]:
    """
    Fetch Telegram stock summary aggregated by country for Server 1 (cheap) or Server 2 (good).
    Returns list of dicts: {code, name, flag, dial, stock, min_price_inr}.
    """
    rub, usd, markup = await get_rate_cfg()
    cache_key = f"lzt:countries:{server_tier}:{sorted(filters.items())}:{rub}:{usd}:{markup}"
    cached = _get_cached(cache_key)
    if cached is not None:
        return cached

    params: list[tuple[str, str]] = [("order_by", "price_to_up")]
    if server_tier == "cheap":
        for o in ("phishing", "stealer", "resale", "brute"):
            params.append(("origin[]", o))
    else:
        for o in ("autoreg", "self_registration", "personal"):
            params.append(("origin[]", o))

    if filters.get("spam") == "no":
        params.append(("spam", "no"))
    elif filters.get("spam") == "yes":
        params.append(("spam", "yes"))

    if filters.get("premium") == "yes":
        params.append(("premium", "yes"))
    elif filters.get("premium") == "no":
        params.append(("premium", "no"))

    if filters.get("origin") and filters["origin"] != "any":
        params = [p for p in params if p[0] != "origin[]"]
        params.append(("origin[]", filters["origin"]))

    if filters.get("keyword"):
        params.append(("title", filters["keyword"]))

    # Fetch first 3 pages of cheapest items to build country map quickly
    by_country: dict[str, dict] = {}
    for page in (1, 2, 3):
        page_params = params + [("page", str(page))]
        data = await _request("GET", "/telegram", params=page_params)
        items = data.get("items") or []
        if not items:
            break
        for it in items:
            cc = (it.get("telegram_country") or "").upper()
            if not cc:
                continue
            price_inr = _to_inr(float(it.get("price", 0)), it.get("price_currency", "rub"), rub, usd, markup)
            if cc not in by_country:
                iso, name, flag, dial = country_info(cc)
                by_country[cc] = {
                    "code": iso,
                    "name": name,
                    "flag": flag,
                    "dial": dial,
                    "stock": 0,
                    "min_price_inr": price_inr,
                }
            by_country[cc]["stock"] += 1
            if price_inr < by_country[cc]["min_price_inr"]:
                by_country[cc]["min_price_inr"] = price_inr
        if not data.get("hasNextPage"):
            break

    result = list(by_country.values())
    return _set_cached(cache_key, result, ttl=90)


async def fetch_country_items(
    server_tier: str,
    country_code: str,
    page: int,
    filters: dict[str, str],
) -> dict[str, Any]:
    """
    Fetch items for a specific country & page.
    Returns {items: [...], total_items: int, total_pages: int, min_price_inr: float}.
    """
    rub, usd, markup = await get_rate_cfg()
    cache_key = f"lzt:items:{server_tier}:{country_code}:{page}:{sorted(filters.items())}:{rub}:{usd}:{markup}"
    cached = _get_cached(cache_key)
    if cached is not None:
        return cached

    params: list[tuple[str, str]] = [
        ("country[]", country_code.upper()),
        ("order_by", "price_to_up"),
        ("page", str(page)),
    ]
    if server_tier == "cheap":
        for o in ("phishing", "stealer", "resale", "brute"):
            params.append(("origin[]", o))
    else:
        for o in ("autoreg", "self_registration", "personal"):
            params.append(("origin[]", o))

    if filters.get("spam") in ("yes", "no"):
        params.append(("spam", filters["spam"]))
    if filters.get("premium") in ("yes", "no"):
        params.append(("premium", filters["premium"]))
    if filters.get("origin") and filters["origin"] != "any":
        params = [p for p in params if p[0] != "origin[]"]
        params.append(("origin[]", filters["origin"]))
    if filters.get("keyword"):
        params.append(("title", filters["keyword"]))

    data = await _request("GET", "/telegram", params=params)
    raw_items = data.get("items") or []
    parsed = []
    for it in raw_items:
        price_inr = _to_inr(float(it.get("price", 0)), it.get("price_currency", "rub"), rub, usd, markup)
        parsed.append({
            "item_id": str(it["item_id"]),
            "country_code": (it.get("telegram_country") or country_code).upper(),
            "price_inr": price_inr,
            "origin": _origin_label(it.get("item_origin", "")),
            "spam": bool(it.get("telegram_spam_block")),
            "premium": bool(it.get("telegram_premium")),
            "twofa": bool(it.get("telegram_password")),
            "has_email": bool(it.get("email_login_data") or it.get("telegram_has_email")),
            "raw": it,
        })
    total_items = int(data.get("totalItems") or len(parsed))
    per_page = int(data.get("perPage") or 40)
    total_pages = max(1, (total_items + per_page - 1) // per_page)
    min_price = min((i["price_inr"] for i in parsed), default=0.0)
    res = {
        "items": parsed,
        "total_items": total_items,
        "total_pages": total_pages,
        "min_price_inr": min_price,
    }
    return _set_cached(cache_key, res, ttl=60)


async def fetch_item_detail(item_id: str) -> dict[str, Any]:
    rub, usd, markup = await get_rate_cfg()
    data = await _request("GET", f"/{item_id}")
    it = data.get("item") or data
    price_inr = _to_inr(float(it.get("price", 0)), it.get("price_currency", "rub"), rub, usd, markup)
    cc = (it.get("telegram_country") or "").upper()
    iso, name, flag, dial = country_info(cc or "US")
    return {
        "item_id": str(it.get("item_id", item_id)),
        "country_code": iso,
        "country_name": name,
        "flag": flag,
        "dial": dial,
        "price_inr": price_inr,
        "origin": _origin_label(it.get("item_origin", "")),
        "published_date": int(it.get("published_date") or 0),
        "last_seen": int(it.get("telegram_last_seen") or 0),
        "premium": bool(it.get("telegram_premium")),
        "channels": int(it.get("telegram_channels_count") or 0),
        "groups": int(it.get("telegram_chats_count") or 0),
        "admin": int(it.get("telegram_admin_count") or 0),
        "spam": bool(it.get("telegram_spam_block")),
        "twofa": bool(it.get("telegram_password")),
        "has_email": bool(it.get("email_login_data") or it.get("telegram_has_email")),
        "item_state": it.get("item_state", "active"),
    }


async def buy_item(item_id: str) -> dict[str, Any]:
    data = await _request("POST", f"/{item_id}/fast-buy")
    clear_cache()
    it = data.get("item") or data
    login_data = it.get("loginData") or {}
    return {
        "item_id": str(item_id),
        "login": login_data.get("login") or it.get("telegram_phone") or "",
        "password": login_data.get("password") or "",
        "raw_data": login_data.get("raw") or it.get("telegram_session_id") or "",
        "full": data,
    }
