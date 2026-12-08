"""Настройки узла из переменных окружения.

peer_urls — список bootstrap-пиров из IPFS_PEER; chunk_size — размер
чанка; discovery_interval — период опроса сети.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Настройки узла мини-IPFS."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- идентификация узла -------------------------------------------------
    #: Имя узла; используется в реестре пиров и в /health.
    node_id: str = "node-local"
    #: URL, по которому другие узлы обращаются к нам (внутри docker-сети).
    advertise_url: str = "http://127.0.0.1:8000"

    # --- сеть ---------------------------------------------------------------
    #: Bootstrap-пиры через запятую (переменная IPFS_PEER).
    ipfs_peer: str = ""
    #: Таймаут HTTP-запроса к пиру, секунды.
    peer_timeout: float = Field(default=5.0, gt=0)
    #: Период фонового опроса сети (обнаружение новых реплик), секунды.
    discovery_interval: float = Field(default=10.0, gt=0)
    #: Сколько раз при старте повторять приветствие, если пиры не ответили.
    startup_sync_attempts: int = Field(default=10, ge=1)
    #: Пауза между повторными приветствиями при старте, секунды.
    startup_sync_retry_delay: float = Field(default=3.0, ge=0)
    #: Включать фоновое обнаружение пиров (в тестах выключается).
    discovery_enabled: bool = True
    #: Пушить файл всем известным пирам сразу после загрузки.
    push_on_upload: bool = True
    #: Догонять нового пира содержимым хранилища (backfill).
    backfill_on_discovery: bool = True
    #: Максимум манифестов при backfill (защита от лавины запросов).
    backfill_max_manifests: int = 500

    # --- хранилище ----------------------------------------------------------
    #: DSN PostgreSQL (asyncpg).
    database_url: str = "postgresql://ipfs:ipfs@localhost:5432/ipfs"
    #: Размер чанка в байтах. Меняется только для новых загрузок: размер
    #: записан в манифесте, поэтому старые файлы продолжают читаться.
    chunk_size: int = Field(default=256 * 1024, gt=0)
    #: Максимальный размер загружаемого файла, байт.
    max_upload_size: int = Field(default=512 * 1024 * 1024, gt=0)

    @field_validator("advertise_url")
    @classmethod
    def _normalise_advertise_url(cls, value: str) -> str:
        """Убрать завершающий слэш, чтобы URL сравнивались корректно."""
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("ADVERTISE_URL должен начинаться с http:// или https://")
        return value

    @property
    def peer_urls(self) -> list[str]:
        """Список bootstrap-пиров из ``IPFS_PEER`` (без себя и дублей)."""
        result: list[str] = []
        seen = {self.advertise_url}
        for raw in self.ipfs_peer.split(","):
            url = raw.strip().rstrip("/")
            if url and url not in seen:
                seen.add(url)
                result.append(url)
        return result


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Настройки, прочитанные один раз за процесс."""
    return Settings()
