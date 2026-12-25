# BlazeAccStore (`BLAZE` Telegram Account Store Bot)

Telegram store bot built with `aiogram` v3 + `aiosqlite` + `httpx`, supporting:
- **Server 1 (Cheap Accounts)** & **Server 2 (Good Quality)** via Cheap API (`/v1/catalog`, `/v1/orders`, OTP & `.session` delivery)
- **Server 3 (Manually Added)** local SQLite stock
- Onboarding gate: Math Captcha, Force-Sub channels, Terms of Service
- Wallet deposits (UPI QR, Crypto, Binance Pay) & Admin Panel (`/admin`)
- Inline custom emojis (`<tg-emoji>`) & colored inline buttons

## Setup

1. Copy `.env.example` to `.env` and fill in `BOT_TOKEN`, `OWNER_ID`, and `CHEAP_API_KEY`.
2. Install dependencies:
   ```bash
   python -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```
3. Run the bot:
   ```bash
   python bot.py
   ```
