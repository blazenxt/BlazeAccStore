import asyncio
import time
from aiogram import Bot, F, Router
from aiogram.types import CallbackQuery, Message

import db
from handlers.state import clear_user_state, set_user_state
from services import fivesim
from services.countries import matches_country_query
from services.logs import post_sale_log
from ui import DIVIDER, ICONS, btn, esc, kb, mbold, safe_edit, safe_send, scaps

router = Router()

WA_PER_PAGE = 22
_active_poll_tasks: dict[int, asyncio.Task] = {}


async def _render_wa_countries(msg: Message, user_id: int, page: int = 1, sort_dir: str = "p") -> None:
    u = await db.get_user(user_id)
    bal = float(u["balance"]) if u else 0.0
    store_name = await db.get_setting("store_name", "BLAZE")

    try:
        countries = await fivesim.fetch_whatsapp_catalog()
    except Exception as e:
        await safe_edit(
            msg,
            f"<b>{mbold(store_name)}</b>\n{DIVIDER}\n⚠ Could not load WhatsApp numbers: <code>{esc(e)}</code>",
            kb([[btn("back", cb="browse:start", style="success", icon=ICONS["back"])]]),
        )
        return

    if not countries:
        await safe_edit(
            msg,
            f"<b>{mbold(store_name)}</b>\n{DIVIDER}\nNo WhatsApp numbers available right now.",
            kb([[btn("back", cb="browse:start", style="success", icon=ICONS["back"])]]),
        )
        return

    if sort_dir == "h":
        countries.sort(key=lambda c: -c["cheapest_inr"])
        sort_lbl = "Sort  ·  Price  ·  High to Low"
        next_sort_cb = "wa:l:1:p"
    else:
        countries.sort(key=lambda c: (c["cheapest_inr"], c["name"]))
        sort_lbl = "Sort  ·  Price  ·  Low to High"
        next_sort_cb = "wa:l:1:h"

    total_numbers = sum(c["total_count"] for c in countries)
    total_countries = len(countries)
    total_pages = max(1, (total_countries + WA_PER_PAGE - 1) // WA_PER_PAGE)
    page = max(1, min(page, total_pages))
    slice_c = countries[(page - 1) * WA_PER_PAGE: page * WA_PER_PAGE]

    text = (
        f"<b>{mbold(store_name)}</b>\n"
        f"<i>{scaps('click country to view price and stock')}</i>\n"
        f"{DIVIDER}\n"
        f"<b>Balance:</b>  <code>₹{bal:.2f}</code>\n"
        f"<b>Numbers:</b>  <code>{total_numbers:,}</code>  |  <b>Countries:</b> <code>{total_countries}</code>\n"
        f"<b>Page:</b>     <code>{page} of {total_pages}</code>\n"
        f"{DIVIDER}\n"
        f"<blockquote>No code within 15 minutes = full refund to your wallet.</blockquote>"
    )

    rows = []
    for i in range(0, len(slice_c), 2):
        row = []
        for c in slice_c[i:i + 2]:
            lbl = f"{c['flag']}{c['iso']}{c['dial']} ¦ ₹{c['cheapest_inr']:.2f}"
            row.append(btn(lbl, cb=f"wa:c:{c['slug']}", style="primary"))
        rows.append(row)

    if total_pages > 1:
        prow = [
            btn(f"[{p}]" if p == page else str(p), cb=f"wa:l:{p}:{sort_dir}", style="danger")
            for p in range(1, min(total_pages, 7) + 1)
        ]
        rows.append(prow)

    rows.append([
        btn("back", cb="browse:start", style="success", icon=ICONS["back"]),
        btn("Search", cb="wa:s", style="success", icon=ICONS["search"]),
    ])
    rows.append([btn(sort_lbl, cb=next_sort_cb, style="success", icon=ICONS["sort"])])
    await safe_edit(msg, text, kb(rows))


@router.callback_query(F.data == "browse:wa")
async def cb_browse_wa(call: CallbackQuery) -> None:
    uid = call.from_user.id
    u = await db.get_user(uid)
    now = int(time.time())
    if now - int(u["wa_terms_at"]) < 36000:  # 10 hours
        await _render_wa_countries(call.message, uid, 1, "p")
        await call.answer()
        return

    text = (
        f"<b>{mbold('WHATSAPP NUMBERS')}</b>\n"
        f"<i>{scaps('terms and conditions')}</i>\n"
        f"{DIVIDER}\n\n"
        f"<b>{mbold('REFUNDS')}</b>\n"
        f"<blockquote>1.  No code within the time  =  full refund to your wallet.\n"
        f"2.  You cancel before any code arrives  =  full refund.\n"
        f"3.  <b>Once the first code arrives, the order is complete. It cannot be cancelled and no refund is given</b>, even if the code was entered wrongly or not used.</blockquote>\n\n"
        f"<b>{mbold('NOT OUR RESPONSIBILITY')}</b>\n"
        f"<blockquote>We are not responsible for anything that happens to your WhatsApp account after the code is delivered, including but not limited to: <b>logout, ban, temporary ban, restriction, spam flag, verification problems, account loss</b> or any data on it. WhatsApp may block or limit virtual numbers at any time.</blockquote>\n\n"
        f"<b>{mbold('PREVIOUS OWNER')}</b>\n"
        f"<blockquote>The number may have been used before. An old WhatsApp account or old data may still be linked to it.</blockquote>\n\n"
        f"<b>{mbold('FAIR USE')}</b>\n"
        f"<blockquote>Do not use these numbers for spam, fraud, scams or anything illegal. Accounts used this way may be blocked from the bot without a refund.</blockquote>\n\n"
        f"{DIVIDER}\n"
        f"<i>By tapping I Agree you confirm that you have read and accepted all of the above. These terms are shown once every 10 hours.</i>"
    )
    markup = kb([
        [btn("I Agree and Continue", cb="wa:ta", style="success")],
        [btn("Decline", cb="browse:start", style="danger")],
    ])
    await safe_edit(call.message, text, markup)
    await call.answer()


@router.callback_query(F.data == "wa:ta")
async def cb_wa_accept(call: CallbackQuery) -> None:
    uid = call.from_user.id
    conn = await db.get_db()
    await conn.execute("UPDATE users SET wa_terms_at = ? WHERE user_id = ?", (int(time.time()), uid))
    await conn.commit()
    await _render_wa_countries(call.message, uid, 1, "p")
    await call.answer()


@router.callback_query(F.data.startswith("wa:l:"))
async def cb_wa_list(call: CallbackQuery) -> None:
    parts = call.data.split(":")
    page = int(parts[2]) if len(parts) > 2 else 1
    sort_dir = parts[3] if len(parts) > 3 else "p"
    await _render_wa_countries(call.message, call.from_user.id, page, sort_dir)
    await call.answer()


@router.callback_query(F.data == "wa:s")
async def cb_wa_search(call: CallbackQuery) -> None:
    set_user_state(call.from_user.id, "wa_country_search", {})
    text = (
        f"<b>{mbold('WHATSAPP')}</b>\n"
        f"<i>{scaps('search a country')}</i>\n"
        f"{DIVIDER}\n"
        f"Type a country name, code or dial code:\n\n"
        f"<code>India</code>  or  <code>IN</code>  or  <code>+91</code>  or  <code>91</code>"
    )
    await safe_edit(call.message, text, kb([[btn("back", cb="wa:l:1", style="success", icon=ICONS["back"])]]))
    await call.answer()


@router.callback_query(F.data.startswith("wa:c:"))
async def cb_wa_country(call: CallbackQuery) -> None:
    slug = call.data.split(":")[2]
    countries = await fivesim.fetch_whatsapp_catalog()
    c = next((x for x in countries if x["slug"] == slug), None)
    if not c:
        await call.answer("Country unavailable.", show_alert=True)
        return

    best_rate_str = f"{c['best_rate']:.1f}%" if c["best_rate"] > 0 else "new"
    text = (
        f"<b>{mbold(c['name'].upper())}</b>\n"
        f"<i>{scaps('whatsapp number')}</i>\n"
        f"{DIVIDER}\n"
        f"{c['flag']}  <b>{esc(c['name'])}</b>  {c['dial']}\n"
        f"Numbers available :  {c['total_count']}\n"
        f"Cheapest          :  ₹{c['cheapest_inr']:.2f}\n"
        f"Operators         :  {len(c['operators'])}\n\n"
        f"<b>Auto</b> buys the cheapest number available.\n"
        f"<b>Choose operator</b> lets you pick one by price, delivery rate or stock.\n\n"
        f"<blockquote>Best delivery: {esc(c['best_operator'].title())} ({best_rate_str})</blockquote>"
    )
    markup = kb([
        [btn(f"Auto  ·  Cheapest  ₹{c['cheapest_inr']:.2f}", cb=f"wa:b:{slug}:any", style="primary")],
        [btn("Choose Operator", cb=f"wa:o:{slug}:p", style="primary")],
        [btn("back", cb="wa:l:1", style="success", icon=ICONS["back"])],
    ])
    await safe_edit(call.message, text, markup)
    await call.answer()


@router.callback_query(F.data.startswith("wa:o:"))
async def cb_wa_operators(call: CallbackQuery) -> None:
    parts = call.data.split(":")
    slug = parts[2]
    sort_mode = parts[3] if len(parts) > 3 else "p"
    countries = await fivesim.fetch_whatsapp_catalog()
    c = next((x for x in countries if x["slug"] == slug), None)
    if not c:
        await call.answer("Country unavailable.", show_alert=True)
        return

    ops = list(c["operators"])
    if sort_mode == "r":
        ops.sort(key=lambda x: (-x["rate"], x["price_inr"]))
        s_name = "Delivery %"
    elif sort_mode == "s":
        ops.sort(key=lambda x: (-x["count"], x["price_inr"]))
        s_name = "Stock"
    else:
        ops.sort(key=lambda x: x["price_inr"])
        s_name = "Cheapest"

    text = (
        f"<b>{mbold(c['name'].upper())}</b>\n"
        f"<i>{scaps('choose an operator')}</i>\n"
        f"{DIVIDER}\n"
        f"Page 1 of 1  ·  {len(ops)} operators\n"
        f"Sorted by <b>{s_name}</b>.\n"
        f"Each row: operator · price · delivery rate · numbers left.\n\n"
        f"<blockquote>Delivery rate = how often the code arrives on this operator (\"new\" = not enough data yet).</blockquote>"
    )
    rows = []
    for op in ops[:12]:
        rate_str = f"{op['rate']:.1f}%" if op["rate"] > 0 else "new"
        lbl = f"{op['operator'].title()}  ·  ₹{op['price_inr']:.2f}  ·  {rate_str}  ·  {op['count']} left"
        rows.append([btn(lbl, cb=f"wa:b:{slug}:{op['operator']}", style="primary")])

    rows.append([
        btn("• Cheapest" if sort_mode == "p" else "Cheapest", cb=f"wa:o:{slug}:p", style="primary"),
        btn("• Delivery %" if sort_mode == "r" else "Delivery %", cb=f"wa:o:{slug}:r", style="primary"),
        btn("• Stock" if sort_mode == "s" else "Stock", cb=f"wa:o:{slug}:s", style="primary"),
    ])
    rows.append([btn("back", cb=f"wa:c:{slug}", style="success", icon=ICONS["back"])])
    await safe_edit(call.message, text, kb(rows))
    await call.answer()


async def _poll_wa_sms(bot: Bot, chat_id: int, message_id: int, wa_order_id: int, activation_id: str, user_id: int, price: float, phone: str, country_name: str) -> None:
    deadline = int(time.time()) + 900  # 15 minutes
    try:
        while int(time.time()) < deadline:
            await asyncio.sleep(5)
            conn = await db.get_db()
            cur = await conn.execute("SELECT status FROM wa_orders WHERE id = ?", (wa_order_id,))
            row = await cur.fetchone()
            if not row or row["status"] != "pending":
                return

            try:
                chk = await fivesim.check_activation(activation_id)
            except Exception:
                continue

            sms_list = chk.get("sms") or []
            if sms_list:
                code = sms_list[-1].get("code") or sms_list[-1].get("text") or ""
                await conn.execute("UPDATE wa_orders SET status = 'completed', code = ? WHERE id = ?", (code, wa_order_id))
                await conn.execute(
                    "UPDATE orders SET status = 'completed', delivery_data = ? WHERE user_id = ? AND item_ref = ?",
                    (f"Phone: {phone}\nCode: {code}", user_id, f"wa:{activation_id}"),
                )
                await conn.commit()
                await post_sale_log(
                    bot=bot,
                    order_label=f"wa{wa_order_id}",
                    server_label="WhatsApp",
                    country_label=country_name,
                    phone_raw=phone,
                    amount_inr=price,
                    buyer_id=user_id,
                    is_whatsapp=True,
                )
                try:
                    await fivesim.finish_activation(activation_id)
                except Exception:
                    pass
                text = (
                    f"✅ <b>{mbold('WHATSAPP CODE RECEIVED')}</b>\n"
                    f"{DIVIDER}\n"
                    f"Country : {esc(country_name)}\n"
                    f"Number  : <code>{esc(phone)}</code>\n"
                    f"Code    : <code>{esc(code)}</code>\n"
                    f"{DIVIDER}\n"
                    f"<i>Order completed.</i>"
                )
                await bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    text=text,
                    parse_mode="HTML",
                    reply_markup=kb([[btn("Buy Another", cb="browse:wa", style="primary"), btn("Main Menu", cb="menu:main", style="success")]]),
                )
                return

        # Expired without SMS -> auto cancel & refund
        conn = await db.get_db()
        cur = await conn.execute("SELECT status FROM wa_orders WHERE id = ?", (wa_order_id,))
        row = await cur.fetchone()
        if row and row["status"] == "pending":
            try:
                await fivesim.cancel_activation(activation_id)
            except Exception:
                pass
            await conn.execute("UPDATE wa_orders SET status = 'expired' WHERE id = ?", (wa_order_id,))
            await conn.execute(
                "UPDATE orders SET status = 'refunded' WHERE user_id = ? AND item_ref = ?",
                (user_id, f"wa:{activation_id}"),
            )
            await conn.commit()
            await db.adjust_balance(user_id, price, "refund", "wa_expired", activation_id, add_spent=-price)
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=f"⏱ <b>Number Expired</b>\n\nNo code arrived in 15 minutes for <code>{esc(phone)}</code>.\n<b>₹{price:.2f}</b> has been refunded to your wallet.",
                parse_mode="HTML",
                reply_markup=kb([[btn("Try Again", cb="browse:wa", style="primary"), btn("Main Menu", cb="menu:main", style="success")]]),
            )
    finally:
        _active_poll_tasks.pop(wa_order_id, None)


