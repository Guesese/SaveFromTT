"""Обработчики inline-запросов — ядро бота.

Поток (Вариант A — заглушка с подменой):
1. Пользователь: @bot <tiktok_url>
2. → handle_inline_query: валидация URL, извлечение метаданных,
   ответ заглушкой InlineQueryResultArticle с inline-клавиатурой.
3. Пользователь кликает результат → сообщение-заглушка в чате.
4. → handle_chosen_result: скачивание видео, загрузка в канал,
   подмена заглушки на видео через edit_message_media.
"""

from __future__ import annotations

import logging
import re
from collections import OrderedDict
from uuid import uuid4

from aiogram import Bot, Router
from aiogram.types import (
    ChosenInlineResult,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultArticle,
    InlineQueryResultCachedVideo,
    InputMediaVideo,
    InputTextMessageContent,
)

from bot.services.telegram import TelegramMediaService
from bot.services.tiktok import TikTokContentType, TikTokError, TikTokService
from bot.utils.validators import extract_tiktok_url, is_tiktok_photo_url, is_tiktok_short_url

logger = logging.getLogger(__name__)

router = Router(name="inline")

# Сервисы — инжектируются при старте бота из __main__.py
tiktok_service: TikTokService | None = None
media_service: TelegramMediaService | None = None
_pending_results: OrderedDict[str, tuple[str, bool]] = OrderedDict()


def setup(tiktok: TikTokService, media: TelegramMediaService) -> None:
    """Инициализировать сервисы для хендлеров. Вызывается из __main__.py."""
    global tiktok_service, media_service
    tiktok_service = tiktok
    media_service = media


# ---------------------------------------------------------------------------
# Inline-клавиатура заглушки (нужна для получения inline_message_id)
# ---------------------------------------------------------------------------

_LOADING_KEYBOARD = InlineKeyboardMarkup(
    inline_keyboard=[
        [InlineKeyboardButton(text="⏳ Загрузка видео...", callback_data="noop")]
    ]
)


# ---------------------------------------------------------------------------
# 1. Обработка inline-запроса
# ---------------------------------------------------------------------------

@router.inline_query()
async def handle_inline_query(inline_query: InlineQuery) -> None:
    """Обработать inline-запрос: показать результат-заглушку или кешированное видео."""
    query_text = inline_query.query.strip()

    # Пустой запрос — подсказка
    if not query_text:
        await _answer_with_hint(inline_query)
        return

    # Извлечь TikTok URL
    url = extract_tiktok_url(query_text)
    if not url:
        await _answer_with_hint(inline_query)
        return

    if is_tiktok_photo_url(url):
        await _answer_with_slideshow_dm(inline_query, url)
        return

    # ----- Проверить кеш: если видео уже загружено, отдать мгновенно -----
    full_quality = bool(re.search(r"(?:^|\s)-f(?:\s|$)", query_text))
    cache_key = _cache_key(url, full_quality)
    cached_file_id = media_service.get_cached(cache_key)
    if cached_file_id:
        logger.info("Cache hit for %s", url)
        results = [
            InlineQueryResultCachedVideo(
                id=str(uuid4()),
                video_file_id=cached_file_id,
                title="🎬 Видео из TikTok (макс. качество, кеш)" if full_quality else "🎬 Видео из TikTok (кеш)",
                description="Нажмите, чтобы отправить",
            )
        ]
        await inline_query.answer(results, cache_time=300, is_personal=False)
        return

    # ----- Извлечь метаданные для красивого превью -----
    try:
        info = await tiktok_service.extract_info(url)
    except TikTokError as e:
        logger.warning("extract_info failed for %s: %s", url, e)
        if is_tiktok_short_url(url):
            await _answer_with_slideshow_dm(inline_query, url, force_photo=True)
            return
        await inline_query.answer(
            [_error_result(f"Ошибка: {e}")],
            cache_time=5,
            is_personal=True,
        )
        return
    except Exception as e:
        logger.error("Unexpected error in extract_info: %s", e, exc_info=True)
        await inline_query.answer(
            [_error_result("Внутренняя ошибка при получении данных")],
            cache_time=5,
            is_personal=True,
        )
        return

    # Albums cannot be sent into an inline message; route photo posts to the DM command.
    if info.content_type == TikTokContentType.SLIDESHOW:
        await _answer_with_slideshow_dm(inline_query, url, force_photo=True)
        return

    # ----- Формируем заглушку-плейсхолдер -----
    duration_str = f"{info.duration}с" if info.duration else ""
    description_parts = [s for s in [duration_str, "Нажмите для загрузки"] if s]

    result_id = uuid4().hex
    _pending_results[result_id] = (url, full_quality)
    _pending_results.move_to_end(result_id)
    while len(_pending_results) > 5000:
        _pending_results.popitem(last=False)

    result = InlineQueryResultArticle(
        id=result_id,
        title=("🎬 [макс. качество] " if full_quality else "🎬 ") + (f"{info.author}: {info.title[:60]}" if info.title else info.author),
        description=" · ".join(description_parts + (["Максимальное качество"] if full_quality else [])),
        thumbnail_url=info.thumbnail_url or None,
        input_message_content=InputTextMessageContent(
            message_text=f"⏳ Загрузка видео из TikTok...\n\n{url}",
        ),
        reply_markup=_LOADING_KEYBOARD,
    )

    await inline_query.answer(
        [result],
        cache_time=1,     # Минимальный кеш — каждый запрос свежий
        is_personal=True,
    )


