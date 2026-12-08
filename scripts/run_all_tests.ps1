# Прогоняет юнит- и интеграционные тесты одной командой и показывает отчёт.
#
#   powershell -ExecutionPolicy Bypass -File .\scripts\run_all_tests.ps1
#   powershell -ExecutionPolicy Bypass -File .\scripts\run_all_tests.ps1 -Fast
#
# -Fast — только юнит-тесты (без Docker и без поднятия стенда).

param(
    [switch]$Fast
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    Write-Host "Не найдено окружение .venv." -ForegroundColor Red
    Write-Host "Создайте его: powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1"
    exit 1
}

if ($Fast) {
    Write-Host "== Только юнит-тесты (маркер: not integration) ==" -ForegroundColor Cyan
    & $python -m pytest
} else {
    Write-Host "== Все тесты: юнит + интеграционные (нужен Docker) ==" -ForegroundColor Cyan
    # Пустой аргумент PowerShell не передаёт, поэтому маркер задан тавтологией.
    & $python -m pytest -m "not integration or integration"
}

$code = $LASTEXITCODE
Write-Host ""
Write-Host "Отчёт: $(Join-Path $root 'test-report.txt')" -ForegroundColor Green
exit $code
