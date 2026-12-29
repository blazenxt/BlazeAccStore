import asyncio
import logging
import os
import re
import time
from typing import Any, Optional

import httpx

import db
from services.countries import detect_country_by_phone

logger = logging.getLogger("blaze-store.voltx")

DEFAULT_BASE_URL = "https://api.2oo9.cloud/MXS47FLFX0U/tnevs/@public/api"

POPULAR_SERVICES: list[tuple[str, str, str]] = [
    ("wa", "WhatsApp", "💬"),
    ("fb", "Facebook", "📘"),
    ("tt", "TikTok", "🎵"),
    ("tg", "Telegram", "✈️"),
    ("imo", "IMO", "📞"),
    ("twilio", "Twilio", "📲"),
]

_CANONICAL_SIDS: dict[str, tuple[str, str]] = {
    "whatsapp": ("wa", "WhatsApp"),
    "wa": ("wa", "WhatsApp"),
    "facebook": ("fb", "Facebook"),
    "fb": ("fb", "Facebook"),
    "tiktok": ("tt", "TikTok"),
    "tt": ("tt", "TikTok"),
    "telegram": ("tg", "Telegram"),
    "tg": ("tg", "Telegram"),
    "imo": ("imo", "IMO"),
    "twilio": ("twilio", "Twilio"),
    "instagram": ("ig", "Instagram"),
    "ig": ("ig", "Instagram"),
    "google": ("go", "Google"),
    "go": ("go", "Google"),
    "amazon": ("am", "Amazon"),
    "am": ("am", "Amazon"),
    "smartlife": ("smartlife", "SmartLife"),
    "plvotp": ("plvotp", "PLVOTP"),
    "infosms": ("infosms", "InfoSMS"),
    "alligator": ("alligator", "Alligator"),
    "verify": ("verify", "Verify"),
    "authmsg": ("authmsg", "AUTHMSG"),
    "tiger": ("tiger", "Tiger"),
}

_cache: dict[str, tuple[float, Any]] = {}
_client: Optional[httpx.AsyncClient] = None


class VoltXError(RuntimeError):
    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


def clear_cache() -> None:
    _cache.clear()


def _get_cached(key: str) -> Any:
    item = _cache.get(key)
    if item and time.time() < item[0]:
        return item[1]
    return None


def _set_cached(key: str, val: Any, ttl: float) -> Any:
    _cache[key] = (time.time() + ttl, val)
    return val


async def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(20.0, connect=8.0),
            limits=httpx.Limits(max_connections=30, max_keepalive_connections=15),
        )
    return _client


async def close_client() -> None:
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


async def _cfg() -> tuple[str, str, float]:
    s = await db.get_all_settings()
    base = (s.get("voltx_base_url") or os.getenv("VOLTX_BASE_URL", "") or DEFAULT_BASE_URL).strip().rstrip("/")
    key = (s.get("voltx_api_key") or os.getenv("VOLTX_API_KEY", "")).strip()
    try:
        otp_price = max(0.5, float(s.get("voltx_otp_price_inr", "5.0") or 5.0))
    except Exception:
        otp_price = 5.0
    return base, key, otp_price


def normalize_sid(raw_sid: str) -> tuple[str, str]:
    clean = re.sub(r"[\x00-\x1f]+", "", str(raw_sid or "")).strip()
    low = clean.lower()
    if low in _CANONICAL_SIDS:
        return _CANONICAL_SIDS[low]
    slug = re.sub(r"[^a-z0-9]+", "", low) or "other"
    return slug, clean or slug.upper()


def _clean_rid(range_str: str) -> str:
    return re.sub(r"[^0-9]", "", str(range_str or ""))


async def _req(method: str, path: str, json_body: Optional[dict] = None) -> dict[str, Any]:
    base, key, _ = await _cfg()
    if not key:
        raise VoltXError("VOLTX_KEY_MISSING", code="VOLTX_KEY_MISSING")

    client = await _get_client()
    url = f"{base}{path}"
    headers = {"mauthapi": key}
    try:
        if method == "POST":
            resp = await client.post(url, headers=headers, json=json_body or {})
        else:
            resp = await client.get(url, headers=headers)
    except Exception as e:
        raise VoltXError(f"OTP gateway connection failed: {e}", code="NET_ERR")

    try:
        data = resp.json()
    except Exception:
        raise VoltXError(resp.text[:160] or f"HTTP {resp.status_code}", code=f"HTTP_{resp.status_code}")

    meta = data.get("meta") if isinstance(data, dict) else None
    code = int(meta.get("code", resp.status_code)) if isinstance(meta, dict) else resp.status_code
    status = str(meta.get("status", "")).lower() if isinstance(meta, dict) else ""
    msg = str(data.get("message") or "")

    if code == 200 and status == "ok":
        return data
    if code == 2946 or status == "not_found":
        raise VoltXError("No numbers left on this range right now.", code="NO_STOCK")
    if code in (401, 403):
        raise VoltXError("OTP gateway authentication error.", code="BAD_KEY")
    if code == 429:
        raise VoltXError("Too many requests — please wait 3 seconds and retry.", code="RATE_LIMIT")
    raise VoltXError(msg or f"Gateway error ({code})", code=f"CODE_{code}")


