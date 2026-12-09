"""Юнит-тесты: чанки, CID и манифест.

Эталоны считаются независимо от реализации: известные значения SHA-256,
литеральные байты манифеста и hashlib, а не те же функции приложения.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ipfs_node"))

from app import cid, manifest_bytes, manifest_cid, split_chunks  # noqa: E402

CHUNK = 1024


def test_split_evenly() -> None:
    data = b"x" * 2048
    chunks = split_chunks(data, CHUNK)
    assert [len(chunk) for chunk in chunks] == [1024, 1024]
    assert b"".join(chunks) == data


def test_split_with_remainder() -> None:
    data = b"x" * 2500
    chunks = split_chunks(data, CHUNK)
    assert [len(chunk) for chunk in chunks] == [1024, 1024, 452]
    assert b"".join(chunks) == data


def test_split_empty_file() -> None:
    assert split_chunks(b"") == [b""]


def test_split_rejects_bad_size() -> None:
    with pytest.raises(ValueError):
        split_chunks(b"data", 0)


def test_cid_known_vectors() -> None:
    """Эталонные значения SHA-256, посчитанные заранее."""
    assert cid(b"") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert cid(b"hello") == "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"


def test_cid_depends_on_content() -> None:
    assert cid(b"chunk-1") != cid(b"chunk-2")


def test_manifest_bytes_are_canonical() -> None:
    """Литеральный эталон: без пробелов, ключи по алфавиту, имя в манифесте."""
    chunks = [cid(b"a"), cid(b"b")]
    document = {"chunks": chunks, "name": "file.bin"}
    expected = (
        '{"chunks":["' + chunks[0] + '","' + chunks[1] + '"],"name":"file.bin"}'
    ).encode()
    assert manifest_bytes(document) == expected


def test_manifest_cid_is_sha256_of_manifest() -> None:
    """CID манифеста — SHA-256 от его байтов (считаем через hashlib)."""
    chunks = [cid(b"a"), cid(b"b")]
    document = {"chunks": chunks, "name": "file.bin"}
    expected = (
        '{"chunks":["' + chunks[0] + '","' + chunks[1] + '"],"name":"file.bin"}'
    ).encode()
    assert manifest_cid(document) == hashlib.sha256(expected).hexdigest()


def test_manifest_order_matters() -> None:
    """Перестановка блоков меняет CID — иначе файл собирался бы неправильно."""
    first, second = cid(b"a"), cid(b"b")
    assert manifest_cid({"chunks": [first, second], "name": "f"}) != manifest_cid(
        {"chunks": [second, first], "name": "f"}
    )


def test_manifest_name_matters() -> None:
    """Имя файла входит в манифест и влияет на CID."""
    chunks = [cid(b"a")]
    assert manifest_cid({"chunks": chunks, "name": "a.bin"}) != manifest_cid(
        {"chunks": chunks, "name": "b.bin"}
    )


def test_empty_file_manifest() -> None:
    """Пустой файл: один пустой блок и стабильный CID манифеста."""
    empty = cid(b"")
    document = {"chunks": [empty], "name": "empty.bin"}
    expected = ('{"chunks":["' + empty + '"],"name":"empty.bin"}').encode()
    assert manifest_bytes(document) == expected
    assert manifest_cid(document) == hashlib.sha256(expected).hexdigest()
