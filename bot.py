import asyncio
import logging
import socket
from typing import Any, Awaitable, Callable
from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.types import BotCommand, CallbackQuery, MenuButtonWebApp, Message, TelegramObject, WebAppInfo

import config
import db
import webapp
from handlers import admin, browse_otp, browse_tg, menu, onboarding, wallet
from handlers.state import clear_user_state, get_user_state
from services import cheap_api, fx, voltx
from services.premium_emojis import PACK_ICONS
from ui import DIVIDER, ICONS, btn, card_head, kb, mark_pre_acked, pe, safe_answer, safe_send, set_bot_username, set_use_icons

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("blaze-store")

text_router = Router()


_INSTANT_ACK_PREFIXES = (
    "menu:main", "browse:start", "browse:tg", "bcat:", "cl:", "cy:",
    "cy_filters:", "cy_s:", "flt_open:", "flt:", "otp:home", "otp:all:",
    "otp:svc:", "otp:r:", "otp:cs:", "otp:ss", "ord:list:",
    "wal:main", "wal:txns", "wallet:add_funds", "profile", "ref:home",
    "pol:", "policy", "curr:choose", "adm:home", "adm:cfg", "adm:deps",
    "adm:users", "adm:stock", "adm:fsub", "adm:team", "adm:suptop",
)


async def _ack_now(call: CallbackQuery) -> None:
    try:
        await call.answer()
    except Exception:
        pass


class FastAckMiddleware(BaseMiddleware):
    """Pre-acknowledges pure-navigation callbacks immediately so Telegram spinner stops at once."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, CallbackQuery):
            cb = event.data or ""
            if cb.startswith(_INSTANT_ACK_PREFIXES):
                mark_pre_acked(event.id)
                asyncio.create_task(_ack_now(event))
        return await handler(event, data)


class MaintenanceMiddleware(BaseMiddleware):
    """Blocks non-admin user messages and callbacks while maintenance_mode == '1'."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        s = await db.get_all_settings()
        if s.get("maintenance_mode", "0") != "1":
            return await handler(event, data)

        user = getattr(event, "from_user", None)
        if not user or await db.is_admin(user.id):
            return await handler(event, data)

        clear_user_state(user.id)
        if isinstance(event, CallbackQuery):
            await safe_answer(
                event,
                "Bot is under maintenance right now. Please try again shortly.",
                show_alert=True,
            )
            return None

        if isinstance(event, Message) and event.chat.type == "private":
            store_name = s.get("store_name", "SGXCODEX Acc Store")
            support = s.get("support_username", "Zucms").lstrip("@")
            text = (
                f"{card_head('gear', '🛠', 'MAINTENANCE MODE', store_name)}\n"
                f"{DIVIDER}\n"
                f"<blockquote>"
                f"{pe('warning', '⚠️')} The store is currently undergoing maintenance &amp; upgrades.\n"
                f"{pe('clock', '⏱')} We'll be back online shortly. Thank you for your patience!"
                f"</blockquote>"
            )
            markup = kb([[btn("Support", url=f"https://t.me/{support}", style="primary", icon=ICONS["support"])]])
            await safe_send(event, text, markup)
            return None

        return None


@text_router.message(F.text)
async def on_text_message(message: Message, bot: Bot) -> None:
    if not message.from_user:
        return
    uid = message.from_user.id
    st = get_user_state(uid)
    if not st:
        return

    if await admin.handle_admin_text(message, bot, st):
        return
    if await wallet.handle_deposit_text(message, bot, st):
        return
    if await browse_tg.handle_tg_text(message, bot, st):
        return
    if await browse_otp.handle_otp_text(message, st):
        return


async def main() -> None:
    if not config.BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing in .env")

    await db.init_db()
    set_use_icons((await db.get_setting("use_button_icons", "1")) == "1")
    await fx.init_fx()
    session = AiohttpSession()
    session._connector_init["keepalive_timeout"] = 90.0
    session._connector_init["ttl_dns_cache"] = 300
    session._connector_init["limit"] = 100
    session._connector_init["family"] = socket.AF_INET
    bot = Bot(token=config.BOT_TOKEN, session=session)
    dp = Dispatcher()
    maint_mw = MaintenanceMiddleware()
    dp.message.outer_middleware(maint_mw)
    dp.callback_query.outer_middleware(maint_mw)
    dp.callback_query.outer_middleware(FastAckMiddleware())

    dp.include_router(onboarding.router)
    dp.include_router(menu.router)
    dp.include_router(wallet.router)
    dp.include_router(browse_tg.router)
    dp.include_router(browse_otp.router)
    dp.include_router(admin.router)
    dp.include_router(text_router)

    _, me = await asyncio.gather(
        bot.set_my_commands([
            BotCommand(command="start", description="Start Bot"),
            BotCommand(command="referral", description="Earn free money!"),
            BotCommand(command="terms", description="Terms of Service"),
            BotCommand(command="privacy", description="Privacy Policy"),
            BotCommand(command="refund", description="Refund Policy"),
        ]),
        bot.get_me(),
    )
    set_bot_username(me.username or "")
    webapp_url = (await db.get_setting("webapp_url", config.WEBAPP_URL) or "").strip()
    if webapp_url.startswith("https://"):
        try:
            await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="Web Store", web_app=WebAppInfo(url=webapp_url)))
        except Exception as e:
            logger.warning("Failed to set MenuButtonWebApp: %s", e)

    async def _prewarm_cache() -> None:
        empty_f = {"spam": "any", "premium": "any", "origin": "any", "email": "any", "keyword": ""}
        c1, _, _ = await asyncio.gather(
            cheap_api.fetch_countries("cheap", empty_f, "price_asc"),
            cheap_api.fetch_countries("good", empty_f, "price_asc"),
            cheap_api.get_supplier_wallet(),
            return_exceptions=True,
        )
        if isinstance(c1, list) and c1:
            await asyncio.gather(
                *(
                    cheap_api.fetch_country_offers("cheap", c["code"], 1, empty_f, per_page=16)
                    for c in c1[:3]
                ),
                return_exceptions=True,
            )

    asyncio.create_task(_prewarm_cache())
    await webapp.start_web_server(bot)
    fx_task = asyncio.create_task(fx.start_fx_loop())
    voltx_task = asyncio.create_task(voltx.start_traffic_loop(bot))
    cheap_task = asyncio.create_task(cheap_api.start_warm_loop())

    logger.info("Starting SGXCODEX Acc Store Bot...")
    try:
        await dp.start_polling(bot, polling_timeout=30, allowed_updates=dp.resolve_used_update_types())
    finally:
        fx_task.cancel()
        voltx_task.cancel()
        cheap_task.cancel()
        await asyncio.gather(
            webapp.stop_web_server(),
            cheap_api.close_client(),
            voltx.close_client(),
            db.close_db(),
            bot.session.close(),
            return_exceptions=True,
        )


if __name__ == "__main__":
    asyncio.run(main())
