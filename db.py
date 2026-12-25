import os
import time
from typing import Any, Optional
import aiosqlite

from config import DB_PATH, DEFAULT_FSUB_CHANNELS, DEFAULT_SETTINGS, OWNER_ID, OWNER_IDS

_conn: Optional[aiosqlite.Connection] = None
_settings_cache: Optional[tuple[float, dict[str, str]]] = None
_fsub_cache: Optional[tuple[float, list[aiosqlite.Row]]] = None
_staff_roles_cache: Optional[tuple[float, dict[int, str]]] = None
_user_currency_cache: dict[int, tuple[float, str]] = {}
_user_tier_cache: dict[int, tuple[float, str]] = {}
_CROSS_PROC_TTL = 3.0


def invalidate_fsub_cache() -> None:
    global _fsub_cache
    _fsub_cache = None


def invalidate_staff_cache() -> None:
    global _staff_roles_cache
    _staff_roles_cache = None


async def get_db() -> aiosqlite.Connection:
    global _conn
    if _conn is None:
        os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
        _conn = await aiosqlite.connect(DB_PATH)
        _conn.row_factory = aiosqlite.Row
        await _conn.execute("PRAGMA journal_mode=WAL;")
        await _conn.execute("PRAGMA synchronous=NORMAL;")
        await _conn.execute("PRAGMA temp_store=MEMORY;")
        await _conn.execute("PRAGMA cache_size=-16000;")
        await _conn.execute("PRAGMA foreign_keys=ON;")
    return _conn


async def close_db() -> None:
    global _conn
    if _conn is not None:
        await _conn.close()
        _conn = None


