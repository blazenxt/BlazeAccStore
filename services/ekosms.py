import asyncio
import json
import os
import time
from typing import Any, Optional
import httpx

import db
from services.countries import country_info

DEFAULT_BASE_URL = "https://api.ekosms.com/stubs/handler_api.php"

_client: Optional[httpx.AsyncClient] = None
_cache: dict[str, tuple[float, Any]] = {}

# Popular services quick-pinned for cheap OTP numbers
POPULAR_SERVICES: list[tuple[str, str, str]] = [
    ("wa", "WhatsApp", "💬"),
    ("tg", "Telegram", "✈️"),
    ("go", "Google / Gmail", "🔍"),
    ("am", "Amazon", "📦"),
    ("fb", "Facebook", "📘"),
    ("ig", "Instagram", "📸"),
    ("dr", "OpenAI / ChatGPT", "🤖"),
    ("snbo", "Discord", "🎮"),
    ("rzws", "Microsoft", "🪟"),
    ("xt", "Flipkart", "🛍"),
]
_POPULAR_NAMES = {code: name for code, name, _ in POPULAR_SERVICES}


def _http_client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            timeout=20.0,
            limits=httpx.Limits(max_connections=40, max_keepalive_connections=15),
        )
    return _client


async def close_client() -> None:
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


def clear_cache() -> None:
    _cache.clear()


def _get_cached(key: str) -> Any:
    entry = _cache.get(key)
    if entry and entry[0] > time.monotonic():
        return entry[1]
    return None


def _set_cached(key: str, val: Any, ttl: float = 60.0) -> Any:
    _cache[key] = (time.monotonic() + ttl, val)
    return val


class EkoSMSError(RuntimeError):
    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


async def _cfg() -> tuple[str, str, float, float]:
    s = await db.get_all_settings()
    base = (s.get("ekosms_base_url") or DEFAULT_BASE_URL).strip()
    key = (s.get("ekosms_api_key") or os.getenv("EKOSMS_API_KEY", "")).strip()
    markup_pct = float(s.get("ekosms_markup_pct", "25") or 0)
    markup_inr = float(s.get("ekosms_markup_inr", "0") or 0)
    return base, key, markup_pct, markup_inr


def apply_markup(base_inr: float, markup_pct: float, markup_inr: float) -> float:
    return round(max(0.01, base_inr * (1.0 + markup_pct / 100.0) + markup_inr), 2)


_KNOWN_ERRORS = {
    "BAD_KEY": "OTP gateway authentication error — contact support.",
    "BAD_ACTION": "Invalid OTP request action.",
    "BAD_SERVICE": "Service unavailable right now.",
    "BAD_COUNTRY": "Country unavailable right now.",
    "NO_BALANCE": "Supplier OTP balance low — contact support.",
    "NO_NUMBERS": "No numbers available right now for this country/provider.",
    "NO_ACTIVATION": "Activation ID not found.",
    "WRONG_MAX_PRICE": "Price increased upstream — refresh and try again.",
    "EARLY_CANCEL_DENIED": "Too early to cancel — try again in a few seconds.",
    "TOO_MANY_REQUESTS": "Rate limit — retry in a moment.",
    "USER_BANNED": "OTP supplier account suspended — contact support.",
    "SERVICE_BANNED": "Service temporarily rate-limited.",
}


async def _call(action: str, params: Optional[dict[str, Any]] = None, timeout: float = 20.0) -> Any:
    base, key, _, _ = await _cfg()
    if not key:
        raise EkoSMSError("EKOSMS_KEY_MISSING", code="EKOSMS_KEY_MISSING")

    q: dict[str, Any] = {"api_key": key, "action": action}
    if params:
        q.update({k: v for k, v in params.items() if v is not None})

    client = _http_client()
    resp = await client.get(base, params=q, timeout=timeout)
    raw = resp.text.strip()

    if resp.status_code == 401 or raw == "BAD_KEY":
        raise EkoSMSError("OTP gateway authentication error.", code="BAD_KEY")

    # Try JSON first
    if raw.startswith("{") or raw.startswith("["):
        try:
            data = resp.json()
            if isinstance(data, dict):
                if data.get("status") == "error" or data.get("errorCode"):
                    ec = str(data.get("errorCode") or data.get("code") or "ERROR")
                    msg = _KNOWN_ERRORS.get(ec) or str(data.get("message") or ec)
                    raise EkoSMSError(msg, code=ec)
            return data
        except EkoSMSError:
            raise
        except Exception:
            pass

    if raw in _KNOWN_ERRORS or raw.startswith("WRONG_MAX_PRICE:"):
        code = raw.split(":", 1)[0]
        msg = _KNOWN_ERRORS.get(code, raw)
        if code == "WRONG_MAX_PRICE" and ":" in raw:
            msg = f"Upstream minimum price is ₹{raw.split(':', 1)[1]}"
        raise EkoSMSError(msg, code=code)

    if resp.status_code >= 400:
        raise EkoSMSError(raw[:200] or f"HTTP {resp.status_code}", code=f"HTTP_{resp.status_code}")

    return raw


