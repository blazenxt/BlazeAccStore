import asyncio
import re
import time
from typing import Optional
from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, Message

import db
from handlers.state import clear_user_state, set_user_state
from services import fx, voltx
from services.logs import post_sale_log
from services.premium_emojis import PACK_ICONS, app_icon_id, flag_icon_id
from ui import DIVIDER, ICONS, btn, card_head, edit_and_answer, esc, kb, mask_phone, mbold, pe, pe_flag, safe_answer, safe_edit, safe_send, spec

router = Router()

COUNTRIES_PER_PAGE = 20
SERVICES_PER_PAGE = 20
MAX_SWAPS_PER_ORDER = 15

_active_otp_tasks: dict[int, asyncio.Task] = {}
# otp_oid -> {seen_ids, alloc_ms, no_plus, national, candidate_rids, swaps, last_swap_ts, operator}
_live_sessions: dict[int, dict] = {}


def _sort_label(sort_dir: str) -> str:
    return {"t": "Top Traffic", "a": "A → Z"}.get(sort_dir, "Top Traffic")


def _digits_only(s: str) -> str:
    return re.sub(r"[^0-9]", "", s or "")


async def _show_voltx_error(call: CallbackQuery, err: Exception, back_cb: str = "otp:home") -> None:
    msg = str(err)
    is_owner = await db.is_owner(call.from_user.id)
    if getattr(err, "code", "") == "VOLTX_KEY_MISSING" or "VOLTX_KEY_MISSING" in msg:
        txt = (
            f"{card_head('lock', '🔑', 'OTP SERVICE PAUSED')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>"
            f"{pe('warning', '⚠️')} Live OTP service is not configured yet.\n"
            f"Please ask an owner to set the OTP API key in Control Center."
            f"</blockquote>"
        )
        rows = []
        if is_owner:
            rows.append([btn("Set OTP API Key", cb="adm:set:voltx_api_key", style="primary", icon=PACK_ICONS["lock"])])
        rows.append([btn("Back", cb=back_cb, style="success", icon=ICONS["back"])])
        await edit_and_answer(call, txt, kb(rows))
        return

    txt = (
        f"{card_head('warning', '⚠️', 'OTP SERVICE NOTICE')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>{esc(msg)}</blockquote>"
    )
    await edit_and_answer(call, txt, kb([[btn("Back", cb=back_cb, style="success", icon=ICONS["back"])]]))


@router.callback_query(F.data == "otp:home")
async def cb_otp_home(call: CallbackQuery) -> None:
    uid = call.from_user.id
    clear_user_state(uid)
    store_name, curr = await asyncio.gather(
        db.get_setting("store_name", "SGXCODEX Acc Store"),
        db.get_user_currency(uid),
    )

    try:
        catalog, otp_price = await voltx.fetch_live_catalog()
    except Exception:
        catalog, otp_price = [], 5.0

    hits_map = {s["code"]: s for s in catalog}
    price_disp = fx.fmt_money(otp_price, curr)
    live_cnt = len(catalog)

    text = (
        f"{card_head('bolt', '⚡️', store_name, 'HIGH-TRAFFIC OTP')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{pe('fire', '🔥')} <b>Live Traffic</b>  ›  <code>{live_cnt} active apps</code>\n"
        f"{pe('coin', '🪙')} <b>OTP Rate</b>  ›  <b>{price_disp}</b> / SMS\n"
        f"{pe('refresh', '↩️')} <b>Protection</b>  ›  Free number swap + 100% auto-refund"
        f"</blockquote>\n"
        f"{pe('bolt', '⚡️')} Pick a high-traffic app below:"
    )

    rows = []
    for i in range(0, len(voltx.POPULAR_SERVICES), 2):
        row = []
        for code, name, em in voltx.POPULAR_SERVICES[i:i + 2]:
            eid = app_icon_id(code)
            st = hits_map.get(code)
            h_txt = f" · 🔥{st['hits_15m']}" if st and st.get("hits_15m") else ""
            base_lbl = name if eid else f"{em} {name}"
            row.append(btn(f"{base_lbl}{h_txt}", cb=f"otp:svc:{code}:1:t", style="primary", icon=eid or PACK_ICONS["phone"]))
        rows.append(row)

    rows.append([
        btn("Search Live Apps", cb="otp:ss", style="success", icon=ICONS["search"]),
        btn("All High-Traffic", cb="otp:all:1", style="primary", icon=PACK_ICONS["globe"]),
    ])
    rows.append([btn("Catalog", cb="browse:start", style="danger", icon=ICONS["back"])])
    await edit_and_answer(call, text, kb(rows))


