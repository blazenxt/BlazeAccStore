import json
from datetime import datetime, timezone
from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

import db
from handlers.onboarding import ensure_gate
from handlers.state import clear_user_state
from services.premium_emojis import PACK_ICONS
from ui import DIVIDER, ICONS, btn, esc, kb, mbold, pe, safe_edit, safe_send, scaps

router = Router()


async def build_main_menu(user_id: int) -> tuple[str, object]:
    s = await db.get_all_settings()
    u = await db.get_user(user_id)
    store_name = s.get("store_name", "BLAZE")
    subtitle = s.get("store_subtitle", "PREMIUM TELEGRAM ACCOUNT STORE")
    sales_url = s.get("sales_url", "https://t.me/+U3m7OgzFHxszNGRh")
    support_user = s.get("support_username", "Zucms").lstrip("@")
    first_name = esc(u["first_name"] if u else "User")
    bal = float(u["balance"]) if u else 0.0

    text = (
        f"{pe('telegram', '✈️')} <b>{mbold(store_name)}</b> {pe('fire', '🔥')}\n"
        f"<i>{scaps(subtitle)}</i>\n"
        f"{DIVIDER}\n"
        f"Welcome,  <b>{first_name}</b>\n\n"
        f"<blockquote>"
        f"{pe('info', '🆔')} ᴜꜱᴇʀ ɪᴅ  ·  <code>{user_id}</code>\n"
        f"{pe('money', '💰')} ʙᴀʟᴀɴᴄᴇ  ·  <b>₹{bal:.2f}</b>"
        f"</blockquote>\n"
        f"{DIVIDER}\n"
        f"{pe('bolt', '⚡️')} <i>Browse and purchase verified Telegram accounts.\n"
        f"Instant delivery  ·  Secure checkout  ·  24/7 support</i>"
    )
    rows = [
        [btn("Browse Accounts", cb="browse:start", style="success", icon=ICONS["browse"])],
        [
            btn("Wallet", cb="wal:main", style="primary", icon=ICONS["wallet"]),
            btn("My Orders", cb="ord:list:0:1", style="primary", icon=ICONS["orders"]),
        ],
        [btn("Profile", cb="profile", style="primary", icon=ICONS["profile"])],
        [
            btn("Sales", url=sales_url, style="primary", icon=ICONS["sales"]),
            btn("Support", url=f"https://t.me/{support_user}", style="primary", icon=ICONS["support"]),
        ],
        [btn("Terms of Service", cb="policy", style="danger", icon=ICONS["terms"])],
    ]
    if await db.is_admin(user_id):
        rows.append([btn("Admin Panel", cb="adm:home", style="primary", icon=PACK_ICONS["gear"])])

    return text, kb(rows)


async def show_main_menu(target: Message, user_id: int, edit: bool = True) -> None:
    clear_user_state(user_id)
    text, markup = await build_main_menu(user_id)
    if edit:
        await safe_edit(target, text, markup)
    else:
        await safe_send(target, text, markup)


