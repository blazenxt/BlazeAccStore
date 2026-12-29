import asyncio
import json
import time
from datetime import datetime, timezone
from typing import Optional
from aiogram import Bot, F, Router
from aiogram.types import BufferedInputFile, CallbackQuery, Message

import db
from handlers.state import clear_user_state, get_prefs, has_prefs, set_user_state
from services import cheap_api, fx, tg_sessions, voltx
from services.countries import country_info, matches_country_query
from services.logs import post_refund_log, post_sale_log
from services.premium_emojis import PACK_ICONS, app_icon_id, flag_icon_id
from ui import DIVIDER, ICONS, btn, card_head, edit_and_answer, esc, kb, mbold, pe, pe_flag, rich_table, safe_answer, safe_edit, safe_send, spec

router = Router()

COUNTRIES_PER_PAGE = 22
ITEMS_PER_PAGE = 16
_buy_locks: dict[int, asyncio.Lock] = {}


def _user_buy_lock(user_id: int) -> asyncio.Lock:
    if user_id not in _buy_locks:
        _buy_locks[user_id] = asyncio.Lock()
    return _buy_locks[user_id]


def _age_str_iso(iso_ts: str) -> str:
    if not iso_ts:
        return "—"
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        diff = max(0, int(time.time() - dt.timestamp()))
        if diff < 3600:
            return f"{max(1, diff // 60)}m ago"
        if diff < 86400:
            return f"{diff // 3600}h ago"
        return f"{diff // 86400}d ago"
    except Exception:
        return "—"


def _fmt_date_iso(iso_ts: str) -> str:
    if not iso_ts:
        return "—"
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        return dt.strftime("%d %b %Y")
    except Exception:
        return "—"


def _age_str_ts(ts: int) -> str:
    if not ts:
        return "—"
    diff = max(0, int(time.time()) - ts)
    if diff < 3600:
        return f"{max(1, diff // 60)}m ago"
    if diff < 86400:
        return f"{diff // 3600}h ago"
    return f"{diff // 86400}d ago"


def _sort_label(mode: str) -> str:
    return {
        "az": "A → Z",
        "price_asc": "Price ↑",
        "price_desc": "Price ↓",
    }.get(mode, "Price ↑")


def _tier_tag(tier: str) -> str:
    return {
        "cheap": "TIER 1 · BUDGET",
        "good": "TIER 2 · VERIFIED",
        "manual": "TIER 3 · VAULT",
    }.get(tier, "TIER 1")


async def _resolve_tier(user_id: int, explicit_tier: Optional[str] = None) -> str:
    had = has_prefs(user_id)
    prefs = get_prefs(user_id)
    if explicit_tier in ("cheap", "good", "manual"):
        if prefs["tier"] != explicit_tier or not had:
            prefs["tier"] = explicit_tier
            await db.set_user_tier(user_id, explicit_tier)
        return explicit_tier
    if not had:
        prefs["tier"] = await db.get_user_tier(user_id)
    return prefs["tier"]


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
    rows = await cur.fetchall()
    by_cc: dict[str, dict] = {}
    for r in rows:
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


