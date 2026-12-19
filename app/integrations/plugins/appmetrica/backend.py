"""Клиент AppMetrica Management API (read-only MVP).

Использует Yandex OAuth токен из SecretStore (через live context),
так же как metrica backend. Токен передаётся только в заголовке OAuth
и никогда не попадает в ответы/логи.
"""

from __future__ import annotations

from mais_mcp import evidence
from providers.yandex.common import ProviderError, request_json

EVIDENCE_SOURCE = "live://appmetrica-api"
APPMETRICA_MGMT = "https://api.appmetrica.yandex.ru/management/v1"

READ_ACTIONS = {
    "appmetrica.apps.list": "apps_list",
    "appmetrica.app.get": "app_get",
    "appmetrica.counters.list": "counters_list",
}


def _invalid(message: str, field: str | None = None) -> ProviderError:
    """Ошибка входных данных до отправки запроса в провайдер."""
    return ProviderError(
        "invalid_input",
        message,
        retryable=False,
        details={"field": field} if field else None,
        request_state="not_sent",
        stage="validation",
    )


class AppMetricaBackend:
    """Read-точка AppMetrica.

    Явный ``context`` (``ConnectionContext``) имеет приоритет над contextvars:
    токен читается по ``context.token_ref``. Без context поведение прежнее —
    явный токен конструктора или ``ACTIVE_TOKEN_REF``.
    """

    accepts_context = True

    def __init__(self, *, token: str = ""):
        self._token = token

    def _resolve_token(self, context=None) -> str:
        """Токен: явный контекст, конструктор или ленивый live-контекст.

        Импорт внутри метода разрывает возможный цикл.
        Пустой ``context.token_ref`` не подменяется ambient-значением.
        """
        if context is not None:
            from providers.yandex.live import _token

            return _token(context.token_ref)
        if self._token:
            return self._token
        from providers.yandex.live import ACTIVE_TOKEN_REF, _token

        return _token(ACTIVE_TOKEN_REF.get())

    def _get(self, path: str, params: dict | None = None, context=None) -> dict:
        data = request_json(
            APPMETRICA_MGMT + path,
            token=self._resolve_token(context),
            auth_header="OAuth",
            params=params,
            data=None,
        )
        return data if isinstance(data, dict) else {}

    def _evidence(self, locator: str, limitations: list[str] | None = None) -> dict:
        return evidence.make(
            source=EVIDENCE_SOURCE,
            locator=locator,
            authority="observed-response",
            confidence="high",
            limitations=(limitations or []) + ["Ответ Live API, не локальные тестовые данные"],
        )

    @staticmethod
    def _application_id(args: dict, action_id: str) -> int:
        value = args.get("application_id")
        if value is None or value == "" or isinstance(value, bool):
            raise _invalid(f"application_id is required for {action_id}", "application_id")
        if isinstance(value, float) and not value.is_integer():
            raise _invalid(
                f"application_id must be a positive integer for {action_id}",
                "application_id",
            )
        try:
            application_id = int(value)
        except (TypeError, ValueError):
            raise _invalid(
                f"application_id must be a positive integer for {action_id}",
                "application_id",
            ) from None
        if application_id < 1:
            raise _invalid(
                f"application_id must be a positive integer for {action_id}",
                "application_id",
            )
        return application_id

    def _apps_payload(self, data: dict) -> list:
        # AppMetrica API returns {"applications": [...]}.
        items = data.get("applications")
        if isinstance(items, list):
            return items
        # Defensive fallback for unexpected but safe shapes.
        if isinstance(data.get("items"), list):
            return data["items"]
        return []

    def apps_list(self, args: dict | None = None, context=None) -> dict:
        data = self._get("/applications", context=context)
        items = self._apps_payload(data)
        limitations = []
        if not items:
            limitations.append(
                "0 приложений AppMetrica доступно владельцу токена: пустой список, "
                "данные не подставлены"
            )
        return {
            "items": items,
            "evidence": self._evidence("appmetrica.apps", limitations),
        }

    def counters_list(self, args: dict | None = None, context=None) -> dict:
        # AppMetrica uses "applications"; counters.list is an alias to the
        # verified applications endpoint for catalog compatibility.
        data = self._get("/applications", context=context)
        items = self._apps_payload(data)
        limitations = [
            "AppMetrica использует приложения (applications); список получен из "
            "верифицированного endpoint /management/v1/applications"
        ]
        if not items:
            limitations.append(
                "0 приложений AppMetrica доступно владельцу токена: пустой список, "
                "данные не подставлены"
            )
        return {
            "items": items,
            "evidence": self._evidence("appmetrica.counters", limitations),
        }

    def app_get(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        application_id = self._application_id(args, "appmetrica.app.get")
        data = self._get(f"/application/{application_id}", context=context)
        # API may return {"application": {...}} or the object itself.
        application = data.get("application") if isinstance(data.get("application"), dict) else data
        return {
            "application": application,
            "evidence": self._evidence(f"appmetrica.application.{application_id}"),
        }

    def read(self, action_id: str, args: dict | None = None, context=None) -> dict:
        """Read-действие каталога AppMetrica; неизвестное — KeyError."""
        method_name = READ_ACTIONS.get(action_id)
        if method_name is None:
            raise KeyError(action_id)
        method = getattr(self, method_name)
        if context is None:
            return method(dict(args or {}))
        return method(dict(args or {}), context=context)


BACKEND = AppMetricaBackend()
