"""Сервис скачивания видео из TikTok через yt-dlp."""

from __future__ import annotations

import asyncio
import logging
import tempfile
import threading
import uuid
from dataclasses import dataclass
from enum import Enum, auto
from pathlib import Path

import yt_dlp

from bot.utils.validators import extract_tiktok_url

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Типы контента TikTok
# ---------------------------------------------------------------------------

class TikTokContentType(Enum):
    """Тип контента TikTok-поста."""
    VIDEO = auto()
    SLIDESHOW = auto()  # фото-карусель
    UNKNOWN = auto()


# ---------------------------------------------------------------------------
# Датакласс результата
# ---------------------------------------------------------------------------

@dataclass
class TikTokVideo:
    """Метаданные и (опционально) скачанный файл TikTok-видео."""

    url: str
    title: str = ""
    author: str = "Unknown"
    duration: int = 0
    thumbnail_url: str = ""
    content_type: TikTokContentType = TikTokContentType.VIDEO
    file_path: Path | None = None

    @property
    def caption(self) -> str:
        """Сформировать подпись для Telegram."""
        parts: list[str] = []
        if self.author and self.author != "Unknown":
            parts.append(f"👤 {self.author}")
        if self.title:
            # Обрезаем до 900 символов, чтобы уложиться в лимит Telegram (1024)
            parts.append(self.title[:900])
        return "\n".join(parts) if parts else "TikTok Video"

    def cleanup(self) -> None:
        """Удалить временный файл, если есть."""
        if self.file_path and self.file_path.exists():
            try:
                self.file_path.unlink()
                logger.debug("Cleaned up temp file: %s", self.file_path)
            except OSError as e:
                logger.warning("Failed to clean up %s: %s", self.file_path, e)


# ---------------------------------------------------------------------------
# Сервис
# ---------------------------------------------------------------------------

class TikTokError(Exception):
    """Ошибка при работе с TikTok."""


