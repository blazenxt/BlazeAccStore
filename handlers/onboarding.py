import asyncio
import random
import time
from typing import Optional
from aiogram import Bot, F, Router
from aiogram.filters import CommandStart
from aiogram.types import CallbackQuery, Message

import db
from services import fx
from services.policies import build_policy_view
from services.premium_emojis import PACK_ICONS, flag_icon_id
from ui import DIVIDER, ICONS, btn, card_head, edit_and_answer, esc, kb, mbold, pe, pe_flag, safe_answer, safe_edit, safe_send, spec

router = Router()

# In-memory captcha state: user_id -> {a, b, ans, attempts}
_captcha_state: dict[int, dict] = {}
# SWR pass cache for Force-Sub: user_id -> (soft_exp, hard_exp)
_fsub_pass_cache: dict[int, tuple[float, float]] = {}
_fsub_refreshing: set[int] = set()
# Fast gate pass cache: user_id -> exp
_gate_ok_cache: dict[int, float] = {}


def invalidate_fsub_pass_cache() -> None:
    _fsub_pass_cache.clear()
    _fsub_refreshing.clear()
    _gate_ok_cache.clear()


def is_gate_cached(user_id: int) -> bool:
    exp = _gate_ok_cache.get(user_id, 0.0)
    if exp and time.time() < exp:
        return True
    _gate_ok_cache.pop(user_id, None)
    return False


def invalidate_gate_cache(user_id: Optional[int] = None) -> None:
    if user_id is None:
        _gate_ok_cache.clear()
    else:
        _gate_ok_cache.pop(user_id, None)


def create_captcha_challenge(user_id: int) -> dict:
    a = random.randint(15, 79)
    b = random.randint(10, 49)
    ans = a + b
    wrongs = set()
    while len(wrongs) < 3:
        delta = random.choice([-11, -9, -8, -4, -3, 3, 4, 7, 9, 10, 12])
        cand = ans + delta
        if cand > 0 and cand != ans:
            wrongs.add(cand)
    opts = [ans] + list(wrongs)
    random.shuffle(opts)
    state = {"a": a, "b": b, "ans": ans, "opts": opts, "attempts": 2}
    _captcha_state[user_id] = state
    return state


def _build_captcha_view(user_id: int) -> tuple[str, object]:
    st = create_captcha_challenge(user_id)
    a, b, ans, raw_opts = st["a"], st["b"], st["ans"], st["opts"]
    opts = [(o, f"cap:ok:{ans}" if o == ans else f"cap:no:{ans}") for o in raw_opts]

    text = (
        f"{card_head('lock', '🔒', 'HUMAN VERIFICATION')}\n"
        f"{DIVIDER}\n"
        f"<blockquote>Quick check — solve:  <b>{a} + {b} = ?</b></blockquote>\n"
        f"{pe('clock', '⏱')} Attempts remaining  ›  <b>2</b>"
    )
    markup = kb([
        [btn(str(opts[0][0]), cb=opts[0][1], style="primary"), btn(str(opts[1][0]), cb=opts[1][1], style="primary")],
        [btn(str(opts[2][0]), cb=opts[2][1], style="primary"), btn(str(opts[3][0]), cb=opts[3][1], style="primary")],
    ])
    return text, markup


