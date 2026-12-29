import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from aiogram import Bot

import db
from services.premium_emojis import PACK_ICONS, app_icon_id
from ui import DIVIDER, ICONS, btn, card_head, esc, get_bot_username, kb, mbold, pe, pe_flag, spec

logger = logging.getLogger("blaze-store.logs")

IST = timezone(timedelta(hours=5, minutes=30))


def mask_user_id(user_id: int) -> str:
    s = str(user_id)
    if len(s) <= 5:
        return s[:2] + "•" * max(2, len(s) - 2)
    return f"{s[:3]}•••••{s[-2:]}"


def mask_phone(phone_or_text: str) -> str:
    m = re.search(r"(\+?\d[\d\s\-]{5,16}\d)", phone_or_text or "")
    if not m:
        return "Hidden"
    digits = re.sub(r"[^\d+]", "", m.group(1))
    if not digits.startswith("+"):
        digits = "+" + digits
    if len(digits) <= 7:
        return digits[:3] + "•••" + digits[-2:]
    return f"{digits[:4]}•••{digits[-3:]}"


def mask_otp_code(code: str) -> str:
    raw = re.sub(r"[^A-Za-z0-9]", "", str(code or ""))
    if not raw:
        return "•••"
    if len(raw) <= 3:
        return raw[0] + "••"
    if len(raw) <= 6:
        return f"{raw[:2]}{'•' * (len(raw) - 2)}"
    return f"{raw[:3]}{'•' * (len(raw) - 3)}"


def _resolve_chat_target(raw_id: str) -> Optional[Any]:
    val = (raw_id or "").strip()
    if not val:
        return None
    if val.lstrip("-").isdigit():
        return int(val)
    return val


async def _get_bot_uname(bot: Bot) -> str:
    uname = get_bot_username()
    if uname:
        return uname
    me = await bot.get_me()
    return me.username or ""


async def _send_to_channel(bot: Bot, setting_key: str, text: str, markup=None, default_val: str = "") -> None:
    raw = await db.get_setting(setting_key, default_val)
    target = _resolve_chat_target(raw)
    if target is None:
        return
    try:
        await bot.send_message(target, text, reply_markup=markup, parse_mode="HTML", disable_web_page_preview=True)
    except Exception as e:
        logger.warning("Failed sending log to %s (%s): %s", setting_key, target, e)


async def post_buy_log(
    bot: Bot,
    order_label: str,
    server_label: str,
    country_label: str,
    phone_raw: str,
    amount_inr: float,
    buyer_id: int,
    svc_code: str = "",
) -> None:
    try:
        uname = await _get_bot_uname(bot)
        store_name = await db.get_setting("store_name", "SGXCODEX Acc Store")
        masked_num = mask_phone(phone_raw)
        masked_buyer = mask_user_id(buyer_id)
        now_ist = datetime.now(IST).strftime("%d %b %Y · %I:%M %p IST")
        app_ico = app_icon_id(svc_code) if svc_code else ""

        text = (
            f"{card_head(app_ico or 'bolt', '⚡', f'{store_name} NEW BUY', f'#{order_label}')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>"
            f"{spec('Item', esc(server_label))}\n"
            f"{spec('Region', esc(country_label))}\n"
            f"{spec('Number', f'<code>{esc(masked_num)}</code>')}\n"
            f"{spec('Amount', f'<b>₹{amount_inr:.2f}</b>')}\n"
            f"{spec('Buyer', f'<code>{esc(masked_buyer)}</code>')}"
            f"</blockquote>\n"
            f"{pe('clock', '⏱')} {now_ist}"
        )
        btn_url = f"https://t.me/{uname}?start=otp_{svc_code}" if svc_code else f"https://t.me/{uname}?start=browse"
        markup = kb([[btn("Open Store", url=btn_url, style="success", icon=app_ico or ICONS["browse"])]])
        await _send_to_channel(bot, "logs_chat_id", text, markup)
    except Exception as e:
        logger.warning("post_buy_log error: %s", e)


