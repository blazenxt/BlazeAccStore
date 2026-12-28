import asyncio
import time
from typing import Optional
from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, Message

import db
from handlers.state import clear_user_state, set_user_state
from services import ekosms, fx
from services.logs import post_sale_log
from services.premium_emojis import PACK_ICONS, app_icon_id, flag_icon_id
from ui import DIVIDER, ICONS, btn, card_head, edit_and_answer, esc, kb, mask_phone, mbold, pe, pe_flag, safe_answer, safe_edit, safe_send, spec

router = Router()

COUNTRIES_PER_PAGE = 20
SERVICES_PER_PAGE = 20
_active_otp_tasks: dict[int, asyncio.Task] = {}


def _sort_label(sort_dir: str) -> str:
    return {
        "p": "Cheapest ↑",
        "h": "Price ↓",
        "a": "A → Z",
    }.get(sort_dir, "Cheapest ↑")


async def _show_ekosms_error(call: CallbackQuery, err: Exception, back_cb: str = "otp:home") -> None:
    msg = str(err)
    is_owner = await db.is_owner(call.from_user.id)
    if getattr(err, "code", "") == "EKOSMS_KEY_MISSING" or "EKOSMS_KEY_MISSING" in msg:
        txt = (
            f"{card_head('lock', '🔑', 'OTP SERVICE PAUSED')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>OTP numbers are temporarily unavailable. Please check back soon or contact support.</blockquote>"
        )
        rows = []
        if is_owner:
            rows.append([btn("Set OTP API Key", cb="adm:set:ekosms_api_key", style="primary", icon=PACK_ICONS["lock"])])
        rows.append([btn("Back", cb=back_cb, style="success", icon=ICONS["back"])])
        await edit_and_answer(call, txt, kb(rows))
        return

    txt = (
        f"{card_head('warning', '⚠️', 'OTP SERVICE NOTICE')}\n"
        f"{DIVIDER}\n"
        f"<blockquote><code>{esc(msg)}</code></blockquote>"
    )
    await edit_and_answer(call, txt, kb([[btn("Back", cb=back_cb, style="success", icon=ICONS["back"])]]))


@router.callback_query(F.data == "otp:home")
async def cb_otp_home(call: CallbackQuery) -> None:
    clear_user_state(call.from_user.id)
    store_name, curr, u = await asyncio.gather(
        db.get_setting("store_name", "BLAZE"),
        db.get_user_currency(call.from_user.id),
        db.get_user(call.from_user.id),
    )
    bal = float(u["balance"]) if u else 0.0
    text = (
        f"{card_head('phone', '📱', store_name, 'CHEAP OTP NUMBERS')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Wallet', f'<b>{fx.fmt_money(bal, curr)}</b>')}\n"
        f"{spec('Coverage', '200+ Countries · 4,700+ Apps')}\n"
        f"{spec('Ordering', 'Auto-sorted <b>Cheapest Price First</b>')}\n"
        f"{spec('Guarantee', 'No SMS within 15 min = 100% auto-refund')}"
        f"</blockquote>\n"
        f"{pe('bolt', '⚡️')} Pick a service below or search any app:"
    )
    rows = []
    for i in range(0, len(ekosms.POPULAR_SERVICES), 2):
        row = []
        for code, name, em in ekosms.POPULAR_SERVICES[i:i + 2]:
            eid = app_icon_id(code)
            lbl = name if eid else f"{em} {name}"
            row.append(btn(lbl, cb=f"otp:svc:{code}:1:p", style="primary", icon=eid or PACK_ICONS["phone"]))
        rows.append(row)
    rows.append([
        btn("Search 4,700+ Apps", cb="otp:ss", style="success", icon=ICONS["search"]),
        btn("All Services", cb="otp:all:1", style="primary", icon=PACK_ICONS["globe"]),
    ])
    rows.append([
        btn("Catalog", cb="browse:start", style="success", icon=ICONS["back"]),
        btn("Home", cb="menu:main", style="primary", icon=ICONS["back"]),
    ])
    await edit_and_answer(call, text, kb(rows))


