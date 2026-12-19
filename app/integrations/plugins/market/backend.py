"""Живой read-адаптер Yandex Market Partner API.

Документация: https://yandex.ru/dev/market/partner-api/doc/ru/
Токен читается из зашифрованного SecretStore по ref подключения и передаётся
только в заголовке ``Authorization: OAuth <token>``; в ответы и логи не попадает.

Только чтение (read-only MVP): кампании и офферы.
"""

from __future__ import annotations

from mais_mcp import evidence
from providers.yandex.common import ProviderError, request_json

BASE = "https://api.partner.market.yandex.ru"
EVIDENCE_SOURCE = "live://yandex-market"

DEFAULT_OFFER_LIMIT = 50
MAX_OFFER_LIMIT = 200

READ_ACTIONS = {
    "market.campaigns.list": "campaigns_list",
    "market.campaign.get": "campaign_get",
    "market.offers.list": "offers_list",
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


def _campaign_id(args: dict, action_id: str) -> int:
    value = args.get("campaign_id")
    if value is None or value == "" or isinstance(value, bool):
        raise _invalid(f"campaign_id is required for {action_id}", "campaign_id")
    if isinstance(value, float) and not value.is_integer():
        raise _invalid(
            f"campaign_id must be a positive integer for {action_id}", "campaign_id"
        )
    try:
        campaign_id = int(value)
    except (TypeError, ValueError):
        raise _invalid(
            f"campaign_id must be a positive integer for {action_id}", "campaign_id"
        ) from None
    if campaign_id < 1:
        raise _invalid(
            f"campaign_id must be a positive integer for {action_id}", "campaign_id"
        )
    return campaign_id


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


class MarketBackend:
    """Read-точка Yandex Market Partner API.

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

    def _post(self, path: str, payload: dict, context=None) -> dict:
        data = request_json(
            BASE + path,
            token=self._resolve_token(context),
            auth_header="OAuth",
            params=None,
            data=payload,
        )
        return data if isinstance(data, dict) else {}

    def _evidence(self, action_id: str, limitations: list[str] | None = None) -> dict:
        return evidence.make(
            source=EVIDENCE_SOURCE,
            locator=f"market:{action_id}",
            authority="observed-response",
            confidence="high",
            limitations=(limitations or [])
            + ["Ответ Live API, не локальные тестовые данные"],
        )

    def campaigns_list(self, args: dict | None = None, context=None) -> dict:
        payload = self._get("/campaigns", params=None, context=context)
        campaigns = payload.get("campaigns")
        if not isinstance(campaigns, list):
            # Defensive: some responses wrap under result.
            result = payload.get("result")
            if isinstance(result, dict) and isinstance(result.get("campaigns"), list):
                campaigns = result["campaigns"]
            else:
                campaigns = []
        items = [item for item in campaigns if isinstance(item, dict)]
        limitations: list[str] = []
        if not items:
            limitations.append(
                "0 кампаний Маркета доступно владельцу токена: пустой список, "
                "данные не подставлены"
            )
        pager = payload.get("pager") if isinstance(payload.get("pager"), dict) else None
        out = {
            "items": items,
            "evidence": self._evidence("market.campaigns.list", limitations),
        }
        if pager is not None:
            out["pager"] = pager
        return out

    def campaign_get(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        campaign_id = _campaign_id(args, "market.campaign.get")
        payload = self._get(f"/campaigns/{campaign_id}", params=None, context=context)
        campaign = payload.get("campaign")
        if not isinstance(campaign, dict):
            result = payload.get("result")
            if isinstance(result, dict) and isinstance(result.get("campaign"), dict):
                campaign = result["campaign"]
            elif isinstance(result, dict):
                campaign = result
            else:
                campaign = {}
        return {
            "campaign": campaign,
            "campaign_id": campaign_id,
            "evidence": self._evidence("market.campaign.get"),
        }

    def offers_list(self, args: dict | None = None, context=None) -> dict:
        args = dict(args or {})
        campaign_id = _campaign_id(args, "market.offers.list")
        limit = _int_arg(
            args,
            "limit",
            default=DEFAULT_OFFER_LIMIT,
            minimum=1,
            maximum=MAX_OFFER_LIMIT,
        )
        offset = _int_arg(args, "offset", default=0, minimum=0, maximum=10_000_000)
        body: dict = {"limit": limit, "offset": offset}
        shop_sku = args.get("shop_sku")
        if shop_sku is not None:
            if not isinstance(shop_sku, str) or not shop_sku.strip():
                raise _invalid("shop_sku must be a non-empty string", "shop_sku")
            body["shopSkus"] = [shop_sku.strip()]

        payload = self._post(
            f"/campaigns/{campaign_id}/offer-mapping-entries",
            body,
            context=context,
        )
        result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
        entries = result.get("offerMappingEntries")
        if not isinstance(entries, list):
            entries = payload.get("offerMappingEntries")
        if not isinstance(entries, list):
            entries = []
        items = [item for item in entries if isinstance(item, dict)]
        paging = result.get("paging") if isinstance(result.get("paging"), dict) else None
        if paging is None and isinstance(payload.get("paging"), dict):
            paging = payload.get("paging")

        limitations: list[str] = []
        if not items:
            limitations.append(
                "0 офферов в выборке: пустой список, данные не подставлены"
            )
        out = {
            "items": items,
            "campaign_id": campaign_id,
            "limit": limit,
            "offset": offset,
            "evidence": self._evidence("market.offers.list", limitations),
        }
        if paging is not None:
            out["paging"] = paging
            next_page = paging.get("nextPageToken") or paging.get("next_page_token")
            if next_page:
                out["next_page_token"] = next_page
        return out

    def read(self, action_id: str, args: dict | None = None, context=None) -> dict:
        """Read-действие каталога Market; неизвестное — KeyError."""
        method_name = READ_ACTIONS.get(action_id)
        if method_name is None:
            raise KeyError(action_id)
        return getattr(self, method_name)(dict(args or {}), context=context)


BACKEND = MarketBackend()
