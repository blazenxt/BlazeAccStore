<div align="center">

<img src="web/sgx-logo.svg" alt="SGXCODEX Logo" width="88" height="88" />

# <img src="docs/icons/bolt.svg" alt="" width="28" height="28" align="absmiddle" /> BlazeAccStore · SGXCODEX Storefront

### Telegram Account Marketplace Bot, Live OTP Engine & Mini App Store (`v2.0.0`)

[![Fork Repo](https://img.shields.io/badge/Fork%20Repository-181717?style=for-the-badge&logo=github&logoColor=white)](https://github.com/blazenxt/BlazeAccStore/fork)
[![Star on GitHub](https://img.shields.io/github/stars/blazenxt/BlazeAccStore?style=for-the-badge&logo=github&color=F59E0B)](https://github.com/blazenxt/BlazeAccStore/stargazers)
[![Release v2.0.0](https://img.shields.io/github/v/release/blazenxt/BlazeAccStore?style=for-the-badge&color=E11D2E)](https://github.com/blazenxt/BlazeAccStore/releases/latest)
[![GHCR Image](https://img.shields.io/badge/GHCR-blazeaccstore%3A2.0.0-2496ED?style=for-the-badge&logo=docker&logoColor=white)](https://github.com/blazenxt/BlazeAccStore/pkgs/container/blazeaccstore)
[![Docs & Site](https://img.shields.io/badge/Docs-GitHub%20Pages-0EA5E9?style=for-the-badge&logo=githubpages&logoColor=white)](https://blazenxt.github.io/BlazeAccStore/)
[![Live Bot](https://img.shields.io/badge/Live%20Demo-%40BLAZE__CHEAP__TG__BOT-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white)](https://t.me/BLAZE_CHEAP_TG_BOT)

<br/>

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![aiogram](https://img.shields.io/badge/aiogram-3.30%2B-2CA5E0?style=flat-square&logo=telegram&logoColor=white)](https://docs.aiogram.dev/)
[![aiohttp](https://img.shields.io/badge/aiohttp-Web%20Mini%20App-2C5BB4?style=flat-square&logo=python&logoColor=white)](https://docs.aiohttp.org/)
[![Telethon](https://img.shields.io/badge/Telethon-1.37%2B-0088CC?style=flat-square&logo=telegram&logoColor=white)](https://docs.telethon.dev/)
[![aiosqlite](https://img.shields.io/badge/aiosqlite-Async%20SQLite-003B57?style=flat-square&logo=sqlite&logoColor=white)](https://aiosqlite.omnilib.dev/)
[![Docker Multi-Arch](https://img.shields.io/badge/Docker-amd64%20%7C%20arm64-2496ED?style=flat-square&logo=docker&logoColor=white)](https://github.com/blazenxt/BlazeAccStore/pkgs/container/blazeaccstore)
[![License: MIT](https://img.shields.io/badge/License-MIT-22C55E?style=flat-square)](LICENSE)

</div>

---

**BlazeAccStore (SGXCODEX Acc Store)** is a full-stack Telegram storefront and **Telegram Mini App** powered by `aiogram v3`, `aiohttp`, `Telethon`, and `aiosqlite`. It combines **Live App OTP Allocation** (with 30-minute traffic velocity telemetry, swaps, auto-refunds, and dual-group live hit feeds), a **3-Tier Telegram Session Marketplace** with automated `777000` OTP extraction, **USD-default / INR live FX wallet billing**, and a sleek glassmorphic **Mini App Web Store** featuring query-parameter MPA routing (`?p=...`).

---

## <img src="docs/icons/miniapp.svg" alt="" width="22" height="22" align="absmiddle" /> Key Features

<table>
  <tr>
    <td width="50%" valign="top">
      <h3><img src="docs/icons/miniapp.svg" alt="" width="18" height="18" align="absmiddle" /> Telegram Mini App Web Store</h3>
      <ul>
        <li><b>Custom SGXCODEX Brand Crest:</b> Crimson shield-bolt vector identity (<code>web/sgx-logo.svg</code>), animated splash, glowing action emblem, and liquid-glass sliding red-lens bottom bar.</li>
        <li><b>Query-Parameter MPA Routing (<code>?p=</code>):</b> Direct URL routes (<code>?p=home</code>, <code>?p=otp&amp;svc=wa</code>, <code>?p=tg&amp;tier=cheap&amp;cc=BD</code>, <code>?p=live</code>, <code>?p=wallet</code>, <code>?p=profile&amp;orders=ok|ref</code>) with <code>popstate</code> history &amp; native Telegram <code>BackButton</code>.</li>
        <li><b>34 Full-Bleed Brand Icons &amp; SVG Flags:</b> Edge-to-edge vector service icons + RAM-cached crisp rectangular SVG country flags (<code>/flag/{iso}.svg</code>).</li>
        <li><b>HMAC-Verified Security:</b> Server-side Telegram WebApp <code>initData</code> validation, Force-Sub enforcement, Dark/Light/System themes, and live 30-minute telemetry charts.</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3><img src="docs/icons/bolt.svg" alt="" width="18" height="18" align="absmiddle" /> Live OTP Traffic Engine (VoltX)</h3>
      <ul>
        <li><b>Real-Time Route Scoring:</b> Continuous 5m/15m/30m hit-velocity ranking (<code>services/voltx.py</code>) across WhatsApp, Facebook, TikTok, IMO, Twilio, Authy, InfoSMS, and more.</li>
        <li><b>Free Swaps &amp; Auto-Refunds:</b> Tear-stub active OTP tickets (<code>.nk</code>) with up to 15 swaps per order and 30-minute timeout protection.</li>
        <li><b>Dual-Group Live Traffic Feed:</b> Broadcasts masked <code>#LiveOTP</code> hit notifications and purchase/refund audits to multiple groups with direct deep-links.</li>
        <li><b>Flexible Pricing:</b> Set global OTP rates or per-app overrides (including <code>FREE / $0.00</code> promos) live from <code>/admin</code>.</li>
      </ul>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3><img src="docs/icons/tg.svg" alt="" width="18" height="18" align="absmiddle" /> 3-Tier TG Sessions &amp; Order Vault</h3>
      <ul>
        <li><b>Tier 1 · Budget &amp; Tier 2 · Verified:</b> Synced via <code>/catalog/live</code> + batch <code>/catalog/health</code> to purge dead lots before checkout.</li>
        <li><b>Tier 3 · Local Vault:</b> Admin-stocked Phone + OTP / <code>StringSession</code> inventory with instant specs inspection (active devices, 2FA, email status).</li>
        <li><b>Dual-Section Order Vault:</b> Cleanly separates <code>Success</code> and <code>Refunded (Masked)</code> orders with automatic phone/secret redaction on refunds.</li>
        <li><b>777000 OTP Extraction:</b> Built-in Telethon OTP parser with credential rotation and supplier recovery fallback.</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3><img src="docs/icons/wallet.svg" alt="" width="18" height="18" align="absmiddle" /> USD-Default FX, Payments &amp; Policies</h3>
      <ul>
        <li><b>USD ($) Default + Live INR (₹) FX:</b> Auto-synced exchange rates (<code>services/fx.py</code>) with instant user currency switching across bot, Mini App, and traffic groups.</li>
        <li><b>Dynamic UPI QR &amp; Crypto:</b> Instant QR generation (<code>qrcode</code> + <code>Pillow</code>), UTR verification, USDT (TRC20/BEP20/CCPayment), and Binance Pay.</li>
        <li><b>Built-in Policies &amp; Gateways:</b> Terms of Service, Privacy Policy, and Refund Policy commands (<code>/terms</code>, <code>/privacy</code>, <code>/refund</code>) + Math CAPTCHA &amp; multi-channel Force-Sub.</li>
      </ul>
    </td>
  </tr>
</table>

---

## <img src="docs/icons/arch.svg" alt="" width="22" height="22" align="absmiddle" /> Architecture Overview

```mermaid
flowchart LR
    U[Telegram User] --> G[Onboarding Gate<br/>CAPTCHA + Force-Sub]
    G --> B[Bot Storefront<br/>aiogram v3 + ui.py]
    G --> W[Mini App Web Store<br/>aiohttp + ?p= MPA UI]
    B & W --> V[Live OTP Engine<br/>VoltX Traffic + Swaps]
    B & W --> T[TG Account Engine<br/>Cheap API + Telethon 777000]
    B & W --> P[Wallet & Live FX<br/>USD / INR + UPI QR / USDT]
    V --> L[Dual-Group Traffic<br/>Live Hits + Audit Logs]
    V & T & P --> DB[(SQLite<br/>aiosqlite)]
```

---

## <img src="docs/icons/routes.svg" alt="" width="22" height="22" align="absmiddle" /> Mini App Query Routes (`?p=...`)

| URL Query | View / Action |
| :--- | :--- |
| `/?p=home` | Home dashboard, `.hero2` showcase, TODAY strip & active `.nk` OTP tickets |
| `/?p=otp` · `/?p=otp&view=all&svc=wa` | My Ranges catalog, all live apps & auto-opened service regions sheet |
| `/?p=tg` · `/?p=tg&tier=cheap&cc=BD` | TG Sessions storefront (Tier 1/2/3) & direct country offers |
| `/?p=live` | Live 30m `.fxh` telemetry chart & masked hit cards stream |
| `/?p=wallet` · `/?p=wallet&method=upi` | Balance, FX sync, payment stickers (`upi` / `crypto` / `binance`) & ledger |
| `/?p=profile` · `/?p=profile&orders=ref` | Profile card, Refer & Earn, Policies & `Success` / `Refunded (Masked)` vault |

---

## <img src="docs/icons/folder.svg" alt="" width="22" height="22" align="absmiddle" /> Project Structure

```text
BlazeAccStore/
├── bot.py                     # Entrypoint, startup warmup, MenuButtonWebApp & polling
├── config.py                  # Env loader & default storefront/web settings
├── db.py                      # Async SQLite schema, migrations & atomic balance ledger
├── ui.py                      # Card templates, colored inline buttons & custom emoji helpers
├── webapp.py                  # aiohttp Mini App API, HMAC auth & SVG flag/logo endpoints
├── web/
│   ├── index.html             # Glassmorphic Mini App frontend & ?p= MPA router
│   └── sgx-logo.svg           # Custom SGXCODEX crimson shield-bolt brand logo
├── docs/                      # GitHub Pages showcase & custom vector SVG icon pack
├── Dockerfile                 # Multi-arch Python 3.12 container image (exposes 8792)
├── .github/workflows/
│   ├── ghcr.yml               # Multi-arch GHCR Docker build & publish workflow
│   └── pages.yml              # GitHub Pages deployment workflow
├── handlers/
│   ├── onboarding.py          # /start onboarding, Math CAPTCHA & Force-Sub verification
│   ├── menu.py                # Main menu, Web Store launch, Account Info, Orders & Referrals
│   ├── browse_otp.py          # Live OTP catalog, auto-swap worker, releases & traffic feed
│   ├── browse_tg.py           # TG tiers, filters, single/bulk buy & 777000 OTP handler
│   ├── browse_wa.py           # WhatsApp catalog hooks
│   ├── wallet.py              # USD/INR deposits, UPI QR, Crypto & UTR verification
│   ├── admin.py               # /admin control center, pricing, traffic groups & broadcasts
│   └── state.py               # Per-user FSM state & browse preferences
└── services/
    ├── voltx.py               # VoltX Live OTP client, rolling hit velocity & cooldowns
    ├── cheap_api.py           # Async TG supplier client, TTL cache & order recovery
    ├── tg_sessions.py         # Telethon interactive login & 5-8 digit 777000 OTP parser
    ├── fx.py                  # Live USD <-> INR rate sync & formatting (USD default)
    ├── payments.py            # Dynamic UPI QR generator & CCPayment helpers
    ├── policies.py            # Structured ToS, Privacy & Refund policy content
    ├── countries.py           # Country ISO metadata, SVG/emoji flags & dial codes
    ├── premium_emojis.py      # Custom Telegram emoji ID mappings
    └── logs.py                # Multi-group live traffic, sale & refund audit dispatcher
```

---

## <img src="docs/icons/rocket.svg" alt="" width="22" height="22" align="absmiddle" /> Quick Start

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
Open `.env` and fill in your Telegram Bot Token, Owner ID, Supplier / VoltX API keys, Telegram `api_id:api_hash` pool, and HTTPS `WEBAPP_URL`.

### 3. Install & Run
```bash
python -m venv venv
source venv/bin/activate   # Windows: venv\Scriptsctivate
pip install -r requirements.txt
python bot.py
```

---

## <img src="docs/icons/sliders.svg" alt="" width="22" height="22" align="absmiddle" /> Environment Variables

| Variable | Required | Description |
| :--- | :---: | :--- |
| `BOT_TOKEN` | <img src="docs/icons/check.svg" alt="" width="16" height="16" align="absmiddle" /> | Telegram Bot API token from `@BotFather` |
| `OWNER_ID` | <img src="docs/icons/check.svg" alt="" width="16" height="16" align="absmiddle" /> | Primary numeric Telegram user ID with full owner access |
| `OWNER_IDS` | <img src="docs/icons/dash.svg" alt="" width="16" height="16" align="absmiddle" /> | Comma-separated additional owner user IDs |
| `CHEAP_API_BASE` | <img src="docs/icons/check.svg" alt="" width="16" height="16" align="absmiddle" /> | TG Supplier API base URL (`https://cheap-api.godhosting.online/v1`) |
| `CHEAP_API_KEY` | <img src="docs/icons/check.svg" alt="" width="16" height="16" align="absmiddle" /> | TG Supplier API Bearer / X-API-Key token |
| `VOLTX_API_KEY` | <img src="docs/icons/dash.svg" alt="" width="16" height="16" align="absmiddle" /> | VoltX Live OTP API key (also editable in `/admin`) |
| `VOLTX_APP_PRICES` | <img src="docs/icons/dash.svg" alt="" width="16" height="16" align="absmiddle" /> | Per-app OTP overrides e.g. `wa:0,fb:0,tt:0` (`0` = FREE) |
| `TG_API_CREDENTIALS` | <img src="docs/icons/check.svg" alt="" width="16" height="16" align="absmiddle" /> | Comma-separated `api_id:api_hash` pairs for Telethon OTP & login |
| `WEBAPP_PORT` | <img src="docs/icons/dash.svg" alt="" width="16" height="16" align="absmiddle" /> | Local port for Mini App `aiohttp` server (default: `8792`) |
| `WEBAPP_URL` | <img src="docs/icons/dash.svg" alt="" width="16" height="16" align="absmiddle" /> | Public HTTPS URL (e.g. Cloudflare Tunnel / reverse proxy) for Web Store button |
| `LOGS_CHAT_ID` | <img src="docs/icons/dash.svg" alt="" width="16" height="16" align="absmiddle" /> | Channel/Group ID for purchase, refund & deposit audit logs |
| `TRAFFIC_LOGS_CHAT_ID` | <img src="docs/icons/dash.svg" alt="" width="16" height="16" align="absmiddle" /> | Comma-separated group IDs for live masked `#LiveOTP` traffic feed |
| `DB_PATH` | <img src="docs/icons/dash.svg" alt="" width="16" height="16" align="absmiddle" /> | SQLite database file path (default: `data/store.db`) |

---

## <img src="docs/icons/docker.svg" alt="" width="22" height="22" align="absmiddle" /> Docker / GHCR Deployment

Pre-built multi-arch container images (`linux/amd64`, `linux/arm64`) are published on **GitHub Container Registry (GHCR)**:

```bash
docker pull ghcr.io/blazenxt/blazeaccstore:latest
# Or pinned release:
docker pull ghcr.io/blazenxt/blazeaccstore:2.0.0
```

### Run with Docker
```bash
cp .env.example .env
mkdir -p data

docker run -d   --name blaze-store-bot   --restart unless-stopped   --env-file .env   -p 8792:8792   -v $(pwd)/data:/app/data   ghcr.io/blazenxt/blazeaccstore:latest
```

### Run with Docker Compose
```bash
docker compose up -d
```

---

## <img src="docs/icons/server.svg" alt="" width="22" height="22" align="absmiddle" /> Production Deployment (VPS + PM2 + Tunnel)

```bash
pm2 start venv/bin/python --name blaze-store-bot -- bot.py
pm2 save
pm2 logs blaze-store-bot
```

---

## <img src="docs/icons/lock.svg" alt="" width="22" height="22" align="absmiddle" /> Security &amp; Store Policies

Full security controls &amp; storefront policies are published in **[SECURITY.md](SECURITY.md)** and on the **[Live Docs Site](https://blazenxt.github.io/BlazeAccStore/#policies)**:

- **Terms of Service:** Automated digital Telegram sessions and virtual OTP numbers for legitimate use only. Single-session delivery (secure the account &amp; update 2FA after login). Wallet deposits are non-withdrawable store credits with live USD/INR auto-sync.
- **Privacy Policy:** Only Telegram UID, public `@username`, currency preference, wallet ledger, and order records are stored. Cancelled/expired/refunded numbers are masked automatically (e.g. `+223•••178`).
- **Refund Policy:** OTP numbers cancelled before SMS or expired after 30 mins auto-refund 100% (or no deduction on FREE OTPs). Delivered OTP codes or account credentials are final sale. Budget TG accounts under `$0.15` (`~₹14`) carry no warranty/replacement.
- **Synced Onboarding Gates:** Human Verification (`captcha_ok`) + Force-Join (`fsub_channels`) are synchronized in real time across both the Telegram Bot and the Web Mini App.

---

## <img src="docs/icons/handshake.svg" alt="" width="22" height="22" align="absmiddle" /> Contributing & Support

<div align="center">

[![Fork Now](https://img.shields.io/badge/Fork%20BlazeAccStore-181717?style=for-the-badge&logo=github&logoColor=white)](https://github.com/blazenxt/BlazeAccStore/fork)
[![Report Issue](https://img.shields.io/badge/Report%20Bug-EF4444?style=for-the-badge&logo=github&logoColor=white)](https://github.com/blazenxt/BlazeAccStore/issues)

</div>

---

## <img src="docs/icons/license.svg" alt="" width="22" height="22" align="absmiddle" /> License

© 2026 **[The Blaze](https://blazenxt.github.io/)** · **BlazeAccStore · SGXCODEX** — Licensed under the **MIT License** — see the [LICENSE](LICENSE) file for details.

---

## <img src="docs/icons/shield.svg" alt="" width="22" height="22" align="absmiddle" /> FAQ &amp; Search Highlights

<details>
<summary><b>What is BlazeAccStore (SGXCODEX) and what does it include?</b></summary>
<p>BlazeAccStore is an open-source <b>Telegram Account Store Bot</b>, <b>Live OTP Virtual Number Bot</b>, and <b>Telegram Mini App Web Store</b> written in async Python (<code>aiogram v3</code>, <code>aiohttp</code>, <code>Telethon</code>, <code>aiosqlite</code>).</p>
</details>

<details>
<summary><b>How does the Telegram Mini App Web Store work?</b></summary>
<p>Served directly by <code>webapp.py</code> on port <code>8792</code> over HTTPS tunnel/proxy with HMAC-verified <code>initData</code>, <code>?p=</code> query-parameter MPA routing (<code>?p=home</code>, <code>?p=otp</code>, <code>?p=tg</code>, <code>?p=live</code>, <code>?p=wallet</code>, <code>?p=profile</code>), 34 full-bleed vector app icons, and cached SVG country flags.</p>
</details>

<details>
<summary><b>How does 777000 OTP &amp; Live SMS delivery work?</b></summary>
<p>Purchased Telegram sessions retrieve 5–8 digit login codes from service chat <code>777000</code> via rotated Telethon credentials. Live OTP routes (WhatsApp, Facebook, TikTok, IMO, Twilio, Authy, etc.) provide 30-minute auto-refund protection and up to 15 swaps.</p>
</details>

**Topics:** `telegram-account-store-bot` · `telegram-otp-bot` · `telegram-mini-app` · `telegram-webapp` · `aiogram-v3` · `aiohttp` · `telethon` · `aiosqlite` · `virtual-number-bot` · `sms-verification-bot` · `upi-qr-bot` · `crypto-payment-bot` · `ghcr`
