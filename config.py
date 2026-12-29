import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
OWNER_ID = int(os.getenv("OWNER_ID", "8708907310"))
_extra_owners = [int(x.strip()) for x in os.getenv("OWNER_IDS", "").split(",") if x.strip().isdigit()]
OWNER_IDS: tuple[int, ...] = tuple(dict.fromkeys([OWNER_ID, *_extra_owners]))
DB_PATH = os.getenv("DB_PATH", "data/store.db")
WEBAPP_PORT = int(os.getenv("WEBAPP_PORT", "8792"))
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()

DEFAULT_SETTINGS = {
    "store_name": os.getenv("STORE_NAME", "SGXCODEX Acc Store"),
    "store_subtitle": os.getenv("STORE_SUBTITLE", "PREMIUM TELEGRAM ACCOUNT STORE"),
    "support_username": os.getenv("SUPPORT_USERNAME", "Zucms"),
    "founder_username": os.getenv("FOUNDER_USERNAME", "Zucms"),
    "sales_url": os.getenv("SALES_URL", "https://t.me/+U3m7OgzFHxszNGRh"),
    "logs_chat_id": os.getenv("LOGS_CHAT_ID", "-1005923382402"),
    "traffic_logs_chat_id": os.getenv("TRAFFIC_LOGS_CHAT_ID", "-1003753345719,-1006072015613"),
    "fsub_enabled": "1",
    "captcha_enabled": "1",
    "referral_reward": "0.01",
    "cheap_api_base": os.getenv("CHEAP_API_BASE", "https://cheap-api.godhosting.online/v1"),
    "cheap_api_key": os.getenv("CHEAP_API_KEY", ""),
    "cheap_markup_pct": "0",
    "cheap_markup_inr": "0",
    "voltx_base_url": os.getenv("VOLTX_BASE_URL", "https://api.2oo9.cloud/MXS47FLFX0U/tnevs/@public/api"),
    "voltx_api_key": os.getenv("VOLTX_API_KEY", ""),
    "voltx_otp_price_inr": os.getenv("VOLTX_OTP_PRICE_INR", "0"),
    "voltx_app_prices": os.getenv("VOLTX_APP_PRICES", "tg:0,wa:0,ig:0,twilio:0,fb:0,tt:0,imo:0"),
    "upi_id": os.getenv("UPI_ID", ""),
    "upi_name": os.getenv("UPI_NAME", "SGXCODEX Acc Store"),
    "upi_min": "30",
    "upi_max": "299",
    "crypto_min": "10",
    "ccpayment_app_id": os.getenv("CCPAYMENT_APP_ID", ""),
    "ccpayment_secret": os.getenv("CCPAYMENT_SECRET", ""),
    "crypto_wallet_address": os.getenv("CRYPTO_WALLET_ADDRESS", ""),
    "crypto_network": os.getenv("CRYPTO_NETWORK", "USDT (TRC20 / BEP20)"),
    "usd_to_inr": "92.95",
    "auto_sync_usd": "1",
    "direct_api_payments": "0",
    "maintenance_mode": "0",
    "binance_enabled": "1",
    "binance_pay_id": os.getenv("BINANCE_PAY_ID", ""),
    "binance_min": "10",
    "tg_api_credentials": os.getenv("TG_API_CREDENTIALS", ""),
    "use_button_icons": "1",
}

DEFAULT_FSUB_CHANNELS = [
    {
        "chat_id": -1005912896285,
        "title": "SGXCODEX Store",
        "invite_link": "https://t.me/+U3m7OgzFHxszNGRh",
        "sort_order": 1,
    },
    {
        "chat_id": -1005747295420,
        "title": "SGXCODEX Chat",
        "invite_link": "https://t.me/+eLqhV1-C0Y04YmEx",
        "sort_order": 2,
    },
    {
        "chat_id": -1005923382402,
        "title": "SGXCODEX Logs",
        "invite_link": "https://t.me/+dnvIiu01cDI1Y2Yx",
        "sort_order": 3,
    },
    {
        "chat_id": -1003753345719,
        "title": "OTP GROUP",
        "invite_link": "https://t.me/+ZRSESrNOkBVlMmM1",
        "sort_order": 4,
    },
    {
        "chat_id": -1006072015613,
        "title": "SG LIVE TG STORE LOGS",
        "invite_link": "https://t.me/SGTGSTORELOGS",
        "sort_order": 5,
    },
]