async def get_balance() -> float:
    raw = await _call("getBalance", timeout=10.0)
    if isinstance(raw, str) and raw.startswith("ACCESS_BALANCE:"):
        return float(raw.split(":", 1)[1].strip())
    if isinstance(raw, dict) and raw.get("balance") is not None:
        return float(raw["balance"])
    raise EkoSMSError(f"Unexpected balance response: {raw}")


async def fetch_countries(force: bool = False) -> dict[str, dict[str, str]]:
    if not force:
        cached = _get_cached("ekosms:countries")
        if cached is not None:
            return cached

    data = await _call("getCountries", timeout=15.0)
    items = data.get("countries") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    by_id: dict[str, dict[str, str]] = {}
    for it in items or []:
        cid = str(it.get("id") or "").strip()
        if not cid:
            continue
        code = str(it.get("code") or "").strip()
        iso, cname, flag, dial = country_info(code or str(it.get("name") or ""))
        by_id[cid] = {
            "id": cid,
            "code": code or iso.lower(),
            "iso": iso,
            "name": str(it.get("name") or cname),
            "flag": flag,
            "dial": dial,
        }
    return _set_cached("ekosms:countries", by_id, ttl=1800.0)


async def fetch_services(force: bool = False) -> list[dict[str, str]]:
    if not force:
        cached = _get_cached("ekosms:services")
        if cached is not None:
            return cached

    data = await _call("getServicesList", timeout=15.0)
    items = data.get("services") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    parsed = []
    seen = set()
    for it in items or []:
        code = str(it.get("code") or "").strip().lower()
        name = str(it.get("name") or code.upper()).strip()
        if not code or code in seen:
            continue
        seen.add(code)
        parsed.append({"code": code, "name": name})
    return _set_cached("ekosms:services", parsed, ttl=1800.0)


def service_display_name(code: str, services_list: Optional[list[dict[str, str]]] = None) -> str:
    c = (code or "").lower()
    if c in _POPULAR_NAMES:
        return _POPULAR_NAMES[c]
    if services_list:
        for s in services_list:
            if s["code"] == c:
                return s["name"]
    return c.upper()


async def fetch_service_countries(service_code: str, force: bool = False) -> list[dict[str, Any]]:
    svc = service_code.strip().lower()
    _, _, markup_pct, markup_inr = await _cfg()
    cache_key = f"ekosms:prices:{svc}:{markup_pct}:{markup_inr}"
    if not force:
        cached = _get_cached(cache_key)
        if cached is not None:
            return cached

    countries_map, price_data = await asyncio.gather(
        fetch_countries(force=force),
        _call("getPricesV3", params={"service": svc}, timeout=20.0),
    )

    result: list[dict[str, Any]] = []
    if not isinstance(price_data, dict):
        return []

    for cid_raw, svc_map in price_data.items():
        cid = str(cid_raw)
        if not isinstance(svc_map, dict):
            continue
        svc_info = svc_map.get(svc)
        if not isinstance(svc_info, dict):
            # Some responses nest directly or under case variant
            svc_info = next((v for k, v in svc_map.items() if str(k).lower() == svc and isinstance(v, dict)), None)
        if not isinstance(svc_info, dict):
            continue

        total_count = int(svc_info.get("count") or 0)
        raw_providers = svc_info.get("providers") or {}
        parsed_providers: list[dict[str, Any]] = []

        if isinstance(raw_providers, dict):
            for pid, p_info in raw_providers.items():
                if not isinstance(p_info, dict):
                    continue
                p_count = int(p_info.get("count") or 0)
                if p_count <= 0:
                    continue
                base_p = 0.0
                if isinstance(p_info.get("prices"), dict):
                    pos = [float(pr) for pr, cnt in p_info["prices"].items() if int(cnt or 0) > 0 and float(pr) > 0]
                    base_p = min(pos) if pos else 0.0
                if base_p <= 0:
                    raw_p = p_info.get("price") if p_info.get("price") is not None else p_info.get("cost")
                    if isinstance(raw_p, list):
                        pos_l = [float(x) for x in raw_p if float(x) > 0]
                        base_p = min(pos_l) if pos_l else 0.0
                    elif raw_p is not None:
                        base_p = float(raw_p)
                if base_p <= 0:
                    continue
                pid_val = str(p_info.get("providerIds") or pid)
                parsed_providers.append({
                    "provider_id": pid_val,
                    "count": p_count,
                    "base_inr": base_p,
                    "price_inr": apply_markup(base_p, markup_pct, markup_inr),
                })

        raw_svc_price = svc_info.get("price")
        if isinstance(raw_svc_price, list):
            pos_sp = [float(x) for x in raw_svc_price if float(x) > 0]
            cheapest_base = min(pos_sp) if pos_sp else 0.0
        else:
            cheapest_base = float(raw_svc_price or 0.0)
        if parsed_providers:
            parsed_providers.sort(key=lambda x: (x["price_inr"], -x["count"]))
            cheapest_base = min(cheapest_base, parsed_providers[0]["base_inr"]) if cheapest_base > 0 else parsed_providers[0]["base_inr"]
            total_count = max(total_count, sum(p["count"] for p in parsed_providers))

        if total_count <= 0 or cheapest_base <= 0:
            continue

        cmeta = countries_map.get(cid)
        if cmeta:
            iso, name, flag, dial = cmeta["iso"], cmeta["name"], cmeta["flag"], cmeta["dial"]
        else:
            iso, name, flag, dial = country_info(cid)

        result.append({
            "country_id": cid,
            "iso": iso,
            "name": name,
            "flag": flag,
            "dial": dial,
            "total_count": total_count,
            "cheapest_base_inr": cheapest_base,
            "cheapest_inr": apply_markup(cheapest_base, markup_pct, markup_inr),
            "providers": parsed_providers,
        })

    result.sort(key=lambda x: (x["cheapest_inr"], -x["total_count"], x["name"]))
    return _set_cached(cache_key, result, ttl=45.0)


