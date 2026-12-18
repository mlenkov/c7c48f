"""Общая изоляция SQLite для тестов, которые не заводят свою БД."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from mais_mcp.ratelimit import LIMITER


class TemporaryDatabaseTest:
    """Миксин: каждый тест получает временную БД вместо ``runs/``.

    Тесты работают в изолированной temp DB. Демо-фикстуры подключений
    сидируются только при явном opt-in (MAIS_MCP_DEV_FIXTURES=1), поэтому
    тестовый harness включает его по умолчанию; тесты, проверяющие поведение
    "без сидинга", должны явно снять/переопределить env.
    """

    _DB_ENV = ("MAIS_MCP_DB_PATH", "MAIS_MCP_SKIP_LEGACY", "MAIS_MCP_DEV_FIXTURES")

    def setUp(self):
        self._temp_db_dir = tempfile.TemporaryDirectory()
        self._old_db_env = {key: os.environ.get(key) for key in self._DB_ENV}
        os.environ["MAIS_MCP_DB_PATH"] = str(
            Path(self._temp_db_dir.name) / "mais-mcp-test.sqlite3"
        )
        os.environ.pop("MAIS_MCP_SKIP_LEGACY", None)
        os.environ.setdefault("MAIS_MCP_DEV_FIXTURES", "1")
        # Лимитер живёт в процессе и не должен протекать между тестами.
        LIMITER.reset()
        super().setUp()

    def tearDown(self):
        try:
            super().tearDown()
        finally:
            for key, value in self._old_db_env.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            self._temp_db_dir.cleanup()