@router.callback_query(F.data.startswith("otp:all:"))
async def cb_otp_all_services(call: CallbackQuery) -> None:
    page = max(1, int(call.data.split(":")[2] or 1))
    try:
        services, _ = await voltx.fetch_live_catalog()
    except Exception as e:
        await _show_voltx_error(call, e, "otp:home")
        return

    if not services:
        await edit_and_answer(
            call,
            f"{card_head('phone', '📱', 'LIVE OTP SERVICES')}\n{DIVIDER}\nNo active ranges right now — tap Refresh shortly.",
            kb([[btn("Refresh", cb="otp:all:1", style="primary", icon=PACK_ICONS["refresh"]), btn("Back", cb="otp:home", style="success", icon=ICONS["back"])]]),
        )
        return

    total = len(services)
    total_pages = max(1, (total + SERVICES_PER_PAGE - 1) // SERVICES_PER_PAGE)
    page = min(page, total_pages)
    slice_s = services[(page - 1) * SERVICES_PER_PAGE: page * SERVICES_PER_PAGE]

    text = (
        f"{card_head('globe', '🌐', 'HIGH-TRAFFIC APPS', f'{total} Live · Pg {page}/{total_pages}')}\n"
        f"{DIVIDER}\n"
        f"Ranked by live 15-minute hits &amp; active ranges:"
    )

    rows = []
    for i in range(0, len(slice_s), 2):
        row = []
        for s in slice_s[i:i + 2]:
            eid = app_icon_id(s["code"])
            badge = f" 🔥{s['hits_15m']}" if s.get("hits_15m") else f" · {s['range_count']}r"
            lbl = f"{s['name'][:15]}{badge}"
            row.append(btn(lbl, cb=f"otp:svc:{s['code']}:1:t", style="primary", icon=eid or PACK_ICONS["phone"]))
        rows.append(row)

    if total_pages > 1:
        nav = []
        if page > 1:
            nav.append(btn("‹ Prev", cb=f"otp:all:{page - 1}", style="danger"))
        nav.append(btn(f"{page} / {total_pages}", cb="noop", style="danger"))
        if page < total_pages:
            nav.append(btn("Next ›", cb=f"otp:all:{page + 1}", style="danger"))
        rows.append(nav)

    rows.append([
        btn("Search App", cb="otp:ss", style="primary", icon=ICONS["search"]),
        btn("Back", cb="otp:home", style="success", icon=ICONS["back"]),
    ])
    await edit_and_answer(call, text, kb(rows))


@router.callback_query(F.data == "otp:ss")
async def cb_otp_search_svc(call: CallbackQuery) -> None:
    set_user_state(call.from_user.id, "otp_service_search")
    text = (
        f"{card_head('search', '🔎', 'SEARCH LIVE OTP SERVICE')}\n"
        f"{DIVIDER}\n"
        f"Send the app name (or code):\n\n"
        f"<code>WhatsApp</code>  ·  <code>Facebook</code>  ·  <code>TikTok</code>  ·  <code>Telegram</code>  ·  <code>IMO</code>"
    )
    await edit_and_answer(call, text, kb([[btn("Back", cb="otp:home", style="success", icon=ICONS["back"])]]))


async def _render_service_countries(
    target: Message,
    uid: int,
    svc: str,
    page: int = 1,
    sort_dir: str = "t",
    edit: bool = True,
    call: Optional[CallbackQuery] = None,
) -> None:
    try:
        (countries, otp_price), (catalog, _), u, curr = await asyncio.gather(
            voltx.fetch_service_countries(svc, sort_dir=sort_dir),
            voltx.fetch_live_catalog(),
            db.get_user(uid),
            db.get_user_currency(uid),
        )
    except Exception as e:
        if call is not None:
            await _show_voltx_error(call, e, "otp:home")
        else:
            await safe_send(target, f"{pe('warning', '⚠️')} {esc(e)}", kb([[btn("Back", cb="otp:home", style="success", icon=ICONS["back"])]]))
        return

    svc_name = voltx.service_display_name(svc, catalog)
    if not countries:
        txt = (
            f"{card_head('phone', '📱', svc_name.upper(), 'NO LIVE TRAFFIC')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>No high-traffic ranges are active for <b>{esc(svc_name)}</b> right now. Check All High-Traffic apps for live routes.</blockquote>"
        )
        mk = kb([
            [btn("All High-Traffic Apps", cb="otp:all:1", style="primary", icon=PACK_ICONS["globe"])],
            [btn("OTP Hub", cb="otp:home", style="success", icon=ICONS["back"])],
        ])
        if call is not None:
            await edit_and_answer(call, txt, mk)
        else:
            await safe_send(target, txt, mk)
        return

    total_ranges = sum(c["range_count"] for c in countries)
    total_hits = sum(c["hits"] for c in countries)
    total_pages = max(1, (len(countries) + COUNTRIES_PER_PAGE - 1) // COUNTRIES_PER_PAGE)
    page = max(1, min(page, total_pages))
    slice_c = countries[(page - 1) * COUNTRIES_PER_PAGE: page * COUNTRIES_PER_PAGE]

    bal = float(u["balance"]) if u else 0.0
    price_disp = fx.fmt_money(otp_price, curr)
    hits_badge = f" · 🔥 {total_hits} live hits" if total_hits else ""

    globe_ico = pe("globe", "🌐")
    active_val = f"<code>{total_ranges} ranges</code>  •  {globe_ico} <code>{len(countries)} Regions</code>{hits_badge}"

    text = (
        f"{card_head('phone', '📱', svc_name.upper(), 'HIGH TRAFFIC')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Wallet', f'<code>{fx.fmt_money(bal, curr)}</code>')}\n"
        f"{spec('Rate', f'<b>{price_disp}</b> per SMS')}\n"
        f"{spec('Active', active_val)}\n"
        f"{spec('Page', f'<code>{page} / {total_pages}</code>')}"
        f"</blockquote>"
    )

    rows = []
    for i in range(0, len(slice_c), 2):
        row = []
        for c in slice_c[i:i + 2]:
            f_eid = flag_icon_id(c["flag"])
            prefix = f"{c['flag']} " if (not f_eid and c["flag"]) else ""
            code_part = f"{c['iso']}{c['dial']}" if c["dial"] else c["iso"]
            stat_part = f"🔥{c['hits']}" if c["hits"] > 0 else f"{c['range_count']}r"
            lbl = f"{prefix}{code_part} • {stat_part}"
            row.append(btn(lbl, cb=f"otp:c:{svc}:{c['country_id']}", style="primary", icon=f_eid or None))
        rows.append(row)

    if total_pages > 1:
        win = 6
        start_p = max(1, page - 2)
        end_p = min(total_pages, start_p + win - 1)
        start_p = max(1, end_p - win + 1)
        rows.append([
            btn(f"• {p} •" if p == page else str(p), cb=f"otp:svc:{svc}:{p}:{sort_dir}", style="danger")
            for p in range(start_p, end_p + 1)
        ])

    next_sort = "a" if sort_dir == "t" else "t"
    rows.append([
        btn("Find Country", cb=f"otp:cs:{svc}", style="primary", icon=ICONS["search"]),
        btn(f"Sort: {_sort_label(sort_dir)}", cb=f"otp:svc:{svc}:1:{next_sort}", style="primary", icon=ICONS["sort"]),
    ])
    if svc == "tg":
        rows.append([
            btn("Telegram Hub", cb="browse:tg", style="primary", icon=ICONS["back"]),
            btn("Catalog", cb="browse:start", style="success", icon=ICONS["back"]),
        ])
    else:
        rows.append([btn("Catalog", cb="browse:start", style="success", icon=ICONS["back"])])

    mk = kb(rows)
    if call is not None:
        await edit_and_answer(call, text, mk)
    elif edit:
        await safe_edit(target, text, mk)
    else:
        await safe_send(target, text, mk)


@router.callback_query(F.data.startswith("otp:svc:"))
async def cb_otp_service_countries(call: CallbackQuery) -> None:
    parts = call.data.split(":")
    svc = parts[2]
    page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 1
    sort_dir = parts[4] if len(parts) > 4 else "t"
    clear_user_state(call.from_user.id)
    await _render_service_countries(call.message, call.from_user.id, svc, page, sort_dir, call=call)


@router.callback_query(F.data.startswith("otp:cs:"))
async def cb_otp_country_search(call: CallbackQuery) -> None:
    svc = call.data.split(":")[2]
    set_user_state(call.from_user.id, "otp_country_search", {"svc": svc})
    text = (
        f"{card_head('search', '🔎', 'FIND COUNTRY')}\n"
        f"{DIVIDER}\n"
        f"Type a country name, ISO code, or dial code:\n\n"
        f"<code>Madagascar</code>  ·  <code>DE</code>  ·  <code>+228</code>  ·  <code>Togo</code>"
    )
    await edit_and_answer(call, text, kb([[btn("Back", cb=f"otp:svc:{svc}:1:t", style="success", icon=ICONS["back"])]]))


@router.callback_query(F.data.startswith("otp:c:"))
async def cb_otp_country_detail(call: CallbackQuery) -> None:
    uid = call.from_user.id
    _, _, svc, iso = call.data.split(":", 3)
    try:
        (countries, otp_price), (catalog, _), curr = await asyncio.gather(
            voltx.fetch_service_countries(svc),
            voltx.fetch_live_catalog(),
            db.get_user_currency(uid),
        )
    except Exception as e:
        await _show_voltx_error(call, e, f"otp:svc:{svc}:1:t")
        return

    c = next((x for x in countries if x["country_id"] == iso), None)
    if not c:
        await safe_answer(call, "Country range no longer active — pick another!", show_alert=True)
        await _render_service_countries(call.message, uid, svc, call=call)
        return

    svc_name = voltx.service_display_name(svc, catalog)
    dial_s = f" ({c['iso']}{c['dial']})" if c["dial"] else ""
    region_s = f"{pe_flag(c['flag'])} {esc(c['name'])}{dial_s}"
    price_disp = fx.fmt_money(otp_price, curr)
    best_r = c["ranges"][0]
    c_hits = c["hits"]
    c_rcnt = c["range_count"]
    best_lbl = best_r["label"]
    hits_line = f"{spec('Live Hits (15m)', f'🔥 <b>{c_hits} hits</b>')}\n" if c_hits > 0 else ""

    text = (
        f"{card_head('phone', '📱', svc_name.upper(), c['iso'])}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Region', region_s)}\n"
        f"{spec('Active Ranges', f'<code>{c_rcnt}</code> live routes')}\n"
        f"{hits_line}"
        f"{spec('Best Range', f'<code>{esc(best_lbl)}</code>')}\n"
        f"{spec('Price', f'<b>{price_disp}</b>')}\n"
        f"{spec('Protection', 'Free Swap + Auto-Refund (15m)')}"
        f"</blockquote>\n"
        f"<i>Tap <b>Get Best Number</b> to allocate immediately from the top traffic range.</i>"
    )

    rows = [[btn(f"Get Best Number  •  {price_disp}", cb=f"otp:b:{svc}:{iso}:auto", style="success", icon=PACK_ICONS["bolt"])]]
    if c["range_count"] > 1:
        rows.append([btn(f"Choose Range ({c['range_count']} routes)", cb=f"otp:r:{svc}:{iso}", style="primary", icon=PACK_ICONS["signal"])])
    rows.append([btn("Countries", cb=f"otp:svc:{svc}:1:t", style="primary", icon=ICONS["back"])])
    await edit_and_answer(call, text, kb(rows))


@router.callback_query(F.data.startswith("otp:r:"))
async def cb_otp_ranges(call: CallbackQuery) -> None:
    uid = call.from_user.id
    _, _, svc, iso = call.data.split(":", 3)
    try:
        (countries, otp_price), curr = await asyncio.gather(
            voltx.fetch_service_countries(svc),
            db.get_user_currency(uid),
        )
    except Exception as e:
        await _show_voltx_error(call, e, f"otp:c:{svc}:{iso}")
        return

    c = next((x for x in countries if x["country_id"] == iso), None)
    if not c:
        await safe_answer(call, "Country unavailable.", show_alert=True)
        return

    price_disp = fx.fmt_money(otp_price, curr)
    c_name_up = c["name"].upper()
    text = (
        f"{card_head('signal', '📶', f'{c_name_up} RANGES', 'HIGH TRAFFIC FIRST')}\n"
        f"{DIVIDER}\n"
        f"Price per SMS: <b>{price_disp}</b>\n"
        f"Select a range prefix:"
    )
    rows = []
    for i in range(0, min(len(c["ranges"]), 16), 2):
        row = []
        for r in c["ranges"][i:i + 2]:
            h_tag = f" • 🔥{r['hits']}" if r["hits"] > 0 else ""
            row.append(btn(f"{r['label']}{h_tag}", cb=f"otp:b:{svc}:{iso}:{r['rid']}", style="primary"))
        rows.append(row)
    rows.append([btn("Back", cb=f"otp:c:{svc}:{iso}", style="success", icon=ICONS["back"])])
    await edit_and_answer(call, text, kb(rows))


async def _poll_otp_sms(
    bot: Bot,
    chat_id: int,
    message_id: int,
    otp_oid: int,
    act_id: str,
    user_id: int,
    price: float,
    phone: str,
    no_plus: str,
    national: str,
    country_name: str,
    svc_code: str,
    svc_name: str,
    curr: str,
    seen_ids: set[str],
    alloc_ms: int,
) -> None:
    try:
        deadline = time.time() + 900.0
        while time.time() < deadline:
            await asyncio.sleep(4.0)
            conn = await db.get_db()
            cur = await conn.execute("SELECT status, phone FROM otp_orders WHERE id = ?", (otp_oid,))
            row = await cur.fetchone()
            if not row or row["status"] != "pending":
                return

            try:
                res = await voltx.check_otp_for_number(no_plus, national, seen_ids=seen_ids, min_time_ms=alloc_ms)
            except Exception:
                continue

            if res and res.get("code"):
                code = res["code"]
                full_msg = res.get("message") or code
                await conn.execute("UPDATE otp_orders SET status = 'completed', code = ? WHERE id = ?", (code, otp_oid))
                await conn.execute(
                    "UPDATE orders SET status = 'completed', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
                    (f"Phone: {phone}\nService: {svc_name}\nOTP: {code}\nSMS: {full_msg[:200]}", user_id, f"vtx:{act_id}"),
                )
                await conn.commit()
                await post_sale_log(
                    bot=bot,
                    order_label=f"otp{otp_oid}",
                    server_label=f"OTP · {svc_name}",
                    country_label=country_name,
                    phone_raw=phone,
                    amount_inr=price,
                    buyer_id=user_id,
                    is_whatsapp=(svc_code == "wa"),
                )
                text = (
                    f"{pe('check', '✅')} <b>{mbold('OTP CODE RECEIVED')}</b>\n"
                    f"{DIVIDER}\n"
                    f"<blockquote>"
                    f"{spec('Service', esc(svc_name))}\n"
                    f"{spec('Country', esc(country_name))}\n"
                    f"{spec('Number', f'<code>{esc(phone)}</code>')}\n"
                    f"{spec('Code', f'<code>{esc(code)}</code>')}\n"
                    f"{spec('SMS', f'<code>{esc(full_msg[:180])}</code>')}"
                    f"</blockquote>"
                )
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id,
                        message_id=message_id,
                        text=text,
                        parse_mode="HTML",
                        reply_markup=kb([
                            [btn("Buy Another", cb=f"otp:svc:{svc_code}:1:t", style="success"), btn("Main Menu", cb="menu:main", style="primary", icon=ICONS["back"])],
                        ]),
                    )
                except Exception:
                    pass
                return

        # Expired after 15m -> auto-refund + mask number
        conn = await db.get_db()
        cur = await conn.execute("SELECT status FROM otp_orders WHERE id = ?", (otp_oid,))
        row = await cur.fetchone()
        if row and row["status"] == "pending":
            masked_dd = f"Phone: {mask_phone(phone)}\nService: {svc_name}\nStatus: Expired (Refunded)"
            await conn.execute("UPDATE otp_orders SET status = 'expired' WHERE id = ?", (otp_oid,))
            await conn.execute(
                "UPDATE orders SET status = 'refunded', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
                (masked_dd, user_id, f"vtx:{act_id}"),
            )
            await conn.commit()
            await db.adjust_balance(user_id, price, "refund", "otp_expired", act_id, add_spent=-price)
            try:
                await bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=(
                        f"{pe('clock', '⏱')} <b>Number Expired</b>\n\n"
                        f"No SMS arrived in 15 minutes for <code>{esc(mask_phone(phone))}</code>.\n"
                        f"<b>{fx.fmt_money(price, curr)}</b> refunded to your wallet."
                    ),
                    parse_mode="HTML",
                    reply_markup=kb([[btn("Try Another Range", cb=f"otp:svc:{svc_code}:1:t", style="primary"), btn("Main Menu", cb="menu:main", style="success")]]),
                )
            except Exception:
                pass
    finally:
        _active_otp_tasks.pop(otp_oid, None)


