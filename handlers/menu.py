import asyncio
import json
from datetime import datetime, timezone
from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message, WebAppInfo

import config
import db
from handlers.onboarding import ensure_gate, is_gate_cached
from handlers.state import clear_user_state
from services import cheap_api, fx
from services.policies import build_policy_view
from services.premium_emojis import PACK_ICONS
from ui import DIVIDER, ICONS, btn, card_head, edit_and_answer, esc, get_bot_username, kb, mask_refunded_credentials, mbold, pe, pe_flag, safe_answer, safe_edit, safe_send, scaps, spec

router = Router()


async def build_main_menu(user_id: int) -> tuple[str, object]:
    s, u, orders_cnt, is_adm, curr = await asyncio.gather(
        db.get_all_settings(),
        db.get_user(user_id),
        db.count_user_orders(user_id),
        db.is_admin(user_id),
        db.get_user_currency(user_id),
    )
    store_name = s.get("store_name", "BLAZE")
    sales_url = s.get("sales_url", "https://t.me/+U3m7OgzFHxszNGRh")
    support_user = s.get("support_username", "Zucms").lstrip("@")
    first_name = esc(u["first_name"] if u else "User")
    bal = float(u["balance"]) if u else 0.0
    bal_disp = fx.fmt_money(bal, curr)
    hub_tag = "DIGITAL STORE · USD" if curr == "USD" else "DIGITAL STORE"

    text = (
        f"{card_head('fire', '🔥', store_name, hub_tag)}\n"
        f"{DIVIDER}\n"
        f"{pe('sparkle', '✨')} Welcome back, <b>{first_name}</b>\n\n"
        f"<blockquote>"
        f"{spec('User ID', f'<code>{user_id}</code>')}\n"
        f"{spec('Wallet', f'<b>{bal_disp}</b>')}\n"
        f"{spec('Orders', f'<b>{orders_cnt}</b>')}"
        f"</blockquote>\n"
        f"{DIVIDER}\n"
        f"{pe('bolt', '⚡️')} <i>Instant TG Accounts  ·  Cheap Live OTPs  ·  24/7 Support</i>"
    )
    rows = []
    webapp_url = (s.get("webapp_url") or config.WEBAPP_URL or "").strip()
    if webapp_url.startswith("https://"):
        rows.append([btn("Open Web Store", web_app=WebAppInfo(url=webapp_url), style="success", icon=ICONS["browse"])])
        rows.append([btn("Open Catalog", cb="browse:start", style="primary", icon=PACK_ICONS["bolt"])])
    else:
        rows.append([btn("Open Catalog", cb="browse:start", style="success", icon=ICONS["browse"])])
    rows.extend([
        [
            btn("Wallet", cb="wal:main", style="primary", icon=ICONS["wallet"]),
            btn("Orders", cb="ord:list:0:1", style="primary", icon=ICONS["orders"]),
        ],
        [
            btn("Account Info", cb="profile", style="primary", icon=ICONS["profile"]),
            btn("Refer & Earn", cb="ref:home", style="primary", icon=PACK_ICONS["gift"]),
        ],
        [
            btn("Store Updates", url=sales_url, style="primary", icon=ICONS["sales"]),
            btn("Helpdesk", url=f"https://t.me/{support_user}", style="primary", icon=ICONS["support"]),
        ],
        [btn("Terms & Policies", cb="pol:tos", style="danger", icon=ICONS["terms"])],
    ])
    if is_adm:
        rows.append([btn("Control Center", cb="adm:home", style="primary", icon=PACK_ICONS["gear"])])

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
    if not is_gate_cached(uid):
        await db.ensure_user(uid, call.from_user.username, call.from_user.first_name)
    if not await ensure_gate(bot, uid, call.message, edit=True):
        await safe_answer(call)
        return
    clear_user_state(uid)
    text, markup = await build_main_menu(uid)
    await edit_and_answer(call, text, markup)


