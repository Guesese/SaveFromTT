"""Валидация и извлечение URL TikTok."""

import re
from urllib.parse import urlsplit, urlunsplit

# Паттерн покрывает:
#   https://www.tiktok.com/@user/video/1234567890
#   https://vm.tiktok.com/ZMxxxxxx/
#   https://vt.tiktok.com/ZSxxxxxx/
#   https://tiktok.com/t/ZTxxxxxx/
TIKTOK_URL_PATTERN = re.compile(
    r"https?://(?:www\.|vm\.|vt\.)?tiktok\.com/[^\s<>\"']+",
    re.IGNORECASE,
)
_TRAILING_PUNCTUATION = ".,!?;:)]}»”'"
_ALLOWED_HOSTS = {"tiktok.com", "www.tiktok.com", "vm.tiktok.com", "vt.tiktok.com"}
_TIKTOK_PHOTO_PATH = re.compile(r"^/(?:@[\w.-]+|share)/photo/\d+/?$", re.IGNORECASE)


def is_tiktok_url(text: str) -> bool:
    """Проверить, содержит ли текст ссылку на TikTok."""
    return bool(TIKTOK_URL_PATTERN.search(text.strip()))


def extract_tiktok_url(text: str) -> str | None:
    """Извлечь и нормализовать безопасную ссылку TikTok."""
    match = TIKTOK_URL_PATTERN.search(text.strip())
    if not match:
        return None

    candidate = match.group(0).rstrip(_TRAILING_PUNCTUATION)
    try:
        parsed = urlsplit(candidate)
        host = (parsed.hostname or "").lower()
        if (
            host not in _ALLOWED_HOSTS
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port is not None
            or not parsed.path
        ):
            return None
        # Never let a user supplied scheme downgrade the request to plain HTTP.
        return urlunsplit(("https", host, parsed.path, parsed.query, ""))
    except ValueError:
        return None


def is_tiktok_photo_url(url: str) -> bool:
    """Проверить прямую TikTok-ссылку на фото-карусель."""
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if host in {"tiktok.com", "www.tiktok.com"}:
            return bool(_TIKTOK_PHOTO_PATH.fullmatch(parsed.path))
        return False
    except ValueError:
        return False


def is_tiktok_short_url(url: str) -> bool:
    """Проверить короткую TikTok-ссылку, которую можно передать адаптеру постов."""
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if host in {"vm.tiktok.com", "vt.tiktok.com"}:
            return bool(re.fullmatch(r"/[\w-]+/?", parsed.path))
        return host in {"tiktok.com", "www.tiktok.com"} and bool(
            re.fullmatch(r"/t/[\w-]+/?", parsed.path)
        )
    except ValueError:
        return False


def is_tiktok_slideshow_url(url: str) -> bool:
    """Проверить прямую фото-ссылку или короткую ссылку для явного режима -p."""
    return is_tiktok_photo_url(url) or is_tiktok_short_url(url)
