import time
from typing import Any, Optional
import httpx

import db
from services.countries import country_info

BASE_URL = "https://5sim.net/v1"

_cache: dict[str, tuple[float, Any]] = {}


def _get_cached(key: str) -> Any:
    entry = _cache.get(key)
    if entry and entry[0] > time.time():
        return entry[1]
    return None


def _set_cached(key: str, data: Any, ttl: int = 60) -> Any:
    _cache[key] = (time.time() + ttl, data)
    return data


async def get_rate_cfg() -> tuple[float, float]:
    s = await db.get_all_settings()
    rub_to_inr = float(s.get("fivesim_rub_to_inr", "1.08"))
    markup_pct = float(s.get("fivesim_markup_pct", "30"))
    return rub_to_inr, markup_pct


def _to_inr(cost_rub: float, rub_to_inr: float, markup_pct: float) -> float:
    return round(cost_rub * rub_to_inr * (1.0 + markup_pct / 100.0), 2)


async def fetch_whatsapp_catalog() -> list[dict[str, Any]]:
    """
    Fetch live WhatsApp numbers & operators from 5sim guest prices endpoint.
    Returns list of country dicts:
    {slug, iso, name, flag, dial, total_count, cheapest_inr, best_operator, best_rate, operators: [...]}
    """
    rub_to_inr, markup = await get_rate_cfg()
    cache_key = f"5sim:wa:{rub_to_inr}:{markup}"
    cached = _get_cached(cache_key)
    if cached is not None:
        return cached

    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.get(
            f"{BASE_URL}/guest/prices",
            params={"product": "whatsapp"},
            headers={"Accept": "application/json"},
        )
        resp.raise_for_status()
        data = resp.json()

    wa_map = data.get("whatsapp") or data
    countries: list[dict[str, Any]] = []
    if not isinstance(wa_map, dict):
        return []

    for slug, ops in wa_map.items():
        if not isinstance(ops, dict):
            continue
        parsed_ops = []
        total_count = 0
        for op_name, info in ops.items():
            if not isinstance(info, dict):
                continue
            count = int(info.get("count") or 0)
            cost = float(info.get("cost") or 0.0)
            if count <= 0 or cost <= 0:
                continue
            rate = info.get("rate")
            rate_val = float(rate) if rate is not None else 0.0
            price_inr = _to_inr(cost, rub_to_inr, markup)
            total_count += count
            parsed_ops.append({
                "operator": op_name,
                "count": count,
                "cost_rub": cost,
                "price_inr": price_inr,
                "rate": rate_val,
                "rate_raw": rate,
            })

        if not parsed_ops:
            continue

        parsed_ops.sort(key=lambda x: x["price_inr"])
        best_op = max(parsed_ops, key=lambda x: (x["rate"], -x["price_inr"]))
        iso, name, flag, dial = country_info(slug)
        countries.append({
            "slug": slug,
            "iso": iso,
            "name": name,
            "flag": flag,
            "dial": dial,
            "total_count": total_count,
            "cheapest_inr": parsed_ops[0]["price_inr"],
            "best_operator": best_op["operator"],
            "best_rate": best_op["rate"],
            "operators": parsed_ops,
        })

    return _set_cached(cache_key, countries, ttl=60)


async def _user_request(path: str) -> dict[str, Any]:
    api_key = await db.get_setting("fivesim_api_key", "")
    if not api_key:
        raise RuntimeError("FIVESIM_KEY_MISSING")
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.get(
            f"{BASE_URL}{path}",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
            },
        )
        if resp.status_code == 401:
            raise RuntimeError("FIVESIM_KEY_INVALID")
        if resp.status_code == 400:
            raise RuntimeError(f"FIVESIM_BAD_REQUEST: {resp.text}")
        resp.raise_for_status()
        return resp.json()


async def buy_activation(country_slug: str, operator: str = "any") -> dict[str, Any]:
    return await _user_request(f"/user/buy/activation/{country_slug}/{operator}/whatsapp")


async def check_activation(activation_id: str) -> dict[str, Any]:
    return await _user_request(f"/user/check/{activation_id}")


async def cancel_activation(activation_id: str) -> dict[str, Any]:
    return await _user_request(f"/user/cancel/{activation_id}")


async def finish_activation(activation_id: str) -> dict[str, Any]:
    return await _user_request(f"/user/finish/{activation_id}")
