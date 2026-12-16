"""Общий контракт провайдеров: контекст подключения и протокол.

Контекст подключения передаётся явно и применяется к текущему потоку
контекстным менеджером. Это переходный шаг: существующие backend'ы читают
contextvars, но выставляются они в одном месте (`apply`), а не в
`mcp.handlers.call_provider` по веткам источников.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator, Protocol


@dataclass(frozen=True)
class ConnectionContext:
    """Всё, что backend'у нужно знать о подключении, без секрета в открытом виде."""

    source: str
    owner: str = ""
    connection_id: str = ""
    account_ref: str = ""
    token_ref: str = ""
    site_id: int | None = None

    @classmethod
    def from_connection(cls, source: str, connection: dict | None) -> "ConnectionContext":
        row = connection or {}
        raw_site = row.get("site_id")
        try:
            site_id = int(raw_site) if raw_site not in (None, "") else None
        except (TypeError, ValueError):
            site_id = None
        return cls(
            source=str(source or row.get("source") or ""),
            owner=str(row.get("owner") or ""),
            connection_id=str(row.get("connection_id") or ""),
            account_ref=str(row.get("account_ref") or ""),
            token_ref=str(row.get("token_ref") or ""),
            site_id=site_id,
        )

    @contextmanager
    def apply(self) -> Iterator["ConnectionContext"]:
        """Выставить контекст для текущего потока и гарантированно сбросить."""
        from providers.callibri.live import ACTIVE_SITE_ID, ACTIVE_USER_EMAIL
        from providers.callibri.live import ACTIVE_TOKEN_REF as CALLIBRI_TOKEN_REF
        from providers.yandex.live import ACTIVE_CLIENT_LOGIN, ACTIVE_TOKEN_REF

        marks = []
        if self.token_ref:
            marks.append(ACTIVE_TOKEN_REF.set(self.token_ref))
        if self.account_ref:
            marks.append(ACTIVE_CLIENT_LOGIN.set(self.account_ref))
        if self.source == "callibri" and self.connection_id:
            marks.extend(
                [
                    ACTIVE_USER_EMAIL.set(self.account_ref),
                    ACTIVE_SITE_ID.set(int(self.site_id or 0)),
                    CALLIBRI_TOKEN_REF.set(self.token_ref),
                ]
            )
        try:
            yield self
        finally:
            for mark in reversed(marks):
                mark.var.reset(mark)


class Provider(Protocol):
    """Контракт backend'а: действие каталога + аргументы + контекст."""

    def read(self, action_id: str, args: dict, context: ConnectionContext) -> dict: ...
