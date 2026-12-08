"""Отчёт о тестах.

После каждой сессии пишется test-report.txt: дата, список тестов,
статусы и время.
"""

from __future__ import annotations

import datetime as dt
import platform
import sys
from pathlib import Path

import pytest

REPORT_NAME = "test-report.txt"

# Заполняются по ходу сессии (один процесс — один прогон).
_ROWS: list[dict[str, object]] = []
_DOCS: dict[str, str] = {}


def _first_doc_line(item: pytest.Item) -> str:
    """Первая строка docstring теста — человекочитаемое описание."""
    function = getattr(item, "function", None)
    doc = (getattr(function, "__doc__", None) or "").strip()
    return doc.splitlines()[0] if doc else ""


def _error_line(report: pytest.TestReport) -> str:
    """Последняя строка трейсбека — коротко о причине падения."""
    if not report.failed or report.longrepr is None:
        return ""
    lines = [line.strip() for line in str(report.longrepr).splitlines() if line.strip()]
    return lines[-1][:160] if lines else ""


def pytest_runtest_setup(item: pytest.Item) -> None:
    """Запомнить описание теста до его запуска."""
    _DOCS[item.nodeid] = _first_doc_line(item)


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """Собрать результат теста (call / setup)."""
    status: str | None = None
    if report.when == "call":
        status = "PASSED" if report.passed else "FAILED" if report.failed else "SKIPPED"
    elif report.when == "setup" and report.failed:
        status = "FAILED"
    elif report.when == "setup" and report.skipped:
        status = "SKIPPED"
    if status is None:
        return
    _ROWS.append(
        {
            "nodeid": report.nodeid,
            "status": status,
            "duration": float(getattr(report, "duration", 0.0)),
            "error": _error_line(report),
        }
    )


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Записать отчёт в корень проекта."""
    if not _ROWS:
        return

    config = session.config
    root = Path(getattr(config, "rootpath", Path.cwd()))
    path = root / REPORT_NAME
    mode = config.getoption("markexpr") or "все тесты"
    args = " ".join(getattr(config.invocation_params, "args", ()))

    passed = sum(1 for row in _ROWS if row["status"] == "PASSED")
    failed = sum(1 for row in _ROWS if row["status"] == "FAILED")
    skipped = sum(1 for row in _ROWS if row["status"] == "SKIPPED")
    total_time = sum(float(row["duration"]) for row in _ROWS)  # type: ignore[arg-type]

    lines: list[str] = [
        "Отчёт о тестах мини-IPFS",
        "=" * 72,
        f"Дата:      {dt.datetime.now():%d.%m.%Y %H:%M:%S}",
        f"Python:    {sys.version.split()[0]} ({sys.platform})",
        f"Режим:     -m {mode!r}",
        f"Аргументы: {args}",
        "",
        f"{'Статус':<8} {'Время':>7}  Тест",
        "-" * 72,
    ]

    for row in _ROWS:
        nodeid = str(row["nodeid"])
        lines.append(f"{row['status']:<8} {float(row['duration']):>6.2f}s  {nodeid}")
        description = _DOCS.get(nodeid, "")
        if description:
            lines.append(f"{'':<8} {'':>7}  — {description}")
        if row["error"]:
            lines.append(f"{'':<8} {'':>7}  ! {row['error']}")

    lines += [
        "-" * 72,
        (
            f"Итого: {len(_ROWS)} тестов | прошло {passed} | упало {failed} | "
            f"пропущено {skipped} | время {total_time:.2f} с"
        ),
        "",
    ]

    path.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nОтчёт о тестах сохранён: {path}")
