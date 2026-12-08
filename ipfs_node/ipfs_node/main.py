"""FastAPI-приложение узла: файлы, блоки, манифесты, пиры.

MAX_MANIFEST_CHUNKS — лимит числа блоков в манифесте.
TAGS_METADATA — группы ручек в Swagger.
"""

from __future__ import annotations

import asyncio
import logging
import os
import urllib.parse
from contextlib import asynccontextmanager
from tempfile import SpooledTemporaryFile

from fastapi import APIRouter, Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse

from . import __version__
from .assembly import IntegrityError, MissingBlockError, iter_verified_chunks
from .chunking import iter_chunks
from .cid import compute_cid, is_valid_cid
from .config import Settings, get_settings
from .manifest import ChunkRef, Manifest
from .peer_client import PeerClient
from .replication import Replicator
from .schemas import (
    FileUploadResponse,
    HealthResponse,
    ManifestSchema,
    NodeInfoResponse,
    PeerIn,
    PeerOut,
    PeerRegistryResponse,
    StatsResponse,
    StoredBlockResponse,
    StoredManifestResponse,
)
from .storage import PostgresStorage, StorageProtocol

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
)
logger = logging.getLogger("ipfs_node")

#: Верхняя граница числа блоков в одном манифесте (защита от раздутого JSON).
MAX_MANIFEST_CHUNKS = 2_000_000

TAGS_METADATA = [
    {"name": "files", "description": "Загрузка и скачивание файлов по CID"},
    {"name": "blocks", "description": "Блоки (чанки) — единица хранения"},
    {"name": "manifests", "description": "Манифесты: список блоков файла"},
    {"name": "peers", "description": "Реестр пиров и обнаружение новых реплик"},
    {"name": "replication", "description": "Служебные ручки обмена данными между узлами"},
    {"name": "info", "description": "Служебная информация и статистика"},
]


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------
def _require_cid(cid: str) -> str:
    """Проверить формат CID в пути запроса."""
    if not is_valid_cid(cid):
        raise HTTPException(
            status_code=422,
            detail="CID должен быть 64-символьной hex-строкой (SHA-256)",
        )
    return cid


def _safe_file_name(raw: str | None) -> str:
    """Оставить от имени файла только базовое имя (защита от path traversal)."""
    name = os.path.basename((raw or "").replace("\\", "/")).strip()
    return name[:255] or "file.bin"


def _content_disposition(file_name: str) -> str:
    """Заголовок для скачивания файла с поддержкой кириллицы в имени."""
    encoded = urllib.parse.quote(file_name)
    ascii_fallback = file_name.encode("ascii", "ignore").decode("ascii") or "file.bin"
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"


def _stream_file(file, chunk_size: int = 64 * 1024):
    """Читать временный файл кусками и закрыть его после передачи."""
    try:
        while True:
            piece = file.read(chunk_size)
            if not piece:
                break
            yield piece
    finally:
        file.close()


# ---------------------------------------------------------------------------
# Зависимости FastAPI
# ---------------------------------------------------------------------------
def get_storage(request: Request) -> StorageProtocol:
    """Текущее хранилище узла."""
    return request.app.state.storage


def get_replicator(request: Request) -> Replicator:
    """Репликатор узла."""
    return request.app.state.replicator


def get_app_settings(request: Request) -> Settings:
    """Настройки конкретного приложения (важно для тестов)."""
    return request.app.state.settings