@router.callback_query(F.data.startswith("wa:b:"))
async def cb_wa_buy(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    _, _, slug, operator = call.data.split(":", 3)
    countries = await fivesim.fetch_whatsapp_catalog()
    c = next((x for x in countries if x["slug"] == slug), None)
    if not c:
        await call.answer("Country unavailable.", show_alert=True)
        return

    if operator == "any":
        price = c["cheapest_inr"]
    else:
        op_obj = next((o for o in c["operators"] if o["operator"] == operator), None)
        price = op_obj["price_inr"] if op_obj else c["cheapest_inr"]

    u = await db.get_user(uid)
    bal = float(u["balance"])
    if bal < price:
        await call.answer(f"Insufficient balance (₹{bal:.2f}). Need ₹{price:.2f}.", show_alert=True)
        return

    ok = await db.adjust_balance(uid, -price, "purchase", "wa", f"{slug}:{operator}", add_spent=price)
    if not ok:
        await call.answer("Insufficient balance.", show_alert=True)
        return

    try:
        act = await fivesim.buy_activation(slug, operator)
    except Exception as e:
        await db.adjust_balance(uid, price, "refund", "wa_buy_fail", f"{slug}:{operator}", add_spent=-price)
        err = str(e)
        if "FIVESIM_KEY_MISSING" in err:
            await call.answer("5sim API key is not configured in /admin yet.", show_alert=True)
        else:
            await call.answer(f"Number unavailable: {err}", show_alert=True)
        return

    act_id = str(act["id"])
    phone = act.get("phone", "")
    now = int(time.time())
    conn = await db.get_db()
    cur = await conn.execute(
        "INSERT INTO wa_orders(user_id, activation_id, country, operator, phone, price_inr, status, expires_at, created_at) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
        (uid, act_id, c["name"], operator, phone, price, now + 900, now),
    )
    wa_oid = cur.lastrowid
    await conn.execute(
        "INSERT INTO orders(user_id, category, country_code, country_name, item_ref, price_inr, status, delivery_data, created_at) VALUES (?, 'WhatsApp', ?, ?, ?, ?, 'waiting_code', ?, ?)",
        (uid, c["iso"], c["name"], f"wa:{act_id}", price, f"Phone: {phone}", now),
    )
    await conn.commit()

    text = (
        f"📱 <b>{mbold('WHATSAPP NUMBER ACTIVE')}</b>\n"
        f"{DIVIDER}\n"
        f"Country  :  {c['flag']} {esc(c['name'])}\n"
        f"Number   :  <code>{esc(phone)}</code>\n"
        f"Price    :  <b>₹{price:.2f}</b>\n"
        f"Timeout  :  15 minutes\n"
        f"{DIVIDER}\n"
        f"<blockquote>Waiting for SMS verification code... It will appear here automatically.</blockquote>"
    )
    sent = await safe_edit(
        call.message,
        text,
        kb([[btn("Cancel & Refund", cb=f"wa:cancel:{wa_oid}", style="danger")]]),
    )
    task = asyncio.create_task(
        _poll_wa_sms(bot, sent.chat.id, sent.message_id, wa_oid, act_id, uid, price, phone, c["name"])
    )
    _active_poll_tasks[wa_oid] = task
    await call.answer("Number issued!")


@router.callback_query(F.data.startswith("wa:cancel:"))
async def cb_wa_cancel(call: CallbackQuery) -> None:
    uid = call.from_user.id
    wa_oid = int(call.data.split(":")[2])
    conn = await db.get_db()
    cur = await conn.execute("SELECT * FROM wa_orders WHERE id = ? AND user_id = ?", (wa_oid, uid))
    row = await cur.fetchone()
    if not row or row["status"] != "pending":
        await call.answer("Cannot cancel this order anymore.", show_alert=True)
        return

    try:
        chk = await fivesim.check_activation(row["activation_id"])
        if chk.get("sms"):
            await call.answer("Code already arrived — cannot cancel!", show_alert=True)
            return
        await fivesim.cancel_activation(row["activation_id"])
    except Exception:
        pass

    await conn.execute("UPDATE wa_orders SET status = 'cancelled' WHERE id = ?", (wa_oid,))
    await conn.execute(
        "UPDATE orders SET status = 'refunded' WHERE user_id = ? AND item_ref = ?",
        (uid, f"wa:{row['activation_id']}"),
    )
    await conn.commit()
    price = float(row["price_inr"])
    await db.adjust_balance(uid, price, "refund", "wa_cancel", row["activation_id"], add_spent=-price)

    await safe_edit(
        call.message,
        f"✅ <b>Order Cancelled</b>\n\n<b>₹{price:.2f}</b> has been refunded to your wallet.",
        kb([[btn("WhatsApp Numbers", cb="browse:wa", style="primary"), btn("Main Menu", cb="menu:main", style="success")]]),
    )
    await call.answer("Refunded!")


async def handle_wa_text(message: Message, state: dict) -> bool:
    if state["mode"] != "wa_country_search":
        return False
    uid = message.from_user.id
    raw = (message.text or "").strip()
    clear_user_state(uid)
    try:
        countries = await fivesim.fetch_whatsapp_catalog()
    except Exception as e:
        await safe_send(message, f"⚠ Error: <code>{esc(e)}</code>", kb([[btn("Back", cb="wa:l:1", style="success")]]))
        return True
    matched = [c for c in countries if matches_country_query(c["slug"], raw)]
    if not matched:
        await safe_send(
            message,
            f"No WhatsApp countries matched <code>{esc(raw)}</code>.",
            kb([[btn("Search Again", cb="wa:s", style="primary"), btn("Back", cb="wa:l:1", style="success")]]),
        )
        return True
    rows = [
        [btn(f"{c['flag']}{c['iso']}{c['dial']} ¦ ₹{c['cheapest_inr']:.2f}", cb=f"wa:c:{c['slug']}", style="primary")]
        for c in matched[:15]
    ]
    rows.append([btn("Back", cb="wa:l:1", style="success")])
    await safe_send(message, f"<b>{mbold('WHATSAPP SEARCH')}</b>\n{DIVIDER}\nMatches for <code>{esc(raw)}</code>:", kb(rows))
    return True
