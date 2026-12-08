"""Юнит-тесты ядра: чанки, CID, манифест, сборка файла.

Проверяют также целостность: подменённый или потерянный блок
не должен собираться в файл.
"""

from __future__ import annotations

import json
import os

import pytest

from ipfs_node.assembly import IntegrityError, MissingBlockError, assemble_file
from ipfs_node.chunking import assemble_chunks, split_into_chunks
from ipfs_node.cid import compute_cid, is_valid_cid
from ipfs_node.manifest import Manifest, build_manifest


# --------------------------------------------------------------- чанки
def test_split_by_chunk_size() -> None:
    """Файл режется на чанки заданного размера, последний может быть короче."""
    data = b"x" * 2500
    chunks = split_into_chunks(data, chunk_size=1024)
    assert [len(chunk) for chunk in chunks] == [1024, 1024, 452]
    assert b"".join(chunks) == data


def test_split_empty_file_gives_one_chunk() -> None:
    """У пустого файла один пустой блок — иначе не было бы манифеста."""
    assert split_into_chunks(b"", chunk_size=1024) == [b""]


def test_split_rejects_bad_chunk_size() -> None:
    """Нулевой или отрицательный размер чанка — ошибка, а не цикл."""
    with pytest.raises(ValueError):
        split_into_chunks(b"data", chunk_size=0)


def test_assemble_roundtrip() -> None:
    """Склейка возвращает исходные байты."""
    data = bytes(range(256)) * 9
    chunks = split_into_chunks(data, chunk_size=1000)
    assert assemble_chunks(chunks, expected_size=len(data)) == data


def test_assemble_detects_lost_chunk() -> None:
    """Потерянный чанк ловится по несовпадению размера."""
    chunks = split_into_chunks(b"y" * 3000, chunk_size=1024)
    with pytest.raises(ValueError):
        assemble_chunks(chunks[:-1], expected_size=3000)


# ----------------------------------------------------------------- CID
def test_known_cid_vectors() -> None:
    """CID — это SHA-256 в hex (значения известны заранее)."""
    assert compute_cid(b"") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert compute_cid(b"hello") == "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"


def test_cid_depends_on_content() -> None:
    """Одинаковые данные — одинаковый CID, изменённый байт — другой."""
    assert compute_cid(b"chunk") == compute_cid(bytearray(b"chunk"))
    assert compute_cid(b"chunk-1") != compute_cid(b"chunk-2")


def test_cid_format_validation() -> None:
    """Принимается только 64-символьный hex в нижнем регистре."""
    good = compute_cid(b"data")
    assert is_valid_cid(good)
    assert not is_valid_cid(good.upper())
    assert not is_valid_cid(good[:-1])
    assert not is_valid_cid("z" * 64)


# ------------------------------------------------------------ манифест
def test_manifest_links_chunks() -> None:
    """Манифест ссылается на чанки в правильном порядке и хранит их размеры."""
    manifest, chunks = build_manifest(b"hello world", "greeting.txt", chunk_size=4)
    assert [len(chunk) for chunk in chunks] == [4, 4, 3]
    assert manifest.size == 11
    assert [ref.cid for ref in manifest.chunks] == [compute_cid(chunk) for chunk in chunks]
    assert [ref.size for ref in manifest.chunks] == [4, 4, 3]


def test_manifest_cid_is_canonical_json_hash() -> None:
    """CID манифеста считается от JSON с сортированными ключами и без пробелов."""
    manifest, _ = build_manifest(b"hello world", "greeting.txt", chunk_size=4)
    canonical = json.dumps(
        manifest.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    assert manifest.canonical_bytes() == canonical
    assert manifest.cid == compute_cid(canonical)
    assert b": " not in manifest.canonical_bytes()


def test_manifest_roundtrip_and_validation() -> None:
    """Манифест переживает сериализацию, но битые данные отвергает."""
    manifest, _ = build_manifest(b"hello world", "greeting.txt", chunk_size=4)
    restored = Manifest.from_dict(manifest.to_dict())
    assert restored == manifest
    assert restored.cid == manifest.cid

    broken = manifest.to_dict()
    broken["size"] = 999
    with pytest.raises(ValueError):
        Manifest.from_dict(broken)


# ------------------------------------------------------------- сборка
async def test_assemble_file_from_manifest() -> None:
    """Файл собирается из блоков, перечисленных в манифесте."""
    data = os.urandom(5000)
    manifest, chunks = build_manifest(data, "random.bin", chunk_size=1024)
    blocks = {compute_cid(chunk): chunk for chunk in chunks}

    async def fetch(cid: str) -> bytes | None:
        return blocks.get(cid)

    assert await assemble_file(manifest, fetch) == data


async def test_missing_block_raises() -> None:
    """Если блока нет ни у кого — MissingBlockError."""
    manifest, chunks = build_manifest(b"abcdef", "f.bin", chunk_size=4)
    blocks = {compute_cid(chunk): chunk for chunk in chunks}
    blocks.pop(manifest.chunks[-1].cid)

    async def fetch(cid: str) -> bytes | None:
        return blocks.get(cid)

    with pytest.raises(MissingBlockError):
        await assemble_file(manifest, fetch)


async def test_corrupted_block_detected() -> None:
    """Подменённый блок не проходит проверку по CID."""
    manifest, chunks = build_manifest(b"abcdefgh", "f.bin", chunk_size=4)
    blocks = {compute_cid(chunk): chunk for chunk in chunks}
    blocks[manifest.chunks[0].cid] = b"XXXX"  # тот же размер, другое содержимое

    async def fetch(cid: str) -> bytes | None:
        return blocks.get(cid)

    with pytest.raises(IntegrityError):
        await assemble_file(manifest, fetch)


async def test_storage_order_does_not_matter() -> None:
    """Блоки берутся по CID, поэтому порядок хранения не важен."""
    data = b"0123456789" * 300
    manifest, chunks = build_manifest(data, "ordered.bin", chunk_size=777)
    blocks = dict(reversed([(compute_cid(chunk), chunk) for chunk in chunks]))

    async def fetch(cid: str) -> bytes | None:
        return blocks.get(cid)

    assert await assemble_file(manifest, fetch) == data
