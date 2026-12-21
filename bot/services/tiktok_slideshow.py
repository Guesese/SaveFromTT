"""Загрузка фото-каруселей TikTok через gallery-dl."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from bot.services.tiktok import TikTokService
from bot.utils.validators import is_tiktok_slideshow_url

logger = logging.getLogger(__name__)


class TikTokSlideshowError(Exception):
    """Ошибка при обработке фото-карусели."""


@dataclass(slots=True)
class TikTokSlideshow:
    """Скачанные изображения, аудиодорожка и временная папка."""

    url: str
    images: list[Path]
    audio_path: Path | None
    audio_notice: str | None
    temp_dir: Path

    def cleanup(self) -> None:
        shutil.rmtree(self.temp_dir, ignore_errors=True)


class TikTokSlideshowService:
    """Скачивает одну TikTok-карусель, не обрабатывая профили/подборки."""

    MAX_IMAGES = 35
    MAX_IMAGE_SIZE = 10_000_000
    MAX_TOTAL_IMAGE_SIZE = 100_000_000
    MAX_AUDIO_SIZE = 50_000_000
    MAX_AUDIO_DURATION = 10 * 60
    DOWNLOAD_TIMEOUT = 120
    def __init__(self, semaphore: asyncio.Semaphore) -> None:
        self._semaphore = semaphore

    async def download_slideshow(self, url: str) -> TikTokSlideshow:
        url = TikTokService._validate_url(url)
        if not is_tiktok_slideshow_url(url):
            raise TikTokSlideshowError(
                "Для карусели отправь прямую ссылку вида tiktok.com/@user/photo/ID "
                "или короткую ссылку с флагом -p."
            )

        temp_dir = Path(tempfile.mkdtemp(prefix="tiktok_slideshow_"))
        try:
            async with self._semaphore:
                process = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-m",
                    "gallery_dl",
                    "--config-ignore",
                    "--quiet",
                    "--windows-filenames",
                    "--directory",
                    str(temp_dir),
                    "--range",
                    f"1-{self.MAX_IMAGES + 2}",
                    "--filesize-max",
                    "50M",
                    "--option",
                    "extractor.tiktok.photos=true",
                    "--option",
                    "extractor.tiktok.videos=false",
                    "--option",
                    "extractor.tiktok.audio=true",
                    url,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    _, stderr = await asyncio.wait_for(
                        process.communicate(), timeout=self.DOWNLOAD_TIMEOUT
                    )
                except asyncio.TimeoutError as exc:
                    process.kill()
                    await process.communicate()
                    raise TikTokSlideshowError("Скачивание карусели превысило лимит времени") from exc

            files = sorted(path for path in temp_dir.rglob("*") if path.is_file())
            images = [p for p in files if p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}]
            audio_candidates = [p for p in files if p.suffix.lower() in {".mp3", ".m4a"}]

            detail = (stderr or b"").decode("utf-8", errors="replace")[-1000:]
            if process.returncode != 0:
                logger.warning("gallery-dl returned %s for slideshow: %s", process.returncode, detail)
                if "No module named gallery_dl" in detail:
                    raise TikTokSlideshowError(
                        "Для загрузки каруселей установи зависимости из requirements.txt."
                    )
                if not images:
                    raise TikTokSlideshowError(
                        "Не удалось получить карусель. Проверь ссылку и попробуй позже."
                    )

            if not images:
                raise TikTokSlideshowError("По ссылке не найдены фотографии карусели.")
            if len(images) > self.MAX_IMAGES:
                raise TikTokSlideshowError(
                    f"В карусели больше {self.MAX_IMAGES} фотографий — такой размер пока не поддерживается."
                )
            image_numbers = [
                int(match.group(1))
                for path in images
                if (match := re.search(r"_(\d{2})(?:\s|$)", path.stem))
            ]
            if image_numbers and image_numbers != list(range(1, len(images) + 1)):
                raise TikTokSlideshowError("Не удалось скачать все фотографии карусели.")

            total_image_size = 0
            for image_path in images:
                size = image_path.stat().st_size
                if size == 0 or size > self.MAX_IMAGE_SIZE:
                    raise TikTokSlideshowError(
                        "Фотография превышает лимит Telegram для фото (10 МБ)."
                    )
                total_image_size += size
            if total_image_size > self.MAX_TOTAL_IMAGE_SIZE:
                raise TikTokSlideshowError("Общий размер фотографий карусели слишком велик.")

            audio_path = audio_candidates[0] if audio_candidates else None
            audio_notice = (
                "Аудиодорожка не найдена или не загрузилась."
                if not audio_path and process.returncode != 0
                else "Аудиодорожка в карусели не найдена." if not audio_path
                else None
            )
            if audio_path:
                if audio_path.stat().st_size == 0 or audio_path.stat().st_size > self.MAX_AUDIO_SIZE:
                    audio_path = None
                    audio_notice = "Аудиодорожка не отправлена: размер больше лимита Telegram."
                else:
                    audio_notice = self._validate_audio_duration(audio_path)
                    if audio_notice:
                        audio_path = None

            return TikTokSlideshow(
                url=url,
                images=images,
                audio_path=audio_path,
                audio_notice=audio_notice,
                temp_dir=temp_dir,
            )
        except Exception:
            shutil.rmtree(temp_dir, ignore_errors=True)
            raise

    @classmethod
    def _validate_audio_duration(cls, audio_path: Path) -> str | None:
        try:
            from mutagen import File as MutagenFile

            audio = MutagenFile(audio_path)
            duration = float(audio.info.length) if audio and audio.info else 0
        except Exception:
            logger.info("Could not read slideshow audio duration; omitting soundtrack")
            return "Аудиодорожка не отправлена: не удалось определить длительность."

        if duration <= 0 or duration > cls.MAX_AUDIO_DURATION:
            return "Аудиодорожка не отправлена: максимальная длительность — 10 минут."
        return None
