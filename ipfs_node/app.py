"""Мини-IPFS: блоки, манифесты и репликация между узлами."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import urllib.parse
from contextlib import asynccontextmanager, suppress
from tempfile import SpooledTemporaryFile

import asyncpg
import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import Response, StreamingResponse

CHUNK_SIZE = int(os.getenv("CHUNK_SIZE", "262144"))
NODE_ID = os.getenv("NODE_ID", "node")
ADVERTISE_URL = os.getenv("ADVERTISE_URL", "http://127.0.0.1:8000").rstrip("/")
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://ipfs:ipfs@localhost:5432/ipfs")
PEER_TIMEOUT = float(os.getenv("PEER_TIMEOUT", "5"))
DISCOVERY_INTERVAL = float(os.getenv("DISCOVERY_INTERVAL", "10"))
#: 0 — отдавать новому пиру все манифесты, иначе только первые N.
BACKFILL_LIMIT = max(0, int(os.getenv("BACKFILL_LIMIT", "0")))
BOOTSTRAP = [url.strip().rstrip("/") for url in os.getenv("IPFS_PEER", "").split(",") if url.strip()]

SCHEMA = """
CREATE TABLE IF NOT EXISTS blocks (cid TEXT PRIMARY KEY, size BIGINT NOT NULL, data BYTEA NOT NULL);
CREATE TABLE IF NOT EXISTS manifests (cid TEXT PRIMARY KEY, document JSONB NOT NULL);
CREATE TABLE IF NOT EXISTS peers (url TEXT PRIMARY KEY, node_id TEXT NOT NULL, online BOOLEAN NOT NULL DEFAULT TRUE);
"""

pool: asyncpg.Pool
client: httpx.AsyncClient
tasks: set[asyncio.Task] = set()
log = logging.getLogger("ipfs")


def cid(data: bytes) -> str:
    """CID блока или манифеста: SHA-256 в hex."""
    return hashlib.sha256(data).hexdigest()


def split_chunks(data: bytes, size: int = CHUNK_SIZE) -> list[bytes]:
    """Порезать файл на чанки; пустой файл даёт один пустой чанк."""
    if size <= 0:
        raise ValueError("размер чанка должен быть положительным")
    return [data[i : i + size] for i in range(0, len(data), size)] or [b""]


def manifest_bytes(document: dict) -> bytes:
    """Канонический JSON манифеста (без пробелов, ключи отсортированы)."""
    return json.dumps(document, separators=(",", ":"), sort_keys=True).encode()


def manifest_cid(document: dict) -> str:
    """CID манифеста — SHA-256 от его канонического JSON."""
    return cid(manifest_bytes(document))


def content_disposition(name: str) -> str:
    """Имя файла для скачивания, в том числе с кириллицей."""
    encoded = urllib.parse.quote(name)
    ascii_name = name.encode("ascii", "ignore").decode() or "file"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"


async def save_block(block_cid: str, data: bytes) -> None:
    """Сохранить блок; повторная вставка не создаёт дубликат."""
    await pool.execute(
        "INSERT INTO blocks(cid, size, data) VALUES($1, $2, $3) ON CONFLICT DO NOTHING",
        block_cid,
        len(data),
        data,
    )


async def load_block(block_cid: str) -> bytes | None:
    """Прочитать блок по CID."""
    return await pool.fetchval("SELECT data FROM blocks WHERE cid = $1", block_cid)


async def save_manifest(cid: str, document: dict) -> None:
    """Сохранить манифест; повторная вставка не создаёт дубликат."""
    await pool.execute(
        "INSERT INTO manifests(cid, document) VALUES($1, $2::jsonb) ON CONFLICT DO NOTHING",
        cid,
        json.dumps(document),
    )


async def load_manifest(document_cid: str) -> dict | None:
    """Прочитать манифест по CID."""
    raw = await pool.fetchval("SELECT document FROM manifests WHERE cid = $1", document_cid)
    return json.loads(raw) if raw else None


async def save_peer(url: str, node_id: str) -> bool:
    """Сохранить пира; True, если он появился впервые."""
    row = await pool.fetchrow(
        "INSERT INTO peers(url, node_id, online) VALUES($1, $2, TRUE) "
        "ON CONFLICT(url) DO UPDATE SET online = TRUE RETURNING (xmax = 0) AS new",
        url,
        node_id,
    )
    return bool(row["new"])


async def list_peers() -> list[dict]:
    """Реестр пиров; живые идут первыми."""
    rows = await pool.fetch("SELECT url, node_id, online FROM peers ORDER BY online DESC, url")
    return [dict(row) for row in rows]


async def peer_call(method: str, url: str, data: bytes | None = None, json_body=None) -> httpx.Response | None:
    """Запрос к пиру через общий клиент; None при сетевой ошибке."""
    try:
        return await client.request(method, url, content=data, json=json_body)
    except httpx.HTTPError:
        return None


async def fetch_block(block_cid: str) -> bytes | None:
    """Блок локально или у пира; полученное сохраняется после проверки."""
    local = await load_block(block_cid)
    if local is not None:
        return local
    for peer in await list_peers():
        response = await peer_call("GET", f"{peer['url']}/blocks/{block_cid}")
        if response and response.status_code == 200 and cid(response.content) == block_cid:
            await save_block(block_cid, response.content)
            return response.content
    return None


async def fetch_manifest(document_cid: str) -> dict | None:
    """Манифест локально или у пира."""
    local = await load_manifest(document_cid)
    if local is not None:
        return local
    for peer in await list_peers():
        response = await peer_call("GET", f"{peer['url']}/manifests/{document_cid}")
        if response and response.status_code == 200:
            document = response.json()
            if manifest_cid(document) == document_cid:
                await save_manifest(document_cid, document)
                return document
    return None


async def sync_peer(peer_url: str, manifest_cid: str | None = None) -> bool:
    """Отдать пиру один манифест или все: блоки, затем манифест."""
    if manifest_cid:
        document = await load_manifest(manifest_cid)
        if document is None:
            return False
        items = [(manifest_cid, document)]
    else:
        query = "SELECT cid, document FROM manifests ORDER BY cid"
        rows = await pool.fetch(query + " LIMIT $1", BACKFILL_LIMIT) if BACKFILL_LIMIT else await pool.fetch(query)
        items = [
            (row["cid"], json.loads(row["document"]) if isinstance(row["document"], str) else row["document"])
            for row in rows
        ]
    for item_cid, document in items:
        for block_cid in document["chunks"]:
            data = await load_block(block_cid)
            if data is None:
                return False
            response = await peer_call("PUT", f"{peer_url}/blocks/{block_cid}", data=data)
            if response is None or response.status_code >= 400:
                return False
        response = await peer_call("PUT", f"{peer_url}/manifests/{item_cid}", json_body=document)
        if response is None or response.status_code >= 400:
            return False
    return True


def spawn(coro) -> None:
    """Запустить фоновую задачу и перехватить её исключение."""
    task = asyncio.create_task(coro)
    tasks.add(task)
    task.add_done_callback(_task_done)


def _task_done(task: asyncio.Task) -> None:
    """Убрать задачу из набора и залогировать падение."""
    tasks.discard(task)
    if not task.cancelled() and task.exception():
        log.warning("фоновая задача упала: %r", task.exception())


async def remember(registry: list[dict]) -> None:
    """Сохранить полученных пиров; новым — backfill и приветствие."""
    for item in registry:
        url = str(item.get("url", "")).rstrip("/")
        if not url or url == ADVERTISE_URL:
            continue
        if await save_peer(url, str(item.get("node_id", "peer"))):
            spawn(sync_peer(url))
            spawn(announce(url))


async def announce(peer_url: str, request_backfill: bool = False) -> None:
    """Представиться пиру и запомнить его реестр."""
    response = await peer_call(
        "POST",
        f"{peer_url}/peers",
        json_body={"node_id": NODE_ID, "advertise_url": ADVERTISE_URL, "request_backfill": request_backfill},
    )
    if response and response.status_code == 200:
        await remember(response.json().get("peers", []))


async def has_manifests() -> bool:
    """Есть ли у ноды хотя бы один манифест."""
    return bool(await pool.fetchval("SELECT EXISTS(SELECT 1 FROM manifests)"))


async def discovery() -> None:
    """Представиться пирам и далее опрашивать сеть."""
    needs = not await has_manifests()
    for url in BOOTSTRAP:
        await announce(url, request_backfill=needs)
    for peer in await list_peers():
        await announce(peer["url"], request_backfill=needs)
    while True:
        await asyncio.sleep(DISCOVERY_INTERVAL)
        needs = not await has_manifests()
        for url in BOOTSTRAP:
            await announce(url, request_backfill=needs)
        for peer in await list_peers():
            response = await peer_call("GET", f"{peer['url']}/health")
            await pool.execute(
                "UPDATE peers SET online = $2 WHERE url = $1",
                peer["url"],
                bool(response and response.status_code == 200),
            )
            await announce(peer["url"], request_backfill=needs)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Открыть пул и клиента, запустить discovery; закрыть при остановке."""
    global pool, client
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=4)
    client = httpx.AsyncClient(timeout=PEER_TIMEOUT)
    async with pool.acquire() as connection:
        await connection.execute(SCHEMA)
    task = asyncio.create_task(discovery())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        await client.aclose()
        await pool.close()


