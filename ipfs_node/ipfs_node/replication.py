"""Репликация блоков и манифестов, реестр пиров и их обнаружение.

Две стратегии: push после загрузки и pull при отсутствии данных.
При старте узел просит backfill, новый пир догоняется автоматически.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any, Protocol

from .cid import compute_cid, short_cid
from .manifest import Manifest

logger = logging.getLogger(__name__)


class StorageLike(Protocol):
    """Часть интерфейса хранилища, нужная репликатору."""

    async def list_peers(self) -> list[dict[str, Any]]: ...

    async def upsert_peer(self, url: str, node_id: str) -> bool: ...

    async def mark_peer(self, url: str, online: bool) -> None: ...

    async def save_block(self, cid: str, data: bytes, source: str = "local") -> bool: ...

    async def get_block(self, cid: str) -> bytes | None: ...

    async def save_manifest(self, cid: str, manifest: Manifest) -> bool: ...

    async def get_manifest(self, cid: str) -> dict[str, Any] | None: ...

    async def list_manifests(self, limit: int = 100) -> list[dict[str, Any]]: ...


class SettingsLike(Protocol):
    """Часть настроек, нужная репликатору."""

    node_id: str
    advertise_url: str
    discovery_interval: float
    discovery_enabled: bool
    push_on_upload: bool
    backfill_on_discovery: bool
    backfill_max_manifests: int
    startup_sync_attempts: int
    startup_sync_retry_delay: float

    @property
    def peer_urls(self) -> list[str]: ...


class PeerClientLike(Protocol):
    """Часть HTTP-клиента, нужная репликатору (удобно подменять в тестах)."""

    async def health(self, base_url: str) -> dict[str, Any] | None: ...

    async def fetch_block(self, base_url: str, cid: str) -> bytes | None: ...

    async def fetch_manifest(self, base_url: str, cid: str) -> dict[str, Any] | None: ...

    async def push_block(self, base_url: str, cid: str, data: bytes) -> bool: ...

    async def push_manifest(self, base_url: str, cid: str, document: dict[str, Any]) -> bool: ...

    async def announce(
        self,
        base_url: str,
        node_id: str,
        advertise_url: str,
        request_backfill: bool = False,
    ) -> dict[str, Any] | None: ...

    async def list_peers(self, base_url: str) -> list[dict[str, Any]] | None: ...


class Replicator:
    """Репликация блоков/манифестов и фоновое обнаружение пиров."""

    def __init__(
        self,
        storage: StorageLike,
        client: PeerClientLike,
        settings: SettingsLike,
    ) -> None:
        self._storage = storage
        self._client = client
        self._settings = settings
        self._stop_event = asyncio.Event()
        self._discovery_task: asyncio.Task[None] | None = None
        self._backfill_tasks: set[asyncio.Task[None]] = set()
        self._pending_backfills: set[str] = set()

    # --- чтение с дозагрузкой у пиров --------------------------------------
    async def get_block(self, cid: str) -> bytes | None:
        """Получить блок: локально или у пира (с сохранением у себя)."""
        local = await self._storage.get_block(cid)
        if local is not None:
            return local
        for peer_url in await self._candidate_peers():
            block = await self._client.fetch_block(peer_url, cid)
            if block is None:
                continue
            if compute_cid(block) != cid:
                logger.warning(
                    "Пир %s вернул блок %s с неверным CID — данные отброшены",
                    peer_url,
                    short_cid(cid),
                )
                continue
            await self._storage.save_block(cid, block, source="peer")
            logger.info("Блок %s получен у пира %s", short_cid(cid), peer_url)
            return block
        return None

    async def get_manifest(self, cid: str) -> dict[str, Any] | None:
        """Получить манифест: локально или у пира (с проверкой CID)."""
        local = await self._storage.get_manifest(cid)
        if local is not None:
            return local
        for peer_url in await self._candidate_peers():
            document = await self._client.fetch_manifest(peer_url, cid)
            if document is None:
                continue
            try:
                manifest = Manifest.from_dict(document)
            except ValueError as exc:
                logger.warning("Пир %s вернул битый манифест %s: %s", peer_url, short_cid(cid), exc)
                continue
            if manifest.cid != cid:
                logger.warning(
                    "Манифест %s от пира %s не совпадает по CID — отброшен",
                    short_cid(cid),
                    peer_url,
                )
                continue
            await self._storage.save_manifest(manifest.cid, manifest)
            logger.info("Манифест %s получен у пира %s", short_cid(cid), peer_url)
            return document
        return None

    # --- push-репликация ----------------------------------------------------
    async def publish(self, manifest: Manifest) -> list[str]:
        """Разослать манифест и его блоки всем известным пирам."""
        peers = await self._candidate_peers()
        if not peers:
            logger.debug("Пиров нет — репликация пропущена")
            return []
        blocks = await self._collect_blocks(manifest)
        if blocks is None:
            logger.error(
                "Не хватает блоков для манифеста %s — репликация отменена",
                short_cid(manifest.cid),
            )
            return []
        results = await asyncio.gather(
            *(self.push_to_peer(peer, manifest, blocks) for peer in peers),
            return_exceptions=True,
        )
        replicated: list[str] = []
        for peer, result in zip(peers, results):
            if result is True:
                replicated.append(peer)
            elif isinstance(result, BaseException):
                logger.warning("Ошибка репликации на %s: %s", peer, result)
        if replicated:
            logger.info(
                "Файл %s реплицирован на %d узел(ов): %s",
                short_cid(manifest.cid),
                len(replicated),
                ", ".join(replicated),
            )
        return replicated

    async def push_to_peer(
        self,
        peer_url: str,
        manifest: Manifest,
        blocks: dict[str, bytes],
    ) -> bool:
        """Отдать одному пиру все блоки и манифест."""
        try:
            for cid, data in blocks.items():
                if not await self._client.push_block(peer_url, cid, data):
                    return False
            return await self._client.push_manifest(peer_url, manifest.cid, manifest.to_dict())
        except Exception:  # noqa: BLE001 — один упавший пир не должен ломать загрузку
            logger.exception("Не удалось реплицировать файл на %s", peer_url)
            return False

    async def _collect_blocks(self, manifest: Manifest) -> dict[str, bytes] | None:
        """Прочитать все блоки манифеста локально."""
        blocks: dict[str, bytes] = {}
        for ref in manifest.chunks:
            data = await self._storage.get_block(ref.cid)
            if data is None:
                return None
            blocks[ref.cid] = data
        return blocks

    # --- обнаружение пиров --------------------------------------------------
    async def announce_self(self, request_backfill: bool = False) -> list[str]:
        """Представиться bootstrap-пирам и собрать реестр сети."""
        discovered, _ = await self._announce_once(request_backfill=request_backfill)
        return discovered

    async def _announce_once(self, request_backfill: bool = False) -> tuple[list[str], int]:
        """Один проход знакомства с сетью."""
        discovered: list[str] = []
        answered = 0
        bootstrap = list(self._settings.peer_urls)

        # 1. Регистрируемся у bootstrap-пиров; в ответ они присылают свой реестр.
        for url in bootstrap:
            registry = await self._client.announce(
                url,
                self._settings.node_id,
                self._settings.advertise_url,
                request_backfill=request_backfill,
            )
            if not registry:
                continue
            answered += 1
            for item in registry.get("peers", []):
                known_url = await self._remember(item)
                if known_url:
                    discovered.append(known_url)

        # 2. Спрашиваем реестр у всех известных пиров — так узнаём о тех,
        #    кто появился в сети позже текущего узла (gossip).
        for peer in await self._storage.list_peers():
            if peer["url"] in bootstrap:
                continue
            registry = await self._client.list_peers(peer["url"])
            if registry is None:
                continue
            answered += 1
            for item in registry:
                known_url = await self._remember(item)
                if known_url:
                    discovered.append(known_url)

        # 3. Кому отправить приветствие: новым пирам — обязательно, чтобы они
        #    тоже начали с нами работать; при старте — ещё и всем известным,
        #    чтобы они прислали нам свои данные.
        targets: list[str] = list(dict.fromkeys(discovered + bootstrap))
        if request_backfill:
            known = [peer["url"] for peer in await self._storage.list_peers()]
            targets.extend(url for url in known if url not in targets)

        for url in targets:
            if url == self._settings.advertise_url:
                continue
            greeting = await self._client.announce(
                url,
                self._settings.node_id,
                self._settings.advertise_url,
                request_backfill=request_backfill,
            )
            if greeting is not None:
                answered += 1
        return discovered, answered

    async def _startup_sync(self) -> None:
        """Приветствие при старте: повторять, пока хоть один пир не ответит."""
        attempts = max(1, self._settings.startup_sync_attempts)
        delay = max(0.0, self._settings.startup_sync_retry_delay)
        for attempt in range(1, attempts + 1):
            if self._stop_event.is_set():
                return
            discovered, answered = await self._announce_once(request_backfill=True)
            if discovered:
                logger.info("Обнаружены новые реплики: %s", ", ".join(discovered))
            if answered:
                logger.info(
                    "Сеть ответила (%d пир(ов)), данные запрошены у всех известных",
                    answered,
                )
                return
            logger.warning(
                "Пиры не ответили (попытка %d/%d), повтор через %.0f с",
                attempt,
                attempts,
                delay,
            )
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)

    async def greet(self, peer_url: str) -> None:
        """Представиться конкретному пиру (нужно при его регистрации на этом узле)."""
        await self._client.announce(
            peer_url, self._settings.node_id, self._settings.advertise_url
        )

    async def refresh_peers(self) -> None:
        """Проверить живость известных пиров и обновить их статус."""
        for peer in await self._storage.list_peers():
            health = await self._client.health(peer["url"])
            alive = health is not None
            if alive != peer["online"]:
                logger.info(
                    "Пир %s (%s) теперь %s",
                    peer["url"],
                    peer["node_id"],
                    "доступен" if alive else "недоступен",
                )
            await self._storage.mark_peer(peer["url"], alive)

    async def peers_online(self) -> int:
        """Сколько известных пиров сейчас доступно."""
        peers = await self._storage.list_peers()
        return sum(1 for peer in peers if peer["online"])

    # --- backfill -----------------------------------------------------------
    def schedule_backfill(self, peer_url: str) -> None:
        """Асинхронно догнать нового пира содержимым узла."""
        if not self._settings.backfill_on_discovery:
            return
        if peer_url in self._pending_backfills:
            return
        self._pending_backfills.add(peer_url)
        task = asyncio.create_task(self._backfill_safely(peer_url), name=f"backfill:{peer_url}")
        self._backfill_tasks.add(task)

        def _done(finished: asyncio.Task[None]) -> None:
            self._backfill_tasks.discard(finished)
            self._pending_backfills.discard(peer_url)

        task.add_done_callback(_done)

    async def backfill(self, peer_url: str) -> int:
        """Отдать пиру все манифесты и их блоки."""
        pushed = 0
        records = await self._storage.list_manifests(limit=self._settings.backfill_max_manifests)
        for record in records:
            try:
                manifest = Manifest.from_dict(record["document"])
            except ValueError:
                logger.warning("Пропущен битый манифест %s", record.get("cid"))
                continue
            blocks = await self._collect_blocks(manifest)
            if blocks is None:
                continue
            if await self.push_to_peer(peer_url, manifest, blocks):
                pushed += 1
        if pushed:
            logger.info("Backfill: пиру %s передано %d манифест(ов)", peer_url, pushed)
        return pushed

    async def _backfill_safely(self, peer_url: str) -> None:
        try:
            await self.backfill(peer_url)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — фоновая задача не должна «убивать» цикл
            logger.exception("Ошибка backfill для %s", peer_url)

    # --- фоновый цикл -------------------------------------------------------
    def start(self) -> None:
        """Запустить фоновый опрос сети (вызывается из lifespan)."""
        if self._discovery_task is not None and not self._discovery_task.done():
            return
        self._discovery_task = asyncio.create_task(self._run_discovery(), name="peer-discovery")

    async def stop(self) -> None:
        """Остановить фоновые задачи."""
        self._stop_event.set()
        task = self._discovery_task
        self._discovery_task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for backfill_task in list(self._backfill_tasks):
            backfill_task.cancel()
        if self._backfill_tasks:
            await asyncio.gather(*self._backfill_tasks, return_exceptions=True)
        self._backfill_tasks.clear()
        self._pending_backfills.clear()

    async def _run_discovery(self) -> None:
        try:
            await self.run_discovery()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("Фоновый цикл обнаружения пиров остановлен из-за ошибки")

    async def run_discovery(self) -> None:
        """Приветствие при старте, затем бесконечный опрос сети."""
        # Небольшая пауза перед первым запросом: uvicorn ещё не начал принимать
        # входящие соединения, а пиры могут сразу начать присылать блоки.
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(
                self._stop_event.wait(),
                timeout=min(1.0, self._settings.discovery_interval),
            )

        # Стартовая синхронизация: просим данные, повторяем, пока не ответят.
        with contextlib.suppress(Exception):
            await self._startup_sync()

        while not self._stop_event.is_set():
            try:
                discovered = await self.announce_self()
                await self.refresh_peers()
                if discovered:
                    logger.info("Обнаружены новые реплики: %s", ", ".join(discovered))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — цикл должен жить
                logger.exception("Ошибка при опросе сети")
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self._settings.discovery_interval,
                )
            except asyncio.TimeoutError:
                continue

    # --- вспомогательное ----------------------------------------------------
    async def _candidate_peers(self) -> list[str]:
        """Пиры в порядке приоритета: онлайн, bootstrap, остальные."""
        peers = await self._storage.list_peers()
        online = [peer["url"] for peer in peers if peer["online"]]
        offline = [peer["url"] for peer in peers if not peer["online"]]
        ordered = online + self._settings.peer_urls + offline
        result: list[str] = []
        seen: set[str] = set()
        for url in ordered:
            url = url.rstrip("/")
            if not url or url == self._settings.advertise_url or url in seen:
                continue
            seen.add(url)
            result.append(url)
        return result

    async def _remember(self, peer: dict[str, Any]) -> str | None:
        """Запомнить пира из реестра. Вернуть URL, если пир новый."""
        url = str(peer.get("url") or peer.get("advertise_url") or "").strip().rstrip("/")
        node_id = str(peer.get("node_id") or "unknown")
        if not url.startswith(("http://", "https://")):
            return None
        if url == self._settings.advertise_url or node_id == self._settings.node_id:
            return None
        created = await self._storage.upsert_peer(url, node_id)
        if created:
            logger.info("Обнаружена новая реплика: %s (%s)", url, node_id)
            self.schedule_backfill(url)
            return url
        return None
