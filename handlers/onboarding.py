import random
import time
from typing import Optional
from aiogram import Bot, F, Router
from aiogram.filters import CommandStart
from aiogram.types import CallbackQuery, Message

import db
from services.premium_emojis import PACK_ICONS
from ui import DIVIDER, btn, esc, kb, mbold, pe, safe_edit, safe_send, scaps

router = Router()

# In-memory captcha state: user_id -> {a, b, ans, attempts}
_captcha_state: dict[int, dict] = {}


def _build_captcha_view(user_id: int) -> tuple[str, object]:
    a = random.randint(15, 79)
    b = random.randint(10, 49)
    ans = a + b
    _captcha_state[user_id] = {"ans": ans, "attempts": 2}
    wrongs = set()
    while len(wrongs) < 3:
        delta = random.choice([-11, -9, -8, -4, -3, 3, 4, 7, 9, 10, 12])
        cand = ans + delta
        if cand > 0 and cand != ans:
            wrongs.add(cand)
    opts = [(ans, f"cap:ok:{ans}")] + [(w, f"cap:no:{ans}") for w in wrongs]
    random.shuffle(opts)

    text = (
        f"{pe('lock', '🔒')} <b>{mbold('SECURITY CHECK')}</b>\n\n"
        f"Solve the problem to continue:\n\n"
        f"<b>{a}  +  {b}  =  ?</b>\n\n"
        f"<blockquote>{pe('clock', '⏱')} Attempts remaining  :  2</blockquote>"
    )
    markup = kb([
        [btn(str(opts[0][0]), cb=opts[0][1], style="primary"), btn(str(opts[1][0]), cb=opts[1][1], style="primary")],
        [btn(str(opts[2][0]), cb=opts[2][1], style="primary"), btn(str(opts[3][0]), cb=opts[3][1], style="primary")],
    ])
    return text, markup


async def check_fsub_missing(bot: Bot, user_id: int) -> list:
    if await db.get_setting("fsub_enabled", "1") != "1":
        return []
    channels = await db.get_fsub_channels(only_enabled=True)
    missing = []
    for ch in channels:
        try:
            member = await bot.get_chat_member(chat_id=int(ch["chat_id"]), user_id=user_id)
            if member.status in ("left", "kicked"):
                missing.append(ch)
        except Exception:
            # If bot cannot check or user not member, treat as missing
            missing.append(ch)
    return missing


def build_fsub_view(channels: list) -> tuple[str, object]:
    lines = "\n".join(f"  {idx}.  {esc(ch['title'])}" for idx, ch in enumerate(channels, 1))
    text = (
        f"{pe('megaphone', '📣')} <b>{mbold('CHANNEL SUBSCRIPTION REQUIRED')}</b>\n\n"
        f"You must join the following channels to use this bot:\n\n"
        f"{lines}\n\n"
        f"<blockquote>{pe('check', '✅')} After joining all channels, tap the button below to verify.</blockquote>"
    )
    rows = [[btn(f"Join  {ch['title']}", url=ch["invite_link"], style="primary", icon=PACK_ICONS["megaphone"])] for ch in channels]
    rows.append([btn("Verify Membership", cb="fsub:check", style="success", icon=PACK_ICONS["check"])])
    return text, kb(rows)


async def build_tos_view() -> tuple[str, object]:
    founder = await db.get_setting("founder_username", "Zucms")
    text = (
        f"{pe('alert', '❗️')} <b>{mbold('TERMS OF SERVICE')}</b>\n"
        f"<i>{scaps('please read carefully before you continue')}</i>\n"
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
        f"<blockquote>By tapping I Accept you confirm that you have read and agree to all of the above.</blockquote>\n"
        f"<i>@{esc(founder)}  ·  Founder</i>"
    )
    markup = kb([
        [btn("I Accept and Continue", cb="terms:accept", style="success", icon=PACK_ICONS["check"])],
        [btn("Decline", cb="terms:decline", style="danger", icon=PACK_ICONS["cross"])],
    ])
    return text, markup


