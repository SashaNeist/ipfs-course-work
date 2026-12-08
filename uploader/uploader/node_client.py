"""HTTP-клиент узла для uploader.

Загружает файл через PUT /files и проверяет доступность узлов.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

import httpx


class NodeUnavailableError(RuntimeError):
    """Ни один узел не принял файл."""


@dataclass(frozen=True, slots=True)
class NodeUploadResult:
    """Результат загрузки файла на узел."""

    node_url: str
    cid: str
    size: int
    chunk_count: int
    replicated_to: tuple[str, ...]


class NodeClient:
    """Клиент ручек узла (``PUT /files``, ``GET /health``)."""

    def __init__(self, node_urls: Sequence[str], timeout: float = 30.0) -> None:
        self._node_urls = [url.rstrip("/") for url in node_urls]
        self._client = httpx.AsyncClient(timeout=timeout)

    async def aclose(self) -> None:
        """Закрыть HTTP-клиент."""
        await self._client.aclose()

    async def upload(
        self,
        file_name: str,
        content: bytes,
        content_type: str = "application/octet-stream",
        node_urls: Sequence[str] | None = None,
    ) -> NodeUploadResult:
        """Отправить файл на первый доступный узел."""
        targets = [url.rstrip("/") for url in (node_urls or self._node_urls)]
        errors: list[str] = []
        for base_url in targets:
            try:
                response = await self._client.put(
                    f"{base_url}/files",
                    files={"file": (file_name, content, content_type)},
                )
            except httpx.HTTPError as exc:
                errors.append(f"{base_url}: {exc}")
                continue
            if response.status_code >= 400:
                errors.append(f"{base_url}: HTTP {response.status_code} {response.text[:200]}")
                continue
            payload = response.json()
            return NodeUploadResult(
                node_url=base_url,
                cid=str(payload["cid"]),
                size=int(payload.get("size", len(content))),
                chunk_count=int(payload.get("chunk_count", 0)),
                replicated_to=tuple(payload.get("replicated_to", [])),
            )
        raise NodeUnavailableError("Не удалось загрузить файл: " + "; ".join(errors))

    async def health(self, base_url: str) -> dict[str, Any] | None:
        """Проверить узел. ``None`` — узел недоступен."""
        try:
            response = await self._client.get(f"{base_url.rstrip('/')}/health")
        except httpx.HTTPError:
            return None
        if response.status_code != 200:
            return None
        try:
            payload = response.json()
        except ValueError:
            return None
        return payload if isinstance(payload, dict) else None

    async def first_available(self) -> tuple[str | None, dict[str, Any] | None]:
        """Первый живой узел и его health-ответ."""
        for base_url in self._node_urls:
            payload = await self.health(base_url)
            if payload is not None:
                return base_url, payload
        return None, None
