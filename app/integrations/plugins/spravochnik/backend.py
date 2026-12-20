"""Живой read-адаптер Yandex Spravochnik/Business (управление организациями).

Документация: https://yandex.ru/dev/business-api/doc/ref/index.html
Базовый read-surface (MVP): список организаций и карточка организации.
Токен читается из зашифрованного SecretStore по ref подключения и передаётся
только в заголовке ``Authorization: OAuth <token>``; в ответы и логи не попадает.

Только чтение (read-only MVP).
"""

from __future__ import annotations

from mais_mcp import evidence
from providers.yandex.common import ProviderError, request_json

BASE = "https://api.business.yandex.ru"
EVIDENCE_SOURCE = "live://yandex-spravochnik"

DEFAULT_PAGE = 1
DEFAULT_PER_PAGE = 50
MAX_PER_PAGE = 200

READ_ACTIONS = {
    "spravochnik.organizations.list": "organizations_list",
    "spravochnik.organization.get": "organization_get",
}


def _invalid(message: str, field: str | None = None) -> ProviderError:
    return ProviderError(
        "invalid_input",
        message,
        retryable=False,
        details={"field": field} if field else None,
        request_state="not_sent",
        stage="validation",
    )


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _company_id(args: dict, action_id: str):
    value = args.get("company_id")
    if value is None or value == "" or isinstance(value, bool):
        raise _invalid(f"company_id is required for {action_id}", "company_id")
    if isinstance(value, int):
        if value < 1:
            raise _invalid(
                f"company_id must be a positive integer for {action_id}", "company_id"
            )
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise _invalid(f"company_id is required for {action_id}", "company_id")
        # Accept numeric string or permalink-like identifier.
        if text.isdigit():
            num = int(text)
            if num < 1:
                raise _invalid(
                    f"company_id must be a positive integer for {action_id}",
                    "company_id",
                )
            return num
        return text
    raise _invalid(
        f"company_id must be a string or positive integer for {action_id}",
        "company_id",
    )


def _int_arg(
    args: dict, field: str, *, default: int, minimum: int, maximum: int
) -> int:
    value = args.get(field)
    if value is None:
        return default
    if not _is_int(value):
        raise _invalid(f"{field} must be an integer", field)
    if value < minimum or value > maximum:
        raise _invalid(f"{field} must be in {minimum}..{maximum}", field)
    return value


class SpravochnikBackend:
    """Read-точка Yandex Spravochnik/Business API.

    Явный ``context`` (``ConnectionContext``) имеет приоритет над contextvars:
    токен читается по ``context.token_ref``. Без context поведение прежнее —
    явный токен конструктора или ``ACTIVE_TOKEN_REF``.
    """

    accepts_context = True

    def __init__(self, *, token: str = ""):
        self._token = token

    def _resolve_token(self, context=None) -> str:
        if context is not None:
            from providers.yandex.live import _token

            return _token(context.token_ref)
        if self._token:
            return self._token
        from providers.yandex.live import ACTIVE_TOKEN_REF, _token

        return _token(ACTIVE_TOKEN_REF.get())

    def _get(self, path: str, params: dict | None = None, context=None) -> dict:
        data = request_json(
            BASE + path,
            token=self._resolve_token(context),
            auth_header="OAuth",
            params=params,
            data=None,
        )
        return data if isinstance(data, dict) else {}

    def _evidence(self, action_id: str, limitations: list[str] | None = None) -> dict:
        return evidence.make(
            source=EVIDENCE_SOURCE,
            locator=f"spravochnik:{action_id}",
            authority="observed-response",
            confidence="high",
            limitations=(limitations or [])
            + ["Ответ Live API, не локальные тестовые данные"],
        )

    def organizations_list(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        page = _int_arg(args, "page", default=DEFAULT_PAGE, minimum=1, maximum=10_000)
        per_page = _int_arg(
            args,
            "per_page",
            default=DEFAULT_PER_PAGE,
            minimum=1,
            maximum=MAX_PER_PAGE,
        )
        payload = self._get(
            "/management/v1/companies",
            params={"page": page, "perPage": per_page},
            context=context,
        )
        companies = payload.get("companies")
        if not isinstance(companies, list):
            result = payload.get("result")
            if isinstance(result, dict) and isinstance(result.get("companies"), list):
                companies = result["companies"]
            elif isinstance(result, list):
                companies = result
            else:
                companies = []
        items = [item for item in companies if isinstance(item, dict)]
        limitations: list[str] = []
        if not items:
            limitations.append(
                "0 организаций доступно владельцу токена: пустой список, "
                "данные не подставлены"
            )
        out = {
            "items": items,
            "page": page,
            "per_page": per_page,
            "evidence": self._evidence("spravochnik.organizations.list", limitations),
        }
        pager = payload.get("pager")
        if isinstance(pager, dict):
            out["pager"] = pager
        total = payload.get("total")
        if isinstance(total, int) and not isinstance(total, bool):
            out["total"] = total
        return out

    def organization_get(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        company_id = _company_id(args, "spravochnik.organization.get")
        payload = self._get(
            f"/management/v1/companies/{company_id}",
            params=None,
            context=context,
        )
        company = payload.get("company")
        if not isinstance(company, dict):
            result = payload.get("result")
            if isinstance(result, dict) and isinstance(result.get("company"), dict):
                company = result["company"]
            elif isinstance(result, dict):
                company = result
            elif payload and not any(k in payload for k in ("error", "errors")):
                # Some APIs return the object at top level.
                company = payload
            else:
                company = {}
        return {
            "company": company,
            "company_id": company_id,
            "evidence": self._evidence("spravochnik.organization.get"),
        }

    def read(self, action_id: str, args: dict | None = None, context=None) -> dict:
        """Read-действие каталога Spravochnik; неизвестное — KeyError."""
        method_name = READ_ACTIONS.get(action_id)
        if method_name is None:
            raise KeyError(action_id)
        return getattr(self, method_name)(dict(args or {}), context=context)


BACKEND = SpravochnikBackend()
