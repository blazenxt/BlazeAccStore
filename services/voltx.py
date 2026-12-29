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

# Rolling 30-minute traffic telemetry populated 24/7 by start_traffic_loop()
# (svc_code, rid) -> {otp_id_or_sig: event_ts_sec}
_rolling_hits: dict[tuple[str, str], dict[str, float]] = {}
# rid -> expiry timestamp when /getnum returned NO_STOCK (2946)
_no_stock_until: dict[str, float] = {}
# (svc_code, rid) -> {"ok": float, "miss": float, "last_ts": float}
_range_quality: dict[tuple[str, str], dict[str, float]] = {}

_TRAFFIC_REFRESH_SEC = 12.0
_HIT_WINDOW_SEC = 1800.0
_NO_STOCK_COOLDOWN_SEC = 90.0

_seen_traffic_sigs: dict[str, float] = {}
_traffic_seeded = False
_pending_traffic_hits: list[dict[str, Any]] = []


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


DEFAULT_APP_PRICES_STR = "tg:0,wa:0,ig:0,twilio:0,fb:0,tt:0,imo:0"
_last_cfg_prices: tuple[float, dict[str, float]] = (0.0, {})


def get_cached_prices() -> tuple[float, dict[str, float]]:
    if _last_cfg_prices[1]:
        return _last_cfg_prices
    return 0.0, parse_app_prices(DEFAULT_APP_PRICES_STR, 0.0)


def parse_app_prices(raw: str, default_price: float) -> dict[str, float]:
    out: dict[str, float] = {}
    for part in str(raw or "").replace("\n", ",").split(","):
        if ":" not in part:
            continue
        k, v = part.split(":", 1)
        code = k.strip().lower()
        if not code:
            continue
        try:
            p = max(0.0, float(v.strip()))
            out[code] = round(p, 2)
        except Exception:
            continue
    return out


async def _cfg() -> tuple[str, str, float, dict[str, float]]:
    global _last_cfg_prices
    s = await db.get_all_settings()
    base = (s.get("voltx_base_url") or os.getenv("VOLTX_BASE_URL", "") or DEFAULT_BASE_URL).strip().rstrip("/")
    key = (s.get("voltx_api_key") or os.getenv("VOLTX_API_KEY", "")).strip()
    raw_otp = s.get("voltx_otp_price_inr")
    try:
        otp_price = max(0.0, float(raw_otp if (raw_otp is not None and str(raw_otp).strip() != "") else "0"))
    except Exception:
        otp_price = 0.0
    raw_map = s.get("voltx_app_prices")
    if raw_map is None or str(raw_map).strip() == "":
        raw_map = os.getenv("VOLTX_APP_PRICES", "") or DEFAULT_APP_PRICES_STR
    price_map = parse_app_prices(raw_map, otp_price)
    _last_cfg_prices = (otp_price, price_map)
    return base, key, otp_price, price_map


async def get_service_price_inr(svc_code: str) -> float:
    _, _, default_price, price_map = await _cfg()
    return price_map.get((svc_code or "").strip().lower(), default_price)


def price_range_inr(catalog: list[dict[str, Any]], fallback: float = 0.0) -> tuple[float, float]:
    prices = [
        float(s["price_inr"]) if s.get("price_inr") is not None else float(fallback)
        for s in (catalog or [])
    ]
    if not prices:
        return fallback, fallback
    return min(prices), max(prices)


def normalize_sid(raw_sid: str) -> tuple[str, str]:
    clean = re.sub(r"[\x00-\x1f]+", "", str(raw_sid or "")).strip()
    low = clean.lower()
    if low in _CANONICAL_SIDS:
        return _CANONICAL_SIDS[low]
    slug = re.sub(r"[^a-z0-9]+", "", low) or "other"
    return slug, clean or slug.upper()


def _clean_rid(range_str: str) -> str:
    return re.sub(r"[^0-9]", "", str(range_str or ""))


def mark_no_stock(rid: str) -> None:
    if rid:
        _no_stock_until[str(rid)] = time.time() + _NO_STOCK_COOLDOWN_SEC


