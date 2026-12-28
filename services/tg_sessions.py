import asyncio
import itertools
import re
import time
from typing import Any, Optional

import db

_rr_counter = itertools.cycle(range(1000))
_pending_logins: dict[int, dict[str, Any]] = {}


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
    """Extract a validated Telethon StringSession token from text (ignoring hex auth keys)."""
    from telethon.sessions import StringSession

    for tok in re.split(r"[\s|,;]+", (text or "").strip()):
        if len(tok) < 120 or not tok.startswith("1"):
            continue
        if re.fullmatch(r"[0-9a-fA-F]+", tok):
            continue
        if not re.fullmatch(r"[A-Za-z0-9_\-=]+", tok):
            continue
        try:
            ss = StringSession(tok)
            if ss.auth_key and len(ss.auth_key.key) == 256:
                return tok
        except Exception:
            continue
    return None


async def cancel_phone_login(admin_uid: int) -> None:
    entry = _pending_logins.pop(admin_uid, None)
    if entry and entry.get("client"):
        try:
            await entry["client"].disconnect()
        except Exception:
            pass


async def start_phone_login(admin_uid: int, raw_phone: str) -> dict[str, Any]:
    """Send Telegram OTP code to phone using rotated API ID/Hash credentials."""
    from telethon import TelegramClient
    from telethon.errors import FloodWaitError, PhoneNumberBannedError, PhoneNumberInvalidError
    from telethon.sessions import StringSession

    await cancel_phone_login(admin_uid)
    digits = re.sub(r"\D", "", raw_phone or "")
    if len(digits) < 7 or len(digits) > 15:
        return {"ok": False, "message": "Invalid phone number. Include country code (e.g. +919876543210)."}
    phone = f"+{digits}"

    pool = ordered_pool(await get_api_pool())
    if not pool:
        return {"ok": False, "message": "No Telegram API credentials configured."}

    last_err = "Could not request OTP."
    for api_id, api_hash in pool:
        client = TelegramClient(StringSession(), api_id, api_hash)
        try:
            await client.connect()
            sent = await client.send_code_request(phone)
            _pending_logins[admin_uid] = {
                "client": client,
                "phone": phone,
                "phone_code_hash": sent.phone_code_hash,
                "api_id": api_id,
                "api_hash": api_hash,
                "created_at": time.time(),
            }
            return {"ok": True, "phone": phone, "api_id": api_id}
        except (PhoneNumberInvalidError, PhoneNumberBannedError) as e:
            try:
                await client.disconnect()
            except Exception:
                pass
            return {"ok": False, "message": f"Telegram rejected number: {type(e).__name__}"}
        except FloodWaitError as e:
            last_err = f"FloodWait ({e.seconds}s)"
            try:
                await client.disconnect()
            except Exception:
                pass
            continue
        except Exception as e:
            last_err = str(e)
            try:
                await client.disconnect()
            except Exception:
                pass
            continue
    return {"ok": False, "message": last_err}


async def resend_phone_otp(admin_uid: int) -> dict[str, Any]:
    from telethon.errors import FloodWaitError

    entry = _pending_logins.get(admin_uid)
    if not entry:
        return {"ok": False, "message": "Login session expired. Tap Login via Phone again."}
    client = entry["client"]
    try:
        if not client.is_connected():
            await client.connect()
        sent = await client.send_code_request(entry["phone"])
        entry["phone_code_hash"] = sent.phone_code_hash
        return {"ok": True, "phone": entry["phone"]}
    except FloodWaitError as e:
        return {"ok": False, "message": f"Please wait {e.seconds}s before resending OTP."}
    except Exception as e:
        return {"ok": False, "message": str(e)}


