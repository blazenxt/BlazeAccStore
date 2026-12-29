import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from aiogram import Bot
from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import InputRichMessage

import db
from services import fx
from services.premium_emojis import PACK_ICONS, app_icon_id
from ui import DIVIDER, ICONS, btn, card_head, esc, get_bot_username, kb, mbold, pe, pe_flag, rich_table, spec

logger = logging.getLogger("blaze-store.logs")

IST = timezone(timedelta(hours=5, minutes=30))

# Custom button icons for the compact ("old style") OTP feed cards
_COMPACT_OTP_ICON = "5353022963132174959"
_COMPACT_NUM_ICON = "5352862640592949843"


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
    s = str(code or "")
    # If full SMS prose is passed, extract the numeric/alphanumeric OTP token first
    if len(s) > 12 or " " in s.strip():
        m = re.search(r"\b(\d{4,8})\b", s) or re.search(r"\b([A-Za-z0-9]{4,8})\b", s)
        if m:
            s = m.group(1)
    raw = re.sub(r"[^A-Za-z0-9]", "", s)
    if not raw:
        return "•••"
    if len(raw) <= 3:
        return raw[0] + "••"
    if len(raw) <= 6:
        return f"{raw[:2]}{'•' * (len(raw) - 2)}"
    return f"{raw[:3]}{'•' * min(5, len(raw) - 3)}"


def _resolve_chat_targets(raw_id: str) -> list[Any]:
    targets: list[Any] = []
    seen: set[Any] = set()
    for part in re.split(r"[,;\s]+", (raw_id or "").strip()):
        val = part.strip()
        if not val:
            continue
        parsed: Any = int(val) if val.lstrip("-").isdigit() else val
        if parsed not in seen:
            seen.add(parsed)
            targets.append(parsed)
    return targets


async def _get_bot_uname(bot: Bot) -> str:
    uname = get_bot_username()
    if uname:
        return uname
    me = await bot.get_me()
    return me.username or ""


async def _send_one_target(bot: Bot, setting_key: str, target: Any, text: str, markup=None, is_rich: bool = False) -> None:
    for attempt in range(2):
        try:
            if is_rich:
                await bot.send_rich_message(target, rich_message=InputRichMessage(html=text), reply_markup=markup)
            else:
                await bot.send_message(target, text, reply_markup=markup, parse_mode="HTML", disable_web_page_preview=True)
            return
        except TelegramRetryAfter as e:
            if attempt == 0:
                await asyncio.sleep(min(float(e.retry_after) + 0.5, 15.0))
                continue
            logger.warning("RetryAfter exhausted on %s (%s)", setting_key, target)
        except Exception as e:
            logger.warning("Failed sending log to %s (%s): %s", setting_key, target, e)
            return