async def _render_country_list(
    msg: Message,
    user_id: int,
    page: int = 1,
    call: Optional[CallbackQuery] = None,
    answer_text: Optional[str] = None,
    explicit_tier: Optional[str] = None,
) -> None:
    tier = await _resolve_tier(user_id, explicit_tier)
    prefs = get_prefs(user_id)
    filters = prefs["filters"]
    sort_mode = prefs["sort"]

    async def _get_countries():
        if tier == "manual":
            return await _fetch_manual_countries(filters)
        return await cheap_api.fetch_countries(tier, filters, sort_mode)

    try:
        u, store_name, countries, curr = await asyncio.gather(
            db.get_user(user_id),
            db.get_setting("store_name", "BLAZE"),
            _get_countries(),
            db.get_user_currency(user_id),
        )
    except Exception as e:
        store_name = await db.get_setting("store_name", "BLAZE")
        text = (
            f"<b>{mbold(store_name)}</b>\n{DIVIDER}\n"
            f"{pe('warning', '⚠️')} Unable to fetch stock right now: <code>{esc(e)}</code>"
        )
        markup = kb([[btn("back", cb="browse:tg", style="success", icon=ICONS["back"])]])
        if call is not None:
            await edit_and_answer(call, text, markup, answer_text)
        else:
            await safe_edit(msg, text, markup)
        return

    bal = float(u["balance"]) if u else 0.0

    if not countries:
        if tier == "manual":
            text = (
                f"{card_head('box', '📦', 'TIER 3 · VAULT', 'EMPTY')}\n"
                f"{DIVIDER}\n"
                f"<blockquote>No accounts in vault right now. Please check back soon.</blockquote>"
            )
        else:
            text = (
                f"{card_head('fire', '🔥', store_name, 'NO MATCH')}\n{DIVIDER}\n"
                f"<blockquote>No accounts match your current filters.</blockquote>"
            )
        markup = kb([[btn("Tiers", cb="browse:tg", style="success", icon=ICONS["back"])]])
        if call is not None:
            await edit_and_answer(call, text, markup, answer_text)
        else:
            await safe_edit(msg, text, markup)
        return

    if tier == "manual":
        if sort_mode == "az":
            countries.sort(key=lambda c: c["name"])
        elif sort_mode == "price_desc":
            countries.sort(key=lambda c: -c["min_price_inr"])
        else:
            countries.sort(key=lambda c: (c["min_price_inr"], c["name"]))

    total_accounts = sum(c["stock"] for c in countries)
    total_countries = len(countries)
    total_pages = max(1, (total_countries + COUNTRIES_PER_PAGE - 1) // COUNTRIES_PER_PAGE)
    page = max(1, min(page, total_pages))
    slice_c = countries[(page - 1) * COUNTRIES_PER_PAGE: page * COUNTRIES_PER_PAGE]

    globe_pe = pe("globe", "🌐")
    reg_tbl = rich_table(
        ["Region", "From", "Stock"],
        [
            [
                f"{pe_flag(c['flag'])} <code>{c['code']}{c['dial']}</code>",
                f"<b>{fx.fmt_money(c['min_price_inr'], curr, compact=True)}</b>",
                f"<code>{c['stock']}</code>",
            ]
            for c in slice_c
        ],
        alignments=["left", "right", "right"],
    )
    text = (
        f"{card_head('fire', '🔥', store_name, _tier_tag(tier))}<br/>"
        f"{DIVIDER}"
        f"<blockquote>"
        f"{spec('Wallet', f'<code>{fx.fmt_money(bal, curr, compact=True)}</code>')}<br/>"
        f"{spec('Stock', f'<code>{total_accounts:,}</code>  •  {globe_pe} <code>{total_countries} Regions</code>')}<br/>"
        f"{spec('Page', f'<code>{page} / {total_pages}</code>')}"
        f"</blockquote>"
        f"{reg_tbl}"
    )

    rows = []
    for i in range(0, len(slice_c), 2):
        row = []
        for c in slice_c[i:i + 2]:
            f_eid = flag_icon_id(c["flag"])
            lbl = f"{c['code']}{c['dial']}" if f_eid else f"{c['flag']} {c['code']}{c['dial']}"
            row.append(btn(lbl, cb=f"cy:{c['code']}:1:{tier}", style="primary", icon=f_eid or None))
        rows.append(row)

    if total_pages > 1:
        start_p = max(1, page - 3)
        end_p = min(total_pages, start_p + 6)
        start_p = max(1, end_p - 6)
        prow = [
            btn(f"[{p}]" if p == page else str(p), cb=f"cl:{p}:{tier}", style="danger")
            for p in range(start_p, end_p + 1)
        ]
        rows.append(prow)

    rows.append([
        btn("Find Country", cb=f"srch:start:{tier}", style="primary", icon=ICONS["search"]),
        btn("Filters", cb=f"browse_filters:{tier}", style="primary", icon=ICONS["filters"]),
    ])
    rows.append([
        btn(f"Sort: {_sort_label(sort_mode)}", cb=f"browse_sort:{tier}", style="success", icon=ICONS["sort"]),
        btn("Tiers", cb="browse:tg", style="success", icon=ICONS["back"]),
    ])
    if call is not None:
        await edit_and_answer(call, text, kb(rows), answer_text)
    else:
        await safe_edit(msg, text, kb(rows))


async def _render_country_items(
    msg: Message,
    user_id: int,
    cc: str,
    page: int = 1,
    call: Optional[CallbackQuery] = None,
    answer_text: Optional[str] = None,
    explicit_tier: Optional[str] = None,
) -> None:
    tier = await _resolve_tier(user_id, explicit_tier)
    prefs = get_prefs(user_id)
    filters = prefs["filters"]
    iso, cname, flag, dial = country_info(cc)
    answered = False
    curr = await db.get_user_currency(user_id)

    if tier == "manual":
        conn = await db.get_db()
        sql = "SELECT * FROM manual_accounts WHERE status = 'available' AND UPPER(country_code) = ?"
        params: list = [iso]
        if filters.get("spam") == "no":
            sql += " AND spam = 0"
        elif filters.get("spam") == "yes":
            sql += " AND spam = 1"
        if filters.get("premium") == "yes":
            sql += " AND premium = 1"
        elif filters.get("premium") == "no":
            sql += " AND premium = 0"
        sql += " ORDER BY price_inr ASC, id ASC"
        cur = await conn.execute(sql, params)
        all_rows = await cur.fetchall()
        total_items = len(all_rows)
        if total_items == 0:
            text = (
                f"{card_head('box', '📦', 'TIER 3 · VAULT', 'EMPTY')}\n"
                f"{DIVIDER}\n"
                f"<blockquote>No accounts in vault right now. Please check back soon.</blockquote>"
            )
            markup = kb([[btn("Tiers", cb="browse:tg", style="success", icon=ICONS["back"])]])
            if call is not None:
                await edit_and_answer(call, text, markup, answer_text)
            else:
                await safe_edit(msg, text, markup)
            return
        total_pages = max(1, (total_items + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
        page = max(1, min(page, total_pages))
        slice_r = all_rows[(page - 1) * ITEMS_PER_PAGE: page * ITEMS_PER_PAGE]
        min_p = min(float(r["price_inr"]) for r in all_rows)
        items = [
            {"item_id": f"m_{r['id']}", "country_code": iso, "price_inr": float(r["price_inr"])}
            for r in slice_r
        ]
        total_acc = total_items
    else:
        cached_hit = await cheap_api.has_cached_offers(tier, iso, page, filters, per_page=ITEMS_PER_PAGE)
        sort_mode = prefs["sort"]

        async def _safe_country_stock() -> int:
            try:
                clist = await cheap_api.fetch_countries(tier, filters, sort_mode)
                match = next((c for c in clist if c["code"] == iso), None)
                return int(match.get("stock") or 0) if match else 0
            except Exception:
                return 0

        try:
            if cached_hit or call is None:
                res, c_stock = await asyncio.gather(
                    cheap_api.fetch_country_offers(tier, iso, page, filters, per_page=ITEMS_PER_PAGE),
                    _safe_country_stock(),
                )
            else:
                res, c_stock, _ = await asyncio.gather(
                    cheap_api.fetch_country_offers(tier, iso, page, filters, per_page=ITEMS_PER_PAGE),
                    _safe_country_stock(),
                    safe_answer(call, answer_text),
                )
                answered = True
        except Exception as e:
            err_msg = str(e).strip() or e.__class__.__name__
            err_txt = f"{pe('warning', '⚠️')} Error loading {pe_flag(flag)} {esc(cname)}: <code>{esc(err_msg)}</code>"
            err_kb = kb([
                [btn("Retry", cb=f"cy:{iso}:{page}:{tier}", style="primary", icon=PACK_ICONS["refresh"]), btn("Back", cb=f"cl:1:{tier}", style="success", icon=ICONS["back"])]
            ])
            if call is not None and not answered:
                await edit_and_answer(call, err_txt, err_kb, answer_text)
            else:
                await safe_edit(msg, err_txt, err_kb)
            return
        items = res["items"]
        total_items = res["total_items"]
        total_pages = res["total_pages"]
        min_p = res["min_price_inr"]
        total_acc = max(total_items, c_stock)
        if not items:
            empty_txt = f"<b>{pe_flag(flag)}  {mbold(cname.upper())}</b>\n{DIVIDER}\n<blockquote>No accounts found with current filters.</blockquote>"
            empty_kb = kb([[btn("Back", cb=f"cl:1:{tier}", style="success", icon=ICONS["back"])]])
            if call is not None and not answered:
                await edit_and_answer(call, empty_txt, empty_kb, answer_text)
            else:
                await safe_edit(msg, empty_txt, empty_kb)
            return

    shown_items = items[:ITEMS_PER_PAGE]
    lot_tbl_rows: list[list[str]] = []
    for i in range(0, len(shown_items), 2):
        left = shown_items[i]
        right = shown_items[i + 1] if (i + 1) < len(shown_items) else None
        lot_tbl_rows.append([
            f"<code>#{left['item_id']}</code>",
            f"<b>{fx.fmt_money(left['price_inr'], curr, compact=True)}</b>",
            f"<code>#{right['item_id']}</code>" if right else "—",
            f"<b>{fx.fmt_money(right['price_inr'], curr, compact=True)}</b>" if right else "—",
        ])
    lot_tbl = rich_table(["Offer", "Price", "Offer", "Price"], lot_tbl_rows, alignments=["left", "right", "left", "right"])
    text = (
        f"<b>{pe_flag(flag)}  {mbold(cname.upper())}</b>  ·  <code>{esc(_tier_tag(tier))}</code><br/>"
        f"{DIVIDER}"
        f"<blockquote>"
        f"{spec('Available', f'<b>{total_items:,}</b>')}<br/>"
        f"{spec('Total Acc', f'<b>{total_acc:,}</b>')}<br/>"
        f"{spec('From', f'<b>{fx.fmt_price_short(min_p, curr)}</b>')}<br/>"
        f"{spec('Page', f'{page} / {total_pages}')}"
        f"</blockquote>"
        f"{lot_tbl}"
    )
    rows = []
    f_eid = flag_icon_id(flag)
    for i in range(0, len(shown_items), 2):
        row = []
        for it in shown_items[i:i + 2]:
            lbl = f"#{it['item_id']}" if f_eid else f"{flag} #{it['item_id']}"
            row.append(btn(lbl, cb=f"ad:{it['item_id']}:{iso}:{page}:{tier}", style="primary", icon=f_eid or None))
        rows.append(row)

    if total_pages > 1:
        start_p = max(1, page - 3)
        end_p = min(total_pages, start_p + 6)
        start_p = max(1, end_p - 6)
        prow = [
            btn(f"[{p}]" if p == page else str(p), cb=f"cy:{iso}:{p}:{tier}", style="danger")
            for p in range(start_p, end_p + 1)
        ]
        rows.append(prow)

    rows.append([btn("Bulk Order (1–15)", cb=f"bk:s:{iso}:{tier}", style="success", icon=PACK_ICONS["box"])])
    rows.append([
        btn("Filters", cb=f"cy_filters:{iso}:{tier}", style="primary", icon=ICONS["filters"]),
        btn("Regions", cb=f"cl:1:{tier}", style="success", icon=ICONS["back"]),
    ])
    if call is not None and not answered:
        await edit_and_answer(call, text, kb(rows), answer_text)
    else:
        await safe_edit(msg, text, kb(rows))


def _server_menu_markup():
    return kb([
        [btn("Tier 1 (Budget)", cb="bcat:cheap", style="primary", icon=PACK_ICONS["bolt"])],
        [btn("Tier 2 (Verified)", cb="bcat:good", style="primary", icon=PACK_ICONS["diamond"])],
        [btn("Tier 3 (Vault)", cb="bcat:manual", style="primary", icon=PACK_ICONS["box"])],
        [btn("Telegram Live OTP", cb="otp:svc:tg:1:t", style="success", icon=app_icon_id("tg") or PACK_ICONS["phone"])],
        [
            btn("Catalog", cb="browse:start", style="primary", icon=ICONS["back"]),
            btn("Home", cb="menu:main", style="success", icon=ICONS["back"]),
        ],
    ])


def _catalog_hub_markup(curr: str = "INR"):
    snap = voltx.get_cached_catalog_snapshot()
    hits_map = {s["code"]: s for s in snap}

    otp_apps = [
        ("wa", "WhatsApp", "💬"),
        ("fb", "Facebook", "📘"),
        ("tt", "TikTok", "🎵"),
        ("imo", "IMO", "📞"),
        ("twilio", "Twilio", "📲"),
    ]
    # Automatically order OTP apps by live traffic velocity (highest first!)
    otp_apps.sort(key=lambda item: (-(hits_map.get(item[0], {}).get("score", 0.0)), -(hits_map.get(item[0], {}).get("hits_15m", 0))))

    ordered_apps = [("tg", "Telegram", "✈️"), *otp_apps]
    rows = []
    for i in range(0, len(ordered_apps), 2):
        row = []
        for code, name, em in ordered_apps[i:i + 2]:
            eid = app_icon_id(code)
            lbl = name if eid else f"{em} {name}"
            cb = "browse:tg" if code == "tg" else f"otp:svc:{code}:1:t"
            row.append(btn(lbl, cb=cb, style="primary", icon=eid or PACK_ICONS["phone"]))
        rows.append(row)

    # Surface surging live non-core service automatically if active right now
    core_codes = {"tg", "wa", "fb", "tt", "imo", "twilio"}
    trending = next((s for s in snap if s["code"] not in core_codes and s.get("hits_15m", 0) > 0), None)
    if trending:
        rows.append([btn(f"Trending: {trending['name']}", cb=f"otp:svc:{trending['code']}:1:t", style="success", icon=app_icon_id(trending["code"]) or PACK_ICONS["fire"])])

    rows.append([
        btn("Search Live Apps", cb="otp:ss", style="success", icon=ICONS["search"]),
        btn("Other Apps", cb="otp:all:1", style="primary", icon=PACK_ICONS["globe"]),
    ])
    rows.append([btn("Home", cb="menu:main", style="danger", icon=ICONS["back"])])
    return kb(rows)


def _catalog_hub_text(store_name: str, curr: str = "INR") -> str:
    snap = voltx.get_cached_catalog_snapshot()
    hits_map = {s["code"]: s for s in snap}
    fallback_rates = voltx.parse_app_prices(voltx.DEFAULT_APP_PRICES_STR, 8.0)

    otp_apps = [
        ("wa", "WhatsApp"),
        ("fb", "Facebook"),
        ("tt", "TikTok"),
        ("imo", "IMO"),
        ("twilio", "Twilio"),
    ]
    otp_apps.sort(key=lambda item: (-(hits_map.get(item[0], {}).get("score", 0.0)), -(hits_map.get(item[0], {}).get("hits_15m", 0))))

    tbl_rows: list[list[str]] = []
    for code, name in otp_apps:
        st = hits_map.get(code)
        p_inr = float(st["price_inr"]) if st and st.get("price_inr") else fallback_rates.get(code, 8.0)
        p_s = fx.fmt_price_short(p_inr, curr)
        h_n = int((st or {}).get("hits_15m") or 0)
        r_n = int((st or {}).get("range_count") or 0)
        app_ico = pe(app_icon_id(code) or "phone", "📱")
        stat_s = f"{pe('fire', '🔥')} <b>{h_n} hits</b>" if h_n else (f"<code>{r_n} routes</code>" if r_n else "Live")
        tbl_rows.append([f"{app_ico} <b>{esc(name)}</b>", f"<b>{p_s}</b>", stat_s])

    core_codes = {"tg", "wa", "fb", "tt", "imo", "twilio"}
    trending = next((s for s in snap if s["code"] not in core_codes and s.get("hits_15m", 0) > 0), None)
    trend_line = ""
    if trending:
        t_p = fx.fmt_price_short(float(trending.get("price_inr") or 8.0), curr)
        t_ico = pe(app_icon_id(trending["code"]) or "fire", "🔥")
        tbl_rows.append([f"{t_ico} <b>{esc(trending['name'])}</b>", f"<b>{t_p}</b>", f"{pe('fire', '🔥')} <b>{trending['hits_15m']} hits</b>"])
        trend_line = f"<br/>{pe('fire', '🔥')} <b>Trending</b>  ›  <b>{esc(trending['name'])}</b> ({t_p} · {trending['hits_15m']}h)"

    top_live = snap[0] if snap else None
    min_p, max_p = voltx.price_range_inr(snap, 8.0)
    rate_span = fx.fmt_money(min_p, curr) if abs(max_p - min_p) < 0.01 else f"{fx.fmt_money(min_p, curr)} – {fx.fmt_money(max_p, curr)}"
    fire_ico = pe("fire", "🔥")
    surge_app_ico = pe(app_icon_id(top_live["code"]) or "fire", "🔥") if top_live else fire_ico
    surge_line = (
        f"<br/>{pe('bolt', '⚡️')} <b>Live Surge</b>  ›  {surge_app_ico} <b>{esc(top_live['name'])}</b> ({fire_ico} {top_live['hits_15m']} hits / 15m)"
        if top_live and top_live.get("hits_15m")
        else ""
    )
    apps_tbl = rich_table(["App", "Rate", "Traffic"], tbl_rows, alignments=["left", "right", "right"])
    return (
        f"{card_head('fire', '🔥', store_name, 'CATALOG')}<br/>"
        f"{DIVIDER}"
        f"<blockquote>"
        f"{pe('telegram', '✈️')} <b>Telegram</b>  ›  Ready Sessions (Tier 1 / 2 / Vault) &amp; Live OTPs<br/>"
        f"{pe('phone', '📱')} <b>High-Traffic OTP</b>  ›  Auto-sorted (<b>{rate_span}</b>){surge_line}{trend_line}"
        f"</blockquote>"
        f"{apps_tbl}"
        f"{pe('bolt', '⚡️')} Select an app below or tap <b>Other Apps</b>:"
    )


async def cb_browse_start_msg(message: Message) -> None:
    uid = message.from_user.id
    clear_user_state(uid)
    from handlers.browse_otp import set_user_origin
    set_user_origin(uid, "browse:start")
    store_name, curr = await asyncio.gather(
        db.get_setting("store_name", "SGXCODEX Acc Store"),
        db.get_user_currency(uid),
    )
    await safe_send(message, _catalog_hub_text(store_name, curr), _catalog_hub_markup(curr))


@router.callback_query(F.data == "browse:start")
async def cb_browse_start(call: CallbackQuery) -> None:
    uid = call.from_user.id
    clear_user_state(uid)
    from handlers.browse_otp import set_user_origin
    set_user_origin(uid, "browse:start")
    store_name, curr = await asyncio.gather(
        db.get_setting("store_name", "SGXCODEX Acc Store"),
        db.get_user_currency(uid),
    )
    await edit_and_answer(call, _catalog_hub_text(store_name, curr), _catalog_hub_markup(curr))


@router.callback_query(F.data == "browse:tg")
async def cb_browse_tg(call: CallbackQuery) -> None:
    uid = call.from_user.id
    clear_user_state(uid)
    from handlers.browse_otp import set_user_origin
    set_user_origin(uid, "browse:tg")
    store_name = await db.get_setting("store_name", "SGXCODEX Acc Store")
    text = (
        f"{card_head('telegram', '✈️', store_name, 'TELEGRAM HUB')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{pe('bolt', '⚡️')} <b>Tier 1 · Budget</b> — High-volume cheap sessions\n"
        f"{pe('diamond', '💎')} <b>Tier 2 · Verified</b> — Higher trust + 24h freeze shield\n"
        f"{pe('box', '📦')} <b>Tier 3 · Vault</b> — Hand-checked in-house stock\n"
        f"{pe('phone', '📱')} <b>Telegram OTP</b> — Cheap virtual OTP numbers"
        f"</blockquote>\n"
        f"{pe('signal', '📶')} Pick a Telegram option below:"
    )
    await edit_and_answer(call, text, _server_menu_markup())


@router.callback_query(F.data.startswith("bcat:"))
async def cb_bcat(call: CallbackQuery) -> None:
    uid = call.from_user.id
    tier = call.data.split(":")[1]
    await _resolve_tier(uid, tier)

    if tier == "manual":
        await _render_country_list(call.message, uid, 1, call=call, explicit_tier=tier)
        return

    u = await db.get_user(uid)
    now = int(time.time())

    if tier == "cheap":
        if now - int(u["s1_terms_at"]) < 86400:
            await _render_country_list(call.message, uid, 1, call=call, explicit_tier=tier)
            return
        text = (
            f"{card_head('bolt', '⚡️', 'TIER 1 · BUDGET DROPS', 'TERMS')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>"
            f"<b>Origins:</b> Phishing · Stealer · Resale · Brute\n"
            f"<b>Risk:</b> High-risk accounts may log out, freeze, or miss OTPs.\n"
            f"<b>Policy:</b> Strict <b>no refund / no replacement</b> on Tier 1."
            f"</blockquote>\n"
            f"<i>Shown once every 24h. Tap below to continue.</i>"
        )
        markup = kb([
            [btn("Accept & Browse Tier 1", cb="bcat_ok:cheap", style="success", icon=PACK_ICONS["check"])],
            [btn("Go Back", cb="browse:tg", style="danger", icon=PACK_ICONS["cross"])],
        ])
        await edit_and_answer(call, text, markup)
        return

    if tier == "good":
        if now - int(u["s2_terms_at"]) < 86400:
            await _render_country_list(call.message, uid, 1, call=call, explicit_tier=tier)
            return
        text = (
            f"{card_head('diamond', '💎', 'TIER 2 · VERIFIED', '24H SHIELD')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>"
            f"<b>24h Freeze Shield:</b> Full refund if frozen within 24h (screen recording required).\n"
            f"<b>Logout Policy:</b> No auto-refund for logouts (24h proof reviewed by owner).\n"
            f"<b>Note:</b> Freezes after 24h are not covered."
            f"</blockquote>\n"
            f"<i>Shown once every 24h. Tap below to continue.</i>"
        )
        markup = kb([
            [btn("Accept & Browse Tier 2", cb="bcat_ok:good", style="success", icon=PACK_ICONS["check"])],
            [btn("Go Back", cb="browse:tg", style="danger", icon=PACK_ICONS["cross"])],
        ])
        await edit_and_answer(call, text, markup)
        return

    await _render_country_list(call.message, uid, 1, call=call)


@router.callback_query(F.data.startswith("bcat_ok:"))
async def cb_bcat_ok(call: CallbackQuery) -> None:
    uid = call.from_user.id
    tier = call.data.split(":")[1]
    await _resolve_tier(uid, tier)
    conn = await db.get_db()
    col = "s1_terms_at" if tier == "cheap" else "s2_terms_at"
    await conn.execute(f"UPDATE users SET {col} = ? WHERE user_id = ?", (int(time.time()), uid))
    await conn.commit()
    await _render_country_list(call.message, uid, 1, call=call, explicit_tier=tier)


@router.callback_query(F.data.startswith("cl:"))
async def cb_country_page(call: CallbackQuery) -> None:
    parts = call.data.split(":")
    page = int(parts[1])
    explicit_tier = parts[2] if len(parts) > 2 else None
    await _render_country_list(call.message, call.from_user.id, page, call=call, explicit_tier=explicit_tier)


@router.callback_query(F.data.startswith("browse_sort"))
async def cb_browse_sort(call: CallbackQuery) -> None:
    parts = call.data.split(":")
    explicit_tier = parts[1] if len(parts) > 1 else None
    tier = await _resolve_tier(call.from_user.id, explicit_tier)
    cur_sort = get_prefs(call.from_user.id)["sort"]
    text = f"{card_head('chart', '📊', 'SORT ORDER')}\n{DIVIDER}\nChoose country ordering:"
    opts = [("az", "A → Z"), ("price_asc", "Price: Low → High"), ("price_desc", "Price: High → Low")]
    rows = [
        [btn(f"[✓] {lbl}" if cur_sort == code else lbl, cb=f"sort_set:{code}:{tier}", style="primary", icon=ICONS["sort"])]
        for code, lbl in opts
    ]
    rows.append([btn("Regions", cb=f"cl:1:{tier}", style="success", icon=ICONS["back"])])
    await edit_and_answer(call, text, kb(rows))


@router.callback_query(F.data.startswith("sort_set:"))
async def cb_sort_set(call: CallbackQuery) -> None:
    parts = call.data.split(":")
    mode = parts[1]
    explicit_tier = parts[2] if len(parts) > 2 else None
    get_prefs(call.from_user.id)["sort"] = mode
    await _render_country_list(call.message, call.from_user.id, 1, call=call, answer_text="Sort updated.", explicit_tier=explicit_tier)


@router.callback_query(F.data.startswith("srch:start:"))
async def cb_tg_search(call: CallbackQuery) -> None:
    raw_arg = call.data.split(":")[2]
    explicit_tier = raw_arg if raw_arg in ("cheap", "good", "manual") else None
    tier = await _resolve_tier(call.from_user.id, explicit_tier)
    set_user_state(call.from_user.id, "tg_country_search", {"tier": tier})
    text = (
        f"{card_head('search', '🔎', 'FIND REGION')}\n{DIVIDER}\n"
        f"Type a country name, ISO code, or dial code:\n\n"
        f"<code>India</code>  ·  <code>IN</code>  ·  <code>+91</code>"
    )
    await edit_and_answer(call, text, kb([[btn("Regions", cb=f"cl:1:{tier}", style="success", icon=ICONS["back"])]]))


@router.callback_query(F.data.startswith("browse_filters"))
async def cb_browse_filters(call: CallbackQuery) -> None:
    parts = call.data.split(":")
    explicit_tier = parts[1] if len(parts) > 1 else None
    await _resolve_tier(call.from_user.id, explicit_tier)
    await _show_filters(call.message, call.from_user.id, "", call=call)


@router.callback_query(F.data.startswith("cy_filters:"))
async def cb_cy_filters(call: CallbackQuery) -> None:
    parts = call.data.split(":")
    cc = parts[1]
    explicit_tier = parts[2] if len(parts) > 2 else None
    await _resolve_tier(call.from_user.id, explicit_tier)
    await _show_filters(call.message, call.from_user.id, cc, call=call)


async def _show_filters(
    msg: Message,
    user_id: int,
    cc: str,
    call: Optional[CallbackQuery] = None,
    answer_text: Optional[str] = None,
) -> None:
    flt = get_prefs(user_id)["filters"]
    tier = await _resolve_tier(user_id)
    is_default = all((v == "any" if k != "keyword" else not v) for k, v in flt.items())
    tag = "Default" if is_default else "Active"
    kw = esc(flt["keyword"]) if flt["keyword"] else "—"
    spam_lbl = {
        "any": "Any",
        "free": "Spam Free",
        "no": "Spam Free",
        "blocked": "Spam Blocked",
        "yes": "Spam Blocked",
        "unknown": "Unknown",
    }.get(flt["spam"], flt["spam"].title())
    prem_lbl = {"any": "Any", "yes": "Premium Only", "no": "Non-Premium"}.get(flt["premium"], "Any")
    origin_lbl = {
        "any": "Any",
        "autoreg": "Autoreg",
        "self_registration": "Self Reg",
        "personal": "Personal",
        "phishing": "Phishing",
        "stealer": "Stealer",
        "resale": "Resale",
        "brute": "Brute",
        "manual": "Manual",
    }.get(flt["origin"], flt["origin"].title())
    email_lbl = {"any": "Any", "yes": "Required", "no": "No Email"}.get(flt["email"], "Any")

    text = (
        f"{card_head('gear', '⚙', 'SMART FILTERS', tag.upper())}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Spam', spam_lbl)}\n"
        f"{spec('Premium', prem_lbl)}\n"
        f"{spec('Origin', origin_lbl)}\n"
        f"{spec('Email', email_lbl)}\n"
        f"{spec('Keyword', kw)}"
        f"</blockquote>\n"
        f"<i>Filters apply automatically across all tiers.</i>"
    )
    back_cb = f"cy:{cc}:1:{tier}" if cc else f"cl:1:{tier}"
    rows = [
        [btn("Spam", cb=f"flt2:spam:{cc}", style="primary", icon=PACK_ICONS["alert"]), btn("Premium", cb=f"flt2:premium:{cc}", style="primary", icon=PACK_ICONS["star"])],
        [btn("Origin", cb=f"flt2:origin:{cc}", style="primary", icon=PACK_ICONS["tag"]), btn("Email", cb=f"flt2:email:{cc}", style="primary", icon=PACK_ICONS["mail"])],
        [btn("Keyword", cb=f"flt2:keyword:{cc}", style="primary", icon=ICONS["search"]), btn("Reset", cb=f"flt2:clear:{cc}", style="danger", icon=PACK_ICONS["refresh"])],
        [btn("Apply & Return", cb=back_cb, style="success", icon=ICONS["back"])],
    ]
    if call is not None:
        await edit_and_answer(call, text, kb(rows), answer_text)
    else:
        await safe_edit(msg, text, kb(rows))


@router.callback_query(F.data.startswith("flt2:"))
async def cb_filter_toggle(call: CallbackQuery) -> None:
    uid = call.from_user.id
    parts = call.data.split(":")
    action = parts[1]
    prefs = get_prefs(uid)
    flt = prefs["filters"]

    if action == "clear":
        cc = parts[2] if len(parts) > 2 else ""
        flt.update({"spam": "any", "premium": "any", "origin": "any", "email": "any", "keyword": ""})
        await _show_filters(call.message, uid, cc, call=call, answer_text="Filters reset.")
        return

    if action == "back":
        cc = parts[2] if len(parts) > 2 else ""
        clear_user_state(uid)
        await _show_filters(call.message, uid, cc, call=call)
        return

    if action == "spam":
        cc = parts[2] if len(parts) > 2 else ""
        cur = "free" if flt["spam"] == "no" else ("blocked" if flt["spam"] == "yes" else flt["spam"])
        cur_lbl = {"any": "Any", "free": "Spam Free", "blocked": "Spam Blocked", "unknown": "Unknown"}.get(cur, "Any")
        text = (
            f"{pe('alert', '❗️')} <b>{mbold('SPAM FILTER')}</b>\n\n"
            f"Current  :  {cur_lbl}\n\n"
            f"Spam Free  =  account has no spam ban\n"
            f"Spam Blocked  =  account is spam banned\n"
            f"Unknown  =  not yet checked"
        )
        opts = [
            ("any", "Any", PACK_ICONS["infinity"]),
            ("free", "Spam Free", PACK_ICONS["check"]),
            ("blocked", "Spam Blocked", PACK_ICONS["ban"]),
            ("unknown", "Unknown", PACK_ICONS["alert"]),
        ]
        rows = [
            [btn(f"[✓] {lbl}" if cur == code else lbl, cb=f"flt2:spam_set:{code}:{cc}", style="primary", icon=ico)]
            for code, lbl, ico in opts
        ]
        rows.append([btn("Filters", cb=f"flt2:back:{cc}", style="success", icon=ICONS["back"])])
        await edit_and_answer(call, text, kb(rows))
        return

    if action == "spam_set":
        val, cc = parts[2], parts[3]
        flt["spam"] = val
        await _show_filters(call.message, uid, cc, call=call, answer_text="Spam filter updated.")
        return

    if action == "premium":
        cc = parts[2] if len(parts) > 2 else ""
        cur = flt["premium"]
        cur_lbl = {"any": "Any", "yes": "Yes", "no": "No"}.get(cur, "Any")
        text = f"{pe('star', '⭐️')} <b>{mbold('PREMIUM FILTER')}</b>\n\nCurrent: {cur_lbl}"
        opts = [
            ("any", "Any", PACK_ICONS["infinity"]),
            ("yes", "Premium Only", PACK_ICONS["star"]),
            ("no", "Non-Premium", PACK_ICONS["user"]),
        ]
        rows = [
            [btn(f"[✓] {lbl}" if cur == code else lbl, cb=f"flt2:prem_set:{code}:{cc}", style="primary", icon=ico)]
            for code, lbl, ico in opts
        ]
        rows.append([btn("Filters", cb=f"flt2:back:{cc}", style="success", icon=ICONS["back"])])
        await edit_and_answer(call, text, kb(rows))
        return

    if action == "prem_set":
        val, cc = parts[2], parts[3]
        flt["premium"] = val
        await _show_filters(call.message, uid, cc, call=call, answer_text="Premium filter updated.")
        return

    if action == "origin":
        cc = parts[2] if len(parts) > 2 else ""
        cur = flt["origin"]
        tier = await _resolve_tier(uid)
        if tier == "cheap":
            opts = [("phishing", "Phishing"), ("stealer", "Stealer"), ("resale", "Resale"), ("brute", "Brute"), ("any", "Any")]
        elif tier == "good":
            opts = [("autoreg", "Autoreg"), ("self_registration", "Self Reg"), ("personal", "Personal"), ("any", "Any")]
        else:
            opts = [("autoreg", "Autoreg"), ("manual", "Manual"), ("resale", "Resale"), ("any", "Any")]
        text = f"{pe('tag', '🏷')} <b>{mbold('ORIGIN FILTER')}</b>\n\nCurrent: {cur.title()}"
        rows = [
            [btn(f"[✓] {lbl}" if cur == code else lbl, cb=f"flt2:origin_set:{code}:{cc}", style="primary", icon=PACK_ICONS["infinity"] if code == "any" else PACK_ICONS["tag"])]
            for code, lbl in opts
        ]
        rows.append([btn("Filters", cb=f"flt2:back:{cc}", style="success", icon=ICONS["back"])])
        await edit_and_answer(call, text, kb(rows))
        return

    if action == "origin_set":
        val, cc = parts[2], parts[3]
        flt["origin"] = val
        await _show_filters(call.message, uid, cc, call=call, answer_text="Origin filter updated.")
        return

    if action == "email":
        cc = parts[2] if len(parts) > 2 else ""
        opts = ["any", "yes", "no"]
        cur = flt.get("email", "any")
        flt["email"] = opts[(opts.index(cur) + 1) % len(opts)] if cur in opts else "any"
        await _show_filters(call.message, uid, cc, call=call, answer_text=f"Email: {flt['email'].title()}")
        return

    if action == "keyword":
        cc = parts[2] if len(parts) > 2 else ""
        set_user_state(uid, "tg_filter_kw", {"cc": cc})
        cur_kw = esc(flt["keyword"]) if flt["keyword"] else "—"
        await edit_and_answer(
            call,
            f"{pe('search', '🔎')} <b>{mbold('SEARCH KEYWORD')}</b>\n\nCurrent: {cur_kw}\n\nType a keyword to filter account titles, or tap Clear to remove.",
            kb([
                [btn("Clear Keyword", cb=f"flt2:kw_clear:{cc}", style="danger", icon=PACK_ICONS["trash"])],
                [btn("Back", cb=f"flt2:back:{cc}", style="success", icon=ICONS["back"])],
            ]),
        )
        return

    if action == "kw_clear":
        cc = parts[2] if len(parts) > 2 else ""
        clear_user_state(uid)
        flt["keyword"] = ""
        await _show_filters(call.message, uid, cc, call=call, answer_text="Keyword cleared.")
        return


@router.callback_query(F.data.startswith("cy:"))
async def cb_country_items(call: CallbackQuery) -> None:
    parts = call.data.split(":")
    cc, p_str = parts[1], parts[2]
    explicit_tier = parts[3] if len(parts) > 3 else None
    await _render_country_items(call.message, call.from_user.id, cc, int(p_str), call=call, explicit_tier=explicit_tier)


@router.callback_query(F.data.startswith("ad:"))
async def cb_account_detail(call: CallbackQuery) -> None:
    parts = call.data.split(":")
    item_id, cc, page_str = parts[1], parts[2], parts[3]
    explicit_tier = parts[4] if len(parts) > 4 else None
    tier = await _resolve_tier(call.from_user.id, explicit_tier)
    iso, cname, flag, dial = country_info(cc)
    curr = await db.get_user_currency(call.from_user.id)

    if item_id.startswith("m_"):
        mid = int(item_id[2:])
        conn = await db.get_db()
        cur = await conn.execute("SELECT * FROM manual_accounts WHERE id = ? AND status = 'available'", (mid,))
        r = await cur.fetchone()
        if not r:
            await call.answer("Account sold or unavailable.", show_alert=True)
            return
        price = float(r["price_inr"])
        p_disp = fx.fmt_money(price, curr, compact=True)
        created_ts = int(r["created_at"])
        uploaded_dt = datetime.fromtimestamp(created_ts, tz=timezone.utc).strftime("%d %b %Y")
        listed_s = f"{uploaded_dt} ({_age_str_ts(created_ts)})"
        prem_v = (pe("star", "⭐️") + " Yes") if r["premium"] else "No"
        chats_s = f"{r['channels_count']} Ch · {r['groups_count']} Grp · {r['admin_count']} Adm"
        text = (
            f"{card_head('user', '👤', 'ACCOUNT SPECS', f'VAULT #{mid}')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>"
            f"{spec('Region', f'{pe_flag(flag)} {esc(cname)} ({iso}{dial})')}\n"
            f"{spec('Price', f'<b>{p_disp}</b>')}\n"
            f"{spec('Origin', esc(r['origin']))}\n"
            f"{spec('Listed', listed_s)}\n"
            f"{spec('Active', esc(r['last_seen']))}\n"
            f"{spec('Premium', prem_v)}\n"
            f"{spec('Chats', chats_s)}\n"
            f"{spec('Spam', 'Yes' if r['spam'] else 'Clean')}\n"
            f"{spec('2FA', 'Yes' if r['twofa'] else 'No')}\n"
            f"{spec('Email', 'Yes' if r['has_email'] else 'No')}"
            f"</blockquote>"
        )
        markup = kb([
            [btn("Instant Buy", cb=f"buy:confirm:{item_id}:{price:.2f}:{tier}", style="success", icon=PACK_ICONS["check"])],
            [
                btn("Re-Check", cb=f"ad:{item_id}:{iso}:{page_str}:{tier}", style="primary", icon=PACK_ICONS["refresh"]),
                btn("Region", cb=f"cy:{iso}:{page_str}:{tier}", style="success", icon=ICONS["back"]),
            ],
        ])
        await edit_and_answer(call, text, markup)
        return

    try:
        it, health = await asyncio.gather(
            cheap_api.fetch_offer_detail(item_id),
            cheap_api.check_offer_health(item_id),
        )
        ok_stock, _ = cheap_api.is_health_in_stock(health)
        if not ok_stock:
            raise cheap_api.SupplierError("Already sold or gone", code="item_unavailable")
    except Exception:
        cheap_api.invalidate_offer(item_id, dead=True)
        await _render_country_items(
            call.message,
            call.from_user.id,
            iso,
            int(page_str) if page_str.isdigit() else 1,
            call=call,
            answer_text="Lot already sold — refreshed live stock!",
            explicit_tier=tier,
        )
        return

    pub_str = _fmt_date_iso(it["listed_at"])
    age_pub = _age_str_iso(it["listed_at"])
    last_seen = _age_str_iso(it["last_seen"]) if it["last_seen"] else f"{it['days_offline']}d ago"
    price = it["price_inr"]
    p_disp = fx.fmt_money(price, curr, compact=True)
    prem_str = f"Yes (Ends {esc(it['premium_until_date'])})" if (it["premium"] and it.get("premium_until_date")) else ("Yes" if it["premium"] else "No")
    spam_st = (it.get("spam_state") or "").lower()
    if spam_st in ("clean", "free"):
        spam_str = "Clean"
    elif spam_st == "temporary":
        spam_str = "Temporary"
    elif spam_st in ("blocked", "has"):
        spam_str = "Blocked"
    else:
        spam_str = "Blocked" if it["spam"] else "Clean"

    region_s = f"{pe_flag(it['flag'])} {esc(it['country_name'])} ({it['country_code']}{it['dial']})"
    prem_v = (pe("star", "⭐️") + " " + prem_str) if it["premium"] else prem_str
    chats_s = f"{it['channels']} Ch · {it['groups']} Grp · {it['admin']} Adm"
    sess_cnt = it.get("active_sessions")
    dev_str = f"<b>{sess_cnt}</b> {'device' if sess_cnt == 1 else 'devices'}" if sess_cnt is not None else "Unknown"
    text = (
        f"{card_head('user', '👤', 'ACCOUNT SPECS', f'#{item_id}')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Region', region_s)}\n"
        f"{spec('Price', f'<b>{p_disp}</b>')}\n"
        f"{spec('Origin', esc(it['origin']))}\n"
        f"{spec('Listed', f'{pub_str} ({age_pub})')}\n"
        f"{spec('Active', last_seen)}\n"
        f"{spec('Premium', prem_v)}\n"
        f"{spec('Chats', chats_s)}\n"
        f"{spec('Devices', dev_str)}\n"
        f"{spec('Spam', spam_str)}\n"
        f"{spec('2FA', 'Yes' if it['twofa'] else 'No')}\n"
        f"{spec('Email', 'Yes' if it['has_email'] else 'No')}"
        f"</blockquote>"
    )
    markup = kb([
        [btn("Instant Buy", cb=f"buy:confirm:{item_id}:{price:.2f}:{tier}", style="success", icon=PACK_ICONS["check"])],
        [
            btn("Re-Check", cb=f"ad:{item_id}:{iso}:{page_str}:{tier}", style="primary", icon=PACK_ICONS["refresh"]),
            btn("Region", cb=f"cy:{iso}:{page_str}:{tier}", style="success", icon=ICONS["back"]),
        ],
    ])
    await edit_and_answer(call, text, markup)


async def _show_insufficient_balance(msg: Message, need: float, have: float, back_cb: str, curr: str = "INR", call: Optional[CallbackQuery] = None) -> None:
    short = max(0.0, need - have)
    text = (
        f"{card_head('alert', '❗️', 'LOW WALLET BALANCE')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Required', f'<b>{fx.fmt_money(need, curr)}</b>')}\n"
        f"{spec('Available', f'<code>{fx.fmt_money(have, curr)}</code>')}\n"
        f"{spec('Shortfall', f'<b>{fx.fmt_money(short, curr)}</b>')}"
        f"</blockquote>\n"
        f"{pe('money', '💰')} Top up your wallet to unlock instant checkout."
    )
    markup = kb([[
        btn("Deposit Funds", cb="wal:main", style="primary", icon=ICONS["wallet"]),
        btn("Back", cb=back_cb, style="success", icon=ICONS["back"]),
    ]])
    if call is not None:
        await edit_and_answer(call, text, markup)
    else:
        await safe_edit(msg, text, markup)


@router.callback_query(F.data.startswith("buy:confirm:"))
async def cb_buy_confirm(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    lock = _user_buy_lock(uid)
    if lock.locked():
        await call.answer("Purchase already in progress...", show_alert=True)
        return

    async with lock:
        parts = call.data.split(":")
        item_id, price_str = parts[2], parts[3]
        explicit_tier = parts[4] if len(parts) > 4 else None
        tier = await _resolve_tier(uid, explicit_tier)
        u, curr = await asyncio.gather(db.get_user(uid), db.get_user_currency(uid))
        bal = float(u["balance"])
        expected_price = float(price_str)

        if bal < expected_price:
            await _show_insufficient_balance(call.message, expected_price, bal, "menu:main", curr=curr, call=call)
            return

        if item_id.startswith("m_"):
            mid = int(item_id[2:])
            conn = await db.get_db()
            cur = await conn.execute("SELECT * FROM manual_accounts WHERE id = ? AND status = 'available'", (mid,))
            r = await cur.fetchone()
            if not r:
                await call.answer("Sorry, this account was just sold!", show_alert=True)
                return
            price = float(r["price_inr"])
            if bal < price:
                await _show_insufficient_balance(call.message, price, bal, f"cy:{r['country_code']}:1:manual", curr=curr, call=call)
                return
            ok = await db.adjust_balance(uid, -price, "purchase", "tg_manual", item_id, add_spent=price)
            if not ok:
                await _show_insufficient_balance(call.message, price, bal, f"cy:{r['country_code']}:1:manual", curr=curr, call=call)
                return
            await conn.execute("UPDATE manual_accounts SET status = 'sold', buyer_id = ? WHERE id = ?", (uid, mid))
            sess_str = tg_sessions.extract_string_session(r["login_data"]) or ""
            phone_m = ""
            pw_m = "None"
            for ln in (r["login_data"] or "").splitlines():
                if ln.lower().startswith("phone:"):
                    phone_m = ln.split(":", 1)[1].strip()
                elif ln.lower().startswith("2fa"):
                    pw_m = ln.split(":", 1)[1].strip()
            m_meta = json.dumps({"session": sess_str, "phone": phone_m, "password": pw_m}) if sess_str else ""
            display_creds = f"Phone: {phone_m}\n2FA Password: {pw_m}" if (sess_str and phone_m) else r["login_data"]
            cur_o = await conn.execute(
                "INSERT INTO orders(user_id, category, country_code, country_name, item_ref, price_inr, status, delivery_data, meta_json, created_at) VALUES (?, 'Telegram (Server 3)', ?, ?, ?, ?, 'completed', ?, ?, ?)",
                (uid, r["country_code"], r["country_name"], item_id, price, r["login_data"], m_meta, int(time.time())),
            )
            oid = cur_o.lastrowid
            await conn.commit()

            await post_sale_log(
                bot=bot,
                order_label=str(oid),
                server_label="Server 3",
                country_label=f"{r['country_name']} ({r['country_code']}{r['dial_code']})",
                phone_raw=phone_m or r["login_data"],
                amount_inr=price,
                buyer_id=uid,
                is_whatsapp=False,
            )

            text = (
                f"{pe('check', '✅')} <b>{mbold('PURCHASE SUCCESSFUL')}</b>\n"
                f"{DIVIDER}\n"
                f"Order ID  :  <code>#{oid}</code>\n"
                f"Country   :  {pe_flag(r['flag'])} {esc(r['country_name'])}\n"
                f"Price     :  <b>{fx.fmt_money(price, curr)}</b>\n"
                f"{DIVIDER}\n"
                f"<b>Account Credentials / Login Data:</b>\n"
                f"<code>{esc(display_creds)}</code>"
            )
            m_rows = []
            if sess_str:
                m_rows.append([
                    btn("Get OTP Code", cb=f"ord:otp:{oid}", style="success", icon=PACK_ICONS["bolt"]),
                    btn("Download Session", cb=f"ord:sess:{oid}", style="primary", icon=PACK_ICONS["folder"]),
                ])
            m_rows.append([
                btn("My Orders", cb="ord:list:0:1", style="primary", icon=ICONS["orders"]),
                btn("Main Menu", cb="menu:main", style="success", icon=ICONS["back"]),
            ])
            await edit_and_answer(call, text, kb(m_rows), answer_text="Order completed!")
            return

        # cheap-api live purchase
        try:
            it = await cheap_api.fetch_offer_detail(item_id, force=True)
        except Exception as e:
            cheap_api.invalidate_offer(item_id, dead=True)
            await edit_and_answer(
                call,
                f"{pe('cross', '❌')} <b>{mbold('UNAVAILABLE')}</b>\n\n<i>{esc(e)}</i>",
                kb([[btn("Browse Stock", cb=f"cl:1:{tier}", style="primary", icon=ICONS["browse"]), btn("Main Menu", cb="menu:main", style="success", icon=ICONS["back"])]]),
            )
            return

        price = it["price_inr"]
        if bal < price:
            await _show_insufficient_balance(call.message, price, bal, f"cy:{it['country_code']}:1:{tier}", curr=curr, call=call)
            return

        await edit_and_answer(
            call,
            f"{pe('clock', '⏳')} <b>{mbold('BUYING ACCOUNT...')}</b>\n\n"
            f"Country : {pe_flag(it['flag'])} {esc(it['country_name'])}\n"
            f"Offer   : <code>{esc(item_id)}</code>\n"
            f"Price   : <b>{fx.fmt_money(price, curr)}</b>",
            None,
        )

        ok = await db.adjust_balance(uid, -price, "purchase", f"tg_{tier}", item_id, add_spent=price)
        if not ok:
            await _show_insufficient_balance(call.message, price, bal, f"cy:{it['country_code']}:1:{tier}", curr=curr)
            return

        try:
            bought = await cheap_api.place_order(item_id, uid, max_base_price=it["base_price_inr"])
        except Exception as buy_err:
            await db.adjust_balance(uid, price, "refund", "supplier_fail", item_id, add_spent=-price)
            asyncio.create_task(
                post_refund_log(
                    bot=bot,
                    order_label=f"TG-{item_id}",
                    server_label=f"Telegram ({tier})",
                    country_label=f"{it['country_name']} ({it['country_code']}{it['dial']})",
                    phone_raw="Account",
                    amount_inr=price,
                    buyer_id=uid,
                    reason="Account unavailable / supplier failed",
                    svc_code="tg",
                )
            )
            err_s = str(buy_err)
            err_l = err_s.lower()
            err_code = str(getattr(buy_err, "code", "") or "").lower()
            if err_code == "order_cooldown" or "cooldown" in err_l or "wait karo" in err_l:
                tip = "Supplier rate limit cooldown (1 account / 30s) — wait a few seconds and retry."
            elif cheap_api.is_unavailable_error(buy_err) or any(k in err_l for k in ("sold", "removed", "deleted", "not available", "unavailable", "healthy", "conflict")):
                cheap_api.invalidate_offer(item_id, dead=True)
                tip = "Account was sold or removed by supplier — pick another lot."
            elif "max_price" in err_l:
                cheap_api.invalidate_offer(item_id, dead=False)
                tip = "Price changed upstream — refresh the country list and pick again."
            elif "balance is back" not in err_l and any(k in err_l for k in ("insufficient", "low balance", "not enough", "top up", "add funds", "credit")):
                tip = "Supplier API balance low — contact support."
            else:
                tip = "Please try another account."
            await safe_edit(
                call.message,
                f"{pe('cross', '❌')} <b>{mbold('PURCHASE FAILED')}</b>\n\n"
                f"<i>{esc(err_s)}</i>\n\n"
                f"{pe('info', '💡')} {tip}\n\n"
                f"{pe('money', '💰')} <b>{fx.fmt_money(price, curr)}</b> refunded to your wallet.",
                kb([[
                    btn("Same Country", cb=f"cy:{it['country_code']}:1:{tier}", style="primary", icon=flag_icon_id(it["flag"]) or None),
                    btn("Back", cb=f"cl:1:{tier}", style="success", icon=ICONS["back"]),
                ]]),
            )
            return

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

        tier_lbl = "API  ·  Server 1" if tier == "cheap" else "API  ·  Server 2"
        conn = await db.get_db()
        cur_o = await conn.execute(
            "INSERT INTO orders(user_id, category, country_code, country_name, item_ref, price_inr, status, delivery_data, meta_json, created_at) VALUES (?, ?, ?, ?, ?, ?, 'completed', ?, ?, ?)",
            (uid, f"Telegram ({tier})", it["country_code"], it["country_name"], item_id, price, delivery, meta, int(time.time())),
        )
        oid = cur_o.lastrowid
        await conn.commit()

        await post_sale_log(
            bot=bot,
            order_label=str(oid),
            server_label=tier_lbl,
            country_label=f"{it['country_name']} ({it['country_code']}{it['dial']})",
            phone_raw=phone,
            amount_inr=price,
            buyer_id=uid,
            is_whatsapp=False,
        )

        text = (
            f"{pe('check', '✅')} <b>{mbold('PURCHASE SUCCESSFUL')}</b>\n"
            f"{DIVIDER}\n"
            f"Order ID  :  <code>#{oid}</code>\n"
            f"Country   :  {pe_flag(it['flag'])} {esc(it['country_name'])}\n"
            f"Phone     :  <code>{esc(phone)}</code>\n"
            f"2FA Pass  :  <code>{esc(pw)}</code>\n"
            f"Price     :  <b>{fx.fmt_money(price, curr)}</b>\n"
            f"{DIVIDER}\n"
            f"<blockquote>{pe('bolt', '⚡️')} Enter the phone number in Telegram, request the login code, then tap <b>Get OTP Code</b> below.</blockquote>"
        )
        markup = kb([
            [
                btn("Get OTP Code", cb=f"ord:otp:{oid}", style="success", icon=PACK_ICONS["bolt"]),
                btn("Download Session", cb=f"ord:sess:{oid}", style="primary", icon=PACK_ICONS["folder"]),
            ],
            [
                btn("My Orders", cb="ord:list:0:1", style="primary", icon=ICONS["orders"]),
                btn("Main Menu", cb="menu:main", style="success", icon=ICONS["back"]),
            ],
        ])
        await safe_edit(call.message, text, markup)

        # Auto-deliver session file immediately if available
        if sup_oid:
            try:
                raw_bytes, fname = await cheap_api.download_order_session(sup_oid)
                await call.message.answer_document(
                    BufferedInputFile(raw_bytes, filename=fname),
                    caption=f"{pe('folder', '📁')} Session file for Order <code>#{oid}</code> · <code>{esc(phone)}</code>",
                    parse_mode="HTML",
                )
            except Exception:
                pass


@router.callback_query(F.data.startswith("ord:otp:"))
async def cb_order_otp(call: CallbackQuery) -> None:
    uid = call.from_user.id
    oid = int(call.data.split(":")[2])
    conn = await db.get_db()
    cur = await conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?", (oid, uid))
    o = await cur.fetchone()
    if not o:
        await call.answer("Order not found.", show_alert=True)
        return
    meta = json.loads(o["meta_json"] or "{}")
    sup_oid = meta.get("supplier_order_id")
    sess_str = meta.get("session") or tg_sessions.extract_string_session(o["delivery_data"] or "")
    if not sup_oid and not sess_str:
        await call.answer("OTP polling is only for API or session orders.", show_alert=True)
        return

    await call.answer("Checking for OTP...")
    meta, _, valid_sess = await cheap_api.ensure_order_credentials(conn, o)
    sup_oid = meta.get("supplier_order_id")
    phone = str(meta.get("phone") or "").strip()
    pw = str(meta.get("password") or "None").strip()

    res = {"ok": False, "message": "No OTP yet."}
    if valid_sess:
        res = await tg_sessions.read_otp_from_session(valid_sess, wait_sec=12)
    if not res.get("ok") and sup_oid:
        res = await cheap_api.get_order_otp(sup_oid, wait=18)

    if res.get("ok"):
        code = res["code"]
        await safe_send(
            call.message,
            f"{pe('bolt', '🔑')} <b>LOGIN CODE (Order #{oid})</b>\n"
            f"{DIVIDER}\n"
            f"Phone : <code>{esc(phone)}</code>\n"
            f"OTP   : <code>{esc(code)}</code>\n"
            f"2FA   : <code>{esc(pw)}</code>",
        )
    else:
        await safe_send(
            call.message,
            f"{pe('clock', '⏳')} {esc(res.get('message', 'No OTP yet. Try again in 10s.'))}",
            kb([[btn("Refresh OTP", cb=f"ord:otp:{oid}", style="success", icon=PACK_ICONS["refresh"])]]),
        )


@router.callback_query(F.data.startswith("ord:sess:"))
async def cb_order_session(call: CallbackQuery) -> None:
    uid = call.from_user.id
    oid = int(call.data.split(":")[2])
    conn = await db.get_db()
    cur = await conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?", (oid, uid))
    o = await cur.fetchone()
    if not o:
        await call.answer("Order not found.", show_alert=True)
        return
    meta = json.loads(o["meta_json"] or "{}")
    sup_oid = meta.get("supplier_order_id")
    sess_str = meta.get("session") or tg_sessions.extract_string_session(o["delivery_data"] or "")
    if not sup_oid and not sess_str:
        await call.answer("No session file for this order.", show_alert=True)
        return
    try:
        if sup_oid:
            raw_bytes, fname = await cheap_api.download_order_session(sup_oid)
        else:
            raw_bytes = sess_str.encode("utf-8")
            fname = f"order_{oid}_string_session.txt"
        await call.message.answer_document(
            BufferedInputFile(raw_bytes, filename=fname),
            caption=f"{pe('folder', '📁')} Session file for Order <code>#{oid}</code>",
            parse_mode="HTML",
        )
        await call.answer("Session sent!")
    except Exception as e:
        await call.answer(f"Session error: {e}", show_alert=True)


@router.callback_query(F.data.startswith("bk:s:"))
async def cb_bulk_start(call: CallbackQuery) -> None:
    uid = call.from_user.id
    parts = call.data.split(":")
    cc = parts[2]
    explicit_tier = parts[3] if len(parts) > 3 else None
    tier = await _resolve_tier(uid, explicit_tier)
    prefs = get_prefs(uid)
    iso, cname, flag, _ = country_info(cc)
    u, curr = await asyncio.gather(db.get_user(uid), db.get_user_currency(uid))
    bal = float(u["balance"])

    tier_title = {
        "cheap": "ꜱᴇʀᴠᴇʀ 1  ·  ᴄʜᴇᴀᴘ ᴀᴄᴄᴏᴜɴᴛꜱ",
        "good": "ꜱᴇʀᴠᴇʀ 2  ·  ɢᴏᴏᴅ ǫᴜᴀʟɪᴛʏ",
        "manual": "ꜱᴇʀᴠᴇʀ 3  ·  ᴍᴀɴᴜᴀʟʟʏ ᴀᴅᴅᴇᴅ",
    }.get(tier, "ꜱᴇʀᴠᴇʀ 2  ·  ɢᴏᴏᴅ ǫᴜᴀʟɪᴛʏ")

    set_user_state(uid, "tg_bulk_qty", {"cc": iso, "tier": tier})
    text = (
        f"{pe('box', '📦')} <b>{mbold('BULK BUY')}</b>\n"
        f"<i>{tier_title}</i>\n"
        f"{DIVIDER}\n"
        f"<blockquote>Country   :  {pe_flag(flag)} {esc(cname)}\n"
        f"Balance   :  {fx.fmt_money(bal, curr)}\n"
        f"Filters   :  {('None' if prefs['filters']['spam'] == 'any' else 'Custom')}</blockquote>\n\n"
        f"How many accounts do you want to buy?\n\n"
        f"Tap a quick-select button below, or <b>type any number from 1 to 15</b> and send it."
    )
    markup = kb([
        [btn("3", cb="bk:q:3", style="danger"), btn("7", cb="bk:q:7", style="danger"), btn("15", cb="bk:q:15", style="danger")],
        [btn("Back", cb=f"bk:x:{iso}:{tier}", style="success", icon=ICONS["back"])],
    ])
    await edit_and_answer(call, text, markup)


@router.callback_query(F.data.startswith("bk:x:"))
async def cb_bulk_back(call: CallbackQuery) -> None:
    clear_user_state(call.from_user.id)
    parts = call.data.split(":")
    cc = parts[2]
    explicit_tier = parts[3] if len(parts) > 3 else None
    await _render_country_items(call.message, call.from_user.id, cc, 1, call=call, explicit_tier=explicit_tier)


async def _execute_bulk_buy(target: Message, bot: Bot, user_id: int, cc: str, qty: int, edit: bool, explicit_tier: Optional[str] = None) -> None:
    clear_user_state(user_id)
    tier = await _resolve_tier(user_id, explicit_tier)
    prefs = get_prefs(user_id)
    iso, cname, flag, dial = country_info(cc)
    u, curr = await asyncio.gather(db.get_user(user_id), db.get_user_currency(user_id))
    bal = float(u["balance"])

    if tier == "manual":
        conn = await db.get_db()
        cur = await conn.execute(
            "SELECT * FROM manual_accounts WHERE status = 'available' AND UPPER(country_code) = ? ORDER BY price_inr ASC LIMIT ?",
            (iso, qty),
        )
        rows = await cur.fetchall()
        if len(rows) < qty:
            msg_txt = f"{pe('cross', '❌')} Only {len(rows)} account(s) available in {pe_flag(flag)} {esc(cname)}."
            markup = kb([[btn("Back", cb=f"cy:{iso}:1:{tier}", style="success", icon=ICONS["back"])]])
            await (safe_edit(target, msg_txt, markup) if edit else safe_send(target, msg_txt, markup))
            return
        total = sum(float(r["price_inr"]) for r in rows)
        if bal < total:
            await (
                _show_insufficient_balance(target, total, bal, f"cy:{iso}:1:{tier}", curr=curr)
                if edit else
                safe_send(
                    target,
                    f"{pe('alert', '❗️')} <b>{mbold('INSUFFICIENT BALANCE')}</b>\n\n"
                    f"<code>Insufficient balance. Need {fx.fmt_money(total, curr)}, have {fx.fmt_money(bal, curr)}.</code>\n\n"
                    f"<blockquote>{pe('money', '💰')} Please top up your wallet to continue.</blockquote>",
                    kb([[btn("Wallet", cb="wal:main", style="primary", icon=ICONS["wallet"]), btn("Back", cb=f"cy:{iso}:1:{tier}", style="success", icon=ICONS["back"])]]),
                )
            )
            return

        await db.adjust_balance(user_id, -total, "purchase", "tg_manual_bulk", f"{iso}x{qty}", add_spent=total)
        deliveries = []
        for r in rows:
            await conn.execute("UPDATE manual_accounts SET status = 'sold', buyer_id = ? WHERE id = ?", (user_id, r["id"]))
            deliveries.append(r["login_data"])
        joined = "\n".join(deliveries)
        cur_o = await conn.execute(
            "INSERT INTO orders(user_id, category, country_code, country_name, item_ref, price_inr, status, delivery_data, created_at) VALUES (?, 'Telegram Bulk (Server 3)', ?, ?, ?, ?, 'completed', ?, ?)",
            (user_id, iso, cname, f"bulk:{qty}", total, joined, int(time.time())),
        )
        oid = cur_o.lastrowid
        await conn.commit()

        await post_sale_log(
            bot=bot,
            order_label=str(oid),
            server_label=f"Server 3 · Bulk x{qty}",
            country_label=f"{cname} ({iso}{dial})",
            phone_raw=deliveries[0],
            amount_inr=total,
            buyer_id=user_id,
            is_whatsapp=False,
        )

        out_txt = (
            f"{pe('check', '✅')} <b>{mbold('BULK PURCHASE COMPLETE')}</b>\n{DIVIDER}\n"
            f"Order ID : <code>#{oid}</code>  |  Qty: <b>{qty}</b>\n"
            f"Total    : <b>{fx.fmt_money(total, curr)}</b>\n{DIVIDER}\n"
            f"<code>{esc(joined)}</code>"
        )
        markup = kb([[btn("My Orders", cb="ord:list:0:1", style="primary", icon=ICONS["orders"]), btn("Main Menu", cb="menu:main", style="success", icon=ICONS["back"])]])
        await (safe_edit(target, out_txt, markup) if edit else safe_send(target, out_txt, markup))
        return

    # API Bulk buy
    try:
        res = await cheap_api.fetch_country_offers(tier, iso, 1, prefs["filters"], per_page=max(16, qty))
        items = res["items"][:qty]
        if len(items) < qty:
            msg_txt = f"{pe('cross', '❌')} Only {len(items)} account(s) available right now for {pe_flag(flag)} {esc(cname)}."
            markup = kb([[btn("Back", cb=f"cy:{iso}:1:{tier}", style="success", icon=ICONS["back"])]])
            await (safe_edit(target, msg_txt, markup) if edit else safe_send(target, msg_txt, markup))
            return
        total_est = sum(i["price_inr"] for i in items)
        if bal < total_est:
            await (
                _show_insufficient_balance(target, total_est, bal, f"cy:{iso}:1:{tier}", curr=curr)
                if edit else
                safe_send(
                    target,
                    f"{pe('alert', '❗️')} <b>{mbold('INSUFFICIENT BALANCE')}</b>\n\n"
                    f"<code>Insufficient balance. Need {fx.fmt_money(total_est, curr)}, have {fx.fmt_money(bal, curr)}.</code>\n\n"
                    f"<blockquote>{pe('money', '💰')} Please top up your wallet to continue.</blockquote>",
                    kb([[btn("Wallet", cb="wal:main", style="primary", icon=ICONS["wallet"]), btn("Back", cb=f"cy:{iso}:1:{tier}", style="success", icon=ICONS["back"])]]),
                )
            )
            return

        bought_lines = []
        spent_actual = 0.0
        refunded_amt = 0.0
        refunded_cnt = 0
        for it in items:
            ok = await db.adjust_balance(user_id, -it["price_inr"], "purchase", f"tg_{tier}", it["item_id"], add_spent=it["price_inr"])
            if not ok:
                break
            try:
                b = await cheap_api.place_order(it["item_id"], user_id, max_base_price=it["base_price_inr"])
                spent_actual += it["price_inr"]
                bought_lines.append(f"{b['phone']} | 2FA: {b['password'] or 'None'} | Order: {b['order_no']}")
            except Exception:
                await db.adjust_balance(user_id, it["price_inr"], "refund", "supplier_bulk_fail", it["item_id"], add_spent=-it["price_inr"])
                refunded_amt += it["price_inr"]
                refunded_cnt += 1

        if refunded_cnt > 0:
            asyncio.create_task(
                post_refund_log(
                    bot=bot,
                    order_label=f"Bulk-{iso}",
                    server_label=f"Telegram Bulk ({tier}) x{refunded_cnt}",
                    country_label=f"{cname} ({iso}{dial})",
                    phone_raw="Bulk Items",
                    amount_inr=refunded_amt,
                    buyer_id=user_id,
                    reason="Supplier bulk item(s) unavailable",
                    svc_code="tg",
                )
            )

        if not bought_lines:
            msg_txt = f"{pe('cross', '❌')} Could not complete bulk purchase. All funds safe."
            markup = kb([[btn("Back", cb=f"cy:{iso}:1:{tier}", style="success", icon=ICONS["back"])]])
            await (safe_edit(target, msg_txt, markup) if edit else safe_send(target, msg_txt, markup))
            return

        joined = "\n".join(bought_lines)
        conn = await db.get_db()
        cur_o = await conn.execute(
            "INSERT INTO orders(user_id, category, country_code, country_name, item_ref, price_inr, status, delivery_data, created_at) VALUES (?, ?, ?, ?, ?, ?, 'completed', ?, ?)",
            (user_id, f"Telegram Bulk ({tier})", iso, cname, f"bulk:{len(bought_lines)}", spent_actual, joined, int(time.time())),
        )
        oid = cur_o.lastrowid
        await conn.commit()

        tier_lbl = "API  ·  Server 1" if tier == "cheap" else "API  ·  Server 2"
        await post_sale_log(
            bot=bot,
            order_label=str(oid),
            server_label=f"{tier_lbl} · Bulk x{len(bought_lines)}",
            country_label=f"{cname} ({iso}{dial})",
            phone_raw=bought_lines[0],
            amount_inr=spent_actual,
            buyer_id=user_id,
            is_whatsapp=False,
        )

        out_txt = (
            f"{pe('check', '✅')} <b>{mbold('BULK PURCHASE COMPLETE')}</b>\n{DIVIDER}\n"
            f"Order ID : <code>#{oid}</code>  |  Bought: <b>{len(bought_lines)}</b>\n"
            f"Total    : <b>{fx.fmt_money(spent_actual, curr)}</b>\n{DIVIDER}\n"
            f"<code>{esc(joined)}</code>"
        )
        markup = kb([[btn("My Orders", cb="ord:list:0:1", style="primary", icon=ICONS["orders"]), btn("Main Menu", cb="menu:main", style="success", icon=ICONS["back"])]])
        await (safe_edit(target, out_txt, markup) if edit else safe_send(target, out_txt, markup))
    except Exception as e:
        msg_txt = f"{pe('warning', '⚠️')} Bulk buy error: <code>{esc(e)}</code>"
        markup = kb([[btn("Back", cb=f"cy:{iso}:1:{tier}", style="success", icon=ICONS["back"])]])
        await (safe_edit(target, msg_txt, markup) if edit else safe_send(target, msg_txt, markup))


@router.callback_query(F.data.startswith("bk:q:"))
async def cb_bulk_qty(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    qty = int(call.data.split(":")[2])
    from handlers.state import get_user_state
    st = get_user_state(uid)
    cc = st["data"].get("cc", "IN") if st else "IN"
    b_tier = st["data"].get("tier") if st else None
    await _execute_bulk_buy(call.message, bot, uid, cc, qty, edit=True, explicit_tier=b_tier)
    await call.answer()


async def handle_tg_text(message: Message, bot: Bot, state: dict) -> bool:
    uid = message.from_user.id
    mode = state["mode"]
    raw = (message.text or "").strip()

    if mode == "tg_country_search":
        explicit_tier = state["data"].get("tier")
        clear_user_state(uid)
        tier = await _resolve_tier(uid, explicit_tier)
        prefs = get_prefs(uid)
        try:
            countries = await (_fetch_manual_countries(prefs["filters"]) if tier == "manual" else cheap_api.fetch_countries(tier, prefs["filters"], prefs["sort"]))
        except Exception as e:
            await safe_send(message, f"{pe('warning', '⚠️')} Error: <code>{esc(e)}</code>", kb([[btn("Back", cb="browse:tg", style="success", icon=ICONS["back"])]]))
            return True
        matched = [c for c in countries if matches_country_query(c["code"], raw)]
        if not matched:
            await safe_send(
                message,
                f"No countries matched <code>{esc(raw)}</code>.",
                kb([[btn("Try Again", cb=f"srch:start:{tier}", style="primary", icon=ICONS["search"]), btn("Back", cb="browse:tg", style="success", icon=ICONS["back"])]]),
            )
            return True
        rows = []
        shown = matched[:16]
        curr = await db.get_user_currency(uid)
        tbl = rich_table(
            ["Region", "From", "Stock"],
            [
                [
                    f"{pe_flag(c['flag'])} <code>{c['code']}{c['dial']}</code>",
                    f"<b>{fx.fmt_money(c['min_price_inr'], curr, compact=True)}</b>",
                    f"<code>{c['stock']}</code>",
                ]
                for c in shown
            ],
            alignments=["left", "right", "right"],
        )
        for i in range(0, len(shown), 2):
            row = []
            for c in shown[i:i + 2]:
                f_eid = flag_icon_id(c["flag"])
                lbl = f"{c['code']}{c['dial']}" if f_eid else f"{c['flag']} {c['code']}{c['dial']}"
                row.append(btn(lbl, cb=f"cy:{c['code']}:1:{tier}", style="primary", icon=f_eid or None))
            rows.append(row)
        rows.append([btn("Regions", cb=f"cl:1:{tier}", style="success", icon=ICONS["back"])])
        await safe_send(message, f"<b>{mbold('SEARCH RESULTS')}</b><br/>{DIVIDER}<br/>Matches for <code>{esc(raw)}</code>:{tbl}", kb(rows))
        return True

    if mode == "tg_filter_kw":
        cc = state["data"].get("cc", "")
        clear_user_state(uid)
        tier = await _resolve_tier(uid)
        get_prefs(uid)["filters"]["keyword"] = "" if raw == "-" else raw
        await safe_send(
            message,
            f"{pe('check', '✅')} Keyword filter updated to: <code>{esc(get_prefs(uid)['filters']['keyword'] or 'None')}</code>",
            kb([[btn("Back to Browse", cb=f"cy:{cc}:1:{tier}" if cc else f"cl:1:{tier}", style="success", icon=ICONS["back"])]]),
        )
        return True

    if mode == "tg_bulk_qty":
        if not raw.isdigit() or not (1 <= int(raw) <= 15):
            await safe_send(message, f"{pe('cross', '❌')} Please enter a number between <b>1</b> and <b>15</b>.")
            return True
        cc = state["data"].get("cc", "IN")
        b_tier = state["data"].get("tier")
        await _execute_bulk_buy(message, bot, uid, cc, int(raw), edit=False, explicit_tier=b_tier)
        return True

    return False
