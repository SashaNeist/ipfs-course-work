"""Настройки uploader из переменных окружения.

node_urls — основной узел и резервные; output_dir — каталог архива.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Настройки uploader-сервиса."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    #: Основной узел, на который загружаем файлы.
    node_url: str = "http://127.0.0.1:8000"
    #: Резервные узлы через запятую (если основной недоступен).
    fallback_node_urls: str = ""
    #: Куда складывать сгенерированные файлы (docker-volume).
    output_dir: Path = Path("/data/generated")
    #: Таймаут запроса к узлу, секунды.
    request_timeout: float = Field(default=30.0, gt=0)

    @field_validator("node_url")
    @classmethod
    def _normalise_node_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("NODE_URL должен начинаться с http:// или https://")
        return value

    @property
    def node_urls(self) -> list[str]:
        """Основной узел + резервные (без дублей)."""
        urls = [self.node_url]
        for raw in self.fallback_node_urls.split(","):
            url = raw.strip().rstrip("/")
            if url and url not in urls:
                urls.append(url)
        return urls


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Настройки, прочитанные один раз за процесс."""
    return Settings()
