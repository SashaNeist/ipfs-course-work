"""Мини-IPFS: блоки, манифесты и репликация между узлами."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import urllib.parse
from contextlib import asynccontextmanager
from tempfile import SpooledTemporaryFile

import asyncpg
import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse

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

pool: asyncpg.Pool | None = None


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
    return cid(manifest_bytes(document))


def content_disposition(name: str) -> str:
    """Имя файла для скачивания, в том числе с кириллицей."""
    encoded = urllib.parse.quote(name)
    ascii_name = name.encode("ascii", "ignore").decode() or "file"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"


# --- база данных -----------------------------------------------------------
async def db() -> asyncpg.Pool:
    if pool is None:
        raise HTTPException(503, "база данных недоступна")
    return pool


async def save_block(block_cid: str, data: bytes) -> None:
    await (await db()).execute(
        "INSERT INTO blocks(cid, size, data) VALUES($1, $2, $3) ON CONFLICT DO NOTHING",
        block_cid,
        len(data),
        data,
    )


async def load_block(block_cid: str) -> bytes | None:
    return await (await db()).fetchval("SELECT data FROM blocks WHERE cid = $1", block_cid)


async def save_manifest(manifest: dict, document: dict) -> None:
    await (await db()).execute(
        "INSERT INTO manifests(cid, document) VALUES($1, $2::jsonb) ON CONFLICT DO NOTHING",
        manifest,
        json.dumps(document),
    )


async def load_manifest(manifest: str) -> dict | None:
    raw = await (await db()).fetchval("SELECT document FROM manifests WHERE cid = $1", manifest)
    return json.loads(raw) if raw else None


async def save_peer(url: str, node_id: str) -> bool:
    row = await (await db()).fetchrow(
        "INSERT INTO peers(url, node_id, online) VALUES($1, $2, TRUE) "
        "ON CONFLICT(url) DO UPDATE SET online = TRUE RETURNING (xmax = 0) AS new",
        url,
        node_id,
    )
    return bool(row["new"])


async def list_peers() -> list[dict]:
    rows = await (await db()).fetch("SELECT url, node_id, online FROM peers ORDER BY online DESC, url")
    return [dict(row) for row in rows]


# --- обмен с пирами --------------------------------------------------------
async def peer_call(method: str, url: str, data: bytes | None = None, json_body=None) -> httpx.Response | None:
    """Запрос к пиру; None, если пир недоступен."""
    try:
        async with httpx.AsyncClient(timeout=PEER_TIMEOUT) as client:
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


async def push_to_peer(peer_url: str, document_cid: str, document: dict) -> bool:
    """Отдать пиру блоки, затем манифест."""
    for block_cid in document["chunks"]:
        data = await load_block(block_cid)
        if data is None:
            return False
        response = await peer_call("PUT", f"{peer_url}/blocks/{block_cid}", data=data)
        if response is None or response.status_code >= 400:
            return False
    response = await peer_call("PUT", f"{peer_url}/manifests/{document_cid}", json_body=document)
    return response is not None and response.status_code < 400


async def push_everywhere(document_cid: str, document: dict) -> list[str]:
    """Разослать манифест всем известным пирам; вернуть успешных."""
    done = []
    for peer in await list_peers():
        if await push_to_peer(peer["url"], document_cid, document):
            done.append(peer["url"])
    return done


async def backfill(peer_url: str) -> None:
    """Догнать нового пира всеми нашими манифестами."""
    if BACKFILL_LIMIT:
        rows = await (await db()).fetch(
            "SELECT cid, document FROM manifests ORDER BY cid LIMIT $1", BACKFILL_LIMIT
        )
    else:
        rows = await (await db()).fetch("SELECT cid, document FROM manifests ORDER BY cid")
    for row in rows:
        document = json.loads(row["document"]) if isinstance(row["document"], str) else row["document"]
        await push_to_peer(peer_url, row["cid"], document)


# --- обнаружение пиров -----------------------------------------------------
async def remember(registry: list[dict]) -> None:
    for item in registry:
        url = str(item.get("url", "")).rstrip("/")
        if not url or url == ADVERTISE_URL:
            continue
        if await save_peer(url, str(item.get("node_id", "peer"))):
            asyncio.create_task(backfill(url))
            asyncio.create_task(announce(url))


async def announce(peer_url: str, request_backfill: bool = False) -> None:
    response = await peer_call(
        "POST",
        f"{peer_url}/peers",
        json_body={"node_id": NODE_ID, "advertise_url": ADVERTISE_URL, "request_backfill": request_backfill},
    )
    if response and response.status_code == 200:
        await remember(response.json().get("peers", []))


async def has_manifests() -> bool:
    """Есть ли у ноды хотя бы один манифест."""
    return bool(await (await db()).fetchval("SELECT EXISTS(SELECT 1 FROM manifests)"))


async def discovery() -> None:
    """Представиться пирам и далее опрашивать сеть."""
    for url in BOOTSTRAP:
        await announce(url, request_backfill=True)
    for peer in await list_peers():
        await announce(peer["url"], request_backfill=True)
    while True:
        await asyncio.sleep(DISCOVERY_INTERVAL)
        empty = not await has_manifests()
        # Повторная регистрация: bootstrap-пир мог подняться позже нас.
        for url in BOOTSTRAP:
            await announce(url, request_backfill=empty)
        for peer in await list_peers():
            response = await peer_call("GET", f"{peer['url']}/health")
            await (await db()).execute(
                "UPDATE peers SET online = $2 WHERE url = $1",
                peer["url"],
                bool(response and response.status_code == 200),
            )
            await announce(peer["url"], request_backfill=empty)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=4)
    async with pool.acquire() as connection:
        await connection.execute(SCHEMA)
    task = asyncio.create_task(discovery())
    try:
        yield
    finally:
        task.cancel()
        await pool.close()


app = FastAPI(title="mini-IPFS node", lifespan=lifespan)


# --- ручки -----------------------------------------------------------------
@app.get("/health")
async def health() -> dict:
    peers = await list_peers()
    return {"status": "ok", "node_id": NODE_ID, "peers_online": sum(p["online"] for p in peers)}


@app.put("/files", status_code=201)
async def upload_file(file: UploadFile = File(...)) -> dict:
    chunks = split_chunks(await file.read())
    block_cids = []
    for piece in chunks:
        block_cids.append(cid(piece))
        await save_block(block_cids[-1], piece)
    document = {"chunks": block_cids, "name": file.filename or "file"}
    document_cid = manifest_cid(document)
    await save_manifest(document_cid, document)
    replicated = await push_everywhere(document_cid, document)
    return {"cid": document_cid, "size": sum(map(len, chunks)), "chunks": len(chunks), "replicated_to": replicated}


@app.get("/files/{document_cid}")
async def download_file(document_cid: str):
    document = await fetch_manifest(document_cid)
    if document is None:
        raise HTTPException(404, "манифест не найден")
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
    try:
        while piece := file.read(size):
            yield piece
    finally:
        file.close()


@app.get("/manifests/{document_cid}")
async def get_manifest(document_cid: str) -> dict:
    document = await fetch_manifest(document_cid)
    if document is None:
        raise HTTPException(404, "манифест не найден")
    return document


@app.get("/blocks/{block_cid}")
async def get_block(block_cid: str):
    data = await fetch_block(block_cid)
    if data is None:
        raise HTTPException(404, "блок не найден")
    return StreamingResponse(iter([data]), media_type="application/octet-stream")


@app.put("/blocks/{block_cid}", status_code=204)
async def put_block(block_cid: str, request: Request) -> None:
    data = await request.body()
    if cid(data) != block_cid:
        raise HTTPException(400, "CID не совпадает с содержимым")
    await save_block(block_cid, data)


@app.put("/manifests/{document_cid}", status_code=204)
async def put_manifest(document_cid: str, request: Request) -> None:
    document = await request.json()
    if manifest_cid(document) != document_cid:
        raise HTTPException(400, "CID не совпадает с манифестом")
    await save_manifest(document_cid, document)


@app.post("/peers")
async def register_peer(request: Request) -> dict:
    payload = await request.json()
    url = str(payload.get("advertise_url", "")).rstrip("/")
    if url and url != ADVERTISE_URL:
        is_new = await save_peer(url, str(payload.get("node_id", "peer")))
        if is_new:
            asyncio.create_task(backfill(url))
        if payload.get("request_backfill"):
            asyncio.create_task(backfill(url))
    peers = await list_peers()
    peers.append({"url": ADVERTISE_URL, "node_id": NODE_ID, "online": True})
    return {"peers": peers}


@app.get("/peers")
async def peers() -> list[dict]:
    return await list_peers()