async def init_db() -> None:
    db = await get_db()
    await db.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            balance REAL NOT NULL DEFAULT 0.0,
            deposited REAL NOT NULL DEFAULT 0.0,
            spent REAL NOT NULL DEFAULT 0.0,
            captcha_ok INTEGER NOT NULL DEFAULT 0,
            terms_ok INTEGER NOT NULL DEFAULT 0,
            s1_terms_at INTEGER NOT NULL DEFAULT 0,
            s2_terms_at INTEGER NOT NULL DEFAULT 0,
            wa_terms_at INTEGER NOT NULL DEFAULT 0,
            referred_by INTEGER,
            ref_credited INTEGER NOT NULL DEFAULT 0,
            is_banned INTEGER NOT NULL DEFAULT 0,
            currency TEXT NOT NULL DEFAULT '',
            browse_tier TEXT NOT NULL DEFAULT 'good',
            created_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS fsub_channels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL UNIQUE,
            title TEXT NOT NULL,
            invite_link TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 1,
            enabled INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS admins (
            user_id INTEGER PRIMARY KEY,
            added_by INTEGER,
            role TEXT NOT NULL DEFAULT 'admin',
            created_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS manual_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            country_code TEXT NOT NULL,
            country_name TEXT NOT NULL,
            flag TEXT NOT NULL DEFAULT '🌐',
            dial_code TEXT NOT NULL DEFAULT '',
            price_inr REAL NOT NULL,
            origin TEXT NOT NULL DEFAULT 'Manual',
            title TEXT NOT NULL DEFAULT '',
            login_data TEXT NOT NULL,
            spam INTEGER NOT NULL DEFAULT 0,
            premium INTEGER NOT NULL DEFAULT 0,
            twofa INTEGER NOT NULL DEFAULT 0,
            has_email INTEGER NOT NULL DEFAULT 0,
            groups_count INTEGER NOT NULL DEFAULT 0,
            channels_count INTEGER NOT NULL DEFAULT 0,
            admin_count INTEGER NOT NULL DEFAULT 0,
            last_seen TEXT NOT NULL DEFAULT 'Recent',
            status TEXT NOT NULL DEFAULT 'available',
            buyer_id INTEGER,
            created_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            category TEXT NOT NULL,
            country_code TEXT NOT NULL DEFAULT '',
            country_name TEXT NOT NULL DEFAULT '',
            item_ref TEXT NOT NULL DEFAULT '',
            price_inr REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'completed',
            delivery_data TEXT NOT NULL DEFAULT '',
            meta_json TEXT NOT NULL DEFAULT '{}',
            created_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            type TEXT NOT NULL,
            amount REAL NOT NULL,
            method TEXT NOT NULL DEFAULT '',
            ref TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'completed',
            created_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS deposits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            method TEXT NOT NULL,
            amount_inr REAL NOT NULL,
            utr_or_txid TEXT NOT NULL DEFAULT '',
            gateway_ref TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending_review',
            created_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS wa_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            activation_id TEXT NOT NULL,
            country TEXT NOT NULL,
            operator TEXT NOT NULL,
            phone TEXT NOT NULL,
            price_inr REAL NOT NULL,
            code TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            expires_at INTEGER NOT NULL,
            created_at INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS web_auth_codes (
            req_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            code TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL
        );
        """
    )

    for k, v in DEFAULT_SETTINGS.items():
        await db.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
            (k, str(v)),
        )

    try:
        await db.execute("ALTER TABLE admins ADD COLUMN role TEXT NOT NULL DEFAULT 'admin'")
    except Exception:
        pass
    try:
        await db.execute("ALTER TABLE users ADD COLUMN currency TEXT NOT NULL DEFAULT ''")
    except Exception:
        pass
    try:
        await db.execute("ALTER TABLE users ADD COLUMN browse_tier TEXT NOT NULL DEFAULT 'good'")
    except Exception:
        pass

    cur = await db.execute("SELECT COUNT(*) AS cnt FROM fsub_channels")
    row = await cur.fetchone()
    if row["cnt"] == 0:
        for ch in DEFAULT_FSUB_CHANNELS:
            await db.execute(
                "INSERT OR IGNORE INTO fsub_channels(chat_id, title, invite_link, sort_order, enabled) VALUES (?, ?, ?, ?, 1)",
                (ch["chat_id"], ch["title"], ch["invite_link"], ch["sort_order"]),
            )

    now_ts = int(time.time())
    for oid in OWNER_IDS:
        await db.execute(
            "INSERT INTO admins(user_id, added_by, role, created_at) VALUES (?, ?, 'owner', ?) ON CONFLICT(user_id) DO UPDATE SET role = 'owner'",
            (oid, OWNER_ID, now_ts),
        )
    await db.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_orders_user_id ON orders(user_id);
        CREATE INDEX IF NOT EXISTS idx_users_ref ON users(referred_by, ref_credited);
        CREATE INDEX IF NOT EXISTS idx_tx_user_id ON transactions(user_id);
        CREATE INDEX IF NOT EXISTS idx_manual_avail_cc ON manual_accounts(status, country_code);
        CREATE INDEX IF NOT EXISTS idx_deposits_status ON deposits(status);
        """
    )
    await db.commit()


async def get_setting(key: str, default: str = "") -> str:
    s = await get_all_settings()
    return s.get(key, default)


async def get_all_settings() -> dict[str, str]:
    global _settings_cache
    now = time.time()
    if _settings_cache is not None and (now - _settings_cache[0]) < _CROSS_PROC_TTL:
        return dict(_settings_cache[1])
    db = await get_db()
    cur = await db.execute("SELECT key, value FROM settings")
    rows = await cur.fetchall()
    data = {r["key"]: r["value"] for r in rows}
    _settings_cache = (now, data)
    return dict(data)


async def set_setting(key: str, value: Any) -> None:
    global _settings_cache
    db = await get_db()
    await db.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )
    await db.commit()
    if _settings_cache is not None:
        _settings_cache[1][key] = str(value)
        _settings_cache = (time.time(), _settings_cache[1])


def is_root_owner(user_id: int) -> bool:
    return user_id in OWNER_IDS


