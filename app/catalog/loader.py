"""Загрузчик каталога действий.

В P1 каталог пуст: search_actions возвращает пустой список, а execute_action
отвергает любые action_id. В P2 файлы появятся здесь, код вызова не меняется.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

ACTIONS_DIR = Path(__file__).with_name("actions")

_cache: dict[str, dict] | None = None
_lock = threading.Lock()


def _load_from_disk() -> dict[str, dict]:
    if not ACTIONS_DIR.is_dir():
        return {}
    actions: dict[str, dict] = {}
    for path in sorted(ACTIONS_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        action_id = data.get("action_id") or path.stem
        actions[action_id] = data
    return actions


def load_actions() -> dict[str, dict]:
    """Каталог один раз читается с диска и дальше отдаётся из памяти.

    Возвращаемый словарь общий и только для чтения: не изменяйте его.
    """
    global _cache
    if _cache is None:
        with _lock:
            if _cache is None:
                _cache = _load_from_disk()
    return _cache


def reset_cache() -> None:
    """Сбросить кэш (тесты и перезагрузка каталога)."""
    global _cache
    with _lock:
        _cache = None