async def _send_to_channel(bot: Bot, setting_key: str, text: str, markup=None, default_val: str = "") -> None:
    raw = await db.get_setting(setting_key, default_val)
    targets = _resolve_chat_targets(raw)
    if not targets:
        return
    is_rich = "<table" in text
    if len(targets) == 1:
        await _send_one_target(bot, setting_key, targets[0], text, markup, is_rich)
    else:
        await asyncio.gather(*(_send_one_target(bot, setting_key, t, text, markup, is_rich) for t in targets))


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
        amt_s = fx.fmt_otp_rate(amount_inr, "USD", short=False)

        text = (
            f"{card_head(app_ico or 'bolt', '⚡', f'{store_name} NEW BUY', f'#{order_label}')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>"
            f"{spec('Item', esc(server_label))}\n"
            f"{spec('Region', esc(country_label))}\n"
            f"{spec('Number', f'<code>{esc(masked_num)}</code>')}\n"
            f"{spec('Amount', f'<b>{amt_s}</b>')}\n"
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
        paid_s = fx.fmt_otp_rate(amount_inr, "USD", short=False)

        text = (
            f"{card_head('rocket', '🚀', f'{store_name} SALE ALERT', f'#{order_label}')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>"
            f"{spec('Tier', esc(server_label))}\n"
            f"{spec('Region', esc(country_label))}\n"
            f"{spec('Number', f'<code>{esc(masked_num)}</code>')}\n"
            f"{spec('Paid', f'<b>{paid_s}</b>')}\n"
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
        ref_s = fx.fmt_otp_rate(amount_inr, "USD", short=False)

        text = (
            f"{card_head('refresh', '↩️', f'{store_name} REFUND LOG', f'#{order_label}')}\n"
            f"{DIVIDER}\n"
            f"<blockquote>"
            f"{spec('Item', esc(server_label))}\n"
            f"{spec('Region', esc(country_label))}\n"
            f"{spec('Number', f'<code>{esc(masked_num)}</code>')}\n"
            f"{spec('Refunded', f'<b>{ref_s}</b>')}\n"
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


def _hit_loc_label(iso: str, dial: str) -> str:
    if iso and iso != "UN":
        return f"{iso}{dial}" if dial else iso
    return "INTL"


async def post_live_traffic_compact(
    bot: Bot,
    hit: dict[str, Any],
    catalog: list[dict[str, Any]],
    price_map: dict[str, float],
    default_price: float,
) -> None:
    """Post single live OTP hit in compact 'old style' feed format with masked OTP."""
    if not hit:
        return
    try:
        uname = await _get_bot_uname(bot)
        code = hit["code"]
        name = hit["name"]
        rid = hit.get("rid") or ""
        iso = hit.get("iso") or "UN"
        dial = hit.get("dial") or ""
        flag = hit.get("flag") or ""
        phone_masked = hit.get("phone_masked") or (f"{rid}XXX" if rid else "Live")
        price_inr = float(price_map.get(code, default_price))

        svc_lookup = {s["code"]: s for s in (catalog or [])}
        svc_obj = svc_lookup.get(code, {})
        hits_15m = int(svc_obj.get("hits_15m") or 1)

        app_eid = app_icon_id(code)
        app_pe = pe(app_eid or "phone", "📱")
        flag_pe = pe_flag(flag) if (flag and iso != "UN") else pe("globe", "🌍")
        masked_otp = mask_otp_code(hit.get("otp_code") or "")
        tag_svc = re.sub(r"[^A-Za-z0-9]", "", name) or "OTP"
        iso_tag = iso if (iso and iso != "UN") else "GLB"
        key_pe = pe(_COMPACT_OTP_ICON, "🔐")
        price_s = fx.fmt_otp_rate(price_inr, "USD", short=True)

        text = (
            f"{flag_pe} | {app_pe} #{esc(iso_tag)} <code>{esc(phone_masked)}</code> #{esc(tag_svc)} #LiveOTP\n"
            f"{key_pe} OTP  ›  <code>{esc(masked_otp)}</code>  ·  <b>{price_s}</b>  ·  {pe('fire', '🔥')} <b>{hits_15m}h/15m</b>"
        )

        range_url = (
            f"https://t.me/{uname}?start=otpr_{code}_{iso}_{rid}"
            if (iso and iso != "UN" and rid)
            else (f"https://t.me/{uname}?start=otpr_{code}_{iso}" if (iso and iso != "UN") else f"https://t.me/{uname}?start=otp_{code}")
        )
        rows = [
            [btn("Get This Range", url=range_url, style="success", icon=PACK_ICONS["bolt"])],
            [
                btn("Buy Number", url=f"https://t.me/{uname}?start=otp_{code}", style="primary", icon=app_eid or _COMPACT_NUM_ICON),
                btn("Open Catalog", url=f"https://t.me/{uname}?start=browse", style="danger", icon=ICONS["browse"]),
            ],
        ]
        await _send_to_channel(bot, "traffic_logs_chat_id", text, kb(rows), default_val="-1003753345719,-1006072015613")
    except Exception as e:
        logger.warning("post_live_traffic_compact error: %s", e)


async def post_live_traffic_hits(
    bot: Bot,
    hits: list[dict[str, Any]],
    catalog: list[dict[str, Any]],
    price_map: dict[str, float],
    default_price: float,
) -> None:
    """Post batched live OTP traffic card ('new style') with masked OTPs."""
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
            rid = h.get("rid") or ""
            flag = h.get("flag") or ""
            iso = h.get("iso") or "UN"
            dial = h.get("dial") or ""
            price_inr = float(price_map.get(code, default_price))
            app_eid = app_icon_id(code)
            app_pe = pe(app_eid or "phone", "📱")
            flag_pe = pe_flag(flag) if (flag and iso != "UN") else pe("globe", "🌐")
            svc_obj = svc_lookup.get(code, {})
            hits_15m = int(svc_obj.get("hits_15m") or 1)
            masked_code = mask_otp_code(h.get("otp_code") or "")
            loc_tag = _hit_loc_label(iso, dial)
            num_disp = h.get("phone_masked") or f"{rid}XXX"
            price_s = fx.fmt_otp_rate(price_inr, "USD", short=True)

            lines.append(
                f"{app_pe} <b>{esc(name)}</b> · <b>{price_s}</b> · {flag_pe} <code>{esc(loc_tag)}</code>\n"
                f"  └ <code>{esc(num_disp)}</code> · OTP <code>{esc(masked_code)}</code> · {pe('fire', '🔥')} <b>{hits_15m}h/15m</b>"
            )
            if code not in seen_app_codes:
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
        if len(unique_apps) == 1:
            code, _, _ = unique_apps[0]
            aid = app_icon_id(code) or PACK_ICONS["phone"]
            rows.append([btn("Buy Number", url=f"https://t.me/{uname}?start=otp_{code}", style="success", icon=aid)])
        elif unique_apps:
            for i in range(0, len(unique_apps), 2):
                app_row = []
                for code, name, _ in unique_apps[i:i + 2]:
                    aid = app_icon_id(code) or PACK_ICONS["phone"]
                    app_row.append(btn(name, url=f"https://t.me/{uname}?start=otp_{code}", style="success", icon=aid))
                rows.append(app_row)
        rows.append([btn("All Live Apps", url=f"https://t.me/{uname}?start=browse", style="primary", icon=ICONS["browse"])])

        await _send_to_channel(bot, "traffic_logs_chat_id", text, kb(rows), default_val="-1003753345719,-1006072015613")
    except Exception as e:
        logger.warning("post_live_traffic_hits error: %s", e)


async def post_live_user_otp_hit(
    bot: Bot,
    svc_code: str,
    svc_name: str,
    phone_raw: str,
    otp_code: str,
    rid: str = "",
) -> None:
    """Post a newly received user-number OTP to live feed with both phone & OTP masked."""
    try:
        from services import voltx
        from services.countries import detect_country_by_phone

        iso, cname, flag, dial = detect_country_by_phone(phone_raw or rid)
        _, _, def_price, p_map = await voltx._cfg()
        catalog = voltx.get_cached_catalog_snapshot()
        hit = {
            "code": svc_code,
            "name": svc_name,
            "rid": rid,
            "iso": iso,
            "country_name": cname,
            "flag": flag,
            "dial": dial,
            "phone_masked": mask_phone(phone_raw),
            "otp_code": otp_code,
        }
        await post_live_traffic_compact(bot, hit, catalog, p_map, def_price)
        await asyncio.sleep(0.8)
        await post_live_traffic_hits(bot, [hit], catalog, p_map, def_price)
    except Exception as e:
        logger.warning("post_live_user_otp_hit error: %s", e)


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

        tbl_rows: list[list[str]] = []
        btn_items: list[tuple[str, str, float]] = []
        for s in top_svcs:
            code = s["code"]
            name = s["name"]
            p_inr = float(s["price_inr"]) if s.get("price_inr") is not None else float(default_price)
            hits_15m = int(s.get("hits_15m") or 0)
            r_cnt = int(s.get("range_count") or 0)
            top_r = s["ranges"][0]
            app_eid = app_icon_id(code)
            app_pe = pe(app_eid or "phone", "📱")
            flag_pe = pe_flag(top_r["flag"]) if top_r.get("flag") else pe("globe", "🌐")
            loc_tag = _hit_loc_label(top_r["iso"], top_r.get("dial") or "")
            stat_s = f"{pe('fire', '🔥')} <b>{hits_15m}h</b>" if hits_15m else f"<code>{r_cnt}r</code>"
            price_s = fx.fmt_otp_rate(p_inr, "USD", short=True)
            tbl_rows.append([
                f"{app_pe} <b>{esc(name)}</b>",
                f"<b>{price_s}</b>",
                f"{flag_pe} <code>{esc(loc_tag)} {esc(top_r['rid'])}XXX</code>",
                stat_s,
            ])
            btn_items.append((code, name, p_inr))

        radar_tbl = rich_table(["App", "Rate", "Top Route", "Hits"], tbl_rows, alignments=["left", "right", "left", "right"])
        text = (
            f"{card_head('chart', '📊', 'LIVE TRAFFIC RADAR', f'{len(catalog)} APPS LIVE')}<br/>"
            f"{DIVIDER}"
            f"{radar_tbl}"
            f"{pe('bolt', '⚡')} Tap any app below for instant Auto Best OTP  ·  {pe('clock', '⏱')} {now_ist}"
        )

        rows = []
        for i in range(0, len(btn_items), 2):
            row = []
            for code, name, _ in btn_items[i:i + 2]:
                aid = app_icon_id(code) or PACK_ICONS["phone"]
                row.append(btn(name, url=f"https://t.me/{uname}?start=otp_{code}", style="success", icon=aid))
            rows.append(row)
        rows.append([btn("Open Store Catalog", url=f"https://t.me/{uname}?start=browse", style="primary", icon=ICONS["browse"])])

        await _send_to_channel(bot, "traffic_logs_chat_id", text, kb(rows), default_val="-1003753345719,-1006072015613")
    except Exception as e:
        logger.warning("post_live_traffic_radar error: %s", e)