def is_in_cooldown(rid: str) -> bool:
    exp = _no_stock_until.get(str(rid), 0.0)
    if exp and time.time() < exp:
        return True
    _no_stock_until.pop(str(rid), None)
    return False


def record_range_success(svc_code: str, rid: str) -> None:
    if not svc_code or not rid:
        return
    q = _range_quality.setdefault((svc_code, str(rid)), {"ok": 0.0, "miss": 0.0, "last_ts": 0.0})
    q["ok"] = min(20.0, q["ok"] + 1.0)
    q["miss"] = max(0.0, q["miss"] - 1.0)
    q["last_ts"] = time.time()
    _no_stock_until.pop(str(rid), None)


def record_range_miss(svc_code: str, rid: str) -> None:
    if not svc_code or not rid:
        return
    q = _range_quality.setdefault((svc_code, str(rid)), {"ok": 0.0, "miss": 0.0, "last_ts": 0.0})
    q["miss"] = min(20.0, q["miss"] + 1.0)
    q["last_ts"] = time.time()


def _update_rolling_telemetry(console_hits: list[dict[str, Any]]) -> None:
    now = time.time()
    cutoff = now - _HIT_WINDOW_SEC
    for h in console_hits:
        raw_sid = str(h.get("sid") or "").strip()
        if not raw_sid or raw_sid.isdigit():
            continue
        code, _ = normalize_sid(raw_sid)
        rid = _clean_rid(str(h.get("range") or ""))
        if not rid:
            continue
        ts_raw = float(h.get("time") or 0)
        ts_sec = ts_raw / 1000.0 if ts_raw > 1e11 else (ts_raw or now)
        if ts_sec < cutoff or ts_sec > now + 300:
            ts_sec = now
        sig = f"{ts_raw}:{hash(h.get('message') or '')}"
        bucket = _rolling_hits.setdefault((code, rid), {})
        bucket[sig] = ts_sec

    # Prune stale hits > 30m
    dead_keys = []
    for k, bucket in _rolling_hits.items():
        stale = [sig for sig, ts in bucket.items() if ts < cutoff]
        for sig in stale:
            bucket.pop(sig, None)
        if not bucket:
            dead_keys.append(k)
    for k in dead_keys:
        _rolling_hits.pop(k, None)


def _collect_unseen_console_hits(console_hits: list[dict[str, Any]]) -> None:
    """Capture freshly arrived live OTP hits for channel traffic broadcasting."""
    global _traffic_seeded
    now = time.time()
    cutoff = now - 3600.0
    if len(_seen_traffic_sigs) > 2000:
        for s_k in [k for k, ts in _seen_traffic_sigs.items() if ts < cutoff]:
            _seen_traffic_sigs.pop(s_k, None)

    new_items: list[dict[str, Any]] = []
    for h in console_hits:
        raw_sid = str(h.get("sid") or "").strip()
        if not raw_sid or raw_sid.isdigit():
            continue
        code, name = normalize_sid(raw_sid)
        rid = _clean_rid(str(h.get("range") or ""))
        if not rid:
            continue
        ts_raw = float(h.get("time") or 0)
        msg = re.sub(r"[\x00-\x1f]+", " ", str(h.get("message") or "")).strip()
        sig = f"{int(ts_raw)}:{code}:{rid}:{hash(msg)}"
        if sig in _seen_traffic_sigs:
            continue
        _seen_traffic_sigs[sig] = now
        if _traffic_seeded:
            iso, cname, flag, dial = detect_country_by_phone(rid)
            new_items.append({
                "code": code,
                "name": name,
                "rid": rid,
                "iso": iso,
                "country_name": cname,
                "flag": flag,
                "dial": dial,
                "otp_code": extract_otp_code(msg),
                "ts_raw": ts_raw,
            })

    if not _traffic_seeded:
        _traffic_seeded = True
        return

    if new_items:
        _pending_traffic_hits.extend(new_items)
        if len(_pending_traffic_hits) > 24:
            del _pending_traffic_hits[:-24]


