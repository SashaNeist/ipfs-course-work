# Консольные команды проекта

Краткий справочник: запуск, проверки, тесты, демонстрация, база, git.
Все команды выполняются из корня проекта:

```powershell
cd "D:\Учеба\2026-2027\Python\ipfs-course"
```

## 1. Подготовка окружения (один раз)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt -r ipfs_node\requirements.txt -r uploader\requirements.txt
```

Или одной командой (создаст venv, поставит зависимости, прогонит тесты):

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1
```

## 2. Запуск и остановка стенда

```powershell
Copy-Item .env.example .env          # один раз, локальные настройки
docker compose up --build -d         # собрать образы и запустить
docker compose up -d --remove-orphans # убрать контейнеры удалённых сервисов
docker compose ps                    # статусы и порты
docker compose logs -f ipfs-node-1   # логи в реальном времени
docker compose restart ipfs-node-1   # перезапуск ноды (данные сохраняются)
docker compose stop ipfs-node-1      # остановить ноду
docker compose start ipfs-node-1     # поднять обратно
docker compose down                  # остановить всё, данные сохранить
docker compose down -v               # остановить и удалить данные (volume)
docker compose build --no-cache      # пересобрать образы с нуля
```

## 3. Проверка, что всё живо

```powershell
curl.exe -s http://localhost:8001/health
curl.exe -s http://localhost:8002/health
curl.exe -s http://localhost:8080/health
curl.exe -s http://localhost:8001/peers
curl.exe -s http://localhost:8001/stats
```

Ожидается `status":"ok"`, `database":true`, `peers_online":1`.

## 4. Загрузка и скачивание вручную

```powershell
# загрузка своего файла на первую ноду
$resp = curl.exe -s -X PUT http://localhost:8001/files -F "file=@README.md" | ConvertFrom-Json
$resp.cid
$resp.replicated_to

# манифест со второй ноды
curl.exe -s "http://localhost:8002/manifests/$($resp.cid)"

# скачивание со второй ноды и сверка
curl.exe -s -o demo.bin "http://localhost:8002/files/$($resp.cid)"
(Get-FileHash README.md).Hash -eq (Get-FileHash demo.bin).Hash

# проверка отказа: остановить первую ноду и скачать снова
docker compose stop ipfs-node-1
curl.exe -s -o demo2.bin "http://localhost:8002/files/$($resp.cid)"
(Get-FileHash demo.bin).Hash -eq (Get-FileHash demo2.bin).Hash
docker compose start ipfs-node-1
```

## 5. Генерация файла через uploader

```powershell
# картинка (seed делает результат воспроизводимым)
$art = curl.exe -s -X POST "http://localhost:8080/upload/generate?kind=image&width=800&height=600&seed=42" | ConvertFrom-Json
$art.cid
$art.download_url

# скачать с другой ноды и открыть
curl.exe -s -o art.png "http://localhost:8002/files/$($art.cid)"
Start-Process art.png

# звук
curl.exe -s -X POST "http://localhost:8080/upload/generate?kind=audio&duration=2&seed=1" | ConvertFrom-Json
```

## 6. Демонстрация одним скриптом

```powershell
.\.venv\Scripts\python.exe .\scripts\demo.py
```

Скрипт сам: проверяет сервисы, генерирует PNG, загружает README на ноду 1,
читает манифест и скачивает файл с ноды 2, делает `docker stop` ноды 1,
скачивает повторно, возвращает ноду, показывает пиров и счётчики БД.
Файлы результатов — в `demo-output/`.

## 7. Тесты

```powershell
# только юнит-тесты (без Docker)
.\.venv\Scripts\python.exe -m pytest

# только интеграционные (поднимают отдельный стенд на 18001/18002)
.\.venv\Scripts\python.exe -m pytest -m integration

# всё сразу
.\.venv\Scripts\python.exe -m pytest -m "not integration or integration"

# скрипт: всё сразу + путь к отчёту
powershell -ExecutionPolicy Bypass -File .\scripts\run_all_tests.ps1

# один тест или файл
.\.venv\Scripts\python.exe -m pytest tests\test_core.py::test_split_by_chunk_size -v
.\.venv\Scripts\python.exe -m pytest tests\test_core.py -v
```

После прогона обновляется `test-report.txt` в корне проекта.

## 8. База данных

```powershell
# счётчики в первой ноде
docker compose exec -T postgres psql -U ipfs -d ipfs_node1 -c "SELECT count(*) AS blocks, sum(size) AS bytes FROM blocks;"
docker compose exec -T postgres psql -U ipfs -d ipfs_node1 -c "SELECT file_name, chunk_count FROM manifests ORDER BY created_at DESC LIMIT 5;"
docker compose exec -T postgres psql -U ipfs -d ipfs_node1 -c "SELECT node_id, url, online FROM peers;"

# вторая нода — своя база
docker compose exec -T postgres psql -U ipfs -d ipfs_node2 -c "SELECT count(*) FROM blocks;"
```

## 9. Git

```powershell
git status
git log --oneline -5
git add -A
git commit -m "сообщение"
git push
```

## 10. Если что-то не работает

| Симптом | Что делать |
|---|---|
| `docker: команда не найдена` | Docker Desktop не запущен или не в PATH; открыть новый терминал |
| `port is already allocated` | занят порт: изменить `NODE1_PORT` в `.env` и `docker compose up -d` |
| `database "ipfs_node1" does not exist` | старый volume: `docker compose down -v` (удалит данные) |
| `curl` выдаёт объект вместо текста | в PowerShell использовать `curl.exe` |
| `ModuleNotFoundError` в pytest | запускать через `.\.venv\Scripts\python.exe -m pytest` |
| нода unhealthy | `docker compose logs ipfs-node-1`, затем `docker compose restart ipfs-node-1` |
| `Permission denied` для `.pytest_cache` | кэш pytest отключён в `pytest.ini`; папку можно удалить |

## 11. Посмотреть базу наглядно (pgAdmin)

```powershell
docker compose --profile tools up -d pgadmin
# http://localhost:5050 — admin@example.com / admin
```

В pgAdmin: Add New Server → Host `postgres`, Port `5432`, Maintenance DB `ipfs`,
User `ipfs`, Password `ipfs`. Дальше Databases → ipfs_node1 → Schemas → public → Tables.

Подробнее — [docker/postgres/README.md](../docker/postgres/README.md).

## 12. Адреса

| Сервис | URL |
|---|---|
| Swagger ноды 1 | http://localhost:8001/docs |
| Swagger ноды 2 | http://localhost:8002/docs |
| Swagger uploader | http://localhost:8080/docs |
| Репозиторий | https://github.com/SashaNeist/ipfs-course-work |
