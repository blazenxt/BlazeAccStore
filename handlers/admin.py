import asyncio
import time
from typing import Optional
from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, CallbackQuery, Message

import db
from handlers.state import clear_user_state, set_user_state
from services import cheap_api, fx, payments, tg_sessions, voltx
from services.countries import country_info, detect_country_by_phone
from services.premium_emojis import PACK_ICONS
from ui import DIVIDER, ICONS, btn, card_head, edit_and_answer, esc, get_use_icons, kb, mbold, pe, pe_flag, safe_answer, safe_edit, safe_send, set_use_icons, spec

router = Router()

CONFIG_KEYS = [
    ("cheap_api_key", "Supplier API Key", "lock"),
    ("cheap_api_base", "API Base URL", "globe"),
    ("cheap_markup_pct", "Price Markup %", "chart"),
    ("cheap_markup_inr", "Flat Markup (₹)", "money"),
    ("voltx_api_key", "OTP API Key", "lock"),
    ("voltx_base_url", "OTP Base URL", "globe"),
    ("voltx_otp_price_inr", "OTP Default (₹)", "money"),
    ("voltx_app_prices", "OTP App Rates", "tag"),
    ("upi_id", "UPI ID", "bolt"),
    ("upi_name", "UPI Merchant Name", "user"),
    ("upi_min", "UPI Min (INR)", "plus"),
    ("upi_max", "UPI Max (INR)", "top"),
    ("crypto_wallet_address", "Crypto Wallet", "coin"),
    ("ccpayment_app_id", "CCPayment App ID", "doc"),
    ("ccpayment_secret", "CCPayment Secret", "lock"),
    ("usd_to_inr", "USD→INR Rate", "exchange"),
    ("binance_pay_id", "Binance Pay ID", "cash"),
    ("referral_reward", "Referral Reward", "gift"),
    ("support_username", "Support Handle", "chat"),
    ("founder_username", "Founder Handle", "crown"),
    ("store_name", "Store Name", "fire"),
    ("sales_url", "Sales URL", "megaphone"),
    ("logs_chat_id", "Logs Channel ID", "bell"),
    ("traffic_logs_chat_id", "Live Traffic Chat", "fire"),
    ("tg_api_credentials", "TG API Pool", "phone"),
]


async def _render_admin_home(target: Message, edit: bool = True, call: Optional[CallbackQuery] = None, answer_text: Optional[str] = None) -> None:
    conn = await db.get_db()

    async def _cnt(sql: str) -> int:
        return int((await (await conn.execute(sql)).fetchone())["c"])

    async def _wallet_str() -> str:
        try:
            w = await cheap_api.get_supplier_wallet()
            return w.get("balance_display") or f"₹{w.get('balance', '0')}"
        except Exception:
            return "—"

    async def _voltx_status_str() -> str:
        try:
            svcs, price = await voltx.fetch_live_catalog()
            min_p, max_p = voltx.price_range_inr(svcs, price)
            p_min_s = fx.fmt_otp_rate(min_p, "USD", short=True)
            p_max_s = fx.fmt_otp_rate(max_p, "USD", short=True)
            p_txt = p_min_s if abs(max_p - min_p) < 0.01 else f"{p_min_s}–{p_max_s}"
            return f"{len(svcs)} Live • {p_txt}"
        except Exception:
            return "Paused"

    viewer_uid = target.chat.id if edit else (target.from_user.id if target.from_user else target.chat.id)
    u_cnt, d_cnt, s_cnt, o_cnt, sup_bal, voltx_st, api_pool, viewer_is_owner, staff, direct_pay_s, binance_s, maint_s, store_name = await asyncio.gather(
        _cnt("SELECT COUNT(*) c FROM users"),
        _cnt("SELECT COUNT(*) c FROM deposits WHERE status='pending_review' AND method NOT IN ('upi_api', 'crypto_api')"),
        _cnt("SELECT COUNT(*) c FROM manual_accounts WHERE status='available'"),
        _cnt("SELECT COUNT(*) c FROM orders"),
        _wallet_str(),
        _voltx_status_str(),
        tg_sessions.get_api_pool(),
        db.is_owner(viewer_uid),
        db.list_staff(),
        db.get_setting("direct_api_payments", "0"),
        db.get_setting("binance_enabled", "1"),
        db.get_setting("maintenance_mode", "0"),
        db.get_setting("store_name", "SGXCODEX Acc Store"),
    )
    direct_pay = direct_pay_s == "1"
    binance_on = (binance_s == "1") and (not direct_pay)
    maint_on = maint_s == "1"
    api_pool_cnt = len(api_pool)
    o_staff = sum(1 for st in staff if st["role"] == "owner")
    a_staff = sum(1 for st in staff if st["role"] == "admin")
    role_tag = "ROOT OWNER" if db.is_root_owner(viewer_uid) else ("OWNER" if viewer_is_owner else "ADMIN")
    pay_route_lbl = f"{pe('bolt', '⚡️')} <b>ON (Direct Supplier API)</b>" if direct_pay else f"{pe('lock', '🔑')} Store Credentials"
    binance_lbl = f"{pe('check', '✅')} <b>ON</b>" if binance_on else (f"{pe('cross', '❌')} <b>OFF (API Mode)</b>" if direct_pay else f"{pe('cross', '❌')} <b>OFF</b>")
    maint_lbl = f"{pe('warning', '🛠')} <b>ON (Users Blocked)</b>" if maint_on else f"{pe('check', '✅')} <b>OFF (Live)</b>"

    text = (
        f"{card_head('gear', '⚙️', f'{store_name} · CONTROL CENTER', role_tag)}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Users', f'<b>{u_cnt}</b>')}\n"
        f"{spec('Orders', f'<b>{o_cnt}</b>')}\n"
        f"{spec('Vault Stock', f'<b>{s_cnt}</b>')}\n"
        f"{spec('Pending Deposits', f'<b>{d_cnt}</b>')}\n"
        f"{spec('Team', f'<b>{o_staff} Owners · {a_staff} Admins</b>')}\n"
        f"{spec('Supplier Wallet', f'<b>{esc(sup_bal)}</b>')}\n"
        f"{spec('Live OTP Routes', f'<b>{esc(voltx_st)}</b>')}\n"
        f"{spec('Payment Route', pay_route_lbl)}\n"
        f"{spec('Binance Pay', binance_lbl)}\n"
        f"{spec('Maintenance', maint_lbl)}\n"
        f"{spec('TG API Pool', f'<b>{api_pool_cnt} pairs</b>')}"
        f"</blockquote>"
    )
    icons_on = get_use_icons()
    rows = [
        [
            btn("Deposits", cb="adm:deps", style="primary", icon=ICONS["wallet"]),
            btn("User Lookup", cb="adm:users", style="primary", icon=ICONS["profile"]),
        ],
        [
            btn("Vault Stock", cb="adm:stock", style="primary", icon=ICONS["orders"]),
            btn("Access Gate", cb="adm:fsub", style="primary", icon=ICONS["sales"]),
        ],
    ]
    if viewer_is_owner:
        rows.append([
            btn("Team", cb="adm:team", style="primary", icon=PACK_ICONS["crown"]),
            btn("API & Payments", cb="adm:cfg", style="primary", icon=ICONS["add_funds"]),
        ])
        rows.append([
            btn("Top-Up TG API", cb="adm:suptop", style="success", icon=ICONS["wallet"]),
            btn("Live OTP Console", url="https://voltxsms.com/mapp/#/dialer/console", style="primary", icon=PACK_ICONS["phone"]),
        ])
        rows.append([
            btn(f"Direct API Pay: {'ON' if direct_pay else 'OFF'}", cb="adm:togdirectpay", style="success" if direct_pay else "danger", icon=PACK_ICONS["bolt"]),
            btn(f"Binance Pay: {'ON' if binance_on else 'OFF'}", cb="adm:togbinance", style="success" if binance_on else "danger", icon=ICONS["binance"]),
        ])
        rows.append([
            btn(
                f"Maintenance: {'ON' if maint_on else 'OFF'}",
                cb="adm:togmaint",
                style="danger" if maint_on else "primary",
                icon=PACK_ICONS["warning"] if maint_on else PACK_ICONS["gear"],
            ),
        ])
    rows.extend([
        [
            btn("Broadcast", cb="adm:bc", style="primary", icon=ICONS["support"]),
            btn("Flush Cache", cb="adm:clearcache", style="danger", icon=PACK_ICONS["refresh"]),
        ],
        [
            btn(f"Icons: {'ON' if icons_on else 'OFF'}", cb="adm:togicons", style="success" if icons_on else "danger", icon=PACK_ICONS["sparkle"]),
            btn("Home", cb="menu:main", style="success", icon=ICONS["back"]),
        ],
    ])
    markup = kb(rows)
    if call is not None:
        await edit_and_answer(call, text, markup, answer_text)
    elif edit:
        await safe_edit(target, text, markup)
    else:
        await safe_send(target, text, markup)


@router.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    if not await db.is_admin(message.from_user.id):
        return
    clear_user_state(message.from_user.id)
    await tg_sessions.cancel_phone_login(message.from_user.id)
    await _render_admin_home(message, edit=False)


