# Security & Store Policies — SGXCODEX Acc Store

This document outlines the security architecture, verification controls, and storefront policies for **SGXCODEX Acc Store (`BlazeAccStore`)**.

---

## Security Architecture & Verification Controls

- **HMAC-SHA256 Mini App Authentication:** Every request to the Web Store (`webapp.py`) validates `Telegram.WebApp.initData` against `BOT_TOKEN` via `WebAppData` HMAC verification.
- **Synced Human Verification (Bot + Web):** Both the Telegram Bot (`handlers/onboarding.py`) and the Mini App (`POST /api/captcha/verify`) share SQLite `users.captcha_ok` state and `captcha_enabled` toggles so new users must solve the interactive math check before accessing either surface.
- **Real-Time Synced Force-Join:** Both the bot (`ensure_gate`) and every Web App endpoint (`_auth_user`) enforce active `fsub_channels` membership concurrently via Telegram Bot API.
- **Automatic Number & OTP Privacy Masking:** Refunded, cancelled, or expired orders redact sensitive phone numbers (`+223•••178`) and credentials automatically (`services/logs.py`, `ui.py`).

### Supported Versions

| Version | Supported |
| :--- | :--- |
| `v2.0.x` (`main` / `:latest`) | Active Security & Feature Updates |
| `< 2.0.0` | End of Support |

### Reporting a Vulnerability

Please report security issues privately via **Telegram** [@blaze_nxt](https://t.me/blaze_nxt) or **Email** `bipulkumar@bk.run.place` instead of opening a public issue.

---

## Terms of Service

1. Automated digital Telegram sessions and virtual OTP numbers for legitimate use only.
2. Single-session delivery: secure the account & update 2FA after login.
3. Wallet deposits are non-withdrawable store credits (live USD/INR auto-sync).

## Privacy Policy

1. Only Telegram UID, public `@username`, currency preference, wallet ledger, and order records are stored.
2. Cancelled/expired/refunded numbers are masked automatically (e.g. `+223•••178`).

## Refund Policy

1. OTP numbers cancelled before SMS or expired after 30 mins auto-refund 100% (or no deduction on FREE OTPs).
2. Delivered OTP codes or account credentials are final sale.
3. Budget TG accounts under `$0.15` (`~₹14`) carry no warranty/replacement.
