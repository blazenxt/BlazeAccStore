import asyncio
import time
from typing import Optional
from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

import db
from handlers.state import clear_user_state, set_user_state
from services import cheap_api, tg_sessions
from services.countries import country_info, detect_country_by_phone
from services.premium_emojis import PACK_ICONS
from ui import DIVIDER, ICONS, btn, card_head, edit_and_answer, esc, get_use_icons, kb, mbold, pe, pe_flag, safe_answer, safe_edit, safe_send, set_use_icons, spec

router = Router()

CONFIG_KEYS = [
    ("cheap_api_key", "Supplier API Key", "lock"),
    ("cheap_api_base", "API Base URL", "globe"),
    ("cheap_markup_pct", "Price Markup %", "chart"),
    ("cheap_markup_inr", "Flat Markup (₹)", "money"),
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

    viewer_uid = target.chat.id if edit else (target.from_user.id if target.from_user else target.chat.id)
    u_cnt, d_cnt, s_cnt, o_cnt, sup_bal, api_pool, viewer_is_owner, staff = await asyncio.gather(
        _cnt("SELECT COUNT(*) c FROM users"),
        _cnt("SELECT COUNT(*) c FROM deposits WHERE status='pending_review'"),
        _cnt("SELECT COUNT(*) c FROM manual_accounts WHERE status='available'"),
        _cnt("SELECT COUNT(*) c FROM orders"),
        _wallet_str(),
        tg_sessions.get_api_pool(),
        db.is_owner(viewer_uid),
        db.list_staff(),
    )
    api_pool_cnt = len(api_pool)
    o_staff = sum(1 for st in staff if st["role"] == "owner")
    a_staff = sum(1 for st in staff if st["role"] == "admin")
    role_tag = "ROOT OWNER" if db.is_root_owner(viewer_uid) else ("OWNER" if viewer_is_owner else "ADMIN")

    text = (
        f"{card_head('gear', '⚙️', 'BLAZE CONTROL CENTER', role_tag)}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Users', f'<b>{u_cnt}</b>')}\n"
        f"{spec('Orders', f'<b>{o_cnt}</b>')}\n"
        f"{spec('Vault Stock', f'<b>{s_cnt}</b>')}\n"
        f"{spec('Pending Deposits', f'<b>{d_cnt}</b>')}\n"
        f"{spec('Team', f'<b>{o_staff} Owners · {a_staff} Admins</b>')}\n"
        f"{spec('Supplier Wallet', f'<b>{esc(sup_bal)}</b>')}\n"
        f"{spec('TG API Pool', f'<b>{api_pool_cnt} pairs</b>')}"
        f"</blockquote>"
    )
    icons_on = get_use_icons()
    rows = [
        [
            btn(f"Deposits ({d_cnt})", cb="adm:deps", style="primary", icon=ICONS["wallet"]),
            btn("User Lookup", cb="adm:users", style="primary", icon=ICONS["profile"]),
        ],
        [
            btn(f"Vault Stock ({s_cnt})", cb="adm:stock", style="primary", icon=ICONS["orders"]),
            btn("Access Gate", cb="adm:fsub", style="primary", icon=ICONS["sales"]),
        ],
    ]
    if viewer_is_owner:
        rows.append([
            btn(f"Team ({len(staff)})", cb="adm:team", style="primary", icon=PACK_ICONS["crown"]),
            btn("API & Payments", cb="adm:cfg", style="primary", icon=ICONS["add_funds"]),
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


@router.callback_query(F.data == "adm:clearcache")
async def cb_clear_cache(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    cheap_api.clear_cache()
    await call.answer("Catalog cache cleared!", show_alert=True)


@router.callback_query(F.data == "adm:deps")
async def cb_admin_deps(call: CallbackQuery) -> None:
    if not await db.is_admin(call.from_user.id):
        return
    conn = await db.get_db()
    cur = await conn.execute(
        "SELECT * FROM deposits WHERE status = 'pending_review' ORDER BY id ASC LIMIT 10"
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
    conn = await db.get_db()
    cur = await conn.execute("SELECT * FROM deposits WHERE id = ?", (dep_id,))
    d = await cur.fetchone()
    if not d or d["status"] != "pending_review":
        await call.answer("Already processed.", show_alert=True)
        return
    amt = float(d["amount_inr"])
    await conn.execute("UPDATE deposits SET status = 'approved' WHERE id = ?", (dep_id,))
    await conn.commit()
    await db.adjust_balance(
        int(d["user_id"]), amt, "deposit", d["method"], d["utr_or_txid"], add_deposited=amt
    )
    try:
        await bot.send_message(
            int(d["user_id"]),
            f"{pe('check', '✅')} <b>Deposit #{dep_id} Approved!</b>\n\n<b>₹{amt:.2f}</b> has been added to your wallet.",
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
async def cb_adm_cfg(call: CallbackQuery) -> None:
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
    btns.append([btn("Control Center", cb="adm:home", style="success", icon=ICONS["back"])])
    await edit_and_answer(call, "\n".join(lines), kb(btns))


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
        cheap_api.clear_cache()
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

    return False
