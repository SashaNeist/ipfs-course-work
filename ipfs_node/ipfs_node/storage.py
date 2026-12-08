"""Хранение блоков, манифестов и реестра пиров в PostgreSQL.

CREATE_TABLES_SQL — схема, которая создаётся при старте узла.
Все операции идемпотентны: повторная запись не создаёт дублей.
"""

from __future__ import annotations

import json
from typing import Any, Protocol

import asyncpg

from .manifest import Manifest

#: Схема создаётся при старте узла (``CREATE TABLE IF NOT EXISTS``).
CREATE_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS blocks (
    cid        TEXT PRIMARY KEY,
    size       BIGINT NOT NULL,
    data       BYTEA  NOT NULL,
    source     TEXT   NOT NULL DEFAULT 'local',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS manifests (
    cid         TEXT PRIMARY KEY,
    size        BIGINT NOT NULL,
    chunk_count INTEGER NOT NULL,
    file_name   TEXT NOT NULL,
    document    JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS peers (
    url           TEXT PRIMARY KEY,
    node_id       TEXT NOT NULL,
    online        BOOLEAN NOT NULL DEFAULT TRUE,
    last_seen     TIMESTAMPTZ NOT NULL DEFAULT now(),
    discovered_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


class StorageProtocol(Protocol):
    """Интерфейс хранилища."""

    async def connect(self) -> None: ...

    async def close(self) -> None: ...

    async def ping(self) -> bool: ...

    async def save_block(self, cid: str, data: bytes, source: str = "local") -> bool: ...

    async def get_block(self, cid: str) -> bytes | None: ...

    async def has_block(self, cid: str) -> bool: ...

    async def save_manifest(self, cid: str, manifest: Manifest) -> bool: ...

    async def get_manifest(self, cid: str) -> dict[str, Any] | None: ...

    async def list_manifests(self, limit: int = 100) -> list[dict[str, Any]]: ...

    async def upsert_peer(self, url: str, node_id: str) -> bool: ...

    async def list_peers(self) -> list[dict[str, Any]]: ...

    async def mark_peer(self, url: str, online: bool) -> None: ...

    async def stats(self) -> dict[str, Any]: ...


class PostgresStorage:
    """Реализация хранилища поверх asyncpg + пул соединений."""

    def __init__(self, dsn: str, min_size: int = 1, max_size: int = 5) -> None:
        self._dsn = dsn
        self._min_size = min_size
        self._max_size = max_size
        self._pool: asyncpg.Pool | None = None

    # --- жизненный цикл -----------------------------------------------------
    async def connect(self) -> None:
        """Создать пул соединений и схему."""
        self._pool = await asyncpg.create_pool(
            dsn=self._dsn,
            min_size=self._min_size,
            max_size=self._max_size,
            command_timeout=60,
        )
        async with self._pool.acquire() as connection:
            await connection.execute(CREATE_TABLES_SQL)

    async def close(self) -> None:
        """Закрыть пул соединений."""
        if self._pool is not None:
            await self._pool.close()
            self._pool = None

    @property
    def pool(self) -> asyncpg.Pool:
        """Пул соединений; ошибка, если ``connect`` не вызывался."""
        if self._pool is None:
            raise RuntimeError("Хранилище не подключено: сначала вызовите connect()")
        return self._pool

    async def ping(self) -> bool:
        """Проверка, что база отвечает."""
        try:
            await self.pool.fetchval("SELECT 1")
            return True
        except Exception:  # noqa: BLE001 — health-check не должен падать
            return False

    # --- блоки --------------------------------------------------------------
    async def save_block(self, cid: str, data: bytes, source: str = "local") -> bool:
        """Сохранить блок. Возвращает ``True``, если блок новый."""
        row = await self.pool.fetchrow(
            """
            INSERT INTO blocks (cid, size, data, source)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (cid) DO NOTHING
            RETURNING cid
            """,
            cid,
            len(data),
            data,
            source,
        )
        return row is not None

    async def get_block(self, cid: str) -> bytes | None:
        """Прочитать блок по CID (``None``, если его нет)."""
        return await self.pool.fetchval("SELECT data FROM blocks WHERE cid = $1", cid)

    async def has_block(self, cid: str) -> bool:
        """Проверить наличие блока без чтения самих данных."""
        return bool(
            await self.pool.fetchval(
                "SELECT EXISTS(SELECT 1 FROM blocks WHERE cid = $1)", cid
            )
        )

    # --- манифесты ----------------------------------------------------------
    async def save_manifest(self, cid: str, manifest: Manifest) -> bool:
        """Сохранить манифест. Возвращает ``True``, если он новый."""
        document = json.dumps(manifest.to_dict(), ensure_ascii=False, sort_keys=True)
        row = await self.pool.fetchrow(
            """
            INSERT INTO manifests (cid, size, chunk_count, file_name, document)
            VALUES ($1, $2, $3, $4, $5::jsonb)
            ON CONFLICT (cid) DO NOTHING
            RETURNING cid
            """,
            cid,
            manifest.size,
            len(manifest.chunks),
            manifest.file_name,
            document,
        )
        return row is not None

    async def get_manifest(self, cid: str) -> dict[str, Any] | None:
        """Прочитать манифест по CID."""
        raw = await self.pool.fetchval("SELECT document FROM manifests WHERE cid = $1", cid)
        if raw is None:
            return None
        return json.loads(raw) if isinstance(raw, str) else dict(raw)

    async def list_manifests(self, limit: int = 100) -> list[dict[str, Any]]:
        """Последние манифесты — нужны для backfill нового пира."""
        rows = await self.pool.fetch(
            """
            SELECT cid, document FROM manifests
            ORDER BY created_at DESC
            LIMIT $1
            """,
            limit,
        )
        result: list[dict[str, Any]] = []
        for row in rows:
            document = row["document"]
            result.append(
                {
                    "cid": row["cid"],
                    "document": json.loads(document) if isinstance(document, str) else dict(document),
                }
            )
        return result

    # --- пиры ---------------------------------------------------------------
    async def upsert_peer(self, url: str, node_id: str) -> bool:
        """Зарегистрировать пира. ``True`` — пир встретился впервые."""
        row = await self.pool.fetchrow(
            """
            INSERT INTO peers (url, node_id, online, last_seen)
            VALUES ($1, $2, TRUE, now())
            ON CONFLICT (url) DO UPDATE
                SET node_id = EXCLUDED.node_id,
                    online = TRUE,
                    last_seen = now()
            RETURNING (xmax = 0) AS inserted
            """,
            url,
            node_id,
        )
        return bool(row["inserted"]) if row else False

    async def list_peers(self) -> list[dict[str, Any]]:
        """Все известные пиры (включая временно недоступные)."""
        rows = await self.pool.fetch(
            "SELECT url, node_id, online, last_seen FROM peers ORDER BY discovered_at, url"
        )
        return [
            {
                "url": row["url"],
                "node_id": row["node_id"],
                "online": row["online"],
                "last_seen": row["last_seen"].isoformat() if row["last_seen"] else None,
            }
            for row in rows
        ]

    async def mark_peer(self, url: str, online: bool) -> None:
        """Отметить доступность пира по результатам health-check."""
        await self.pool.execute(
            """
            UPDATE peers
               SET online = $2,
                   last_seen = CASE WHEN $2 THEN now() ELSE last_seen END
             WHERE url = $1
            """,
            url,
            online,
        )

    # --- статистика ---------------------------------------------------------
    async def stats(self) -> dict[str, Any]:
        """Счётчики для ``GET /stats``."""
        row = await self.pool.fetchrow(
            """
            SELECT (SELECT count(*) FROM blocks)                        AS blocks,
                   (SELECT count(*) FROM manifests)                     AS manifests,
                   (SELECT coalesce(sum(size), 0) FROM blocks)          AS bytes_stored,
                   (SELECT count(*) FROM peers)                         AS peers
            """
        )
        return {
            "blocks": int(row["blocks"]),
            "manifests": int(row["manifests"]),
            "bytes_stored": int(row["bytes_stored"]),
            "peers": int(row["peers"]),
        }
