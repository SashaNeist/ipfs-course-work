#!/usr/bin/env python3
"""Демонстрация мини-IPFS из консоли: загрузка, репликация, отказ ноды.

Скрипт использует только стандартную библиотеку и docker compose.

Что делает:
1. проверяет, что обе ноды, PostgreSQL и uploader живы;
2. генерирует PNG через uploader и скачивает её со второй ноды;
3. загружает README.md на первую ноду, читает манифест и скачивает файл
   со второй ноды, сравнивая байты;
4. останавливает первую ноду (docker stop), снова скачивает файл со второй,
   сравнивает и возвращает ноду в строй;
5. показывает реестр пиров и счётчики блоков в PostgreSQL.

Запуск (из корня проекта, стенд уже поднят):

    python scripts/demo.py
    python scripts/demo.py --node1 http://localhost:8001 --node2 http://localhost:8002

Файлы сохраняются в каталог demo-output/.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "demo-output"


class DemoError(RuntimeError):
    """Ошибка демонстрации."""


def http(
    method: str,
    url: str,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 60.0,
) -> tuple[int, bytes]:
    """HTTP-запрос без сторонних библиотек."""
    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        reason = getattr(exc, "reason", exc)
        raise DemoError(f"{method} {url}: {reason}") from exc


def get_json(url: str) -> dict:
    status, raw = http("GET", url)
    if status != 200:
        raise DemoError(f"GET {url} вернул {status}: {raw[:200]!r}")
    return json.loads(raw)


def post_json(url: str) -> dict:
    status, raw = http("POST", url)
    if status not in (200, 201):
        raise DemoError(f"POST {url} вернул {status}: {raw[:200]!r}")
    return json.loads(raw)


def upload_multipart(base_url: str, path: Path) -> dict:
    """PUT /files с multipart/form-data."""
    boundary = f"----miniipfs{uuid.uuid4().hex}"
    body = b"".join(
        [
            f"--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'.encode(),
            b"Content-Type: application/octet-stream\r\n\r\n",
            path.read_bytes(),
            f"\r\n--{boundary}--\r\n".encode(),
        ]
    )
    status, raw = http(
        "PUT",
        f"{base_url}/files",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    if status != 201:
        raise DemoError(f"Загрузка вернула {status}: {raw[:300]!r}")
    return json.loads(raw)


def wait_health(url: str, timeout: float = 120.0) -> dict:
    """Ждать GET /health = 200."""
    deadline = time.monotonic() + timeout
    last = "нет ответа"
    while time.monotonic() < deadline:
        try:
            status, raw = http("GET", f"{url}/health", timeout=5)
            if status == 200:
                return json.loads(raw)
            last = f"HTTP {status}"
        except DemoError as exc:
            last = str(exc)
        time.sleep(1)
    raise DemoError(f"{url}/health не поднялся: {last}")


def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """docker compose в каталоге проекта."""
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=check,
        timeout=300,
    )


def stop_node_one(service: str = "ipfs-node-1") -> None:
    """Остановить контейнер ноды через docker stop."""
    container_id = compose("ps", "-q", service).stdout.strip().splitlines()
    if not container_id:
        raise DemoError(f"Контейнер {service} не найден")
    subprocess.run(
        ["docker", "stop", container_id[0]],
        check=True,
        capture_output=True,
        timeout=120,
    )


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def step(title: str) -> None:
    print(f"\n== {title}")


def check(condition: bool, message: str) -> None:
    print(f"  [{'OK' if condition else 'FAIL'}] {message}")
    if not condition:
        raise DemoError(message)


def run(node1: str, node2: str, uploader: str) -> None:
    OUTPUT.mkdir(exist_ok=True)

    step("Проверка сервисов")
    for name, url in (("нода 1", node1), ("нода 2", node2), ("uploader", uploader)):
        health = wait_health(url)
        if "peers_online" in health:
            print(f"  {name}: {health['node_id']}, пиров онлайн: {health['peers_online']}")
        else:
            print(f"  {name}: {health.get('status')}, узел: {health.get('node_url')}")

    step("Генерация PNG через uploader")
    art = post_json(f"{uploader}/upload/generate?kind=image&seed=42")
    print(f"  cid: {art['cid']}")
    print(f"  файл: {art['file_name']}, {art['size']} байт, узел: {art['node_url']}")
    print(f"  реплицировано на: {', '.join(art['replicated_to']) or '—'}")
    status, image = http("GET", f"{node2}/files/{art['cid']}")
    check(status == 200 and sha256(image) == art["sha256"], "картинка скачана со второй ноды и совпала")
    (OUTPUT / "art.png").write_bytes(image)
    print(f"  сохранено: {OUTPUT / 'art.png'}")

    step("Загрузка README.md на первую ноду")
    source = ROOT / "README.md"
    uploaded = upload_multipart(node1, source)
    print(f"  cid: {uploaded['cid']}")
    print(f"  блоков: {uploaded['chunk_count']}, размер: {uploaded['size']} байт")
    print(f"  реплицировано на: {', '.join(uploaded['replicated_to']) or '—'}")
    manifest = get_json(f"{node2}/manifests/{uploaded['cid']}")
    check(manifest["chunks"] and manifest["file_name"] == "README.md", "манифест найден на второй ноде")

    step("Скачивание со второй ноды")
    status, downloaded = http("GET", f"{node2}/files/{uploaded['cid']}")
    check(status == 200 and downloaded == source.read_bytes(), "файл совпал с исходным")

    step("Остановка первой ноды и повторное скачивание")
    stop_node_one()
    print("  нода 1 остановлена (docker stop)")
    try:
        status, after_stop = http("GET", f"{node2}/files/{uploaded['cid']}")
        check(status == 200 and after_stop == source.read_bytes(), "вторая нода отдала файл без первой")
        (OUTPUT / "after-stop.bin").write_bytes(after_stop)
    finally:
        compose("start", "ipfs-node-1", check=False)
        wait_health(node1)
        print("  нода 1 снова запущена")

    step("Реестр пиров и данные в PostgreSQL")
    peers = json.loads(http("GET", f"{node1}/peers")[1])
    for peer in peers:
        print(f"  {peer['node_id']}: {peer['url']}, online={peer['online']}")
    result = compose(
        "exec", "-T", "postgres", "psql", "-U", "ipfs", "-d", "ipfs_node1",
        "-c", "SELECT count(*) AS blocks, sum(size) AS bytes FROM blocks;",
        check=False,
    )
    print(result.stdout.strip() or result.stderr.strip())

    print("\nИтог: загрузка, репликация и доступность после отказа проверены.")
    print(f"Swagger: {node1}/docs, {node2}/docs, {uploader}/docs")


def main() -> int:
    parser = argparse.ArgumentParser(description="Демонстрация мини-IPFS из консоли")
    parser.add_argument("--node1", default="http://localhost:8001")
    parser.add_argument("--node2", default="http://localhost:8002")
    parser.add_argument("--uploader", default="http://localhost:8080")
    args = parser.parse_args()

    try:
        run(args.node1.rstrip("/"), args.node2.rstrip("/"), args.uploader.rstrip("/"))
    except DemoError as exc:
        print(f"\nОШИБКА: {exc}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as exc:
        print(f"\nОШИБКА docker compose: {exc.stderr or exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