async def post_sale_log(
    bot: Bot,
    order_label: str,
    server_label: str,
    country_label: str,
    phone_raw: str,
    amount_inr: float,
    buyer_id: int,
    is_whatsapp: bool = False,
) -> None:
    try:
        uname = await _get_bot_uname(bot)
        store_name = await db.get_setting("store_name", "SGXCODEX Acc Store")
        masked_num = mask_phone(phone_raw)
        masked_buyer = mask_user_id(buyer_id)
        now_ist = datetime.now(IST).strftime("%d %b %Y · %I:%M %p IST")

        text = (
            f"{card_head('rocket', '🚀', f'{store_name} SALE ALERT', f'#{order_label}')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>"
            f"{spec('Tier', esc(server_label))}\n"
            f"{spec('Region', esc(country_label))}\n"
            f"{spec('Number', f'<code>{esc(masked_num)}</code>')}\n"
            f"{spec('Paid', f'<b>₹{amount_inr:.2f}</b>')}\n"
            f"{spec('Buyer', f'<code>{esc(masked_buyer)}</code>')}"
            f"</blockquote>\n"
            f"{pe('clock', '⏱')} {now_ist}"
        )
        markup = kb([[btn("Open Store", url=f"https://t.me/{uname}?start=browse", style="success", icon=ICONS["browse"])]])
        await _send_to_channel(bot, "logs_chat_id", text, markup)
    except Exception as e:
        logger.warning("post_sale_log error: %s", e)


async def post_refund_log(
    bot: Bot,
    order_label: str,
    server_label: str,
    country_label: str,
    phone_raw: str,
    amount_inr: float,
    buyer_id: int,
    reason: str = "Refunded to wallet",
    svc_code: str = "",
) -> None:
    try:
        uname = await _get_bot_uname(bot)
        store_name = await db.get_setting("store_name", "SGXCODEX Acc Store")
        masked_num = mask_phone(phone_raw)
        masked_buyer = mask_user_id(buyer_id)
        now_ist = datetime.now(IST).strftime("%d %b %Y · %I:%M %p IST")

        text = (
            f"{card_head('refresh', '↩️', f'{store_name} REFUND LOG', f'#{order_label}')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>"
            f"{spec('Item', esc(server_label))}\n"
            f"{spec('Region', esc(country_label))}\n"
            f"{spec('Number', f'<code>{esc(masked_num)}</code>')}\n"
            f"{spec('Refunded', f'<b>₹{amount_inr:.2f}</b>')}\n"
            f"{spec('Reason', esc(reason))}\n"
            f"{spec('User', f'<code>{esc(masked_buyer)}</code>')}"
            f"</blockquote>\n"
            f"{pe('clock', '⏱')} {now_ist}"
        )
        btn_url = f"https://t.me/{uname}?start=otp_{svc_code}" if svc_code else f"https://t.me/{uname}?start=browse"
        markup = kb([[btn("Open Store", url=btn_url, style="primary", icon=ICONS["browse"])]])
        await _send_to_channel(bot, "logs_chat_id", text, markup)
    except Exception as e:
        logger.warning("post_refund_log error: %s", e)


async def post_live_traffic_hits(
    bot: Bot,
    hits: list[dict[str, Any]],
    catalog: list[dict[str, Any]],
    price_map: dict[str, float],
    default_price: float,
) -> None:
    if not hits:
        return
    try:
        uname = await _get_bot_uname(bot)
        now_ist = datetime.now(IST).strftime("%I:%M:%S %p IST")
        svc_lookup = {s["code"]: s for s in (catalog or [])}
        batch = hits[:4]

        lines: list[str] = []
        unique_apps: list[tuple[str, str, float]] = []
        seen_app_codes: set[str] = set()

        for h in batch:
            code = h["code"]
            name = h["name"]
            rid = h["rid"]
            flag = h["flag"]
            iso = h["iso"]
            dial = h["dial"]
            price_inr = float(price_map.get(code, default_price))
            app_eid = app_icon_id(code)
            app_pe = pe(app_eid or "phone", "📱")
            flag_pe = pe_flag(flag) if flag else pe("globe", "🌐")
            svc_obj = svc_lookup.get(code, {})
            hits_15m = int(svc_obj.get("hits_15m") or 1)
            masked_code = mask_otp_code(h.get("otp_code") or "")
            loc_tag = f"{iso}{dial}" if dial else iso

            lines.append(
                f"{app_pe} <b>{esc(name)}</b>  ·  <b>₹{price_inr:.0f}</b>  ·  {flag_pe} <code>{esc(loc_tag)}</code>\n"
                f"   └ Range <code>{esc(rid)}XXX</code>  ·  OTP <code>{esc(masked_code)}</code>  ·  {pe('fire', '🔥')} <b>{hits_15m}h/15m</b>"
            )
            if code not in seen_app_codes and len(unique_apps) < 2:
                seen_app_codes.add(code)
                unique_apps.append((code, name, price_inr))

        cnt_tag = "NEW HIT" if len(batch) == 1 else f"{len(batch)} NEW HITS"
        body_block = "\n".join(lines)
        text = (
            f"{card_head('fire', '🔥', 'LIVE OTP TRAFFIC', cnt_tag)}\n"
            f"{DIVIDER}\n"
            f"<blockquote>{body_block}</blockquote>\n"
            f"{pe('bolt', '⚡')} Live numbers online now  ·  {pe('clock', '⏱')} {now_ist}"
        )

        rows = []
        if unique_apps:
            app_row = []
            for code, name, p_inr in unique_apps:
                aid = app_icon_id(code) or PACK_ICONS["phone"]
                app_row.append(btn(f"Buy {name} • ₹{p_inr:.0f}", url=f"https://t.me/{uname}?start=otp_{code}", style="success", icon=aid))
            rows.append(app_row)
        rows.append([btn("All Live Apps", url=f"https://t.me/{uname}?start=browse", style="primary", icon=ICONS["browse"])])

        await _send_to_channel(bot, "traffic_logs_chat_id", text, kb(rows), default_val="@SGTGSTORELOGS")
    except Exception as e:
        logger.warning("post_live_traffic_hits error: %s", e)


