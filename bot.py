import asyncio
import logging
import socket
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.types import BotCommand, MenuButtonCommands, MenuButtonWebApp, Message, WebAppInfo

import config
import db
from handlers import admin, browse_tg, menu, onboarding, wallet
from handlers.state import get_user_state
from services import cheap_api, fx
from ui import set_bot_username, set_use_icons

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("blaze-store")

text_router = Router()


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


async def main() -> None:
    if not config.BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing in .env")

    await db.init_db()
    set_use_icons((await db.get_setting("use_button_icons", "1")) == "1")
    await fx.init_fx()
    session = AiohttpSession()
    session._connector_init["keepalive_timeout"] = 45.0
    session._connector_init["family"] = socket.AF_INET
    bot = Bot(token=config.BOT_TOKEN, session=session)
    dp = Dispatcher()

    dp.include_router(onboarding.router)
    dp.include_router(menu.router)
    dp.include_router(wallet.router)
    dp.include_router(browse_tg.router)
    dp.include_router(admin.router)
    dp.include_router(text_router)

    _, me = await asyncio.gather(
        bot.set_my_commands([
            BotCommand(command="start", description="Start Bot"),
            BotCommand(command="web", description="Open Web Store"),
            BotCommand(command="referral", description="Earn free money!"),
        ]),
        bot.get_me(),
    )
    set_bot_username(me.username or "")
    wurl = (await db.get_setting("webapp_url", "")).strip()
    try:
        if wurl.startswith("https://"):
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(text="Web Store", web_app=WebAppInfo(url=wurl))
            )
        else:
            await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    except Exception:
        pass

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
    fx_task = asyncio.create_task(fx.start_fx_loop())

    logger.info("Starting BLAZE Store Bot...")
    try:
        await dp.start_polling(bot, polling_timeout=30, allowed_updates=dp.resolve_used_update_types())
    finally:
        fx_task.cancel()
        await asyncio.gather(
            cheap_api.close_client(),
            db.close_db(),
            bot.session.close(),
            return_exceptions=True,
        )


if __name__ == "__main__":
    asyncio.run(main())
