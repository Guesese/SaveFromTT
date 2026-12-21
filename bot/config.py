"""Загрузка конфигурации из .env."""

from dataclasses import dataclass
from os import getenv
from pathlib import Path

from dotenv import load_dotenv

# Загружаем .env из корня проекта
_env_path = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(_env_path)


@dataclass(frozen=True, slots=True)
class Config:
    """Конфигурация бота."""

    bot_token: str
    storage_chat_id: int

    def validate(self) -> None:
        if not self.bot_token:
            raise ValueError("BOT_TOKEN не задан в .env")
        if not self.storage_chat_id:
            raise ValueError("STORAGE_CHAT_ID не задан в .env")


def load_config() -> Config:
    """Загрузить и провалидировать конфигурацию."""
    config = Config(
        bot_token=getenv("BOT_TOKEN", ""),
        storage_chat_id=int(getenv("STORAGE_CHAT_ID", "0")),
    )
    config.validate()
    return config
