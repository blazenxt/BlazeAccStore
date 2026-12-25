import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from typing import Any, Optional
from urllib.parse import parse_qsl

from aiohttp import web
from aiogram import Bot
from aiogram.enums import ParseMode

import config
import db
from handlers.wallet import _notify_admins_deposit
from services import cheap_api, fx, payments, tg_sessions
from services.countries import country_info
from services.logs import post_sale_log
from services.premium_emojis import PACK_ICONS
from ui import DIVIDER, btn, card_head, esc, kb, mbold, pe, spec

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("blaze-web")

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
WEB_HOST = os.getenv("WEB_HOST", "0.0.0.0").strip() or "0.0.0.0"
WEB_PORT = int(os.getenv("WEB_PORT", "8090") or "8090")

_SESSION_TTL = 86400 * 14
_buy_locks: dict[int, asyncio.Lock] = {}

ALLOWED_SETTINGS_KEYS = {
    "store_name",
    "store_subtitle",
    "support_username",
    "founder_username",
    "sales_url",
    "logs_chat_id",
    "cheap_api_key",
    "cheap_api_base",
    "cheap_markup_pct",
    "cheap_markup_inr",
    "upi_id",
    "upi_name",
    "upi_min",
    "upi_max",
    "crypto_min",
    "crypto_wallet_address",
    "crypto_network",
    "ccpayment_app_id",
    "ccpayment_secret",
    "usd_to_inr",
    "auto_sync_usd",
    "direct_api_payments",
    "binance_pay_id",
    "binance_min",
    "referral_reward",
    "fsub_enabled",
    "captcha_enabled",
}
SECRET_KEYS = {"cheap_api_key", "ccpayment_secret"}


def _buy_lock(uid: int) -> asyncio.Lock:
    if uid not in _buy_locks:
        _buy_locks[uid] = asyncio.Lock()
    return _buy_locks[uid]


def _signing_secret() -> bytes:
    return hashlib.sha256(f"blz-web:{config.BOT_TOKEN}".encode("utf-8")).digest()


