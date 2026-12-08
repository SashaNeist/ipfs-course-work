"""Разбиение файла на чанки и обратная склейка.

DEFAULT_CHUNK_SIZE — размер чанка по умолчанию (256 КиБ).
Пустой файл даёт один пустой чанк, чтобы у него был манифест.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable

#: Размер чанка по умолчанию — 256 КиБ (как у небольших блоков в IPFS).
DEFAULT_CHUNK_SIZE = 256 * 1024


def split_into_chunks(data: bytes, chunk_size: int = DEFAULT_CHUNK_SIZE) -> list[bytes]:
    """Порезать байты на чанки."""
    if chunk_size <= 0:
        raise ValueError("chunk_size должен быть положительным")
    if not data:
        return [b""]
    return [data[offset : offset + chunk_size] for offset in range(0, len(data), chunk_size)]


def assemble_chunks(chunks: list[bytes], expected_size: int | None = None) -> bytes:
    """Склеить чанки обратно в файл."""
    payload = b"".join(chunks)
    if expected_size is not None and len(payload) != expected_size:
        raise ValueError(
            f"Размер собранного файла {len(payload)} не совпадает с ожидаемым {expected_size}"
        )
    return payload


async def iter_chunks(
    read: Callable[[int], Awaitable[bytes]],
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> AsyncIterator[bytes]:
    """Асинхронно читать поток и отдавать чанки по мере поступления."""
    if chunk_size <= 0:
        raise ValueError("chunk_size должен быть положительным")
    while True:
        piece = await read(chunk_size)
        if not piece:
            return
        yield piece
