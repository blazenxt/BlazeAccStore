import asyncio
import html
import logging
import re
from typing import Optional
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from services.premium_emojis import PACK_ICONS, flag_icon_id

logger = logging.getLogger(__name__)

DIVIDER = "┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄"

# Custom emoji IDs observed on @NobelotsAccStoreBot buttons
ICONS = {
    "browse": "5445326466067754897",
    "wallet": "5769126056262898415",
    "orders": "5445104308884370368",
    "profile": "6035084557378654059",
    "sales": "5445203741672243391",
    "support": "5444931419270839381",
    "terms": "5258474669769497337",
    "back": "5447506720316225765",
    "add_funds": "5890848474563352982",
    "txns": "5408905620139028881",
    "upi": "5260681660189408650",
    "binance": "5346160971192747426",
    "search": "5444989577422993015",
    "filters": "5445408306669582934",
    "sort": "5445088739627924307",
}

_USE_ICONS = True


def set_use_icons(enabled: bool) -> None:
    global _USE_ICONS
    _USE_ICONS = enabled


def get_use_icons() -> bool:
    return _USE_ICONS


def pe(key_or_id: str, fallback: str = "") -> str:
    if not _USE_ICONS:
        return fallback
    eid = PACK_ICONS.get(key_or_id, key_or_id)
    if not eid:
        return fallback
    return f'<tg-emoji emoji-id="{eid}">{fallback or "✨"}</tg-emoji>'


def pe_flag(flag_char: str) -> str:
    if not _USE_ICONS:
        return flag_char
    eid = flag_icon_id(flag_char)
    if not eid:
        return flag_char
    return f'<tg-emoji emoji-id="{eid}">{flag_char}</tg-emoji>'


_TG_EMOJI_RE = re.compile(r'<tg-emoji[^>]*>(.*?)</tg-emoji>', re.DOTALL)


def _strip_tg_emojis(text: str) -> str:
    return _TG_EMOJI_RE.sub(r"\1", text)

_MATH_BOLD_UPPER = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
    "𝗔𝗕𝗖𝗗𝗘𝗙𝗚𝗛𝗜𝗝𝗞𝗟𝗠𝗡𝗢𝗣𝗤𝗥𝗦𝗧𝗨𝗩𝗪𝗫𝗬𝗭𝟬𝟭𝟮𝟯𝟰𝟱𝟲𝟳𝟴𝟵",
)
_MATH_BOLD_LOWER = str.maketrans(
    "abcdefghijklmnopqrstuvwxyz",
    "𝗮𝗯𝗰𝗱𝗲𝗳𝗴𝗵𝗶𝗷𝗸𝗹𝗺𝗻𝗼𝗽𝗾𝗿𝘀𝘁𝘂𝘃𝘄𝘅𝘆𝘇",
)
_SMALL_CAPS = str.maketrans(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀꜱᴛᴜᴠᴡxʏᴢ",
)


def mbold(text: str) -> str:
    return text.translate(_MATH_BOLD_UPPER).translate(_MATH_BOLD_LOWER)


def scaps(text: str) -> str:
    return text.translate(_SMALL_CAPS)


def esc(text: str) -> str:
    return html.escape(str(text or ""), quote=False)


def spec(label: str, value: str) -> str:
    return f"▸ <b>{label}</b>  ›  {value}"


def card_head(emoji_key: str, fallback: str, title: str, tag: str = "") -> str:
    badge = f"  ·  <code>{esc(tag)}</code>" if tag else ""
    return f"{pe(emoji_key, fallback)} <b>{mbold(title)}</b>{badge}"


def btn(
    text: str,
    cb: Optional[str] = None,
    url: Optional[str] = None,
    style: Optional[str] = None,
    icon: Optional[str] = None,
) -> InlineKeyboardButton:
    kwargs: dict = {"text": text}
    if cb is not None:
        kwargs["callback_data"] = cb
    if url is not None:
        kwargs["url"] = url
    if style in ("primary", "success", "danger"):
        kwargs["style"] = style
    if icon and _USE_ICONS:
        kwargs["icon_custom_emoji_id"] = str(icon)
    return InlineKeyboardButton(**kwargs)


def kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _strip_icons(markup: Optional[InlineKeyboardMarkup]) -> Optional[InlineKeyboardMarkup]:
    if not markup:
        return None
    new_rows = []
    for row in markup.inline_keyboard:
        new_row = []
        for b in row:
            data = b.model_dump(exclude_none=True)
            data.pop("icon_custom_emoji_id", None)
            new_row.append(InlineKeyboardButton(**data))
        new_rows.append(new_row)
    return InlineKeyboardMarkup(inline_keyboard=new_rows)


async def safe_edit(
    msg: Message,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    parse_mode: str = "HTML",
    disable_web_page_preview: bool = True,
) -> Message:
    global _USE_ICONS
    try:
        return await msg.edit_text(
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
            disable_web_page_preview=disable_web_page_preview,
        )
    except TelegramBadRequest as e:
        low = str(e).lower()
        if "message is not modified" in low:
            return msg
        if ("emoji" in low or "premium" in low or "icon" in low or "privacy" in low or "document" in low):
            _USE_ICONS = False
            logger.warning("Disabling custom button icons due to Telegram restriction: %s", e)
            return await msg.edit_text(
                text=_strip_tg_emojis(text),
                reply_markup=_strip_icons(reply_markup) if reply_markup else None,
                parse_mode=parse_mode,
                disable_web_page_preview=disable_web_page_preview,
            )
        # Fallback if message had photo/media and cannot be edited to text
        if "there is no text in the message" in low or "message can't be edited" in low:
            try:
                await msg.delete()
            except Exception:
                pass
            return await safe_send(
                msg,
                text=text,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
                disable_web_page_preview=disable_web_page_preview,
            )
        raise


async def safe_answer(call: CallbackQuery, text: Optional[str] = None, show_alert: bool = False) -> None:
    try:
        await call.answer(text, show_alert=show_alert)
    except Exception:
        pass


async def edit_and_answer(
    call: CallbackQuery,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    answer_text: Optional[str] = None,
) -> None:
    await asyncio.gather(
        safe_edit(call.message, text, reply_markup),
        safe_answer(call, answer_text),
    )


_cached_bot_username: str = ""


def set_bot_username(username: str) -> None:
    global _cached_bot_username
    _cached_bot_username = (username or "").lstrip("@")


def get_bot_username() -> str:
    return _cached_bot_username


async def safe_send(
    target: Message,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    parse_mode: str = "HTML",
    disable_web_page_preview: bool = True,
) -> Message:
    global _USE_ICONS
    try:
        return await target.answer(
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
            disable_web_page_preview=disable_web_page_preview,
        )
    except TelegramBadRequest as e:
        low = str(e).lower()
        if ("emoji" in low or "premium" in low or "icon" in low or "privacy" in low or "document" in low):
            _USE_ICONS = False
            logger.warning("Disabling custom button icons due to Telegram restriction: %s", e)
            return await target.answer(
                text=_strip_tg_emojis(text),
                reply_markup=_strip_icons(reply_markup) if reply_markup else None,
                parse_mode=parse_mode,
                disable_web_page_preview=disable_web_page_preview,
            )
        raise


async def safe_answer(call: CallbackQuery, text: Optional[str] = None, show_alert: bool = False) -> None:
    try:
        await call.answer(text, show_alert=show_alert)
    except Exception:
        pass


async def edit_and_answer(
    call: CallbackQuery,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    answer_text: Optional[str] = None,
) -> None:
    await asyncio.gather(
        safe_edit(call.message, text, reply_markup),
        safe_answer(call, answer_text),
    )


_cached_bot_username: str = ""


def set_bot_username(username: str) -> None:
    global _cached_bot_username
    _cached_bot_username = (username or "").lstrip("@")


def get_bot_username() -> str:
    return _cached_bot_username