class TikTokService:
    """Обёртка над yt-dlp для TikTok."""

    # Базовые опции yt-dlp
    _BASE_OPTS: dict = {
        "format": "best",
        # yt-dlp registers short-link URLs (vm./vt.tiktok.com) as vm.tiktok.
        "allowed_extractors": ["TikTok", "vm.tiktok"],
        "noplaylist": True,
        "socket_timeout": 15,
        "quiet": True,
        "no_warnings": True,
        "no_color": True,
        # Не выводить прогресс-бар
        "noprogress": True,
    }

    # Максимальный размер файла в байтах (50 МБ — лимит Telegram Bot API)
    MAX_FILE_SIZE = 50_000_000
    MAX_CONCURRENT_JOBS = 2
    EXTRACT_TIMEOUT = 30
    DOWNLOAD_TIMEOUT = 180
    _job_slots = threading.BoundedSemaphore(MAX_CONCURRENT_JOBS)

    def __init__(self) -> None:
        self.download_semaphore = asyncio.Semaphore(self.MAX_CONCURRENT_JOBS)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def extract_info(self, url: str) -> TikTokVideo:
        """Извлечь метаданные без скачивания.

        Запускается в executor, т.к. yt-dlp — синхронная библиотека.
        """
        url = self._validate_url(url)
        loop = asyncio.get_running_loop()
        try:
            async with self.download_semaphore:
                job = loop.run_in_executor(None, self._run_job, self._extract, url)
                info = await asyncio.wait_for(asyncio.shield(job), timeout=self.EXTRACT_TIMEOUT)
        except asyncio.TimeoutError as e:
            job.add_done_callback(self._consume_late_result)
            raise TikTokError("Получение данных превысило лимит времени") from e
        except Exception as e:
            logger.warning("TikTok metadata extraction failed: %s", e)
            raise TikTokError("Не удалось получить данные. Проверьте ссылку и попробуйте позже.") from e

        content_type = self._detect_content_type(info)

        return TikTokVideo(
            url=url,
            title=info.get("title", "") or info.get("description", ""),
            author=info.get("uploader", "") or info.get("creator", "Unknown"),
            duration=int(info.get("duration", 0) or 0),
            thumbnail_url=info.get("thumbnail", ""),
            content_type=content_type,
        )

    async def download(self, url: str, *, full_quality: bool = False) -> TikTokVideo:
        """Скачать видео во временный файл.

        Returns:
            TikTokVideo с заполненным file_path.

        Raises:
            TikTokError: при ошибке скачивания или превышении размера.
        """
        url = self._validate_url(url)
        loop = asyncio.get_running_loop()
        try:
            async with self.download_semaphore:
                job = loop.run_in_executor(None, self._run_job, self._download, url, full_quality)
                return await asyncio.wait_for(asyncio.shield(job), timeout=self.DOWNLOAD_TIMEOUT)
        except TikTokError:
            raise
        except asyncio.TimeoutError as e:
            job.add_done_callback(self._cleanup_late_download)
            raise TikTokError("Скачивание превысило лимит времени") from e
        except Exception as e:
            logger.warning("TikTok download failed: %s", e)
            raise TikTokError("Не удалось скачать видео. Проверьте ссылку и попробуйте позже.") from e

    # ------------------------------------------------------------------
    # Private / sync
    # ------------------------------------------------------------------

    @classmethod
    def _run_job(cls, function, *args):
        # Executor threads keep their slot even if the async caller times out.
        with cls._job_slots:
            return function(*args)

    @staticmethod
    def _cleanup_late_download(job: asyncio.Future) -> None:
        try:
            result = job.result()
            if isinstance(result, TikTokVideo):
                result.cleanup()
        except Exception:
            pass

    @staticmethod
    def _consume_late_result(job: asyncio.Future) -> None:
        try:
            job.exception()
        except Exception:
            pass

    def _extract(self, url: str) -> dict:
        """Синхронное извлечение метаданных."""
        with yt_dlp.YoutubeDL(self._safe_opts()) as ydl:
            return ydl.extract_info(url, download=False)

    @staticmethod
    def _validate_url(url: str) -> str:
        validated = extract_tiktok_url(url)
        if not validated:
            raise TikTokError("Разрешены только корректные ссылки TikTok")
        return validated

    def _download(self, url: str, full_quality: bool = False) -> TikTokVideo:
        """Синхронное скачивание во временный файл."""
        tmp_base = Path(tempfile.gettempdir()) / f"tiktok_{uuid.uuid4().hex}"

        opts = {
            **self._safe_opts(),
            "format": "bestvideo*+bestaudio/best" if full_quality else "best",
            "outtmpl": f"{tmp_base}.%(ext)s",
            "merge_output_format": "mp4",
            "overwrites": True,
            "max_filesize": self.MAX_FILE_SIZE,
        }

        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)

            candidates = list(tmp_base.parent.glob(f"{tmp_base.name}.*"))
            if not candidates:
                raise TikTokError("Файл не найден после скачивания")
            # Prefer the merged output if yt-dlp left sidecar files behind.
            file_path = next((p for p in candidates if p.suffix.lower() == ".mp4"), candidates[0])

            # Проверяем размер (пустой файл и лимит Telegram)
            file_size = file_path.stat().st_size
            if file_size == 0:
                raise TikTokError("Скачанный файл пустой (0 байт)")
            if file_size > self.MAX_FILE_SIZE:
                size_mb = file_size / (1024 * 1024)
                raise TikTokError(
                    f"Видео слишком большое ({size_mb:.1f} МБ). "
                    f"Лимит Telegram: {self.MAX_FILE_SIZE // (1024 * 1024)} МБ."
                )

            content_type = self._detect_content_type(info)

            return TikTokVideo(
                url=url,
                title=info.get("title", "") or info.get("description", ""),
                author=info.get("uploader", "") or info.get("creator", "Unknown"),
                duration=int(info.get("duration", 0) or 0),
                thumbnail_url=info.get("thumbnail", ""),
                content_type=content_type,
                file_path=file_path,
            )
        except Exception:
            for candidate in tmp_base.parent.glob(f"{tmp_base.name}.*"):
                candidate.unlink(missing_ok=True)
            raise

    @classmethod
    def _safe_opts(cls) -> dict:
        return {**cls._BASE_OPTS, "max_filesize": cls.MAX_FILE_SIZE}

    @staticmethod
    def _detect_content_type(info: dict) -> TikTokContentType:
        """Определить тип контента по метаданным yt-dlp."""
        # Фото-карусели обычно помечаются как 'image' или имеют entries
        if info.get("_type") == "playlist" or "entries" in info:
            return TikTokContentType.SLIDESHOW

        ext = info.get("ext", "")
        if ext in ("jpg", "jpeg", "png", "webp", "m4a", "mp3", "aac"):
            return TikTokContentType.SLIDESHOW

        formats = info.get("formats") or []
        if formats and all(f.get("vcodec") in (None, "none") for f in formats):
            return TikTokContentType.SLIDESHOW

        return TikTokContentType.VIDEO

