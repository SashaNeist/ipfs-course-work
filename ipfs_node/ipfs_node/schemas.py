"""Pydantic-модели запросов и ответов.

Используются для валидации и для описаний в OpenAPI/Swagger.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ChunkRefSchema(BaseModel):
    """Ссылка на блок в манифесте."""

    cid: str = Field(
        ...,
        description="CID блока: SHA-256 содержимого в hex",
        examples=["e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"],
    )
    size: int = Field(..., ge=0, description="Размер блока в байтах")


class ManifestSchema(BaseModel):
    """Манифест файла (ответ ``GET /manifests/{cid}``)."""

    version: int = Field(default=1, ge=1, description="Версия формата манифеста")
    file_name: str = Field(..., description="Имя файла")
    size: int = Field(..., ge=0, description="Размер файла в байтах")
    chunk_size: int = Field(..., gt=0, description="Размер чанка при загрузке")
    chunks: list[ChunkRefSchema] = Field(..., description="Блоки в порядке склейки")


class FileUploadResponse(BaseModel):
    """Результат загрузки файла."""

    cid: str = Field(..., description="CID файла (он же CID манифеста)")
    file_name: str = Field(..., description="Имя файла")
    size: int = Field(..., ge=0, description="Размер файла в байтах")
    chunk_size: int = Field(..., gt=0, description="Размер чанка")
    chunk_count: int = Field(..., ge=1, description="Количество блоков")
    replicated_to: list[str] = Field(
        default_factory=list,
        description="Пиры, которым файл отправлен сразу после загрузки",
    )


class HealthResponse(BaseModel):
    """Состояние узла."""

    status: str = Field(default="ok", description="ok / degraded")
    node_id: str = Field(..., description="Имя узла")
    version: str = Field(..., description="Версия сервиса")
    database: bool = Field(..., description="База данных доступна")
    peers_online: int = Field(default=0, ge=0, description="Доступных пиров")


class PeerIn(BaseModel):
    """Регистрация пира (используется при обнаружении реплик)."""

    node_id: str = Field(..., min_length=1, max_length=128, description="Имя узла")
    advertise_url: str = Field(
        ...,
        min_length=1,
        description="URL, по которому узел доступен другим (например, http://ipfs-node-2:8000)",
        examples=["http://ipfs-node-2:8000"],
    )
    request_backfill: bool = Field(
        default=False,
        description=(
            "Попросить пира прислать всё, что у него есть. Узел выставляет флаг "
            "при старте: если он перезапустился с пустой базой, пиры уже считают "
            "его знакомым и без явной просьбы данные не пришлют."
        ),
    )


class PeerOut(BaseModel):
    """Пир в реестре."""

    url: str = Field(..., description="Адрес узла")
    node_id: str = Field(..., description="Имя узла")
    online: bool = Field(..., description="Последняя проверка доступности")
    last_seen: str | None = Field(default=None, description="Время последнего успешного контакта")


class PeerRegistryResponse(BaseModel):
    """Ответ на регистрацию пира: весь известный реестр."""

    peers: list[PeerOut] = Field(default_factory=list, description="Известные пиры")
    new_peer: bool = Field(default=False, description="Пир зарегистрировался впервые")


class StatsResponse(BaseModel):
    """Статистика хранилища."""

    blocks: int = Field(..., ge=0, description="Количество блоков")
    manifests: int = Field(..., ge=0, description="Количество манифестов")
    bytes_stored: int = Field(..., ge=0, description="Суммарный объём блоков")
    peers: int = Field(..., ge=0, description="Количество известных пиров")


class NodeInfoResponse(BaseModel):
    """Информация об узле (корень ``/``)."""

    node_id: str = Field(..., description="Имя узла")
    advertise_url: str = Field(..., description="Адрес узла для пиров")
    chunk_size: int = Field(..., gt=0, description="Текущий размер чанка")
    peers: list[str] = Field(default_factory=list, description="Bootstrap-пиры из IPFS_PEER")
    docs: str = Field(default="/docs", description="Ссылка на Swagger UI")


class StoredBlockResponse(BaseModel):
    """Ответ на приём блока от пира."""

    cid: str = Field(..., description="CID принятого блока")
    size: int = Field(..., ge=0, description="Размер блока")
    stored: bool = Field(..., description="True, если блок новый для этого узла")


class StoredManifestResponse(BaseModel):
    """Ответ на приём манифеста от пира."""

    cid: str = Field(..., description="CID принятого манифеста")
    chunks: int = Field(..., ge=1, description="Количество блоков в манифесте")
    stored: bool = Field(..., description="True, если манифест новый")