async def check_fsub_missing(bot: Bot, user_id: int, use_cache: bool = True) -> list[dict]:
    if await db.get_setting("fsub_enabled", "1") != "1":
        return []
    now = time.time()
    if use_cache:
        entry = _fsub_pass_cache.get(user_id)
        if entry and now < entry[1]:
            if now > entry[0] and user_id not in _fsub_refreshing:
                _fsub_refreshing.add(user_id)

                async def _bg_recheck() -> None:
                    try:
                        await check_fsub_missing(bot, user_id, use_cache=False)
                    except Exception:
                        pass
                    finally:
                        _fsub_refreshing.discard(user_id)

                asyncio.create_task(_bg_recheck())
            return []
    channels = await db.get_fsub_channels(only_enabled=True)
    if not channels:
        return []

    async def _check_one(ch):
        item = {
            "chat_id": int(ch["chat_id"]),
            "title": ch["title"],
            "invite_link": ch["invite_link"],
            "removed": False,
        }
        try:
            member = await bot.get_chat_member(chat_id=int(ch["chat_id"]), user_id=user_id)
            if member.status == "kicked":
                item["removed"] = True
                return item
            if member.status == "left":
                return item
            if member.status == "restricted" and not getattr(member, "is_member", True):
                return item
            return None
        except Exception:
            return item

    results = await asyncio.gather(*(_check_one(ch) for ch in channels))
    missing = [r for r in results if r is not None]
    now2 = time.time()
    if not missing:
        # Short TTL so bot and web store enforce channel leaves almost immediately
        _fsub_pass_cache[user_id] = (now2 + 20.0, now2 + 45.0)
    else:
        _fsub_pass_cache.pop(user_id, None)
        _gate_ok_cache.pop(user_id, None)
    return missing


def build_fsub_view(channels: list, store_name: str = "SGXCODEX Acc Store") -> tuple[str, object]:
    lines = "\n".join(f"▸ <b>{esc(ch['title'])}</b>" for ch in channels)
    text = (
        f"{card_head('bell', '🔔', f'UNLOCK {store_name}')}\n"
        f"{DIVIDER}\n"
        f"Join our channels below to unlock the store:\n\n"
        f"<blockquote>{lines}</blockquote>\n"
        f"{pe('check', '✅')} Tap <b>Verify & Enter</b> once joined."
    )
    rows = [[btn(f"Join {ch['title']}", url=ch["invite_link"], style="primary", icon=PACK_ICONS["megaphone"])] for ch in channels]
    rows.append([btn("Verify & Enter", cb="fsub:check", style="success", icon=PACK_ICONS["check"])])
    return text, kb(rows)


async def build_tos_view(user_id: int = 0) -> tuple[str, object]:
    return await build_policy_view(user_id, tab="tos", onboarding_mode=True)


def build_currency_view(first_time: bool = True, current_curr: str = "") -> tuple[str, object]:
    rate = fx.get_usd_rate()
    subtitle = "CHOOSE CURRENCY" if first_time else "SWITCH CURRENCY"
    cur_val = f"{pe_flag('🇮🇳')} INR (₹)" if current_curr == "INR" else f"{pe('cash', '💵')} USD ($)"
    cur_line = f"{pe('check', '✅')} <b>Current</b>  ›  {cur_val}\n" if current_curr else ""
    text = (
        f"{card_head('exchange', '💱', 'SELECT CURRENCY', subtitle)}\n"
        f"{DIVIDER}\n"
        f"<blockquote>"
        f"{cur_line}"
        f"{pe('chart', '📊')} <b>Live FX Rate</b>  ›  <code>1 USD = ₹{rate:.2f}</code>  <i>(24/7 auto-sync)</i>\n"
        f"{pe('cash', '💵')} <b>USD ($) · Default</b>  ›  Prices in $ · Pay via USDT / Binance Pay\n"
        f"{pe_flag('🇮🇳')} <b>INR (₹)</b>  ›  Prices in ₹ · Pay via UPI / Crypto"
        f"</blockquote>\n"
        f"{pe('info', '💡')} <i>You can switch anytime in Account Info or Wallet.</i>"
    )
    rows = [
        [
            btn("USD / USDT ($)", cb="curr:set:USD", style="success", icon=PACK_ICONS["coin"]),
            btn("INR (₹)", cb="curr:set:INR", style="primary", icon=flag_icon_id("🇮🇳") or PACK_ICONS["money"]),
        ]
    ]
    if not first_time:
        rows.append([btn("Home", cb="menu:main", style="primary", icon=ICONS["back"])])
    return text, kb(rows)