def _active_card_text(
    svc_name: str,
    c_flag: str,
    c_name: str,
    phone: str,
    rid: str,
    operator: str,
    price: float,
    curr: str,
    swaps_left: int,
) -> str:
    region_s = f"{pe_flag(c_flag)} {esc(c_name)}" if c_flag else esc(c_name)
    op_line = f"{spec('Operator', esc(operator))}\n" if operator else ""
    return (
        f"{card_head('phone', '📱', f'{svc_name.upper()} NUMBER ACTIVE')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Region', region_s)}\n"
        f"{op_line}"
        f"{spec('Range', f'<code>{esc(rid)}XXX</code>')}\n"
        f"{spec('Number', f'<code>{esc(phone)}</code>')}\n"
        f"{spec('Price', f'<b>{fx.fmt_money(price, curr)}</b>')}\n"
        f"{spec('Swaps Left', f'<code>{swaps_left}</code>')}\n"
        f"{spec('Timeout', '15 minutes (auto-refund if no SMS)')}"
        f"</blockquote>\n"
        f"{pe('clock', '⏳')} <i>Send the OTP to this number now — code appears here automatically.</i>"
    )


def _active_card_kb(otp_oid: int):
    return kb([
        [
            btn("Check SMS Now", cb=f"otp:chk:{otp_oid}", style="primary", icon=PACK_ICONS["refresh"]),
            btn("Swap Number", cb=f"otp:swap:{otp_oid}", style="success", icon=PACK_ICONS["bolt"]),
        ],
        [btn("Cancel & Refund", cb=f"otp:can:{otp_oid}", style="danger", icon=PACK_ICONS["cross"])],
    ])