async def _load_staff_map() -> dict[int, str]:
    global _staff_roles_cache
    now = time.time()
    if _staff_roles_cache is not None and (now - _staff_roles_cache[0]) < _CROSS_PROC_TTL:
        return _staff_roles_cache[1]
    db = await get_db()
    cur = await db.execute("SELECT user_id, role FROM admins")
    m: dict[int, str] = {
        int(r["user_id"]): ("owner" if (r["role"] or "").lower() == "owner" else "admin")
        for r in await cur.fetchall()
    }
    for oid in OWNER_IDS:
        m[oid] = "owner"
    _staff_roles_cache = (now, m)
    return m


async def get_staff_role(user_id: int) -> Optional[str]:
    if user_id in OWNER_IDS:
        return "owner"
    return (await _load_staff_map()).get(user_id)


async def is_owner(user_id: int) -> bool:
    return (await get_staff_role(user_id)) == "owner"


async def is_admin(user_id: int) -> bool:
    return (await get_staff_role(user_id)) in ("owner", "admin")


async def get_all_staff_ids() -> set[int]:
    return set((await _load_staff_map()).keys())


async def list_staff() -> list[dict[str, Any]]:
    db = await get_db()
    cur = await db.execute(
        """
        SELECT a.user_id, a.role, a.added_by, a.created_at, u.username, u.first_name
        FROM admins a
        LEFT JOIN users u ON u.user_id = a.user_id
        ORDER BY CASE WHEN a.role = 'owner' THEN 0 ELSE 1 END, a.created_at ASC
        """
    )
    rows = await cur.fetchall()
    seen: set[int] = set()
    out: list[dict[str, Any]] = []
    for oid in OWNER_IDS:
        seen.add(oid)
        u = await get_user(oid)
        out.append({
            "user_id": oid,
            "role": "owner",
            "is_root": True,
            "username": (u["username"] if u else "") or "",
            "first_name": (u["first_name"] if u else "") or "Root Owner",
        })
    for r in rows:
        uid = int(r["user_id"])
        if uid in seen:
            continue
        seen.add(uid)
        out.append({
            "user_id": uid,
            "role": "owner" if (r["role"] or "").lower() == "owner" else "admin",
            "is_root": False,
            "username": r["username"] or "",
            "first_name": r["first_name"] or "",
        })
    return out


async def set_staff_role(user_id: int, role: str, added_by: int) -> None:
    clean_role = "owner" if role == "owner" else "admin"
    db = await get_db()
    await db.execute(
        """
        INSERT INTO admins(user_id, added_by, role, created_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET role = excluded.role, added_by = excluded.added_by
        """,
        (user_id, added_by, clean_role, int(time.time())),
    )
    await db.commit()
    invalidate_staff_cache()


async def remove_staff(user_id: int) -> bool:
    if user_id in OWNER_IDS:
        return False
    db = await get_db()
    cur = await db.execute("DELETE FROM admins WHERE user_id = ?", (user_id,))
    await db.commit()
    invalidate_staff_cache()
    return cur.rowcount > 0


async def resolve_user_identifier(raw: str) -> Optional[int]:
    s = (raw or "").strip()
    if s.isdigit():
        return int(s)
    if s.startswith("@"):
        uname = s[1:].strip().lower()
        if uname:
            db = await get_db()
            cur = await db.execute("SELECT user_id FROM users WHERE LOWER(username) = ?", (uname,))
            row = await cur.fetchone()
            if row:
                return int(row["user_id"])
    return None


async def get_user(user_id: int) -> Optional[aiosqlite.Row]:
    db = await get_db()
    cur = await db.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
    return await cur.fetchone()


async def get_user_currency(user_id: int) -> str:
    now = time.time()
    cached = _user_currency_cache.get(user_id)
    if cached and (now - cached[0]) < _CROSS_PROC_TTL and cached[1] in ("INR", "USD"):
        return cached[1]
    u = await get_user(user_id)
    if u:
        raw = (u["currency"] or "").strip().upper()
        if raw in ("INR", "USD"):
            _user_currency_cache[user_id] = (now, raw)
            return raw
    return "INR"


