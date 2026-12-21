"""Обработчики обычных команд: /start, /help."""

import logging
import re

from aiogram import Bot, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import FSInputFile, InputMediaPhoto, Message

from bot.services.tiktok import TikTokContentType, TikTokError, TikTokService
from bot.services.tiktok_slideshow import (
    TikTokSlideshow,
    TikTokSlideshowError,
    TikTokSlideshowService,
)
from bot.utils.validators import (
    extract_tiktok_url,
    is_tiktok_photo_url,
    is_tiktok_short_url,
)

logger = logging.getLogger(__name__)
router = Router(name="commands")
tiktok_service: TikTokService | None = None
slideshow_service: TikTokSlideshowService | None = None


def setup(tiktok: TikTokService, slideshow: TikTokSlideshowService) -> None:
    global tiktok_service, slideshow_service
    tiktok_service = tiktok
    slideshow_service = slideshow


@router.message(CommandStart())
async def cmd_start(message: Message, bot: Bot) -> None:
    """Приветственное сообщение при /start."""
    me = await bot.get_me()
    bot_handle = f"@{me.username}" if me.username else "@имя_бота"
    await message.answer(
        "👋 <b>Привет!</b> Я скачиваю видео и фото-карусели TikTok.\n\n"
        "🔹 <b>Как использовать:</b>\n"
        "В <i>любом</i> чате набери:\n"
        f"<code>{bot_handle} ссылка_на_тикток</code>\n\n"
        "Выбери результат — и видео появится прямо в чате! 🎬\n\n"
        "Для максимального доступного качества добавь <code>-f</code>.\n"
        "Либо отправь боту: <code>/download ссылка -f</code>\n\n"
        "Фото-карусель: отправь боту в личку <code>/download ссылка</code>. "
        "Короткие ссылки бот распознаёт автоматически; если не распознал — добавь <code>-p</code>.\n\n"
        "🔹 <b>Поддерживаемые ссылки:</b>\n"
        "• <code>https://www.tiktok.com/@user/video/...</code>\n"
        "• <code>https://vm.tiktok.com/...</code>\n"
        "• <code>https://vt.tiktok.com/...</code>",
        parse_mode="HTML",
    )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    """Справка."""
    await message.answer(
        "ℹ️ <b>Справка SaveFromTT</b>\n\n"
        "Этот бот работает в <b>inline-режиме</b>.\n\n"
        "1️⃣ Скопируй ссылку на TikTok-видео\n"
        "2️⃣ В любом чате набери <code>@имя_бота ссылка</code>\n"
        "3️⃣ Нажми на результат — видео загрузится в чат\n\n"
        "🎞 Максимальное качество: добавь <code>-f</code> к inline-запросу.\n"
        "В личном чате: <code>/download ссылка -f</code>.\n"
        "📷 Карусели: <code>/download ссылка</code>; короткие ссылки распознаются автоматически, <code>-p</code> — ручной режим. "
        "Все фото придут альбомом, кроме первого будут скрыты спойлером; музыка придёт отдельным треком.\n"
        "⚡ Повторные запросы одного видео — мгновенные (кеш).\n"
        "📏 Максимальный размер загрузки Telegram Bot API: 50 МБ.\n"
        "⏱ Дорожки длиннее 10 минут не отправляются.",
        parse_mode="HTML",
    )


@router.message(Command("download"))
async def cmd_download(message: Message, command: CommandObject, bot: Bot) -> None:
    """Скачать TikTok-видео или отправить фото-карусель альбомом в личку."""
    if message.chat.type != "private":
        await message.answer("Команда /download работает только в личном чате с ботом.")
        return

    args = command.args or ""
    url = extract_tiktok_url(args)
    if not url:
        await message.answer("Использование: /download <ссылка на TikTok> [-f] [-p]")
        return

    full_quality = bool(re.search(r"(?:^|\s)-f(?:\s|$)", args))
    force_photo = bool(re.search(r"(?:^|\s)-p(?:\s|$)", args))
    video = None
    slideshow: TikTokSlideshow | None = None
    status = await message.answer(
        "⏬ Загружаю фото-карусель..." if force_photo or is_tiktok_photo_url(url)
        else "⏬ Скачиваю видео в максимальном качестве..." if full_quality
        else "⏬ Получаю TikTok..."
    )
    try:
        if tiktok_service is None:
            raise TikTokError("Сервис скачивания не инициализирован")

        # yt-dlp can identify audio-only photo posts reached through a short link.
        if is_tiktok_short_url(url) and not force_photo:
            info = await tiktok_service.extract_info(url)
            force_photo = info.content_type == TikTokContentType.SLIDESHOW

        if force_photo or is_tiktok_photo_url(url):
            if slideshow_service is None:
                raise TikTokSlideshowError("Сервис фото-каруселей не инициализирован")
            slideshow = await slideshow_service.download_slideshow(url)
            await _send_slideshow(bot, message.chat.id, slideshow)
            final_text = "✅ Фото-карусель отправлена альбомом."
            if slideshow.audio_path:
                try:
                    await bot.send_audio(
                        chat_id=message.chat.id,
                        audio=FSInputFile(slideshow.audio_path),
                        title="TikTok soundtrack",
                        performer="TikTok",
                    )
                except Exception:
                    logger.exception("Could not send TikTok slideshow soundtrack")
                    final_text += " Музыку отправить не удалось."
            if slideshow.audio_notice:
                final_text += f" {slideshow.audio_notice}"
            await status.edit_text(final_text)
            return

        video = await tiktok_service.download(url, full_quality=full_quality)
        if not video.file_path or not video.file_path.exists():
            raise TikTokError("Файл не найден после скачивания")
        await bot.send_video(
            chat_id=message.chat.id,
            video=FSInputFile(video.file_path),
            caption=video.caption[:1024],
        )
        await status.delete()
    except (TikTokError, TikTokSlideshowError) as e:
        await status.edit_text(f"❌ {e}")
    except Exception:
        logger.exception("Failed to send downloaded video to private chat")
        await status.edit_text("❌ Не удалось отправить видео. Попробуйте другую ссылку.")
    finally:
        if video:
            video.cleanup()
        if slideshow:
            slideshow.cleanup()


async def _send_slideshow(bot: Bot, chat_id: int, slideshow: TikTokSlideshow) -> None:
    """Send all photos in Telegram albums, leaving only the first photo unspoiled."""
    for start in range(0, len(slideshow.images), 10):
        paths = slideshow.images[start : start + 10]
        if len(paths) == 1:
            index = start
            await bot.send_photo(
                chat_id=chat_id,
                photo=FSInputFile(paths[0]),
                caption="📷 TikTok фото-карусель" if index == 0 else None,
                has_spoiler=index > 0,
            )
            continue

        media = [
            InputMediaPhoto(
                media=FSInputFile(path),
                has_spoiler=(start + offset) > 0,
                caption="📷 TikTok фото-карусель" if start + offset == 0 else None,
            )
            for offset, path in enumerate(paths)
        ]
        await bot.send_media_group(chat_id=chat_id, media=media)
