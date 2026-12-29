import asyncio
import html
import logging
import re
import time
from typing import Optional
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.types import CallbackQuery, CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, InputRichMessage, Message, WebAppInfo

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


def mask_phone(phone: str) -> str:
    """Mask middle digits of a phone number while keeping country prefix & last 2 digits."""
    clean = re.sub(r"[\s\-()]+", "", str(phone or "").strip())
    if not clean:
        return "—"
    if len(clean) >= 9:
        keep_front = 5 if clean.startswith("+") else 4
        return f"{clean[:keep_front]}{'*' * max(4, len(clean) - keep_front - 2)}{clean[-2:]}"
    if len(clean) >= 6:
        return f"{clean[:2]}{'*' * (len(clean) - 4)}{clean[-2:]}"
    return "*" * len(clean)


def mask_refunded_credentials(text: str) -> str:
    """Mask phone numbers and redact sensitive secrets in refunded order details."""
    if not text:
        return "N/A"
    out_lines: list[str] = []
    for line in str(text).splitlines():
        m_phone = re.match(r"^(\s*(?:phone|number|tel)\s*:\s*)(.+)$", line, flags=re.IGNORECASE)
        if m_phone:
            out_lines.append(f"{m_phone.group(1)}{mask_phone(m_phone.group(2))}")
            continue
        m_sec = re.match(r"^(\s*(?:2fa\s*password|password|stringsession|session)\s*:\s*)(.+)$", line, flags=re.IGNORECASE)
        if m_sec:
            out_lines.append(f"{m_sec.group(1)}[Redacted]")
            continue
        masked_line = re.sub(
            r"\+\d[\d\s\-]{6,15}\d|\b\d{9,15}\b",
            lambda m: mask_phone(m.group(0)),
            line,
        )
        out_lines.append(masked_line)
    return "\n".join(out_lines)


def spec(label: str, value: str) -> str:
    return f"▸ <b>{label}</b>  ›  {value}"


def card_head(emoji_key: str, fallback: str, title: str, tag: str = "") -> str:
    badge = f"  ·  <code>{esc(tag)}</code>" if tag else ""
    return f"{pe(emoji_key, fallback)} <b>{mbold(title)}</b>{badge}"


def rich_table(
    headers: list[str],
    rows: list[list[str]],
    bordered: bool = True,
    alignments: Optional[list[str]] = None,
) -> str:
    """Build a Bot API 10.1 native HTML <table> block for InputRichMessage."""
    attrs = ' border="1"' if bordered else ""
    th_cells = "".join(f"<th>{h}</th>" for h in headers)
    body_rows: list[str] = []
    for r in rows:
        tds: list[str] = []
        for idx, val in enumerate(r):
            al = alignments[idx] if alignments and idx < len(alignments) else "left"
            tds.append(f'<td align="{al}">{val}</td>')
        body_rows.append(f"<tr>{''.join(tds)}</tr>")
    return f"<table{attrs}><thead><tr>{th_cells}</tr></thead><tbody>{''.join(body_rows)}</tbody></table>"