app = FastAPI(title="mini-IPFS node", lifespan=lifespan)


async def manifest_or_404(document_cid: str) -> dict:
    """Манифест или 404."""
    document = await fetch_manifest(document_cid)
    if document is None:
        raise HTTPException(404, "манифест не найден")
    return document


async def block_or_404(block_cid: str) -> bytes:
    """Блок или 404."""
    data = await fetch_block(block_cid)
    if data is None:
        raise HTTPException(404, "блок не найден")
    return data


@app.get("/health")
async def health() -> dict:
    """Статус узла и число живых пиров."""
    peers = await list_peers()
    return {"status": "ok", "node_id": NODE_ID, "peers_online": sum(p["online"] for p in peers)}


@app.put("/files", status_code=201)
async def upload_file(file: UploadFile = File(...)) -> dict:
    """Загрузить файл: чанки, CID, манифест и рассылка пирам."""
    chunks = split_chunks(await file.read())
    block_cids = []
    for piece in chunks:
        block_cids.append(cid(piece))
        await save_block(block_cids[-1], piece)
    document = {"chunks": block_cids, "name": file.filename or "file"}
    document_cid = manifest_cid(document)
    await save_manifest(document_cid, document)
    replicated = [peer["url"] for peer in await list_peers() if await sync_peer(peer["url"], document_cid)]
    return {"cid": document_cid, "size": sum(map(len, chunks)), "chunks": len(chunks), "replicated_to": replicated}


