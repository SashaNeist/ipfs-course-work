"""Интеграционные тесты репликации в Docker.

Сценарий 1: загрузка на одну ноду, вторая поднимается позже,
первая останавливается, файл скачивается со второй.
Сценарий 2: нода перезапускается с пустой базой и сама просит данные.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.integration

PROJECT = "mini-ipfs-test"
ROOT = Path(__file__).resolve().parents[1]
PORTS = {"node1": 18001, "node2": 18002}
BASE = {name: f"http://127.0.0.1:{port}" for name, port in PORTS.items()}


def _docker_available() -> bool:
    """Docker установлен и демон отвечает."""
    if shutil.which("docker") is None:
        return False
    try:
        result = subprocess.run(
            ["docker", "compose", "version"],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _env() -> dict[str, str]:
    """Порты тестового стенда, чтобы не пересечься с рабочим."""
    return {
        **os.environ,
        "NODE1_PORT": str(PORTS["node1"]),
        "NODE2_PORT": str(PORTS["node2"]),
        "UPLOADER_PORT": "18080",
    }


def compose(*args: str, check: bool = True, timeout: int = 900) -> subprocess.CompletedProcess[str]:
    """Выполнить ``docker compose`` в каталоге проекта."""
    return subprocess.run(
        ["docker", "compose", "-p", PROJECT, *args],
        cwd=ROOT,
        env=_env(),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=check,
    )


def wait_http(url: str, timeout: float = 240.0) -> httpx.Response:
    """Ждать, пока URL начнёт отвечать 200."""
    deadline = time.monotonic() + timeout
    last_error = "нет ответа"
    while time.monotonic() < deadline:
        try:
            response = httpx.get(url, timeout=5)
            if response.status_code == 200:
                return response
            last_error = f"HTTP {response.status_code}"
        except httpx.HTTPError as exc:
            last_error = str(exc)
        time.sleep(1)
    raise AssertionError(f"Не дождались {url}: {last_error}")


def upload_file(port: int, name: str, data: bytes) -> dict:
    """Загрузить файл на узел через PUT /files."""
    response = httpx.put(
        f"http://127.0.0.1:{port}/files",
        files={"file": (name, data, "application/octet-stream")},
        timeout=60,
    )
    assert response.status_code == 201, response.text
    return response.json()


def stop_container(service: str) -> None:
    """Остановить контейнер — остановка через ``docker stop``."""
    container_ids = compose("ps", "-q", service).stdout.split()
    assert container_ids, f"Контейнер сервиса {service} не найден"
    subprocess.run(
        ["docker", "stop", container_ids[0]],
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )


def reset_database(database: str) -> None:
    """Удалить и заново создать базу узла — имитируем ноду с пустым диском."""
    psql = ["exec", "-T", "postgres", "psql", "-U", "ipfs", "-d", "postgres", "-c"]
    compose(*psql, f"DROP DATABASE IF EXISTS {database} WITH (FORCE);")
    compose(*psql, f"CREATE DATABASE {database};")


@pytest.fixture(scope="module")
def cluster() -> Iterator[None]:
    """Поднять БД и первую ноду; вторую тест поднимает сам."""
    if not _docker_available():
        pytest.skip("Docker недоступен — тест пропущен (см. docs/INSTALL_DOCKER.md)")

    compose("down", "-v", check=False)  # убрать остатки прошлых запусков
    compose("up", "--build", "-d", "postgres", "ipfs-node-1")
    try:
        wait_http(f"{BASE['node1']}/health")
        yield
    finally:
        compose("down", "-v", check=False)


def test_upload_stop_node1_download_from_node2(cluster: None) -> None:
    """Файл, загруженный на первую ноду, доступен со второй после её остановки."""
    data = os.urandom(200_000)  # больше chunk_size => два блока
    upload = upload_file(PORTS["node1"], "two-nodes.bin", data)
    cid = upload["cid"]
    assert upload["replicated_to"] == [], "второй ноды ещё нет — рассылать некому"

    # Вторая нода стартует позже: она представится первой и получит данные.
    compose("up", "-d", "ipfs-node-2")
    wait_http(f"{BASE['node2']}/health")

    # Манифест отправляется последним, поэтому его наличие = все блоки на месте.
    wait_http(f"{BASE['node2']}/manifests/{cid}", timeout=120)

    stop_container("ipfs-node-1")

    response = httpx.get(f"{BASE['node2']}/files/{cid}", timeout=60)
    assert response.status_code == 200, response.text
    assert response.content == data


def test_restarted_node_asks_for_data(cluster: None) -> None:
    """Нода с пустой БД и тем же адресом сама просит данные при старте."""
    compose("up", "-d", "ipfs-node-1", "ipfs-node-2")
    wait_http(f"{BASE['node1']}/health")
    wait_http(f"{BASE['node2']}/health")

    data = os.urandom(150_000)
    upload = upload_file(PORTS["node1"], "restart.bin", data)
    cid = upload["cid"]
    wait_http(f"{BASE['node2']}/manifests/{cid}", timeout=120)

    # Стираем базу второй ноды и поднимаем её заново.
    compose("stop", "ipfs-node-2")
    reset_database("ipfs_node2")
    compose("up", "-d", "ipfs-node-2")
    wait_http(f"{BASE['node2']}/health")

    # Нода просит данные сама — ждём, пока они доедут.
    wait_http(f"{BASE['node2']}/manifests/{cid}", timeout=120)
    response = httpx.get(f"{BASE['node2']}/files/{cid}", timeout=60)
    assert response.status_code == 200, response.text
    assert response.content == data