def btn(
    text: str,
    cb: Optional[str] = None,
    url: Optional[str] = None,
    style: Optional[str] = None,
    icon: Optional[str] = None,
    copy_text: Optional[str] = None,
    web_app: Optional[WebAppInfo] = None,
) -> InlineKeyboardButton:
    kwargs: dict = {"text": text}
    if cb is not None:
        kwargs["callback_data"] = cb
    if url is not None:
        kwargs["url"] = url
    if web_app is not None:
        kwargs["web_app"] = web_app
    if copy_text is not None:
        kwargs["copy_text"] = CopyTextButton(text=str(copy_text))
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
    is_rich = "<table" in text and parse_mode == "HTML"
    for attempt in range(2):
        try:
            if is_rich:
                return await msg.bot.edit_message_text(
                    chat_id=msg.chat.id,
                    message_id=msg.message_id,
                    rich_message=InputRichMessage(html=text),
                    reply_markup=reply_markup,
                )
            return await msg.edit_text(
                text=text,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
                disable_web_page_preview=disable_web_page_preview,
            )
        except TelegramNetworkError:
            if attempt == 0:
                continue
            raise
        except TelegramBadRequest as e:
            low = str(e).lower()
            if "message is not modified" in low:
                return msg
            if ("emoji" in low or "premium" in low or "icon" in low or "privacy" in low or "document" in low):
                _USE_ICONS = False
                logger.warning("Disabling custom button icons due to Telegram restriction: %s", e)
                clean_txt = _strip_tg_emojis(text)
                clean_mk = _strip_icons(reply_markup) if reply_markup else None
                if is_rich:
                    return await msg.bot.edit_message_text(
                        chat_id=msg.chat.id,
                        message_id=msg.message_id,
                        rich_message=InputRichMessage(html=clean_txt),
                        reply_markup=clean_mk,
                    )
                return await msg.edit_text(
                    text=clean_txt,
                    reply_markup=clean_mk,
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


async def safe_send(
    target: Message,
    text: str,
    reply_markup: Optional[InlineKeyboardMarkup] = None,
    parse_mode: str = "HTML",
    disable_web_page_preview: bool = True,
) -> Message:
    global _USE_ICONS
    is_rich = "<table" in text and parse_mode == "HTML"
    for attempt in range(2):
        try:
            if is_rich:
                return await target.bot.send_rich_message(
                    chat_id=target.chat.id,
                    rich_message=InputRichMessage(html=text),
                    reply_markup=reply_markup,
                )
            return await target.answer(
                text=text,
                reply_markup=reply_markup,
                parse_mode=parse_mode,
                disable_web_page_preview=disable_web_page_preview,
            )
        except TelegramNetworkError:
            if attempt == 0:
                continue
            raise
        except TelegramBadRequest as e:
            low = str(e).lower()
            if ("emoji" in low or "premium" in low or "icon" in low or "privacy" in low or "document" in low):
                _USE_ICONS = False
                logger.warning("Disabling custom button icons due to Telegram restriction: %s", e)
                clean_txt = _strip_tg_emojis(text)
                clean_mk = _strip_icons(reply_markup) if reply_markup else None
                if is_rich:
                    return await target.bot.send_rich_message(
                        chat_id=target.chat.id,
                        rich_message=InputRichMessage(html=clean_txt),
                        reply_markup=clean_mk,
                    )
                return await target.answer(
                    text=clean_txt,
                    reply_markup=clean_mk,
                    parse_mode=parse_mode,
                    disable_web_page_preview=disable_web_page_preview,
                )
            raise


_pre_acked: dict[str, float] = {}


def mark_pre_acked(qid: str) -> None:
    if not qid:
        return
    now = time.monotonic()
    if len(_pre_acked) > 512:
        for k in [k for k, exp in _pre_acked.items() if exp <= now]:
            _pre_acked.pop(k, None)
    _pre_acked[qid] = now + 30.0


def _consume_pre_acked(qid: str) -> bool:
    exp = _pre_acked.pop(qid, 0.0)
    return bool(exp and time.monotonic() < exp)


async def safe_answer(call: CallbackQuery, text: Optional[str] = None, show_alert: bool = False) -> None:
    if text is None and not show_alert and _consume_pre_acked(getattr(call, "id", "")):
        return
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
    if answer_text is None and _consume_pre_acked(getattr(call, "id", "")):
        await safe_edit(call.message, text, reply_markup)
        return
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


def fmt_table(headers: tuple[str, ...], rows: list[tuple[str, ...]], widths: tuple[int, ...], aligns: str = "LRR") -> str:
    """Format a compact monospace <pre> table sized for Telegram mobile viewports."""
    def _row_str(cols: tuple[str, ...]) -> str:
        cells = []
        for idx, (val, w) in enumerate(zip(cols, widths)):
            s = str(val or "")[:w]
            al = aligns[idx] if idx < len(aligns) else "L"
            cells.append(s.rjust(w) if al == "R" else s.ljust(w))
        return "  ".join(cells).rstrip()

    hdr = _row_str(headers)
    sep = "─" * min(32, max(len(hdr) + 1, 18))
    body = "\n".join(_row_str(r) for r in rows)
    return f"<pre>{esc(hdr)}\n{sep}\n{esc(body)}</pre>"


def fmt_pair_table(left_hdr: str, right_hdr: str, pairs: list[tuple[str, str]], w_left: int = 8, w_right: int = 6) -> str:
    """Format a 2-column-per-row compact monospace <pre> table (fits <=33 chars wide)."""
    def _cell(k: str, v: str) -> str:
        return f"{str(k)[:w_left].ljust(w_left)} {str(v)[:w_right].rjust(w_right)}"

    col_hdr = _cell(left_hdr, right_hdr)
    has_two = len(pairs) > 1
    hdr = f"{col_hdr} │ {col_hdr}" if has_two else col_hdr
    sep = "─" * len(hdr)
    lines = []
    for i in range(0, len(pairs), 2):
        left_s = _cell(*pairs[i])
        if i + 1 < len(pairs):
            lines.append(f"{left_s} │ {_cell(*pairs[i + 1])}")
        else:
            lines.append(left_s)
    return f"<pre>{esc(hdr)}\n{sep}\n{esc(chr(10).join(lines))}</pre>"