async def fetch_live_catalog(force: bool = False) -> tuple[list[dict[str, Any]], float]:
    """Return high-traffic live services & ranges combining /liveaccess and /console."""
    _, _, otp_price = await _cfg()
    if not force:
        cached = _get_cached("voltx:catalog")
        if cached is not None:
            return cached, otp_price

    live_res, console_res = await asyncio.gather(
        _req("GET", "/liveaccess"),
        _req("GET", "/console"),
        return_exceptions=True,
    )
    if isinstance(live_res, Exception):
        if isinstance(console_res, Exception):
            raise live_res
        live_services = []
    else:
        live_services = ((live_res.get("data") or {}).get("services") or [])

    console_hits = []
    if not isinstance(console_res, Exception):
        console_hits = ((console_res.get("data") or {}).get("hits") or [])

    # Count live console hits per (svc_code, rid) and total per svc_code
    svc_hits: dict[str, int] = {}
    range_hits: dict[tuple[str, str], int] = {}
    svc_latest: dict[str, int] = {}
    console_ranges: dict[str, set[str]] = {}

    for h in console_hits:
        raw_sid = str(h.get("sid") or "").strip()
        if not raw_sid or raw_sid.isdigit():
            continue
        code, _ = normalize_sid(raw_sid)
        rid = _clean_rid(str(h.get("range") or ""))
        if not rid:
            continue
        ts = int(h.get("time") or 0)
        svc_hits[code] = svc_hits.get(code, 0) + 1
        range_hits[(code, rid)] = range_hits.get((code, rid), 0) + 1
        if ts > svc_latest.get(code, 0):
            svc_latest[code] = ts
        console_ranges.setdefault(code, set()).add(rid)

    by_code: dict[str, dict[str, Any]] = {}
    for item in live_services:
        raw_sid = str(item.get("sid") or "").strip()
        if not raw_sid or raw_sid.isdigit():
            continue
        code, name = normalize_sid(raw_sid)
        last_at = int(item.get("last_at") or 0)
        entry = by_code.setdefault(code, {
            "code": code,
            "name": name,
            "rids": set(),
            "last_at": 0,
            "hits_15m": 0,
        })
        if last_at > entry["last_at"]:
            entry["last_at"] = last_at
        for r in item.get("ranges") or []:
            rid = _clean_rid(r)
            if len(rid) >= 3:
                entry["rids"].add(rid)

    for code, rids in console_ranges.items():
        if code not in by_code:
            _, name = normalize_sid(code)
            by_code[code] = {
                "code": code,
                "name": name,
                "rids": set(),
                "last_at": svc_latest.get(code, 0),
                "hits_15m": 0,
            }
        entry = by_code[code]
        entry["rids"].update(r for r in rids if len(r) >= 3)
        if svc_latest.get(code, 0) > entry["last_at"]:
            entry["last_at"] = svc_latest[code]

    out: list[dict[str, Any]] = []
    for code, entry in by_code.items():
        rids = sorted(entry["rids"])
        if not rids:
            continue
        hits_15m = svc_hits.get(code, 0)
        ranges_meta = []
        for rid in rids:
            iso, cname, flag, dial = detect_country_by_phone(rid)
            rh = range_hits.get((code, rid), 0)
            ranges_meta.append({
                "rid": rid,
                "label": f"{rid}XXX",
                "hits": rh,
                "iso": iso,
                "country_name": cname,
                "flag": flag,
                "dial": dial,
            })
        ranges_meta.sort(key=lambda x: (-x["hits"], len(x["rid"]), x["rid"]))
        out.append({
            "code": code,
            "name": entry["name"],
            "hits_15m": hits_15m,
            "last_at": entry["last_at"],
            "range_count": len(ranges_meta),
            "ranges": ranges_meta,
        })

    # Rank strictly by live traffic (hits_15m desc, range_count desc, last_at desc)
    out.sort(key=lambda s: (-s["hits_15m"], -s["range_count"], -s["last_at"], s["name"]))
    _set_cached("voltx:catalog", out, ttl=20.0)
    return out, otp_price


def service_display_name(svc_code: str, catalog: Optional[list[dict[str, Any]]] = None) -> str:
    low = (svc_code or "").strip().lower()
    for c, n, _ in POPULAR_SERVICES:
        if c == low:
            return n
    if catalog:
        for s in catalog:
            if s["code"] == low:
                return s["name"]
    _, name = normalize_sid(low)
    return name