@router.callback_query(F.data.startswith("otp:b:"))
async def cb_otp_buy(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    _, _, svc, iso, rid_arg = call.data.split(":", 4)
    curr, u = await asyncio.gather(db.get_user_currency(uid), db.get_user(uid))

    try:
        (countries, otp_price), (catalog, _) = await asyncio.gather(
            voltx.fetch_service_countries(svc),
            voltx.fetch_live_catalog(),
        )
    except Exception as e:
        await _show_voltx_error(call, e, f"otp:svc:{svc}:1:t")
        return

    c = next((x for x in countries if x["country_id"] == iso), None)
    if not c:
        await safe_answer(call, "Country range no longer active.", show_alert=True)
        return

    bal = float(u["balance"]) if u else 0.0
    if bal < otp_price:
        await safe_answer(call, f"Insufficient balance ({fx.fmt_money(bal, curr)}). Need {fx.fmt_money(otp_price, curr)}.", show_alert=True)
        return

    ok = await db.adjust_balance(uid, -otp_price, "purchase", f"otp_{svc}", f"{iso}:{rid_arg}", add_spent=otp_price)
    if not ok:
        await safe_answer(call, "Insufficient balance.", show_alert=True)
        return

    candidate_rids = [r["rid"] for r in c["ranges"]] if rid_arg == "auto" else [rid_arg]
    try:
        alloc = await voltx.allocate_number(candidate_rids)
    except Exception as e:
        await db.adjust_balance(uid, otp_price, "refund", "otp_buy_fail", f"{iso}:{rid_arg}", add_spent=-otp_price)
        await _show_voltx_error(call, e, f"otp:c:{svc}:{iso}")
        return

    now = int(time.time())
    used_rid = alloc["rid"]
    act_id = f"vx_{now}_{uid}_{used_rid}"
    phone = alloc["phone"]
    svc_name = voltx.service_display_name(svc, catalog)

    conn = await db.get_db()
    cur = await conn.execute(
        "INSERT INTO otp_orders(user_id, service_code, service_name, activation_id, country_id, country_name, provider_id, phone, price_inr, status, expires_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
        (uid, svc, svc_name, act_id, iso, c["name"], used_rid, phone, otp_price, now + 900, now),
    )
    otp_oid = cur.lastrowid
    await conn.execute(
        "INSERT INTO orders(user_id, category, country_code, country_name, item_ref, price_inr, status, delivery_data, created_at) VALUES (?, ?, ?, ?, ?, ?, 'waiting_code', ?, ?)",
        (uid, f"OTP · {svc_name}", c["iso"], c["name"], f"vtx:{act_id}", otp_price, f"Phone: {phone}\nService: {svc_name}\nRange: {used_rid}XXX", now),
    )
    await conn.commit()

    _live_sessions[otp_oid] = {
        "seen_ids": alloc["seen_ids"],
        "alloc_ms": alloc["alloc_ms"],
        "no_plus": alloc["no_plus"],
        "national": alloc["national"],
        "candidate_rids": candidate_rids,
        "swaps": 0,
        "last_swap_ts": 0.0,
        "operator": alloc["operator"],
        "flag": c["flag"],
    }

    text = _active_card_text(
        svc_name, c["flag"], c["name"], phone, used_rid, alloc["operator"], otp_price, curr, MAX_SWAPS_PER_ORDER
    )
    sent = await safe_edit(call.message, text, _active_card_kb(otp_oid))
    task = asyncio.create_task(
        _poll_otp_sms(
            bot, sent.chat.id, sent.message_id, otp_oid, act_id, uid, otp_price,
            phone, alloc["no_plus"], alloc["national"], c["name"], svc, svc_name, curr,
            alloc["seen_ids"], alloc["alloc_ms"],
        )
    )
    _active_otp_tasks[otp_oid] = task
    await safe_answer(call, "Number issued!")


@router.callback_query(F.data.startswith("otp:chk:"))
async def cb_otp_check_now(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    otp_oid = int(call.data.split(":")[2])
    conn = await db.get_db()
    cur = await conn.execute("SELECT * FROM otp_orders WHERE id = ? AND user_id = ?", (otp_oid, uid))
    row = await cur.fetchone()
    if not row:
        await safe_answer(call, "Order not found.", show_alert=True)
        return
    if row["status"] != "pending":
        await safe_answer(call, f"Order already {row['status']}.", show_alert=True)
        return

    sess = _live_sessions.get(otp_oid, {})
    no_plus = sess.get("no_plus") or _digits_only(row["phone"])
    national = sess.get("national") or (no_plus[-7:] if len(no_plus) >= 7 else no_plus)
    seen_ids = sess.get("seen_ids") or set()
    alloc_ms = sess.get("alloc_ms") or ((int(row["created_at"]) - 15) * 1000)

    try:
        res = await voltx.check_otp_for_number(no_plus, national, seen_ids=seen_ids, min_time_ms=alloc_ms)
    except Exception as e:
        await safe_answer(call, f"Check error: {e}", show_alert=True)
        return

    if res and res.get("code"):
        code = res["code"]
        full_msg = res.get("message") or code
        act_id = row["activation_id"]
        old_task = _active_otp_tasks.pop(otp_oid, None)
        if old_task:
            old_task.cancel()

        await conn.execute("UPDATE otp_orders SET status = 'completed', code = ? WHERE id = ?", (code, otp_oid))
        await conn.execute(
            "UPDATE orders SET status = 'completed', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
            (f"Phone: {row['phone']}\nService: {row['service_name']}\nOTP: {code}\nSMS: {full_msg[:200]}", uid, f"vtx:{act_id}"),
        )
        await conn.commit()
        await post_sale_log(
            bot=bot,
            order_label=f"otp{otp_oid}",
            server_label=f"OTP · {row['service_name']}",
            country_label=row["country_name"],
            phone_raw=row["phone"],
            amount_inr=float(row["price_inr"]),
            buyer_id=uid,
            is_whatsapp=(row["service_code"] == "wa"),
        )
        phone_s = f"<code>{esc(row['phone'])}</code>"
        text = (
            f"{pe('check', '✅')} <b>{mbold('OTP CODE RECEIVED')}</b>\n"
            f"{DIVIDER}\n"
            f"<blockquote>"
            f"{spec('Service', esc(row['service_name']))}\n"
            f"{spec('Country', esc(row['country_name']))}\n"
            f"{spec('Number', phone_s)}\n"
            f"{spec('Code', f'<code>{esc(code)}</code>')}\n"
            f"{spec('SMS', f'<code>{esc(full_msg[:180])}</code>')}"
            f"</blockquote>"
        )
        await edit_and_answer(
            call,
            text,
            kb([[btn("Buy Another", cb=f"otp:svc:{row['service_code']}:1:t", style="success"), btn("Main Menu", cb="menu:main", style="primary", icon=ICONS["back"])]]),
            answer_text=f"Code: {code}",
        )
        return

    await safe_answer(call, "No SMS yet — keep waiting or try Swap Number if number is restricted.", show_alert=False)


@router.callback_query(F.data.startswith("otp:swap:"))
async def cb_otp_swap(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    otp_oid = int(call.data.split(":")[2])
    conn = await db.get_db()
    cur = await conn.execute("SELECT * FROM otp_orders WHERE id = ? AND user_id = ?", (otp_oid, uid))
    row = await cur.fetchone()
    if not row or row["status"] != "pending":
        await safe_answer(call, "This order is no longer active.", show_alert=True)
        return

    sess = _live_sessions.setdefault(otp_oid, {"swaps": 0, "last_swap_ts": 0.0})
    if time.time() - sess.get("last_swap_ts", 0.0) < 2.0:
        await safe_answer(call, "Wait 2 seconds before swapping again.", show_alert=False)
        return
    if sess.get("swaps", 0) >= MAX_SWAPS_PER_ORDER:
        await safe_answer(call, "Max free swaps reached — cancel for refund or wait for SMS.", show_alert=True)
        return

    # Ensure no SMS already arrived on current number
    no_plus_old = sess.get("no_plus") or _digits_only(row["phone"])
    nat_old = sess.get("national") or (no_plus_old[-7:] if len(no_plus_old) >= 7 else no_plus_old)
    try:
        chk = await voltx.check_otp_for_number(
            no_plus_old, nat_old, seen_ids=sess.get("seen_ids") or set(),
            min_time_ms=sess.get("alloc_ms") or ((int(row["created_at"]) - 15) * 1000),
        )
        if chk and chk.get("code"):
            await safe_answer(call, f"OTP already arrived ({chk['code']}) — tap Check SMS Now!", show_alert=True)
            return
    except Exception:
        pass

    candidate_rids = sess.get("candidate_rids") or [row["provider_id"]]
    try:
        alloc = await voltx.allocate_number(candidate_rids)
    except Exception as e:
        await safe_answer(call, f"Swap unavailable: {e}", show_alert=True)
        return

    old_task = _active_otp_tasks.pop(otp_oid, None)
    if old_task:
        old_task.cancel()

    new_phone = alloc["phone"]
    used_rid = alloc["rid"]
    swaps_used = sess.get("swaps", 0) + 1
    sess.update({
        "seen_ids": alloc["seen_ids"],
        "alloc_ms": alloc["alloc_ms"],
        "no_plus": alloc["no_plus"],
        "national": alloc["national"],
        "swaps": swaps_used,
        "last_swap_ts": time.time(),
        "operator": alloc["operator"],
    })

    await conn.execute(
        "UPDATE otp_orders SET phone = ?, provider_id = ? WHERE id = ?",
        (new_phone, used_rid, otp_oid),
    )
    await conn.execute(
        "UPDATE orders SET delivery_data = ? WHERE user_id = ? AND item_ref = ?",
        (f"Phone: {new_phone}\nService: {row['service_name']}\nRange: {used_rid}XXX", uid, f"vtx:{row['activation_id']}"),
    )
    await conn.commit()

    curr = await db.get_user_currency(uid)
    c_flag = sess.get("flag") or ""
    text = _active_card_text(
        row["service_name"], c_flag, row["country_name"], new_phone, used_rid,
        alloc["operator"], float(row["price_inr"]), curr, max(0, MAX_SWAPS_PER_ORDER - swaps_used),
    )
    sent = await safe_edit(call.message, text, _active_card_kb(otp_oid))
    task = asyncio.create_task(
        _poll_otp_sms(
            bot, sent.chat.id, sent.message_id, otp_oid, row["activation_id"], uid, float(row["price_inr"]),
            new_phone, alloc["no_plus"], alloc["national"], row["country_name"], row["service_code"],
            row["service_name"], curr, alloc["seen_ids"], alloc["alloc_ms"],
        )
    )
    _active_otp_tasks[otp_oid] = task
    await safe_answer(call, f"Swapped! New number ({used_rid}XXX)")


@router.callback_query(F.data.startswith("otp:can:"))
async def cb_otp_cancel(call: CallbackQuery) -> None:
    uid = call.from_user.id
    otp_oid = int(call.data.split(":")[2])
    conn = await db.get_db()
    cur = await conn.execute("SELECT * FROM otp_orders WHERE id = ? AND user_id = ?", (otp_oid, uid))
    row = await cur.fetchone()
    if not row or row["status"] != "pending":
        await safe_answer(call, "Cannot cancel this order anymore.", show_alert=True)
        return

    sess = _live_sessions.get(otp_oid, {})
    no_plus = sess.get("no_plus") or _digits_only(row["phone"])
    nat = sess.get("national") or (no_plus[-7:] if len(no_plus) >= 7 else no_plus)
    try:
        chk = await voltx.check_otp_for_number(
            no_plus, nat, seen_ids=sess.get("seen_ids") or set(),
            min_time_ms=sess.get("alloc_ms") or ((int(row["created_at"]) - 15) * 1000),
        )
        if chk and chk.get("code"):
            await safe_answer(call, f"Code already arrived ({chk['code']}) — tap Check SMS Now!", show_alert=True)
            return
    except Exception:
        pass

    old_task = _active_otp_tasks.pop(otp_oid, None)
    if old_task:
        old_task.cancel()
    _live_sessions.pop(otp_oid, None)

    masked_dd = f"Phone: {mask_phone(row['phone'])}\nService: {row['service_name']}\nStatus: Cancelled (Refunded)"
    await conn.execute("UPDATE otp_orders SET status = 'cancelled' WHERE id = ?", (otp_oid,))
    await conn.execute(
        "UPDATE orders SET status = 'refunded', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
        (masked_dd, uid, f"vtx:{row['activation_id']}"),
    )
    await conn.commit()

    price = float(row["price_inr"])
    curr = await db.get_user_currency(uid)
    await db.adjust_balance(uid, price, "refund", "otp_cancel", row["activation_id"], add_spent=-price)

    await edit_and_answer(
        call,
        f"{pe('check', '✅')} <b>Order Cancelled</b>\n\n<b>{fx.fmt_money(price, curr)}</b> refunded to your wallet.",
        kb([[btn("OTP Services", cb="otp:home", style="primary"), btn("Main Menu", cb="menu:main", style="success")]]),
        answer_text="Refunded!",
    )


async def handle_otp_text(message: Message, state: dict) -> bool:
    uid = message.from_user.id
    mode = state.get("mode", "")
    raw = (message.text or "").strip()

    if mode == "otp_service_search":
        clear_user_state(uid)
        q = raw.lower()
        try:
            svcs, _ = await voltx.fetch_live_catalog()
        except Exception as e:
            await safe_send(message, f"{pe('warning', '⚠️')} {esc(e)}", kb([[btn("Back", cb="otp:home", style="success", icon=ICONS["back"])]]))
            return True

        matched = [s for s in svcs if q in s["name"].lower() or q == s["code"].lower()][:16]
        if not matched:
            await safe_send(
                message,
                f"No live high-traffic OTP service matched <code>{esc(raw)}</code>.",
                kb([[btn("Search Again", cb="otp:ss", style="primary", icon=ICONS["search"]), btn("Back", cb="otp:home", style="success", icon=ICONS["back"])]]),
            )
            return True

        rows = []
        for i in range(0, len(matched), 2):
            rows.append([
                btn(
                    f"{s['name'][:18]} 🔥{s['hits_15m']}" if s.get("hits_15m") else s["name"][:22],
                    cb=f"otp:svc:{s['code']}:1:t",
                    style="primary",
                    icon=app_icon_id(s["code"]) or PACK_ICONS["phone"],
                )
                for s in matched[i:i + 2]
            ])
        rows.append([btn("OTP Home", cb="otp:home", style="success", icon=ICONS["back"])])
        await safe_send(message, f"<b>{mbold('LIVE OTP SERVICE RESULTS')}</b>\n{DIVIDER}\nMatches for <code>{esc(raw)}</code>:", kb(rows))
        return True

    if mode == "otp_country_search":
        svc = state.get("data", {}).get("svc", "wa")
        clear_user_state(uid)
        q = raw.lower()
        q_digits = q.lstrip("+")
        try:
            countries, _ = await voltx.fetch_service_countries(svc)
        except Exception as e:
            await safe_send(message, f"{pe('warning', '⚠️')} {esc(e)}", kb([[btn("Back", cb=f"otp:svc:{svc}:1:t", style="success", icon=ICONS["back"])]]))
            return True

        matched = [
            c for c in countries
            if q in c["name"].lower()
            or q == c["iso"].lower()
            or (c["dial"] and q_digits == c["dial"].lstrip("+"))
        ][:16]
        if not matched:
            await safe_send(
                message,
                f"No live range matched <code>{esc(raw)}</code> for this app.",
                kb([[btn("Try Again", cb=f"otp:cs:{svc}", style="primary", icon=ICONS["search"]), btn("Back", cb=f"otp:svc:{svc}:1:t", style="success", icon=ICONS["back"])]]),
            )
            return True

        rows = []
        for i in range(0, len(matched), 2):
            row = []
            for c in matched[i:i + 2]:
                f_eid = flag_icon_id(c["flag"])
                code_part = f"{c['iso']}{c['dial']}" if c["dial"] else c["iso"]
                stat_part = f"🔥{c['hits']}" if c["hits"] > 0 else f"{c['range_count']}r"
                row.append(btn(f"{code_part} • {stat_part}", cb=f"otp:c:{svc}:{c['country_id']}", style="primary", icon=f_eid or None))
            rows.append(row)
        rows.append([btn("All Countries", cb=f"otp:svc:{svc}:1:t", style="success", icon=ICONS["back"])])
        await safe_send(message, f"<b>{mbold('COUNTRY RESULTS')}</b>\n{DIVIDER}\nLive traffic matches for <code>{esc(raw)}</code>:", kb(rows))
        return True

    return False