@router.callback_query(F.data == "profile")
async def cb_profile(call: CallbackQuery) -> None:
    uid = call.from_user.id
    u, orders_cnt, refs_cnt, curr = await asyncio.gather(
        db.get_user(uid),
        db.count_user_orders(uid),
        db.count_referrals(uid),
        db.get_user_currency(uid),
    )
    joined_dt = datetime.fromtimestamp(int(u["created_at"]), tz=timezone.utc).strftime("%d %b %Y")
    uname = f"@{esc(u['username'])}" if u["username"] else "—"
    bal_s = f"<b>{fx.fmt_money(float(u['balance']), curr)}</b>"
    curr_s = f"{pe('cash', '💵')} USD ($) · <code>1$ = ₹{fx.get_usd_rate():.2f}</code>" if curr == "USD" else f"{pe_flag('🇮🇳')} INR (₹)"
    text = (
        f"{card_head('user', '👤', 'ACCOUNT INFO')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Name', esc(u['first_name']))}\n"
        f"{spec('Handle', uname)}\n"
        f"{spec('UID', f'<code>{uid}</code>')}\n"
        f"{spec('Currency', curr_s)}\n"
        f"{spec('Joined', joined_dt)}"
        f"</blockquote>\n"
        f"<blockquote>"
        f"{spec('Wallet', bal_s)}\n"
        f"{spec('Orders', f'<b>{orders_cnt}</b>')}\n"
        f"{spec('Referrals', f'<b>{refs_cnt}</b>')}"
        f"</blockquote>"
    )
    markup = kb([
        [
            btn("Refer & Earn", cb="ref:home", style="primary", icon=PACK_ICONS["gift"]),
            btn("Switch Currency", cb="curr:choose", style="primary", icon=PACK_ICONS["exchange"]),
        ],
        [btn("Home", cb="menu:main", style="success", icon=ICONS["back"])],
    ])
    await edit_and_answer(call, text, markup)


@router.callback_query(F.data == "policy")
@router.callback_query(F.data.startswith("pol:") & ~F.data.startswith("pol:onb:"))
async def cb_policy(call: CallbackQuery) -> None:
    tab = "tos"
    if call.data.startswith("pol:"):
        parts = call.data.split(":")
        tab = parts[1] if len(parts) > 1 else "tos"
    text, markup = await build_policy_view(call.from_user.id, tab=tab, onboarding_mode=False)
    await edit_and_answer(call, text, markup)


async def _send_policy_cmd(message: Message, bot: Bot, tab: str) -> None:
    uid = message.from_user.id
    await db.ensure_user(uid, message.from_user.username, message.from_user.first_name)
    if not await ensure_gate(bot, uid, message, edit=False):
        return
    text, markup = await build_policy_view(uid, tab=tab, onboarding_mode=False)
    await safe_send(message, text, markup)


@router.message(Command("terms", "tos"))
async def cmd_terms(message: Message, bot: Bot) -> None:
    await _send_policy_cmd(message, bot, "tos")


@router.message(Command("privacy"))
async def cmd_privacy(message: Message, bot: Bot) -> None:
    await _send_policy_cmd(message, bot, "priv")


@router.message(Command("refund"))
async def cmd_refund(message: Message, bot: Bot) -> None:
    await _send_policy_cmd(message, bot, "ref")


_REFUNDED_STATUSES = ("refunded", "cancelled", "expired")
_REFUNDED_SQL_LIST = "('refunded', 'cancelled', 'expired')"


def _is_refunded_status(status: str | None) -> bool:
    return (status or "").strip().lower() in _REFUNDED_STATUSES