# ---------------------------------------------------------------------------
# 2. Пользователь выбрал результат — скачиваем и подменяем
# ---------------------------------------------------------------------------

@router.chosen_inline_result()
async def handle_chosen_result(chosen: ChosenInlineResult, bot: Bot) -> None:
    """Скачать видео и заменить заглушку на реальное видео."""
    pending = _pending_results.pop(chosen.result_id, None)
    # Fallback for results created before a process restart / rolling deployment.
    tiktok_url, full_quality = pending if pending else (extract_tiktok_url(chosen.result_id), False)
    if not tiktok_url:
        # Error/hint cards are selectable too, but have no download to process.
        return

    inline_message_id = chosen.inline_message_id
    if not inline_message_id:
        logger.warning("Chosen TikTok result has no inline_message_id: %s", chosen.result_id)
        return

    user = chosen.from_user
    logger.info(
        "User %s (%s) chose result for %s",
        user.id, user.username or user.first_name, tiktok_url,
    )

    # Может за время между InlineQuery и ChosenResult кто-то уже закешировал
    cache_key = _cache_key(tiktok_url, full_quality)
    cached_file_id = media_service.get_cached(cache_key)
    if cached_file_id:
        logger.info("Cache hit in chosen_result for %s", tiktok_url)
        await _replace_with_video(bot, inline_message_id, cached_file_id, caption=tiktok_url)
        return

    video = None
    try:
        # 1. Скачать видео
        video = await tiktok_service.download(tiktok_url, full_quality=full_quality)

        if not video.file_path or not video.file_path.exists():
            raise TikTokError("Файл не найден после скачивания")

        # 2. Загрузить в канал-хранилище → получить file_id
        file_id = await media_service.upload_and_get_file_id(
            video.file_path,
            caption=video.caption,
        )

        # 3. Закешировать
        media_service.set_cached(cache_key, file_id)

        # 4. Заменить заглушку на видео
        await _replace_with_video(bot, inline_message_id, file_id, caption=video.caption)

        logger.info("Successfully processed %s", tiktok_url)

    except TikTokError as e:
        logger.warning("TikTok error for %s: %s", tiktok_url, e)
        await _replace_with_error(bot, inline_message_id, str(e))
    except Exception as e:
        logger.error("Unexpected error processing %s: %s", tiktok_url, e, exc_info=True)
        await _replace_with_error(bot, inline_message_id, "Внутренняя ошибка при обработке видео")
    finally:
        # 5. Удалить временный файл
        if video:
            video.cleanup()


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------

async def _replace_with_video(
    bot: Bot,
    inline_message_id: str,
    file_id: str,
    caption: str = "",
) -> None:
    """Заменить inline-сообщение на видео."""
    try:
        await bot.edit_message_media(
            inline_message_id=inline_message_id,
            media=InputMediaVideo(
                media=file_id,
                caption=caption[:1024] if caption else None,
            ),
        )
    except Exception as e:
        logger.error("Failed to edit_message_media: %s", e)


async def _replace_with_error(
    bot: Bot,
    inline_message_id: str,
    error_text: str,
) -> None:
    """Заменить inline-сообщение на текст ошибки."""
    try:
        await bot.edit_message_text(
            inline_message_id=inline_message_id,
            text=f"❌ {error_text}",
        )
    except Exception as e:
        logger.error("Failed to edit_message_text with error: %s", e)


async def _answer_with_hint(inline_query: InlineQuery) -> None:
    """Показать подсказку, если запрос пустой или без URL."""
    result = InlineQueryResultArticle(
        id="hint",
        title="📎 Вставьте ссылку на TikTok",
        description="Например: https://www.tiktok.com/@user/video/123...",
        input_message_content=InputTextMessageContent(
            message_text="Используйте: @бот <ссылка на TikTok видео>",
        ),
    )
    await inline_query.answer([result], cache_time=300, is_personal=True)


async def _answer_with_slideshow_dm(
    inline_query: InlineQuery,
    url: str,
    *,
    force_photo: bool = False,
) -> None:
    """Explain that a photo album must be requested in the private chat."""
    force_flag = " -p" if force_photo else ""
    command = f"/download {url}{force_flag}"
    result = InlineQueryResultArticle(
        id=str(uuid4()),
        title="📷 Карусель отправлю альбомом в личный чат",
        description="Открой личный чат с ботом и отправь /download со ссылкой",
        input_message_content=InputTextMessageContent(
            message_text=(
                "Фото-карусель нельзя заменить на inline-альбом. "
                "Открой личный чат с ботом и отправь:\n" + command
            )
        ),
    )
    await inline_query.answer([result], cache_time=30, is_personal=True)


def _error_result(text: str) -> InlineQueryResultArticle:
    """Создать inline-результат с сообщением об ошибке."""
    return InlineQueryResultArticle(
        id=str(uuid4()),
        title=f"⚠️ {text}",
        description="Попробуйте другую ссылку",
        input_message_content=InputTextMessageContent(message_text=f"❌ {text}"),
    )


def _cache_key(url: str, full_quality: bool) -> str:
    return f"full:{url}" if full_quality else url
