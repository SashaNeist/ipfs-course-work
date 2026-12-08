"""Демонстрация репликации.

Загружает файл, останавливает первую ноду, скачивает файл со второй
и сравнивает SHA-256.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def http(method: str, url: str, data: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[int, bytes]:
    """Один HTTP-запрос без сторонних библиотек."""
    request = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), exc.read()


def wait_health(url: str, timeout: float = 180.0) -> None:
    """Ждать готовности узла."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            status, _ = http("GET", f"{url}/health")
        except OSError:
            status = 0
        if status == 200:
            return
        time.sleep(1)
    raise SystemExit(f"Узел {url} не поднялся за {timeout:.0f} с")


def upload(url: str, file_name: str, content: bytes) -> dict:
    """PUT /files с multipart/form-data."""
    boundary = f"----minipfs{uuid.uuid4().hex}"
    body = b"".join(
        [
            f"--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="file"; filename="{file_name}"\r\n'.encode(),
            b"Content-Type: application/octet-stream\r\n\r\n",
            content,
            f"\r\n--{boundary}--\r\n".encode(),
        ]
    )
    status, raw = http(
        "PUT",
        f"{url}/files",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    if status != 201:
        raise SystemExit(f"Загрузка не удалась: HTTP {status} {raw[:300]!r}")
    return json.loads(raw)


def compose(*args: str, project: str) -> subprocess.CompletedProcess[str]:
    """docker compose в каталоге проекта."""
    return subprocess.run(
        ["docker", "compose", "-p", project, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=300,
    )


def stop_node(service: str, project: str) -> str:
    """Остановить контейнер и вернуть его id."""
    container_id = compose("ps", "-q", service, project=project).stdout.strip()
    if not container_id:
        raise SystemExit(f"Контейнер {service} не найден")
    subprocess.run(["docker", "stop", container_id], check=True, capture_output=True, timeout=120)
    return container_id


def main() -> int:
    parser = argparse.ArgumentParser(description="Демонстрация репликации mini-IPFS")
    parser.add_argument("--node1", default="http://127.0.0.1:8001")
    parser.add_argument("--node2", default="http://127.0.0.1:8002")
    parser.add_argument("--size", type=int, default=300_000, help="Размер файла в байтах")
    parser.add_argument("--project", default="mini-ipfs", help="Имя compose-проекта")
    parser.add_argument("--no-restore", action="store_true", help="Не поднимать ноду 1 обратно")
    args = parser.parse_args()

    print("1) Проверяю готовность нод ...")
    for url in (args.node1, args.node2):
        wait_health(url)
        print(f"   {url} — ok")

    content = os.urandom(args.size)
    file_name = f"demo-{int(time.time())}.bin"
    digest = hashlib.sha256(content).hexdigest()

    print(f"\n2) Загружаю {file_name} ({args.size} байт) на ноду 1 ...")
    uploaded = upload(args.node1, file_name, content)
    cid = uploaded["cid"]
    print(f"   CID: {cid}")
    print(f"   блоков: {uploaded['chunk_count']}, реплицировано на: {uploaded['replicated_to'] or '—'}")

    print("\n3) Останавливаю ноду 1 (docker stop) ...")
    stop_node("ipfs-node-1", args.project)
    print("   нода 1 остановлена")

    print("\n4) Скачиваю файл с ноды 2 ...")
    status, downloaded = http("GET", f"{args.node2}/files/{cid}")
    if status != 200:
        print(f"   ОШИБКА: HTTP {status}")
        return 1
    actual = hashlib.sha256(downloaded).hexdigest()
    print(f"   получено {len(downloaded)} байт")
    print(f"   SHA-256 совпадает: {actual == digest}")

    if not args.no_restore:
        print("\n5) Поднимаю ноду 1 обратно ...")
        compose("start", "ipfs-node-1", project=args.project)

    if actual != digest:
        print("\nРЕЗУЛЬТАТ: данные повреждены")
        return 1
    print("\nРЕЗУЛЬТАТ: репликация работает — файл скачан с другой ноды после остановки первой")
    return 0


if __name__ == "__main__":
    sys.exit(main())
