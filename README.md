<div align="center">

# ⚡ BlazeAccStore

### Enterprise-Grade Telegram Account Marketplace Bot

[![Fork Repo](https://img.shields.io/badge/Fork%20Repository-181717?style=for-the-badge&logo=github&logoColor=white)](https://github.com/blazenxt/BlazeAccStore/fork)
[![Star on GitHub](https://img.shields.io/github/stars/blazenxt/BlazeAccStore?style=for-the-badge&logo=github&color=F59E0B)](https://github.com/blazenxt/BlazeAccStore/stargazers)
[![Release v1.0.0](https://img.shields.io/github/v/release/blazenxt/BlazeAccStore?style=for-the-badge&color=22C55E)](https://github.com/blazenxt/BlazeAccStore/releases/latest)
[![GHCR Image](https://img.shields.io/badge/GHCR-blazeaccstore%3Alatest-2496ED?style=for-the-badge&logo=docker&logoColor=white)](https://github.com/blazenxt/BlazeAccStore/pkgs/container/blazeaccstore)
[![Docs & Site](https://img.shields.io/badge/Docs-GitHub%20Pages-0EA5E9?style=for-the-badge&logo=githubpages&logoColor=white)](https://blazenxt.github.io/BlazeAccStore/)
[![Live Bot](https://img.shields.io/badge/Live%20Demo-%40BLAZE__CHEAP__TG__BOT-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white)](https://t.me/BLAZE_CHEAP_TG_BOT)

<br/>

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![aiogram](https://img.shields.io/badge/aiogram-3.30%2B-2CA5E0?style=flat-square&logo=telegram&logoColor=white)](https://docs.aiogram.dev/)
[![Telethon](https://img.shields.io/badge/Telethon-1.37%2B-0088CC?style=flat-square&logo=telegram&logoColor=white)](https://docs.telethon.dev/)
[![aiosqlite](https://img.shields.io/badge/aiosqlite-Async%20SQLite-003B57?style=flat-square&logo=sqlite&logoColor=white)](https://sqlite.org/)
[![httpx](https://img.shields.io/badge/httpx-HTTP%2F2%20Async-5A67D8?style=flat-square)](https://www.python-httpx.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-10B981?style=flat-square)](LICENSE)

<p align="center">
  <b>Automated Telegram Account Storefront</b> powered by <code>aiogram</code> v3, <code>Telethon</code>, and <code>aiosqlite</code> — featuring real-time upstream inventory, pre-checkout health validation, instant <code>StringSession</code> &amp; 5–8 digit OTP delivery, dual INR/USD live FX pricing, UPI QR / Crypto deposits, and a full Telegram <code>/admin</code> control center.
</p>

[Features](#-core-features) • [Architecture](#-architecture-overview) • [Project Structure](#-project-structure) • [Quick Start](#-quick-start) • [Configuration](#-environment-variables) • [Deployment](#-production-deployment)

</div>

---

## 🔥 Core Features

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>🛒 3-Tier Inventory Storefront</h3>
      <ul>
        <li><b>Tier 1 (Budget Drops) &amp; Tier 2 (Verified):</b> Real-time supplier sync (<code>/v1/catalog/live</code> + <code>/v1/catalog</code>) with batch pre-filtering and dead-lot blocklisting.</li>
        <li><b>Tier 3 (Manual Vault):</b> Built-in SQLite inventory added via interactive Telegram Phone + OTP + 2FA login (<code>services/tg_sessions.py</code>).</li>
        <li><b>Smart Search &amp; Filters:</b> Search by country name, ISO code, or dial code; filter by spam state, Telegram Premium, origin, email link, or keyword.</li>
        <li><b>Bulk Purchasing:</b> Order up to 15 accounts in one transaction with atomic debit and instant auto-refunds on failed lots.</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>🔐 Instant Delivery &amp; OTP Engine</h3>
      <ul>
        <li><b>Zero-Wait Session Delivery:</b> Validates and delivers <code>StringSession</code> (<code>.session.txt</code>) files automatically on checkout.</li>
        <li><b>5–8 Digit OTP Extractor:</b> Reads login codes directly from Telegram service chat <code>777000</code> using rotated <code>api_id:api_hash</code> pools, with supplier <code>/otp</code> fallback.</li>
        <li><b>Credential Self-Healing:</b> <code>ensure_order_credentials()</code> recovers pending phone numbers, 2FA passwords, and valid sessions in the background.</li>
        <li><b>Checkout Resilience:</b> Pre-checkout health check, idempotency timeout lookup, and automatic 30s supplier cooldown handling.</li>
      </ul>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>💳 Dual-Currency &amp; Payments</h3>
      <ul>
        <li><b>Live INR (₹) / USD ($) FX Sync:</b> Auto-updated exchange rates (<code>services/fx.py</code>) with per-user currency selection and percentage + flat markups.</li>
        <li><b>Dynamic UPI QR:</b> Instant QR code generation (<code>qrcode</code> + <code>Pillow</code>), UTR verification, and optional direct supplier API auto-pay toggle.</li>
        <li><b>Crypto &amp; Binance Pay:</b> USDT (TRC20 / BEP20 / CCPayment) and Binance Pay support with admin review controls.</li>
        <li><b>Referral &amp; Sales Logs:</b> Per-invite rewards, full transaction ledger, and formatted real-time sale logs.</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>🎨 Modern UI &amp; Security Gate</h3>
      <ul>
        <li><b>Premium Telegram Styling:</b> Custom animated <code>&lt;tg-emoji&gt;</code> pack support (<code>services/premium_emojis.py</code>) + colored Bot API inline buttons (<code>primary</code>, <code>success</code>, <code>danger</code>).</li>
        <li><b>Onboarding Verification:</b> Math CAPTCHA gate (<code>handlers/onboarding.py</code>), multi-channel Force-Subscribe verification, and Terms acceptance.</li>
        <li><b>Multi-Owner Admin Panel:</b> Manage admins/owners, markups, payment credentials, broadcasts, maintenance mode, user balances, and supplier top-ups from <code>/admin</code>.</li>
      </ul>
    </td>
  </tr>
</table>

---

## ⚙️ Architecture Overview

```mermaid
flowchart LR
    U[Telegram User] --> G[Onboarding Gate<br/>CAPTCHA + Force-Sub]
    G --> B[Storefront & Wallet<br/>aiogram v3 + ui.py]
    B --> L[Live Catalog Engine<br/>/catalog/live + /catalog/health]
    B --> W[Wallet & FX<br/>UPI QR / Crypto / INR-USD]
    B --> O[Order Checkout<br/>Atomic DB + Idempotency]
    O --> S[Session & OTP Engine<br/>Telethon 777000 + Supplier /otp]
    O --> DB[(SQLite<br/>aiosqlite)]
```

---

## 📁 Project Structure

```text
BlazeAccStore/
├── bot.py                     # Entrypoint, startup cache warmup & aiogram polling
├── config.py                  # Env loader & default storefront settings
├── db.py                      # Async SQLite schema, migrations & atomic balance ledger
├── ui.py                      # Card templates, colored inline buttons & emoji helpers
├── requirements.txt           # Python package dependencies
├── .env.example               # Template environment configuration
├── LICENSE                    # MIT License
├── handlers/
│   ├── onboarding.py          # /start onboarding, Math CAPTCHA & Force-Sub verification
│   ├── menu.py                # Main menu, Account Info, Orders viewer & Referrals
│   ├── browse_tg.py           # Catalog tiers, filters, single/bulk buy & OTP handler
│   ├── browse_wa.py           # WhatsApp account browsing hooks
│   ├── wallet.py              # INR/USD deposits, UPI QR, Crypto & UTR verification
│   ├── admin.py               # Admin panel, approvals, manual vault & live settings
│   └── state.py               # Per-user FSM state & browse preferences
└── services/
    ├── cheap_api.py           # Async HTTP client, TTL cache, live stock & order recovery
    ├── tg_sessions.py         # Telethon interactive login & 5-8 digit 777000 OTP parser
    ├── fx.py                  # Live USD <-> INR rate sync & money formatting
    ├── payments.py            # Dynamic UPI QR generator & CCPayment helpers
    ├── countries.py           # Country metadata, flags & dial-code search
    ├── premium_emojis.py      # Custom Telegram emoji ID mappings
    ├── logs.py                # Sales & audit log channel dispatcher
    ├── fivesim.py             # 5sim integration helpers
    └── lzt.py                 # Legacy LZT API helpers
```

---

## 🚀 Quick Start

### 1. Fork & Clone
Click the **[Fork](https://github.com/blazenxt/BlazeAccStore/fork)** button at the top of this page, then clone your fork:

```bash
git clone https://github.com/blazenxt/BlazeAccStore.git
cd BlazeAccStore
```

### 2. Configure Environment
```bash
cp .env.example .env
```
Open `.env` and fill in your Telegram Bot Token, Owner ID, Supplier API Key, and Telegram `api_id:api_hash` pool.

### 3. Install & Run
```bash
python -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
python bot.py
```

---

## 🔧 Environment Variables

| Variable | Required | Description |
| :--- | :---: | :--- |
| `BOT_TOKEN` | ✅ | Telegram Bot API token from `@BotFather` |
| `OWNER_ID` | ✅ | Primary numeric Telegram user ID with full owner access |
| `OWNER_IDS` | ❌ | Comma-separated additional owner user IDs |
| `CHEAP_API_BASE` | ✅ | Supplier API base URL (default: `https://cheap-api.godhosting.online/v1`) |
| `CHEAP_API_KEY` | ✅ | Supplier API Bearer / X-API-Key token |
| `TG_API_CREDENTIALS` | ✅ | Comma-separated `api_id:api_hash` pairs for Telethon OTP & login |
| `DB_PATH` | ❌ | SQLite database file path (default: `data/store.db`) |
| `STORE_NAME` | ❌ | Storefront header name |
| `SUPPORT_USERNAME` | ❌ | Telegram support handle (without `@`) |
| `LOGS_CHAT_ID` | ❌ | Channel/Group ID for purchase & deposit logs |

---

## 🐳 Docker / GHCR Deployment

Pre-built container images are published on **GitHub Container Registry (GHCR)**:

```bash
docker pull ghcr.io/blazenxt/blazeaccstore:latest
```

### Run with Docker
```bash
cp .env.example .env
# Edit .env with your credentials
mkdir -p data

docker run -d \
  --name blaze-store-bot \
  --restart unless-stopped \
  --env-file .env \
  -v $(pwd)/data:/app/data \
  ghcr.io/blazenxt/blazeaccstore:latest
```

### Run with Docker Compose
```bash
docker compose up -d
```

---

## 🖥️ Production Deployment (VPS + PM2)

```bash
# Start as a managed background daemon
pm2 start venv/bin/python --name blaze-store-bot -- bot.py

# Persist across reboots & monitor logs
pm2 save
pm2 logs blaze-store-bot
```

---

## 🛡️ Security Checklist

- Keep `.env`, `data/*.db`, and `*.session` files out of version control (enforced by `.gitignore`).
- Configure sensitive payment credentials (`UPI_ID`, `CRYPTO_WALLET_ADDRESS`, `CCPAYMENT_*`, `BINANCE_PAY_ID`) via `.env` or the `/admin` panel in SQLite rather than editing tracked source files.

---

## 🤝 Contributing & Support

Contributions, issues, and feature requests are welcome!

<div align="center">

[![Fork Now](https://img.shields.io/badge/Fork%20BlazeAccStore-181717?style=for-the-badge&logo=github&logoColor=white)](https://github.com/blazenxt/BlazeAccStore/fork)
[![Report Issue](https://img.shields.io/badge/Report%20Bug-EF4444?style=for-the-badge&logo=github&logoColor=white)](https://github.com/blazenxt/BlazeAccStore/issues)

</div>

---

## 📄 License

This project is licensed under the **MIT License** — see the [LICENSE](LICENSE) file for details.
