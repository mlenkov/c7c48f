"""Матрица готовности live-доступа по источникам.

Состояния не угадываются: строка `status()` строится только из переданных
наблюдений. Пустой `credential` — всегда `blocked`, даже если когда-то был успех.

`credential` — это ярлык типа доступа («oauth», «cloud-api-key», «user-token»),
а не сам секрет. Токены сюда передавать нельзя.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from mais_mcp import evidence

FRESH_FOR = timedelta(hours=24)
STATES = ("live", "degraded", "blocked", "demo")
_DEMO_CREDENTIALS = {"fixture", "demo"}


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now().replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _envelope(source: str) -> dict:
    return evidence.make(
        source="local://reports/live_readiness",
        locator=f"source={source}",
        authority="local-fixture",
        confidence="high",
        limitations=[
            "Состояние выведено из credential/last_ok/last_error/blocker; "
            "провайдер в этой функции не вызывается",
        ],
        retrieved_at=_now_iso(),
    )


def status(
    source: str,
    *,
    credential: str,
    last_ok: str | None,
    last_error: str | None,
    blocker: str,
) -> dict:
    """Одна строка матрицы. `credential` — ярлык, не значение секрета."""
    cred = (credential or "").strip()
    reason = (blocker or "").strip()
    ok_at = _parse(last_ok)
    error_at = _parse(last_error)

    if cred.lower() in _DEMO_CREDENTIALS:
        state = "demo"
        reason = reason or "fixture backend, not provider data"
    elif not cred:
        state = "blocked"
        reason = reason or "credential is not configured"
    elif last_error and ok_at is not None and (error_at is None or error_at >= ok_at):
        state = "degraded"
        reason = reason or "last live call failed; success is not newer than the error"
    elif last_error and ok_at is None:
        state = "blocked"
        reason = reason or "last live call failed; no successful call recorded"
    elif ok_at is not None and _now() - ok_at <= FRESH_FOR:
        state = "live"
    elif ok_at is not None:
        state = "blocked"
        reason = reason or "last success is older than 24 hours"
    else:
        state = "blocked"
        reason = reason or "live access is not verified yet"

    return {
        "source": source,
        "state": state,
        "credential": cred,
        "last_ok": last_ok,
        "last_error": last_error,
        "blocker": reason,
        "evidence": _envelope(source),
    }


def summarize(rows: list[dict]) -> dict:
    """Счётчики по состояниям плюс исходные строки."""
    counts = {state: 0 for state in STATES}
    for row in rows:
        state = row.get("state")
        if state in counts:
            counts[state] += 1
    return {**counts, "rows": list(rows)}