async def _finalize_login_client(admin_uid: int, twofa_pw: str = "") -> dict[str, Any]:
    entry = _pending_logins.pop(admin_uid, None)
    if not entry:
        return {"status": "expired", "message": "Session missing or expired."}
    client = entry["client"]
    try:
        session_str = client.session.save()
        me = await client.get_me()
        phone = f"+{me.phone}" if getattr(me, "phone", None) else entry["phone"]
        premium = bool(getattr(me, "premium", False))

        ch_cnt, grp_cnt, adm_cnt = 0, 0, 0
        try:
            dialogs = await client.get_dialogs(limit=100)
            for dlg in dialogs:
                ent = dlg.entity
                if getattr(dlg, "is_channel", False):
                    if getattr(ent, "megagroup", False):
                        grp_cnt += 1
                    else:
                        ch_cnt += 1
                    if getattr(ent, "creator", False) or getattr(ent, "admin_rights", None):
                        adm_cnt += 1
                elif getattr(dlg, "is_group", False):
                    grp_cnt += 1
                    if getattr(ent, "creator", False) or getattr(ent, "admin_rights", None):
                        adm_cnt += 1
        except Exception:
            pass

        return {
            "status": "ok",
            "phone": phone,
            "session": session_str,
            "premium": premium,
            "twofa": bool(twofa_pw),
            "password": twofa_pw,
            "channels": ch_cnt,
            "groups": grp_cnt,
            "admin": adm_cnt,
        }
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def submit_phone_otp(admin_uid: int, raw_code: str) -> dict[str, Any]:
    from telethon.errors import PhoneCodeExpiredError, PhoneCodeInvalidError, SessionPasswordNeededError

    entry = _pending_logins.get(admin_uid)
    if not entry:
        return {"status": "expired", "message": "Login session expired. Start again."}
    code = re.sub(r"\D", "", raw_code or "")
    if len(code) < 4:
        return {"status": "invalid_code", "message": "Send the 5-digit numeric OTP code."}

    client = entry["client"]
    try:
        if not client.is_connected():
            await client.connect()
        await client.sign_in(
            phone=entry["phone"],
            code=code,
            phone_code_hash=entry["phone_code_hash"],
        )
        return await _finalize_login_client(admin_uid, twofa_pw="")
    except SessionPasswordNeededError:
        return {"status": "2fa_required"}
    except PhoneCodeInvalidError:
        return {"status": "invalid_code", "message": "Invalid OTP code. Check and re-enter the code."}
    except PhoneCodeExpiredError:
        await cancel_phone_login(admin_uid)
        return {"status": "expired", "message": "OTP expired. Please start again."}
    except Exception as e:
        await cancel_phone_login(admin_uid)
        return {"status": "error", "message": str(e)}


async def submit_phone_2fa(admin_uid: int, password: str) -> dict[str, Any]:
    from telethon.errors import PasswordHashInvalidError

    entry = _pending_logins.get(admin_uid)
    if not entry:
        return {"status": "expired", "message": "Login session expired. Start again."}
    client = entry["client"]
    try:
        if not client.is_connected():
            await client.connect()
        await client.sign_in(password=password)
        return await _finalize_login_client(admin_uid, twofa_pw=password)
    except PasswordHashInvalidError:
        return {"status": "invalid_2fa", "message": "Wrong 2FA password. Please try again."}
    except Exception as e:
        await cancel_phone_login(admin_uid)
        return {"status": "error", "message": str(e)}


def _extract_otp_code(txt: str) -> Optional[str]:
    if not txt:
        return None
    low = txt.lower()
    m = re.search(r"(?:login\s*code|verification\s*code|code)\s*[:\-]?\s*(\d{5,8})\b", txt, re.IGNORECASE)
    if m:
        return m.group(1)
    if any(k in low for k in ("code", "telegram", "login")):
        m2 = re.search(r"\b(\d{5,8})\b", txt)
        if m2:
            return m2.group(1)
    return None


async def read_otp_from_session(session_str: str, wait_sec: int = 35) -> dict:
    """Connect using rotated Telegram API credentials and fetch latest 5-8 digit OTP from 777000."""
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
        client = None
        try:
            client = TelegramClient(StringSession(session_str), api_id, api_hash)
            await asyncio.wait_for(client.connect(), timeout=7.0)
            if not await asyncio.wait_for(client.is_user_authorized(), timeout=5.0):
                return {"ok": False, "message": "Session is unauthorized or expired."}

            deadline = asyncio.get_running_loop().time() + max(5, wait_sec)
            while True:
                msgs = await asyncio.wait_for(client.get_messages(777000, limit=5), timeout=7.0)
                for m in msgs:
                    code = _extract_otp_code(m.message or "")
                    if code:
                        return {"ok": True, "code": code, "api_id": api_id}
                if asyncio.get_running_loop().time() >= deadline:
                    return {"ok": False, "message": "No login code yet. Request OTP in Telegram and tap Refresh OTP."}
                await asyncio.sleep(2.5)
        except Exception as e:
            last_err = str(e) or type(e).__name__
            if "not a valid string" in last_err.lower():
                return {"ok": False, "message": "Session is not a Telethon StringSession."}
            continue
        finally:
            if client is not None:
                try:
                    await asyncio.wait_for(client.disconnect(), timeout=3.0)
                except Exception:
                    pass
    return {"ok": False, "message": f"Session OTP error: {last_err[:120]}"}
