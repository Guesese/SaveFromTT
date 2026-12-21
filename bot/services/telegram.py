"""Сервис загрузки медиа в Telegram и кеширование file_id."""

from __future__ import annotations

import logging
from pathlib import Path

from aiogram import Bot
from aiogram.types import FSInputFile

logger = logging.getLogger(__name__)


class TelegramMediaService:
    """Загружает видео в канал-хранилище и кеширует file_id."""

    def __init__(self, bot: Bot, storage_chat_id: int) -> None:
        self.bot = bot
        self.storage_chat_id = storage_chat_id
        # In-memory кеш: tiktok_url → telegram file_id
        self._cache: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Загрузка
    # ------------------------------------------------------------------

    async def upload_and_get_file_id(
        self,
        file_path: Path,
        caption: str = "",
    ) -> str:
        """Загрузить видео в канал-хранилище и вернуть file_id.

        Args:
            file_path: Путь к локальному .mp4 файлу.
            caption: Подпись к видео (до 1024 символов).

        Returns:
            file_id загруженного видео на серверах Telegram.

        Raises:
            Exception: при ошибке загрузки.
        """
        logger.info("Uploading %s to storage channel %s", file_path.name, self.storage_chat_id)

        video_input = FSInputFile(file_path)
        message = await self.bot.send_video(
            chat_id=self.storage_chat_id,
            video=video_input,
            caption=caption[:1024] if caption else None,
            # Не уведомлять подписчиков канала-хранилища
            disable_notification=True,
        )

        if not message.video:
            raise ValueError("Telegram не вернул video в ответе на send_video")

        file_id = message.video.file_id
        logger.info("Uploaded successfully, file_id: %s...", file_id[:20])
        return file_id

    # ------------------------------------------------------------------
    # Кеш
    # ------------------------------------------------------------------

    def get_cached(self, url: str) -> str | None:
        """Получить file_id из кеша по TikTok URL."""
        return self._cache.get(url)

    def set_cached(self, url: str, file_id: str) -> None:
        """Сохранить file_id в кеш."""
        self._cache[url] = file_id
        logger.debug("Cached file_id for %s", url)

    @property
    def cache_size(self) -> int:
        """Текущий размер кеша."""
        return len(self._cache)
