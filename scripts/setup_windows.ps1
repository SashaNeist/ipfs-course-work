# Требуется Windows PowerShell 5.1+.
# Запуск (из любого места):
#   powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1
#   powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1 -Integration
#
# Скрипт: находит Python 3.10+, создаёт .venv, ставит зависимости, запускает тесты.
# Активировать venv не нужно — все команды вызываются через .venv\Scripts\python.exe.

param(
    [switch]$Integration
)

$ErrorActionPreference = 'Stop'

# Переходим в корень проекта (родитель каталога scripts).
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot

Write-Host "== Проект: $projectRoot" -ForegroundColor Cyan

# --- 1. Поиск подходящего Python -------------------------------------------
function Test-PythonCandidate {
    param(
        [string]$Exe,
        [string[]]$Prefix
    )

    if (-not (Get-Command $Exe -ErrorAction SilentlyContinue)) {
        return $false
    }

    $probe = $Prefix + @('-c', 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)')
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'SilentlyContinue'
    & $Exe @probe 2>&1 | Out-Null
    $code = $LASTEXITCODE
    $ErrorActionPreference = $previous
    return ($code -eq 0)
}

$candidates = @(
    @{ Exe = 'py';      Prefix = @('-3.12') },
    @{ Exe = 'py';      Prefix = @('-3.11') },
    @{ Exe = 'py';      Prefix = @('-3.10') },
    @{ Exe = 'python';  Prefix = @() },
    @{ Exe = 'python3'; Prefix = @() }
)

$pythonExe = $null
$pythonPrefix = @()
foreach ($candidate in $candidates) {
    if (Test-PythonCandidate -Exe $candidate.Exe -Prefix $candidate.Prefix) {
        $pythonExe = $candidate.Exe
        $pythonPrefix = $candidate.Prefix
        break
    }
}

if (-not $pythonExe) {
    Write-Host "Python 3.10+ не найден." -ForegroundColor Red
    if (Get-Command py -ErrorAction SilentlyContinue) {
        Write-Host "Что установлено (py -0p):" -ForegroundColor Yellow
        $previous = $ErrorActionPreference
        $ErrorActionPreference = 'SilentlyContinue'
        & py -0p 2>&1 | ForEach-Object { Write-Host "    $_" }
        $ErrorActionPreference = $previous
    }
    Write-Host ""
    Write-Host "Установите Python 3.12 и откройте терминал заново:" -ForegroundColor Yellow
    Write-Host "    winget install -e --id Python.Python.3.12"
    Write-Host ""
    Write-Host "Важно: в проекте используются dataclass(slots=True) и записи вида" -ForegroundColor Yellow
    Write-Host "'int | None', поэтому Python 3.9 не подойдёт." -ForegroundColor Yellow
    exit 1
}

$versionArgs = $pythonPrefix + @('-c', 'import platform; print(platform.python_version())')
$pythonVersion = (& $pythonExe @versionArgs).Trim()
Write-Host "== Python: $pythonVersion ($pythonExe $($pythonPrefix -join ' '))" -ForegroundColor Cyan

# --- 2. Виртуальное окружение ----------------------------------------------
$venvPython = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (Test-Path $venvPython) {
    # Старое окружение могло быть создано на Python 3.9 — тогда пересоздаём.
    & $venvPython -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "== .venv создан на Python старше 3.10 — пересоздаю" -ForegroundColor Yellow
        Remove-Item -Recurse -Force (Join-Path $projectRoot '.venv')
    }
}
if (-not (Test-Path $venvPython)) {
    Write-Host "== Создаю .venv ..." -ForegroundColor Cyan
    & $pythonExe @pythonPrefix -m venv .venv
}
if (-not (Test-Path $venvPython)) {
    Write-Host "Не удалось создать .venv (нет модуля venv?)." -ForegroundColor Red
    exit 1
}

# --- 3. Зависимости ---------------------------------------------------------
# Некоторые установщики (например, PostgreSQL) прописывают в систему
# CURL_CA_BUNDLE на несуществующий файл. Из-за этого pip падает с ошибкой
# "Could not find a suitable TLS CA certificate bundle". Убираем такие пути.
foreach ($name in @('CURL_CA_BUNDLE', 'SSL_CERT_FILE', 'REQUESTS_CA_BUNDLE', 'PIP_CERT')) {
    $value = [Environment]::GetEnvironmentVariable($name)
    if ($value -and -not (Test-Path -LiteralPath $value)) {
        Write-Host "== Игнорирую $name=$value (файла не существует)" -ForegroundColor Yellow
        Set-Item -Path "Env:$name" -Value ''
    }
}

Write-Host "== Обновляю pip ..." -ForegroundColor Cyan
& $venvPython -m pip install --upgrade pip --disable-pip-version-check --quiet

Write-Host "== Ставлю зависимости (это может занять пару минут) ..." -ForegroundColor Cyan
& $venvPython -m pip install --disable-pip-version-check `
    -r requirements-dev.txt `
    -r ipfs_node\requirements.txt `
    -r uploader\requirements.txt
if ($LASTEXITCODE -ne 0) {
    Write-Host "Установка зависимостей завершилась ошибкой." -ForegroundColor Red
    Write-Host "Проверьте интернет/прокси, затем повторите запуск скрипта."
    exit 1
}

# --- 4. Тесты ---------------------------------------------------------------
if ($Integration) {
    Write-Host "== Запускаю интеграционные тесты (нужен Docker) ..." -ForegroundColor Cyan
    & $venvPython -m pytest -m integration -v
} else {
    Write-Host "== Запускаю быстрые тесты (без Docker) ..." -ForegroundColor Cyan
    & $venvPython -m pytest
}

if ($LASTEXITCODE -ne 0) {
    Write-Host "Тесты упали — смотрите вывод выше." -ForegroundColor Red
    exit $LASTEXITCODE
}

Write-Host ""
Write-Host "Готово. Полезные команды:" -ForegroundColor Green
Write-Host "    .\.venv\Scripts\python.exe -m pytest -m integration -v   # тест с docker compose"
Write-Host "    docker compose up --build -d                              # запуск стенда"
Write-Host "    http://localhost:8001/docs                                # Swagger узла"
