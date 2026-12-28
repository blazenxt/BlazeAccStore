import asyncio

import db
from services import fx
from services.premium_emojis import PACK_ICONS
from ui import DIVIDER, ICONS, btn, card_head, esc, kb, mbold, pe


async def build_policy_view(
    user_id: int,
    tab: str = "tos",
    onboarding_mode: bool = False,
) -> tuple[str, object]:
    """Render Terms of Service, Privacy Policy, or Refund Policy card with tab navigation."""
    clean_tab = tab if tab in ("tos", "priv", "ref") else "tos"
    s, curr = await asyncio.gather(db.get_all_settings(), db.get_user_currency(user_id))
    store_name = s.get("store_name", "SGXCODEX Acc Store")
    support = s.get("support_username", "SGXTGSUPPORT").lstrip("@")
    founder = s.get("founder_username", "Zucms").lstrip("@")
    thr = f"₹14 (~{fx.fmt_money(14.0, 'USD')})" if curr == "USD" else "₹14"

    if clean_tab == "priv":
        header = card_head("lock", "🔒", "PRIVACY POLICY", store_name)
        body = (
            f"1. <b>{mbold('DATA COLLECTED')}</b> — Only your Telegram UID, public @username, display name, currency preference, wallet ledger, and order records are stored.\n"
            f"2. <b>{mbold('NUMBER MASKING')}</b> — Refunded, cancelled, or expired order numbers are automatically masked (e.g. <code>+9170******11</code>) and secrets redacted.\n"
            f"3. <b>{mbold('PAYMENT RECORDS')}</b> — UPI UTRs and Crypto/Binance reference IDs are logged solely for deposit verification &amp; anti-fraud audits.\n"
            f"4. <b>{mbold('API FULFILMENT')}</b> — Upstream fulfilment passes only service/country parameters — never your Telegram identity.\n"
            f"5. <b>{mbold('DATA REQUESTS')}</b> — Contact Helpdesk or Founder @{esc(founder)} for account deletion or data inquiries."
        )
    elif clean_tab == "ref":
        header = card_head("refresh", "↩️", "REFUND POLICY", store_name)
        body = (
            f"1. <b>{mbold('OTP AUTO-REFUND')}</b> — Virtual OTP numbers cancelled before SMS arrival or timed out after 15 mins are <b>100% auto-refunded</b> to your bot wallet.\n"
            f"2. <b>{mbold('FAILED CHECKOUT')}</b> — If an account lot becomes unavailable before delivery, <b>100% of the charge</b> returns instantly to your wallet.\n"
            f"3. <b>{mbold('FINAL SALE')}</b> — Once an OTP code is received or account credentials/session are delivered, sales are <b>final</b> (no cash/UPI refund).\n"
            f"4. <b>{mbold('BUDGET TIER RULE')}</b> — Budget accounts under {thr} carry no warranty or replacement after delivery.\n"
            f"5. <b>{mbold('WALLET CREDITS')}</b> — Deposited balance is store credit only and cannot be withdrawn back to bank/UPI/crypto."
        )
    else:
        header = card_head("doc", "📜", "TERMS OF SERVICE", store_name)
        body = (
            f"1. <b>{mbold('SERVICE SCOPE')}</b> — {esc(store_name)} provides automated digital Telegram sessions and temporary virtual OTP numbers.\n"
            f"2. <b>{mbold('LAWFUL USE')}</b> — Strictly for legitimate personal, testing, or business use. Spam, phishing, fraud, or illegal activity causes instant ban without refund.\n"
            f"3. <b>{mbold('SINGLE SESSION')}</b> — Sessions close after delivery (one login only). Changing 2FA, password, and securing the account is buyer responsibility.\n"
            f"4. <b>{mbold('PRICING & FX')}</b> — INR (₹) / USD ($) rates auto-sync live; wallet deposits are non-withdrawable store credits.\n"
            f"5. <b>{mbold('LIABILITY')}</b> — Account lifespan, spam flags, or carrier OTP delays depend on third-party platforms and buyer usage."
        )

    footer = (
        f"<i>By tapping Accept &amp; Enter you agree to our ToS, Privacy &amp; Refund Policies.</i>  ·  @{esc(founder)}"
        if onboarding_mode
        else f"{pe('info', '🆔')} Founder  ›  @{esc(founder)}  ·  Support  ›  @{esc(support)}"
    )
    text = f"{header}\n{DIVIDER}\n<blockquote>{body}</blockquote>\n{footer}"

    cb_prefix = "pol:onb:" if onboarding_mode else "pol:"
    rows = [
        [
            btn("ToS", cb=f"{cb_prefix}tos", style="success" if clean_tab == "tos" else "primary", icon=PACK_ICONS["doc"]),
            btn("Privacy", cb=f"{cb_prefix}priv", style="success" if clean_tab == "priv" else "primary", icon=PACK_ICONS["lock"]),
            btn("Refund", cb=f"{cb_prefix}ref", style="success" if clean_tab == "ref" else "primary", icon=PACK_ICONS["refresh"]),
        ]
    ]
    if onboarding_mode:
        rows.append([
            btn("Accept & Enter", cb="terms:accept", style="success", icon=PACK_ICONS["check"]),
            btn("Decline", cb="terms:decline", style="danger", icon=PACK_ICONS["cross"]),
        ])
    else:
        rows.append([
            btn("Helpdesk", url=f"https://t.me/{support}", style="primary", icon=ICONS["support"]),
            btn("Home", cb="menu:main", style="success", icon=ICONS["back"]),
        ])
    return text, kb(rows)
