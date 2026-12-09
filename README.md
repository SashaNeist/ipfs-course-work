# Мини-IPFS

Учебное IPFS-подобное хранилище: файл режется на блоки, блоки адресуются
SHA-256 (CID), манифест хранит их порядок, а ноды реплицируют данные друг
другу по HTTP. Два сервиса — `ipfs-node` (2 экземпляра) и `uploader` —
поднимаются через `docker compose`.

## Требования

* **Docker** с плагином Compose v2 — для запуска проекта.
* **Python 3.10+** — только для запуска тестов (в контейнерах 3.12).

Если Docker не установлен: [docs/INSTALL_DOCKER.md](docs/INSTALL_DOCKER.md).

## Запуск

```bash
git clone https://github.com/SashaNeist/ipfs-course-work ipfs-course
cd ipfs-course

cp .env.example .env          # Windows: Copy-Item .env.example .env
docker compose up --build -d
docker compose ps             # все сервисы healthy/running
```

| Сервис | Адрес | Swagger |
|---|---|---|
| `ipfs-node-1` | http://localhost:8001 | http://localhost:8001/docs |
| `ipfs-node-2` | http://localhost:8002 | http://localhost:8002/docs |
| `uploader` | http://localhost:8080 | http://localhost:8080/docs |

Проверка:

```bash
curl -s http://localhost:8001/health
# {"status":"ok","node_id":"node1","version":"1.0.0","database":true,"peers_online":1}
```

## Как загрузить файл

**Через Swagger:** открыть `http://localhost:8001/docs` → `PUT /files` →
*Try it out* → выбрать файл → *Execute*. В ответе будет `cid`.

**Через curl (PowerShell):**

```powershell
"привет" | Out-File -Encoding utf8 hello.txt
$resp = curl.exe -s -X PUT http://localhost:8001/files -F "file=@hello.txt" | ConvertFrom-Json
$resp.cid

# скачать с другой ноды
curl.exe -s -o hello2.txt "http://localhost:8002/files/$($resp.cid)"
```

**Сгенерировать файл кодом (uploader):**

```powershell
curl.exe -s -X POST "http://localhost:8080/upload/generate?kind=image&seed=42"
curl.exe -s -X POST "http://localhost:8080/upload/generate?kind=audio&duration=2&seed=1"
```

## Ручки узла

| Метод | Путь | Назначение |
|---|---|---|
| `PUT` | `/files` | загрузить файл (multipart), получить CID |
| `GET` | `/files/{cid}` | скачать и собрать файл |
| `GET` | `/manifests/{cid}` | манифест (JSON со списком блоков) |
| `GET` | `/blocks/{cid}` | отдать один блок |
| `POST` | `/blocks`, `/manifests` | принять данные от пира (репликация) |
| `POST`, `GET` | `/peers` | регистрация пира и реестр сети |
| `GET` | `/health`, `/stats` | состояние узла |

## Тесты

Полный справочник консольных команд — [tests/README.md](tests/README.md).

Окружение для тестов (один раз):

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt -r ipfs_node\requirements.txt -r uploader\requirements.txt
```

На Windows всё сразу (venv + зависимости + юнит-тесты):

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1
```

**Одной командой сразу юнит + интеграционные** (нужен Docker):

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_all_tests.ps1
# то же самое вручную (маркер-тавтология: PowerShell не передаёт пустой -m ""):
.\.venv\Scripts\python.exe -m pytest -m "not integration or integration"
```

После **каждого** прогона в корне проекта обновляется `test-report.txt`:
дата, окружение, список тестов с описанием, статусом и временем, итог.
Консоль работает в режиме `-v`, поэтому имена тестов видны и там.

Юнит-тесты отдельно (Docker не нужен):

```powershell
.\.venv\Scripts\python.exe -m pytest
# 15 passed, 2 deselected
```

Интеграционные отдельно (поднимают свой стенд на 18001/18002):

```powershell
.\.venv\Scripts\python.exe -m pytest -m integration
# 2 passed
```

Что проверяют интеграционные тесты:

1. загрузка на первую ноду → поднимается вторая → `docker stop` первой →
   файл скачивается со второй;
2. нода перезапущена с пустой базой и тем же адресом → сама просит данные
   при старте (`request_backfill`) и снова отдаёт файл.

## Остановка и данные

```bash
docker compose down        # остановить, данные в volume pgdata сохраняются
docker compose down -v     # остановить и удалить данные
docker compose logs -f ipfs-node-1
```

Графический просмотр базы (pgAdmin) и работа с PostgreSQL — [docker/postgres/README.md](docker/postgres/README.md).

## Документы

* [Отчёт по курсовой работе](docs/reports/Отчёт_по_курсовой_работе_mini-IPFS.docx)
* [Отчёт по тестированию](docs/reports/Отчёт_по_тестированию_mini-IPFS.docx)
* [Карта проекта](docs/reports/Карта_проекта_mini-IPFS.docx)

## Структура

```
ipfs_node/          узел: FastAPI, CID, чанки, манифест, PostgreSQL, репликация
uploader/           генератор PNG/WAV и клиент узла
tests/              unit (test_core) и интеграция в Docker (test_docker_replication)
docker/postgres/    создание БД ipfs_node1 и ipfs_node2
scripts/            демонстрация и настройка Windows
docs/               установка Docker
```

Подробное описание архитектуры, алгоритмов и результатов тестирования —
в отчёте (docx).
