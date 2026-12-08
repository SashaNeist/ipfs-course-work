# Установка и настройка Docker

Проект собирается и запускается через `docker compose`, поэтому Docker —
единственное «внешнее» требование к машине. Python, PostgreSQL и зависимости
внутри контейнеров ставятся сами.

> Проверить, установлен ли Docker, можно так:
>
> ```bash
> docker --version
> docker compose version
> docker info
> ```
>
> Если команды не найдены — устанавливайте по инструкции ниже.

---

## 1. Windows 10/11

### 1.1. Что нужно заранее

1. **Windows 10 21H2+ или Windows 11** (64-бит).
2. **Виртуализация включена в BIOS/UEFI** (Intel VT-x / AMD-V). Проверить:
   `Ctrl+Shift+Esc` → «Производительность» → «ЦП» → строка «Виртуализация: Включена».
3. **WSL2** — подсистема Linux, на ней работает Docker Desktop.

### 1.2. Установить WSL2 (если ещё нет)

Откройте **PowerShell от имени администратора**:

```powershell
wsl --install
wsl --set-default-version 2
wsl --update
wsl --status
```

`wsl --status` должен показать версию по умолчанию 2. Если после установки
просит перезагрузку — перезагрузите компьютер.

Проверить установленные дистрибутивы: `wsl -l -v`.

### 1.3. Установить Docker Desktop

**Способ 1 — winget (быстрее всего).** В PowerShell:

```powershell
winget install -e --id Docker.DockerDesktop
```

**Способ 2 — вручную.** Скачайте установщик с официального сайта:
<https://www.docker.com/products/docker-desktop/> → *Download for Windows* →
запустите `Docker Desktop Installer.exe` → галочка **«Use WSL 2 instead of
Hyper-V»** → Install.

После установки:

1. Перезагрузите компьютер (или хотя бы выйдите из сессии).
2. Запустите **Docker Desktop** из меню «Пуск» и дождитесь, пока значок
   кита в трее перестанет «бегать» (статус *Engine running*).
3. Откройте **новый** терминал PowerShell (важно: PATH обновляется при
   старте терминала) и проверьте:

```powershell
docker --version
docker compose version
docker run --rm hello-world
```

Последняя команда должна напечатать «Hello from Docker!».

### 1.4. Настройки Docker Desktop (рекомендуемые)

*Settings* → *General*: включён **Use the WSL 2 based engine**.
*Settings* → *Resources*: дайте Docker хотя бы **4 ГБ RAM** и **2 CPU**
(проекту хватает с запасом).
*Settings* → *Resources* → *File sharing*: каталог проекта должен быть
доступен (для WSL2-бэкенда файлы на `C:\` доступны по умолчанию).

---

## 2. Linux (Ubuntu/Debian)

```bash
# 1. Репозиторий Docker
sudo apt update
sudo apt install -y ca-certificates curl gnupg
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

# 2. Docker Engine + compose-плагин
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin

# 3. Чтобы не писать sudo перед каждой командой
sudo usermod -aG docker "$USER"
newgrp docker

# 4. Проверка
docker run --rm hello-world
docker compose version
```

---

## 3. macOS

1. Установите [Docker Desktop для Mac](https://www.docker.com/products/docker-desktop/)
   (Apple Silicon — версия *Apple Silicon*, Intel — *Intel Chip*).
2. Запустите приложение, дождитесь статуса *Engine running*.
3. Проверьте: `docker --version && docker compose version && docker run --rm hello-world`.

Альтернатива без Docker Desktop: `brew install colima docker docker-compose`
и `colima start`.

---

## 4. Типичные проблемы

| Симптом | Причина и решение |
|---|---|
| `docker: команда не найдена` | Терминал открыт до установки. Закройте и откройте PowerShell заново. На Linux проверьте `/usr/bin/docker`. |
| `Cannot connect to the Docker daemon` | Docker Desktop не запущен (Windows/macOS) или служба `docker` не работает: `sudo systemctl start docker`. |
| `WSL 2 installation is incomplete` | Выполните `wsl --update` и перезагрузитесь. |
| `Hardware assisted virtualization ... not enabled` | Включите VT-x/AMD-V в BIOS. На Windows также может мешать отключённый Hyper-V/«Изолированный контейнер». |
| `docker compose` не распознаётся, а `docker-compose` да | Старый Docker Compose v1. Поставьте плагин v2 (`docker-compose-plugin`) — проект рассчитан на `docker compose`. |
| `permission denied while trying to connect to the Docker daemon socket` (Linux) | `sudo usermod -aG docker $USER` и перелогиньтесь. |
| `port is already allocated` | Порт занят. Поменяйте его в `.env` (например, `NODE1_PORT=9001`) или остановите конфликтующий контейнер. |
| Сборка падает на `pip install` | Нет доступа к PyPI: проверьте прокси/интернет. Можно повторить сборку: `docker compose build --no-cache`. |
| `no space left on device` | Очистите образы: `docker system prune -a`, проверьте место в WSL: `wsl --shutdown` и настройки Docker Desktop → *Resources*. |
| Контейнеры постоянно перезапускаются | Смотрите логи: `docker compose logs postgres ipfs-node-1`. Частая причина — старый volume без нужных БД: `docker compose down -v` (удалит данные!). |

---

## 5. Проверка перед запуском проекта

```bash
docker --version            # например, Docker version 27.x
docker compose version      # Docker Compose version v2.x
docker info                 # без ошибок
docker run --rm hello-world # контейнер запускается
```

Если всё четыре команды успешны — переходите к разделу «Быстрый старт» в
`README.md`.