async def post_live_traffic_radar(
    bot: Bot,
    catalog: list[dict[str, Any]],
    default_price: float,
) -> None:
    if not catalog:
        return
    try:
        uname = await _get_bot_uname(bot)
        now_ist = datetime.now(IST).strftime("%d %b · %I:%M %p IST")
        top_svcs = [s for s in catalog if s.get("ranges")][:6]
        if not top_svcs:
            return

        lines: list[str] = []
        btn_items: list[tuple[str, str, float]] = []
        for idx, s in enumerate(top_svcs, start=1):
            code = s["code"]
            name = s["name"]
            p_inr = float(s.get("price_inr") or default_price)
            hits_15m = int(s.get("hits_15m") or 0)
            r_cnt = int(s.get("range_count") or 0)
            top_r = s["ranges"][0]
            app_eid = app_icon_id(code)
            app_pe = pe(app_eid or "phone", "📱")
            flag_pe = pe_flag(top_r["flag"]) if top_r.get("flag") else pe("globe", "🌐")
            loc_tag = f"{top_r['iso']}{top_r['dial']}" if top_r.get("dial") else top_r["iso"]
            stat_s = f"{pe('fire', '🔥')} <b>{hits_15m}h</b>" if hits_15m else f"<code>{r_cnt}r</code>"
            lines.append(
                f"{idx}. {app_pe} <b>{esc(name)}</b> (<b>₹{p_inr:.0f}</b>)  ›  "
                f"{flag_pe} <code>{esc(loc_tag)}</code> <code>{esc(top_r['rid'])}XXX</code> · {stat_s}"
            )
            if len(btn_items) < 4:
                btn_items.append((code, name, p_inr))

        body = "\n".join(lines)
        text = (
            f"{card_head('chart', '📊', 'LIVE TRAFFIC RADAR', f'{len(catalog)} APPS LIVE')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>{body}</blockquote>\n"
            f"{pe('bolt', '⚡')} Tap any app below for instant Auto Best OTP  ·  {pe('clock', '⏱')} {now_ist}"
        )

        rows = []
        for i in range(0, len(btn_items), 2):
            row = []
            for code, name, p_inr in btn_items[i:i + 2]:
                aid = app_icon_id(code) or PACK_ICONS["phone"]
                row.append(btn(f"{name} • ₹{p_inr:.0f}", url=f"https://t.me/{uname}?start=otp_{code}", style="success", icon=aid))
            rows.append(row)
        rows.append([btn("Open Store Catalog", url=f"https://t.me/{uname}?start=browse", style="primary", icon=ICONS["browse"])])

        await _send_to_channel(bot, "traffic_logs_chat_id", text, kb(rows), default_val="@SGTGSTORELOGS")
    except Exception as e:
        logger.warning("post_live_traffic_radar error: %s", e)
