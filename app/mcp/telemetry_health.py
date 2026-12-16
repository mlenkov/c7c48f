"""Наблюдаемые счётчики ошибок фоновой телеметрии.

`execute_action` отправляет usage и аудит одним `submit_many(wait=True)`:
ошибки отдельных записей остаются в Future и не пробрасываются, чтобы
вторичная телеметрия не превращала успешный вызов в отказ. Чтобы потери
units/аудита были видны без разбора логов, сюда пишется счётчик по виду
записи. Хранится только тип исключения: сообщения и значения могут содержать
пользовательские данные.

Счётчики процессные и потокобезопасные: writer обрабатывает пачки в своём
потоке, а `_report_telemetry_errors` вызывается из потока запроса.
"""

from __future__ import annotations

import threading
from datetime import datetime, timezone

# Виды записей, которые различаются в счётчике. Неизвестный вид учитывается
# только в `total`, чтобы не терять факт ошибки.
_KINDS = ("usage", "audit")

_EMPTY = {
    "total": 0,
    "usage": 0,
    "audit": 0,
    "last_error_type": "",
    "last_at": "",
}

_lock = threading.Lock()
_state: dict = dict(_EMPTY)


def _now() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def record(kind: str, exc: BaseException) -> None:
    """Учесть ошибку записи телеметрии.

    `kind` — вид записи (`usage`/`audit`). Неизвестный вид увеличивает только
    `total`; `last_error_type` заполняется именем класса исключения.
    """
    with _lock:
        _state["total"] += 1
        if kind in _KINDS:
            _state[kind] += 1
        _state["last_error_type"] = type(exc).__name__ if exc is not None else ""
        _state["last_at"] = _now()


def snapshot() -> dict:
    """Копия счётчиков без объектов исключений."""
    with _lock:
        return dict(_state)


def reset() -> None:
    """Обнулить счётчики (тесты и старт процесса)."""
    with _lock:
        _state.update(_EMPTY)