@router.callback_query(F.data == "menu:main")
async def cb_main_menu(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    await db.ensure_user(uid, call.from_user.username, call.from_user.first_name)
    if not await ensure_gate(bot, uid, call.message, edit=True):
        await call.answer()
        return
    await show_main_menu(call.message, uid, edit=True)
    await call.answer()


@router.callback_query(F.data == "profile")
async def cb_profile(call: CallbackQuery) -> None:
    uid = call.from_user.id
    u = await db.get_user(uid)
    orders_cnt = await db.count_user_orders(uid)
    joined_dt = datetime.fromtimestamp(int(u["created_at"]), tz=timezone.utc).strftime("%d %b %Y")
    uname = f"@{esc(u['username'])}" if u["username"] else "—"
    text = (
        f"{pe('user', '👤')} <b>{mbold('PROFILE')}</b>\n\n"
        f"{DIVIDER}\n"
        f"Name       :  {esc(u['first_name'])}\n"
        f"Username   :  {uname}\n"
        f"User ID    :  <code>{uid}</code>\n"
        f"Joined     :  {joined_dt}\n"
        f"{DIVIDER}\n"
        f"{pe('money', '💰')} Balance    :  <b>₹{float(u['balance']):.2f}</b>\n"
        f"{pe('box', '📦')} Orders     :  {orders_cnt}\n"
        f"{DIVIDER}"
    )
    markup = kb([[btn("Back", cb="menu:main", style="success", icon=ICONS["back"])]])
    await safe_edit(call.message, text, markup)
    await call.answer()


@router.callback_query(F.data == "policy")
async def cb_policy(call: CallbackQuery) -> None:
    founder = await db.get_setting("founder_username", "Zucms")
    text = (
        f"{pe('warning', '⚠️')} <b>{mbold('TERMS OF SERVICE')}</b>\n"
        f"<i>{scaps('by using this bot you agree to all terms below')}</i>\n"
        f"{DIVIDER}\n\n"
        f"<b>{mbold('NO REFUNDS')}</b>\n"
        f"All sales are final. No refunds after account credentials or codes are delivered.\n\n"
        f"<b>{mbold('SUB-₹14 RULE')}</b>\n"
        f"Accounts priced below ₹14 carry no warranty for login failures or missing codes.\n\n"
        f"<b>{mbold('NO RE-LOGINS')}</b>\n"
        f"Sessions are permanently closed after purchase. One login only.\n\n"
        f"<b>{mbold('NO LONGEVITY GUARANTEE')}</b>\n"
        f"We do not guarantee account lifespan, 2FA status or spam block status.\n\n"
        f"<b>{mbold('LIABILITY')}</b>\n"
        f"Use at your own risk. We are not responsible for loss of funds or accounts.\n\n"
        f"{DIVIDER}\n"
        f"<blockquote>@{esc(founder)}  ·  Founder</blockquote>"
    )
    markup = kb([[btn("Back", cb="menu:main", style="success", icon=ICONS["back"])]])
    await safe_edit(call.message, text, markup)
    await call.answer()


@router.callback_query(F.data.startswith("ord:list:"))
async def cb_orders_list(call: CallbackQuery) -> None:
    uid = call.from_user.id
    parts = call.data.split(":")
    page = max(1, int(parts[3])) if len(parts) > 3 and parts[3].isdigit() else 1
    per_page = 6
    conn = await db.get_db()
    cur = await conn.execute("SELECT COUNT(*) AS cnt FROM orders WHERE user_id = ?", (uid,))
    total = int((await cur.fetchone())["cnt"])

    if total == 0:
        text = (
            f"{pe('box', '📦')} <b>{mbold('MY ORDERS')}</b>\n\n"
            f"{DIVIDER}\n"
            f"No orders yet.\n"
            f"{DIVIDER}"
        )
        markup = kb([[
            btn("Browse Accounts", cb="browse:start", style="success", icon=ICONS["browse"]),
            btn("Back", cb="menu:main", style="success", icon=ICONS["back"]),
        ]])
        await safe_edit(call.message, text, markup)
        await call.answer()
        return

    total_pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, total_pages)
    offset = (page - 1) * per_page
    cur = await conn.execute(
        "SELECT * FROM orders WHERE user_id = ? ORDER BY id DESC LIMIT ? OFFSET ?",
        (uid, per_page, offset),
    )
    orders = await cur.fetchall()

    lines = [
        f"{pe('box', '📦')} <b>{mbold('MY ORDERS')}</b>",
        f"<i>{scaps(f'total {total} orders  ·  page {page} of {total_pages}')}</i>",
        DIVIDER,
    ]
    rows = []
    for o in orders:
        dt = datetime.fromtimestamp(int(o["created_at"]), tz=timezone.utc).strftime("%d %b %H:%M")
        label = f"#{o['id']} · {o['country_code'] or o['category']} · ₹{float(o['price_inr']):.2f} · {o['status']}"
        rows.append([btn(label, cb=f"ord:view:{o['id']}:{page}", style="primary")])
        lines.append(f"<code>#{o['id']}</code>  {esc(o['country_name'] or o['category'])}  ·  <b>₹{float(o['price_inr']):.2f}</b>  ({dt})")

    nav = []
    if page > 1:
        nav.append(btn("← Prev", cb=f"ord:list:0:{page-1}", style="danger"))
    nav.append(btn(f"{page} / {total_pages}", cb="noop", style="danger"))
    if page < total_pages:
        nav.append(btn("Next →", cb=f"ord:list:0:{page+1}", style="danger"))
    rows.append(nav)
    rows.append([btn("Back", cb="menu:main", style="success", icon=ICONS["back"])])

    await safe_edit(call.message, "\n".join(lines), kb(rows))
    await call.answer()