@router.callback_query(F.data == "adm:home")
async def cb_admin_home(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        await safe_answer(call, "Unauthorized", show_alert=True)
        return
    clear_user_state(call.from_user.id)
    await tg_sessions.cancel_phone_login(call.from_user.id)
    await _render_admin_home(call.message, edit=True, call=call)


@router.callback_query(F.data == "adm:togicons")
async def cb_toggle_icons(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    new_val = not get_use_icons()
    set_use_icons(new_val)
    await db.set_setting("use_button_icons", "1" if new_val else "0")
    await _render_admin_home(call.message, edit=True, call=call, answer_text=f"Button icons {'enabled' if new_val else 'disabled'}.")


@router.callback_query(F.data == "adm:togdirectpay")
async def cb_toggle_direct_pay(call: CallbackQuery) -> None:
    if not await db.is_owner(call.from_user.id):
        await safe_answer(call, "Only Owners can change payment routing.", show_alert=True)
        return
    cur = await db.get_setting("direct_api_payments", "0")
    new_val = "0" if cur == "1" else "1"
    await db.set_setting("direct_api_payments", new_val)
    msg = (
        "Direct API Pay ON — payments route to Supplier API (Binance Pay OFF)."
        if new_val == "1"
        else "Direct API Pay OFF — payments route to Store Credentials!"
    )
    await _render_admin_home(call.message, edit=True, call=call, answer_text=msg)


@router.callback_query(F.data.startswith("adm:togbinance"))
async def cb_toggle_binance(call: CallbackQuery) -> None:
    if not await db.is_owner(call.from_user.id):
        await safe_answer(call, "Only Owners can toggle Binance Pay.", show_alert=True)
        return
    if await db.get_setting("direct_api_payments", "0") == "1":
        await safe_answer(
            call,
            "Binance Pay stays OFF while Direct API Pay is ON. Turn OFF Direct API Pay first.",
            show_alert=True,
        )
        return
    cur = await db.get_setting("binance_enabled", "1")
    new_val = "0" if cur == "1" else "1"
    await db.set_setting("binance_enabled", new_val)
    msg = "Binance Pay ON — users can deposit via Binance Pay." if new_val == "1" else "Binance Pay OFF — hidden from deposit menu."
    if call.data == "adm:togbinance:cfg":
        await cb_adm_cfg(call, answer_text=msg)
    else:
        await _render_admin_home(call.message, edit=True, call=call, answer_text=msg)


@router.callback_query(F.data == "adm:togmaint")
async def cb_toggle_maintenance(call: CallbackQuery) -> None:
    if not await db.is_owner(call.from_user.id):
        await safe_answer(call, "Only Owners can toggle Maintenance Mode.", show_alert=True)
        return
    cur = await db.get_setting("maintenance_mode", "0")
    new_val = "0" if cur == "1" else "1"
    await db.set_setting("maintenance_mode", new_val)
    msg = (
        "Maintenance Mode ON — only Admins/Owners can use the bot."
        if new_val == "1"
        else "Maintenance Mode OFF — store is live for all users!"
    )
    await _render_admin_home(call.message, edit=True, call=call, answer_text=msg)


@router.callback_query(F.data == "adm:clearcache")
async def cb_clear_cache(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    cheap_api.clear_cache()
    voltx.clear_cache()
    await call.answer("Catalog cache cleared!", show_alert=True)


@router.callback_query(F.data == "adm:deps")
async def cb_admin_deps(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    conn = await db.get_db()
    cur = await conn.execute(
        "SELECT * FROM deposits WHERE status = 'pending_review' AND method NOT IN ('upi_api', 'crypto_api') ORDER BY id ASC LIMIT 10"
    )
    rows = await cur.fetchall()
    if not rows:
        await edit_and_answer(
            call,
            f"{pe('cash', '💳')} <b>{mbold('PENDING DEPOSITS')}</b>\n{DIVIDER}\nNo pending deposits.",
            kb([[btn("Back", cb="adm:home", style="success", icon=ICONS["back"])]]),
        )
        return

    lines = [f"{pe('cash', '💳')} <b>{mbold('PENDING DEPOSITS')}</b>", DIVIDER]
    btns = []
    for d in rows:
        lines.append(
            f"<code>#{d['id']}</code>  User <code>{d['user_id']}</code>  ·  <b>₹{float(d['amount_inr']):.2f}</b>  ({esc(d['method'])})  Ref: <code>{esc(d['utr_or_txid'])}</code>"
        )
        btns.append([
            btn(f"Approve #{d['id']} (₹{float(d['amount_inr']):g})", cb=f"adm:dep_ok:{d['id']}", style="success", icon=PACK_ICONS["check"]),
            btn(f"Reject #{d['id']}", cb=f"adm:dep_no:{d['id']}", style="danger", icon=PACK_ICONS["cross"]),
        ])
    btns.append([btn("Back", cb="adm:home", style="success", icon=ICONS["back"])])
    await edit_and_answer(call, "\n".join(lines), kb(btns))


@router.callback_query(F.data.startswith("adm:dep_ok:"))
async def cb_dep_approve(call: CallbackQuery, bot: Bot) -> None:
    if not await db.is_admin(call.from_user.id):
        await call.answer("Unauthorized", show_alert=True)
        return
    dep_id = int(call.data.split(":")[2])
    approved = await db.approve_deposit_if_pending(dep_id)
    if not approved:
        await call.answer("Already processed.", show_alert=True)
        return
    amt = float(approved["amount_inr"])
    await db.adjust_balance(
        int(approved["user_id"]), amt, "deposit", approved["method"], approved["utr_or_txid"], add_deposited=amt
    )
    buyer_curr = await db.get_user_currency(int(approved["user_id"]))
    buyer_disp = fx.fmt_money(amt, buyer_curr)
    try:
        await bot.send_message(
            int(approved["user_id"]),
            f"{pe('check', '✅')} <b>Deposit #{dep_id} Approved!</b>\n\n<b>{buyer_disp}</b> has been added to your wallet.",
            parse_mode="HTML",
        )
    except Exception:
        pass
    await call.answer(f"Approved ₹{amt:.2f}!", show_alert=True)
    await safe_edit(call.message, f"{pe('check', '✅')} Deposit #{dep_id} (₹{amt:.2f}) approved by admin.", kb([[btn("Admin Panel", cb="adm:home", style="primary", icon=PACK_ICONS["gear"])]]))


@router.callback_query(F.data.startswith("adm:dep_no:"))
async def cb_dep_reject(call: CallbackQuery, bot: Bot) -> None:
    if not await db.is_admin(call.from_user.id):
        await call.answer("Unauthorized", show_alert=True)
        return
    dep_id = int(call.data.split(":")[2])
    conn = await db.get_db()
    cur = await conn.execute("SELECT * FROM deposits WHERE id = ?", (dep_id,))
    d = await cur.fetchone()
    if not d or d["status"] != "pending_review":
        await call.answer("Already processed.", show_alert=True)
        return
    await conn.execute("UPDATE deposits SET status = 'rejected' WHERE id = ?", (dep_id,))
    await conn.commit()
    try:
        await bot.send_message(
            int(d["user_id"]),
            f"{pe('cross', '❌')} <b>Deposit #{dep_id} Rejected</b>\n\nReference <code>{esc(d['utr_or_txid'])}</code> could not be verified. Contact support if needed.",
            parse_mode="HTML",
        )
    except Exception:
        pass
    await call.answer("Rejected.", show_alert=True)
    await safe_edit(call.message, f"{pe('cross', '❌')} Deposit #{dep_id} rejected.", kb([[btn("Admin Panel", cb="adm:home", style="primary", icon=PACK_ICONS["gear"])]]))


@router.callback_query(F.data == "adm:users")
async def cb_adm_users(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    set_user_state(call.from_user.id, "adm_lookup_user", {})
    await edit_and_answer(
        call,
        f"{pe('user', '👤')} <b>{mbold('MANAGE USER')}</b>\n{DIVIDER}\nSend the <b>User ID</b> (e.g. <code>8708907310</code>):",
        kb([[btn("Cancel", cb="adm:home", style="danger", icon=PACK_ICONS["cross"])]]),
    )


async def _show_admin_user_card(target: Message, target_uid: int, viewer_uid: int, edit: bool = False, call: Optional[CallbackQuery] = None, answer_text: Optional[str] = None) -> None:
    u = await db.get_user(target_uid)
    if not u:
        msg = f"{pe('cross', '❌')} User <code>{target_uid}</code> not found in database."
        markup = kb([[btn("Back", cb="adm:home", style="success", icon=ICONS["back"])]])
        if edit:
            await safe_edit(target, msg, markup)
        else:
            await safe_send(target, msg, markup)
        return
    t_role = await db.get_staff_role(target_uid)
    if db.is_root_owner(target_uid):
        role_lbl = f"{pe('crown', '👑')} Root Owner"
    elif t_role == "owner":
        role_lbl = f"{pe('crown', '👑')} Owner"
    elif t_role == "admin":
        role_lbl = f"{pe('lock', '🔑')} Admin"
    else:
        role_lbl = "User"
    uname_s = f"@{esc(u['username'] or '—')}"
    bal_s = f"<b>₹{float(u['balance']):.2f}</b>"
    dep_s = f"₹{float(u['deposited']):.2f}"
    spent_s = f"₹{float(u['spent']):.2f}"
    text = (
        f"{card_head('user', '👤', f'USER {target_uid}')}\n{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Name', esc(u['first_name']))}\n"
        f"{spec('Handle', uname_s)}\n"
        f"{spec('Role', role_lbl)}\n"
        f"{spec('Wallet', bal_s)}\n"
        f"{spec('Deposited', dep_s)}\n"
        f"{spec('Spent', spent_s)}\n"
        f"{spec('Banned', 'Yes' if u['is_banned'] else 'No')}"
        f"</blockquote>"
    )
    rows = [
        [
            btn("Add Balance", cb=f"adm:bal:{target_uid}:add", style="success", icon=PACK_ICONS["plus"]),
            btn("Deduct Balance", cb=f"adm:bal:{target_uid}:sub", style="danger", icon=PACK_ICONS["cross"]),
        ],
        [
            btn("Unban User" if u["is_banned"] else "Ban User", cb=f"adm:ban:{target_uid}", style="success" if u["is_banned"] else "danger", icon=PACK_ICONS["check"] if u["is_banned"] else PACK_ICONS["ban"]),
        ],
    ]
    if await db.is_owner(viewer_uid) and not db.is_root_owner(target_uid):
        role_row = []
        if t_role != "owner":
            role_row.append(btn("Make Owner", cb=f"adm:role:{target_uid}:owner", style="primary", icon=PACK_ICONS["crown"]))
        if t_role != "admin":
            role_row.append(btn("Make Admin", cb=f"adm:role:{target_uid}:admin", style="primary", icon=PACK_ICONS["lock"]))
        if t_role in ("owner", "admin"):
            role_row.append(btn("Remove Staff", cb=f"adm:role:{target_uid}:user", style="danger", icon=PACK_ICONS["trash"]))
        if role_row:
            rows.append(role_row)
    rows.append([btn("Control Center", cb="adm:home", style="success", icon=ICONS["back"])])
    markup = kb(rows)
    if call is not None:
        await edit_and_answer(call, text, markup, answer_text)
    elif edit:
        await safe_edit(target, text, markup)
    else:
        await safe_send(target, text, markup)


@router.callback_query(F.data.startswith("adm:bal:"))
async def cb_adm_bal(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    _, _, uid_str, op = call.data.split(":")
    set_user_state(call.from_user.id, "adm_bal_amt", {"target_uid": int(uid_str), "op": op})
    verb = "add to" if op == "add" else "deduct from"
    await edit_and_answer(
        call,
        f"Send INR amount to {verb} user <code>{uid_str}</code>:",
        kb([[btn("Cancel", cb="adm:home", style="danger", icon=PACK_ICONS["cross"])]]),
    )


@router.callback_query(F.data.startswith("adm:ban:"))
async def cb_adm_ban(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    target_uid = int(call.data.split(":")[2])
    u = await db.get_user(target_uid)
    if not u:
        return
    new_val = 0 if u["is_banned"] else 1
    conn = await db.get_db()
    await conn.execute("UPDATE users SET is_banned = ? WHERE user_id = ?", (new_val, target_uid))
    await conn.commit()
    await _show_admin_user_card(call.message, target_uid, call.from_user.id, edit=True, call=call, answer_text="Updated.")


@router.callback_query(F.data.startswith("adm:role:"))
async def cb_adm_user_role(call: CallbackQuery, bot: Bot) -> None:
    if not await db.is_owner(call.from_user.id):
        await call.answer("Only Owners can manage Admins & Owners.", show_alert=True)
        return
    _, _, uid_str, new_role = call.data.split(":")
    target_uid = int(uid_str)
    if db.is_root_owner(target_uid):
        await call.answer("Root Owner cannot be modified.", show_alert=True)
        return
    if target_uid == call.from_user.id and new_role != "owner":
        await call.answer("You cannot demote yourself.", show_alert=True)
        return
    if new_role == "user":
        await db.remove_staff(target_uid)
        await call.answer("Removed from staff.")
    else:
        await db.set_staff_role(target_uid, new_role, call.from_user.id)
        await call.answer(f"Set role to {new_role.title()}!")
        try:
            await bot.send_message(
                target_uid,
                f"{pe('crown', '👑')} You have been promoted to <b>{new_role.title()}</b>! Use /admin to open the Control Center.",
                parse_mode="HTML",
            )
        except Exception:
            pass
    await _show_admin_user_card(call.message, target_uid, call.from_user.id, edit=True)


async def _render_team_panel(target: Message, edit: bool = True, call: Optional[CallbackQuery] = None, answer_text: Optional[str] = None) -> None:
    staff = await db.list_staff()
    owners = [s for s in staff if s["role"] == "owner"]
    admins = [s for s in staff if s["role"] == "admin"]
    lines = [
        card_head("crown", "👑", "TEAM & OWNERS", f"{len(owners)} Owners · {len(admins)} Admins"),
        DIVIDER,
        "<blockquote>",
    ]
    btns = [[
        btn("Add Owner", cb="adm:team_add:owner", style="success", icon=PACK_ICONS["crown"]),
        btn("Add Admin", cb="adm:team_add:admin", style="primary", icon=PACK_ICONS["plus"]),
    ]]
    for st in staff:
        uid = st["user_id"]
        handle = f"@{esc(st['username'])}" if st["username"] else (esc(st["first_name"]) or f"ID {uid}")
        if st["is_root"]:
            lines.append(f"{pe('crown', '👑')} <b>Root Owner</b>  ›  {handle} (<code>{uid}</code>)")
        elif st["role"] == "owner":
            lines.append(f"{pe('crown', '👑')} <b>Owner</b>  ›  {handle} (<code>{uid}</code>)")
            btns.append([
                btn(f"Owner · {st['first_name'] or uid} → Admin", cb=f"adm:team_tog:{uid}", style="primary", icon=PACK_ICONS["lock"]),
                btn("Remove", cb=f"adm:team_del:{uid}", style="danger", icon=PACK_ICONS["trash"]),
            ])
        else:
            lines.append(f"{pe('lock', '🔑')} <b>Admin</b>  ›  {handle} (<code>{uid}</code>)")
            btns.append([
                btn(f"Admin · {st['first_name'] or uid} → Owner", cb=f"adm:team_tog:{uid}", style="primary", icon=PACK_ICONS["crown"]),
                btn("Remove", cb=f"adm:team_del:{uid}", style="danger", icon=PACK_ICONS["trash"]),
            ])
    lines.append("</blockquote>")
    lines.append("<i>Owners have full access (Team + API/Payments). Admins manage orders, stock & users.</i>")
    btns.append([btn("Control Center", cb="adm:home", style="success", icon=ICONS["back"])])
    if call is not None:
        await edit_and_answer(call, "\n".join(lines), kb(btns), answer_text)
    elif edit:
        await safe_edit(target, "\n".join(lines), kb(btns))
    else:
        await safe_send(target, "\n".join(lines), kb(btns))


@router.callback_query(F.data == "adm:team")
async def cb_adm_team(call: CallbackQuery) -> None:
    if not await db.is_owner(call.from_user.id):
        await call.answer("Only Owners can manage Admins & Owners.", show_alert=True)
        return
    clear_user_state(call.from_user.id)
    await _render_team_panel(call.message, edit=True, call=call)


@router.callback_query(F.data.startswith("adm:team_add:"))
async def cb_adm_team_add(call: CallbackQuery) -> None:
    if not await db.is_owner(call.from_user.id):
        await call.answer("Only Owners can manage Admins & Owners.", show_alert=True)
        return
    role = call.data.split(":")[2]
    set_user_state(call.from_user.id, "adm_team_add", {"role": role})
    title = "ADD OWNER" if role == "owner" else "ADD ADMIN"
    ico = "crown" if role == "owner" else "lock"
    fb = "👑" if role == "owner" else "🔑"
    await edit_and_answer(
        call,
        f"{card_head(ico, fb, title)}\n{DIVIDER}\n"
        f"Send the user's <b>Telegram ID</b> (or <code>@username</code> if they already started the bot):",
        kb([[btn("Cancel", cb="adm:team", style="danger", icon=PACK_ICONS["cross"])]]),
    )


@router.callback_query(F.data.startswith("adm:team_tog:"))
async def cb_adm_team_tog(call: CallbackQuery) -> None:
    if not await db.is_owner(call.from_user.id):
        await call.answer("Only Owners can manage Admins & Owners.", show_alert=True)
        return
    tuid = int(call.data.split(":")[2])
    if db.is_root_owner(tuid):
        await call.answer("Root Owner cannot be changed.", show_alert=True)
        return
    if tuid == call.from_user.id:
        await call.answer("You cannot demote yourself.", show_alert=True)
        return
    cur_role = await db.get_staff_role(tuid)
    new_role = "admin" if cur_role == "owner" else "owner"
    await db.set_staff_role(tuid, new_role, call.from_user.id)
    await _render_team_panel(call.message, edit=True, call=call, answer_text=f"Changed to {new_role.title()}!")


@router.callback_query(F.data.startswith("adm:team_del:"))
async def cb_adm_team_del(call: CallbackQuery) -> None:
    if not await db.is_owner(call.from_user.id):
        await call.answer("Only Owners can manage Admins & Owners.", show_alert=True)
        return
    tuid = int(call.data.split(":")[2])
    if db.is_root_owner(tuid):
        await call.answer("Root Owner cannot be removed.", show_alert=True)
        return
    if tuid == call.from_user.id:
        await call.answer("You cannot remove yourself.", show_alert=True)
        return
    await db.remove_staff(tuid)
    await _render_team_panel(call.message, edit=True, call=call, answer_text="Removed from team.")


@router.callback_query(F.data == "adm:stock")
async def cb_adm_stock(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    clear_user_state(call.from_user.id)
    await tg_sessions.cancel_phone_login(call.from_user.id)
    conn = await db.get_db()
    cur = await conn.execute(
        "SELECT id, country_code, price_inr, origin FROM manual_accounts WHERE status = 'available' ORDER BY id DESC LIMIT 10"
    )
    rows = await cur.fetchall()
    lines = [f"{pe('box', '📦')} <b>{mbold('TELEGRAM STOCK')}</b>", DIVIDER]
    btns = [[
        btn("Login via Phone", cb="adm:stock_login", style="success", icon=PACK_ICONS["phone"]),
        btn("Bulk Text Add", cb="adm:stock_add", style="primary", icon=PACK_ICONS["doc"]),
    ]]
    if not rows:
        lines.append("No accounts in stock.")
    else:
        for r in rows:
            lines.append(f"<code>#{r['id']}</code>  {r['country_code']}  ·  ₹{float(r['price_inr']):.2f}  ({esc(r['origin'])})")
            btns.append([btn(f"Delete #{r['id']} ({r['country_code']} ₹{float(r['price_inr']):g})", cb=f"adm:stock_del:{r['id']}", style="danger", icon=PACK_ICONS["trash"])])
    btns.append([btn("Back", cb="adm:home", style="success", icon=ICONS["back"])])
    await edit_and_answer(call, "\n".join(lines), kb(btns))


@router.callback_query(F.data == "adm:stock_login")
async def cb_adm_stock_login(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    await tg_sessions.cancel_phone_login(call.from_user.id)
    set_user_state(call.from_user.id, "adm_login_phone", {})
    await edit_and_answer(
        call,
        f"{pe('phone', '📱')} <b>{mbold('LOGIN ACCOUNT VIA PHONE')}</b>\n{DIVIDER}\n"
        f"Send the Telegram account's <b>phone number</b> with country code:\n\n"
        f"Example: <code>+919876543210</code>",
        kb([[btn("Cancel", cb="adm:stock_cancel", style="danger", icon=PACK_ICONS["cross"])]]),
    )


@router.callback_query(F.data == "adm:stock_resend")
async def cb_adm_stock_resend(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    res = await tg_sessions.resend_phone_otp(call.from_user.id)
    await call.answer(res.get("message") or f"OTP resent to {res.get('phone')}", show_alert=True)


@router.callback_query(F.data == "adm:stock_cancel")
async def cb_adm_stock_cancel(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    clear_user_state(call.from_user.id)
    await tg_sessions.cancel_phone_login(call.from_user.id)
    await cb_adm_stock(call)


@router.callback_query(F.data == "adm:stock_add")
async def cb_adm_stock_add(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    set_user_state(call.from_user.id, "adm_stock_add", {})
    await edit_and_answer(
        call,
        f"{pe('plus', '➕')} <b>ADD TELEGRAM ACCOUNT(S)</b>\n{DIVIDER}\n"
        f"Send one or more lines in this format:\n"
        f"<code>CC | PriceINR | Origin | LoginData</code>\n\n"
        f"Example:\n<code>IN | 35 | Autoreg | +919876543210 | 2FA: none | session_link</code>",
        kb([[btn("Cancel", cb="adm:stock", style="danger", icon=PACK_ICONS["cross"])]]),
    )


@router.callback_query(F.data.startswith("adm:stock_del:"))
async def cb_adm_stock_del(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    sid = int(call.data.split(":")[2])
    conn = await db.get_db()
    await conn.execute("DELETE FROM manual_accounts WHERE id = ?", (sid,))
    await conn.commit()
    await call.answer("Deleted.")
    await cb_adm_stock(call)


@router.callback_query(F.data == "adm:fsub")
async def cb_adm_fsub(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    enabled = await db.get_setting("fsub_enabled", "1") == "1"
    channels = await db.get_fsub_channels(only_enabled=False)
    lines = [
        f"{pe('bell', '🔔')} <b>{mbold('FORCE-SUB CHANNELS')}</b>",
        f"Global Status: <b>{'ON' if enabled else 'OFF'}</b>",
        DIVIDER,
    ]
    btns = [
        [btn(f"Global Force-Sub: {'ON' if enabled else 'OFF'}", cb="adm:fsub_toggle_global", style="success" if enabled else "danger", icon=PACK_ICONS["check"] if enabled else PACK_ICONS["cross"])],
        [btn("Add Channel", cb="adm:fsub_add", style="primary", icon=PACK_ICONS["plus"])],
    ]
    for ch in channels:
        st = pe("check", "✅") if ch["enabled"] else pe("cross", "❌")
        lines.append(f"{st} <b>{esc(ch['title'])}</b> (<code>{ch['chat_id']}</code>)\n{esc(ch['invite_link'])}")
        btns.append([
            btn(f"{ch['title']}", cb=f"adm:fsub_tog:{ch['id']}", style="primary", icon=PACK_ICONS["check"] if ch["enabled"] else PACK_ICONS["cross"]),
            btn("Delete", cb=f"adm:fsub_del:{ch['id']}", style="danger", icon=PACK_ICONS["trash"]),
        ])
    btns.append([btn("Back", cb="adm:home", style="success", icon=ICONS["back"])])
    await edit_and_answer(call, "\n".join(lines), kb(btns))


@router.callback_query(F.data == "adm:fsub_toggle_global")
async def cb_fsub_global(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    cur = await db.get_setting("fsub_enabled", "1")
    await db.set_setting("fsub_enabled", "0" if cur == "1" else "1")
    from handlers.onboarding import invalidate_fsub_pass_cache
    invalidate_fsub_pass_cache()
    await cb_adm_fsub(call)


@router.callback_query(F.data.startswith("adm:fsub_tog:"))
async def cb_fsub_tog(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    cid = int(call.data.split(":")[2])
    conn = await db.get_db()
    await conn.execute("UPDATE fsub_channels SET enabled = 1 - enabled WHERE id = ?", (cid,))
    await conn.commit()
    db.invalidate_fsub_cache()
    from handlers.onboarding import invalidate_fsub_pass_cache
    invalidate_fsub_pass_cache()
    await cb_adm_fsub(call)


@router.callback_query(F.data.startswith("adm:fsub_del:"))
async def cb_fsub_del(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    cid = int(call.data.split(":")[2])
    conn = await db.get_db()
    await conn.execute("DELETE FROM fsub_channels WHERE id = ?", (cid,))
    await conn.commit()
    db.invalidate_fsub_cache()
    from handlers.onboarding import invalidate_fsub_pass_cache
    invalidate_fsub_pass_cache()
    await cb_adm_fsub(call)


@router.callback_query(F.data == "adm:fsub_add")
async def cb_fsub_add(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    set_user_state(call.from_user.id, "adm_fsub_add", {})
    await edit_and_answer(
        call,
        f"{pe('plus', '➕')} <b>ADD FORCE-SUB CHANNEL</b>\n{DIVIDER}\n"
        f"Make sure the bot is Admin in that channel, then send:\n"
        f"<code>chat_id | Title | https://t.me/+invite</code>",
        kb([[btn("Cancel", cb="adm:fsub", style="danger", icon=PACK_ICONS["cross"])]]),
    )


@router.callback_query(F.data == "adm:cfg")
async def cb_adm_cfg(call: CallbackQuery, answer_text: Optional[str] = None) -> None:
    if not await db.is_owner(call.from_user.id):
        await call.answer("Only Owners can edit API & Payment settings.", show_alert=True)
        return
    s = await db.get_all_settings()
    lines = [f"{card_head('lock', '🔑', 'API & PAYMENT SETTINGS')}", DIVIDER, "<blockquote>"]
    btns = []
    row = []
    btn_icon_map = {
        "upi_id": ICONS["upi"],
        "binance_pay_id": ICONS["binance"],
        "cheap_api_base": PACK_ICONS["link"],
        "tg_api_credentials": PACK_ICONS["phone"],
    }
    ico_fallbacks = {
        "lock": "🔑", "globe": "🌐", "chart": "📊", "money": "💰",
        "bolt": "⚡️", "user": "👤", "plus": "➕", "top": "🔝",
        "coin": "🪙", "doc": "📝", "exchange": "💱", "cash": "💵",
        "gift": "🎁", "chat": "💬", "crown": "👑", "fire": "🔥",
        "megaphone": "📣", "bell": "🔔", "phone": "📱",
    }
    for key, label, ico_key in CONFIG_KEYS:
        val = s.get(key, "")
        if key == "tg_api_credentials":
            cnt = len(tg_sessions.parse_api_credentials(val))
            disp = f"{pe('check', '✅')} <code>{cnt} pairs</code>" if cnt else f"{pe('cross', '❌')} <code>Not set</code>"
        elif "token" in key or "secret" in key or "key" in key:
            disp = f"{pe('check', '✅')} <code>Set</code>" if val else f"{pe('cross', '❌')} <code>Not set</code>"
        else:
            disp = f"<code>{esc(val or '—')}</code>"
        lines.append(f"{pe(ico_key, ico_fallbacks.get(ico_key, '✨'))} <b>{label}</b>  ›  {disp}")
        b_ico = btn_icon_map.get(key) or PACK_ICONS.get(ico_key) or ICONS.get("orders")
        row.append(btn(label, cb=f"adm:set:{key}", style="primary", icon=b_ico))
        if len(row) == 2:
            btns.append(row)
            row = []
    lines.append("</blockquote>")
    if row:
        btns.append(row)
    auto_fx = s.get("auto_sync_usd", "1") == "1"
    direct_pay = s.get("direct_api_payments", "0") == "1"
    binance_on = (s.get("binance_enabled", "1") == "1") and (not direct_pay)
    fx_st = fx.get_fx_status()
    binance_st_txt = "OFF (API Mode ON)" if direct_pay else ("ON" if binance_on else "OFF")
    lines.append(
        f"{pe('cash', '💵')} <b>Binance Pay:</b> <code>{binance_st_txt}</code>\n"
        f"{pe('exchange', '💱')} <b>24/7 FX Sync:</b> <code>{'ON' if auto_fx else 'OFF'}</code> · "
        f"<code>1$ = ₹{fx_st['rate']:.2f}</code> <i>({esc(fx_st['source'])})</i>"
    )
    btns.append([
        btn(f"Binance Pay: {'ON' if binance_on else 'OFF'}", cb="adm:togbinance:cfg", style="success" if binance_on else "danger", icon=ICONS["binance"]),
    ])
    btns.append([
        btn(f"24/7 FX Sync: {'ON' if auto_fx else 'OFF'}", cb="adm:fx_tog", style="success" if auto_fx else "danger", icon=PACK_ICONS["refresh"]),
        btn("Sync Live FX Now", cb="adm:fx_sync", style="primary", icon=PACK_ICONS["exchange"]),
    ])
    btns.append([btn("Control Center", cb="adm:home", style="success", icon=ICONS["back"])])
    await edit_and_answer(call, "\n".join(lines), kb(btns), answer_text)


@router.callback_query(F.data == "adm:fx_tog")
async def cb_adm_fx_toggle(call: CallbackQuery) -> None:
    if not await db.is_owner(call.from_user.id):
        await safe_answer(call, "Unauthorized", show_alert=True)
        return
    cur = await db.get_setting("auto_sync_usd", "1")
    new_v = "0" if cur == "1" else "1"
    await db.set_setting("auto_sync_usd", new_v)
    if new_v == "1":
        await fx.sync_live_rate(force=True)
    await cb_adm_cfg(call)


@router.callback_query(F.data == "adm:fx_sync")
async def cb_adm_fx_sync(call: CallbackQuery) -> None:
    if not await db.is_owner(call.from_user.id):
        await safe_answer(call, "Unauthorized", show_alert=True)
        return
    rate = await fx.sync_live_rate(force=True)
    if rate:
        await cb_adm_cfg(call)
    else:
        await safe_answer(call, "Could not reach FX API right now.", show_alert=True)


@router.callback_query(F.data.startswith("adm:set:"))
async def cb_adm_set_key(call: CallbackQuery) -> None:
    if not await db.is_owner(call.from_user.id):
        await call.answer("Only Owners can edit settings.", show_alert=True)
        return
    key = call.data.split(":", 2)[2]
    set_user_state(call.from_user.id, "adm_set_key", {"key": key})
    cur = await db.get_setting(key, "")
    is_secret = key == "tg_api_credentials" or any(t in key for t in ("token", "secret", "key"))
    cur_disp = "(hidden)" if (is_secret and cur) else (cur or "(empty)")
    await edit_and_answer(
        call,
        f"Edit <b>{esc(key)}</b>\nCurrent: <code>{esc(cur_disp)}</code>\n\nSend new value (or <code>CLEAR</code> to empty):",
        kb([[btn("Cancel", cb="adm:cfg", style="danger", icon=PACK_ICONS["cross"])]]),
    )


@router.callback_query(F.data == "adm:bc")
async def cb_adm_bc(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    set_user_state(call.from_user.id, "adm_broadcast", {})
    await edit_and_answer(
        call,
        f"{pe('megaphone', '📣')} <b>{mbold('BROADCAST')}</b>\n{DIVIDER}\nSend the message (HTML supported) to broadcast to all users:",
        kb([[btn("Cancel", cb="adm:home", style="danger", icon=PACK_ICONS["cross"])]]),
    )


def _parse_dismissed_topups(raw: str) -> set[int]:
    out: set[int] = set()
    for part in str(raw or "").split(","):
        part = part.strip()
        if part.isdigit():
            out.add(int(part))
    return out


async def _dismiss_supplier_topup(tid: int) -> None:
    cur = _parse_dismissed_topups(await db.get_setting("dismissed_supplier_topups", ""))
    cur.add(int(tid))
    kept = sorted(cur)[-30:]
    await db.set_setting("dismissed_supplier_topups", ",".join(str(x) for x in kept))


async def _render_supplier_wallet(target: Message, call: Optional[CallbackQuery] = None, answer_text: Optional[str] = None) -> None:
    try:
        wallet, topups_res, dismissed_raw = await asyncio.gather(
            cheap_api.get_supplier_wallet(force=True),
            cheap_api.list_supplier_topups(limit=5),
            db.get_setting("dismissed_supplier_topups", ""),
        )
    except Exception as e:
        err_txt = f"{card_head('money', '💰', 'SUPPLIER WALLET')}\n{DIVIDER}\n{pe('warning', '⚠️')} Unable to load supplier wallet: <code>{esc(e)}</code>"
        err_kb = kb([[btn("Control Center", cb="adm:home", style="success", icon=ICONS["back"])]])
        if call is not None:
            await edit_and_answer(call, err_txt, err_kb, answer_text)
        else:
            await safe_send(target, err_txt, err_kb)
        return

    dismissed = _parse_dismissed_topups(dismissed_raw)
    bal_disp = wallet.get("balance_display") or f"₹{wallet.get('balance', '0')}"
    limits = wallet.get("limits") or {}
    min_inr = limits.get("min_inr", 50)
    max_inr = limits.get("max_inr", 50000)
    methods = wallet.get("methods") or {}
    upi_auto = methods.get("upi_auto") or {}
    crypto_m = methods.get("crypto") or {}
    nets = crypto_m.get("networks") or []
    net_lbl = ", ".join(str(n.get("network", "")).upper() for n in nets if n.get("network")) or "BEP20"

    items = topups_res.get("items") or []
    raw_pend = wallet.get("pending_topup")
    pend = raw_pend if (isinstance(raw_pend, dict) and int(raw_pend.get("topup_id") or raw_pend.get("id") or 0) not in dismissed) else None
    if not pend:
        pend = next(
            (
                it for it in items
                if isinstance(it, dict)
                and int(it.get("topup_id") or it.get("id") or 0) not in dismissed
                and str(it.get("status") or "").lower() not in ("paid", "expired", "rejected", "cancelled", "failed")
            ),
            None,
        )
    pend_amt_str = ""
    if pend and pend.get("amount_display"):
        pend_amt_str = str(pend["amount_display"])
    elif pend and isinstance(raw_pend, int) and raw_pend > 0:
        pend_amt_str = f"₹{int(raw_pend) / 100:.2f}"
    elif not items and isinstance(raw_pend, int) and raw_pend > 0:
        pend_amt_str = f"₹{int(raw_pend) / 100:.2f}"
    pend_amt_line = f"\n{spec('Pending', f'<b>{esc(pend_amt_str)}</b>')}" if pend_amt_str else ""

    lines = [
        card_head("money", "💰", "SUPPLIER WALLET", "CHEAP-API"),
        DIVIDER,
        "<blockquote>",
        spec("Balance", f"<b>{esc(bal_disp)}</b>") + pend_amt_line,
        spec("Limits", f"<code>₹{min_inr:g} – ₹{max_inr:,g}</code>"),
        spec("UPI Auto", f"{'Enabled (' + esc(upi_auto.get('vpa') or 'FamPay') + ')' if upi_auto.get('enabled') else 'Off'}"),
        spec("Crypto", f"{'Enabled (' + esc(net_lbl) + ')' if crypto_m.get('enabled') else 'Off'}"),
        "</blockquote>",
    ]
    if items:
        lines.append(f"<b>{mbold('RECENT TOP-UPS')}</b>")
        lines.append("<blockquote>")
        for it in items[:5]:
            tid = it.get("topup_id") or it.get("id")
            amt_s = it.get("amount_display") or f"₹{it.get('amount', '0')}"
            st_s = str(it.get("status") or "").upper()
            if tid and int(tid) in dismissed and st_s == "PENDING":
                st_s = "CANCELLED"
            prov = str(it.get("provider") or it.get("network") or "upi").upper()
            lines.append(f"▸ <code>#{tid}</code>  {esc(amt_s)}  •  <b>{esc(st_s)}</b>  <i>({esc(prov)})</i>")
        lines.append("</blockquote>")

    rows = [[
        btn("UPI Auto-Pay (FamPay)", cb="adm:st_new:fampay", style="success", icon=ICONS["upi"]),
        btn("Crypto USDT", cb="adm:st_new:crypto", style="primary", icon=PACK_ICONS["coin"]),
    ]]
    ptid = (pend.get("topup_id") or pend.get("id")) if isinstance(pend, dict) else None
    if ptid:
        rows.append([btn(f"Check Pending #{ptid}", cb=f"adm:st_view:{ptid}", style="primary", icon=PACK_ICONS["bolt"])])
    rows.append([
        btn("Refresh", cb="adm:suptop", style="primary", icon=PACK_ICONS["refresh"]),
        btn("Control Center", cb="adm:home", style="success", icon=ICONS["back"]),
    ])
    if call is not None:
        await edit_and_answer(call, "\n".join(lines), kb(rows), answer_text)
    else:
        await safe_send(target, "\n".join(lines), kb(rows))


def _format_topup_detail(it: dict, dismissed: Optional[set[int]] = None) -> tuple[str, object]:
    tid = it.get("topup_id") or it.get("id")
    status = str(it.get("status") or "pending").lower()
    amt_s = it.get("amount_display") or f"₹{it.get('amount', '0')}"
    ref = it.get("reference") or it.get("purpose_code") or "—"
    prov = str(it.get("provider") or ("crypto" if it.get("crypto_address") else "fampay")).lower()
    is_paid = status == "paid"
    is_dead = status in ("expired", "rejected", "cancelled", "failed")
    is_dismissed = bool(tid and dismissed and int(tid) in dismissed) and not is_paid and not is_dead

    head_key = "check" if is_paid else ("cross" if (is_dead or is_dismissed) else "bolt")
    head_fb = "✅" if is_paid else ("❌" if (is_dead or is_dismissed) else "⚡️")
    head_tag = "CANCELLED" if is_dismissed else status.upper()
    lines = [
        card_head(head_key, head_fb, f"SUPPLIER TOP-UP #{tid}", head_tag),
        DIVIDER,
        "<blockquote>",
        spec("Amount", f"<b>{esc(amt_s)}</b>"),
        spec("Ref", f"<code>{esc(ref)}</code>"),
    ]
    if it.get("vpa"):
        lines.append(spec("UPI ID", f"<code>{esc(it['vpa'])}</code>"))
    if it.get("utr"):
        lines.append(spec("UTR", f"<code>{esc(it['utr'])}</code>"))
    if it.get("crypto_address"):
        net = str(it.get("network") or "BEP20").upper()
        lines.append(spec("Network", esc(net)))
        if it.get("crypto_amount"):
            lines.append(spec("Send Exact", f"<code>{esc(it['crypto_amount'])} USDT</code>"))
        lines.append(spec("Address", f"<code>{esc(it['crypto_address'])}</code>"))
    if it.get("txid"):
        lines.append(spec("TXID", f"<code>{esc(it['txid'])}</code>"))
    if it.get("note"):
        lines.append(spec("Note", esc(it["note"])))
    lines.append("</blockquote>")
    if it.get("upi_intent") and not is_paid and not is_dead and not is_dismissed:
        lines.append(f"{pe('link', '🔗')} <b>UPI Pay Link:</b>\n<code>{esc(it['upi_intent'])}</code>")

    rows = []
    if not is_paid and not is_dead and not is_dismissed:
        if it.get("crypto_address") or prov == "crypto":
            rows.append([
                btn("Submit TXID / Hash", cb=f"adm:st_txid:{tid}", style="success", icon=PACK_ICONS["doc"]),
                btn("Check Status", cb=f"adm:st_view:{tid}", style="primary", icon=PACK_ICONS["refresh"]),
            ])
        else:
            rows.append([
                btn("Verify Auto-Pay", cb=f"adm:st_chk:{tid}", style="success", icon=PACK_ICONS["check"]),
                btn("Submit UTR", cb=f"adm:st_utr:{tid}", style="primary", icon=PACK_ICONS["doc"]),
            ])
        rows.append([btn("Cancel Pending", cb=f"adm:st_cancel:{tid}", style="danger", icon=PACK_ICONS["cross"])])
    rows.append([
        btn("Supplier Wallet", cb="adm:suptop", style="primary", icon=ICONS["wallet"]),
        btn("Control Center", cb="adm:home", style="success", icon=ICONS["back"]),
    ])
    return "\n".join(lines), kb(rows)


async def _dispatch_supplier_topup(target: Message, uid: int, method: str, amount_inr: float, net: str = "bep20", call: Optional[CallbackQuery] = None) -> None:
    try:
        if method == "crypto":
            res = await cheap_api.create_crypto_topup(amount_inr, network=net)
        else:
            res = await cheap_api.create_fampay_topup(amount_inr)
    except Exception as e:
        err_txt = f"{pe('cross', '❌')} Unable to create supplier top-up: <code>{esc(e)}</code>"
        err_kb = kb([[btn("Try Again", cb=f"adm:st_new:{method}", style="primary", icon=PACK_ICONS["refresh"]), btn("Supplier Wallet", cb="adm:suptop", style="success", icon=ICONS["back"])]])
        if call is not None:
            await edit_and_answer(call, err_txt, err_kb)
        else:
            await safe_send(target, err_txt, err_kb)
        return

    it = res.get("topup") if isinstance(res.get("topup"), dict) else res
    tid = it.get("topup_id") or it.get("id")
    caption_or_text, markup = _format_topup_detail(it)

    if method != "crypto" and tid:
        qr_bytes = await cheap_api.fetch_topup_qr_bytes(int(tid))
        if not qr_bytes and it.get("upi_intent"):
            qr_bytes = payments.render_qr_png(str(it["upi_intent"]))
        if qr_bytes:
            if call is not None:
                await safe_answer(call)
            await target.answer_photo(
                BufferedInputFile(qr_bytes, filename=f"supplier_topup_{tid}.png"),
                caption=caption_or_text,
                parse_mode="HTML",
                reply_markup=markup,
            )
            return

    if call is not None:
        await edit_and_answer(call, caption_or_text, markup)
    else:
        await safe_send(target, caption_or_text, markup)


@router.callback_query(F.data == "adm:suptop")
async def cb_adm_suptop(call: CallbackQuery) -> None:
    if not await db.is_owner(call.from_user.id):
        await safe_answer(call, "Only Owners can top up supplier balance.", show_alert=True)
        return
    clear_user_state(call.from_user.id)
    await _render_supplier_wallet(call.message, call=call)


@router.callback_query(F.data.startswith("adm:st_new:"))
async def cb_adm_st_new(call: CallbackQuery) -> None:
    uid = call.from_user.id
    if not await db.is_owner(uid):
        await safe_answer(call, "Only Owners can top up supplier balance.", show_alert=True)
        return
    method = call.data.split(":")[2]
    wallet = await cheap_api.get_supplier_wallet()
    limits = wallet.get("limits") or {}
    min_inr = float(limits.get("min_inr") or 50)
    max_inr = float(limits.get("max_inr") or 50000)

    net = "bep20"
    if method == "crypto":
        nets = (wallet.get("methods") or {}).get("crypto", {}).get("networks") or []
        if nets and nets[0].get("network"):
            net = str(nets[0]["network"])

    set_user_state(uid, "adm_suptop_amt", {"method": method, "min": 10.0, "max": max_inr, "net": net})
    if method == "crypto":
        rate = fx.get_usd_rate()
        usd_presets = [1, 2, 5, 10, 25]
        row1 = [btn(f"${a}", cb=f"adm:st_usd:{a}", style="success") for a in usd_presets[:3]]
        row2 = [btn(f"${a}", cb=f"adm:st_usd:{a}", style="success") for a in usd_presets[3:]]
        text = (
            f"{card_head('coin', '🪙', f'CRYPTO TOP-UP ({net.upper()})')}\n{DIVIDER}\n"
            f"<blockquote>"
            f"{spec('Live FX', f'<code>1 USD = ₹{rate:.2f}</code>')}\n"
            f"{spec('Gateway Limit', f'<code>₹{min_inr:g} – ₹{max_inr:,g}</code>')}"
            f"</blockquote>\n"
            f"Tap a <b>USD ($)</b> preset below, or type custom <b>USD</b> (e.g. <code>5</code> or <code>$5</code>):"
        )
    else:
        presets = [50, 100, 250, 500, 1000]
        row1 = [btn(f"₹{a}", cb=f"adm:st_amt:{method}:{a}", style="success") for a in presets[:3]]
        row2 = [btn(f"₹{a}", cb=f"adm:st_amt:{method}:{a}", style="success") for a in presets[3:]]
        text = (
            f"{card_head('plus', '➕', 'UPI AUTO-PAY TOP-UP')}\n{DIVIDER}\n"
            f"<blockquote>{spec('Gateway Limit', f'<code>₹{min_inr:g} – ₹{max_inr:,g}</code>')}</blockquote>\n"
            f"Tap a quick amount below or send any custom <b>INR amount</b>:"
        )
    markup = kb([row1, row2, [btn("Cancel", cb="adm:suptop", style="danger", icon=PACK_ICONS["cross"])]])
    await edit_and_answer(call, text, markup)


@router.callback_query(F.data.startswith("adm:st_usd:"))
async def cb_adm_st_usd(call: CallbackQuery) -> None:
    uid = call.from_user.id
    if not await db.is_owner(uid):
        await safe_answer(call, "Only Owners can top up supplier balance.", show_alert=True)
        return
    usd_amt = float(call.data.split(":")[2])
    amt_inr = round(usd_amt * fx.get_usd_rate(), 2)
    clear_user_state(uid)
    wallet = await cheap_api.get_supplier_wallet()
    net = "bep20"
    nets = (wallet.get("methods") or {}).get("crypto", {}).get("networks") or []
    if nets and nets[0].get("network"):
        net = str(nets[0]["network"])
    await _dispatch_supplier_topup(call.message, uid, "crypto", amt_inr, net=net, call=call)


@router.callback_query(F.data.startswith("adm:st_amt:"))
async def cb_adm_st_amt(call: CallbackQuery) -> None:
    uid = call.from_user.id
    if not await db.is_owner(uid):
        await safe_answer(call, "Only Owners can top up supplier balance.", show_alert=True)
        return
    _, _, method, amt_str = call.data.split(":")
    clear_user_state(uid)
    wallet = await cheap_api.get_supplier_wallet()
    net = "bep20"
    nets = (wallet.get("methods") or {}).get("crypto", {}).get("networks") or []
    if nets and nets[0].get("network"):
        net = str(nets[0]["network"])
    await _dispatch_supplier_topup(call.message, uid, method, float(amt_str), net=net, call=call)


@router.callback_query(F.data.startswith("adm:st_view:"))
async def cb_adm_st_view(call: CallbackQuery) -> None:
    if not await db.is_owner(call.from_user.id):
        await safe_answer(call, "Only Owners can manage supplier top-ups.", show_alert=True)
        return
    tid = int(call.data.split(":")[2])
    try:
        res, dismissed_raw = await asyncio.gather(
            cheap_api.get_supplier_topup(tid),
            db.get_setting("dismissed_supplier_topups", ""),
        )
        it = res.get("topup") if isinstance(res.get("topup"), dict) else res
        if str(it.get("status") or "").lower() == "paid":
            cheap_api._cache.pop("cheap:wallet", None)
        text, markup = _format_topup_detail(it, dismissed=_parse_dismissed_topups(dismissed_raw))
        await edit_and_answer(call, text, markup)
    except Exception as e:
        await safe_answer(call, f"Error: {e}", show_alert=True)


@router.callback_query(F.data.startswith("adm:st_cancel:"))
async def cb_adm_st_cancel(call: CallbackQuery) -> None:
    uid = call.from_user.id
    if not await db.is_owner(uid):
        await safe_answer(call, "Only Owners can manage supplier top-ups.", show_alert=True)
        return
    tid = int(call.data.split(":")[2])
    clear_user_state(uid)
    await _dismiss_supplier_topup(tid)
    text = (
        f"{card_head('cross', '❌', f'SUPPLIER TOP-UP #{tid}', 'CANCELLED')}\n{DIVIDER}\n"
        f"<blockquote>Pending top-up <code>#{tid}</code> has been cancelled &amp; removed from active view.</blockquote>\n"
        f"<i>Note: Cheap-API has no remote cancel endpoint — do not pay it and it will auto-expire on the gateway.</i>"
    )
    markup = kb([[
        btn("Supplier Wallet", cb="adm:suptop", style="primary", icon=ICONS["wallet"]),
        btn("Control Center", cb="adm:home", style="success", icon=ICONS["back"]),
    ]])
    await edit_and_answer(call, text, markup, f"Top-Up #{tid} cancelled.")


@router.callback_query(F.data.startswith("adm:st_chk:"))
async def cb_adm_st_chk(call: CallbackQuery) -> None:
    if not await db.is_owner(call.from_user.id):
        await safe_answer(call, "Only Owners can manage supplier top-ups.", show_alert=True)
        return
    tid = int(call.data.split(":")[2])
    try:
        res = await cheap_api.check_fampay_topup(tid)
        it = res.get("topup") if isinstance(res.get("topup"), dict) else res
        st = str(it.get("status") or "").lower()
        if st == "paid":
            w = await cheap_api.get_supplier_wallet(force=True)
            bal_s = w.get("balance_display") or f"₹{w.get('balance', '0')}"
            amt_s = it.get("amount_display") or f"₹{it.get('amount', '')}"
            await asyncio.gather(
                safe_answer(call, f"Paid! New Balance: {bal_s}", show_alert=True),
                safe_send(
                    call.message,
                    f"{card_head('check', '✅', f'SUPPLIER TOP-UP #{tid} CREDITED')}\n{DIVIDER}\n"
                    f"<blockquote>{spec('Added', f'<b>{esc(amt_s)}</b>')}\n{spec('New Supplier Balance', f'<b>{esc(bal_s)}</b>')}</blockquote>",
                    kb([[btn("Supplier Wallet", cb="adm:suptop", style="primary", icon=ICONS["wallet"]), btn("Control Center", cb="adm:home", style="success", icon=ICONS["back"])]]),
                ),
            )
            return
        note = it.get("note") or res.get("message") or f"Status: {st.upper()} — Pay via UPI and tap Verify again in 5–10s."
        await safe_answer(call, str(note)[:190], show_alert=True)
    except Exception as e:
        await safe_answer(call, f"Check failed: {str(e)[:170]}", show_alert=True)


@router.callback_query(F.data.startswith("adm:st_utr:"))
async def cb_adm_st_utr(call: CallbackQuery) -> None:
    uid = call.from_user.id
    if not await db.is_owner(uid):
        await safe_answer(call, "Only Owners can manage supplier top-ups.", show_alert=True)
        return
    tid = int(call.data.split(":")[2])
    set_user_state(uid, "adm_suptop_utr", {"tid": tid})
    await asyncio.gather(
        safe_answer(call),
        safe_send(
            call.message,
            f"{card_head('doc', '📝', f'SUBMIT UTR · #{tid}')}\n{DIVIDER}\nSend the <b>12-digit UTR / UPI Reference ID</b>:",
            kb([[btn("Cancel", cb="adm:suptop", style="danger", icon=PACK_ICONS["cross"])]]),
        ),
    )


@router.callback_query(F.data.startswith("adm:st_txid:"))
async def cb_adm_st_txid(call: CallbackQuery) -> None:
    uid = call.from_user.id
    if not await db.is_owner(uid):
        await safe_answer(call, "Only Owners can manage supplier top-ups.", show_alert=True)
        return
    tid = int(call.data.split(":")[2])
    set_user_state(uid, "adm_suptop_txid", {"tid": tid})
    await asyncio.gather(
        safe_answer(call),
        safe_send(
            call.message,
            f"{card_head('coin', '🪙', f'SUBMIT TXID · #{tid}')}\n{DIVIDER}\nSend your <b>BEP20 Transaction Hash (TXID)</b>:",
            kb([[btn("Cancel", cb="adm:suptop", style="danger", icon=PACK_ICONS["cross"])]]),
        ),
    )


async def handle_admin_text(message: Message, bot: Bot, state: dict) -> bool:
    uid = message.from_user.id
    if not await db.is_admin(uid):
        return False
    mode = state["mode"]
    raw = (message.text or "").strip()

    if mode == "adm_team_add":
        if not await db.is_owner(uid):
            clear_user_state(uid)
            return True
        role = state["data"].get("role", "admin")
        target_uid = await db.resolve_user_identifier(raw)
        if not target_uid:
            await safe_send(
                message,
                f"{pe('cross', '❌')} Could not find user. Send a numeric <b>Telegram User ID</b> (e.g. <code>123456789</code>).",
                kb([[btn("Cancel", cb="adm:team", style="danger", icon=PACK_ICONS["cross"])]]),
            )
            return True
        if db.is_root_owner(target_uid):
            clear_user_state(uid)
            await safe_send(message, f"{pe('crown', '👑')} User <code>{target_uid}</code> is already a Root Owner.")
            await _render_team_panel(message, edit=False)
            return True
        clear_user_state(uid)
        await db.set_staff_role(target_uid, role, uid)
        try:
            await bot.send_message(
                target_uid,
                f"{pe('crown', '👑')} You have been added as <b>{role.title()}</b>! Send /admin to open the Control Center.",
                parse_mode="HTML",
            )
        except Exception:
            pass
        await safe_send(message, f"{pe('check', '✅')} Added <code>{target_uid}</code> as <b>{role.title()}</b>!")
        await _render_team_panel(message, edit=False)
        return True

    if mode == "adm_lookup_user":
        target_uid = await db.resolve_user_identifier(raw)
        if not target_uid:
            await safe_send(message, f"{pe('cross', '❌')} Send a numeric User ID or <code>@username</code>.")
            return True
        clear_user_state(uid)
        await _show_admin_user_card(message, target_uid, uid, edit=False)
        return True

    if mode == "adm_bal_amt":
        try:
            amt = round(float(raw), 2)
            assert amt > 0
        except Exception:
            await safe_send(message, f"{pe('cross', '❌')} Enter a positive number.")
            return True
        tuid = int(state["data"]["target_uid"])
        op = state["data"]["op"]
        clear_user_state(uid)
        delta = amt if op == "add" else -amt
        ok = await db.adjust_balance(tuid, delta, "admin_credit" if op == "add" else "admin_debit", "admin", str(uid))
        await safe_send(message, f"{pe('check', '✅')} Balance updated!" if ok else f"{pe('cross', '❌')} Failed (insufficient balance).")
        await _show_admin_user_card(message, tuid, uid, edit=False)
        return True

    if mode == "adm_login_phone":
        wait_msg = await safe_send(message, f"{pe('clock', '⏳')} Sending OTP request to Telegram...", None)
        res = await tg_sessions.start_phone_login(uid, raw)
        if not res.get("ok"):
            await safe_send(
                message,
                f"{pe('cross', '❌')} {esc(res.get('message', 'Failed to send OTP.'))}\n\nTry sending the number again:",
                kb([[btn("Cancel", cb="adm:stock_cancel", style="danger", icon=PACK_ICONS["cross"])]]),
            )
            return True
        set_user_state(uid, "adm_login_otp", {"phone": res["phone"]})
        await safe_send(
            message,
            f"{pe('bolt', '⚡️')} <b>{mbold('ENTER OTP CODE')}</b>\n{DIVIDER}\n"
            f"OTP requested for <code>{esc(res['phone'])}</code>.\n\n"
            f"Send the <b>5-digit login code</b> you received:",
            kb([[
                btn("Resend OTP", cb="adm:stock_resend", style="primary", icon=PACK_ICONS["refresh"]),
                btn("Cancel", cb="adm:stock_cancel", style="danger", icon=PACK_ICONS["cross"]),
            ]]),
        )
        if wait_msg:
            try:
                await wait_msg.delete()
            except Exception:
                pass
        return True

    if mode == "adm_login_otp":
        res = await tg_sessions.submit_phone_otp(uid, raw)
        st = res.get("status")
        if st == "invalid_code":
            await safe_send(
                message,
                f"{pe('cross', '❌')} {esc(res.get('message'))}",
                kb([[
                    btn("Resend OTP", cb="adm:stock_resend", style="primary", icon=PACK_ICONS["refresh"]),
                    btn("Cancel", cb="adm:stock_cancel", style="danger", icon=PACK_ICONS["cross"]),
                ]]),
            )
            return True
        if st == "2fa_required":
            set_user_state(uid, "adm_login_2fa", state["data"])
            await safe_send(
                message,
                f"{pe('lock', '🔒')} <b>{mbold('2FA PASSWORD REQUIRED')}</b>\n{DIVIDER}\n"
                f"This account has Two-Step Verification enabled.\n\n"
                f"Send the <b>2FA password</b>:",
                kb([[btn("Cancel", cb="adm:stock_cancel", style="danger", icon=PACK_ICONS["cross"])]]),
            )
            return True
        if st != "ok":
            clear_user_state(uid)
            await safe_send(
                message,
                f"{pe('cross', '❌')} Login failed: {esc(res.get('message', 'Unknown error'))}",
                kb([[
                    btn("Try Again", cb="adm:stock_login", style="primary", icon=PACK_ICONS["phone"]),
                    btn("Back", cb="adm:stock", style="success", icon=ICONS["back"]),
                ]]),
            )
            return True
        iso, cname, flag, dial = detect_country_by_phone(res["phone"])
        set_user_state(uid, "adm_login_price", {**res, "iso": iso, "cname": cname, "flag": flag, "dial": dial})
        await safe_send(
            message,
            f"{pe('check', '✅')} <b>{mbold('LOGIN SUCCESSFUL')}</b>\n{DIVIDER}\n"
            f"Country   : {pe_flag(flag)} {esc(cname)} ({iso}{dial})\n"
            f"Phone     : <code>{esc(res['phone'])}</code>\n"
            f"Premium   : {'Yes' if res['premium'] else 'No'}\n"
            f"2FA       : {'Yes' if res['twofa'] else 'No'}\n"
            f"Groups/Ch : {res['channels']} Ch | {res['groups']} Grp | {res['admin']} Adm\n{DIVIDER}\n"
            f"Send the <b>Price (INR)</b> to list on Server 3 (or <code>Price | Origin</code>, e.g. <code>45 | Self Reg</code>):",
            kb([[btn("Cancel", cb="adm:stock", style="danger", icon=PACK_ICONS["cross"])]]),
        )
        return True

    if mode == "adm_login_2fa":
        res = await tg_sessions.submit_phone_2fa(uid, raw)
        st = res.get("status")
        if st == "invalid_2fa":
            await safe_send(
                message,
                f"{pe('cross', '❌')} {esc(res.get('message'))}",
                kb([[btn("Cancel", cb="adm:stock_cancel", style="danger", icon=PACK_ICONS["cross"])]]),
            )
            return True
        if st != "ok":
            clear_user_state(uid)
            await safe_send(
                message,
                f"{pe('cross', '❌')} Login failed: {esc(res.get('message', 'Unknown error'))}",
                kb([[
                    btn("Try Again", cb="adm:stock_login", style="primary", icon=PACK_ICONS["phone"]),
                    btn("Back", cb="adm:stock", style="success", icon=ICONS["back"]),
                ]]),
            )
            return True
        iso, cname, flag, dial = detect_country_by_phone(res["phone"])
        set_user_state(uid, "adm_login_price", {**res, "iso": iso, "cname": cname, "flag": flag, "dial": dial})
        await safe_send(
            message,
            f"{pe('check', '✅')} <b>{mbold('LOGIN SUCCESSFUL')}</b>\n{DIVIDER}\n"
            f"Country   : {pe_flag(flag)} {esc(cname)} ({iso}{dial})\n"
            f"Phone     : <code>{esc(res['phone'])}</code>\n"
            f"Premium   : {'Yes' if res['premium'] else 'No'}\n"
            f"2FA       : Yes\n"
            f"Groups/Ch : {res['channels']} Ch | {res['groups']} Grp | {res['admin']} Adm\n{DIVIDER}\n"
            f"Send the <b>Price (INR)</b> to list on Server 3 (or <code>Price | Origin</code>, e.g. <code>45 | Self Reg</code>):",
            kb([[btn("Cancel", cb="adm:stock", style="danger", icon=PACK_ICONS["cross"])]]),
        )
        return True

    if mode == "adm_login_price":
        parts = [p.strip() for p in raw.split("|", 1)]
        try:
            price = round(float(parts[0].replace("₹", "").strip()), 2)
            assert price > 0
        except Exception:
            await safe_send(
                message,
                f"{pe('cross', '❌')} Enter a valid positive price in INR (e.g. <code>45</code>).",
                kb([[btn("Cancel", cb="adm:stock", style="danger", icon=PACK_ICONS["cross"])]]),
            )
            return True
        origin = parts[1] if len(parts) > 1 and parts[1] else "Manual"
        d = state["data"]
        clear_user_state(uid)
        pw_lbl = d.get("password") or "None"
        login_data = f"Phone: {d['phone']}\n2FA Password: {pw_lbl}\nSession: {d['session']}"
        conn = await db.get_db()
        cur_m = await conn.execute(
            "INSERT INTO manual_accounts(country_code, country_name, flag, dial_code, price_inr, origin, login_data, premium, twofa, groups_count, channels_count, admin_count, last_seen, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Just now', ?)",
            (
                d["iso"],
                d["cname"],
                d["flag"],
                d["dial"],
                price,
                origin,
                login_data,
                1 if d.get("premium") else 0,
                1 if d.get("twofa") else 0,
                int(d.get("groups") or 0),
                int(d.get("channels") or 0),
                int(d.get("admin") or 0),
                int(time.time()),
            ),
        )
        mid = cur_m.lastrowid
        await conn.commit()
        await safe_send(
            message,
            f"{pe('check', '✅')} <b>Account #{mid} Added to Server 3!</b>\n"
            f"Country : {pe_flag(d['flag'])} {esc(d['cname'])}\n"
            f"Phone   : <code>{esc(d['phone'])}</code>\n"
            f"Price   : <b>₹{price:.2f}</b>  |  Origin: {esc(origin)}",
            kb([[
                btn("Login Another", cb="adm:stock_login", style="success", icon=PACK_ICONS["phone"]),
                btn("View Stock", cb="adm:stock", style="primary", icon=ICONS["orders"]),
            ]]),
        )
        return True

    if mode == "adm_stock_add":
        clear_user_state(uid)
        conn = await db.get_db()
        added = 0
        for line in raw.splitlines():
            parts = [p.strip() for p in line.split("|", 3)]
            if len(parts) < 4:
                continue
            cc, p_str, origin, ldata = parts
            try:
                price = float(p_str)
            except ValueError:
                continue
            iso, cname, flag, dial = country_info(cc)
            await conn.execute(
                "INSERT INTO manual_accounts(country_code, country_name, flag, dial_code, price_inr, origin, login_data, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (iso, cname, flag, dial, price, origin or "Manual", ldata, int(time.time())),
            )
            added += 1
        await conn.commit()
        await safe_send(message, f"{pe('check', '✅')} Added <b>{added}</b> Telegram account(s).", kb([[btn("View Stock", cb="adm:stock", style="primary", icon=ICONS["orders"])]]))
        return True

    if mode == "adm_fsub_add":
        parts = [p.strip() for p in raw.split("|", 2)]
        if len(parts) < 3:
            await safe_send(message, f"{pe('cross', '❌')} Format: <code>chat_id | Title | https://t.me/+invite</code>")
            return True
        clear_user_state(uid)
        conn = await db.get_db()
        await conn.execute(
            "INSERT OR REPLACE INTO fsub_channels(chat_id, title, invite_link, sort_order, enabled) VALUES (?, ?, ?, 10, 1)",
            (int(parts[0]), parts[1], parts[2]),
        )
        await conn.commit()
        db.invalidate_fsub_cache()
        from handlers.onboarding import invalidate_fsub_pass_cache
        invalidate_fsub_pass_cache()
        await safe_send(message, f"{pe('check', '✅')} Force-Sub channel added!", kb([[btn("Force-Sub", cb="adm:fsub", style="primary", icon=ICONS["sales"])]]))
        return True

    if mode == "adm_set_key":
        if not await db.is_owner(uid):
            clear_user_state(uid)
            return True
        key = state["data"]["key"]
        clear_user_state(uid)
        val = "" if raw == "CLEAR" else raw
        await db.set_setting(key, val)
        if key == "usd_to_inr":
            try:
                fx.set_usd_rate(float(val), "manual")
            except ValueError:
                pass
        cheap_api.clear_cache()
        voltx.clear_cache()
        await safe_send(message, f"{pe('check', '✅')} Updated <code>{esc(key)}</code>.", kb([[btn("API & Settings", cb="adm:cfg", style="primary", icon=ICONS["add_funds"])]]))
        return True

    if mode == "adm_broadcast":
        clear_user_state(uid)
        conn = await db.get_db()
        cur = await conn.execute("SELECT user_id FROM users WHERE is_banned = 0")
        uids = [int(r["user_id"]) for r in await cur.fetchall()]
        sent, failed = 0, 0
        for target_id in uids:
            try:
                await bot.send_message(target_id, raw, parse_mode="HTML")
                sent += 1
            except Exception:
                failed += 1
            await asyncio.sleep(0.05)
        await safe_send(message, f"{pe('megaphone', '📣')} Broadcast complete: <b>{sent}</b> sent, <b>{failed}</b> failed.", kb([[btn("Admin Panel", cb="adm:home", style="primary", icon=PACK_ICONS["gear"])]]))
        return True

    if mode == "adm_suptop_amt":
        if not await db.is_owner(uid):
            clear_user_state(uid)
            return True
        method = state["data"].get("method", "fampay")
        low_raw = raw.lower().strip()
        is_explicit_inr = low_raw.endswith("inr") or low_raw.startswith("₹")
        is_explicit_usd = low_raw.startswith("$") or low_raw.endswith("usd")
        cleaned = low_raw.replace("₹", "").replace("$", "").replace("inr", "").replace("usd", "").strip()
        try:
            num = float(cleaned)
            assert num > 0
        except Exception:
            ex = "5" if method == "crypto" else "100"
            await safe_send(message, f"{pe('cross', '❌')} Send a valid numeric amount (e.g. <code>{ex}</code>).")
            return True
        if is_explicit_usd or (method == "crypto" and not is_explicit_inr):
            amt = round(num * fx.get_usd_rate(), 2)
        else:
            amt = round(num, 2)
        clear_user_state(uid)
        await _dispatch_supplier_topup(
            message,
            uid,
            method,
            amt,
            net=state["data"].get("net", "bep20"),
        )
        return True

    if mode == "adm_suptop_utr":
        if not await db.is_owner(uid):
            clear_user_state(uid)
            return True
        if len(raw) < 6:
            await safe_send(message, f"{pe('cross', '❌')} UTR must be at least 6 characters.")
            return True
        tid = int(state["data"]["tid"])
        clear_user_state(uid)
        try:
            res = await cheap_api.verify_upi_topup(tid, raw)
            it = res.get("topup") if isinstance(res.get("topup"), dict) else res
            if str(it.get("status") or "").lower() == "paid":
                w = await cheap_api.get_supplier_wallet(force=True)
                bal_s = w.get("balance_display") or f"₹{w.get('balance', '0')}"
                await safe_send(
                    message,
                    f"{card_head('check', '✅', f'TOP-UP #{tid} VERIFIED')}\n{DIVIDER}\n"
                    f"<blockquote>{spec('New Supplier Balance', f'<b>{esc(bal_s)}</b>')}</blockquote>",
                    kb([[btn("Supplier Wallet", cb="adm:suptop", style="primary", icon=ICONS["wallet"]), btn("Control Center", cb="adm:home", style="success", icon=ICONS["back"])]]),
                )
            else:
                text, markup = _format_topup_detail(it)
                await safe_send(message, text, markup)
        except Exception as e:
            await safe_send(
                message,
                f"{pe('cross', '❌')} UTR verification failed: <code>{esc(e)}</code>",
                kb([[btn("Supplier Wallet", cb="adm:suptop", style="primary", icon=ICONS["wallet"])]]),
            )
        return True

    if mode == "adm_suptop_txid":
        if not await db.is_owner(uid):
            clear_user_state(uid)
            return True
        if len(raw) < 8:
            await safe_send(message, f"{pe('cross', '❌')} TXID must be at least 8 characters.")
            return True
        tid = int(state["data"]["tid"])
        clear_user_state(uid)
        try:
            res = await cheap_api.submit_crypto_txid(tid, raw)
            it = res.get("topup") if isinstance(res.get("topup"), dict) else res
            text, markup = _format_topup_detail(it)
            await safe_send(message, text, markup)
        except Exception as e:
            await safe_send(
                message,
                f"{pe('cross', '❌')} TXID submission failed: <code>{esc(e)}</code>",
                kb([[btn("Supplier Wallet", cb="adm:suptop", style="primary", icon=ICONS["wallet"])]]),
            )
        return True

    return False