async def set_user_currency(user_id: int, currency: str) -> str:
    clean = "USD" if (currency or "").strip().upper() == "USD" else "INR"
    db = await get_db()
    await db.execute("UPDATE users SET currency = ? WHERE user_id = ?", (clean, user_id))
    await db.commit()
    _user_currency_cache[user_id] = (time.time(), clean)
    return clean


async def get_user_tier(user_id: int) -> str:
    now = time.time()
    cached = _user_tier_cache.get(user_id)
    if cached and (now - cached[0]) < _CROSS_PROC_TTL and cached[1] in ("cheap", "good", "manual"):
        return cached[1]
    u = await get_user(user_id)
    if u:
        try:
            raw = (u["browse_tier"] or "").strip().lower()
        except (IndexError, KeyError):
            raw = ""
        if raw in ("cheap", "good", "manual"):
            _user_tier_cache[user_id] = (now, raw)
            return raw
    return "good"


async def set_user_tier(user_id: int, tier: str) -> str:
    clean = tier if tier in ("cheap", "good", "manual") else "good"
    now = time.time()
    cached = _user_tier_cache.get(user_id)
    if cached and cached[1] == clean:
        return clean
    db = await get_db()
    await db.execute("UPDATE users SET browse_tier = ? WHERE user_id = ?", (clean, user_id))
    await db.commit()
    _user_tier_cache[user_id] = (now, clean)
    return clean


