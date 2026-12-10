"""Интеграционный тест: загрузка на первую ноду и скачивание со второй."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

import httpx
import pytest

pytestmark = pytest.mark.integration

PROJECT = "mini-ipfs-test"
ROOT = Path(__file__).resolve().parents[1]
PORTS = {"node1": 18001, "node2": 18002}
BASE = {name: f"http://127.0.0.1:{port}" for name, port in PORTS.items()}


def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "NODE1_PORT": str(PORTS["node1"]),
        "NODE2_PORT": str(PORTS["node2"]),
        "PG_PORT": "18033",
    }
    return subprocess.run(
        ["docker", "compose", "-p", PROJECT, *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=900,
        check=check,
    )


def wait_http(url: str, timeout: float = 180.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if httpx.get(url, timeout=5).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(1)
    raise AssertionError(f"не дождались {url}")


@pytest.fixture(scope="module")
def cluster():
    if shutil.which("docker") is None:
        pytest.skip("Docker недоступен")
    compose("down", "-v", check=False)
    compose("up", "--build", "-d", "postgres", "ipfs-node-1")
    try:
        wait_http(f"{BASE['node1']}/health")
        yield
    finally:
        compose("down", "-v", check=False)


def test_upload_and_download_from_second_node(cluster: None) -> None:
    data = os.urandom(200_000)
    response = httpx.put(
        f"{BASE['node1']}/files",
        files={"file": ("file.bin", data, "application/octet-stream")},
        timeout=60,
    )
    assert response.status_code == 201
    cid_value = response.json()["cid"]

    compose("up", "-d", "ipfs-node-2")
    wait_http(f"{BASE['node2']}/health")
    wait_http(f"{BASE['node2']}/manifests/{cid_value}", timeout=120)

    container = compose("ps", "-q", "ipfs-node-1").stdout.strip()
    subprocess.run(["docker", "stop", container], check=True, capture_output=True, timeout=120)

    downloaded = httpx.get(f"{BASE['node2']}/files/{cid_value}", timeout=60)
    assert downloaded.status_code == 200
    assert downloaded.content == data