@router.callback_query(F.data.startswith("otp:all:"))
async def cb_otp_all_services(call: CallbackQuery) -> None:
    page = max(1, int(call.data.split(":")[2]))
    try:
        services = await ekosms.fetch_services()
    except Exception as e:
        await _show_ekosms_error(call, e, "otp:home")
        return

    if not services:
        await edit_and_answer(
            call,
            f"{card_head('box', '📦', 'NO SERVICES')}\n{DIVIDER}\nNo services available right now.",
            kb([[btn("Back", cb="otp:home", style="success", icon=ICONS["back"])]]),
        )
        return

    total = len(services)
    total_pages = max(1, (total + SERVICES_PER_PAGE - 1) // SERVICES_PER_PAGE)
    page = min(page, total_pages)
    sl = services[(page - 1) * SERVICES_PER_PAGE: page * SERVICES_PER_PAGE]
    text = (
        f"{card_head('globe', '🌐', 'ALL OTP SERVICES', f'{total} Apps · Pg {page}/{total_pages}')}\n"
        f"{DIVIDER}\n"
        f"Pick any service to view cheapest countries:"
    )
    rows = []
    for i in range(0, len(sl), 2):
        row = []
        for s in sl[i:i + 2]:
            eid = app_icon_id(s["code"])
            row.append(btn(s["name"][:24], cb=f"otp:svc:{s['code']}:1:p", style="primary", icon=eid or PACK_ICONS["phone"]))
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
async def cb_otp_search_service(call: CallbackQuery) -> None:
    set_user_state(call.from_user.id, "otp_service_search", {})
    text = (
        f"{card_head('search', '🔎', 'SEARCH OTP SERVICE')}\n{DIVIDER}\n"
        f"Send the app/service name or code:\n\n"
        f"<code>WhatsApp</code>  ·  <code>Telegram</code>  ·  <code>Google</code>  ·  <code>Amazon</code>  ·  <code>OpenAI</code>"
    )
    await edit_and_answer(call, text, kb([[btn("Back", cb="otp:home", style="success", icon=ICONS["back"])]]))


async def _render_service_countries(
    msg: Message,
    user_id: int,
    svc: str,
    page: int = 1,
    sort_dir: str = "p",
    call: Optional[CallbackQuery] = None,
) -> None:
    u, curr = await asyncio.gather(db.get_user(user_id), db.get_user_currency(user_id))
    bal = float(u["balance"]) if u else 0.0
    try:
        countries, svcs = await asyncio.gather(
            ekosms.fetch_service_countries(svc),
            ekosms.fetch_services(),
        )
    except Exception as e:
        if call is not None:
            await _show_ekosms_error(call, e, "otp:home")
        else:
            await safe_send(msg, f"{pe('warning', '⚠️')} {esc(e)}", kb([[btn("Back", cb="otp:home", style="success", icon=ICONS["back"])]]))
        return

    svc_name = ekosms.service_display_name(svc, svcs)
    if not countries:
        txt = f"{card_head('phone', '📱', svc_name.upper(), 'NO STOCK')}\n{DIVIDER}\n<blockquote>No numbers currently in stock for {esc(svc_name)}.</blockquote>"
        mk = kb([[btn("Services", cb="otp:home", style="success", icon=ICONS["back"])]])
        if call is not None:
            await edit_and_answer(call, txt, mk)
        else:
            await safe_edit(msg, txt, mk)
        return

    if sort_dir == "h":
        countries = sorted(countries, key=lambda c: (-c["cheapest_inr"], c["name"]))
        next_sort = "a"
    elif sort_dir == "a":
        countries = sorted(countries, key=lambda c: c["name"])
        next_sort = "p"
    else:
        countries = sorted(countries, key=lambda c: (c["cheapest_inr"], -c["total_count"], c["name"]))
        next_sort = "h"

    total_nums = sum(c["total_count"] for c in countries)
    total_countries = len(countries)
    total_pages = max(1, (total_countries + COUNTRIES_PER_PAGE - 1) // COUNTRIES_PER_PAGE)
    page = max(1, min(page, total_pages))
    sl = countries[(page - 1) * COUNTRIES_PER_PAGE: page * COUNTRIES_PER_PAGE]
    cheapest_overall = min(c["cheapest_inr"] for c in countries)

    globe_pe = pe("globe", "🌐")
    text = (
        f"{card_head('phone', '📱', svc_name.upper(), 'CHEAP OTP')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Wallet', f'<code>{fx.fmt_money(bal, curr, compact=True)}</code>')}\n"
        f"{spec('Stock', f'<code>{total_nums:,}</code>  •  {globe_pe} <code>{total_countries} Regions</code>')}\n"
        f"{spec('From', f'<b>{fx.fmt_money(cheapest_overall, curr, compact=True)}</b>')}\n"
        f"{spec('Page', f'<code>{page} / {total_pages}</code>')}"
        f"</blockquote>"
    )
    rows = []
    for i in range(0, len(sl), 2):
        row = []
        for c in sl[i:i + 2]:
            f_eid = flag_icon_id(c["flag"])
            p_lbl = fx.fmt_money(c["cheapest_inr"], curr, compact=True)
            lbl = f"{c['iso']}{c['dial']} • {p_lbl}" if f_eid else f"{c['flag']} {c['iso']}{c['dial']} • {p_lbl}"
            row.append(btn(lbl, cb=f"otp:c:{svc}:{c['country_id']}", style="primary", icon=f_eid or None))
        rows.append(row)

    if total_pages > 1:
        start_p = max(1, page - 3)
        end_p = min(total_pages, start_p + 6)
        start_p = max(1, end_p - 6)
        rows.append([
            btn(f"• {p} •" if p == page else str(p), cb=f"otp:svc:{svc}:{p}:{sort_dir}", style="danger")
            for p in range(start_p, end_p + 1)
        ])

    rows.append([
        btn("Find Country", cb=f"otp:cs:{svc}", style="primary", icon=ICONS["search"]),
        btn(f"Sort: {_sort_label(sort_dir)}", cb=f"otp:svc:{svc}:1:{next_sort}", style="primary", icon=ICONS["sort"]),
    ])
    if svc == "tg":
        rows.append([
            btn("Telegram Hub", cb="browse:tg", style="success", icon=ICONS["back"]),
            btn("Catalog", cb="browse:start", style="primary", icon=ICONS["browse"]),
        ])
    else:
        rows.append([btn("Catalog", cb="browse:start", style="success", icon=ICONS["back"])])
    if call is not None:
        await edit_and_answer(call, text, kb(rows))
    else:
        await safe_edit(msg, text, kb(rows))


@router.callback_query(F.data.startswith("otp:svc:"))
async def cb_otp_service(call: CallbackQuery) -> None:
    parts = call.data.split(":")
    svc = parts[2]
    page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 1
    sort_dir = parts[4] if len(parts) > 4 else "p"
    await _render_service_countries(call.message, call.from_user.id, svc, page, sort_dir, call=call)


@router.callback_query(F.data.startswith("otp:cs:"))
async def cb_otp_search_country(call: CallbackQuery) -> None:
    svc = call.data.split(":")[2]
    set_user_state(call.from_user.id, "otp_country_search", {"svc": svc})
    text = (
        f"{card_head('search', '🔎', 'FIND COUNTRY')}\n{DIVIDER}\n"
        f"Type a country name, ISO code, or dial code:\n\n"
        f"<code>India</code>  ·  <code>IN</code>  ·  <code>+91</code>  ·  <code>USA</code>"
    )
    await edit_and_answer(call, text, kb([[btn("Back", cb=f"otp:svc:{svc}:1:p", style="success", icon=ICONS["back"])]]))


@router.callback_query(F.data.startswith("otp:c:"))
async def cb_otp_country(call: CallbackQuery) -> None:
    _, _, svc, cid = call.data.split(":", 3)
    curr = await db.get_user_currency(call.from_user.id)
    try:
        countries, svcs = await asyncio.gather(
            ekosms.fetch_service_countries(svc),
            ekosms.fetch_services(),
        )
    except Exception as e:
        await _show_ekosms_error(call, e, f"otp:svc:{svc}:1:p")
        return

    c = next((x for x in countries if x["country_id"] == cid), None)
    if not c:
        await safe_answer(call, "Country out of stock right now.", show_alert=True)
        return

    svc_name = ekosms.service_display_name(svc, svcs)
    p_disp = fx.fmt_money(c["cheapest_inr"], curr)
    prov_cnt = len(c.get("providers") or [])
    region_str = f"{pe_flag(c['flag'])} {esc(c['name'])} ({c['iso']}{c['dial']})"
    avail_str = f"<code>{c['total_count']:,}</code> numbers"
    text = (
        f"{card_head('phone', '📱', svc_name.upper(), c['iso'])}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Region', region_str)}\n"
        f"{spec('Available', avail_str)}\n"
        f"{spec('Cheapest', f'<b>{p_disp}</b>')}\n"
        f"{spec('Providers', f'<code>{prov_cnt}</code> routes')}\n"
        f"{spec('Refund', 'Auto-refund if no SMS within 15m')}"
        f"</blockquote>\n"
        f"<i>Tap <b>Buy Cheapest</b> to get the lowest available price automatically.</i>"
    )
    rows = [
        [btn(f"Buy Cheapest  •  {p_disp}", cb=f"otp:b:{svc}:{cid}:auto", style="success", icon=PACK_ICONS["bolt"])],
    ]
    if prov_cnt > 1:
        rows.append([btn(f"Choose Provider ({prov_cnt} routes)", cb=f"otp:p:{svc}:{cid}", style="primary", icon=PACK_ICONS["signal"])])
    rows.append([btn("Countries", cb=f"otp:svc:{svc}:1:p", style="success", icon=ICONS["back"])])
    await edit_and_answer(call, text, kb(rows))


@router.callback_query(F.data.startswith("otp:p:"))
async def cb_otp_providers(call: CallbackQuery) -> None:
    _, _, svc, cid = call.data.split(":", 3)
    curr = await db.get_user_currency(call.from_user.id)
    countries = await ekosms.fetch_service_countries(svc)
    c = next((x for x in countries if x["country_id"] == cid), None)
    if not c:
        await safe_answer(call, "Country unavailable.", show_alert=True)
        return

    provs = c.get("providers") or []
    c_upper = c["name"].upper()
    text = (
        f"{card_head('signal', '📶', f'{c_upper} PROVIDERS', 'CHEAPEST FIRST')}\n"
        f"{DIVIDER}\n"
        f"Select a provider route to buy:"
    )
    rows = []
    for p in provs[:12]:
        p_disp = fx.fmt_money(p["price_inr"], curr, compact=True)
        rows.append([
            btn(
                f"Provider #{p['provider_id']}  •  {p_disp}  •  {p['count']} left",
                cb=f"otp:b:{svc}:{cid}:{p['provider_id']}",
                style="primary",
            )
        ])
    rows.append([btn("Back", cb=f"otp:c:{svc}:{cid}", style="success", icon=ICONS["back"])])
    await edit_and_answer(call, text, kb(rows))


async def _poll_otp_sms(
    bot: Bot,
    chat_id: int,
    message_id: int,
    otp_oid: int,
    activation_id: str,
    user_id: int,
    price: float,
    phone: str,
    country_name: str,
    svc_code: str,
    svc_name: str,
    curr: str,
) -> None:
    deadline = int(time.time()) + 900  # 15 minutes
    try:
        while int(time.time()) < deadline:
            await asyncio.sleep(4)
            conn = await db.get_db()
            cur = await conn.execute("SELECT status, code FROM otp_orders WHERE id = ?", (otp_oid,))
            row = await cur.fetchone()
            if not row or row["status"] not in ("pending", "waiting_more"):
                return

            try:
                chk = await ekosms.check_status(activation_id)
            except Exception:
                continue

            st = chk.get("status", "")
            code = chk.get("code", "")
            sms_all = chk.get("sms") or []
            if st == "STATUS_OK" and code and code != (row["code"] or ""):
                all_txt = " / ".join(str(x) for x in sms_all) if len(sms_all) > 1 else code
                await conn.execute("UPDATE otp_orders SET status = 'completed', code = ? WHERE id = ?", (code, otp_oid))
                await conn.execute(
                    "UPDATE orders SET status = 'completed', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
                    (f"Phone: {phone}\nService: {svc_name}\nOTP: {all_txt}", user_id, f"eko:{activation_id}"),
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
                    f"{spec('Code', f'<code>{esc(all_txt)}</code>')}"
                    f"</blockquote>\n"
                    f"<i>Order completed. Tap below if you need another SMS on the same number.</i>"
                )
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id,
                        message_id=message_id,
                        text=text,
                        parse_mode="HTML",
                        reply_markup=kb([
                            [btn("Request Another SMS", cb=f"otp:more:{otp_oid}", style="primary", icon=PACK_ICONS["refresh"])],
                            [btn("Buy Another", cb=f"otp:svc:{svc_code}:1:p", style="success"), btn("Main Menu", cb="menu:main", style="primary", icon=ICONS["back"])],
                        ]),
                    )
                except Exception:
                    pass
                return

            if st == "STATUS_CANCEL" and row["status"] == "pending":
                masked_dd = f"Phone: {mask_phone(phone)}\nService: {svc_name}\nStatus: Cancelled (Refunded)"
                await conn.execute("UPDATE otp_orders SET status = 'cancelled' WHERE id = ?", (otp_oid,))
                await conn.execute(
                    "UPDATE orders SET status = 'refunded', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
                    (masked_dd, user_id, f"eko:{activation_id}"),
                )
                await conn.commit()
                await db.adjust_balance(user_id, price, "refund", "otp_cancelled", activation_id, add_spent=-price)
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id,
                        message_id=message_id,
                        text=f"{pe('info', 'ℹ️')} <b>Activation Cancelled</b>\n\n<b>{fx.fmt_money(price, curr)}</b> refunded to your wallet.",
                        parse_mode="HTML",
                        reply_markup=kb([[btn("Try Again", cb=f"otp:svc:{svc_code}:1:p", style="primary"), btn("Main Menu", cb="menu:main", style="success")]]),
                    )
                except Exception:
                    pass
                return

        # Expired after 15m -> cancel & auto-refund
        conn = await db.get_db()
        cur = await conn.execute("SELECT status FROM otp_orders WHERE id = ?", (otp_oid,))
        row = await cur.fetchone()
        if row and row["status"] == "pending":
            try:
                res = await ekosms.cancel_activation(activation_id)
                if "ACCESS_APPROVED" in res:
                    return
            except Exception:
                pass
            masked_dd = f"Phone: {mask_phone(phone)}\nService: {svc_name}\nStatus: Expired (Refunded)"
            await conn.execute("UPDATE otp_orders SET status = 'expired' WHERE id = ?", (otp_oid,))
            await conn.execute(
                "UPDATE orders SET status = 'refunded', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
                (masked_dd, user_id, f"eko:{activation_id}"),
            )
            await conn.commit()
            await db.adjust_balance(user_id, price, "refund", "otp_expired", activation_id, add_spent=-price)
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
                    reply_markup=kb([[btn("Try Again", cb=f"otp:svc:{svc_code}:1:p", style="primary"), btn("Main Menu", cb="menu:main", style="success")]]),
                )
            except Exception:
                pass
    finally:
        _active_otp_tasks.pop(otp_oid, None)


