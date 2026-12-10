"""Мини-IPFS: блоки, манифесты и репликация между узлами."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import urllib.parse
from contextlib import asynccontextmanager, suppress

import asyncpg
import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import Response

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


# Считает SHA-256 содержимого; принимает bytes, возвращает hex-строку.
def cid(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Режет данные на чанки; принимает bytes и размер, возвращает список кусков.
def split_chunks(data: bytes, size: int = CHUNK_SIZE) -> list[bytes]:
    if size <= 0:
        raise ValueError("размер чанка должен быть положительным")
    return [data[i : i + size] for i in range(0, len(data), size)] or [b""]


# Сериализует манифест канонически; принимает dict, возвращает bytes.
def manifest_bytes(document: dict) -> bytes:
    return json.dumps(document, separators=(",", ":"), sort_keys=True).encode()


# Считает CID манифеста; принимает dict, возвращает hex-строку.
def manifest_cid(document: dict) -> str:
    return cid(manifest_bytes(document))


# Собирает заголовок с именем файла; принимает имя, возвращает строку.
def content_disposition(name: str) -> str:
    encoded = urllib.parse.quote(name)
    ascii_name = name.encode("ascii", "ignore").decode() or "file"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"


# Пишет блок в БД идемпотентно; принимает CID и bytes, ничего не возвращает.
async def save_block(block_cid: str, data: bytes) -> None:
    await pool.execute(
        "INSERT INTO blocks(cid, size, data) VALUES($1, $2, $3) ON CONFLICT DO NOTHING",
        block_cid,
        len(data),
        data,
    )


# Читает блок из БД; принимает CID, возвращает bytes или None.
async def load_block(block_cid: str) -> bytes | None:
    return await pool.fetchval("SELECT data FROM blocks WHERE cid = $1", block_cid)


# Пишет манифест в БД идемпотентно; принимает CID и dict, ничего не возвращает.
async def save_manifest(cid: str, document: dict) -> None:
    await pool.execute(
        "INSERT INTO manifests(cid, document) VALUES($1, $2::jsonb) ON CONFLICT DO NOTHING",
        cid,
        json.dumps(document),
    )


# Читает манифест из БД; принимает CID, возвращает dict или None.
async def load_manifest(document_cid: str) -> dict | None:
    raw = await pool.fetchval("SELECT document FROM manifests WHERE cid = $1", document_cid)
    return json.loads(raw) if raw else None


# Сохраняет пира; принимает URL и node_id, возвращает True для нового.
async def save_peer(url: str, node_id: str) -> bool:
    row = await pool.fetchrow(
        "INSERT INTO peers(url, node_id, online) VALUES($1, $2, TRUE) "
        "ON CONFLICT(url) DO UPDATE SET online = TRUE RETURNING (xmax = 0) AS new",
        url,
        node_id,
    )
    return bool(row["new"])


# Отдаёт реестр пиров; без аргументов, возвращает список dict.
async def list_peers() -> list[dict]:
    rows = await pool.fetch("SELECT url, node_id, online FROM peers ORDER BY online DESC, url")
    return [dict(row) for row in rows]


# Делает HTTP-запрос к пиру; принимает метод, URL и тело, возвращает ответ или None.
async def peer_call(method: str, url: str, data: bytes | None = None, json_body=None) -> httpx.Response | None:
    try:
        return await client.request(method, url, content=data, json=json_body)
    except httpx.HTTPError:
        return None


# Ищет блок локально и у пиров; принимает CID, возвращает bytes или None.
async def fetch_block(block_cid: str) -> bytes | None:
    local = await load_block(block_cid)
    if local is not None:
        return local
    for peer in await list_peers():
        response = await peer_call("GET", f"{peer['url']}/blocks/{block_cid}")
        if response and response.status_code == 200 and cid(response.content) == block_cid:
            await save_block(block_cid, response.content)
            return response.content
    return None


# Ищет манифест локально и у пиров; принимает CID, возвращает dict или None.
async def fetch_manifest(document_cid: str) -> dict | None:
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


# Шлёт пиру блоки и манифест; принимает URL, CID и dict, возвращает успех.
async def send_manifest(peer_url: str, doc_cid: str, doc: dict) -> bool:
    for block_cid in doc["chunks"]:
        data = await load_block(block_cid)
        if data is None:
            return False
        response = await peer_call("PUT", f"{peer_url}/blocks/{block_cid}", data=data)
        if response is None or response.status_code >= 400:
            return False
    response = await peer_call("PUT", f"{peer_url}/manifests/{doc_cid}", json_body=doc)
    return response is not None and response.status_code < 400


# Отдаёт пиру все манифесты; принимает URL, ничего не возвращает.
async def backfill_peer(peer_url: str) -> None:
    query = "SELECT cid, document FROM manifests ORDER BY cid"
    rows = await pool.fetch(query + " LIMIT $1", BACKFILL_LIMIT) if BACKFILL_LIMIT else await pool.fetch(query)
    for row in rows:
        document = json.loads(row["document"]) if isinstance(row["document"], str) else row["document"]
        await send_manifest(peer_url, row["cid"], document)


# Запускает фоновую задачу; принимает корутину, ничего не возвращает.
def spawn(coro) -> None:
    task = asyncio.create_task(coro)
    tasks.add(task)
    task.add_done_callback(_task_done)


# Убирает задачу из набора и логирует ошибку; принимает Task, ничего не возвращает.
def _task_done(task: asyncio.Task) -> None:
    tasks.discard(task)
    if not task.cancelled() and task.exception():
        log.warning("фоновая задача упала: %r", task.exception())


# Сохраняет пиров из реестра; принимает список dict, ничего не возвращает.
async def remember(registry: list[dict]) -> None:
    for item in registry:
        url = str(item.get("url", "")).rstrip("/")
        if not url or url == ADVERTISE_URL:
            continue
        if await save_peer(url, str(item.get("node_id", "peer"))):
            spawn(backfill_peer(url))
            spawn(announce(url))


# Представляется пиру и читает его реестр; принимает URL и флаг, ничего не возвращает.
async def announce(peer_url: str, request_backfill: bool = False) -> None:
    response = await peer_call(
        "POST",
        f"{peer_url}/peers",
        json_body={"node_id": NODE_ID, "advertise_url": ADVERTISE_URL, "request_backfill": request_backfill},
    )
    if response and response.status_code == 200:
        await remember(response.json().get("peers", []))


# Проверяет наличие манифестов; без аргументов, возвращает bool.
async def has_manifests() -> bool:
    return bool(await pool.fetchval("SELECT EXISTS(SELECT 1 FROM manifests)"))


# Опрашивает пиров по кругу; без аргументов, ничего не возвращает.
async def discovery() -> None:
    while True:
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
        await asyncio.sleep(DISCOVERY_INTERVAL)


@asynccontextmanager
# Управляет жизненным циклом; принимает FastAPI, отдаёт асинхронный контекст.
async def lifespan(app: FastAPI):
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


# Достаёт манифест или бросает 404; принимает CID, возвращает dict.
async def manifest_or_404(document_cid: str) -> dict:
    document = await fetch_manifest(document_cid)
    if document is None:
        raise HTTPException(404, "манифест не найден")
    return document


# Достаёт блок или бросает 404; принимает CID, возвращает bytes.
async def block_or_404(block_cid: str) -> bytes:
    data = await fetch_block(block_cid)
    if data is None:
        raise HTTPException(404, "блок не найден")
    return data


@app.get("/health")
# Отдаёт статус узла; без аргументов, возвращает dict.
async def health() -> dict:
    peers = await list_peers()
    return {"status": "ok", "node_id": NODE_ID, "peers_online": sum(p["online"] for p in peers)}


@app.put("/files", status_code=201)
# Принимает файл и реплицирует; принимает UploadFile, возвращает dict.
async def upload_file(file: UploadFile = File(...)) -> dict:
    chunks = split_chunks(await file.read())
    block_cids = []
    for piece in chunks:
        block_cids.append(cid(piece))
        await save_block(block_cids[-1], piece)
    document = {"chunks": block_cids, "name": file.filename or "file"}
    document_cid = manifest_cid(document)
    await save_manifest(document_cid, document)
    replicated = [peer["url"] for peer in await list_peers() if await send_manifest(peer["url"], document_cid, document)]
    return {"cid": document_cid, "size": sum(map(len, chunks)), "chunks": len(chunks), "replicated_to": replicated}


@app.get("/files/{document_cid}")
# Склеивает файл из блоков; принимает CID, возвращает Response.
async def download_file(document_cid: str):
    document = await manifest_or_404(document_cid)
    parts = []
    for block_cid in document["chunks"]:
        data = await fetch_block(block_cid)
        if data is None:
            raise HTTPException(502, f"блок {block_cid} недоступен")
        parts.append(data)
    return Response(
        b"".join(parts),
        media_type="application/octet-stream",
        headers={"Content-Disposition": content_disposition(document.get("name", "file"))},
    )


@app.get("/manifests/{document_cid}")
# Отдаёт манифест; принимает CID, возвращает dict.
async def get_manifest(document_cid: str) -> dict:
    return await manifest_or_404(document_cid)


@app.get("/blocks/{block_cid}")
# Отдаёт блок; принимает CID, возвращает Response.
async def get_block(block_cid: str):
    return Response(await block_or_404(block_cid), media_type="application/octet-stream")


@app.put("/blocks/{block_cid}", status_code=204)
# Принимает блок от пира; принимает CID и Request, ничего не возвращает.
async def put_block(block_cid: str, request: Request) -> None:
    data = await request.body()
    if cid(data) != block_cid:
        raise HTTPException(400, "CID не совпадает с содержимым")
    await save_block(block_cid, data)


@app.put("/manifests/{document_cid}", status_code=204)
# Принимает манифест от пира; принимает CID и Request, ничего не возвращает.
async def put_manifest(document_cid: str, request: Request) -> None:
    document = await request.json()
    if manifest_cid(document) != document_cid:
        raise HTTPException(400, "CID не совпадает с манифестом")
    await save_manifest(document_cid, document)


@app.post("/peers")
# Принимает пира и отдаёт реестр; принимает Request, возвращает dict.
async def register_peer(request: Request) -> dict:
    payload = await request.json()
    url = str(payload.get("advertise_url", "")).rstrip("/")
    if url and url != ADVERTISE_URL:
        is_new = await save_peer(url, str(payload.get("node_id", "peer")))
        if is_new or payload.get("request_backfill"):
            spawn(backfill_peer(url))
    peers = await list_peers()
    peers.append({"url": ADVERTISE_URL, "node_id": NODE_ID, "online": True})
    return {"peers": peers}


@app.get("/peers")
# Отдаёт реестр; без аргументов, возвращает список dict.
async def peers() -> list[dict]:
    return await list_peers()
