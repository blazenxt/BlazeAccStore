from typing import Any, Optional

# Per-user interactive state:
# user_id -> {"mode": str, "data": dict}
_user_states: dict[int, dict[str, Any]] = {}

# Per-user Telegram browse preferences:
# user_id -> {"tier": "cheap"|"good"|"manual", "sort": "price_asc"|"price_desc"|"az", "filters": {...}, "cy_filters": {...}}
_browse_prefs: dict[int, dict[str, Any]] = {}


def set_user_state(user_id: int, mode: str, data: Optional[dict[str, Any]] = None) -> None:
    _user_states[user_id] = {"mode": mode, "data": data or {}}


def get_user_state(user_id: int) -> Optional[dict[str, Any]]:
    return _user_states.get(user_id)


def clear_user_state(user_id: int) -> None:
    _user_states.pop(user_id, None)


def has_prefs(user_id: int) -> bool:
    return user_id in _browse_prefs


def get_prefs(user_id: int) -> dict[str, Any]:
    if user_id not in _browse_prefs:
        _browse_prefs[user_id] = {
            "tier": "good",
            "sort": "price_asc",
            "filters": {
                "spam": "any",
                "premium": "any",
                "origin": "any",
                "email": "any",
                "keyword": "",
            },
        }
    return _browse_prefs[user_id]
