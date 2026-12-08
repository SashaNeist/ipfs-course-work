"""HTTP-клиент для обмена с другими узлами.

Методы: получить и отдать блок или манифест, представиться пиру,
запросить реестр, проверить health. Сетевые ошибки не выбрасываются
наружу: методы возвращают None или False.
"""

from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

logger = logging.getLogger(__name__)


class PeerUnavailableError(RuntimeError):
    """Пир недоступен (сеть, таймаут, отказ соединения)."""


class PeerClient:
    """Минимальный клиент ручек другого узла."""

    def __init__(self, timeout: float = 5.0) -> None:
        self._timeout = timeout

    # --- низкий уровень -----------------------------------------------------
    async def request(
        self,
        method: str,
        url: str,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, bytes]:
        """Выполнить HTTP-запрос в отдельном потоке."""

        def _run() -> tuple[int, bytes]:
            request = urllib.request.Request(
                url,
                data=data,
                method=method,
                headers=headers or {},
            )
            try:
                with urllib.request.urlopen(request, timeout=self._timeout) as response:
                    return int(response.status), response.read()
            except urllib.error.HTTPError as exc:  # 4xx/5xx — это ответ, а не сбой
                return int(exc.code), exc.read()
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                raise PeerUnavailableError(f"{method} {url}: {exc}") from exc

        return await asyncio.to_thread(_run)

    @staticmethod
    def _join(base_url: str, path: str) -> str:
        return f"{base_url.rstrip('/')}{path}"

    async def _json_call(
        self,
        method: str,
        url: str,
        payload: dict[str, Any] | None = None,
    ) -> Any | None:
        """Запрос с JSON-телом и JSON-ответом."""
        body = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            status, raw = await self.request(method, url, data=body, headers=headers)
        except PeerUnavailableError as exc:
            logger.debug("Пир недоступен: %s", exc)
            return None
        if status >= 400:
            logger.debug("Пир ответил %s на %s %s", status, method, url)
            return None
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            logger.warning("Пир вернул не-JSON ответ на %s %s", method, url)
            return None

    # --- API узла -----------------------------------------------------------
    async def health(self, base_url: str) -> dict[str, Any] | None:
        """``GET /health`` — проверка живости пира."""
        return await self._json_call("GET", self._join(base_url, "/health"))

    async def fetch_block(self, base_url: str, cid: str) -> bytes | None:
        """``GET /blocks/{cid}`` — забрать блок у пира."""
        url = self._join(base_url, f"/blocks/{urllib.parse.quote(cid, safe='')}")
        try:
            status, raw = await self.request("GET", url)
        except PeerUnavailableError as exc:
            logger.debug("Не удалось забрать блок %s у %s: %s", cid[:12], base_url, exc)
            return None
        if status == 404:
            return None
        if status != 200:
            logger.debug("Пир %s вернул %s на запрос блока %s", base_url, status, cid[:12])
            return None
        return raw

    async def fetch_manifest(self, base_url: str, cid: str) -> dict[str, Any] | None:
        """``GET /manifests/{cid}`` — забрать манифест у пира."""
        url = self._join(base_url, f"/manifests/{urllib.parse.quote(cid, safe='')}")
        result = await self._json_call("GET", url)
        return result if isinstance(result, dict) else None

    async def push_block(self, base_url: str, cid: str, data: bytes) -> bool:
        """``POST /blocks`` — отдать блок пиру (push-репликация)."""
        query = urllib.parse.urlencode({"cid": cid})
        url = self._join(base_url, f"/blocks?{query}")
        try:
            status, _ = await self.request(
                "POST",
                url,
                data=data,
                headers={"Content-Type": "application/octet-stream"},
            )
        except PeerUnavailableError as exc:
            logger.debug("Не удалось отдать блок %s на %s: %s", cid[:12], base_url, exc)
            return False
        if status >= 400:
            logger.warning("Пир %s отклонил блок %s: HTTP %s", base_url, cid[:12], status)
            return False
        return True

    async def push_manifest(self, base_url: str, cid: str, document: dict[str, Any]) -> bool:
        """``POST /manifests`` — отдать манифест пиру."""
        url = self._join(base_url, "/manifests")
        result = await self._json_call("POST", url, payload=document)
        if result is None:
            logger.warning("Не удалось отдать манифест %s на %s", cid[:12], base_url)
            return False
        return True

    async def announce(
        self,
        base_url: str,
        node_id: str,
        advertise_url: str,
        request_backfill: bool = False,
    ) -> dict[str, Any] | None:
        """``POST /peers`` — представиться пиру и получить его реестр."""
        url = self._join(base_url, "/peers")
        payload: dict[str, Any] = {"node_id": node_id, "advertise_url": advertise_url}
        if request_backfill:
            payload["request_backfill"] = True
        result = await self._json_call("POST", url, payload=payload)
        return result if isinstance(result, dict) else None

    async def list_peers(self, base_url: str) -> list[dict[str, Any]] | None:
        """``GET /peers`` — узнать, кого знает пир (gossip)."""
        result = await self._json_call("GET", self._join(base_url, "/peers"))
        return result if isinstance(result, list) else None
