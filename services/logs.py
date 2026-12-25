import re
from datetime import datetime, timedelta, timezone
from aiogram import Bot

import db
from ui import DIVIDER, btn, esc, kb, mbold, pe, scaps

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
    logs_id = (await db.get_setting("logs_chat_id", "")).strip()
    if not logs_id:
        return
    try:
        me = await bot.get_me()
        subtitle = "new whatsapp number sold" if is_whatsapp else "new account sold"
        masked_num = mask_phone(phone_raw)
        masked_buyer = mask_user_id(buyer_id)
        now_ist = datetime.now(IST).strftime("%d %b %Y · %I:%M %p IST")

        text = (
            f"{pe('rocket', '🚀')} <b>{mbold('SALE COMPLETED')}</b>\n"
            f"<i>{scaps(subtitle)}</i>\n"
            f"{DIVIDER}\n"
            f"<blockquote>"
            f"Order    :  <code>#{esc(order_label)}</code>\n"
            f"Server   :  {esc(server_label)}\n"
            f"Country  :  {esc(country_label)}\n"
            f"Number   :  <code>{esc(masked_num)}</code>\n"
            f"Amount   :  ₹{amount_inr:.2f}"
            f"</blockquote>\n"
            f"Buyer  ·  <code>{esc(masked_buyer)}</code>\n"
            f"{pe('clock', '⏱')} Time   ·  {now_ist}"
        )
        markup = kb([[btn("Buy Now", url=f"https://t.me/{me.username}?start=browse", style="primary")]])
        await bot.send_message(int(logs_id), text, reply_markup=markup, parse_mode="HTML")
    except Exception:
        pass
