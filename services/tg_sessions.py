import asyncio
import itertools
import re
from typing import Optional

import db

_rr_counter = itertools.cycle(range(1000))


def parse_api_credentials(raw: str) -> list[tuple[int, str]]:
    """Parse 'id1:hash1,id2:hash2,...' into a deduplicated list of (api_id, api_hash)."""
    pairs: list[tuple[int, str]] = []
    seen: set[tuple[int, str]] = set()
    for chunk in re.split(r"[\s,;]+", (raw or "").strip()):
        if not chunk or ":" not in chunk:
            continue
        left, right = chunk.split(":", 1)
        left, right = left.strip(), right.strip()
        if not left.isdigit() or len(right) < 16:
            continue
        pair = (int(left), right)
        if pair not in seen:
            seen.add(pair)
            pairs.append(pair)
    return pairs


async def get_api_pool() -> list[tuple[int, str]]:
    from config import DEFAULT_SETTINGS
    raw = (await db.get_setting("tg_api_credentials", "")).strip() or DEFAULT_SETTINGS.get("tg_api_credentials", "")
    return parse_api_credentials(raw)


def ordered_pool(pool: list[tuple[int, str]]) -> list[tuple[int, str]]:
    if not pool:
        return []
    start = next(_rr_counter) % len(pool)
    return pool[start:] + pool[:start]


def extract_string_session(text: str) -> Optional[str]:
    """Extract a likely Telethon StringSession token (base64url starting with '1') from text."""
    for tok in re.split(r"[\s|,;]+", (text or "").strip()):
        if len(tok) >= 120 and tok.startswith("1") and re.fullmatch(r"[A-Za-z0-9_\-=]+", tok):
            return tok
    return None


async def read_otp_from_session(session_str: str, wait_sec: int = 35) -> dict:
    """Connect using rotated Telegram API credentials and fetch latest 5-digit OTP from 777000."""
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
    except ImportError:
        return {"ok": False, "message": "Telethon not installed on server."}

    pool = ordered_pool(await get_api_pool())
    if not pool:
        return {"ok": False, "message": "No Telegram API credentials configured."}

    last_err = "No OTP yet."
    for api_id, api_hash in pool:
        client = TelegramClient(StringSession(session_str), api_id, api_hash)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                return {"ok": False, "message": "Session is unauthorized or expired."}

            deadline = asyncio.get_running_loop().time() + max(5, wait_sec)
            while True:
                msgs = await client.get_messages(777000, limit=3)
                for m in msgs:
                    txt = m.message or ""
                    match = re.search(r"\b(\d{5})\b", txt)
                    if match and ("code" in txt.lower() or "telegram" in txt.lower() or "login" in txt.lower()):
                        return {"ok": True, "code": match.group(1), "api_id": api_id}
                if asyncio.get_running_loop().time() >= deadline:
                    return {"ok": False, "message": "No login code yet. Request OTP in Telegram and tap Refresh OTP."}
                await asyncio.sleep(3.0)
        except Exception as e:
            last_err = str(e)
            continue
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass
    return {"ok": False, "message": f"Session OTP error: {last_err[:120]}"}
