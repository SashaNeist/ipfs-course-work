# Мини-IPFS

Учебное IPFS-подобное хранилище: файл режется на блоки, блок адресуется
SHA-256 (CID), манифест хранит порядок блоков, узлы реплицируют данные по HTTP.
Два сервиса — `ipfs-node` (две ноды) и `uploader` — запускаются через docker compose.

## Запуск

```powershell
Copy-Item .env.example .env
docker compose up --build -d
docker compose ps
```

| Сервис   | Swagger                    |
| -------- | -------------------------- |
| нода 1   | http://localhost:8001/docs |
| нода 2   | http://localhost:8002/docs |
| uploader | http://localhost:8080/docs |

## Ручки узла

| Метод     | Путь                                | Назначение                   |
| --------- | ----------------------------------- | ---------------------------- |
| PUT       | `/files`                            | загрузить файл, получить CID |
| GET       | `/files/{cid}`                      | скачать файл                 |
| GET       | `/manifests/{cid}`                  | манифест                     |
| GET       | `/blocks/{cid}`                     | блок                         |
| PUT       | `/blocks/{cid}`, `/manifests/{cid}` | приём данных от пира         |
| POST, GET | `/peers`                            | регистрация пира и реестр    |
| GET       | `/health`                           | состояние узла               |

## Проверка вручную

```powershell
$resp = curl.exe -s -X PUT http://localhost:8001/files -F "file=@README.md" | ConvertFrom-Json
$resp.cid

curl.exe -s -o demo.bin "http://localhost:8002/files/$($resp.cid)"
(Get-FileHash README.md).Hash -eq (Get-FileHash demo.bin).Hash   # True

docker compose stop ipfs-node-1
curl.exe -s -o demo2.bin "http://localhost:8002/files/$($resp.cid)"
(Get-FileHash demo.bin).Hash -eq (Get-FileHash demo2.bin).Hash   # True
docker compose start ipfs-node-1
```

Uploader генерирует PNG: `POST http://localhost:8080/upload`.

## Третья нода

```powershell
# на новом volume база создаётся init-скриптом, на существующем — один раз вручную
docker compose exec -T postgres psql -U ipfs -d postgres -c "CREATE DATABASE ipfs_node3;"
docker compose --profile extra up -d ipfs-node-3
```

Нода доступна на http://localhost:8003, сама регистрируется у первых двух
и получает backfill. Остановить: `docker compose --profile extra stop ipfs-node-3`.

## Тесты

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest                  # юнит-тесты
.\.venv\Scripts\python.exe -m pytest -m integration   # сценарий с docker stop
```

## Данные

PostgreSQL, volume `pgdata`, у каждой ноды своя база (`ipfs_node1`, `ipfs_node2`).
`docker compose down` данные сохраняет, `docker compose down -v` удаляет.

# Узнать ip сети, для того чтобы открыть на другом устройстве

Get-NetIPAddress -AddressFamily IPv4 |
Where-Object { $_.IPAddress -notlike "127.\*" -and $_.IPAddress -notlike "169.254.\*" } |
Select-Object IPAddress, InterfaceAlias

## Настройки

| Переменная           | По умолчанию | Смысл                                             |
| -------------------- | ------------ | ------------------------------------------------- |
| `CHUNK_SIZE`         | 262144       | размер чанка                                      |
| `BACKFILL_LIMIT`     | 0            | сколько манифестов отдавать новому пиру (0 — все) |
| `DISCOVERY_INTERVAL` | 10           | период опроса сети, с                             |
| `PEER_TIMEOUT`       | 5            | таймаут запроса к пиру, с                         |

## Структура

```
ipfs_node/app.py    узел: чанки, CID, PostgreSQL, репликация и обнаружение пиров
uploader/app.py     генерация PNG и отправка на узел
tests/              юнит-тест и интеграционный сценарий
docker/postgres/    создание баз ipfs_node1 и ipfs_node2
```