async def ensure_user(
    user_id: int,
    username: Optional[str] = None,
    first_name: Optional[str] = None,
    referred_by: Optional[int] = None,
) -> aiosqlite.Row:
    db = await get_db()
    now = int(time.time())
    existing = await get_user(user_id)
    if existing is None:
        ref = referred_by if (referred_by and referred_by != user_id) else None
        if ref:
            ref_user = await get_user(ref)
            if ref_user is None:
                ref = None
        await db.execute(
            """
            INSERT INTO users(user_id, username, first_name, referred_by, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, username or "", first_name or "", ref, now),
        )
        await db.commit()
    else:
        new_u = username or existing["username"]
        new_f = first_name or existing["first_name"]
        if new_u != existing["username"] or new_f != existing["first_name"]:
            await db.execute(
                "UPDATE users SET username = ?, first_name = ? WHERE user_id = ?",
                (new_u, new_f, user_id),
            )
            await db.commit()
            return await get_user(user_id)
        return existing
    return await get_user(user_id)


async def credit_referral_if_eligible(user_id: int) -> Optional[tuple[int, float]]:
    db = await get_db()
    u = await get_user(user_id)
    if not u or not u["referred_by"] or u["ref_credited"]:
        return None
    if not u["captcha_ok"]:
        return None
    reward = float(await get_setting("referral_reward", "0.01"))
    ref_id = int(u["referred_by"])
    now = int(time.time())
    await db.execute("UPDATE users SET ref_credited = 1 WHERE user_id = ?", (user_id,))
    await db.execute("UPDATE users SET balance = balance + ? WHERE user_id = ?", (reward, ref_id))
    await db.execute(
        "INSERT INTO transactions(user_id, type, amount, method, ref, status, created_at) VALUES (?, 'referral', ?, 'referral', ?, 'completed', ?)",
        (ref_id, reward, f"ref:{user_id}", now),
    )
    await db.commit()
    return (ref_id, reward)


async def count_referrals(user_id: int) -> int:
    db = await get_db()
    cur = await db.execute(
        "SELECT COUNT(*) AS cnt FROM users WHERE referred_by = ? AND ref_credited = 1",
        (user_id,),
    )
    row = await cur.fetchone()
    return int(row["cnt"]) if row else 0


async def count_user_orders(user_id: int) -> int:
    db = await get_db()
    cur = await db.execute("SELECT COUNT(*) AS cnt FROM orders WHERE user_id = ?", (user_id,))
    row = await cur.fetchone()
    return int(row["cnt"]) if row else 0


async def adjust_balance(
    user_id: int,
    delta: float,
    tx_type: str,
    method: str = "",
    ref: str = "",
    add_deposited: float = 0.0,
    add_spent: float = 0.0,
) -> bool:
    db = await get_db()
    now = int(time.time())
    if delta < 0:
        cur = await db.execute(
            "UPDATE users SET balance = balance + ?, spent = spent + ? WHERE user_id = ? AND balance + ? >= -1e-9",
            (delta, add_spent, user_id, delta),
        )
        if cur.rowcount == 0:
            return False
    else:
        await db.execute(
            "UPDATE users SET balance = balance + ?, deposited = deposited + ?, spent = spent + ? WHERE user_id = ?",
            (delta, add_deposited, add_spent, user_id),
        )
    await db.execute(
        "INSERT INTO transactions(user_id, type, amount, method, ref, status, created_at) VALUES (?, ?, ?, ?, ?, 'completed', ?)",
        (user_id, tx_type, delta, method, ref, now),
    )
    await db.commit()
    return True


async def get_fsub_channels(only_enabled: bool = True) -> list[aiosqlite.Row]:
    global _fsub_cache
    now = time.time()
    if _fsub_cache is None or (now - _fsub_cache[0]) >= _CROSS_PROC_TTL:
        db = await get_db()
        cur = await db.execute("SELECT * FROM fsub_channels ORDER BY sort_order ASC, id ASC")
        _fsub_cache = (now, list(await cur.fetchall()))
    rows = _fsub_cache[1]
    if only_enabled:
        return [r for r in rows if r["enabled"] == 1]
    return list(rows)


async def approve_deposit_if_pending(dep_id: int) -> Optional[aiosqlite.Row]:
    db = await get_db()
    cur = await db.execute(
        "UPDATE deposits SET status = 'approved' WHERE id = ? AND status = 'pending_review'",
        (dep_id,),
    )
    if cur.rowcount == 0:
        await db.commit()
        return None
    cur_d = await db.execute("SELECT * FROM deposits WHERE id = ?", (dep_id,))
    row = await cur_d.fetchone()
    await db.commit()
    return row


async def create_web_auth_request(req_id: str, user_id: int, code: str, ttl_sec: int = 300) -> None:
    db = await get_db()
    now = int(time.time())
    await db.execute("DELETE FROM web_auth_codes WHERE expires_at < ?", (now,))
    await db.execute(
        "INSERT OR REPLACE INTO web_auth_codes(req_id, user_id, code, status, created_at, expires_at) VALUES (?, ?, ?, 'pending', ?, ?)",
        (req_id, user_id, code, now, now + ttl_sec),
    )
    await db.commit()


async def get_web_auth_request(req_id: str) -> Optional[aiosqlite.Row]:
    db = await get_db()
    cur = await db.execute("SELECT * FROM web_auth_codes WHERE req_id = ?", (req_id,))
    return await cur.fetchone()


async def set_web_auth_status(req_id: str, user_id: int, status: str) -> bool:
    db = await get_db()
    now = int(time.time())
    cur = await db.execute(
        "UPDATE web_auth_codes SET status = ? WHERE req_id = ? AND user_id = ? AND status = 'pending' AND expires_at >= ?",
        (status, req_id, user_id, now),
    )
    await db.commit()
    return cur.rowcount > 0


async def consume_web_auth_request(req_id: str, code: Optional[str] = None) -> Optional[int]:
    db = await get_db()
    now = int(time.time())
    cur = await db.execute("SELECT * FROM web_auth_codes WHERE req_id = ?", (req_id,))
    row = await cur.fetchone()
    if not row or int(row["expires_at"]) < now:
        return None
    ok = (row["status"] == "approved") or (code is not None and row["code"] == code.strip() and row["status"] == "pending")
    if not ok:
        return None
    await db.execute("UPDATE web_auth_codes SET status = 'used' WHERE req_id = ?", (req_id,))
    await db.commit()
    return int(row["user_id"])
