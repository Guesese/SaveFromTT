"""Точка входа бота: python -m bot."""

import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher

from bot.config import load_config
from bot.handlers import commands, inline
from bot.services.telegram import TelegramMediaService
from bot.services.tiktok import TikTokService
from bot.services.tiktok_slideshow import TikTokSlideshowService


async def main() -> None:
    """Инициализация и запуск бота."""
    # Конфигурация
    config = load_config()

    # Логирование
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )
    logger = logging.getLogger(__name__)

    # Бот и диспетчер
    bot = Bot(token=config.bot_token)
    dp = Dispatcher()

    # Инициализация сервисов
    tiktok_svc = TikTokService()
    media_svc = TelegramMediaService(bot, config.storage_chat_id)
    slideshow_svc = TikTokSlideshowService(tiktok_svc.download_semaphore)

    # Инжекция сервисов в inline-хендлеры
    inline.setup(tiktok_svc, media_svc)
    commands.setup(tiktok_svc, slideshow_svc)

    # Подключение роутеров
    dp.include_router(commands.router)
    dp.include_router(inline.router)

    # Запуск
    logger.info("Starting SaveFromTT bot...")
    logger.info("Storage channel: %s", config.storage_chat_id)

    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
