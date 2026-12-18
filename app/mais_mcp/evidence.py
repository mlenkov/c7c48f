"""Единый evidence-конверт для каждого ответа инструмента."""

from __future__ import annotations

from datetime import datetime, timezone


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def make(
    source: str,
    locator: str,
    *,
    authority: str = "local-fixture",
    confidence: str = "high",
    limitations: list[str] | None = None,
    status: str = "OBSERVED",
    retrieved_at: str | None = None,
) -> dict:
    """Формирует обязательный конверт доказательства."""
    return {
        "source": source,
        "retrieved_at": retrieved_at or _now(),
        "authority": authority,
        "confidence": confidence,
        "limitations": limitations or [],
        "locator": locator,
        "status": status,
    }


def local_fixture(locator: str, limitations: list[str] | None = None) -> dict:
    return make(
        source="local://sqlite/connections",
        locator=locator,
        authority="local-fixture",
        confidence="high",
        limitations=(limitations or []) + ["Локальный тестовый набор, не данные провайдера"],
    )


def report_state(locator: str, limitations: list[str] | None = None) -> dict:
    return make(
        source="local://reports/intents",
        locator=locator,
        authority="local-fixture",
        confidence="high",
        limitations=(limitations or []) + ["Состояние локального наблюдателя, не ответ провайдера"],
    )


def local_catalog(locator: str, limitations: list[str] | None = None) -> dict:
    return make(
        source="local://catalog/actions",
        locator=locator,
        authority="local-fixture",
        confidence="high",
        limitations=(limitations or []) + ["Состав каталога зависит от набора файлов в catalog/actions/"],
    )
