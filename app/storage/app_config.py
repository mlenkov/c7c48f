"""Локальный конфиг установки (без обязательного env).

Хранится вне git в JSON-файле. Env-переменные имеют приоритет.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from storage.db import db_path


def config_path() -> Path:
    raw = (os.environ.get("MAIS_MCP_CONFIG_PATH") or "").strip()
    if raw:
        return Path(raw)
    # рядом с БД, чтобы жить в /srv/data/mcp по умолчанию
    return db_path().parent / "mais-mcp.config.json"


def load() -> dict[str, Any]:
    path = config_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def save(data: dict[str, Any]) -> Path:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o660)
    tmp.replace(path)
    try:
        os.chmod(path, 0o660)
    except Exception:
        pass
    return path


def get(key: str, default: Any = None) -> Any:
    return load().get(key, default)


def set_values(**values: Any) -> dict[str, Any]:
    data = load()
    for k, v in values.items():
        if v is None:
            continue
        data[k] = v
    save(data)
    return data