@router.callback_query(F.data.startswith("otp:b:"))
async def cb_otp_buy(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    _, _, svc, cid, provider_id = call.data.split(":", 4)
    curr, u = await asyncio.gather(db.get_user_currency(uid), db.get_user(uid))

    try:
        countries, svcs = await asyncio.gather(
            ekosms.fetch_service_countries(svc),
            ekosms.fetch_services(),
        )
    except Exception as e:
        await _show_ekosms_error(call, e, f"otp:svc:{svc}:1:p")
        return

    c = next((x for x in countries if x["country_id"] == cid), None)
    if not c:
        await safe_answer(call, "Country unavailable right now.", show_alert=True)
        return

    if provider_id == "auto":
        price = c["cheapest_inr"]
        base_price = c["cheapest_base_inr"]
    else:
        p_obj = next((p for p in (c.get("providers") or []) if p["provider_id"] == provider_id), None)
        price = p_obj["price_inr"] if p_obj else c["cheapest_inr"]
        base_price = p_obj["base_inr"] if p_obj else c["cheapest_base_inr"]

    bal = float(u["balance"]) if u else 0.0
    if bal < price:
        await safe_answer(call, f"Insufficient balance ({fx.fmt_money(bal, curr)}). Need {fx.fmt_money(price, curr)}.", show_alert=True)
        return

    ok = await db.adjust_balance(uid, -price, "purchase", f"otp_{svc}", f"{cid}:{provider_id}", add_spent=price)
    if not ok:
        await safe_answer(call, "Insufficient balance.", show_alert=True)
        return

    try:
        act = await ekosms.buy_number(cid, svc, max_base_price=base_price, provider_id=provider_id)
    except Exception as e:
        await db.adjust_balance(uid, price, "refund", "otp_buy_fail", f"{cid}:{provider_id}", add_spent=-price)
        await _show_ekosms_error(call, e, f"otp:c:{svc}:{cid}")
        return

    act_id = act["activation_id"]
    phone = act["phone"]
    svc_name = ekosms.service_display_name(svc, svcs)
    now = int(time.time())
    conn = await db.get_db()
    cur = await conn.execute(
        "INSERT INTO otp_orders(user_id, service_code, service_name, activation_id, country_id, country_name, provider_id, phone, price_inr, status, expires_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
        (uid, svc, svc_name, act_id, cid, c["name"], act.get("provider_id", provider_id), phone, price, now + 900, now),
    )
    otp_oid = cur.lastrowid
    await conn.execute(
        "INSERT INTO orders(user_id, category, country_code, country_name, item_ref, price_inr, status, delivery_data, created_at) VALUES (?, ?, ?, ?, ?, ?, 'waiting_code', ?, ?)",
        (uid, f"OTP · {svc_name}", c["iso"], c["name"], f"eko:{act_id}", price, f"Phone: {phone}\nService: {svc_name}", now),
    )
    await conn.commit()

    region_s = f"{pe_flag(c['flag'])} {esc(c['name'])}"
    text = (
        f"{card_head('phone', '📱', f'{svc_name.upper()} NUMBER ACTIVE')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Region', region_s)}\n"
        f"{spec('Number', f'<code>{esc(phone)}</code>')}\n"
        f"{spec('Price', f'<b>{fx.fmt_money(price, curr)}</b>')}\n"
        f"{spec('Timeout', '15 minutes (auto-refund if no SMS)')}"
        f"</blockquote>\n"
        f"{pe('clock', '⏳')} <i>Waiting for SMS code... It will update here automatically.</i>"
    )
    sent = await safe_edit(
        call.message,
        text,
        kb([
            [btn("Check SMS Now", cb=f"otp:chk:{otp_oid}", style="primary", icon=PACK_ICONS["refresh"])],
            [btn("Cancel & Refund", cb=f"otp:can:{otp_oid}", style="danger", icon=PACK_ICONS["cross"])],
        ]),
    )
    task = asyncio.create_task(
        _poll_otp_sms(bot, sent.chat.id, sent.message_id, otp_oid, act_id, uid, price, phone, c["name"], svc, svc_name, curr)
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

    try:
        chk = await ekosms.check_status(row["activation_id"])
    except Exception as e:
        await safe_answer(call, f"Error: {e}", show_alert=True)
        return

    code = chk.get("code") or ""
    sms_all = chk.get("sms") or []
    if chk.get("status") == "STATUS_OK" and code:
        all_txt = " / ".join(str(x) for x in sms_all) if len(sms_all) > 1 else code
        await conn.execute("UPDATE otp_orders SET status = 'completed', code = ? WHERE id = ?", (code, otp_oid))
        await conn.execute(
            "UPDATE orders SET status = 'completed', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
            (f"Phone: {row['phone']}\nService: {row['service_name']}\nOTP: {all_txt}", uid, f"eko:{row['activation_id']}"),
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
            f"{spec('Code', f'<code>{esc(all_txt)}</code>')}"
            f"</blockquote>"
        )
        await edit_and_answer(
            call,
            text,
            kb([
                [btn("Request Another SMS", cb=f"otp:more:{otp_oid}", style="primary", icon=PACK_ICONS["refresh"])],
                [btn("Buy Another", cb=f"otp:svc:{row['service_code']}:1:p", style="success"), btn("Main Menu", cb="menu:main", style="primary", icon=ICONS["back"])],
            ]),
            answer_text=f"Code: {code}",
        )
        return

    await safe_answer(call, "No SMS yet — keep waiting or tap again in 5s.", show_alert=False)


@router.callback_query(F.data.startswith("otp:more:"))
async def cb_otp_request_more(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    otp_oid = int(call.data.split(":")[2])
    conn = await db.get_db()
    cur = await conn.execute("SELECT * FROM otp_orders WHERE id = ? AND user_id = ?", (otp_oid, uid))
    row = await cur.fetchone()
    if not row:
        await safe_answer(call, "Order not found.", show_alert=True)
        return
    try:
        await ekosms.request_another_sms(row["activation_id"])
    except Exception as e:
        await safe_answer(call, f"Cannot request another SMS: {e}", show_alert=True)
        return

    await conn.execute("UPDATE otp_orders SET status = 'waiting_more' WHERE id = ?", (otp_oid,))
    await conn.commit()
    curr = await db.get_user_currency(uid)
    if otp_oid not in _active_otp_tasks:
        _active_otp_tasks[otp_oid] = asyncio.create_task(
            _poll_otp_sms(
                bot,
                call.message.chat.id,
                call.message.message_id,
                otp_oid,
                row["activation_id"],
                uid,
                float(row["price_inr"]),
                row["phone"],
                row["country_name"],
                row["service_code"],
                row["service_name"],
                curr,
            )
        )
    await safe_answer(call, "Requested next SMS! Waiting...")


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

    try:
        chk = await ekosms.check_status(row["activation_id"])
        if chk.get("status") == "STATUS_OK" and chk.get("code"):
            await safe_answer(call, f"Code already arrived ({chk['code']}) — cannot cancel!", show_alert=True)
            return
        res = await ekosms.cancel_activation(row["activation_id"])
        if "ACCESS_APPROVED" in res:
            await safe_answer(call, "SMS already arrived — cannot cancel!", show_alert=True)
            return
    except Exception as e:
        if getattr(e, "code", "") == "EARLY_CANCEL_DENIED":
            await safe_answer(call, "Wait a few seconds before cancelling.", show_alert=True)
            return

    masked_dd = f"Phone: {mask_phone(row['phone'])}\nService: {row['service_name']}\nStatus: Cancelled (Refunded)"
    await conn.execute("UPDATE otp_orders SET status = 'cancelled' WHERE id = ?", (otp_oid,))
    await conn.execute(
        "UPDATE orders SET status = 'refunded', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
        (masked_dd, uid, f"eko:{row['activation_id']}"),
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
            svcs = await ekosms.fetch_services()
        except Exception as e:
            await safe_send(message, f"{pe('warning', '⚠️')} {esc(e)}", kb([[btn("Back", cb="otp:home", style="success", icon=ICONS["back"])]]))
            return True

        matched = [s for s in svcs if q in s["name"].lower() or q == s["code"].lower()][:16]
        if not matched:
            await safe_send(
                message,
                f"No OTP service matched <code>{esc(raw)}</code>.",
                kb([[btn("Search Again", cb="otp:ss", style="primary", icon=ICONS["search"]), btn("Back", cb="otp:home", style="success", icon=ICONS["back"])]]),
            )
            return True

        rows = []
        for i in range(0, len(matched), 2):
            rows.append([
                btn(s["name"][:24], cb=f"otp:svc:{s['code']}:1:p", style="primary", icon=app_icon_id(s["code"]) or PACK_ICONS["phone"])
                for s in matched[i:i + 2]
            ])
        rows.append([btn("OTP Home", cb="otp:home", style="success", icon=ICONS["back"])])
        await safe_send(message, f"<b>{mbold('OTP SERVICE RESULTS')}</b>\n{DIVIDER}\nMatches for <code>{esc(raw)}</code>:", kb(rows))
        return True

    if mode == "otp_country_search":
        svc = state.get("data", {}).get("svc", "wa")
        clear_user_state(uid)
        q = raw.lower()
        q_digits = q.lstrip("+")
        try:
            countries, curr = await asyncio.gather(
                ekosms.fetch_service_countries(svc),
                db.get_user_currency(uid),
            )
        except Exception as e:
            await safe_send(message, f"{pe('warning', '⚠️')} {esc(e)}", kb([[btn("Back", cb=f"otp:svc:{svc}:1:p", style="success", icon=ICONS["back"])]]))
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
                f"No in-stock country matched <code>{esc(raw)}</code>.",
                kb([[btn("Try Again", cb=f"otp:cs:{svc}", style="primary", icon=ICONS["search"]), btn("Back", cb=f"otp:svc:{svc}:1:p", style="success", icon=ICONS["back"])]]),
            )
            return True

        rows = []
        for i in range(0, len(matched), 2):
            row = []
            for c in matched[i:i + 2]:
                f_eid = flag_icon_id(c["flag"])
                p_lbl = fx.fmt_money(c["cheapest_inr"], curr, compact=True)
                lbl = f"{c['iso']}{c['dial']} • {p_lbl}" if f_eid else f"{c['flag']} {c['iso']}{c['dial']} • {p_lbl}"
                row.append(btn(lbl, cb=f"otp:c:{svc}:{c['country_id']}", style="primary", icon=f_eid or None))
            rows.append(row)
        rows.append([btn("All Countries", cb=f"otp:svc:{svc}:1:p", style="success", icon=ICONS["back"])])
        await safe_send(message, f"<b>{mbold('COUNTRY RESULTS')}</b>\n{DIVIDER}\nCheapest options for <code>{esc(raw)}</code>:", kb(rows))
        return True

    return False
