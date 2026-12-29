import asyncio
import logging
import time
from typing import Optional
import httpx

import db

logger = logging.getLogger("blaze-store.fx")

_rate: float = 92.95
_last_sync_at: float = 0.0
_last_source: str = "default"
_fx_task: Optional[asyncio.Task] = None


def get_usd_rate() -> float:
    return _rate if _rate > 1.0 else 92.95


def set_usd_rate(rate: float, source: str = "manual") -> None:
    global _rate, _last_sync_at, _last_source
    if rate and rate > 1.0:
        _rate = round(float(rate), 4)
        _last_sync_at = time.time()
        _last_source = source


def get_fx_status() -> dict:
    return {
        "rate": get_usd_rate(),
        "source": _last_source,
        "last_sync_at": _last_sync_at,
    }


def fmt_money(amount_inr: float, curr: str = "USD", compact: bool = False) -> str:
    val = float(amount_inr or 0.0)
    if (curr or "USD").upper() == "USD":
        usd = val / get_usd_rate()
        if 0 < abs(usd) < 0.01:
            return f"${usd:.4f}"
        return f"${usd:.2f}" if compact else f"${usd:,.2f}"
    return f"₹{val:.2f}" if compact else f"₹{val:,.2f}"


def fmt_price_short(amount_inr: float, curr: str = "USD") -> str:
    val = float(amount_inr or 0.0)
    if (curr or "USD").upper() == "USD":
        usd = val / get_usd_rate()
        return f"${usd:,.2f}"
    return f"₹{val:,.0f}"


def fmt_otp_rate(amount_inr: float, curr: str = "USD", short: bool = True) -> str:
    val = float(amount_inr or 0.0)
    if val <= 0.0:
        return "FREE"
    return fmt_price_short(val, curr) if short else fmt_money(val, curr)


def inr_from_user_amount(amount: float, curr: str = "USD") -> float:
    if (curr or "USD").upper() == "USD":
        return round(float(amount) * get_usd_rate(), 2)
    return round(float(amount), 2)


def user_amount_from_inr(amount_inr: float, curr: str = "USD") -> float:
    if (curr or "USD").upper() == "USD":
        return round(float(amount_inr) / get_usd_rate(), 2)
    return round(float(amount_inr), 2)


async def init_fx() -> None:
    raw = await db.get_setting("usd_to_inr", "92.95")
    try:
        r = float(raw)
        if r > 1.0:
            set_usd_rate(r, "db")
    except ValueError:
        pass
    if await db.get_setting("auto_sync_usd", "1") == "1":
        await sync_live_rate(force=True)


async def _fetch_live_usd_inr() -> tuple[Optional[float], str]:
    sources = [
        ("open.er-api", "https://open.er-api.com/v6/latest/USD"),
        ("jsdelivr-fx", "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/usd.min.json"),
    ]
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as cl:
        for name, url in sources:
            try:
                resp = await cl.get(url)
                if resp.status_code != 200:
                    continue
                data = resp.json()
                raw = (data.get("rates") or {}).get("INR") or (data.get("usd") or {}).get("inr")
                if raw:
                    val = float(raw)
                    if 10.0 < val < 500.0:
                        return round(val, 2), name
            except Exception as e:
                logger.debug("FX source %s failed: %s", name, e)
    return None, ""


async def sync_live_rate(force: bool = False) -> Optional[float]:
    if not force and await db.get_setting("auto_sync_usd", "1") != "1":
        return None
    rate, src = await _fetch_live_usd_inr()
    if rate is not None:
        set_usd_rate(rate, src)
        await db.set_setting("usd_to_inr", f"{rate:.2f}")
        logger.info("FX live synced: 1 USD = ₹%.2f (%s)", rate, src)
        return rate
    return None


async def start_fx_loop() -> None:
    while True:
        await asyncio.sleep(600)
        try:
            await sync_live_rate(force=False)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug("FX loop error: %s", e)