async def ensure_gate(bot: Bot, user_id: int, target: Message, edit: bool = False) -> bool:
    """Returns True if user passed Captcha + FSub + ToS, else sends/edits the required gate."""
    if is_gate_cached(user_id):
        return True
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

    missing = await check_fsub_missing(bot, user_id, use_cache=False)
    if missing:
        store_name = await db.get_setting("store_name", "SGXCODEX Acc Store")
        text, markup = build_fsub_view(missing, store_name)
        if edit:
            await safe_edit(target, text, markup)
        else:
            await safe_send(target, text, markup)
        return False

    # Credit referral once user passed captcha & fsub
    if u["referred_by"] and not u["ref_credited"] and u["captcha_ok"]:
        ref_res = await db.credit_referral_if_eligible(user_id)
        if ref_res:
            ref_id, reward = ref_res
            try:
                ref_curr = await db.get_user_currency(ref_id)
                rew_s = fx.fmt_money(reward, ref_curr, compact=True)
                await bot.send_message(
                    ref_id,
                    f"{pe('gift', '🎉')} New referral verified! <b>+{rew_s}</b> credited to your wallet.",
                    parse_mode="HTML",
                )
            except Exception:
                pass

    if not u["terms_ok"]:
        text, markup = await build_tos_view(user_id)
        if edit:
            await safe_edit(target, text, markup)
        else:
            await safe_send(target, text, markup)
        return False

    curr = (u["currency"] or "").strip().upper()
    if curr not in ("INR", "USD"):
        text, markup = build_currency_view(first_time=True)
        if edit:
            await safe_edit(target, text, markup)
        else:
            await safe_send(target, text, markup)
        return False

    _gate_ok_cache[user_id] = time.time() + 30.0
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
        elif deep_arg.startswith("otpr_"):
            from handlers.browse_otp import show_range_detail_msg
            rparts = deep_arg.split("_", 3)
            if len(rparts) >= 3:
                svc = rparts[1].strip().lower()
                iso_arg = rparts[2].strip().upper()
                rid_arg = rparts[3].strip() if len(rparts) > 3 else ""
                await show_range_detail_msg(message, svc, iso_arg, rid_arg)
            else:
                await show_main_menu(message, message.from_user.id, edit=False)
        elif deep_arg.startswith("otp_") and len(deep_arg) > 4:
            from handlers.browse_otp import show_service_countries_msg
            await show_service_countries_msg(message, deep_arg[4:].strip().lower())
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
    missing = await check_fsub_missing(bot, uid, use_cache=False)
    if missing:
        names = ", ".join(ch["title"] for ch in missing)
        await safe_answer(call, f"Please join all channels first: {names}", show_alert=True)
        return

    await safe_answer(call, "All good!")
    if await ensure_gate(bot, uid, call.message, edit=True):
        from handlers.menu import show_main_menu
        await show_main_menu(call.message, uid, edit=True)


@router.callback_query(F.data.startswith("pol:onb:"))
async def cb_onboarding_policy_tab(call: CallbackQuery) -> None:
    tab = call.data.split(":")[2] if len(call.data.split(":")) > 2 else "tos"
    text, markup = await build_policy_view(call.from_user.id, tab=tab, onboarding_mode=True)
    await edit_and_answer(call, text, markup)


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


@router.callback_query(F.data == "curr:choose")
async def cb_currency_choose(call: CallbackQuery) -> None:
    cur = await db.get_user_currency(call.from_user.id)
    text, markup = build_currency_view(first_time=False, current_curr=cur)
    await edit_and_answer(call, text, markup)


@router.callback_query(F.data.startswith("curr:set:"))
async def cb_currency_set(call: CallbackQuery, bot: Bot) -> None:
    uid = call.from_user.id
    choice = call.data.split(":")[2].upper()
    saved = await db.set_user_currency(uid, choice)
    if not await ensure_gate(bot, uid, call.message, edit=True):
        await safe_answer(call, f"Currency: {saved}")
        return
    from handlers.menu import build_main_menu
    from handlers.state import clear_user_state
    clear_user_state(uid)
    text, markup = await build_main_menu(uid)
    lbl = "INR (₹)" if saved == "INR" else "USD / USDT ($)"
    await edit_and_answer(call, text, markup, answer_text=f"Currency set to {lbl}!")