def _range_live_metrics(svc_code: str, rid: str, snapshot_hits: int, from_liveaccess: bool) -> dict[str, Any]:
    now = time.time()
    bucket = _rolling_hits.get((svc_code, rid), {})
    hits_5m = sum(1 for ts in bucket.values() if ts >= now - 300.0)
    hits_15m = max(snapshot_hits, sum(1 for ts in bucket.values() if ts >= now - 900.0))
    q = _range_quality.get((svc_code, rid), {})
    ok_n = float(q.get("ok", 0.0))
    miss_n = float(q.get("miss", 0.0))
    cooldown = is_in_cooldown(rid)
    score = (
        hits_5m * 4.0
        + hits_15m * 1.5
        + (2.5 if from_liveaccess else 0.0)
        + ok_n * 20.0
        - min(miss_n, 10.0) * 1.5
        - (1000.0 if cooldown else 0.0)
    )
    return {
        "hits_5m": hits_5m,
        "hits_15m": hits_15m,
        "score": score,
        "cooldown": cooldown,
        "ok_n": int(ok_n),
    }


async def _req(method: str, path: str, json_body: Optional[dict] = None) -> dict[str, Any]:
    base, key, _, _ = await _cfg()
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
    """Return high-traffic live services & ranges combining /liveaccess, /console, and rolling velocity."""
    _, _, otp_price, price_map = await _cfg()
    if not force:
        cached = _get_cached("voltx:catalog")
        if cached is not None:
            for item in cached:
                item["price_inr"] = price_map.get(item["code"], otp_price)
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
        _update_rolling_telemetry(console_hits)
        _collect_unseen_console_hits(console_hits)

    svc_snap_hits: dict[str, int] = {}
    range_snap_hits: dict[tuple[str, str], int] = {}
    svc_latest: dict[str, int] = {}
    console_ranges: dict[str, set[str]] = {}
    liveaccess_rids: dict[str, set[str]] = {}

    for h in console_hits:
        raw_sid = str(h.get("sid") or "").strip()
        if not raw_sid or raw_sid.isdigit():
            continue
        code, _ = normalize_sid(raw_sid)
        rid = _clean_rid(str(h.get("range") or ""))
        if not rid:
            continue
        ts = int(h.get("time") or 0)
        svc_snap_hits[code] = svc_snap_hits.get(code, 0) + 1
        range_snap_hits[(code, rid)] = range_snap_hits.get((code, rid), 0) + 1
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
        })
        if last_at > entry["last_at"]:
            entry["last_at"] = last_at
        for r in item.get("ranges") or []:
            rid = _clean_rid(r)
            if len(rid) >= 3:
                entry["rids"].add(rid)
                liveaccess_rids.setdefault(code, set()).add(rid)

    for code, rids in console_ranges.items():
        if code not in by_code:
            _, name = normalize_sid(code)
            by_code[code] = {
                "code": code,
                "name": name,
                "rids": set(),
                "last_at": svc_latest.get(code, 0),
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
        la_set = liveaccess_rids.get(code, set())
        ranges_meta = []
        total_hits_5m = 0
        total_hits_15m = 0
        best_score = -9999.0
        for rid in rids:
            iso, cname, flag, dial = detect_country_by_phone(rid)
            snap_h = range_snap_hits.get((code, rid), 0)
            m = _range_live_metrics(code, rid, snap_h, from_liveaccess=(rid in la_set))
            total_hits_5m += m["hits_5m"]
            total_hits_15m += m["hits_15m"]
            if m["score"] > best_score:
                best_score = m["score"]
            ranges_meta.append({
                "rid": rid,
                "label": f"{rid}XXX",
                "hits": m["hits_15m"],
                "hits_5m": m["hits_5m"],
                "score": m["score"],
                "cooldown": m["cooldown"],
                "iso": iso,
                "country_name": cname,
                "flag": flag,
                "dial": dial,
            })
        ranges_meta.sort(key=lambda x: (-x["score"], -x["hits"], len(x["rid"]), x["rid"]))
        hits_15m = max(svc_snap_hits.get(code, 0), total_hits_15m)
        svc_score = total_hits_5m * 4.0 + hits_15m * 1.5 + len(ranges_meta) * 0.6 + (best_score if best_score > 0 else 0.0)
        out.append({
            "code": code,
            "name": entry["name"],
            "price_inr": price_map.get(code, otp_price),
            "hits_5m": total_hits_5m,
            "hits_15m": hits_15m,
            "score": svc_score,
            "last_at": entry["last_at"],
            "range_count": len(ranges_meta),
            "ranges": ranges_meta,
        })

    out.sort(key=lambda s: (-s["score"], -s["hits_15m"], -s["range_count"], -s["last_at"], s["name"]))
    _set_cached("voltx:catalog", out, ttl=15.0)
    return out, otp_price


def get_cached_catalog_snapshot() -> list[dict[str, Any]]:
    """Non-blocking instant snapshot from RAM cache (populated 24/7 by traffic daemon)."""
    return _get_cached("voltx:catalog") or []


async def start_traffic_loop(bot: Any = None) -> None:
    """24/7 background loop refreshing VoltX live traffic & streaming both feed styles."""
    from services import logs

    await asyncio.sleep(2.5)
    last_radar_ts = 0.0
    last_card_post_ts = 0.0
    card_buffer: list[dict[str, Any]] = []

    async def _flush_dual_feed(
        compact_batch: list[dict[str, Any]],
        card_batch: list[dict[str, Any]],
        catalog: list[dict[str, Any]],
        p_map: dict[str, float],
        def_price: float,
    ) -> None:
        for h in compact_batch:
            await logs.post_live_traffic_compact(bot, h, catalog, p_map, def_price)
            await asyncio.sleep(1.2)
        if card_batch:
            await logs.post_live_traffic_hits(bot, card_batch, catalog, p_map, def_price)

    while True:
        try:
            _, key, def_price, p_map = await _cfg()
            if key:
                catalog, default_price = await fetch_live_catalog(force=True)
                now = time.time()
                if bot is not None:
                    if catalog and (last_radar_ts == 0.0 or (now - last_radar_ts) >= 600.0):
                        last_radar_ts = now
                        asyncio.create_task(logs.post_live_traffic_radar(bot, catalog, default_price))

                    compact_batch: list[dict[str, Any]] = []
                    if _pending_traffic_hits:
                        compact_batch = _pending_traffic_hits[:3]
                        del _pending_traffic_hits[:3]
                        card_buffer.extend(compact_batch)
                        if len(card_buffer) > 12:
                            del card_buffer[:-12]

                    card_batch: list[dict[str, Any]] = []
                    if card_buffer and (last_card_post_ts == 0.0 or (now - last_card_post_ts) >= 30.0):
                        last_card_post_ts = now
                        card_batch = card_buffer[-4:]
                        card_buffer.clear()

                    if compact_batch or card_batch:
                        asyncio.create_task(_flush_dual_feed(compact_batch, card_batch, catalog, p_map, def_price))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug("VoltX background refresh skipped: %s", e)
        await asyncio.sleep(_TRAFFIC_REFRESH_SEC)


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
    """Return countries & live ranges for a service, automatically ranked by live traffic velocity."""
    catalog, default_price = await fetch_live_catalog()
    low = (svc_code or "").strip().lower()
    svc_obj = next((s for s in catalog if s["code"] == low), None)
    if svc_obj and svc_obj.get("price_inr") is not None:
        svc_price = float(svc_obj["price_inr"])
    else:
        svc_price = float(await get_service_price_inr(low))
    if not svc_obj:
        return [], svc_price

    by_iso: dict[str, dict[str, Any]] = {}
    for rm in svc_obj["ranges"]:
        iso = rm["iso"]
        c_entry = by_iso.setdefault(iso, {
            "country_id": iso,
            "iso": iso,
            "name": rm["country_name"],
            "flag": rm["flag"],
            "dial": rm["dial"],
            "price_inr": svc_price,
            "hits": 0,
            "hits_5m": 0,
            "score": -9999.0,
            "ranges": [],
        })
        c_entry["hits"] += rm["hits"]
        c_entry["hits_5m"] += rm["hits_5m"]
        if rm["score"] > c_entry["score"]:
            c_entry["score"] = rm["score"]
        c_entry["ranges"].append(rm)

    countries = list(by_iso.values())
    for c in countries:
        c["ranges"].sort(key=lambda r: (-r["score"], -r["hits"], len(r["rid"]), r["rid"]))
        c["range_count"] = len(c["ranges"])
        c["best_rid"] = c["ranges"][0]["rid"]
        if c["hits"] > 0:
            c["score"] = max(c["score"], c["hits_5m"] * 4.0 + c["hits"] * 1.5 + c["range_count"] * 0.4)

    if sort_dir == "a":
        countries.sort(key=lambda c: c["name"].lower())
    else:
        countries.sort(key=lambda c: (-c["score"], -c["hits"], -c["range_count"], c["name"].lower()))
    return countries, svc_price


async def get_recent_otp_ids() -> set[str]:
    try:
        res = await _req("GET", "/success-otp")
        otps = ((res.get("data") or {}).get("otps") or [])
        return {str(x.get("otp_id")) for x in otps if x.get("otp_id")}
    except Exception:
        return set()


async def allocate_number(
    candidates: list[dict[str, Any]] | list[str] | str,
    exclude_rids: Optional[set[str]] = None,
    max_attempts: int = 6,
) -> dict[str, Any]:
    """Allocate a number from /getnum with automatic fallback and dead-range cooldown."""
    raw_list = [candidates] if isinstance(candidates, str) else list(candidates)
    items: list[dict[str, Any]] = []
    for x in raw_list:
        if isinstance(x, dict):
            items.append(x)
        else:
            iso, cname, flag, _ = detect_country_by_phone(str(x))
            items.append({"rid": str(x), "iso": iso, "country_name": cname, "flag": flag})

    # Prefer active non-cooldown ranges not in exclude_rids first
    avail = [it for it in items if not is_in_cooldown(it["rid"])]
    if not avail:
        avail = items
    if exclude_rids:
        unseen = [it for it in avail if it["rid"] not in exclude_rids]
        if unseen:
            avail = unseen

    seen_ids = await get_recent_otp_ids()
    last_err: Optional[Exception] = None
    for it in avail[:max_attempts]:
        rid = str(it["rid"])
        try:
            res = await _req("POST", "/getnum", {"rid": rid})
            d = res.get("data") or {}
            full_num = str(d.get("full_number") or "").strip()
            no_plus = str(d.get("no_plus_number") or full_num.lstrip("+")).strip()
            nat = str(d.get("national_number") or "").strip()
            if not full_num and no_plus:
                full_num = f"+{no_plus}"
            iso, cname, flag, _ = detect_country_by_phone(no_plus or rid)
            return {
                "phone": full_num,
                "no_plus": no_plus,
                "national": nat,
                "country": str(d.get("country") or it.get("country_name") or cname),
                "iso": str(it.get("iso") or iso),
                "flag": str(it.get("flag") or flag),
                "operator": str(d.get("operator") or ""),
                "rid": rid,
                "seen_ids": seen_ids,
                "alloc_ms": int(time.time() * 1000) - 10_000,
            }
        except VoltXError as e:
            last_err = e
            if e.code == "NO_STOCK":
                mark_no_stock(rid)
                continue
            raise
    raise last_err or VoltXError("No numbers available on selected ranges right now.", code="NO_STOCK")


def extract_otp_code(message: str) -> str:
    """Extract clean numeric/dashed verification code from SMS text."""
    clean = re.sub(r"[\x00-\x1f]+", " ", str(message or "")).strip()
    m_dash = re.search(r"\b(\d{3}-\d{3})\b", clean)
    if m_dash:
        return m_dash.group(1)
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
