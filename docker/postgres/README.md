# Работа с базой данных

Один контейнер PostgreSQL, но **отдельная база на каждый узел**: `ipfs_node1` и
`ipfs_node2`. Это сделано специально: если бы обе ноды смотрели в одну базу,
вторая видела бы данные первой, и репликация была бы фиктивной.

## Как создаётся

1. **Контейнер** — сервис `postgres` в `docker-compose.yml` (`postgres:16-alpine`).
   Данные лежат в volume `pgdata`.
2. **Базы узлов** — при первом старте с пустым volume PostgreSQL выполняет
   `docker/postgres/init/01-create-databases.sql`:
   `CREATE DATABASE ipfs_node1; CREATE DATABASE ipfs_node2;`
   Повторно скрипт не выполняется: если volume уже есть, он пропускается.
3. **Таблицы** — создаёт сам узел при подключении (`ipfs_node/storage.py`,
   `CREATE_TABLES_SQL`), идемпотентно через `CREATE TABLE IF NOT EXISTS`.

## Схема

| Таблица | Поля | Назначение |
|---|---|---|
| `blocks` | `cid PK`, `size`, `data BYTEA`, `source`, `created_at` | блоки (чанки) |
| `manifests` | `cid PK`, `size`, `chunk_count`, `file_name`, `document JSONB`, `created_at` | манифесты файлов |
| `peers` | `url PK`, `node_id`, `online`, `last_seen`, `discovered_at` | реестр пиров |

Первичные ключи — единственные индексы. Запись идемпотентна:
`INSERT ... ON CONFLICT (cid) DO NOTHING`.

## Консоль psql

```powershell
# интерактивно (внутри: \l — базы, \dt — таблицы, \d blocks — структура, \q — выход)
docker compose exec postgres psql -U ipfs -d ipfs_node1

# разовые запросы
docker compose exec -T postgres psql -U ipfs -d postgres -c "\l"
docker compose exec -T postgres psql -U ipfs -d ipfs_node1 -c "\dt"
docker compose exec -T postgres psql -U ipfs -d ipfs_node1 -c "SELECT count(*) AS blocks, sum(size) AS bytes FROM blocks;"
docker compose exec -T postgres psql -U ipfs -d ipfs_node1 -c "SELECT file_name, chunk_count FROM manifests ORDER BY created_at DESC LIMIT 5;"
docker compose exec -T postgres psql -U ipfs -d ipfs_node1 -c "SELECT node_id, url, online FROM peers;"
```

## Графический клиент: pgAdmin

В compose добавлен необязательный сервис `pgadmin` под профилем `tools`,
поэтому обычный `docker compose up` его не запускает.

```powershell
docker compose --profile tools up -d pgadmin
```

Открыть <http://localhost:5050>, войти `admin@example.com` / `admin` (меняются в `.env`:
`PGADMIN_EMAIL`, `PGADMIN_PASSWORD`).

Добавить сервер: **Add New Server** →

* Name: `mini-ipfs`
* Connection → Host name/address: `postgres` (имя сервиса внутри docker-сети)
* Port: `5432`
* Maintenance database: `ipfs`
* Username: `ipfs`, Password: `ipfs`

Дальше в дереве: `mini-ipfs → Databases → ipfs_node1 → Schemas → public → Tables`
— `blocks`, `manifests`, `peers`. Правый клик по таблице → **View/Edit Data**
или **Query Tool** для SQL.

Остановить: `docker compose --profile tools stop pgadmin`.

## Графический клиент: DBeaver

Если pgAdmin не нужен, можно подключиться напрямую. Порт PostgreSQL по умолчанию
не публикуется; раскомментируй в `docker-compose.yml` у сервиса `postgres`:

```yaml
    ports:
      - "127.0.0.1:5433:5432"
```

и выполни `docker compose up -d postgres`. В DBeaver: host `localhost`, port
`5433`, database `ipfs_node1`, user `ipfs`, password `ipfs`.

## Резервная копия и восстановление

```powershell
# сохранить базу первой ноды в файл
docker compose exec -T postgres pg_dump -U ipfs -d ipfs_node1 -f /tmp/backup.sql
docker compose cp postgres:/tmp/backup.sql .\backup_node1.sql

# восстановить
docker compose cp .\backup_node1.sql postgres:/tmp/restore.sql
docker compose exec -T postgres psql -U ipfs -d ipfs_node1 -f /tmp/restore.sql
```

## Пересоздать одну базу

Данные этой ноды пропадут, таблицы создадутся заново при старте узла.

```powershell
docker compose exec -T postgres psql -U ipfs -d postgres -c "DROP DATABASE ipfs_node1 WITH (FORCE);"
docker compose exec -T postgres psql -U ipfs -d postgres -c "CREATE DATABASE ipfs_node1;"
docker compose restart ipfs-node-1
```

## Полный сброс

```powershell
docker compose down -v      # удаляет volume pgdata со всеми базами
docker compose up --build -d
```

## Если что-то не так

| Симптом | Причина и решение |
|---|---|
| `database "ipfs_node1" does not exist` | volume создан до появления init-скрипта: `docker compose down -v` и заново |
| `FATAL: password authentication failed` | пароль в `DATABASE_URL` не совпадает с `POSTGRES_PASSWORD` в `.env` |
| узел не стартует, в логах `Connect call failed` | PostgreSQL ещё не готов: `docker compose logs postgres`, подождать healthy |
| pgAdmin не открывается | не запущен профиль: `docker compose --profile tools up -d pgadmin` |
| таблицы пустые после загрузки | смотри не ту базу: у ноды 1 — `ipfs_node1`, у ноды 2 — `ipfs_node2` |

## Безопасность

Пароль по умолчанию `ipfs` подходит только для локального стенда. Порт
PostgreSQL наружу не публикуется (кроме варианта с DBeaver, где он привязан к
`127.0.0.1`), поэтому база доступна только внутри docker-сети. Для публичного
развёртывания нужны отдельный пароль, TLS и ограничение доступа.
