"""FastAPI-приложение uploader: генерация, загрузка, локальный архив.

MAX_UPLOAD_BYTES — лимит входящего файла (100 МиБ).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import mimetypes
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import __version__
from .config import Settings, get_settings
from .generator import ArtifactKind, GeneratedArtifact, generate_artifact
from .node_client import NodeClient, NodeUnavailableError

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)
logger = logging.getLogger("uploader")

#: Ограничение на размер загружаемого пользователем файла (100 МиБ).
MAX_UPLOAD_BYTES = 100 * 1024 * 1024

TAGS_METADATA = [
    {"name": "upload", "description": "Генерация и отправка файлов в IPFS"},
    {"name": "generated", "description": "Локальный архив сгенерированных файлов"},
    {"name": "info", "description": "Состояние сервиса"},
]


class UploadResponse(BaseModel):
    """Результат генерации и загрузки."""

    cid: str = Field(..., description="CID файла в мини-IPFS")
    file_name: str = Field(..., description="Имя файла")
    size: int = Field(..., ge=0, description="Размер файла в байтах")
    sha256: str = Field(..., description="SHA-256 содержимого файла")
    kind: str = Field(..., description="image / audio / file")
    seed: int = Field(..., ge=0, description="Использованное зерно генератора")
    node_url: str = Field(..., description="Узел, принявший файл")
    chunk_count: int = Field(..., ge=1, description="Сколько блоков получилось")
    replicated_to: list[str] = Field(default_factory=list, description="Пиры, куда узел сразу разослал файл")
    download_url: str = Field(..., description="Ссылка на скачивание с узла")
    local_path: str | None = Field(default=None, description="Путь к локальной копии (если persist=true)")


class GeneratedFileOut(BaseModel):
    """Файл в локальном архиве."""

    name: str
    size: int
    modified_at: str


class HealthResponse(BaseModel):
    """Состояние uploader-сервиса."""

    status: str
    version: str
    node_urls: list[str]
    node_online: bool
    node_url: str | None = None


class InfoResponse(BaseModel):
    """Информация о сервисе."""

    service: str
    version: str
    node_urls: list[str]
    output_dir: str
    docs: str


def get_node_client(request: Request) -> NodeClient:
    """HTTP-клиент узлов."""
    return request.app.state.node_client


def get_app_settings(request: Request) -> Settings:
    """Настройки приложения."""
    return request.app.state.settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Создать HTTP-клиент и каталог для файлов."""
    settings: Settings = app.state.settings
    app.state.node_client = NodeClient(settings.node_urls, settings.request_timeout)
    await asyncio.to_thread(settings.output_dir.mkdir, parents=True, exist_ok=True)
    logger.info("Uploader запущен: nodes=%s, output=%s", settings.node_urls, settings.output_dir)
    try:
        yield
    finally:
        await app.state.node_client.aclose()
        logger.info("Uploader остановлен")


router = APIRouter()


def _normalise_node_url(node_url: str | None) -> str | None:
    """Проверить и нормализовать адрес узла из query-параметра."""
    if node_url is None:
        return None
    url = node_url.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise HTTPException(
            status_code=422,
            detail="node_url должен начинаться с http:// или https://",
        )
    return url


async def _persist(content: bytes, file_name: str, settings: Settings, persist: bool) -> str | None:
    """Сохранить копию файла в локальный каталог."""
    if not persist:
        return None
    # Только базовое имя: имя от клиента не должно выводить запись за каталог.
    safe_name = Path(file_name).name or "file.bin"
    path = settings.output_dir / safe_name
    await asyncio.to_thread(path.write_bytes, content)
    return str(path)


async def _upload_artifact(
    artifact: GeneratedArtifact,
    *,
    seed: int,
    kind: str,
    persist: bool,
    node_url: str | None,
    settings: Settings,
    client: NodeClient,
) -> UploadResponse:
    """Отправить готовый файл на узел и собрать ответ."""
    targets = [_normalise_node_url(node_url)] if node_url else None
    try:
        result = await client.upload(
            artifact.file_name,
            artifact.content,
            artifact.content_type,
            node_urls=targets,
        )
    except NodeUnavailableError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    local_path = await _persist(artifact.content, artifact.file_name, settings, persist)
    logger.info(
        "Файл %s (%d байт) загружен на %s: cid=%s",
        artifact.file_name,
        artifact.size,
        result.node_url,
        result.cid[:12],
    )
    return UploadResponse(
        cid=result.cid,
        file_name=artifact.file_name,
        size=artifact.size,
        sha256=hashlib.sha256(artifact.content).hexdigest(),
        kind=kind,
        seed=seed,
        node_url=result.node_url,
        chunk_count=result.chunk_count,
        replicated_to=list(result.replicated_to),
        download_url=f"{result.node_url}/files/{result.cid}",
        local_path=local_path,
    )