async def fetch_service_countries(svc_code: str, sort_dir: str = "t") -> tuple[list[dict[str, Any]], float]:
    """Return countries & live ranges for a service, ordered by traffic by default."""
    catalog, otp_price = await fetch_live_catalog()
    low = (svc_code or "").strip().lower()
    svc_obj = next((s for s in catalog if s["code"] == low), None)
    if not svc_obj:
        return [], otp_price

    by_iso: dict[str, dict[str, Any]] = {}
    for rm in svc_obj["ranges"]:
        iso = rm["iso"]
        c_entry = by_iso.setdefault(iso, {
            "country_id": iso,
            "iso": iso,
            "name": rm["country_name"],
            "flag": rm["flag"],
            "dial": rm["dial"],
            "price_inr": otp_price,
            "hits": 0,
            "ranges": [],
        })
        c_entry["hits"] += rm["hits"]
        c_entry["ranges"].append(rm)

    countries = list(by_iso.values())
    for c in countries:
        c["ranges"].sort(key=lambda r: (-r["hits"], len(r["rid"]), r["rid"]))
        c["range_count"] = len(c["ranges"])
        c["best_rid"] = c["ranges"][0]["rid"]

    if sort_dir == "a":
        countries.sort(key=lambda c: c["name"].lower())
    else:
        countries.sort(key=lambda c: (-c["hits"], -c["range_count"], c["name"].lower()))
    return countries, otp_price


async def get_recent_otp_ids() -> set[str]:
    try:
        res = await _req("GET", "/success-otp")
        otps = ((res.get("data") or {}).get("otps") or [])
        return {str(x.get("otp_id")) for x in otps if x.get("otp_id")}
    except Exception:
        return set()


async def allocate_number(
    rid_or_list: str | list[str],
    exclude_rids: Optional[set[str]] = None,
) -> dict[str, Any]:
    """Allocate a number from /getnum, auto-trying fallback ranges if needed."""
    candidates = [rid_or_list] if isinstance(rid_or_list, str) else list(rid_or_list)
    if exclude_rids:
        filtered = [r for r in candidates if r not in exclude_rids]
        if filtered:
            candidates = filtered

    seen_ids = await get_recent_otp_ids()
    last_err: Optional[Exception] = None
    for rid in candidates[:4]:
        try:
            res = await _req("POST", "/getnum", {"rid": str(rid)})
            d = res.get("data") or {}
            full_num = str(d.get("full_number") or "").strip()
            no_plus = str(d.get("no_plus_number") or full_num.lstrip("+")).strip()
            nat = str(d.get("national_number") or "").strip()
            if not full_num and no_plus:
                full_num = f"+{no_plus}"
            return {
                "phone": full_num,
                "no_plus": no_plus,
                "national": nat,
                "country": str(d.get("country") or ""),
                "operator": str(d.get("operator") or ""),
                "rid": str(rid),
                "seen_ids": seen_ids,
                "alloc_ms": int(time.time() * 1000) - 10_000,
            }
        except VoltXError as e:
            last_err = e
            if e.code == "NO_STOCK":
                continue
            raise
    raise last_err or VoltXError("No numbers available on selected range right now.", code="NO_STOCK")


def extract_otp_code(message: str) -> str:
    """Extract clean numeric/dashed verification code from SMS text."""
    clean = re.sub(r"[\x00-\x1f]+", " ", str(message or "")).strip()
    m_dash = re.search(r"\b(\d{3}-\d{3})\b", clean)
    if m_dash:
        return m_dash.group(1)
    # Match 4-8 digit OTP standalone (skip trailing base64 app hashes like H29Q+Fsn4Sr)
    for m in re.finditer(r"(?<![A-Za-z0-9+/=])(\d{4,8})(?![A-Za-z0-9+/=])", clean):
        return m.group(1)
    m_any = re.search(r"\b(\d{4,8})\b", clean)
    return m_any.group(1) if m_any else ""


async def check_otp_for_number(
    no_plus: str,
    national: str = "",
    seen_ids: Optional[set[str]] = None,
    min_time_ms: int = 0,
) -> Optional[dict[str, Any]]:
    """Check /success-otp for a fresh OTP delivered to this number."""
    res = await _req("GET", "/success-otp")
    otps = ((res.get("data") or {}).get("otps") or [])
    seen = seen_ids or set()
    no_plus_clean = re.sub(r"[^0-9]", "", no_plus or "")
    nat_clean = re.sub(r"[^0-9]", "", national or "")

    for item in otps:
        oid = str(item.get("otp_id") or "")
        if oid and oid in seen:
            continue
        ts = int(item.get("time") or 0)
        if min_time_ms and ts and ts < min_time_ms:
            continue
        num = re.sub(r"[^0-9]", "", str(item.get("number") or ""))
        if not num:
            continue
        matched = (no_plus_clean and num == no_plus_clean) or (
            nat_clean and len(nat_clean) >= 6 and num.endswith(nat_clean)
        )
        if not matched:
            continue
        msg = re.sub(r"[\x00-\x1f]+", " ", str(item.get("message") or "")).strip()
        code = extract_otp_code(msg)
        return {
            "otp_id": oid,
            "code": code or msg[:24],
            "message": msg,
            "sid": str(item.get("sid") or ""),
            "time": ts,
        }
    return None
