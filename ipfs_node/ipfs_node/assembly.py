"""Проверка и сборка файла из блоков.

Блок сверяется по длине и CID. Ошибки: MissingBlockError (блока нет)
и IntegrityError (данные повреждены). Файл отдаётся по чанкам.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable

from .cid import compute_cid
from .manifest import Manifest


class MissingBlockError(LookupError):
    """Блок не найден ни локально, ни у известных пиров."""

    def __init__(self, cid: str) -> None:
        self.cid = cid
        super().__init__(f"Блок {cid} недоступен")


class IntegrityError(ValueError):
    """Блок не прошёл проверку по CID или итоговый размер не совпал."""


async def iter_verified_chunks(
    manifest: Manifest,
    fetch_block: Callable[[str], Awaitable[bytes | None]],
) -> AsyncIterator[bytes]:
    """Отдавать проверенные блоки файла в порядке манифеста."""
    total = 0
    for ref in manifest.chunks:
        block = await fetch_block(ref.cid)
        if block is None:
            raise MissingBlockError(ref.cid)
        if len(block) != ref.size:
            raise IntegrityError(
                f"Блок {ref.cid}: размер {len(block)} вместо ожидаемого {ref.size}"
            )
        if compute_cid(block) != ref.cid:
            raise IntegrityError(f"Блок {ref.cid}: содержимое не совпадает с CID")
        total += len(block)
        yield block
    if total != manifest.size:
        raise IntegrityError(
            f"Размер собранного файла {total} не совпадает с ожидаемым {manifest.size}"
        )


async def assemble_file(
    manifest: Manifest,
    fetch_block: Callable[[str], Awaitable[bytes | None]],
) -> bytes:
    """Собрать файл в память (удобно для небольших файлов и тестов)."""
    parts = [chunk async for chunk in iter_verified_chunks(manifest, fetch_block)]
    return b"".join(parts)