@router.callback_query(F.data.startswith("ord:list:"))
async def cb_orders_list(call: CallbackQuery) -> None:
    uid = call.from_user.id
    parts = call.data.split(":")
    raw_tab = parts[2] if len(parts) > 2 else "ok"
    tab = "ref" if raw_tab == "ref" else "ok"
    page = max(1, int(parts[3])) if len(parts) > 3 and parts[3].isdigit() else 1
    per_page = 6
    conn = await db.get_db()

    cur_ok = await conn.execute(
        f"SELECT COUNT(*) AS cnt FROM orders WHERE user_id = ? AND LOWER(COALESCE(status, 'completed')) NOT IN {_REFUNDED_SQL_LIST}",
        (uid,),
    )
    cur_ref = await conn.execute(
        f"SELECT COUNT(*) AS cnt FROM orders WHERE user_id = ? AND LOWER(COALESCE(status, 'completed')) IN {_REFUNDED_SQL_LIST}",
        (uid,),
    )
    ok_cnt = int((await cur_ok.fetchone())["cnt"])
    ref_cnt = int((await cur_ref.fetchone())["cnt"])

    if ok_cnt == 0 and ref_cnt == 0:
        text = (
            f"{card_head('box', '📦', 'ORDER VAULT')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>You have no purchases yet. Open the catalog to grab your first account.</blockquote>"
        )
        markup = kb([[
            btn("Open Catalog", cb="browse:start", style="success", icon=ICONS["browse"]),
            btn("Home", cb="menu:main", style="primary", icon=ICONS["back"]),
        ]])
        await edit_and_answer(call, text, markup)
        return

    # Auto-land on Refunded tab only on initial entry ("0") if user has zero successful orders
    if raw_tab == "0" and ok_cnt == 0 and ref_cnt > 0:
        tab = "ref"

    tab_total = ref_cnt if tab == "ref" else ok_cnt
    section_label = "REFUNDED" if tab == "ref" else "SUCCESS"
    total_pages = max(1, (tab_total + per_page - 1) // per_page)
    page = min(page, total_pages)
    offset = (page - 1) * per_page

    where_status = (
        f"LOWER(COALESCE(status, 'completed')) IN {_REFUNDED_SQL_LIST}"
        if tab == "ref"
        else f"LOWER(COALESCE(status, 'completed')) NOT IN {_REFUNDED_SQL_LIST}"
    )
    cur = await conn.execute(
        f"SELECT * FROM orders WHERE user_id = ? AND {where_status} ORDER BY id DESC LIMIT ? OFFSET ?",
        (uid, per_page, offset),
    )
    orders, curr = await asyncio.gather(cur.fetchall(), db.get_user_currency(uid))

    tab_row = [
        btn(
            f"Success ({ok_cnt})",
            cb="ord:list:ok:1",
            style="success" if tab == "ok" else "primary",
            icon=PACK_ICONS["check"],
        ),
        btn(
            f"Refunded ({ref_cnt})",
            cb="ord:list:ref:1",
            style="danger" if tab == "ref" else "primary",
            icon=PACK_ICONS["refresh"],
        ),
    ]

    lines = [
        card_head("box", "📦", "ORDER VAULT", f"{section_label} · {tab_total} · Pg {page}/{total_pages}"),
        DIVIDER,
    ]
    rows = [tab_row]
    if not orders:
        empty_note = (
            "No refunded or cancelled orders yet."
            if tab == "ref"
            else "No successful orders yet. Tap Refunded above to view refunded orders."
        )
        lines.append(f"<blockquote>{empty_note}</blockquote>")
    else:
        for o in orders:
            dt = datetime.fromtimestamp(int(o["created_at"]), tz=timezone.utc).strftime("%d %b %H:%M")
            p_disp = fx.fmt_money(float(o["price_inr"]), curr, compact=True)
            label = f"#{o['id']}  •  {o['country_code'] or o['category']}  •  {p_disp}"
            rows.append([
                btn(
                    label,
                    cb=f"ord:view:{o['id']}:{page}:{tab}",
                    style="danger" if tab == "ref" else "primary",
                    icon=PACK_ICONS["refresh"] if tab == "ref" else PACK_ICONS["doc"],
                )
            ])
            st_tag = " · Refunded" if tab == "ref" else ""
            lines.append(f"▸ <code>#{o['id']}</code>  {esc(o['country_name'] or o['category'])}  •  <b>{p_disp}</b>  <i>({dt}{st_tag})</i>")

        if total_pages > 1:
            nav = []
            if page > 1:
                nav.append(btn("‹ Prev", cb=f"ord:list:{tab}:{page-1}", style="danger"))
            nav.append(btn(f"{page} / {total_pages}", cb="noop", style="danger"))
            if page < total_pages:
                nav.append(btn("Next ›", cb=f"ord:list:{tab}:{page+1}", style="danger"))
            rows.append(nav)

    rows.append([btn("Home", cb="menu:main", style="success", icon=ICONS["back"])])
    await edit_and_answer(call, "\n".join(lines), kb(rows))


@router.callback_query(F.data.startswith("ord:view:"))
async def cb_order_view(call: CallbackQuery) -> None:
    uid = call.from_user.id
    parts = call.data.split(":")
    oid = int(parts[2])
    page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 1
    conn = await db.get_db()
    cur = await conn.execute("SELECT * FROM orders WHERE id = ? AND user_id = ?", (oid, uid))
    o, curr = await asyncio.gather(cur.fetchone(), db.get_user_currency(uid))
    if not o:
        await call.answer("Order not found.", show_alert=True)
        return

    is_refunded = _is_refunded_status(o["status"])
    tab = parts[4] if len(parts) > 4 and parts[4] in ("ok", "ref") else ("ref" if is_refunded else "ok")
    dt = datetime.fromtimestamp(int(o["created_at"]), tz=timezone.utc).strftime("%d %b %Y · %H:%M UTC")
    ord_title = f"ORDER #{o['id']}"
    paid_s = f"<b>{fx.fmt_money(float(o['price_inr']), curr)}</b>"

    if is_refunded:
        masked_details = mask_refunded_credentials(o["delivery_data"] or "")
        text = (
            f"{card_head('doc', '📝', ord_title, 'REFUNDED')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>"
            f"{spec('Tier', esc(o['category']))}\n"
            f"{spec('Region', esc(o['country_name'] or o['country_code'] or '—'))}\n"
            f"{spec('Refunded', paid_s)}\n"
            f"{spec('Date', dt)}"
            f"</blockquote>\n"
            f"<b>Details (Masked):</b>\n"
            f"<code>{esc(masked_details)}</code>\n\n"
            f"<i>{pe('refresh', '↩️')} Amount returned to your wallet — number &amp; credentials are masked.</i>"
        )
        rows = [[btn("Back to Refunded", cb=f"ord:list:{tab}:{page}", style="success", icon=ICONS["back"])]]
        await edit_and_answer(call, text, kb(rows))
        return

    meta, delivery_data, _ = await cheap_api.ensure_order_credentials(conn, o)
    text = (
        f"{card_head('doc', '📝', ord_title, (o['status'] or 'completed').upper())}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Tier', esc(o['category']))}\n"
        f"{spec('Region', esc(o['country_name'] or o['country_code'] or '—'))}\n"
        f"{spec('Paid', paid_s)}\n"
        f"{spec('Date', dt)}"
        f"</blockquote>\n"
        f"<b>Credentials:</b>\n"
        f"<code>{esc(delivery_data or 'N/A')}</code>"
    )
    rows = []
    if meta.get("supplier_order_id") or meta.get("session"):
        rows.append([
            btn("Fetch OTP", cb=f"ord:otp:{o['id']}", style="success", icon=PACK_ICONS["bolt"]),
            btn("Session File", cb=f"ord:sess:{o['id']}", style="primary", icon=PACK_ICONS["folder"]),
        ])
    rows.append([btn("Orders", cb=f"ord:list:{tab}:{page}", style="success", icon=ICONS["back"])])
    await edit_and_answer(call, text, kb(rows))


async def _render_referral_card(target: Message, bot: Bot, uid: int, edit: bool, call: CallbackQuery | None = None) -> None:
    reward_str, refs, curr = await asyncio.gather(
        db.get_setting("referral_reward", "0.01"),
        db.count_referrals(uid),
        db.get_user_currency(uid),
    )
    reward = float(reward_str)
    uname = get_bot_username() or (await bot.get_me()).username
    link = f"https://t.me/{uname}?start=ref{uid}"
    text = (
        f"{card_head('gift', '🎁', 'REFER & EARN')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{spec('Per Invite', f'<b>{fx.fmt_money(reward, curr)}</b>')}\n"
        f"{spec('Invited', f'<b>{refs}</b>')}"
        f"</blockquote>\n"
        f"{pe('link', '🔗')} <b>Invite Link</b>\n<code>{link}</code>\n\n"
        f"<i>{pe('sparkle', '✨')} Bonus credits automatically once your friend completes verification.</i>"
    )
    markup = kb([[btn("Home", cb="menu:main", style="success", icon=ICONS["back"])]])
    if call is not None:
        await edit_and_answer(call, text, markup)
    elif edit:
        await safe_edit(target, text, markup)
    else:
        await safe_send(target, text, markup)


@router.callback_query(F.data == "ref:home")
async def cb_referral(call: CallbackQuery, bot: Bot) -> None:
    await _render_referral_card(call.message, bot, call.from_user.id, edit=True, call=call)


@router.message(Command("referral"))
async def cmd_referral(message: Message, bot: Bot) -> None:
    uid = message.from_user.id
    await db.ensure_user(uid, message.from_user.username, message.from_user.first_name)
    if not await ensure_gate(bot, uid, message, edit=False):
        return
    await _render_referral_card(message, bot, uid, edit=False)


@router.callback_query(F.data == "smm:home")
async def cb_smm_home(call: CallbackQuery) -> None:
    text = (
        f"<b>{mbold('SMM SERVICES')}</b>\n"
        f"<i>{scaps('coming soon')}</i>\n"
        f"{DIVIDER}\n"
        f"Social media services will be available here soon."
    )
    markup = kb([[btn("Back", cb="browse:start", style="success", icon=ICONS["back"])]])
    await edit_and_answer(call, text, markup)


@router.callback_query(F.data == "noop")
async def cb_noop(call: CallbackQuery) -> None:
    await call.answer()