async def buy_number(
    country_id: str,
    service_code: str,
    max_base_price: Optional[float] = None,
    provider_id: Optional[str] = None,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "service": service_code.strip().lower(),
        "country": str(country_id).strip(),
    }
    if max_base_price is not None and max_base_price > 0:
        params["maxPrice"] = round(float(max_base_price) * 1.15 + 0.5, 4)
    if provider_id and provider_id != "auto":
        params["providerIds"] = str(provider_id)

    try:
        res = await _call("getNumberV2", params=params, timeout=25.0)
        if isinstance(res, dict) and res.get("activationId"):
            phone = str(res.get("phoneNumber") or "").strip()
            if phone and not phone.startswith("+"):
                phone = "+" + phone
            return {
                "activation_id": str(res["activationId"]),
                "phone": phone,
                "cost_inr": float(res.get("activationCost") or 0.0),
                "provider_id": str(res.get("activationOperator") or res.get("providerId") or provider_id or "auto"),
            }
    except EkoSMSError as e:
        if e.code != "BAD_ACTION":
            raise

    # Legacy text fallback
    raw = await _call("getNumber", params=params, timeout=25.0)
    if isinstance(raw, str) and raw.startswith("ACCESS_NUMBER:"):
        _, act_id, phone = raw.split(":", 2)
        phone = phone.strip()
        if phone and not phone.startswith("+"):
            phone = "+" + phone
        return {
            "activation_id": act_id.strip(),
            "phone": phone,
            "cost_inr": float(max_base_price or 0.0),
            "provider_id": str(provider_id or "auto"),
        }
    raise EkoSMSError(f"Unexpected getNumber response: {raw}")


async def check_status(activation_id: str) -> dict[str, Any]:
    try:
        res = await _call("getStatusV3", params={"id": activation_id}, timeout=12.0)
        if isinstance(res, dict):
            st = str(res.get("status") or "").upper()
            sms_list = res.get("sms") or []
            code = str(sms_list[-1]).strip() if sms_list else ""
            return {"status": st, "code": code, "sms": sms_list}
    except EkoSMSError as e:
        if e.code != "BAD_ACTION":
            raise

    raw = await _call("getStatus", params={"id": activation_id}, timeout=12.0)
    if isinstance(raw, str):
        if raw.startswith("STATUS_OK:"):
            code = raw.split(":", 1)[1].strip()
            return {"status": "STATUS_OK", "code": code, "sms": [code]}
        return {"status": raw.strip().upper(), "code": "", "sms": []}
    return {"status": "UNKNOWN", "code": "", "sms": []}


async def cancel_activation(activation_id: str) -> str:
    raw = await _call("setStatus", params={"status": 8, "id": activation_id}, timeout=12.0)
    return str(raw)


async def request_another_sms(activation_id: str) -> str:
    raw = await _call("setStatus", params={"status": 3, "id": activation_id}, timeout=12.0)
    return str(raw)
