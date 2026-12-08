"""CID — SHA-256 содержимого в hex.

Хеш считается от байтов блока или от канонического JSON манифеста.
Формат: 64 символа в нижнем регистре, см. _CID_PATTERN.
"""

from __future__ import annotations

import hashlib
import re

_CID_PATTERN = re.compile(r"^[0-9a-f]{64}$")


def compute_cid(payload: bytes) -> str:
    """Посчитать CID для произвольных байтов."""
    if not isinstance(payload, (bytes, bytearray, memoryview)):
        raise TypeError("compute_cid ожидает bytes, bytearray или memoryview")
    return hashlib.sha256(bytes(payload)).hexdigest()


def is_valid_cid(value: str) -> bool:
    """Проверить, что строка похожа на CID этого формата."""
    return isinstance(value, str) and _CID_PATTERN.fullmatch(value) is not None


def short_cid(cid: str, length: int = 12) -> str:
    """Сократить CID для логов (полный CID слишком длинный)."""
    return cid[:length]
