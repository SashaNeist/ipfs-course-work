"""Юнит-тесты: чанки, CID и манифест."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ipfs_node"))

from app import CHUNK_SIZE, cid, manifest_bytes, manifest_cid, split_chunks  # noqa: E402


def test_split_by_chunk_size() -> None:
    data = b"x" * 2500
    chunks = split_chunks(data, 1024)
    assert [len(chunk) for chunk in chunks] == [1024, 1024, 452]
    assert b"".join(chunks) == data


def test_split_empty_file() -> None:
    assert split_chunks(b"") == [b""]


def test_cid_is_sha256() -> None:
    assert cid(b"") == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert cid(b"hello") == "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"


def test_cid_depends_on_content() -> None:
    assert cid(b"chunk-1") != cid(b"chunk-2")


def test_manifest_is_canonical_json() -> None:
    chunks = [cid(b"a"), cid(b"b")]
    assert manifest_bytes(chunks) == json.dumps({"chunks": chunks}, separators=(",", ":"), sort_keys=True).encode()
    assert b" " not in manifest_bytes(chunks)


def test_manifest_cid_changes_with_chunks() -> None:
    first = manifest_cid([cid(b"a")])
    second = manifest_cid([cid(b"a"), cid(b"b")])
    assert first != second
    assert manifest_cid([cid(b"a")]) == first
