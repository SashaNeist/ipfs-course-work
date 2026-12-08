"""Манифест файла: список блоков, канонический JSON и CID.

MANIFEST_VERSION — версия формата. CID манифеста считается от JSON
с отсортированными ключами, поэтому одинаковые данные дают один CID.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .chunking import DEFAULT_CHUNK_SIZE, split_into_chunks
from .cid import compute_cid, is_valid_cid

#: Версия формата манифеста (позволяет менять схему без «тихих» ошибок).
MANIFEST_VERSION = 1


@dataclass(frozen=True, slots=True)
class ChunkRef:
    """Ссылка на блок внутри манифеста."""

    cid: str
    size: int

    def __post_init__(self) -> None:
        if not is_valid_cid(self.cid):
            raise ValueError(f"Некорректный CID блока: {self.cid!r}")
        if not isinstance(self.size, int) or self.size < 0:
            raise ValueError(f"Некорректный размер блока: {self.size!r}")

    def to_dict(self) -> dict[str, Any]:
        """Представление для JSON."""
        return {"cid": self.cid, "size": self.size}

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ChunkRef":
        """Разобрать ссылку на блок из JSON."""
        if not isinstance(payload, dict):
            raise ValueError("Элемент chunks должен быть объектом")
        return cls(cid=payload.get("cid", ""), size=payload.get("size", -1))


@dataclass(frozen=True, slots=True)
class Manifest:
    """Манифест файла."""

    file_name: str
    size: int
    chunk_size: int
    chunks: tuple[ChunkRef, ...]
    version: int = MANIFEST_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.file_name, str) or not self.file_name:
            raise ValueError("Имя файла не может быть пустым")
        if not isinstance(self.size, int) or self.size < 0:
            raise ValueError(f"Некорректный размер файла: {self.size!r}")
        if not isinstance(self.chunk_size, int) or self.chunk_size <= 0:
            raise ValueError(f"Некорректный размер чанка: {self.chunk_size!r}")
        if not self.chunks:
            raise ValueError("Манифест должен содержать хотя бы один блок")
        if self.version != MANIFEST_VERSION:
            raise ValueError(f"Неподдерживаемая версия манифеста: {self.version!r}")
        total = sum(chunk.size for chunk in self.chunks)
        if total != self.size:
            raise ValueError(f"Сумма размеров блоков ({total}) не равна размеру файла ({self.size})")

    def to_dict(self) -> dict[str, Any]:
        """Манифест в виде словаря (то, что отдаётся в ``GET /manifests/{cid}``)."""
        return {
            "version": self.version,
            "file_name": self.file_name,
            "size": self.size,
            "chunk_size": self.chunk_size,
            "chunks": [chunk.to_dict() for chunk in self.chunks],
        }

    def canonical_bytes(self) -> bytes:
        """Канонические байты манифеста — вход для расчёта CID."""
        return json.dumps(
            self.to_dict(),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")

    @property
    def cid(self) -> str:
        """CID манифеста (он же CID файла)."""
        return compute_cid(self.canonical_bytes())

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Manifest":
        """Восстановить манифест из JSON."""
        if not isinstance(payload, dict):
            raise ValueError("Манифест должен быть JSON-объектом")
        raw_chunks = payload.get("chunks")
        if not isinstance(raw_chunks, list) or not raw_chunks:
            raise ValueError("Поле chunks должно быть непустым списком")
        return cls(
            file_name=payload.get("file_name", ""),
            size=payload.get("size", -1),
            chunk_size=payload.get("chunk_size", 0),
            chunks=tuple(ChunkRef.from_dict(item) for item in raw_chunks),
            version=payload.get("version", MANIFEST_VERSION),
        )


def build_manifest(
    data: bytes,
    file_name: str,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> tuple[Manifest, list[bytes]]:
    """Порезать файл на чанки и собрать манифест."""
    pieces = split_into_chunks(data, chunk_size)
    refs = tuple(ChunkRef(cid=compute_cid(piece), size=len(piece)) for piece in pieces)
    manifest = Manifest(file_name=file_name, size=len(data), chunk_size=chunk_size, chunks=refs)
    return manifest, pieces