# ---------------------------------------------------------------------------
# Жизненный цикл приложения
# ---------------------------------------------------------------------------
async def _connect_storage(
    storage: StorageProtocol,
    attempts: int = 10,
    delay: float = 2.0,
) -> None:
    """Подключиться к БД с повторами: PostgreSQL может подниматься чуть позже."""
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            await storage.connect()
            return
        except Exception as exc:  # noqa: BLE001 — ждём, пока БД станет доступна
            last_error = exc
            logger.warning(
                "База данных недоступна (попытка %d/%d): %s", attempt, attempts, exc
            )
            await asyncio.sleep(delay)
    raise RuntimeError("Не удалось подключиться к базе данных") from last_error


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Подключиться к БД, поднять фоновое обнаружение пиров, всё закрыть на выходе."""
    settings: Settings = app.state.settings
    storage: StorageProtocol | None = app.state.storage
    owns_storage = storage is None

    if storage is None:
        storage = PostgresStorage(settings.database_url)
        await _connect_storage(storage)
        app.state.storage = storage

    replicator = Replicator(storage, PeerClient(settings.peer_timeout), settings)
    app.state.replicator = replicator
    if settings.discovery_enabled:
        replicator.start()

    logger.info(
        "Узел %s запущен: peers=%s, chunk_size=%d",
        settings.node_id,
        settings.peer_urls,
        settings.chunk_size,
    )
    try:
        yield
    finally:
        if settings.discovery_enabled:
            await replicator.stop()
        if owns_storage:
            await storage.close()
        logger.info("Узел %s остановлен", settings.node_id)


# ---------------------------------------------------------------------------
# Ручки
# ---------------------------------------------------------------------------
router = APIRouter()


@router.put(
    "/files",
    response_model=FileUploadResponse,
    status_code=201,
    tags=["files"],
    summary="Загрузить файл",
    description=(
        "Принимает файл (multipart/form-data), режет его на блоки, считает CID "
        "каждого блока и CID манифеста, сохраняет всё в PostgreSQL и сразу "
        "отправляет копию известным пирам (push-репликация)."
    ),
    responses={413: {"description": "Файл больше MAX_UPLOAD_SIZE"}},
)
async def upload_file(
    file: UploadFile = File(..., description="Файл для загрузки"),
    storage: StorageProtocol = Depends(get_storage),
    replicator: Replicator = Depends(get_replicator),
    settings: Settings = Depends(get_app_settings),
) -> FileUploadResponse:
    """Загрузка файла и возврат его CID."""
    # Размер известен заранее — не начинаем сохранять блоки «в никуда».
    if file.size is not None and file.size > settings.max_upload_size:
        raise HTTPException(status_code=413, detail="Файл больше допустимого размера")
    file_name = _safe_file_name(file.filename)
    refs: list[ChunkRef] = []
    total = 0

    # Читаем поток чанками: файл целиком в памяти не держим.
    async for piece in iter_chunks(file.read, settings.chunk_size):
        total += len(piece)
        if total > settings.max_upload_size:
            raise HTTPException(status_code=413, detail="Файл больше допустимого размера")
        chunk_cid = compute_cid(piece)
        await storage.save_block(chunk_cid, piece)
        refs.append(ChunkRef(cid=chunk_cid, size=len(piece)))

    if not refs:
        # Пустой файл: один пустой блок, иначе манифест был бы пустым.
        empty_cid = compute_cid(b"")
        await storage.save_block(empty_cid, b"")
        refs.append(ChunkRef(cid=empty_cid, size=0))

    manifest = Manifest(
        file_name=file_name,
        size=total,
        chunk_size=settings.chunk_size,
        chunks=tuple(refs),
    )
    await storage.save_manifest(manifest.cid, manifest)
    logger.info(
        "Файл %s сохранён: cid=%s, блоков=%d, размер=%d",
        file_name,
        manifest.cid[:12],
        len(refs),
        total,
    )

    replicated_to: list[str] = []
    if settings.push_on_upload:
        replicated_to = await replicator.publish(manifest)

    return FileUploadResponse(
        cid=manifest.cid,
        file_name=file_name,
        size=total,
        chunk_size=settings.chunk_size,
        chunk_count=len(refs),
        replicated_to=replicated_to,
    )


@router.get(
    "/files/{cid}",
    tags=["files"],
    summary="Скачать файл по CID",
    response_class=StreamingResponse,
    description=(
        "Берёт манифест (локально или у пира), проверяет каждый блок по CID "
        "и отдаёт файл потоком: блоки пишутся во временный файл, поэтому "
        "память не зависит от размера файла."
    ),
    responses={
        200: {
            "description": "Содержимое файла",
            "content": {"application/octet-stream": {}},
        },
        404: {"description": "Манифест не найден ни локально, ни у пиров"},
        422: {"description": "Некорректный CID"},
        502: {"description": "Часть блоков недоступна"},
    },
)
async def download_file(
    cid: str,
    replicator: Replicator = Depends(get_replicator),
) -> StreamingResponse:
    """Сборка и потоковая отдача файла."""
    _require_cid(cid)
    document = await replicator.get_manifest(cid)
    if document is None:
        raise HTTPException(status_code=404, detail="Манифест не найден")

    try:
        manifest = Manifest.from_dict(document)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=f"Повреждённый манифест: {exc}") from exc

    # До 1 МиБ держим в памяти, дальше — во временном файле на диске.
    spool = SpooledTemporaryFile(max_size=1024 * 1024)
    try:
        async for chunk in iter_verified_chunks(manifest, replicator.get_block):
            spool.write(chunk)
        spool.seek(0)
    except MissingBlockError as exc:
        spool.close()
        raise HTTPException(
            status_code=502,
            detail=f"Блок {exc.cid} недоступен ни локально, ни у пиров",
        ) from exc
    except IntegrityError as exc:
        spool.close()
        raise HTTPException(status_code=500, detail=f"Нарушена целостность файла: {exc}") from exc
    except Exception:
        spool.close()
        raise

    return StreamingResponse(
        _stream_file(spool),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": _content_disposition(manifest.file_name),
            "X-CID": cid,
            "X-Chunk-Count": str(len(manifest.chunks)),
        },
    )


@router.get(
    "/manifests/{cid}",
    response_model=ManifestSchema,
    tags=["manifests"],
    summary="Получить манифест",
    responses={404: {"description": "Манифест не найден"}},
)
async def get_manifest_endpoint(
    cid: str,
    replicator: Replicator = Depends(get_replicator),
) -> ManifestSchema:
    """Вернуть манифест файла по CID."""
    _require_cid(cid)
    document = await replicator.get_manifest(cid)
    if document is None:
        raise HTTPException(status_code=404, detail="Манифест не найден")
    return ManifestSchema(**document)


@router.get(
    "/blocks/{cid}",
    tags=["blocks"],
    summary="Получить блок",
    response_class=Response,
    description="Отдаёт блок по CID. Если блока нет локально, узел ищет его у пиров.",
    responses={
        200: {
            "description": "Содержимое блока",
            "content": {"application/octet-stream": {}},
        },
        404: {"description": "Блок не найден"},
        422: {"description": "Некорректный CID"},
    },
)
async def get_block_endpoint(
    cid: str,
    replicator: Replicator = Depends(get_replicator),
) -> Response:
    """Отдать блок по CID (ручка для других узлов)."""
    _require_cid(cid)
    block = await replicator.get_block(cid)
    if block is None:
        raise HTTPException(status_code=404, detail="Блок не найден")
    return Response(content=block, media_type="application/octet-stream")


@router.head("/blocks/{cid}", include_in_schema=False)
async def head_block(
    cid: str,
    storage: StorageProtocol = Depends(get_storage),
) -> Response:
    """Проверить наличие блока локально (без тела ответа)."""
    _require_cid(cid)
    return Response(status_code=200 if await storage.has_block(cid) else 404)


@router.post(
    "/blocks",
    response_model=StoredBlockResponse,
    status_code=201,
    tags=["replication"],
    summary="Принять блок от пира",
    description=(
        "Служебная ручка: узел-источник присылает блок во время push-репликации. "
        "CID проверяется по содержимому — подменённый блок не сохранится."
    ),
    responses={400: {"description": "CID не совпадает с содержимым"}},
)
async def receive_block(
    request: Request,
    cid: str = Query(..., description="CID блока"),
    storage: StorageProtocol = Depends(get_storage),
    settings: Settings = Depends(get_app_settings),
) -> StoredBlockResponse:
    """Сохранить присланный пиром блок."""
    _require_cid(cid)
    body = await request.body()
    # Блок — это один чанк (последний может быть короче), поэтому лимит
    # привязан к размеру чанка, а не к размеру файла.
    max_block_size = max(settings.chunk_size * 2, 1024)
    if len(body) > max_block_size:
        raise HTTPException(
            status_code=413,
            detail=f"Блок больше допустимого размера ({max_block_size} байт)",
        )
    if compute_cid(body) != cid:
        raise HTTPException(status_code=400, detail="CID не совпадает с содержимым блока")
    created = await storage.save_block(cid, body, source="peer")
    return StoredBlockResponse(cid=cid, size=len(body), stored=created)


@router.post(
    "/manifests",
    response_model=StoredManifestResponse,
    status_code=201,
    tags=["replication"],
    summary="Принять манифест от пира",
    description="Служебная ручка: сохраняет манифест, присланный другим узлом.",
)
async def receive_manifest(
    payload: ManifestSchema,
    storage: StorageProtocol = Depends(get_storage),
) -> StoredManifestResponse:
    """Сохранить присланный пиром манифест."""
    if len(payload.chunks) > MAX_MANIFEST_CHUNKS:
        raise HTTPException(
            status_code=413,
            detail=f"Манифест содержит больше {MAX_MANIFEST_CHUNKS} блоков",
        )
    try:
        manifest = Manifest.from_dict(payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    created = await storage.save_manifest(manifest.cid, manifest)
    return StoredManifestResponse(
        cid=manifest.cid,
        chunks=len(manifest.chunks),
        stored=created,
    )


@router.post(
    "/peers",
    response_model=PeerRegistryResponse,
    tags=["peers"],
    summary="Зарегистрировать пира и получить реестр",
    description=(
        "Новая реплика при старте представляется известному пиру. Тот добавляет "
        "её в реестр, сообщает о себе и возвращает весь список известных узлов — "
        "так нода узнаёт о репликах, появившихся в сети позже неё.\n\n"
        "Если узел перезапустился с пустой базой, пиры уже считают его знакомым, "
        "поэтому при старте он присылает `request_backfill=true` — и получает "
        "всё содержимое, которое у них есть."
    ),
)
async def register_peer(
    payload: PeerIn,
    storage: StorageProtocol = Depends(get_storage),
    replicator: Replicator = Depends(get_replicator),
    settings: Settings = Depends(get_app_settings),
) -> PeerRegistryResponse:
    """Регистрация пира (обнаружение новых реплик)."""
    url = payload.advertise_url.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise HTTPException(
            status_code=422,
            detail="advertise_url должен начинаться с http:// или https://",
        )

    new_peer = False
    if url != settings.advertise_url:
        new_peer = await storage.upsert_peer(url, payload.node_id)
        if new_peer:
            logger.info("Зарегистрирован новый пир: %s (%s)", url, payload.node_id)
            # Знакомимся в ответ, чтобы пир тоже начал с нами работать.
            await replicator.greet(url)
        if new_peer or payload.request_backfill:
            # Новому пиру — знакомство и данные. Перезапустившемуся узлу пиры
            # уже знакомы, поэтому он присылает request_backfill и получает
            # содержимое по явной просьбе.
            replicator.schedule_backfill(url)

    peers = await storage.list_peers()
    if not any(peer["url"] == settings.advertise_url for peer in peers):
        peers.append(
            {
                "url": settings.advertise_url,
                "node_id": settings.node_id,
                "online": True,
                "last_seen": None,
            }
        )
    return PeerRegistryResponse(
        peers=[PeerOut(**peer) for peer in peers],
        new_peer=new_peer,
    )


@router.get(
    "/peers",
    response_model=list[PeerOut],
    tags=["peers"],
    summary="Список известных пиров",
)
async def list_peers(storage: StorageProtocol = Depends(get_storage)) -> list[PeerOut]:
    """Вернуть реестр пиров."""
    return [PeerOut(**peer) for peer in await storage.list_peers()]


@router.get(
    "/health",
    response_model=HealthResponse,
    tags=["info"],
    summary="Проверка живости",
    responses={503: {"description": "База данных недоступна"}},
)
async def health(
    request: Request,
    settings: Settings = Depends(get_app_settings),
    storage: StorageProtocol = Depends(get_storage),
) -> HealthResponse:
    """Health-check для docker compose и мониторинга."""
    if not await storage.ping():
        raise HTTPException(status_code=503, detail="База данных недоступна")
    replicator: Replicator = request.app.state.replicator
    return HealthResponse(
        status="ok",
        node_id=settings.node_id,
        version=__version__,
        database=True,
        peers_online=await replicator.peers_online(),
    )


@router.get(
    "/stats",
    response_model=StatsResponse,
    tags=["info"],
    summary="Статистика хранилища",
)
async def stats(storage: StorageProtocol = Depends(get_storage)) -> StatsResponse:
    """Счётчики блоков, манифестов и пиров."""
    return StatsResponse(**await storage.stats())


@router.get(
    "/",
    response_model=NodeInfoResponse,
    tags=["info"],
    summary="Информация об узле",
)
async def root(settings: Settings = Depends(get_app_settings)) -> NodeInfoResponse:
    """Корень: краткая информация и ссылка на Swagger."""
    return NodeInfoResponse(
        node_id=settings.node_id,
        advertise_url=settings.advertise_url,
        chunk_size=settings.chunk_size,
        peers=settings.peer_urls,
        docs="/docs",
    )


# ---------------------------------------------------------------------------
# Фабрика приложения
# ---------------------------------------------------------------------------
def create_app(
    settings: Settings | None = None,
    storage: StorageProtocol | None = None,
) -> FastAPI:
    """Создать приложение."""
    app_settings = settings or get_settings()
    application = FastAPI(
        title="mini-IPFS node",
        version=__version__,
        summary="Узел упрощённого IPFS-хранилища",
        description=(
            "Реализация IPFS-подобного хранилища.\n\n"
            "**Как это работает**\n\n"
            "1. Файл режется на блоки фиксированного размера.\n"
            "2. CID блока — SHA-256 от его содержимого.\n"
            "3. Манифест хранит список CID блоков; CID файла = CID манифеста.\n"
            "4. Недостающие блоки узел забирает у пиров по HTTP и сохраняет у себя.\n"
            "5. После загрузки файл сразу рассылается известным пирам "
            "(push-репликация), поэтому его можно скачать с любой живой реплики.\n\n"
            "Документация: `/docs` (Swagger UI), `/redoc`, `/openapi.json`."
        ),
        lifespan=lifespan,
        openapi_tags=TAGS_METADATA,
    )
    application.state.settings = app_settings
    application.state.storage = storage
    application.include_router(router)
    return application


# Точка входа для uvicorn: ``uvicorn ipfs_node.main:app``.
app = create_app()