@app.get("/files/{document_cid}")
async def download_file(document_cid: str):
    """Собрать файл из блоков и отдать потоком."""
    document = await manifest_or_404(document_cid)
    spool = SpooledTemporaryFile(max_size=1024 * 1024)
    try:
        for block_cid in document["chunks"]:
            data = await fetch_block(block_cid)
            if data is None:
                raise HTTPException(502, f"блок {block_cid} недоступен")
            spool.write(data)
        spool.seek(0)
    except HTTPException:
        spool.close()
        raise
    return StreamingResponse(
        iter_spool(spool),
        media_type="application/octet-stream",
        headers={"Content-Disposition": content_disposition(document.get("name", "file"))},
    )


def iter_spool(file, size: int = 65536):
    """Читать временный файл кусками и закрыть его в конце."""
    try:
        while piece := file.read(size):
            yield piece
    finally:
        file.close()


@app.get("/manifests/{document_cid}")
async def get_manifest(document_cid: str) -> dict:
    """Манифест по CID."""
    return await manifest_or_404(document_cid)


@app.get("/blocks/{block_cid}")
async def get_block(block_cid: str):
    """Блок по CID."""
    return Response(await block_or_404(block_cid), media_type="application/octet-stream")


@app.put("/blocks/{block_cid}", status_code=204)
async def put_block(block_cid: str, request: Request) -> None:
    """Принять блок от пира после проверки CID."""
    data = await request.body()
    if cid(data) != block_cid:
        raise HTTPException(400, "CID не совпадает с содержимым")
    await save_block(block_cid, data)


@app.put("/manifests/{document_cid}", status_code=204)
async def put_manifest(document_cid: str, request: Request) -> None:
    """Принять манифест от пира после проверки CID."""
    document = await request.json()
    if manifest_cid(document) != document_cid:
        raise HTTPException(400, "CID не совпадает с манифестом")
    await save_manifest(document_cid, document)


@app.post("/peers")
async def register_peer(request: Request) -> dict:
    """Принять пира, при необходимости догнать его и вернуть реестр."""
    payload = await request.json()
    url = str(payload.get("advertise_url", "")).rstrip("/")
    if url and url != ADVERTISE_URL:
        is_new = await save_peer(url, str(payload.get("node_id", "peer")))
        if is_new or payload.get("request_backfill"):
            spawn(sync_peer(url))
    peers = await list_peers()
    peers.append({"url": ADVERTISE_URL, "node_id": NODE_ID, "online": True})
    return {"peers": peers}


@app.get("/peers")
async def peers() -> list[dict]:
    """Реестр пиров."""
    return await list_peers()