@router.callback_query(F.data.startswith("ord:view:"))
async def cb_order_view(call: CallbackQuery) -> None:
    uid = call.from_user.id
    parts = call.data.split(":")
    oid = int(parts[2])
    page = int(parts[3]) if len(parts) > 3 else 1
    conn = await db.get_db()
    cur = await conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?", (oid, uid))
    o = await cur.fetchone()
    if not o:
        await call.answer("Order not found.", show_alert=True)
        return
    dt = datetime.fromtimestamp(int(o["created_at"]), tz=timezone.utc).strftime("%d %b %Y %H:%M UTC")
    order_title = mbold(f"ORDER #{o['id']}")
    text = (
        f"{pe('doc', '📝')} <b>{order_title}</b>\n\n"
        f"{DIVIDER}\n"
        f"Service  :  {esc(o['category'])}\n"
        f"Country  :  {esc(o['country_name'] or o['country_code'] or '—')}\n"
        f"Price    :  <b>₹{float(o['price_inr']):.2f}</b>\n"
        f"Status   :  {esc(o['status'])}\n"
        f"Date     :  {dt}\n"
        f"{DIVIDER}\n"
        f"<b>Delivery Details:</b>\n"
        f"<code>{esc(o['delivery_data'] or 'N/A')}</code>"
    )
    meta = json.loads(o["meta_json"] or "{}")
    rows = []
    if meta.get("supplier_order_id"):
        rows.append([
            btn("Get OTP Code", cb=f"ord:otp:{o['id']}", style="success", icon=PACK_ICONS["bolt"]),
            btn("Download Session", cb=f"ord:sess:{o['id']}", style="primary", icon=PACK_ICONS["folder"]),
        ])
    elif meta.get("session"):
        rows.append([btn("Get OTP Code", cb=f"ord:otp:{o['id']}", style="success", icon=PACK_ICONS["bolt"])])
    rows.append([btn("Back", cb=f"ord:list:0:{page}", style="success", icon=ICONS["back"])])
    await safe_edit(call.message, text, kb(rows))
    await call.answer()


@router.message(Command("referral"))
async def cmd_referral(message: Message, bot: Bot) -> None:
    uid = message.from_user.id
    await db.ensure_user(uid, message.from_user.username, message.from_user.first_name)
    if not await ensure_gate(bot, uid, message, edit=False):
        return
    reward = float(await db.get_setting("referral_reward", "0.01"))
    refs = await db.count_referrals(uid)
    me = await bot.get_me()
    link = f"https://t.me/{me.username}?start=ref{uid}"
    text = (
        f"{pe('gift', '🎁')} <b>{mbold('REFERRAL PROGRAM')}</b>\n\n"
        f"{DIVIDER}\n"
        f"{pe('cash', '💸')} Reward per referral  :  <b>₹{reward:.2f}</b>\n"
        f"{pe('user', '👥')} Your total referrals :  <b>{refs}</b>\n"
        f"{DIVIDER}\n\n"
        f"{pe('link', '🔗')} <b>{mbold('YOUR LINK')}</b>\n"
        f"<code>{link}</code>\n\n"
        f"<blockquote>{pe('sparkle', '✨')} Reward is credited when your referral completes the security check and joins all required channels.</blockquote>"
    )
    markup = kb([[btn("Back", cb="menu:main", style="success", icon=ICONS["back"])]])
    await safe_send(message, text, markup)


@router.callback_query(F.data == "smm:home")
async def cb_smm_home(call: CallbackQuery) -> None:
    text = (
        f"<b>{mbold('SMM SERVICES')}</b>\n"
        f"<i>{scaps('coming soon')}</i>\n"
        f"{DIVIDER}\n"
        f"Social media services will be available here soon."
    )
    markup = kb([[btn("Back", cb="browse:start", style="success", icon=ICONS["back"])]])
    await safe_edit(call.message, text, markup)
    await call.answer()


@router.callback_query(F.data == "noop")
async def cb_noop(call: CallbackQuery) -> None:
    await call.answer()