@router.post(
    "/upload/generate",
    response_model=UploadResponse,
    status_code=201,
    tags=["upload"],
    summary="Сгенерировать файл и загрузить его в мини-IPFS",
    description=(
        "Генерирует картинку (процедурная графика, PNG) или звук (WAV-арпеджио), "
        "отправляет файл на узел и возвращает CID. При одинаковом `seed` "
        "получается одинаковый файл и, значит, одинаковый CID."
    ),
    responses={502: {"description": "Ни один узел не принял файл"}},
)
async def upload_generated(
    kind: ArtifactKind = Query("image", description="Что генерировать: image или audio"),
    width: int = Query(800, ge=16, le=4096, description="Ширина картинки"),
    height: int = Query(600, ge=16, le=4096, description="Высота картинки"),
    duration: float = Query(2.0, ge=0.1, le=30.0, description="Длительность звука, сек"),
    seed: int | None = Query(None, ge=0, le=2**32 - 1, description="Зерно генератора (пусто — случайное)"),
    persist: bool = Query(True, description="Сохранить копию в локальный каталог"),
    node_url: str | None = Query(None, description="Загрузить на конкретный узел (по умолчанию — первый живой)"),
    settings: Settings = Depends(get_app_settings),
    client: NodeClient = Depends(get_node_client),
) -> UploadResponse:
    """Сгенерировать артефакт и загрузить его."""
    actual_seed = seed if seed is not None else secrets.randbits(32)
    try:
        artifact = await asyncio.to_thread(
            generate_artifact,
            kind,
            width=width,
            height=height,
            duration=duration,
            seed=actual_seed,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return await _upload_artifact(
        artifact,
        seed=actual_seed,
        kind=artifact.kind,
        persist=persist,
        node_url=node_url,
        settings=settings,
        client=client,
    )


@router.post(
    "/upload/file",
    response_model=UploadResponse,
    status_code=201,
    tags=["upload"],
    summary="Загрузить свой файл в мини-IPFS",
    responses={413: {"description": "Файл больше 100 МиБ"}},
)
async def upload_file(
    file: UploadFile = File(..., description="Произвольный файл"),
    persist: bool = Query(False),
    node_url: str | None = Query(None),
    settings: Settings = Depends(get_app_settings),
    client: NodeClient = Depends(get_node_client),
) -> UploadResponse:
    """Загрузить пользовательский файл через узел."""
    if file.size is not None and file.size > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Файл больше 100 МиБ")
    # Имя от клиента используем только как базовое (защита от path traversal).
    file_name = Path(file.filename or "upload.bin").name or "upload.bin"
    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Файл больше 100 МиБ")
    artifact = GeneratedArtifact(
        kind="file",
        file_name=file_name,
        content=content,
        content_type=file.content_type or "application/octet-stream",
    )
    return await _upload_artifact(
        artifact,
        seed=0,
        kind="file",
        persist=persist,
        node_url=node_url,
        settings=settings,
        client=client,
    )


@router.get(
    "/generated",
    response_model=list[GeneratedFileOut],
    tags=["generated"],
    summary="Локальный архив сгенерированных файлов",
)
async def list_generated(settings: Settings = Depends(get_app_settings)) -> list[GeneratedFileOut]:
    """Список файлов, сохранённых uploader-ом."""

    def _scan() -> list[GeneratedFileOut]:
        if not settings.output_dir.exists():
            return []
        files: list[GeneratedFileOut] = []
        for entry in sorted(settings.output_dir.iterdir()):
            if entry.is_file():
                stat = entry.stat()
                files.append(
                    GeneratedFileOut(
                        name=entry.name,
                        size=stat.st_size,
                        modified_at=datetime.fromtimestamp(stat.st_mtime).isoformat(
                            timespec="seconds"
                        ),
                    )
                )
        return files

    return await asyncio.to_thread(_scan)


@router.get(
    "/generated/{name}",
    tags=["generated"],
    summary="Скачать файл из локального архива",
    responses={404: {"description": "Файл не найден"}},
)
async def download_generated(
    name: str,
    settings: Settings = Depends(get_app_settings),
) -> FileResponse:
    """Отдать сохранённый файл (защита от path traversal)."""
    base = settings.output_dir.resolve()
    target = (base / name).resolve()
    if target.parent != base or not target.is_file():
        raise HTTPException(status_code=404, detail="Файл не найден")
    media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return FileResponse(path=target, media_type=media_type, filename=target.name)


@router.get(
    "/health",
    response_model=HealthResponse,
    tags=["info"],
    summary="Состояние uploader-сервиса",
)
async def health(
    settings: Settings = Depends(get_app_settings),
    client: NodeClient = Depends(get_node_client),
) -> HealthResponse:
    """Проверить, доступен ли хотя бы один узел."""
    node_url, _ = await client.first_available()
    return HealthResponse(
        status="ok" if node_url else "degraded",
        version=__version__,
        node_urls=settings.node_urls,
        node_online=node_url is not None,
        node_url=node_url,
    )


@router.get("/", response_model=InfoResponse, tags=["info"], summary="Информация о сервисе")
async def root(settings: Settings = Depends(get_app_settings)) -> InfoResponse:
    """Корень сервиса."""
    return InfoResponse(
        service="mini-ipfs uploader",
        version=__version__,
        node_urls=settings.node_urls,
        output_dir=str(settings.output_dir),
        docs="/docs",
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    """Создать приложение uploader-а."""
    app_settings = settings or get_settings()
    application = FastAPI(
        title="mini-IPFS uploader",
        version=__version__,
        summary="Генератор файлов и клиент мини-IPFS",
        description=(
            "Сервис генерирует файл (PNG-картинку или WAV-звук) и загружает его "
            "в мини-IPFS через `PUT /files`, после чего возвращает CID.\n\n"
            "Документация: `/docs`."
        ),
        lifespan=lifespan,
        openapi_tags=TAGS_METADATA,
    )
    application.state.settings = app_settings
    application.include_router(router)
    return application


# Точка входа для uvicorn: ``uvicorn uploader.main:app``.
app = create_app()