async def ensure_gate(bot: Bot, user_id: int, target: Message, edit: bool = False) -> bool:
    """Returns True if user passed Captcha + FSub + ToS, else sends/edits the required gate."""
    u = await db.get_user(user_id)
    if not u:
        return False
    if u["is_banned"]:
        await safe_send(target, f"{pe('ban', '🚫')} Your account has been suspended. Contact support.")
        return False

    captcha_req = await db.get_setting("captcha_enabled", "1") == "1"
    if captcha_req and not u["captcha_ok"]:
        text, markup = _build_captcha_view(user_id)
        if edit:
            await safe_edit(target, text, markup)
        else:
            await safe_send(target, text, markup)
        return False

    missing = await check_fsub_missing(bot, user_id)
    if missing:
        all_channels = await db.get_fsub_channels(only_enabled=True)
        text, markup = build_fsub_view(all_channels)
        if edit:
            await safe_edit(target, text, markup)
        else:
            await safe_send(target, text, markup)
        return False

    # Credit referral once user passed captcha & fsub
    ref_res = await db.credit_referral_if_eligible(user_id)
    if ref_res:
        ref_id, reward = ref_res
        try:
            await bot.send_message(
                ref_id,
                f"{pe('gift', '🎉')} New referral verified! <b>+₹{reward:.2f}</b> credited to your wallet.",
                parse_mode="HTML",
            )
        except Exception:
            pass

    if not u["terms_ok"]:
        text, markup = await build_tos_view()
        if edit:
            await safe_edit(target, text, markup)
        else:
            await safe_send(target, text, markup)
        return False

    return True


@router.message(CommandStart())
async def cmd_start(message: Message, bot: Bot) -> None:
    from handlers.menu import show_main_menu
    from handlers.browse_tg import cb_browse_start_msg

    ref_id: Optional[int] = None
    deep_arg = ""
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) > 1:
        deep_arg = parts[1].strip()
        if deep_arg.startswith("ref"):
            raw = deep_arg[3:]
            if raw.isdigit():
                ref_id = int(raw)

    await db.ensure_user(
        message.from_user.id,
        message.from_user.username,
        message.from_user.first_name,
        referred_by=ref_id,
    )
    # Clear any pending text input state when /start is sent
    from handlers.state import clear_user_state
    clear_user_state(message.from_user.id)

    if await ensure_gate(bot, message.from_user.id, message, edit=False):
        if deep_arg == "browse":
            await cb_browse_start_msg(message)
        else:
            await show_main_menu(message, message.from_user.id, edit=False)


@router.callback_query(F.data.startswith("cap:"))
async def cb_captcha(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    parts = call.data.split(":")
    status = parts[1] if len(parts) > 1 else "no"
    state = _captcha_state.get(uid)

    if status == "ok":
        _captcha_state.pop(uid, None)
        conn = await db.get_db()
        await conn.execute("UPDATE users SET captcha_ok = 1 WHERE user_id = ?", (uid,))
        await conn.commit()
        await call.answer("Verified!")
        if await ensure_gate(bot, uid, call.message, edit=True):
            from handlers.menu import show_main_menu
            await show_main_menu(call.message, uid, edit=True)
        return

    if not state:
        text, markup = _build_captcha_view(uid)
        await safe_edit(call.message, text, markup)
        await call.answer("Session expired, try this new problem.", show_alert=True)
        return

    state["attempts"] -= 1
    if state["attempts"] <= 0:
        text, markup = _build_captcha_view(uid)
        await safe_edit(call.message, text, markup)
        await call.answer("Incorrect! New problem generated.", show_alert=True)
        return

    await call.answer(f"Wrong answer! {state['attempts']} attempt(s) remaining.", show_alert=True)


@router.callback_query(F.data == "fsub:check")
async def cb_fsub_check(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    missing = await check_fsub_missing(bot, uid)
    if missing:
        names = ", ".join(ch["title"] for ch in missing)
        await call.answer(f"Please join all channels first: {names}", show_alert=True)
        return

    await call.answer("All good!")
    if await ensure_gate(bot, uid, call.message, edit=True):
        from handlers.menu import show_main_menu
        await show_main_menu(call.message, uid, edit=True)


@router.callback_query(F.data == "terms:accept")
async def cb_terms_accept(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    conn = await db.get_db()
    await conn.execute("UPDATE users SET terms_ok = 1 WHERE user_id = ?", (uid,))
    await conn.commit()
    await call.answer("Terms accepted.")
    if await ensure_gate(bot, uid, call.message, edit=True):
        from handlers.menu import show_main_menu
        await show_main_menu(call.message, uid, edit=True)


@router.callback_query(F.data == "terms:decline")
async def cb_terms_decline(call: CallbackQuery) -> None:
    await call.answer("You must accept the Terms of Service to use this bot.", show_alert=True)