def _sign_session(uid: int) -> str:
    exp = int(time.time()) + _SESSION_TTL
    payload = f"{uid}:{exp}"
    sig = hmac.new(_signing_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"


def _verify_session(token: str) -> Optional[int]:
    if not token or ":" not in token:
        return None
    parts = token.strip().split(":")
    if len(parts) != 3:
        return None
    uid_s, exp_s, sig = parts
    if not (uid_s.isdigit() and exp_s.isdigit()):
        return None
    if int(exp_s) < int(time.time()):
        return None
    expected = hmac.new(_signing_secret(), f"{uid_s}:{exp_s}".encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return None
    return int(uid_s)


def _verify_telegram_init_data(init_data: str) -> Optional[dict[str, Any]]:
    if not init_data or not config.BOT_TOKEN:
        return None
    parsed = dict(parse_qsl(init_data, keep_blank_values=True))
    recv_hash = parsed.pop("hash", "")
    if not recv_hash:
        return None
    auth_date = int(parsed.get("auth_date") or 0)
    if not auth_date or (int(time.time()) - auth_date) > 86400:
        return None
    data_check = "\n".join(f"{k}={parsed[k]}" for k in sorted(parsed.keys()))
    secret_key = hmac.new(b"WebAppData", config.BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
    calc_hash = hmac.new(secret_key, data_check.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc_hash, recv_hash):
        return None
    try:
        user_obj = json.loads(parsed.get("user") or "{}")
    except Exception:
        return None
    if not user_obj.get("id"):
        return None
    return user_obj


async def _current_user_id(request: web.Request) -> Optional[int]:
    auth = request.headers.get("Authorization", "")
    tok = auth[7:].strip() if auth.startswith("Bearer ") else ""
    if not tok:
        tok = request.headers.get("X-Session-Token", "").strip()
    if not tok:
        tok = request.cookies.get("blz_sess", "").strip()
    if not tok:
        tok = request.query.get("token", "").strip()
    uid = _verify_session(tok)
    if not uid:
        return None
    u = await db.get_user(uid)
    if not u or u["is_banned"]:
        return None
    return uid


async def _require_user(request: web.Request) -> int:
    uid = await _current_user_id(request)
    if not uid:
        raise web.HTTPUnauthorized(text=json.dumps({"error": "Authentication required"}), content_type="application/json")
    return uid


async def _require_admin(request: web.Request) -> int:
    uid = await _require_user(request)
    if not await db.is_admin(uid):
        raise web.HTTPForbidden(text=json.dumps({"error": "Admin access required"}), content_type="application/json")
    return uid


async def _require_owner(request: web.Request) -> int:
    uid = await _require_user(request)
    if not await db.is_owner(uid):
        raise web.HTTPForbidden(text=json.dumps({"error": "Owner access required"}), content_type="application/json")
    return uid


async def _json_body(request: web.Request) -> dict[str, Any]:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _set_auth_cookie(resp: web.Response, token: str) -> None:
    resp.set_cookie(
        "blz_sess",
        token,
        max_age=_SESSION_TTL,
        httponly=True,
        samesite="Lax",
        path="/",
    )


def _money_pair(inr_val: float) -> dict[str, Any]:
    usd_rate = fx.get_usd_rate()
    inr = round(float(inr_val), 2)
    usd = round(fx.inr_to_usd(inr), 2)
    return {
        "inr": inr,
        "usd": usd,
        "inr_display": fx.fmt_money(inr, "INR", compact=True),
        "usd_display": fx.fmt_money(inr, "USD", compact=True),
    }


def _filters_from_query(q) -> dict[str, str]:
    return {
        "spam": str(q.get("spam", "any") or "any"),
        "premium": str(q.get("premium", "any") or "any"),
        "origin": str(q.get("origin", "any") or "any"),
        "email": str(q.get("email", "any") or "any"),
        "keyword": str(q.get("q", "") or "").strip(),
    }


async def _fetch_manual_countries(filters: dict[str, str]) -> list[dict]:
    conn = await db.get_db()
    sql = "SELECT * FROM manual_accounts WHERE status = 'available'"
    params: list = []
    if filters.get("spam") == "no":
        sql += " AND spam = 0"
    elif filters.get("spam") == "yes":
        sql += " AND spam = 1"
    if filters.get("premium") == "yes":
        sql += " AND premium = 1"
    elif filters.get("premium") == "no":
        sql += " AND premium = 0"
    if filters.get("email") == "yes":
        sql += " AND has_email = 1"
    elif filters.get("email") == "no":
        sql += " AND has_email = 0"
    if filters.get("keyword"):
        sql += " AND (LOWER(country_name) LIKE ? OR LOWER(title) LIKE ? OR LOWER(origin) LIKE ?)"
        kw = f"%{filters['keyword'].lower()}%"
        params.extend([kw, kw, kw])
    cur = await conn.execute(sql, params)
    by_cc: dict[str, dict] = {}
    for r in await cur.fetchall():
        cc = r["country_code"].upper()
        p = float(r["price_inr"])
        if cc not in by_cc:
            iso, name, flag, dial = country_info(cc)
            by_cc[cc] = {
                "code": iso,
                "name": r["country_name"] or name,
                "flag": r["flag"] or flag,
                "dial": r["dial_code"] or dial,
                "stock": 0,
                "min_price_inr": p,
            }
        by_cc[cc]["stock"] += 1
        if p < by_cc[cc]["min_price_inr"]:
            by_cc[cc]["min_price_inr"] = p
    return list(by_cc.values())


# ── Static Pages ──────────────────────────────────────────────────────────────

async def handle_index(request: web.Request) -> web.FileResponse:
    return web.FileResponse(os.path.join(WEB_DIR, "index.html"), headers={"Cache-Control": "no-cache"})


# ── Auth & Meta ───────────────────────────────────────────────────────────────

async def api_meta(request: web.Request) -> web.Response:
    uid = await _current_user_id(request)
    s, bot_uname = await asyncio.gather(
        db.get_all_settings(),
        asyncio.sleep(0, result=request.app["bot_username"]),
    )
    user_payload = None
    if uid:
        u, orders_cnt, refs_cnt, is_adm, is_own, curr = await asyncio.gather(
            db.get_user(uid),
            db.count_user_orders(uid),
            db.count_referrals(uid),
            db.is_admin(uid),
            db.is_owner(uid),
            db.get_user_currency(uid),
        )
        if u:
            user_payload = {
                "user_id": uid,
                "username": u["username"] or "",
                "first_name": u["first_name"] or "User",
                "currency": curr,
                "balance": _money_pair(float(u["balance"])),
                "deposited": _money_pair(float(u["deposited"])),
                "spent": _money_pair(float(u["spent"])),
                "orders_count": orders_cnt,
                "referrals_count": refs_cnt,
                "is_admin": is_adm,
                "is_owner": is_own,
                "is_root_owner": db.is_root_owner(uid),
            }

    return web.json_response({
        "ok": True,
        "store_name": s.get("store_name", "BLAZE"),
        "store_subtitle": s.get("store_subtitle", "PREMIUM TELEGRAM ACCOUNT STORE"),
        "bot_username": bot_uname,
        "support_username": s.get("support_username", "Zucms").lstrip("@"),
        "sales_url": s.get("sales_url", "https://t.me/+U3m7OgzFHxszNGRh"),
        "usd_rate": fx.get_usd_rate(),
        "direct_api_payments": s.get("direct_api_payments", "0") == "1",
        "referral_reward": _money_pair(float(s.get("referral_reward", "0.01") or 0.01)),
        "user": user_payload,
    })


async def api_auth_webapp(request: web.Request) -> web.Response:
    body = await _json_body(request)
    tg_user = _verify_telegram_init_data(str(body.get("init_data") or ""))
    if not tg_user:
        return web.json_response({"error": "Invalid Telegram Mini App session"}, status=401)
    uid = int(tg_user["id"])
    u = await db.ensure_user(uid, tg_user.get("username"), tg_user.get("first_name"))
    if u and u["is_banned"]:
        return web.json_response({"error": "Account suspended"}, status=403)
    token = _sign_session(uid)
    resp = web.json_response({"ok": True, "token": token, "user_id": uid})
    _set_auth_cookie(resp, token)
    return resp


async def api_auth_request(request: web.Request) -> web.Response:
    body = await _json_body(request)
    raw = str(body.get("identifier") or "").strip()
    uid = await db.resolve_user_identifier(raw)
    if not uid:
        return web.json_response(
            {"error": "User not found. Start the bot in Telegram first or enter a valid @username / numeric User ID."},
            status=404,
        )
    u = await db.get_user(uid)
    if not u:
        return web.json_response(
            {"error": f"Please send /start to @{request.app['bot_username']} in Telegram first, then try again."},
            status=404,
        )
    if u["is_banned"]:
        return web.json_response({"error": "Account suspended"}, status=403)

    req_id = secrets.token_hex(8)
    code = f"{secrets.randbelow(900000) + 100000}"
    await db.create_web_auth_request(req_id, uid, code, ttl_sec=300)

    bot: Bot = request.app["bot"]
    try:
        msg = (
            f"{card_head('lock', '🔐', 'WEB STORE LOGIN')}\n{DIVIDER}\n"
            f"<blockquote>"
            f"{spec('Code', f'<code>{code}</code>')}\n"
            f"{spec('Expires', '5 minutes')}"
            f"</blockquote>\n"
            f"Tap <b>Approve Web Login</b> below to sign in instantly, or enter the code in your browser."
        )
        markup = kb([[
            btn("Approve Web Login", cb=f"weblogin:ok:{req_id}", style="success", icon=PACK_ICONS["check"]),
            btn("Deny", cb=f"weblogin:no:{req_id}", style="danger", icon=PACK_ICONS["cross"]),
        ]])
        await bot.send_message(uid, msg, parse_mode=ParseMode.HTML, reply_markup=markup)
    except Exception as e:
        return web.json_response(
            {"error": f"Could not DM you on Telegram ({e}). Open @{request.app['bot_username']} and press /start first."},
            status=400,
        )

    return web.json_response({"ok": True, "req_id": req_id})


async def api_auth_poll(request: web.Request) -> web.Response:
    req_id = str(request.query.get("req_id") or "").strip()
    if not req_id:
        return web.json_response({"status": "invalid"}, status=400)
    row = await db.get_web_auth_request(req_id)
    if not row or int(row["expires_at"]) < int(time.time()):
        return web.json_response({"status": "expired"})
    if row["status"] == "denied":
        return web.json_response({"status": "denied"})
    if row["status"] == "approved":
        uid = await db.consume_web_auth_request(req_id)
        if not uid:
            return web.json_response({"status": "expired"})
        token = _sign_session(uid)
        resp = web.json_response({"status": "approved", "token": token})
        _set_auth_cookie(resp, token)
        return resp
    return web.json_response({"status": row["status"]})


async def api_auth_verify(request: web.Request) -> web.Response:
    body = await _json_body(request)
    req_id = str(body.get("req_id") or "").strip()
    code = str(body.get("code") or "").strip()
    uid = await db.consume_web_auth_request(req_id, code=code)
    if not uid:
        return web.json_response({"error": "Invalid or expired code"}, status=401)
    token = _sign_session(uid)
    resp = web.json_response({"ok": True, "token": token})
    _set_auth_cookie(resp, token)
    return resp


async def api_auth_logout(request: web.Request) -> web.Response:
    resp = web.json_response({"ok": True})
    resp.del_cookie("blz_sess", path="/")
    return resp


async def api_currency(request: web.Request) -> web.Response:
    uid = await _require_user(request)
    body = await _json_body(request)
    saved = await db.set_user_currency(uid, str(body.get("currency") or "INR"))
    return web.json_response({"ok": True, "currency": saved})


# ── Catalog & Buying ──────────────────────────────────────────────────────────

async def api_countries(request: web.Request) -> web.Response:
    q = request.query
    tier = str(q.get("tier") or "cheap")
    if tier not in ("cheap", "good", "manual"):
        tier = "cheap"
    sort_mode = str(q.get("sort") or "price_asc")
    filters = _filters_from_query(q)
    if tier == "manual":
        countries = await _fetch_manual_countries(filters)
        if sort_mode == "az":
            countries.sort(key=lambda c: c["name"])
        elif sort_mode == "price_desc":
            countries.sort(key=lambda c: -c["min_price_inr"])
        else:
            countries.sort(key=lambda c: (c["min_price_inr"], c["name"]))
    else:
        countries = await cheap_api.fetch_countries(tier, filters, sort_mode)

    total_stock = sum(int(c.get("stock") or 0) for c in countries)
    out = [
        {
            "code": c["code"],
            "name": c["name"],
            "flag": c["flag"],
            "dial": c["dial"],
            "stock": int(c["stock"]),
            "min_price": _money_pair(float(c["min_price_inr"])),
        }
        for c in countries
    ]
    return web.json_response({
        "ok": True,
        "tier": tier,
        "total_stock": total_stock,
        "total_regions": len(out),
        "countries": out,
    })


async def api_offers(request: web.Request) -> web.Response:
    q = request.query
    tier = str(q.get("tier") or "cheap")
    if tier not in ("cheap", "good", "manual"):
        tier = "cheap"
    cc = str(q.get("cc") or "IN").upper()
    page = max(1, int(q.get("page") or 1))
    per_page = min(32, max(8, int(q.get("per_page") or 16)))
    filters = _filters_from_query(q)
    iso, cname, flag, dial = country_info(cc)

    if tier == "manual":
        conn = await db.get_db()
        sql = "SELECT * FROM manual_accounts WHERE status = 'available' AND UPPER(country_code) = ?"
        params: list[Any] = [iso]
        if filters.get("spam") == "no":
            sql += " AND spam = 0"
        elif filters.get("spam") == "yes":
            sql += " AND spam = 1"
        if filters.get("premium") == "yes":
            sql += " AND premium = 1"
        elif filters.get("premium") == "no":
            sql += " AND premium = 0"
        sql += " ORDER BY price_inr ASC, id ASC"
        rows = await (await conn.execute(sql, params)).fetchall()
        total_items = len(rows)
        total_pages = max(1, (total_items + per_page - 1) // per_page)
        slice_r = rows[(page - 1) * per_page: page * per_page]
        items = [
            {
                "item_id": f"m_{r['id']}",
                "country_code": iso,
                "price": _money_pair(float(r["price_inr"])),
                "origin": r["origin"] or "Manual",
                "spam": bool(r["spam"]),
                "premium": bool(r["premium"]),
                "twofa": bool(r["twofa"]),
                "has_email": bool(r["has_email"]),
            }
            for r in slice_r
        ]
        total_acc = total_items
    else:
        async def _stock():
            try:
                cs = await cheap_api.fetch_countries(tier, filters, "price_asc")
                m = next((c for c in cs if c["code"] == iso), None)
                return int(m.get("stock") or 0) if m else 0
            except Exception:
                return 0

        res, c_stock = await asyncio.gather(
            cheap_api.fetch_country_offers(tier, iso, page, filters, per_page=per_page),
            _stock(),
        )
        total_items = res["total_items"]
        total_pages = res["total_pages"]
        total_acc = max(total_items, c_stock)
        items = [
            {
                "item_id": it["item_id"],
                "country_code": it["country_code"],
                "price": _money_pair(float(it["price_inr"])),
                "origin": it["origin"],
                "spam": bool(it.get("spam")),
                "premium": bool(it.get("premium")),
                "twofa": bool(it.get("twofa")),
                "has_email": bool(it.get("has_email")),
            }
            for it in res["items"]
        ]

    return web.json_response({
        "ok": True,
        "country": {"code": iso, "name": cname, "flag": flag, "dial": dial},
        "tier": tier,
        "page": page,
        "total_pages": total_pages,
        "available": total_items,
        "total_acc": total_acc,
        "items": items,
    })


async def api_offer_detail(request: web.Request) -> web.Response:
    item_id = request.match_info["item_id"]
    force = request.query.get("force") == "1"
    if item_id.startswith("m_"):
        mid = int(item_id[2:])
        conn = await db.get_db()
        r = await (await conn.execute("SELECT * FROM manual_accounts WHERE id = ? AND status = 'available'", (mid,))).fetchone()
        if not r:
            return web.json_response({"error": "Account sold or unavailable"}, status=404)
        iso, cname, flag, dial = country_info(r["country_code"])
        return web.json_response({
            "ok": True,
            "item": {
                "item_id": item_id,
                "country_code": iso,
                "country_name": r["country_name"] or cname,
                "flag": r["flag"] or flag,
                "dial": r["dial_code"] or dial,
                "price": _money_pair(float(r["price_inr"])),
                "origin": r["origin"] or "Manual",
                "listed_at": str(r["created_at"]),
                "last_seen": str(r["last_seen"] or "Recent"),
                "days_offline": 0,
                "premium": bool(r["premium"]),
                "premium_until_date": "",
                "channels": int(r["channels_count"] or 0),
                "groups": int(r["groups_count"] or 0),
                "admin": int(r["admin_count"] or 0),
                "spam_str": "Yes" if r["spam"] else "Clean",
                "twofa": bool(r["twofa"]),
                "has_email": bool(r["has_email"]),
                "active_sessions": None,
            },
        })

    try:
        it = await cheap_api.fetch_offer_detail(item_id, force=force)
    except Exception as e:
        return web.json_response({"error": str(e)}, status=404)

    spam_st = (it.get("spam_state") or "").lower()
    if spam_st in ("clean", "free"):
        spam_str = "Clean"
    elif spam_st == "temporary":
        spam_str = "Temporary"
    elif spam_st in ("blocked", "has"):
        spam_str = "Blocked"
    else:
        spam_str = "Blocked" if it["spam"] else "Clean"

    return web.json_response({
        "ok": True,
        "item": {
            "item_id": it["item_id"],
            "country_code": it["country_code"],
            "country_name": it["country_name"],
            "flag": it["flag"],
            "dial": it["dial"],
            "price": _money_pair(float(it["price_inr"])),
            "origin": it["origin"],
            "listed_at": it["listed_at"],
            "last_seen": it["last_seen"],
            "days_offline": it["days_offline"],
            "premium": it["premium"],
            "premium_until_date": it.get("premium_until_date", ""),
            "channels": it["channels"],
            "groups": it["groups"],
            "admin": it["admin"],
            "spam_str": spam_str,
            "twofa": it["twofa"],
            "has_email": it["has_email"],
            "active_sessions": it.get("active_sessions"),
        },
    })


async def api_buy(request: web.Request) -> web.Response:
    uid = await _require_user(request)
    body = await _json_body(request)
    item_id = str(body.get("item_id") or "").strip()
    tier = str(body.get("tier") or "cheap")
    if not item_id:
        return web.json_response({"error": "Missing item_id"}, status=400)

    bot: Bot = request.app["bot"]
    lock = _buy_lock(uid)
    if lock.locked():
        return web.json_response({"error": "Another purchase is already in progress"}, status=429)

    async with lock:
        u = await db.get_user(uid)
        bal = float(u["balance"]) if u else 0.0

        if item_id.startswith("m_"):
            mid = int(item_id[2:])
            conn = await db.get_db()
            r = await (await conn.execute("SELECT * FROM manual_accounts WHERE id = ? AND status = 'available'", (mid,))).fetchone()
            if not r:
                return web.json_response({"error": "Account was just sold!"}, status=409)
            price = float(r["price_inr"])
            if bal < price or not await db.adjust_balance(uid, -price, "purchase", "tg_manual", item_id, add_spent=price):
                return web.json_response({"error": "Insufficient wallet balance"}, status=402)
            await conn.execute("UPDATE manual_accounts SET status = 'sold', buyer_id = ? WHERE id = ?", (uid, mid))
            sess_str = tg_sessions.extract_string_session(r["login_data"]) or ""
            phone_m, pw_m = "", "None"
            for ln in (r["login_data"] or "").splitlines():
                if ln.lower().startswith("phone:"):
                    phone_m = ln.split(":", 1)[1].strip()
                elif ln.lower().startswith("2fa"):
                    pw_m = ln.split(":", 1)[1].strip()
            m_meta = json.dumps({"session": sess_str, "phone": phone_m, "password": pw_m}) if sess_str else "{}"
            cur_o = await conn.execute(
                "INSERT INTO orders(user_id, category, country_code, country_name, item_ref, price_inr, status, delivery_data, meta_json, created_at) VALUES (?, 'Telegram (Server 3)', ?, ?, ?, ?, 'completed', ?, ?, ?)",
                (uid, r["country_code"], r["country_name"], item_id, price, r["login_data"], m_meta, int(time.time())),
            )
            oid = cur_o.lastrowid
            await conn.commit()
            asyncio.create_task(post_sale_log(
                bot=bot, order_label=str(oid), server_label="Server 3",
                country_label=f"{r['country_name']} ({r['country_code']}{r['dial_code']})",
                phone_raw=phone_m or r["login_data"], amount_inr=price, buyer_id=uid,
            ))
            return web.json_response({
                "ok": True,
                "order": {
                    "id": oid,
                    "country": f"{r['flag']} {r['country_name']}",
                    "phone": phone_m or r["login_data"],
                    "password": pw_m,
                    "price": _money_pair(price),
                    "has_session": bool(sess_str),
                },
            })

        try:
            it = await cheap_api.fetch_offer_detail(item_id, force=True)
        except Exception as e:
            cheap_api.invalidate_offer(item_id)
            return web.json_response({"error": f"Unavailable: {e}"}, status=409)

        price = float(it["price_inr"])
        if bal < price:
            return web.json_response({"error": "Insufficient wallet balance"}, status=402)
        if not await db.adjust_balance(uid, -price, "purchase", f"tg_{tier}", item_id, add_spent=price):
            return web.json_response({"error": "Insufficient wallet balance"}, status=402)

        try:
            bought = await cheap_api.place_order(item_id, uid, max_base_price=it["base_price_inr"])
        except Exception as buy_err:
            await db.adjust_balance(uid, price, "refund", "supplier_fail", item_id, add_spent=-price)
            return web.json_response({"error": f"{buy_err} (Refunded in full)"}, status=409)

        phone = bought["phone"] or "Pending"
        pw = bought["password"] or "None"
        sup_oid = bought["order_no"]
        delivery = f"Phone: {phone}\n2FA Password: {pw}\nSupplier Order: {sup_oid}"
        meta = json.dumps({
            "supplier_order_id": sup_oid,
            "phone": phone,
            "password": pw,
            "session": bought.get("session") or "",
        })
        conn = await db.get_db()
        cur_o = await conn.execute(
            "INSERT INTO orders(user_id, category, country_code, country_name, item_ref, price_inr, status, delivery_data, meta_json, created_at) VALUES (?, ?, ?, ?, ?, ?, 'completed', ?, ?, ?)",
            (uid, f"Telegram ({tier})", it["country_code"], it["country_name"], item_id, price, delivery, meta, int(time.time())),
        )
        oid = cur_o.lastrowid
        await conn.commit()
        tier_lbl = "API  ·  Server 1" if tier == "cheap" else "API  ·  Server 2"
        asyncio.create_task(post_sale_log(
            bot=bot, order_label=str(oid), server_label=tier_lbl,
            country_label=f"{it['country_name']} ({it['country_code']}{it['dial']})",
            phone_raw=phone, amount_inr=price, buyer_id=uid,
        ))
        return web.json_response({
            "ok": True,
            "order": {
                "id": oid,
                "country": f"{it['flag']} {it['country_name']}",
                "phone": phone,
                "password": pw,
                "supplier_order_id": sup_oid,
                "price": _money_pair(price),
                "has_session": bool(sup_oid or bought.get("session")),
            },
        })


async def api_bulk_buy(request: web.Request) -> web.Response:
    uid = await _require_user(request)
    body = await _json_body(request)
    cc = str(body.get("cc") or "").upper()
    tier = str(body.get("tier") or "cheap")
    qty = max(1, min(15, int(body.get("qty") or 1)))
    filters = body.get("filters") if isinstance(body.get("filters"), dict) else {}
    iso, cname, flag, dial = country_info(cc)
    bot: Bot = request.app["bot"]

    lock = _buy_lock(uid)
    if lock.locked():
        return web.json_response({"error": "Purchase already in progress"}, status=429)

    async with lock:
        u = await db.get_user(uid)
        bal = float(u["balance"]) if u else 0.0
        if tier == "manual":
            conn = await db.get_db()
            rows = await (await conn.execute(
                "SELECT * FROM manual_accounts WHERE status = 'available' AND UPPER(country_code) = ? ORDER BY price_inr ASC LIMIT ?",
                (iso, qty),
            )).fetchall()
            if len(rows) < qty:
                return web.json_response({"error": f"Only {len(rows)} available in {cname}"}, status=409)
            total = sum(float(r["price_inr"]) for r in rows)
            if bal < total or not await db.adjust_balance(uid, -total, "purchase", "tg_manual_bulk", f"{iso}x{qty}", add_spent=total):
                return web.json_response({"error": "Insufficient wallet balance"}, status=402)
            deliveries = []
            for r in rows:
                await conn.execute("UPDATE manual_accounts SET status = 'sold', buyer_id = ? WHERE id = ?", (uid, r["id"]))
                deliveries.append(r["login_data"])
            joined = "\n".join(deliveries)
            cur_o = await conn.execute(
                "INSERT INTO orders(user_id, category, country_code, country_name, item_ref, price_inr, status, delivery_data, created_at) VALUES (?, 'Telegram Bulk (Server 3)', ?, ?, ?, ?, 'completed', ?, ?)",
                (uid, iso, cname, f"bulk:{qty}", total, joined, int(time.time())),
            )
            oid = cur_o.lastrowid
            await conn.commit()
            asyncio.create_task(post_sale_log(
                bot=bot, order_label=str(oid), server_label=f"Server 3 · Bulk x{qty}",
                country_label=f"{cname} ({iso}{dial})", phone_raw=deliveries[0], amount_inr=total, buyer_id=uid,
            ))
            return web.json_response({"ok": True, "order_id": oid, "count": qty, "total": _money_pair(total), "lines": deliveries})

        res = await cheap_api.fetch_country_offers(tier, iso, 1, filters, per_page=max(16, qty))
        items = res["items"][:qty]
        if len(items) < qty:
            return web.json_response({"error": f"Only {len(items)} available right now in {cname}"}, status=409)
        total_est = sum(float(i["price_inr"]) for i in items)
        if bal < total_est:
            return web.json_response({"error": "Insufficient wallet balance"}, status=402)

        bought_lines = []
        spent = 0.0
        for it in items:
            if not await db.adjust_balance(uid, -it["price_inr"], "purchase", f"tg_{tier}", it["item_id"], add_spent=it["price_inr"]):
                break
            try:
                b = await cheap_api.place_order(it["item_id"], uid, max_base_price=it["base_price_inr"])
                spent += float(it["price_inr"])
                bought_lines.append(f"{b['phone']} | 2FA: {b['password'] or 'None'} | Order: {b['order_no']}")
            except Exception:
                await db.adjust_balance(uid, it["price_inr"], "refund", "supplier_bulk_fail", it["item_id"], add_spent=-it["price_inr"])

        if not bought_lines:
            return web.json_response({"error": "Could not complete bulk purchase. All funds safe."}, status=409)

        joined = "\n".join(bought_lines)
        conn = await db.get_db()
        cur_o = await conn.execute(
            "INSERT INTO orders(user_id, category, country_code, country_name, item_ref, price_inr, status, delivery_data, created_at) VALUES (?, ?, ?, ?, ?, ?, 'completed', ?, ?)",
            (uid, f"Telegram Bulk ({tier})", iso, cname, f"bulk:{len(bought_lines)}", spent, joined, int(time.time())),
        )
        oid = cur_o.lastrowid
        await conn.commit()
        tier_lbl = "API  ·  Server 1" if tier == "cheap" else "API  ·  Server 2"
        asyncio.create_task(post_sale_log(
            bot=bot, order_label=str(oid), server_label=f"{tier_lbl} · Bulk x{len(bought_lines)}",
            country_label=f"{cname} ({iso}{dial})", phone_raw=bought_lines[0], amount_inr=spent, buyer_id=uid,
        ))
        return web.json_response({"ok": True, "order_id": oid, "count": len(bought_lines), "total": _money_pair(spent), "lines": bought_lines})


# ── Orders & OTP ──────────────────────────────────────────────────────────────

async def api_orders(request: web.Request) -> web.Response:
    uid = await _require_user(request)
    conn = await db.get_db()
    rows = await (await conn.execute(
        "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT 40", (uid,)
    )).fetchall()
    out = []
    for o in rows:
        meta = {}
        try:
            meta = json.loads(o["meta_json"] or "{}")
        except Exception:
            pass
        sup_oid = meta.get("supplier_order_id", "")
        sess_str = meta.get("session") or tg_sessions.extract_string_session(o["delivery_data"] or "")
        out.append({
            "id": o["id"],
            "category": o["category"],
            "country_code": o["country_code"],
            "country_name": o["country_name"],
            "price": _money_pair(float(o["price_inr"])),
            "status": o["status"],
            "delivery_data": o["delivery_data"],
            "phone": meta.get("phone", ""),
            "password": meta.get("password", ""),
            "supplier_order_id": sup_oid,
            "can_otp": bool(sup_oid or sess_str),
            "can_session": bool(sup_oid or sess_str),
            "created_at": int(o["created_at"]),
        })
    return web.json_response({"ok": True, "orders": out})


async def api_order_otp(request: web.Request) -> web.Response:
    uid = await _require_user(request)
    oid = int(request.match_info["order_id"])
    conn = await db.get_db()
    o = await (await conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?", (oid, uid))).fetchone()
    if not o:
        return web.json_response({"error": "Order not found"}, status=404)
    meta = json.loads(o["meta_json"] or "{}")
    sup_oid = meta.get("supplier_order_id")
    sess_str = meta.get("session") or tg_sessions.extract_string_session(o["delivery_data"] or "")
    res = {"ok": False, "message": "No OTP available for this order."}
    if sup_oid:
        res = await cheap_api.get_order_otp(sup_oid, wait=25)
    valid_sess = tg_sessions.extract_string_session(sess_str) if sess_str else None
    if not res.get("ok") and valid_sess and not sup_oid:
        res = await tg_sessions.read_otp_from_session(valid_sess, wait_sec=25)
    return web.json_response(res)


async def api_order_session(request: web.Request) -> web.Response:
    uid = await _require_user(request)
    oid = int(request.match_info["order_id"])
    conn = await db.get_db()
    o = await (await conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?", (oid, uid))).fetchone()
    if not o:
        raise web.HTTPNotFound(text="Order not found")
    meta = json.loads(o["meta_json"] or "{}")
    sup_oid = meta.get("supplier_order_id")
    sess_str = meta.get("session") or tg_sessions.extract_string_session(o["delivery_data"] or "")
    if sup_oid:
        raw_bytes, fname = await cheap_api.download_order_session(sup_oid)
    elif sess_str:
        raw_bytes = sess_str.encode("utf-8")
        fname = f"order_{oid}_string_session.txt"
    else:
        raise web.HTTPNotFound(text="No session file available")
    return web.Response(
        body=raw_bytes,
        headers={
            "Content-Type": "application/octet-stream",
            "Content-Disposition": f'attachment; filename="{fname}"',
        },
    )


# ── Wallet & Deposits ─────────────────────────────────────────────────────────

async def api_wallet(request: web.Request) -> web.Response:
    uid = await _require_user(request)
    conn = await db.get_db()
    u, s, tx_rows = await asyncio.gather(
        db.get_user(uid),
        db.get_all_settings(),
        conn.execute("SELECT * FROM transactions WHERE user_id = ? ORDER BY id DESC LIMIT 25", (uid,)),
    )
    rows = await tx_rows.fetchall()
    direct_on = s.get("direct_api_payments", "0") == "1"
    upi_min, upi_max = float(s.get("upi_min", "30")), float(s.get("upi_max", "299"))
    cmin = float(s.get("crypto_min", "10"))
    net = "bep20"
    if direct_on:
        try:
            w = await cheap_api.get_supplier_wallet()
            lim = w.get("limits") or {}
            upi_min = float(lim.get("min_inr") or 50)
            upi_max = float(lim.get("max_inr") or 50000)
            cmin = upi_min
            nets = (w.get("methods") or {}).get("crypto", {}).get("networks") or []
            if nets and nets[0].get("network"):
                net = str(nets[0]["network"])
        except Exception:
            upi_min, upi_max, cmin = 50.0, 50000.0, 50.0

    return web.json_response({
        "ok": True,
        "balance": _money_pair(float(u["balance"])),
        "deposited": _money_pair(float(u["deposited"])),
        "spent": _money_pair(float(u["spent"])),
        "direct_api_payments": direct_on,
        "rails": {
            "upi": {"enabled": direct_on or bool(s.get("upi_id", "").strip()), "min_inr": upi_min, "max_inr": upi_max},
            "crypto": {"enabled": direct_on or bool(s.get("crypto_wallet_address", "").strip()) or bool(s.get("ccpayment_app_id", "").strip()), "min_inr": cmin, "network": net.upper()},
            "binance": {"enabled": bool(s.get("binance_pay_id", "").strip()), "min_inr": float(s.get("binance_min", "10"))},
        },
        "transactions": [
            {
                "id": r["id"],
                "type": r["type"],
                "amount": _money_pair(abs(float(r["amount"]))),
                "sign": "+" if float(r["amount"]) >= 0 else "-",
                "method": r["method"] or "system",
                "ref": r["ref"] or "",
                "created_at": int(r["created_at"]),
            }
            for r in rows
        ],
    })


async def api_deposit_create(request: web.Request) -> web.Response:
    uid = await _require_user(request)
    body = await _json_body(request)
    method = str(body.get("method") or "upi").lower()
    amt_raw = float(body.get("amount") or 0)
    input_curr = str(body.get("currency") or "INR").upper()
    amt = round(fx.inr_from_user_amount(amt_raw, input_curr), 2)
    if amt <= 0:
        return web.json_response({"error": "Invalid deposit amount"}, status=400)

    s = await db.get_all_settings()
    direct_on = s.get("direct_api_payments", "0") == "1"

    if method == "upi" and direct_on:
        res = await cheap_api.create_fampay_topup(amt)
        it = res.get("topup") if isinstance(res.get("topup"), dict) else res
        tid = int(it.get("topup_id") or it.get("id"))
        ref = str(it.get("reference") or it.get("purpose_code") or f"API{tid}")
        conn = await db.get_db()
        cur = await conn.execute(
            "INSERT INTO deposits(user_id, method, amount_inr, utr_or_txid, gateway_ref, status, created_at) VALUES (?, 'upi_api', ?, ?, ?, 'pending_review', ?)",
            (uid, amt, ref, f"cheapapi:{tid}", int(time.time())),
        )
        dep_id = cur.lastrowid
        await conn.commit()
        return web.json_response({
            "ok": True,
            "mode": "upi_api",
            "dep_id": dep_id,
            "tid": tid,
            "amount": _money_pair(amt),
            "vpa": it.get("vpa") or "",
            "upi_intent": it.get("upi_intent") or "",
            "ref": ref,
            "qr_url": f"/api/qr/api?tid={tid}&amt={amt:.2f}",
        })

    if method == "upi":
        upi_id = s.get("upi_id", "").strip()
        if not upi_id:
            return web.json_response({"error": "Store UPI ID is not configured yet"}, status=400)
        upi_name = s.get("upi_name", "Blaze Store").strip()
        note = f"BLZ{uid}"
        return web.json_response({
            "ok": True,
            "mode": "upi_manual",
            "amount": _money_pair(amt),
            "vpa": upi_id,
            "name": upi_name,
            "note": note,
            "qr_url": f"/api/qr/upi?amt={amt:.2f}&note={note}",
        })

    if method == "crypto" and direct_on:
        w = await cheap_api.get_supplier_wallet()
        net = "bep20"
        nets = (w.get("methods") or {}).get("crypto", {}).get("networks") or []
        if nets and nets[0].get("network"):
            net = str(nets[0]["network"])
        res = await cheap_api.create_crypto_topup(amt, network=net)
        it = res.get("topup") if isinstance(res.get("topup"), dict) else res
        tid = int(it.get("topup_id") or it.get("id"))
        ref = str(it.get("reference") or f"API{tid}")
        conn = await db.get_db()
        cur = await conn.execute(
            "INSERT INTO deposits(user_id, method, amount_inr, utr_or_txid, gateway_ref, status, created_at) VALUES (?, 'crypto_api', ?, ?, ?, 'pending_review', ?)",
            (uid, amt, ref, f"cheapapi:{tid}", int(time.time())),
        )
        dep_id = cur.lastrowid
        await conn.commit()
        return web.json_response({
            "ok": True,
            "mode": "crypto_api",
            "dep_id": dep_id,
            "tid": tid,
            "amount": _money_pair(amt),
            "network": str(it.get("network") or net).upper(),
            "address": str(it.get("crypto_address") or ""),
            "crypto_amount": str(it.get("crypto_amount") or ""),
            "ref": ref,
        })

    if method == "crypto":
        order_ref = f"CC{uid}_{int(time.time())}"
        inv = await payments.create_ccpayment_invoice(order_ref, amt, uid)
        if inv and inv.get("address"):
            return web.json_response({
                "ok": True,
                "mode": "ccpayment_manual",
                "amount": _money_pair(amt),
                "network": inv.get("chain", "USDT"),
                "address": inv["address"],
                "gateway_ref": order_ref,
            })
        wallet_addr = s.get("crypto_wallet_address", "").strip()
        if not wallet_addr:
            return web.json_response({"error": "Crypto wallet is not configured yet"}, status=400)
        return web.json_response({
            "ok": True,
            "mode": "crypto_manual",
            "amount": _money_pair(amt),
            "network": s.get("crypto_network", "USDT (BEP20/TRC20)"),
            "address": wallet_addr,
        })

    if method == "binance":
        bpay = s.get("binance_pay_id", "").strip()
        if not bpay:
            return web.json_response({"error": "Binance Pay ID is not configured yet"}, status=400)
        return web.json_response({
            "ok": True,
            "mode": "binance_manual",
            "amount": _money_pair(amt),
            "binance_id": bpay,
        })

    return web.json_response({"error": "Unsupported deposit method"}, status=400)


async def api_qr_png(request: web.Request) -> web.Response:
    kind = request.match_info["kind"]
    if kind == "api":
        tid = int(request.query.get("tid") or 0)
        qr_bytes = await cheap_api.fetch_topup_qr_bytes(tid)
        if not qr_bytes:
            raise web.HTTPNotFound(text="QR unavailable")
        return web.Response(body=qr_bytes, content_type="image/png", headers={"Cache-Control": "no-store"})

    if kind == "upi":
        amt = float(request.query.get("amt") or 50)
        note = str(request.query.get("note") or "BLZ").strip()
        s = await db.get_all_settings()
        upi_id = s.get("upi_id", "").strip()
        upi_name = s.get("upi_name", "Blaze Store").strip()
        if not upi_id:
            raise web.HTTPNotFound(text="UPI ID not set")
        png = payments.build_upi_qr(upi_id, upi_name, amt, note)
        return web.Response(body=png, content_type="image/png", headers={"Cache-Control": "no-store"})

    raise web.HTTPNotFound(text="Unknown QR type")


async def _credit_auto_paid_deposit(bot: Bot, dep_id: int, uid: int, ref: str) -> Optional[dict[str, Any]]:
    approved = await db.approve_deposit_if_pending(dep_id)
    if not approved:
        return None
    amt = float(approved["amount_inr"])
    await db.adjust_balance(uid, amt, "deposit", approved["method"], ref or approved["utr_or_txid"], add_deposited=amt)
    await _notify_admins_deposit(bot, dep_id, uid, f"{approved['method']} (AUTO-PAID)", amt, ref or approved["utr_or_txid"], auto_paid=True)
    return {"dep_id": dep_id, "amount": _money_pair(amt)}


async def api_deposit_check(request: web.Request) -> web.Response:
    uid = await _require_user(request)
    body = await _json_body(request)
    dep_id = int(body.get("dep_id") or 0)
    tid = int(body.get("tid") or 0)
    conn = await db.get_db()
    d = await (await conn.execute("SELECT * FROM deposits WHERE id = ? AND user_id = ?", (dep_id, uid))).fetchone()
    if not d:
        return web.json_response({"error": "Deposit not found"}, status=404)
    if d["status"] == "approved":
        return web.json_response({"ok": True, "paid": True, "status": "paid"})

    res = await (cheap_api.check_fampay_topup(tid) if d["method"] == "upi_api" else cheap_api.get_supplier_topup(tid))
    it = res.get("topup") if isinstance(res.get("topup"), dict) else res
    st = str(it.get("status") or "").lower()
    if st == "paid":
        credited = await _credit_auto_paid_deposit(request.app["bot"], dep_id, uid, d["utr_or_txid"])
        return web.json_response({"ok": True, "paid": True, "status": "paid", "credited": credited})
    note = it.get("note") or res.get("message") or f"Status: {st.upper() or 'PENDING'} — Pay first, then verify again."
    return web.json_response({"ok": True, "paid": False, "status": st or "pending", "message": str(note)})


async def api_deposit_submit_ref(request: web.Request) -> web.Response:
    uid = await _require_user(request)
    body = await _json_body(request)
    mode = str(body.get("mode") or "")
    ref = str(body.get("ref") or "").strip()
    if len(ref) < 4:
        return web.json_response({"error": "Please enter a valid UTR / TXID / Reference ID"}, status=400)

    bot: Bot = request.app["bot"]
    if mode in ("upi_api", "crypto_api"):
        dep_id = int(body.get("dep_id") or 0)
        tid = int(body.get("tid") or 0)
        conn = await db.get_db()
        await conn.execute("UPDATE deposits SET utr_or_txid = ? WHERE id = ? AND user_id = ?", (ref, dep_id, uid))
        await conn.commit()
        res = await (cheap_api.verify_upi_topup(tid, ref) if mode == "upi_api" else cheap_api.submit_crypto_txid(tid, ref))
        it = res.get("topup") if isinstance(res.get("topup"), dict) else res
        st = str(it.get("status") or "pending").lower()
        if st == "paid":
            credited = await _credit_auto_paid_deposit(bot, dep_id, uid, ref)
            return web.json_response({"ok": True, "paid": True, "status": "paid", "credited": credited})
        return web.json_response({"ok": True, "paid": False, "status": st, "message": f"Submitted ({st.upper()}). Tap Verify/Check in a few seconds."})

    # Manual deposit
    method_map = {"upi_manual": "upi", "ccpayment_manual": "ccpayment", "crypto_manual": "ccpayment", "binance_manual": "binance"}
    m = method_map.get(mode, "upi")
    amt = round(float(body.get("amount_inr") or 0), 2)
    if amt <= 0:
        return web.json_response({"error": "Invalid amount"}, status=400)
    gref = str(body.get("gateway_ref") or "")
    conn = await db.get_db()
    cur = await conn.execute(
        "INSERT INTO deposits(user_id, method, amount_inr, utr_or_txid, gateway_ref, status, created_at) VALUES (?, ?, ?, ?, ?, 'pending_review', ?)",
        (uid, m, amt, ref, gref, int(time.time())),
    )
    dep_id = cur.lastrowid
    await conn.commit()
    await _notify_admins_deposit(bot, dep_id, uid, m, amt, ref, auto_paid=False)
    return web.json_response({"ok": True, "paid": False, "status": "pending_review", "dep_id": dep_id, "message": f"Deposit #{dep_id} submitted for admin review."})


# ── Admin Panel Endpoints ─────────────────────────────────────────────────────

async def api_admin_overview(request: web.Request) -> web.Response:
    uid = await _require_admin(request)
    conn = await db.get_db()
    is_own = await db.is_owner(uid)

    async def _cnt(sql: str) -> int:
        return int((await (await conn.execute(sql)).fetchone())["c"])

    async def _sup_bal():
        try:
            w = await cheap_api.get_supplier_wallet()
            return w.get("balance_display") or f"₹{w.get('balance', '0')}"
        except Exception:
            return "—"

    u_cnt, o_cnt, s_cnt, d_cnt, sup_bal, s, staff = await asyncio.gather(
        _cnt("SELECT COUNT(*) c FROM users"),
        _cnt("SELECT COUNT(*) c FROM orders"),
        _cnt("SELECT COUNT(*) c FROM manual_accounts WHERE status='available'"),
        _cnt("SELECT COUNT(*) c FROM deposits WHERE status='pending_review' AND method NOT IN ('upi_api', 'crypto_api')"),
        _sup_bal(),
        db.get_all_settings(),
        db.list_staff(),
    )
    return web.json_response({
        "ok": True,
        "is_owner": is_own,
        "is_root_owner": db.is_root_owner(uid),
        "stats": {
            "users": u_cnt,
            "orders": o_cnt,
            "vault_stock": s_cnt,
            "pending_deposits": d_cnt,
            "team_count": len(staff),
            "supplier_balance": sup_bal,
            "direct_api_payments": s.get("direct_api_payments", "0") == "1",
        },
    })


async def api_admin_deposits(request: web.Request) -> web.Response:
    await _require_admin(request)
    conn = await db.get_db()
    rows = await (await conn.execute(
        "SELECT d.*, u.username, u.first_name FROM deposits d LEFT JOIN users u ON u.user_id = d.user_id WHERE d.status = 'pending_review' AND d.method NOT IN ('upi_api', 'crypto_api') ORDER BY d.id ASC LIMIT 25"
    )).fetchall()
    return web.json_response({
        "ok": True,
        "deposits": [
            {
                "id": r["id"],
                "user_id": r["user_id"],
                "username": r["username"] or "",
                "first_name": r["first_name"] or "",
                "method": r["method"],
                "amount": _money_pair(float(r["amount_inr"])),
                "ref": r["utr_or_txid"],
                "created_at": int(r["created_at"]),
            }
            for r in rows
        ],
    })


async def api_admin_deposit_action(request: web.Request) -> web.Response:
    await _require_admin(request)
    body = await _json_body(request)
    dep_id = int(body.get("dep_id") or 0)
    action = str(body.get("action") or "")
    bot: Bot = request.app["bot"]

    if action == "approve":
        approved = await db.approve_deposit_if_pending(dep_id)
        if not approved:
            return web.json_response({"error": "Already processed"}, status=409)
        amt = float(approved["amount_inr"])
        buyer_id = int(approved["user_id"])
        await db.adjust_balance(buyer_id, amt, "deposit", approved["method"], approved["utr_or_txid"], add_deposited=amt)
        curr = await db.get_user_currency(buyer_id)
        try:
            await bot.send_message(
                buyer_id,
                f"{pe('check', '✅')} <b>Deposit #{dep_id} Approved!</b>\n\n<b>{fx.fmt_money(amt, curr)}</b> has been added to your wallet.",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        return web.json_response({"ok": True, "status": "approved"})

    if action == "reject":
        conn = await db.get_db()
        d = await (await conn.execute("SELECT * FROM deposits WHERE id = ?", (dep_id,))).fetchone()
        if not d or d["status"] != "pending_review":
            return web.json_response({"error": "Already processed"}, status=409)
        await conn.execute("UPDATE deposits SET status = 'rejected' WHERE id = ? AND status = 'pending_review'", (dep_id,))
        await conn.commit()
        try:
            await bot.send_message(
                int(d["user_id"]),
                f"{pe('cross', '❌')} <b>Deposit #{dep_id} Rejected</b>\n\nReference <code>{esc(d['utr_or_txid'])}</code> could not be verified.",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        return web.json_response({"ok": True, "status": "rejected"})

    return web.json_response({"error": "Invalid action"}, status=400)


async def api_admin_user_lookup(request: web.Request) -> web.Response:
    await _require_admin(request)
    q = str(request.query.get("q") or "").strip()
    target_uid = await db.resolve_user_identifier(q)
    if not target_uid:
        return web.json_response({"error": "User not found"}, status=404)
    u = await db.get_user(target_uid)
    if not u:
        return web.json_response({"error": "User not found"}, status=404)
    orders_cnt = await db.count_user_orders(target_uid)
    role = await db.get_staff_role(target_uid) or "user"
    return web.json_response({
        "ok": True,
        "user": {
            "user_id": target_uid,
            "username": u["username"] or "",
            "first_name": u["first_name"] or "",
            "balance": _money_pair(float(u["balance"])),
            "deposited": _money_pair(float(u["deposited"])),
            "spent": _money_pair(float(u["spent"])),
            "orders_count": orders_cnt,
            "is_banned": bool(u["is_banned"]),
            "role": role,
        },
    })


async def api_admin_user_action(request: web.Request) -> web.Response:
    uid = await _require_admin(request)
    body = await _json_body(request)
    target_uid = int(body.get("user_id") or 0)
    action = str(body.get("action") or "")
    u = await db.get_user(target_uid)
    if not u:
        return web.json_response({"error": "User not found"}, status=404)

    if action == "adjust_balance":
        delta = round(float(body.get("delta_inr") or 0), 2)
        if delta == 0:
            return web.json_response({"error": "Amount cannot be 0"}, status=400)
        ok = await db.adjust_balance(target_uid, delta, "admin_adjust", "web_admin", f"by:{uid}", add_deposited=max(0.0, delta))
        if not ok:
            return web.json_response({"error": "Insufficient user balance to deduct"}, status=400)
        return web.json_response({"ok": True})

    if action == "toggle_ban":
        new_ban = 0 if u["is_banned"] else 1
        conn = await db.get_db()
        await conn.execute("UPDATE users SET is_banned = ? WHERE user_id = ?", (new_ban, target_uid))
        await conn.commit()
        return web.json_response({"ok": True, "is_banned": bool(new_ban)})

    return web.json_response({"error": "Unsupported action"}, status=400)


async def api_admin_settings_get(request: web.Request) -> web.Response:
    await _require_owner(request)
    s = await db.get_all_settings()
    out = {}
    for k in sorted(ALLOWED_SETTINGS_KEYS):
        val = s.get(k, "")
        out[k] = ("••••••••" if (k in SECRET_KEYS and val) else val)
    return web.json_response({"ok": True, "settings": out, "secret_keys": sorted(SECRET_KEYS)})


async def api_admin_settings_post(request: web.Request) -> web.Response:
    await _require_owner(request)
    body = await _json_body(request)
    updates = body.get("updates") if isinstance(body.get("updates"), dict) else {}
    for k, v in updates.items():
        if k not in ALLOWED_SETTINGS_KEYS:
            continue
        val_s = str(v).strip()
        if k in SECRET_KEYS and val_s == "••••••••":
            continue
        await db.set_setting(k, val_s)
        if k == "usd_to_inr":
            try:
                fx.set_usd_rate(float(val_s), "manual")
            except ValueError:
                pass
    cheap_api.clear_cache()
    return web.json_response({"ok": True})


async def api_admin_toggle_direct_pay(request: web.Request) -> web.Response:
    await _require_owner(request)
    cur = await db.get_setting("direct_api_payments", "0")
    new_val = "0" if cur == "1" else "1"
    await db.set_setting("direct_api_payments", new_val)
    return web.json_response({"ok": True, "direct_api_payments": new_val == "1"})


async def api_admin_supplier_wallet(request: web.Request) -> web.Response:
    await _require_owner(request)
    wallet, topups_res, dismissed_raw = await asyncio.gather(
        cheap_api.get_supplier_wallet(force=True),
        cheap_api.list_supplier_topups(limit=8),
        db.get_setting("dismissed_supplier_topups", ""),
    )
    dismissed = {int(x) for x in dismissed_raw.split(",") if x.strip().isdigit()}
    items = []
    for it in (topups_res.get("items") or []):
        tid = int(it.get("topup_id") or it.get("id") or 0)
        st = str(it.get("status") or "pending").lower()
        if tid in dismissed and st == "pending":
            st = "cancelled"
        items.append({
            "topup_id": tid,
            "status": st,
            "provider": str(it.get("provider") or ("crypto" if it.get("crypto_address") else "fampay")).lower(),
            "amount_display": it.get("amount_display") or f"₹{it.get('amount', '0')}",
            "reference": it.get("reference") or it.get("purpose_code") or "",
            "vpa": it.get("vpa") or "",
            "upi_intent": it.get("upi_intent") or "",
            "crypto_address": it.get("crypto_address") or "",
            "crypto_amount": it.get("crypto_amount") or "",
            "network": str(it.get("network") or "BEP20").upper(),
        })
    return web.json_response({
        "ok": True,
        "balance_display": wallet.get("balance_display") or f"₹{wallet.get('balance', '0')}",
        "limits": wallet.get("limits") or {"min_inr": 50, "max_inr": 50000},
        "topups": items,
    })


async def api_admin_supplier_topup(request: web.Request) -> web.Response:
    await _require_owner(request)
    body = await _json_body(request)
    action = str(body.get("action") or "create")

    if action == "create":
        method = str(body.get("method") or "fampay")
        amt = float(body.get("amount") or 0)
        curr = str(body.get("currency") or "INR").upper()
        amt_inr = round(amt * fx.get_usd_rate(), 2) if curr == "USD" else round(amt, 2)
        if amt_inr <= 0:
            return web.json_response({"error": "Invalid amount"}, status=400)
        if method == "crypto":
            res = await cheap_api.create_crypto_topup(amt_inr, network="bep20")
        else:
            res = await cheap_api.create_fampay_topup(amt_inr)
        it = res.get("topup") if isinstance(res.get("topup"), dict) else res
        return web.json_response({"ok": True, "topup": it})

    tid = int(body.get("tid") or 0)
    if action == "check":
        res = await cheap_api.check_fampay_topup(tid)
        return web.json_response({"ok": True, "topup": res.get("topup") if isinstance(res.get("topup"), dict) else res})
    if action == "utr":
        res = await cheap_api.verify_upi_topup(tid, str(body.get("ref") or ""))
        return web.json_response({"ok": True, "topup": res.get("topup") if isinstance(res.get("topup"), dict) else res})
    if action == "txid":
        res = await cheap_api.submit_crypto_txid(tid, str(body.get("ref") or ""))
        return web.json_response({"ok": True, "topup": res.get("topup") if isinstance(res.get("topup"), dict) else res})
    if action == "cancel":
        raw = await db.get_setting("dismissed_supplier_topups", "")
        cur = {int(x) for x in raw.split(",") if x.strip().isdigit()}
        cur.add(tid)
        await db.set_setting("dismissed_supplier_topups", ",".join(str(x) for x in sorted(cur)[-30:]))
        return web.json_response({"ok": True})

    return web.json_response({"error": "Unsupported supplier action"}, status=400)


async def api_admin_vault(request: web.Request) -> web.Response:
    await _require_admin(request)
    conn = await db.get_db()
    rows = await (await conn.execute(
        "SELECT id, country_code, country_name, flag, dial_code, price_inr, origin, spam, premium, twofa, has_email, created_at FROM manual_accounts WHERE status = 'available' ORDER BY id DESC LIMIT 50"
    )).fetchall()
    return web.json_response({
        "ok": True,
        "items": [dict(r) for r in rows],
    })


async def api_admin_vault_add(request: web.Request) -> web.Response:
    await _require_admin(request)
    body = await _json_body(request)
    cc = str(body.get("country_code") or "IN").upper()
    price = float(body.get("price_inr") or 0)
    origin = str(body.get("origin") or "Manual").strip()
    login_data = str(body.get("login_data") or "").strip()
    if price <= 0 or not login_data:
        return web.json_response({"error": "Price and login_data are required"}, status=400)
    iso, cname, flag, dial = country_info(cc)
    conn = await db.get_db()
    cur = await conn.execute(
        "INSERT INTO manual_accounts(country_code, country_name, flag, dial_code, price_inr, origin, login_data, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (iso, cname, flag, dial, price, origin, login_data, int(time.time())),
    )
    await conn.commit()
    return web.json_response({"ok": True, "id": cur.lastrowid})


# ── App Lifecycle ─────────────────────────────────────────────────────────────

async def on_startup(app: web.Application) -> None:
    await db.init_db()
    await fx.init_fx()
    bot = Bot(token=config.BOT_TOKEN)
    me = await bot.get_me()
    app["bot"] = bot
    app["bot_username"] = me.username or ""
    app["fx_task"] = asyncio.create_task(fx.start_fx_loop())
    logger.info("BLAZE Web Store running for @%s on http://%s:%d", app["bot_username"], WEB_HOST, WEB_PORT)


async def on_cleanup(app: web.Application) -> None:
    fx_task = app.get("fx_task")
    if fx_task:
        fx_task.cancel()
    bot: Optional[Bot] = app.get("bot")
    if bot:
        await bot.session.close()
    await cheap_api.close_client()
    await db.close_db()


def build_app() -> web.Application:
    app = web.Application()
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    app.router.add_get("/", handle_index)
    app.router.add_static("/static/", WEB_DIR, show_index=False)

    app.router.add_get("/api/meta", api_meta)
    app.router.add_post("/api/auth/webapp", api_auth_webapp)
    app.router.add_post("/api/auth/request", api_auth_request)
    app.router.add_get("/api/auth/poll", api_auth_poll)
    app.router.add_post("/api/auth/verify", api_auth_verify)
    app.router.add_post("/api/auth/logout", api_auth_logout)
    app.router.add_post("/api/currency", api_currency)

    app.router.add_get("/api/countries", api_countries)
    app.router.add_get("/api/offers", api_offers)
    app.router.add_get("/api/offer/{item_id}", api_offer_detail)
    app.router.add_post("/api/buy", api_buy)
    app.router.add_post("/api/bulk_buy", api_bulk_buy)

    app.router.add_get("/api/orders", api_orders)
    app.router.add_post("/api/orders/{order_id}/otp", api_order_otp)
    app.router.add_get("/api/orders/{order_id}/session", api_order_session)

    app.router.add_get("/api/wallet", api_wallet)
    app.router.add_post("/api/deposit/create", api_deposit_create)
    app.router.add_get("/api/qr/{kind}", api_qr_png)
    app.router.add_post("/api/deposit/check", api_deposit_check)
    app.router.add_post("/api/deposit/submit_ref", api_deposit_submit_ref)

    app.router.add_get("/api/admin/overview", api_admin_overview)
    app.router.add_get("/api/admin/deposits", api_admin_deposits)
    app.router.add_post("/api/admin/deposit_action", api_admin_deposit_action)
    app.router.add_get("/api/admin/user", api_admin_user_lookup)
    app.router.add_post("/api/admin/user_action", api_admin_user_action)
    app.router.add_get("/api/admin/settings", api_admin_settings_get)
    app.router.add_post("/api/admin/settings", api_admin_settings_post)
    app.router.add_post("/api/admin/toggle_direct_pay", api_admin_toggle_direct_pay)
    app.router.add_get("/api/admin/supplier", api_admin_supplier_wallet)
    app.router.add_post("/api/admin/supplier_topup", api_admin_supplier_topup)
    app.router.add_get("/api/admin/vault", api_admin_vault)
    app.router.add_post("/api/admin/vault_add", api_admin_vault_add)
    return app


if __name__ == "__main__":
    web.run_app(build_app(), host=WEB_HOST, port=WEB_PORT)
