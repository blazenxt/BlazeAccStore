import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qsl

from aiohttp import web
from aiogram import Bot

import config
import db
from handlers import browse_otp, browse_tg, wallet as wallet_handler
from handlers.onboarding import _captcha_state, check_fsub_missing, create_captcha_challenge
from services import cheap_api, fx, logs as logs_svc, payments, policies, tg_sessions, voltx
from ui import mask_phone, mask_refunded_credentials

logger = logging.getLogger("blaze-store.webapp")

WEB_DIR = Path(__file__).resolve().parent / "web"
_runner: Optional[web.AppRunner] = None
_bot_ref: Optional[Bot] = None
_flag_svg_cache: dict[str, bytes] = {}
_FALLBACK_FLAG_SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 28 20"><rect width="28" height="20" rx="3" fill="#2c2224"/><circle cx="14" cy="10" r="5.5" fill="none" stroke="#9d9192" stroke-width="1.4"/><path d="M8.5 10h11M14 4.5c2 2 2 9 0 11M14 4.5c-2 2-2 9 0 11" fill="none" stroke="#9d9192" stroke-width="1.2"/></svg>'


def verify_telegram_init_data(init_data: str, bot_token: str, max_age_sec: int = 86400) -> Optional[dict[str, Any]]:
    """Validate Telegram Mini App WebApp.initData HMAC-SHA256 signature."""
    raw = (init_data or "").strip()
    if not raw or not bot_token:
        return None
    parsed = dict(parse_qsl(raw, keep_blank_values=True))
    recv_hash = parsed.pop("hash", "")
    if not recv_hash:
        return None

    data_check = "\n".join(f"{k}={parsed[k]}" for k in sorted(parsed.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    calc_hash = hmac.new(secret_key, data_check.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc_hash, recv_hash):
        return None

    try:
        auth_date = int(parsed.get("auth_date") or 0)
    except ValueError:
        return None
    if auth_date <= 0 or (time.time() - auth_date) > max_age_sec:
        return None

    try:
        user_obj = json.loads(parsed.get("user") or "{}")
    except Exception:
        return None
    if not isinstance(user_obj, dict) or not user_obj.get("id"):
        return None
    return user_obj


def _json_ok(data: Any, status: int = 200) -> web.Response:
    return web.json_response({"ok": True, **data} if isinstance(data, dict) else {"ok": True, "data": data}, status=status)


def _json_err(message: str, code: str = "ERROR", status: int = 400, extra: Optional[dict] = None) -> web.Response:
    payload: dict[str, Any] = {"ok": False, "error": message, "code": code}
    if extra:
        payload.update(extra)
    return web.json_response(payload, status=status)


async def _auth_user(request: web.Request, check_gate: bool = True, fresh_gate: bool = False) -> tuple[Optional[dict[str, Any]], Optional[web.Response]]:
    init_data = request.headers.get("X-Telegram-Init-Data") or request.query.get("initData", "")
    tg_user = verify_telegram_init_data(init_data, config.BOT_TOKEN)
    if not tg_user:
        return None, _json_err("Open this store from Telegram (@BLAZE_CHEAP_TG_BOT) to authenticate.", "UNAUTHORIZED", 401)

    uid = int(tg_user["id"])
    uname = str(tg_user.get("username") or "")
    fname = str(tg_user.get("first_name") or "User")
    u = await db.ensure_user(uid, uname, fname)
    if u and u["is_banned"]:
        return None, _json_err("Your account is suspended. Contact support.", "BANNED", 403)

    s = await db.get_all_settings()
    if s.get("maintenance_mode", "0") == "1" and not await db.is_admin(uid):
        return None, _json_err("Store is under maintenance right now. Try again shortly.", "MAINTENANCE", 503)

    if check_gate and s.get("captcha_enabled", "1") == "1" and (not u or not u["captcha_ok"]):
        st = _captcha_state.get(uid) or create_captcha_challenge(uid)
        return None, _json_err(
            "Complete human verification to enter the store.",
            "CAPTCHA_REQUIRED",
            403,
            extra={
                "store_name": s.get("store_name", "SGXCODEX Acc Store"),
                "question": f"{st['a']} + {st['b']} = ?",
                "options": list(st["opts"]),
                "attempts": int(st["attempts"]),
            },
        )

    if check_gate and _bot_ref is not None:
        missing = await check_fsub_missing(_bot_ref, uid, use_cache=not fresh_gate)
        if missing:
            return None, _json_err(
                "Join required channels to unlock the store.",
                "FSUB_REQUIRED",
                403,
                extra={
                    "channels": [
                        {
                            "chat_id": int(ch["chat_id"]),
                            "title": ch["title"],
                            "invite_link": ch["invite_link"],
                            "removed": bool(ch.get("removed")),
                        }
                        for ch in missing
                    ]
                },
            )

    return {
        "uid": uid,
        "username": uname or (u["username"] if u else ""),
        "first_name": fname or (u["first_name"] if u else "User"),
        "photo_url": str(tg_user.get("photo_url") or ""),
        "user": u,
        "settings": s,
    }, None


def _fmt_price_obj(amount_inr: float, curr: str, is_otp: bool = False) -> dict[str, Any]:
    val = float(amount_inr or 0.0)
    disp = fx.fmt_otp_rate(val, curr, short=False) if is_otp else fx.fmt_money(val, curr, compact=True)
    return {
        "inr": round(val, 2),
        "usd": round(val / fx.get_usd_rate(), 4) if val > 0 else 0.0,
        "display": disp,
        "free": val <= 0.0,
    }


def _serialize_otp_row(r: Any, curr: str) -> dict[str, Any]:
    now = int(time.time())
    exp = int(r["expires_at"] or 0)
    rem = max(0, exp - now) if r["status"] == "pending" else 0
    sess = browse_otp._live_sessions.get(int(r["id"]), {})
    p_val = float(r["price_inr"] or 0.0)
    return {
        "id": int(r["id"]),
        "service_code": r["service_code"],
        "service_name": r["service_name"],
        "country_id": r["country_id"],
        "country_name": r["country_name"],
        "range_rid": r["provider_id"] or "",
        "phone": mask_phone(r["phone"]) if r["status"] in ("cancelled", "expired") else r["phone"],
        "code": r["code"] or "",
        "status": r["status"],
        "price": _fmt_price_obj(p_val, curr, is_otp=True),
        "remaining_sec": rem,
        "swaps_left": max(0, browse_otp.MAX_SWAPS_PER_ORDER - int(sess.get("swaps", 0))),
        "operator": sess.get("operator") or "",
        "flag": sess.get("flag") or "",
        "created_at": int(r["created_at"] or 0),
    }


def _serialize_otp_services(catalog: list[dict[str, Any]], curr: str) -> list[dict[str, Any]]:
    pop_codes = {c for c, _, _ in voltx.POPULAR_SERVICES}
    out = []
    for s in catalog:
        p = float(s["price_inr"]) if s.get("price_inr") is not None else 0.0
        top_r = (s.get("ranges") or [{}])[0]
        out.append({
            "code": s["code"],
            "name": s["name"],
            "popular": s["code"] in pop_codes,
            "price": _fmt_price_obj(p, curr, is_otp=True),
            "hits_5m": int(s.get("hits_5m") or 0),
            "hits_15m": int(s.get("hits_15m") or 0),
            "range_count": int(s.get("range_count") or 0),
            "top_route": {
                "iso": top_r.get("iso") or "",
                "flag": top_r.get("flag") or "",
                "dial": top_r.get("dial") or "",
                "rid": top_r.get("rid") or "",
            } if top_r else None,
        })
    return out


async def handle_index(_request: web.Request) -> web.Response:
    idx = WEB_DIR / "index.html"
    if not idx.exists():
        return web.Response(text="Web Store frontend missing", status=404)
    return web.Response(
        text=idx.read_text(encoding="utf-8"),
        content_type="text/html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


async def handle_sgx_logo(_request: web.Request) -> web.Response:
    p = WEB_DIR / "sgx-logo.svg"
    if not p.exists():
        return web.Response(status=404)
    return web.Response(
        body=p.read_bytes(),
        content_type="image/svg+xml",
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


async def handle_flag_svg(request: web.Request) -> web.Response:
    iso = re.sub(r"[^a-z]", "", (request.match_info.get("iso") or "").lower())
    if not iso or iso == "un" or len(iso) != 2:
        return web.Response(body=_FALLBACK_FLAG_SVG, content_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})
    cached = _flag_svg_cache.get(iso)
    if cached:
        return web.Response(body=cached, content_type="image/svg+xml", headers={"Cache-Control": "public, max-age=604800"})
    try:
        client = await voltx._get_client()
        r = await client.get(f"https://flagcdn.com/{iso}.svg", timeout=6.0)
        if r.status_code == 200 and b"<svg" in r.content[:200].lower():
            _flag_svg_cache[iso] = r.content
            return web.Response(body=r.content, content_type="image/svg+xml", headers={"Cache-Control": "public, max-age=604800"})
    except Exception:
        pass
    return web.Response(body=_FALLBACK_FLAG_SVG, content_type="image/svg+xml", headers={"Cache-Control": "public, max-age=3600"})


async def handle_health(_request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "service": "sgxcodex-webapp"})



async def api_captcha_verify(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=False)
    if err:
        return err
    uid = auth["uid"]
    s = auth["settings"]
    store_name = s.get("store_name", "SGXCODEX Acc Store")
    if s.get("captcha_enabled", "1") != "1":
        return _json_ok({"verified": True})
    u = auth.get("user")
    if u and u["captcha_ok"]:
        return _json_ok({"verified": True})

    try:
        body = await request.json()
        ans = int(body.get("answer"))
    except Exception:
        return _json_err("Choose an answer option.", "BAD_INPUT", 400)

    state = _captcha_state.get(uid)
    if not state:
        st = create_captcha_challenge(uid)
        return _json_ok({
            "verified": False,
            "regenerated": True,
            "message": "Session expired, solve the new check.",
            "store_name": store_name,
            "question": f"{st['a']} + {st['b']} = ?",
            "options": list(st["opts"]),
            "attempts": int(st["attempts"]),
        })

    if ans == int(state["ans"]):
        _captcha_state.pop(uid, None)
        conn = await db.get_db()
        await conn.execute("UPDATE users SET captcha_ok = 1 WHERE user_id = ?", (uid,))
        await conn.commit()
        return _json_ok({"verified": True})

    state["attempts"] -= 1
    if state["attempts"] <= 0:
        st = create_captcha_challenge(uid)
        return _json_ok({
            "verified": False,
            "regenerated": True,
            "message": "Incorrect! New security problem generated.",
            "store_name": store_name,
            "question": f"{st['a']} + {st['b']} = ?",
            "options": list(st["opts"]),
            "attempts": int(st["attempts"]),
        })

    return _json_ok({
        "verified": False,
        "regenerated": False,
        "message": f"Wrong answer! {state['attempts']} attempt remaining.",
        "store_name": store_name,
        "question": f"{state['a']} + {state['b']} = ?",
        "options": list(state["opts"]),
        "attempts": int(state["attempts"]),
    })

async def api_fsub_verify(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=False)
    if err:
        return err
    uid = auth["uid"]
    if _bot_ref is None:
        return _json_ok({"verified": True, "channels": []})
    missing = await check_fsub_missing(_bot_ref, uid, use_cache=False)
    if missing:
        return _json_ok({
            "verified": False,
            "channels": [
                {
                    "chat_id": int(c["chat_id"]),
                    "title": c["title"],
                    "invite_link": c["invite_link"],
                    "removed": bool(c.get("removed")),
                }
                for c in missing
            ],
        })
    # Keep bot & web onboarding referral credit synced
    u = auth.get("user")
    if u and u["referred_by"] and not u["ref_credited"] and u["captcha_ok"]:
        try:
            ref_res = await db.credit_referral_if_eligible(uid)
            if ref_res:
                ref_id, reward = ref_res
                ref_curr = await db.get_user_currency(ref_id)
                rew_s = fx.fmt_money(reward, ref_curr, compact=True)
                await _bot_ref.send_message(ref_id, f"New referral verified! <b>+{rew_s}</b> credited to your wallet.", parse_mode="HTML")
        except Exception:
            pass
    return _json_ok({"verified": True, "channels": []})


async def api_bootstrap(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True, fresh_gate=True)
    if err:
        return err
    uid = auth["uid"]
    u = auth["user"]
    s = auth["settings"]
    curr = await db.get_user_currency(uid)
    conn = await db.get_db()

    # Fetch live stats & catalogs concurrently
    async def _get_tg_summary() -> tuple[int, list[dict]]:
        try:
            cs = await cheap_api.fetch_countries("cheap", {"spam": "any", "premium": "any", "origin": "any", "email": "any", "keyword": ""}, "price_asc")
            return sum(int(x.get("stock") or x.get("count") or 0) for x in cs), cs[:12]
        except Exception:
            return 0, []

    async def _get_otp_catalog() -> list[dict]:
        snap = voltx.get_cached_catalog_snapshot()
        if snap:
            return snap
        try:
            cat, _ = await voltx.fetch_live_catalog()
            return cat
        except Exception:
            return []

    (
        orders_cnt,
        refs_cnt,
        otp_done_row,
        active_otp_rows,
        recent_otp_rows,
        (tg_stock_total, tg_top_countries),
        otp_cat,
    ) = await asyncio.gather(
        db.count_user_orders(uid),
        db.count_referrals(uid),
        (await conn.execute("SELECT COUNT(*) AS c FROM otp_orders WHERE user_id = ? AND status = 'completed'", (uid,))).fetchone(),
        (await conn.execute("SELECT * FROM otp_orders WHERE user_id = ? AND status = 'pending' ORDER BY id DESC LIMIT 12", (uid,))).fetchall(),
        (await conn.execute("SELECT * FROM otp_orders WHERE user_id = ? ORDER BY id DESC LIMIT 15", (uid,))).fetchall(),
        _get_tg_summary(),
        _get_otp_catalog(),
    )

    bal_inr = float(u["balance"] or 0.0) if u else 0.0
    dep_inr = float(u["deposited"] or 0.0) if u else 0.0
    spent_inr = float(u["spent"] or 0.0) if u else 0.0
    bot_uname = ""
    if _bot_ref is not None:
        try:
            from ui import get_bot_username
            bot_uname = get_bot_username() or (await _bot_ref.get_me()).username or ""
        except Exception:
            pass

    services_json = _serialize_otp_services(otp_cat, curr)
    def_otp_inr, _ = voltx.get_cached_prices()
    min_otp, max_otp = voltx.price_range_inr(otp_cat, def_otp_inr)

    # Recent console hits (masked) + 30m bucketed sparkline telemetry
    live_hits = []
    try:
        raw_hits = await voltx._req("GET", "/console")
        hits_arr = ((raw_hits.get("data") or {}).get("hits") or [])[:15]
        for h in hits_arr:
            code, name = voltx.normalize_sid(str(h.get("sid") or ""))
            if not code or str(h.get("sid") or "").isdigit():
                continue
            rid = voltx._clean_rid(str(h.get("range") or ""))
            from services.countries import detect_country_by_phone
            iso, cname, flag, dial = detect_country_by_phone(str(h.get("number") or rid))
            p_inr = next((x["price_inr"] for x in otp_cat if x["code"] == code), def_otp_inr)
            live_hits.append({
                "code": code,
                "name": name,
                "rid": rid,
                "iso": iso,
                "country": cname,
                "flag": flag,
                "dial": dial,
                "phone_masked": logs_svc.mask_phone(str(h.get("number") or rid)),
                "otp_masked": logs_svc.mask_otp_code(str(h.get("otp") or h.get("message") or "")),
                "price": _fmt_price_obj(p_inr, curr, is_otp=True),
                "ts": int(h.get("time") or 0),
            })
    except Exception:
        pass

    # Build 19-bucket 30m sparkline + legend from live rolling telemetry & catalog
    now_s = time.time()
    buckets = [0] * 19
    svc_counts: dict[str, int] = {}
    for (sc, _rid), hit_map in list(getattr(voltx, "_rolling_hits", {}).items()):
        for ts in list(hit_map.values()):
            age = now_s - float(ts)
            if 0 <= age <= 1800:
                idx = min(18, max(0, 18 - int((age / 1800.0) * 19)))
                buckets[idx] += 1
                svc_counts[sc] = svc_counts.get(sc, 0) + 1
    if sum(buckets) == 0 and otp_cat:
        for i, x in enumerate(otp_cat[:8]):
            hv = int(x.get("hits_15m") or x.get("range_count") or 1)
            svc_counts[x["code"]] = svc_counts.get(x["code"], 0) + hv
            buckets[min(18, 10 + i)] += hv
    tot_hits_30m = max(sum(svc_counts.values()), sum(buckets))
    svc_name_map = {x["code"]: x["name"] for x in otp_cat}
    legend = [
        {
            "code": c,
            "name": svc_name_map.get(c) or voltx.service_display_name(c, otp_cat),
            "pct": max(1, round((cnt / max(1, tot_hits_30m)) * 100)),
            "hits": cnt,
        }
        for c, cnt in sorted(svc_counts.items(), key=lambda kv: -kv[1])[:6]
    ]

    return _json_ok({
        "store": {
            "name": s.get("store_name", "SGXCODEX Acc Store"),
            "bot_username": bot_uname or "BLAZE_CHEAP_TG_BOT",
            "support_username": s.get("support_username", "Zucms").lstrip("@"),
            "sales_url": s.get("sales_url", "https://t.me/+U3m7OgzFHxszNGRh"),
            "traffic_group_url": "https://t.me/+ZRSESrNOkBVlMmM1",
            "logs_url": "https://t.me/SGTGSTORELOGS",
        },
        "user": {
            "id": uid,
            "username": auth["username"],
            "first_name": auth["first_name"],
            "photo_url": auth["photo_url"],
            "currency": curr,
            "usd_rate": fx.get_usd_rate(),
            "balance": _fmt_price_obj(bal_inr, curr),
            "deposited": _fmt_price_obj(dep_inr, curr),
            "spent": _fmt_price_obj(spent_inr, curr),
            "orders_count": orders_cnt,
            "otp_done": int(otp_done_row["c"]) if otp_done_row else 0,
            "referrals_count": refs_cnt,
            "referral_reward": _fmt_price_obj(float(s.get("referral_reward", "0.01") or 0.01), curr),
            "referral_link": f"https://t.me/{bot_uname or 'BLAZE_CHEAP_TG_BOT'}?start=ref{uid}",
        },
        "stats": {
            "active_otp_count": len(active_otp_rows),
            "live_apps_count": len(services_json),
            "live_routes_count": sum(x["range_count"] for x in services_json),
            "tg_stock_total": tg_stock_total,
            "otp_min_price": _fmt_price_obj(min_otp, curr, is_otp=True),
            "otp_max_price": _fmt_price_obj(max_otp, curr, is_otp=True),
        },
        "active_otps": [_serialize_otp_row(r, curr) for r in active_otp_rows],
        "recent_otps": [_serialize_otp_row(r, curr) for r in recent_otp_rows],
        "otp_services": services_json,
        "live_hits": live_hits,
        "live_chart": {
            "total": tot_hits_30m,
            "buckets": buckets,
            "legend": legend,
        },
        "tg_preview_countries": [
            {
                "code": c["code"],
                "name": c["name"],
                "flag": c["flag"],
                "dial": c["dial"],
                "count": int(c.get("stock") or c.get("count") or 0),
                "min_price": _fmt_price_obj(c["min_price_inr"], curr),
            }
            for c in tg_top_countries
        ],
    })


async def api_currency(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    body = await request.json()
    choice = str(body.get("currency") or "USD").upper()
    saved = await db.set_user_currency(auth["uid"], choice)
    return _json_ok({"currency": saved, "usd_rate": fx.get_usd_rate()})


async def api_otp_catalog(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    curr = await db.get_user_currency(auth["uid"])
    cat, _ = await voltx.fetch_live_catalog()
    return _json_ok({"services": _serialize_otp_services(cat, curr)})


async def api_otp_countries(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    svc = (request.query.get("svc") or "wa").strip().lower()
    sort_dir = (request.query.get("sort") or "t").strip().lower()
    curr = await db.get_user_currency(auth["uid"])
    try:
        (countries, otp_price), (cat, _) = await asyncio.gather(
            voltx.fetch_service_countries(svc, sort_dir=sort_dir),
            voltx.fetch_live_catalog(),
        )
    except Exception as e:
        return _json_err(str(e), "VOLTX_ERROR", 502)

    return _json_ok({
        "service": {"code": svc, "name": voltx.service_display_name(svc, cat)},
        "price": _fmt_price_obj(otp_price, curr, is_otp=True),
        "countries": [
            {
                "iso": c["iso"],
                "country_id": c["country_id"],
                "name": c["name"],
                "flag": c["flag"],
                "dial": c["dial"],
                "hits": int(c["hits"]),
                "range_count": int(c["range_count"]),
                "ranges": [
                    {"rid": r["rid"], "label": r["label"], "hits": int(r["hits"])}
                    for r in c["ranges"][:18]
                ],
            }
            for c in countries
        ],
    })


async def api_otp_buy(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    uid = auth["uid"]
    body = await request.json()
    svc = str(body.get("svc") or "wa").strip().lower()
    iso_arg = str(body.get("iso") or "BEST").strip()
    rid_arg = str(body.get("rid") or "auto").strip()
    try:
        qty = max(1, min(20, int(body.get("qty") or 1)))
    except Exception:
        qty = 1
    curr = await db.get_user_currency(uid)

    try:
        (countries, otp_price), (catalog, _) = await asyncio.gather(
            voltx.fetch_service_countries(svc),
            voltx.fetch_live_catalog(),
        )
    except Exception as e:
        return _json_err(str(e), "VOLTX_ERROR", 502)

    if not countries:
        return _json_err("No live ranges active right now for this app.", "NO_RANGES", 404)

    if iso_arg.upper() == "BEST":
        svc_obj = next((s for s in catalog if s["code"] == svc), None)
        candidates = list((svc_obj or {}).get("ranges") or [])
        if not candidates:
            for co in countries[:5]:
                candidates.extend(co.get("ranges") or [])
        c = countries[0]
    else:
        c = next((x for x in countries if x["country_id"].upper() == iso_arg.upper()), None)
        if not c:
            return _json_err("Selected country range is no longer active.", "NO_COUNTRY", 404)
        candidates = list(c["ranges"]) if rid_arg == "auto" else [{"rid": rid_arg, "iso": c["iso"], "country_name": c["name"], "flag": c["flag"]}]

    total_price = round(otp_price * qty, 4)
    u = await db.get_user(uid)
    bal = float(u["balance"]) if u else 0.0
    if total_price > 0:
        if bal < total_price:
            return _json_err(
                f"Insufficient balance ({fx.fmt_money(bal, curr)}). Need {fx.fmt_money(total_price, curr)}.",
                "LOW_BALANCE",
                402,
            )
        if not await db.adjust_balance(uid, -total_price, "purchase", f"otp_{svc}", f"{iso_arg}:{rid_arg}x{qty}", add_spent=total_price):
            return _json_err("Insufficient balance.", "LOW_BALANCE", 402)

    allocs: list[dict[str, Any]] = []
    last_err: Exception | None = None
    for idx in range(qty):
        try:
            alloc = await voltx.allocate_number(candidates, max_attempts=6)
            allocs.append(alloc)
        except Exception as e:
            last_err = e
            break

    if not allocs:
        if total_price > 0:
            await db.adjust_balance(uid, total_price, "refund", "otp_buy_fail", f"{iso_arg}:{rid_arg}x{qty}", add_spent=-total_price)
        return _json_err(str(last_err or "Allocation failed"), getattr(last_err, "code", None) or "ALLOC_FAILED", 503)

    if total_price > 0 and len(allocs) < qty:
        refund_diff = round(otp_price * (qty - len(allocs)), 4)
        if refund_diff > 0:
            await db.adjust_balance(uid, refund_diff, "refund", "otp_buy_partial", f"{iso_arg}:{rid_arg}", add_spent=-refund_diff)

    now = int(time.time())
    svc_name = voltx.service_display_name(svc, catalog)
    conn = await db.get_db()
    issued_oids: list[int] = []

    for idx, alloc in enumerate(allocs):
        used_rid = alloc["rid"]
        actual_iso = alloc.get("iso") or c["iso"]
        actual_cname = alloc.get("country") or c["name"]
        actual_flag = alloc.get("flag") or c["flag"]
        act_id = f"vx_{now}_{uid}_{used_rid}_{idx}"
        phone = alloc["phone"]

        cur = await conn.execute(
            "INSERT INTO otp_orders(user_id, service_code, service_name, activation_id, country_id, country_name, provider_id, phone, price_inr, status, expires_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
            (uid, svc, svc_name, act_id, actual_iso, actual_cname, used_rid, phone, otp_price, now + 1800, now),
        )
        otp_oid = int(cur.lastrowid)
        issued_oids.append(otp_oid)
        await conn.execute(
            "INSERT INTO orders(user_id, category, country_code, country_name, item_ref, price_inr, status, delivery_data, created_at) VALUES (?, ?, ?, ?, ?, ?, 'waiting_code', ?, ?)",
            (uid, f"OTP · {svc_name}", actual_iso, actual_cname, f"vtx:{act_id}", otp_price, f"Phone: {phone}\nService: {svc_name}\nRange: {used_rid}XXX", now),
        )

        browse_otp._live_sessions[otp_oid] = {
            "seen_ids": alloc["seen_ids"],
            "alloc_ms": alloc["alloc_ms"],
            "no_plus": alloc["no_plus"],
            "national": alloc["national"],
            "iso_mode": iso_arg,
            "used_rids": {used_rid},
            "swaps": 0,
            "last_swap_ts": 0.0,
            "operator": alloc["operator"],
            "flag": actual_flag,
        }
        if _bot_ref is not None:
            task = asyncio.create_task(
                browse_otp._poll_otp_sms(
                    _bot_ref, uid, 0, otp_oid, act_id, uid, otp_price,
                    phone, alloc["no_plus"], alloc["national"], actual_cname, svc, svc_name, curr,
                    alloc["seen_ids"], alloc["alloc_ms"],
                )
            )
            browse_otp._active_otp_tasks[otp_oid] = task
            asyncio.create_task(
                logs_svc.post_buy_log(
                    bot=_bot_ref,
                    order_label=f"otp{otp_oid}",
                    server_label=f"OTP · {svc_name}",
                    country_label=actual_cname,
                    phone_raw=phone,
                    amount_inr=otp_price,
                    buyer_id=uid,
                    svc_code=svc,
                )
            )

    await conn.commit()
    serialized = []
    for oid in issued_oids:
        row = await (await conn.execute("SELECT * FROM otp_orders WHERE id = ?", (oid,))).fetchone()
        if row:
            serialized.append(_serialize_otp_row(row, curr))
    u_after = await db.get_user(uid)
    return _json_ok({
        "order": serialized[0] if serialized else None,
        "orders": serialized,
        "allocated_count": len(serialized),
        "requested_count": qty,
        "balance": _fmt_price_obj(float(u_after["balance"] or 0.0), curr),
    })


async def api_otp_check(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    uid = auth["uid"]
    body = await request.json()
    otp_oid = int(body.get("order_id") or 0)
    conn = await db.get_db()
    row = await (await conn.execute("SELECT * FROM otp_orders WHERE id = ? AND user_id = ?", (otp_oid, uid))).fetchone()
    if not row:
        return _json_err("Order not found.", "NOT_FOUND", 404)
    curr = await db.get_user_currency(uid)
    if row["status"] != "pending":
        return _json_ok({"order": _serialize_otp_row(row, curr)})

    sess = browse_otp._live_sessions.get(otp_oid, {})
    no_plus = sess.get("no_plus") or browse_otp._digits_only(row["phone"])
    national = sess.get("national") or (no_plus[-7:] if len(no_plus) >= 7 else no_plus)
    seen_ids = sess.get("seen_ids") or set()
    alloc_ms = sess.get("alloc_ms") or ((int(row["created_at"]) - 15) * 1000)

    try:
        res = await voltx.check_otp_for_number(no_plus, national, seen_ids=seen_ids, min_time_ms=alloc_ms)
    except Exception:
        res = None

    if res and res.get("code"):
        code = res["code"]
        full_msg = res.get("message") or code
        voltx.record_range_success(row["service_code"], row["provider_id"] or "")
        old_task = browse_otp._active_otp_tasks.pop(otp_oid, None)
        if old_task:
            old_task.cancel()
        await conn.execute("UPDATE otp_orders SET status = 'completed', code = ? WHERE id = ?", (code, otp_oid))
        await conn.execute(
            "UPDATE orders SET status = 'completed', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
            (f"Phone: {row['phone']}\nService: {row['service_name']}\nOTP: {code}\nSMS: {full_msg[:200]}", uid, f"vtx:{row['activation_id']}"),
        )
        await conn.commit()
        if _bot_ref is not None:
            asyncio.create_task(
                logs_svc.post_sale_log(
                    bot=_bot_ref,
                    order_label=f"otp{otp_oid}",
                    server_label=f"OTP · {row['service_name']}",
                    country_label=row["country_name"],
                    phone_raw=row["phone"],
                    amount_inr=float(row["price_inr"]),
                    buyer_id=uid,
                    is_whatsapp=(row["service_code"] == "wa"),
                )
            )
            asyncio.create_task(
                logs_svc.post_live_user_otp_hit(
                    bot=_bot_ref,
                    svc_code=row["service_code"],
                    svc_name=row["service_name"],
                    phone_raw=row["phone"],
                    otp_code=code,
                    rid=row["provider_id"] or "",
                )
            )
        row = await (await conn.execute("SELECT * FROM otp_orders WHERE id = ?", (otp_oid,))).fetchone()
    return _json_ok({"order": _serialize_otp_row(row, curr), "sms_text": res.get("message") if res else ""})


async def api_otp_swap(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    uid = auth["uid"]
    body = await request.json()
    otp_oid = int(body.get("order_id") or 0)
    conn = await db.get_db()
    row = await (await conn.execute("SELECT * FROM otp_orders WHERE id = ? AND user_id = ?", (otp_oid, uid))).fetchone()
    if not row or row["status"] != "pending":
        return _json_err("Order is no longer active.", "NOT_PENDING", 400)

    sess = browse_otp._live_sessions.setdefault(otp_oid, {"swaps": 0, "last_swap_ts": 0.0})
    if time.time() - sess.get("last_swap_ts", 0.0) < 2.0:
        return _json_err("Wait 2 seconds before swapping again.", "RATE_LIMIT", 429)
    if sess.get("swaps", 0) >= browse_otp.MAX_SWAPS_PER_ORDER:
        return _json_err("Max free swaps reached — cancel or wait for SMS.", "MAX_SWAPS", 400)

    try:
        countries, _ = await voltx.fetch_service_countries(row["service_code"])
    except Exception as e:
        return _json_err(str(e), "VOLTX_ERROR", 502)

    used_rids = set(sess.get("used_rids") or set())
    if row["provider_id"]:
        used_rids.add(row["provider_id"])
    all_ranges = [r for co in countries for r in co.get("ranges", [])]
    fresh = [r for r in all_ranges if r["rid"] not in used_rids]
    pool = fresh or all_ranges
    if not pool:
        return _json_err("No alternate ranges active right now.", "NO_RANGES", 404)

    try:
        alloc = await voltx.allocate_number(pool, max_attempts=6)
    except Exception as e:
        return _json_err(str(e), "SWAP_FAILED", 503)

    old_task = browse_otp._active_otp_tasks.pop(otp_oid, None)
    if old_task:
        old_task.cancel()
    voltx.record_range_miss(row["service_code"], row["provider_id"] or "")

    new_phone = alloc["phone"]
    used_rid = alloc["rid"]
    new_cname = alloc.get("country") or row["country_name"]
    new_iso = alloc.get("iso") or row["country_id"]
    new_flag = alloc.get("flag") or sess.get("flag") or ""
    used_rids.add(used_rid)
    swaps_used = int(sess.get("swaps", 0)) + 1

    browse_otp._live_sessions[otp_oid] = {
        "seen_ids": alloc["seen_ids"],
        "alloc_ms": alloc["alloc_ms"],
        "no_plus": alloc["no_plus"],
        "national": alloc["national"],
        "iso_mode": sess.get("iso_mode", "BEST"),
        "used_rids": used_rids,
        "swaps": swaps_used,
        "last_swap_ts": time.time(),
        "operator": alloc["operator"],
        "flag": new_flag,
    }
    await conn.execute(
        "UPDATE otp_orders SET country_id = ?, country_name = ?, provider_id = ?, phone = ? WHERE id = ?",
        (new_iso, new_cname, used_rid, new_phone, otp_oid),
    )
    await conn.execute(
        "UPDATE orders SET country_code = ?, country_name = ?, delivery_data = ? WHERE user_id = ? AND item_ref = ?",
        (new_iso, new_cname, f"Phone: {new_phone}\nService: {row['service_name']}\nRange: {used_rid}XXX", uid, f"vtx:{row['activation_id']}"),
    )
    await conn.commit()

    curr = await db.get_user_currency(uid)
    if _bot_ref is not None:
        browse_otp._active_otp_tasks[otp_oid] = asyncio.create_task(
            browse_otp._poll_otp_sms(
                _bot_ref, uid, 0, otp_oid, row["activation_id"], uid, float(row["price_inr"]),
                new_phone, alloc["no_plus"], alloc["national"], new_cname, row["service_code"],
                row["service_name"], curr, alloc["seen_ids"], alloc["alloc_ms"],
            )
        )
    row = await (await conn.execute("SELECT * FROM otp_orders WHERE id = ?", (otp_oid,))).fetchone()
    return _json_ok({"order": _serialize_otp_row(row, curr)})


async def api_otp_cancel(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    uid = auth["uid"]
    body = await request.json()
    otp_oid = int(body.get("order_id") or 0)
    conn = await db.get_db()
    row = await (await conn.execute("SELECT * FROM otp_orders WHERE id = ? AND user_id = ?", (otp_oid, uid))).fetchone()
    if not row or row["status"] != "pending":
        return _json_err("Cannot cancel this order anymore.", "NOT_PENDING", 400)

    old_task = browse_otp._active_otp_tasks.pop(otp_oid, None)
    if old_task:
        old_task.cancel()
    browse_otp._live_sessions.pop(otp_oid, None)
    voltx.record_range_miss(row["service_code"], row["provider_id"] or "")

    masked_dd = f"Phone: {mask_phone(row['phone'])}\nService: {row['service_name']}\nStatus: Cancelled (Refunded)"
    await conn.execute("UPDATE otp_orders SET status = 'cancelled' WHERE id = ?", (otp_oid,))
    await conn.execute(
        "UPDATE orders SET status = 'refunded', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
        (masked_dd, uid, f"vtx:{row['activation_id']}"),
    )
    await conn.commit()

    price = float(row["price_inr"] or 0.0)
    if price > 0:
        await db.adjust_balance(uid, price, "refund", "otp_cancel", row["activation_id"], add_spent=-price)
    if _bot_ref is not None:
        asyncio.create_task(
            logs_svc.post_refund_log(
                bot=_bot_ref,
                order_label=f"otp{otp_oid}",
                server_label=f"OTP · {row['service_name']}",
                country_label=row["country_name"],
                phone_raw=row["phone"],
                amount_inr=price,
                buyer_id=uid,
                reason="Cancelled by user",
                svc_code=row["service_code"],
            )
        )
    curr = await db.get_user_currency(uid)
    u_after = await db.get_user(uid)
    return _json_ok({
        "cancelled": True,
        "refunded": _fmt_price_obj(price, curr, is_otp=True),
        "balance": _fmt_price_obj(float(u_after["balance"] or 0.0), curr),
    })


async def api_tg_countries(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    uid = auth["uid"]
    tier = (request.query.get("tier") or "cheap").strip().lower()
    if tier not in ("cheap", "good", "manual"):
        tier = "cheap"
    sort_mode = (request.query.get("sort") or "price_asc").strip()
    q = (request.query.get("q") or "").strip().lower()
    curr = await db.get_user_currency(uid)
    empty_f = {"spam": "any", "premium": "any", "origin": "any", "email": "any", "keyword": ""}
    try:
        countries = await (browse_tg._fetch_manual_countries(empty_f) if tier == "manual" else cheap_api.fetch_countries(tier, empty_f, sort_mode))
    except Exception as e:
        return _json_err(str(e), "TG_ERROR", 502)

    if q:
        from services.countries import matches_country_query
        countries = [c for c in countries if matches_country_query(c["code"], q) or q in c["name"].lower()]

    return _json_ok({
        "tier": tier,
        "countries": [
            {
                "code": c["code"],
                "name": c["name"],
                "flag": c["flag"],
                "dial": c["dial"],
                "count": int(c.get("stock") or c.get("count") or 0),
                "min_price": _fmt_price_obj(c["min_price_inr"], curr),
            }
            for c in countries
        ],
    })


async def api_tg_offers(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    uid = auth["uid"]
    tier = (request.query.get("tier") or "cheap").strip().lower()
    cc = (request.query.get("cc") or "BD").strip().upper()
    page = max(1, int(request.query.get("page") or 1))
    curr = await db.get_user_currency(uid)
    empty_f = {"spam": "any", "premium": "any", "origin": "any", "email": "any", "keyword": ""}
    from services.countries import country_info
    iso, cname, flag, dial = country_info(cc)

    if tier == "manual":
        conn = await db.get_db()
        rows = await (await conn.execute(
            "SELECT * FROM manual_accounts WHERE status = 'available' AND UPPER(country_code) = ? ORDER BY price_inr ASC, id ASC LIMIT 30",
            (cc,),
        )).fetchall()
        items = [
            {
                "item_id": f"m_{r['id']}",
                "country_code": cc,
                "country_name": r["country_name"] or cname,
                "flag": r["flag"] or flag,
                "dial": r["dial_code"] or dial,
                "price": _fmt_price_obj(float(r["price_inr"]), curr),
                "origin": r["origin"] or "Vault",
                "spam": "Clean",
                "premium": bool(r["premium"]),
                "twofa": bool(r["twofa"]),
                "email": bool(r["has_email"]) if "has_email" in r.keys() else False,
                "devices": 1,
                "chats": f"{int(r['channels_count'] or 0)}ch · {int(r['groups_count'] or 0)}grp",
            }
            for r in rows
        ]
        return _json_ok({"tier": tier, "cc": cc, "page": 1, "total_pages": 1, "items": items})

    try:
        res = await cheap_api.fetch_country_offers(tier, cc, page, empty_f, per_page=16)
    except Exception as e:
        return _json_err(str(e), "TG_ERROR", 502)

    items = []
    for it in res.get("items") or []:
        items.append({
            "item_id": str(it["item_id"]),
            "country_code": it.get("country_code") or iso,
            "country_name": cname,
            "flag": flag,
            "dial": dial,
            "price": _fmt_price_obj(float(it["price_inr"]), curr),
            "origin": it.get("origin") or "Unknown",
            "spam": "Restricted" if it.get("spam") else "Clean",
            "premium": bool(it.get("premium")),
            "twofa": bool(it.get("twofa")),
            "email": bool(it.get("has_email")),
            "devices": 1,
            "chats": "Tap Specs",
        })
    return _json_ok({
        "tier": tier,
        "cc": cc,
        "page": page,
        "total_pages": int(res.get("total_pages") or 1),
        "total": int(res.get("total_items") or len(items)),
        "items": items,
    })


async def api_tg_detail(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    uid = auth["uid"]
    item_id = (request.query.get("item_id") or "").strip()
    curr = await db.get_user_currency(uid)
    if not item_id:
        return _json_err("Missing item_id.", "BAD_REQUEST", 400)
    if item_id.startswith("m_"):
        conn = await db.get_db()
        r = await (await conn.execute("SELECT * FROM manual_accounts WHERE id = ?", (int(item_id[2:]),))).fetchone()
        if not r:
            return _json_err("Account not found.", "NOT_FOUND", 404)
        return _json_ok({
            "detail": {
                "item_id": item_id,
                "country_code": r["country_code"] or "",
                "country_name": r["country_name"],
                "flag": r["flag"],
                "dial": r["dial_code"],
                "price": _fmt_price_obj(float(r["price_inr"]), curr),
                "origin": r["origin"] or "Vault",
                "spam": "Clean",
                "premium": bool(r["premium"]),
                "twofa": bool(r["twofa"]),
                "email": bool(r["has_email"]) if "has_email" in r.keys() else False,
                "devices": 1,
                "chats": f"{int(r['channels_count'] or 0)} Ch · {int(r['groups_count'] or 0)} Grp · {int(r['admin_count'] or 0)} Adm",
            }
        })
    try:
        it = await cheap_api.fetch_offer_detail(item_id)
        return _json_ok({
            "detail": {
                "item_id": str(it["item_id"]),
                "country_code": it.get("country_code") or "",
                "country_name": it["country_name"],
                "flag": it["flag"],
                "dial": it["dial"],
                "price": _fmt_price_obj(float(it["price_inr"]), curr),
                "origin": it["origin"],
                "spam": "Restricted" if it.get("spam") else "Clean",
                "premium": bool(it.get("premium")),
                "twofa": bool(it.get("twofa")),
                "email": bool(it.get("has_email")),
                "devices": it.get("active_sessions") if it.get("active_sessions") is not None else 1,
                "chats": f"{it.get('channels', 0)} Ch · {it.get('groups', 0)} Grp · {it.get('admin', 0)} Adm",
            }
        })
    except Exception as e:
        return _json_err(str(e), "UNAVAILABLE", 404)


async def api_tg_recheck(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    body = await request.json()
    item_id = str(body.get("item_id") or "").strip()
    if item_id.startswith("m_"):
        conn = await db.get_db()
        r = await (await conn.execute("SELECT status FROM manual_accounts WHERE id = ?", (int(item_id[2:]),))).fetchone()
        ok = bool(r and r["status"] == "available")
        return _json_ok({"available": ok, "reason": "Available in Vault" if ok else "Already sold"})
    try:
        health = await cheap_api.check_offer_health(item_id)
        ok, reason = cheap_api.is_health_in_stock(health)
        if not ok:
            cheap_api.invalidate_offer(item_id, dead=True)
        return _json_ok({"available": ok, "reason": reason or ("Live & Verified" if ok else "Unavailable")})
    except Exception as e:
        return _json_err(str(e), "RECHECK_FAILED", 502)


async def api_tg_buy(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    uid = auth["uid"]
    body = await request.json()
    item_id = str(body.get("item_id") or "").strip()
    tier = str(body.get("tier") or "cheap").strip().lower()
    if not item_id:
        return _json_err("Missing item_id.", "BAD_REQUEST", 400)

    lock = browse_tg._user_buy_lock(uid)
    if lock.locked():
        return _json_err("Purchase already in progress...", "BUSY", 409)

    async with lock:
        u, curr = await asyncio.gather(db.get_user(uid), db.get_user_currency(uid))
        bal = float(u["balance"]) if u else 0.0

        if item_id.startswith("m_"):
            mid = int(item_id[2:])
            conn = await db.get_db()
            r = await (await conn.execute("SELECT * FROM manual_accounts WHERE id = ? AND status = 'available'", (mid,))).fetchone()
            if not r:
                return _json_err("Sorry, this account was just sold!", "SOLD", 404)
            price = float(r["price_inr"])
            if bal < price:
                return _json_err(f"Insufficient balance ({fx.fmt_money(bal, curr)}). Need {fx.fmt_money(price, curr)}.", "LOW_BALANCE", 402)
            if not await db.adjust_balance(uid, -price, "purchase", "tg_manual", item_id, add_spent=price):
                return _json_err("Insufficient balance.", "LOW_BALANCE", 402)
            await conn.execute("UPDATE manual_accounts SET status = 'sold', buyer_id = ? WHERE id = ?", (uid, mid))
            sess_str = tg_sessions.extract_string_session(r["login_data"]) or ""
            phone_m, pw_m = "", "None"
            for ln in (r["login_data"] or "").splitlines():
                if ln.lower().startswith("phone:"):
                    phone_m = ln.split(":", 1)[1].strip()
                elif ln.lower().startswith("2fa"):
                    pw_m = ln.split(":", 1)[1].strip()
            m_meta = json.dumps({"session": sess_str, "phone": phone_m, "password": pw_m}) if sess_str else ""
            cur_o = await conn.execute(
                "INSERT INTO orders(user_id, category, country_code, country_name, item_ref, price_inr, status, delivery_data, meta_json, created_at) VALUES (?, 'Telegram (Server 3)', ?, ?, ?, ?, 'completed', ?, ?, ?)",
                (uid, r["country_code"], r["country_name"], item_id, price, r["login_data"], m_meta, int(time.time())),
            )
            oid = cur_o.lastrowid
            await conn.commit()
            if _bot_ref is not None:
                asyncio.create_task(logs_svc.post_sale_log(_bot_ref, str(oid), "Server 3", f"{r['country_name']} ({r['country_code']}{r['dial_code']})", phone_m or r["login_data"], price, uid))
            u_after = await db.get_user(uid)
            return _json_ok({
                "order": {"id": oid, "country_name": r["country_name"], "phone": phone_m or "See Credentials", "password": pw_m, "delivery_data": r["login_data"], "has_session": bool(sess_str), "price": _fmt_price_obj(price, curr)},
                "balance": _fmt_price_obj(float(u_after["balance"] or 0.0), curr),
            })

        try:
            it = await cheap_api.fetch_offer_detail(item_id, force=True)
        except Exception as e:
            cheap_api.invalidate_offer(item_id, dead=True)
            return _json_err(str(e), "UNAVAILABLE", 404)

        price = float(it["price_inr"])
        if bal < price:
            return _json_err(f"Insufficient balance ({fx.fmt_money(bal, curr)}). Need {fx.fmt_money(price, curr)}.", "LOW_BALANCE", 402)
        if not await db.adjust_balance(uid, -price, "purchase", f"tg_{tier}", item_id, add_spent=price):
            return _json_err("Insufficient balance.", "LOW_BALANCE", 402)

        try:
            bought = await cheap_api.place_order(item_id, uid, max_base_price=it["base_price_inr"])
        except Exception as buy_err:
            await db.adjust_balance(uid, price, "refund", "supplier_fail", item_id, add_spent=-price)
            if cheap_api.is_unavailable_error(buy_err):
                cheap_api.invalidate_offer(item_id, dead=True)
            if _bot_ref is not None:
                asyncio.create_task(logs_svc.post_refund_log(_bot_ref, f"TG-{item_id}", f"Telegram ({tier})", f"{it['country_name']} ({it['country_code']}{it['dial']})", "Account", price, uid, "Supplier unavailable", svc_code="tg"))
            return _json_err(f"{buy_err} ({fx.fmt_money(price, curr)} refunded)", "PURCHASE_FAILED", 502)

        phone = bought.get("phone") or "Pending"
        pw = bought.get("password") or "None"
        sup_oid = bought.get("order_no") or ""
        delivery = f"Phone: {phone}\n2FA Password: {pw}\nSupplier Order: {sup_oid}"
        meta = json.dumps({"supplier_order_id": sup_oid, "phone": phone, "password": pw, "session": bought.get("session") or ""})
        conn = await db.get_db()
        cur_o = await conn.execute(
            "INSERT INTO orders(user_id, category, country_code, country_name, item_ref, price_inr, status, delivery_data, meta_json, created_at) VALUES (?, ?, ?, ?, ?, ?, 'completed', ?, ?, ?)",
            (uid, f"Telegram ({tier})", it["country_code"], it["country_name"], item_id, price, delivery, meta, int(time.time())),
        )
        oid = cur_o.lastrowid
        await conn.commit()
        if _bot_ref is not None:
            tier_lbl = "API · Server 1" if tier == "cheap" else "API · Server 2"
            asyncio.create_task(logs_svc.post_sale_log(_bot_ref, str(oid), tier_lbl, f"{it['country_name']} ({it['country_code']}{it['dial']})", phone, price, uid))
        u_after = await db.get_user(uid)
        return _json_ok({
            "order": {"id": oid, "country_name": it["country_name"], "phone": phone, "password": pw, "delivery_data": delivery, "has_session": bool(sup_oid or bought.get("session")), "price": _fmt_price_obj(price, curr)},
            "balance": _fmt_price_obj(float(u_after["balance"] or 0.0), curr),
        })


async def api_orders(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    uid = auth["uid"]
    tab = (request.query.get("tab") or "ok").strip().lower()
    conn = await db.get_db()
    curr = await db.get_user_currency(uid)
    where_status = (
        "LOWER(COALESCE(status, 'completed')) IN ('refunded', 'cancelled', 'expired', 'failed')"
        if tab == "ref"
        else "LOWER(COALESCE(status, 'completed')) NOT IN ('refunded', 'cancelled', 'expired', 'failed')"
    )
    rows = await (await conn.execute(f"SELECT * FROM orders WHERE user_id = ? AND {where_status} ORDER BY id DESC LIMIT 40", (uid,))).fetchall()
    out = []
    for o in rows:
        is_ref = tab == "ref"
        dd = mask_refunded_credentials(o["delivery_data"] or "") if is_ref else (o["delivery_data"] or "")
        has_sess = False
        if not is_ref and o["meta_json"]:
            try:
                m = json.loads(o["meta_json"])
                has_sess = bool(m.get("supplier_order_id") or m.get("session"))
            except Exception:
                pass
        is_otp = str(o["category"] or "").startswith("OTP")
        out.append({
            "id": int(o["id"]),
            "category": o["category"],
            "country_code": o["country_code"] or "",
            "country_name": o["country_name"] or "",
            "status": o["status"],
            "price": _fmt_price_obj(float(o["price_inr"] or 0.0), curr, is_otp=is_otp),
            "delivery_data": dd,
            "has_session": has_sess,
            "created_at": int(o["created_at"] or 0),
        })
    return _json_ok({"tab": tab, "orders": out})


async def api_order_otp(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    uid = auth["uid"]
    body = await request.json()
    oid = int(body.get("order_id") or 0)
    conn = await db.get_db()
    o = await (await conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?", (oid, uid))).fetchone()
    if not o:
        return _json_err("Order not found.", "NOT_FOUND", 404)
    meta, _, _ = await cheap_api.ensure_order_credentials(conn, o)
    sup_oid = meta.get("supplier_order_id")
    sess_str = meta.get("session")
    if sup_oid:
        res = await cheap_api.get_order_otp(str(sup_oid), wait=12)
        if res.get("code"):
            return _json_ok({"code": res["code"], "message": res.get("message") or ""})
    if sess_str:
        res = await tg_sessions.read_otp_from_session(sess_str, wait_sec=15)
        if res.get("code"):
            return _json_ok({"code": res["code"], "message": res.get("message") or ""})
    return _json_err("No login code received yet. Request the OTP in Telegram and retry in 5–10s.", "NO_CODE", 202)


async def api_wallet_info(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    uid = auth["uid"]
    u = auth["user"]
    s = auth["settings"]
    curr = await db.get_user_currency(uid)
    conn = await db.get_db()
    txs = await (await conn.execute("SELECT * FROM transactions WHERE user_id = ? ORDER BY id DESC LIMIT 20", (uid,))).fetchall()
    deps = await (await conn.execute("SELECT * FROM deposits WHERE user_id = ? ORDER BY id DESC LIMIT 10", (uid,))).fetchall()
    direct_on = s.get("direct_api_payments", "0") == "1"
    return _json_ok({
        "currency": curr,
        "usd_rate": fx.get_usd_rate(),
        "balance": _fmt_price_obj(float(u["balance"] or 0.0), curr),
        "deposited": _fmt_price_obj(float(u["deposited"] or 0.0), curr),
        "spent": _fmt_price_obj(float(u["spent"] or 0.0), curr),
        "methods": {
            "upi": {"enabled": bool(direct_on or s.get("upi_id", "").strip()), "direct_api": direct_on, "min_inr": float(s.get("upi_min", "30") or 30), "max_inr": float(s.get("upi_max", "299") or 299)},
            "crypto": {"enabled": bool(direct_on or s.get("crypto_wallet_address", "").strip() or (s.get("ccpayment_app_id") and s.get("ccpayment_secret"))), "direct_api": direct_on, "min_inr": float(s.get("crypto_min", "10") or 10)},
            "binance": {"enabled": (s.get("binance_enabled", "1") == "1") and (not direct_on) and bool(s.get("binance_pay_id", "").strip()), "min_inr": float(s.get("binance_min", "10") or 10)},
        },
        "transactions": [
            {"id": int(t["id"]), "type": t["type"], "amount": _fmt_price_obj(float(t["amount"] or 0.0), curr), "method": t["method"] or "", "ref": t["ref"] or "", "created_at": int(t["created_at"] or 0)}
            for t in txs
        ],
        "deposits": [
            {"id": int(d["id"]), "method": d["method"], "amount": _fmt_price_obj(float(d["amount_inr"] or 0.0), curr), "utr": d["utr_or_txid"], "status": d["status"], "created_at": int(d["created_at"] or 0)}
            for d in deps
        ],
    })


async def api_wallet_deposit(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    uid = auth["uid"]
    s = auth["settings"]
    body = await request.json()
    method = str(body.get("method") or "upi").strip().lower()
    amt_raw = float(body.get("amount") or 0.0)
    input_curr = str(body.get("currency") or "USD").strip().upper()
    amt_inr = fx.inr_from_user_amount(amt_raw, "INR" if method == "upi" else input_curr)
    if amt_inr <= 0:
        return _json_err("Enter a valid positive deposit amount.", "BAD_AMOUNT", 400)
    direct_on = s.get("direct_api_payments", "0") == "1"
    conn = await db.get_db()

    if method == "upi":
        if direct_on:
            try:
                res = await cheap_api.create_fampay_topup(amt_inr)
                it = res.get("topup") if isinstance(res.get("topup"), dict) else res
                tid = int(it.get("topup_id") or it.get("id"))
                ref = str(it.get("reference") or it.get("purpose_code") or f"API{tid}")
                vpa = str(it.get("vpa") or "")
                intent = str(it.get("upi_intent") or "")
                cur_d = await conn.execute(
                    "INSERT INTO deposits(user_id, method, amount_inr, utr_or_txid, gateway_ref, status, created_at) VALUES (?, 'upi_api', ?, ?, ?, 'pending_review', ?)",
                    (uid, amt_inr, ref, f"cheapapi:{tid}", int(time.time())),
                )
                dep_id = cur_d.lastrowid
                await conn.commit()
                qr_bytes = await cheap_api.fetch_topup_qr_bytes(tid)
                if not qr_bytes and intent:
                    qr_bytes = payments.render_qr_png(intent)
                qr_b64 = f"data:image/png;base64,{base64.b64encode(qr_bytes).decode()}" if qr_bytes else ""
                return _json_ok({"mode": "upi_api", "dep_id": dep_id, "tid": tid, "ref": ref, "vpa": vpa, "upi_intent": intent, "qr_data_url": qr_b64, "amount_inr": amt_inr})
            except Exception as e:
                return _json_err(str(e), "GATEWAY_ERROR", 502)

        upi_id = s.get("upi_id", "").strip()
        upi_name = s.get("upi_name", "SGXCODEX Acc Store").strip()
        if not upi_id:
            return _json_err("UPI gateway not configured.", "NOT_CONFIGURED", 400)
        qr_bytes = payments.build_upi_qr(upi_id, upi_name, amt_inr, f"BLZ{uid}")
        qr_b64 = f"data:image/png;base64,{base64.b64encode(qr_bytes).decode()}" if qr_bytes else ""
        return _json_ok({"mode": "upi_manual", "upi_id": upi_id, "upi_name": upi_name, "amount_inr": amt_inr, "qr_data_url": qr_b64})

    if method == "crypto":
        net = str(body.get("network") or "bep20").lower()
        if direct_on:
            try:
                res = await cheap_api.create_crypto_topup(amt_inr, network=net)
                it = res.get("topup") if isinstance(res.get("topup"), dict) else res
                tid = int(it.get("topup_id") or it.get("id"))
                ref = str(it.get("reference") or f"API{tid}")
                cur_d = await conn.execute(
                    "INSERT INTO deposits(user_id, method, amount_inr, utr_or_txid, gateway_ref, status, created_at) VALUES (?, 'crypto_api', ?, ?, ?, 'pending_review', ?)",
                    (uid, amt_inr, ref, f"cheapapi:{tid}", int(time.time())),
                )
                dep_id = cur_d.lastrowid
                await conn.commit()
                return _json_ok({
                    "mode": "crypto_api",
                    "dep_id": dep_id,
                    "tid": tid,
                    "ref": ref,
                    "address": str(it.get("crypto_address") or ""),
                    "crypto_amount": str(it.get("crypto_amount") or ""),
                    "network": str(it.get("network") or net).upper(),
                    "amount_inr": amt_inr,
                })
            except Exception as e:
                return _json_err(str(e), "GATEWAY_ERROR", 502)
        waddr = s.get("crypto_wallet_address", "").strip()
        if not waddr:
            return _json_err("Crypto wallet not configured.", "NOT_CONFIGURED", 400)
        return _json_ok({"mode": "crypto_manual", "address": waddr, "network": s.get("crypto_network", "USDT (TRC20 / BEP20)"), "amount_inr": amt_inr, "usdt_amount": round(amt_inr / fx.get_usd_rate(), 2)})

    bpay = s.get("binance_pay_id", "").strip()
    if not bpay:
        return _json_err("Binance Pay not configured.", "NOT_CONFIGURED", 400)
    return _json_ok({"mode": "binance_manual", "binance_pay_id": bpay, "amount_inr": amt_inr, "usdt_amount": round(amt_inr / fx.get_usd_rate(), 2)})


async def api_wallet_verify(request: web.Request) -> web.Response:
    auth, err = await _auth_user(request, check_gate=True)
    if err:
        return err
    uid = auth["uid"]
    body = await request.json()
    dep_id = int(body.get("dep_id") or 0)
    tid = int(body.get("tid") or 0)
    utr = str(body.get("utr") or "").strip()
    curr = await db.get_user_currency(uid)
    conn = await db.get_db()

    if dep_id == 0:
        # Manual UTR / TXID submission
        method = str(body.get("method") or "upi").strip().lower()
        amt_inr = float(body.get("amount_inr") or 0.0)
        if len(utr) < 4 or amt_inr <= 0:
            return _json_err("Valid UTR/TXID and amount required.", "BAD_INPUT", 400)
        cur = await conn.execute(
            "INSERT INTO deposits(user_id, method, amount_inr, utr_or_txid, gateway_ref, status, created_at) VALUES (?, ?, ?, ?, '', 'pending_review', ?)",
            (uid, method, amt_inr, utr, int(time.time())),
        )
        new_dep = cur.lastrowid
        await conn.commit()
        if _bot_ref is not None:
            asyncio.create_task(wallet_handler._notify_admins_deposit(_bot_ref, new_dep, uid, method, amt_inr, utr))
        return _json_ok({"credited": False, "pending": True, "dep_id": new_dep, "message": f"Deposit #{new_dep} submitted for verification."})

    d = await (await conn.execute("SELECT * FROM deposits WHERE id = ? AND user_id = ?", (dep_id, uid))).fetchone()
    if not d:
        return _json_err("Deposit not found.", "NOT_FOUND", 404)
    if d["status"] == "approved":
        u_now = await db.get_user(uid)
        return _json_ok({"credited": True, "balance": _fmt_price_obj(float(u_now["balance"] or 0.0), curr), "message": "Already credited!"})

    try:
        if utr:
            await conn.execute("UPDATE deposits SET utr_or_txid = ? WHERE id = ? AND user_id = ?", (utr, dep_id, uid))
            await conn.commit()
            res = await (cheap_api.verify_upi_topup(tid, utr) if d["method"] == "upi_api" else cheap_api.submit_crypto_txid(tid, utr))
        else:
            res = await (cheap_api.check_fampay_topup(tid) if d["method"] == "upi_api" else cheap_api.get_supplier_topup(tid))
        it = res.get("topup") if isinstance(res.get("topup"), dict) else res
        st = str(it.get("status") or "").lower()
        if st == "paid":
            approved = await db.approve_deposit_if_pending(dep_id)
            if approved:
                amt = float(approved["amount_inr"])
                await db.adjust_balance(uid, amt, "deposit", approved["method"], approved["utr_or_txid"], add_deposited=amt)
                if _bot_ref is not None:
                    asyncio.create_task(wallet_handler._notify_admins_deposit(_bot_ref, dep_id, uid, f"{approved['method']} (AUTO-PAID)", amt, approved["utr_or_txid"], auto_paid=True))
            u_now = await db.get_user(uid)
            return _json_ok({"credited": True, "balance": _fmt_price_obj(float(u_now["balance"] or 0.0), curr), "message": "Payment verified & credited!"})
        return _json_ok({"credited": False, "status": st.upper() or "PENDING", "message": str(it.get("note") or f"Status: {st.upper() or 'PENDING'} — pay first then tap Verify.")})
    except Exception as e:
        return _json_err(str(e), "VERIFY_ERROR", 502)


async def api_policies(request: web.Request) -> web.Response:
    auth, _ = await _auth_user(request, check_gate=False)
    if auth:
        s = auth["settings"]
        curr = await db.get_user_currency(auth["uid"])
    else:
        s = await db.get_all_settings()
        curr = "USD"
    thr = f"{fx.fmt_money(14.0, 'USD')} (~₹14)" if curr == "USD" else "₹14"
    return _json_ok({
        "store_name": s.get("store_name", "SGXCODEX Acc Store"),
        "tos": [
            "Automated digital Telegram sessions and virtual OTP numbers for legitimate use only.",
            "Single-session delivery: secure the account & update 2FA after login.",
            f"Wallet deposits are non-withdrawable store credits (live USD/INR auto-sync).",
        ],
        "privacy": [
            "Only Telegram UID, public @username, currency preference, wallet ledger, and order records are stored.",
            "Cancelled/expired/refunded numbers are masked automatically (e.g. +223•••178).",
        ],
        "refund": [
            "OTP numbers cancelled before SMS or expired after 30 mins auto-refund 100% (or no deduction on FREE OTPs).",
            "Delivered OTP codes or account credentials are final sale.",
            f"Budget TG accounts under {thr} carry no warranty/replacement.",
        ],
    })


@web.middleware
async def _json_error_middleware(request: web.Request, handler):
    try:
        return await handler(request)
    except web.HTTPException:
        raise
    except Exception as e:
        logger.exception("Unhandled webapp error on %s", request.path)
        if request.path.startswith("/api/"):
            return _json_err(str(e) or "Internal server error", "SERVER_ERROR", 500)
        return web.Response(text=f"Server error: {e}", status=500)


async def start_web_server(bot: Bot) -> None:
    global _runner, _bot_ref
    _bot_ref = bot
    app = web.Application(middlewares=[_json_error_middleware])
    app.router.add_get("/", handle_index)
    app.router.add_get("/app", handle_index)
    app.router.add_get("/sgx-logo.svg", handle_sgx_logo)
    app.router.add_get("/flag/{iso}.svg", handle_flag_svg)
    app.router.add_get("/healthz", handle_health)
    app.router.add_get("/api/bootstrap", api_bootstrap)
    app.router.add_post("/api/captcha/verify", api_captcha_verify)
    app.router.add_post("/api/fsub/verify", api_fsub_verify)
    app.router.add_post("/api/currency", api_currency)
    app.router.add_get("/api/otp/catalog", api_otp_catalog)
    app.router.add_get("/api/otp/countries", api_otp_countries)
    app.router.add_post("/api/otp/buy", api_otp_buy)
    app.router.add_post("/api/otp/check", api_otp_check)
    app.router.add_post("/api/otp/swap", api_otp_swap)
    app.router.add_post("/api/otp/cancel", api_otp_cancel)
    app.router.add_get("/api/tg/countries", api_tg_countries)
    app.router.add_get("/api/tg/offers", api_tg_offers)
    app.router.add_get("/api/tg/detail", api_tg_detail)
    app.router.add_post("/api/tg/recheck", api_tg_recheck)
    app.router.add_post("/api/tg/buy", api_tg_buy)
    app.router.add_get("/api/orders", api_orders)
    app.router.add_post("/api/orders/otp", api_order_otp)
    app.router.add_get("/api/wallet/info", api_wallet_info)
    app.router.add_post("/api/wallet/deposit", api_wallet_deposit)
    app.router.add_post("/api/wallet/verify", api_wallet_verify)
    app.router.add_get("/api/policies", api_policies)

    _runner = web.AppRunner(app, access_log=None)
    await _runner.setup()
    site = web.TCPSite(_runner, "127.0.0.1", config.WEBAPP_PORT)
    await site.start()
    logger.info("SGXCODEX Mini App server listening on http://127.0.0.1:%d", config.WEBAPP_PORT)


async def stop_web_server() -> None:
    global _runner
    if _runner is not None:
        await _runner.cleanup()
        _runner = None
