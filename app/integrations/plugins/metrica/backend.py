"""Клиент Yandex Metrica API.

Счётчики и цели читаются из Management API, отчёты — из Stat API.
Токен передаётся только в заголовке OAuth и никогда не попадает в ответы/логи.
Если токен не передан явно, он лениво берётся из live-контекста
(`providers.yandex.live`), чтобы не создавать цикл импорта.
"""

from __future__ import annotations

import re
from datetime import date

from mais_mcp import evidence
from providers.yandex.common import ProviderError, request_json

EVIDENCE_SOURCE = "live://yandex-api"
METRICA_MGMT = "https://api-metrika.yandex.net/management/v1"
METRICA_STAT = "https://api-metrika.yandex.net/stat/v1/data"
DEFAULT_GOAL_NAME = "lead"
MAX_REPORT_DAYS = 365
REPORT_ROW_LIMIT = 10000

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

READ_ACTIONS = {
    "metrica.counters.list": "counters_list",
    "metrica.goals.list": "goals_list",
    "metrica.reports.get": "reports_get",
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


class MetricaBackend:
    """Read-точка Метрики.

    Явный ``context`` (``ConnectionContext``) имеет приоритет над contextvars:
    токен читается по ``context.token_ref``. Без context поведение прежнее —
    явный токен конструктора или ``ACTIVE_TOKEN_REF``.
    """

    accepts_context = True

    def __init__(self, *, token: str = ""):
        self._token = token

    def _resolve_token(self, context=None) -> str:
        """Токен: явный контекст, конструктор или ленивый live-контекст.

        Импорт внутри метода разрывает возможный цикл
        providers.yandex.live -> metrica -> live. Пустой ``context.token_ref``
        не подменяется ambient-значением: это ошибка подключения.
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
            METRICA_MGMT + path,
            token=self._resolve_token(context),
            auth_header="OAuth",
            params=params,
            data=None,
        )
        return data if isinstance(data, dict) else {}

    def _stat(self, params: dict, context=None) -> dict:
        data = request_json(
            METRICA_STAT,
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
    def _counter_id(args: dict, action_id: str) -> int:
        value = args.get("counter_id")
        if value is None or value == "" or isinstance(value, bool):
            raise _invalid(f"counter_id is required for {action_id}", "counter_id")
        if isinstance(value, float) and not value.is_integer():
            raise _invalid(f"counter_id must be a positive integer for {action_id}", "counter_id")
        try:
            counter_id = int(value)
        except (TypeError, ValueError):
            raise _invalid(
                f"counter_id must be a positive integer for {action_id}", "counter_id"
            ) from None
        if counter_id < 1:
            raise _invalid(f"counter_id must be a positive integer for {action_id}", "counter_id")
        return counter_id

    @staticmethod
    def _date_arg(args: dict, field: str) -> date:
        value = args.get(field)
        if not isinstance(value, str) or not _DATE_RE.fullmatch(value):
            raise _invalid(f"{field} must be an ISO date (YYYY-MM-DD)", field)
        try:
            return date.fromisoformat(value)
        except ValueError:
            raise _invalid(f"{field} must be an ISO date (YYYY-MM-DD)", field) from None

    def _resolve_goal(
        self, counter_id: int, args: dict, context=None
    ) -> tuple[int, str | None]:
        raw_id = args.get("goal_id")
        raw_name = args.get("goal_name")
        if raw_id not in (None, ""):
            if isinstance(raw_id, bool):
                raise _invalid("goal_id must be a positive integer", "goal_id")
            try:
                goal_id = int(raw_id)
            except (TypeError, ValueError):
                raise _invalid("goal_id must be a positive integer", "goal_id") from None
            if goal_id < 1:
                raise _invalid("goal_id must be a positive integer", "goal_id")
            name = str(raw_name) if raw_name not in (None, "") else None
            if name is not None and name.isdigit():
                name = None
            return goal_id, name

        name = str(raw_name) if raw_name not in (None, "") else DEFAULT_GOAL_NAME
        if name.isdigit():
            return int(name), None
        if context is None:
            goals = self.goals_list({"counter_id": counter_id})["items"]
        else:
            goals = self.goals_list({"counter_id": counter_id}, context=context)["items"]
        match = next((goal for goal in goals if goal.get("name") == name), None)
        if match is None or match.get("id") in (None, ""):
            raise _invalid(
                f"Goal '{name}' not found for counter {counter_id}; "
                "pass goal_id or a valid goal_name",
                "goal_name",
            )
        return int(match["id"]), name

    def counters_list(self, args: dict | None = None, context=None) -> dict:
        data = self._get("/counters", context=context)
        items = data.get("counters") or []
        limitations = []
        if not items:
            limitations.append(
                "0 счётчиков Метрики доступно владельцу токена: пустой список, "
                "данные не подставлены"
            )
        return {
            "items": items,
            "evidence": self._evidence("metrica.counters", limitations),
        }

    def goals_list(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        counter_id = self._counter_id(args, "metrica.goals.list")
        data = self._get(f"/counter/{counter_id}/goals", context=context)
        return {
            "items": data.get("goals") or [],
            "evidence": self._evidence("metrica.goals"),
        }

    def reports_get(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        counter_id = self._counter_id(args, "metrica.reports.get")
        date_from = self._date_arg(args, "date_from")
        date_to = self._date_arg(args, "date_to")
        if date_from > date_to:
            raise _invalid("date_from must be <= date_to", "date_from")
        if (date_to - date_from).days > MAX_REPORT_DAYS:
            raise _invalid(
                f"report period must be at most {MAX_REPORT_DAYS} days", "date_to"
            )

        goal_id, goal_name = self._resolve_goal(counter_id, args, context)
        data = self._stat(
            {
                "ids": counter_id,
                "metrics": f"ym:s:visits,ym:s:goal{goal_id}reaches",
                "dimensions": "ym:s:date",
                "date1": args["date_from"],
                "date2": args["date_to"],
                "limit": REPORT_ROW_LIMIT,
            },
            context=context,
        )

        rows = []
        limitations = []
        for item in data.get("data") or []:
            dimensions = item.get("dimensions") or []
            metrics = item.get("metrics") or []
            rows.append(
                {
                    "Date": dimensions[0].get("name") if dimensions else None,
                    "Visits": metrics[0] if metrics else None,
                    "Goals": metrics[1] if len(metrics) > 1 else None,
                    "GoalName": goal_name,
                }
            )
        if any(row["Visits"] is None for row in rows):
            limitations.append(
                "Метрика не вернула ym:s:visits — значение null (неизвестно, не 0)"
            )
        if any(row["Goals"] is None for row in rows):
            limitations.append(
                f"Метрика не вернула ym:s:goal{goal_id}reaches — значение null "
                "(неизвестно, не 0)"
            )

        if goal_name is not None and args.get("goal_id") in (None, ""):
            limitations.append(
                f"goal_id {goal_id} найден по имени '{goal_name}' через goals.list"
            )
        return {
            "rows": rows,
            "goal_id": goal_id,
            "goal_name": goal_name,
            "evidence": self._evidence("metrica.reports", limitations),
        }

    def read(self, action_id: str, args: dict | None = None, context=None) -> dict:
        """Read-действие каталога Метрики; неизвестное — KeyError."""
        method_name = READ_ACTIONS.get(action_id)
        if method_name is None:
            raise KeyError(action_id)
        method = getattr(self, method_name)
        if context is None:
            return method(dict(args or {}))
        return method(dict(args or {}), context=context)

BACKEND = MetricaBackend()
