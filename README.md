<div align="center">

# ⚡ BlazeAccStore

**High-Speed Telegram Account Store Bot built with `aiogram` v3, `Telethon`, `httpx` & `aiosqlite`**

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![aiogram](https://img.shields.io/badge/aiogram-v3.30%2B-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white)](https://docs.aiogram.dev/)
[![Telethon](https://img.shields.io/badge/Telethon-1.37%2B-0088CC?style=for-the-badge&logo=telegram&logoColor=white)](https://docs.telethon.dev/)
[![SQLite](https://img.shields.io/badge/aiosqlite-Async%20SQLite-003B57?style=for-the-badge&logo=sqlite&logoColor=white)](https://sqlite.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-22C55E?style=for-the-badge)](LICENSE)

*Automated Telegram Account Marketplace · Live Upstream Stock Sync · Instant `.session` & OTP Delivery · Dual Currency (INR/USD) · UPI QR & Crypto Deposits · Full Admin Control Center*

</div>

---

## ✨ Key Features

### 🛒 3-Tier Account Storefront
- **Tier 1 (Budget Drops) & Tier 2 (Verified Quality):** Integrates live supplier inventory (`/v1/catalog/live` + `/v1/catalog`) with pre-checkout batch health checks (`/v1/catalog/health`), dead-lot filtering, price-change guards, and 30s cooldown recovery.
- **Tier 3 (Manual Vault):** Local SQLite stock managed directly from Telegram with built-in **Phone + OTP + 2FA interactive Telethon login** (`services/tg_sessions.py`).
- **Smart Browsing & Filters:** Search by country name, ISO code, or dial code; sort by A–Z or price; filter by spam status, Telegram Premium, origin, linked email, or keywords.
- **Bulk Purchasing:** Order up to 15 accounts in a single workflow with per-lot atomic wallet debit and automatic instant refunds on failure.

### 🔐 Instant Delivery & Automated OTP Retrieval
- **Auto `.session` Delivery:** Sends the validated Telethon `StringSession` file immediately after order completion.
- **Built-in 5–8 Digit OTP Reader:** Fetches login codes directly from Telegram service chat `777000` using rotated Telegram API `id:hash` pools (`services/tg_sessions.py`), with automatic supplier `/otp` fallback and pending credential recovery (`ensure_order_credentials`).

### 💳 Multi-Gateway Wallet & Live FX Pricing
- **Multi-Currency (INR `₹` / USD `$`):** 24/7 live exchange-rate syncing (`services/fx.py`) with per-user currency switching and dynamic `%` + flat `₹` markups.
- **Flexible Deposits:**
  - **UPI QR Payments:** Dynamic QR image generation (`qrcode` + `Pillow`) with UTR submission & optional direct supplier API auto-pay toggle.
  - **Crypto & Binance Pay:** USDT (TRC20 / BEP20 / CCPayment) and Binance Pay workflows.
- **Referral System & Audit Logs:** Configurable per-invite rewards, full transaction ledger, and real-time formatted sales notifications to a dedicated Logs channel.

### 🎨 Premium UI & Access Controls
- **Modern Telegram Bot UI:** Custom animated `<tg-emoji>` pack mapping (`services/premium_emojis.py`) + colored Bot API inline buttons (`primary`, `success`, `danger`).
- **Onboarding Gate:** Math CAPTCHA (`handlers/onboarding.py`), multi-channel Force-Subscribe verification, and Terms acceptance.
- **Admin Control Center (`/admin`):** Manage multi-owner / multi-admin roles, pricing markups, payment credentials, wallet approvals, user balances, broadcasts, maintenance mode, and supplier top-ups straight from Telegram.

---

## 📁 Project Structure

```text
BlazeAccStore/
├── bot.py                     # Application entrypoint, startup warmup & polling
├── config.py                  # Environment variables & default store configuration
├── db.py                      # Async SQLite schema, migrations & balance ledger
├── ui.py                      # Reusable card headers, colored buttons & emoji helpers
├── requirements.txt           # Python dependencies
├── .env.example               # Environment configuration template
├── handlers/
│   ├── onboarding.py          # /start flow, Math CAPTCHA & Force-Sub verification
│   ├── menu.py                # Main hub, Account Info, Orders viewer & Referrals
│   ├── browse_tg.py           # Tier catalog, filters, checkout, bulk buy & OTP flow
│   ├── browse_wa.py           # WhatsApp account browsing hooks
│   ├── wallet.py              # INR/USD deposits, UPI QR, Crypto & UTR verification
│   ├── admin.py               # Admin panel, approvals, manual vault & settings
│   └── state.py               # Per-user FSM state & browse preference storage
└── services/
    ├── cheap_api.py           # Async HTTP client, TTL cache, live stock & orders
    ├── tg_sessions.py         # Telethon interactive login & 777000 OTP extractor
    ├── fx.py                  # Live USD <-> INR rate sync & money formatting
    ├── payments.py            # UPI QR generator & CCPayment helpers
    ├── countries.py           # Country metadata, flags & dial-code search
    ├── premium_emojis.py      # Custom Telegram emoji ID registry
    ├── logs.py                # Sales & audit channel dispatcher
    ├── fivesim.py             # 5sim integration helpers
    └── lzt.py                 # Legacy LZT API helpers
```

---

## 🚀 Quick Start

### 1. Clone the Repository
```bash
git clone https://github.com/blazenxt/BlazeAccStore.git
cd BlazeAccStore
```

### 2. Configure Environment
```bash
cp .env.example .env
```
Edit `.env` with your credentials:

| Variable | Description |
| --- | --- |
| `BOT_TOKEN` | Telegram bot token from `@BotFather` |
| `OWNER_ID` | Primary Telegram numeric user ID for owner access |
| `OWNER_IDS` | Comma-separated list of owner user IDs |
| `CHEAP_API_BASE` | Supplier API base URL (default: `https://cheap-api.godhosting.online/v1`) |
| `CHEAP_API_KEY` | Supplier API Bearer / X-API-Key token |
| `TG_API_CREDENTIALS` | Comma-separated `api_id:api_hash` pairs from `my.telegram.org` |
| `DB_PATH` | SQLite database path (default: `data/store.db`) |
| `STORE_NAME` | Store display title |
| `SUPPORT_USERNAME` | Support handle (without `@`) |
| `LOGS_CHAT_ID` | Telegram channel/group ID for sale logs |

### 3. Install Dependencies & Run
```bash
python -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
python bot.py
```

### 4. Production Deployment (PM2)
```bash
pm2 start venv/bin/python --name blaze-store-bot -- bot.py
pm2 save
```

---

## 🛡️ Security Notes
- Never commit `.env`, `data/*.db`, or `*.session` files — all sensitive paths are already excluded via `.gitignore`.
- Dynamic store credentials (API keys, UPI IDs, crypto addresses) configured through `/admin` are stored inside the local SQLite database (`data/store.db`).

---

## 📄 License

Distributed under the **MIT License**. See [LICENSE](LICENSE) for full details.
