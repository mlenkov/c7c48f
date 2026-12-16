"""Альфа-Банк Интернет-эквайринг: REST-адаптер платёжного провайдера.

Используются два метода:
- `register.do` — создать заказ и получить `orderId` + `formUrl`;
- `getOrderStatusExtended.do` — перепроверить статус заказа.

Callback банка считается недоверенным: `verify_callback` всегда перечитывает
статус через `getOrderStatusExtended.do`. Секреты (`password`/`token`) берутся
из окружения (`ALFABANK_*`) и никогда не логируются вместе с телом callback.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from typing import Mapping

from billing.payments import (
    PaymentError,
    new_payment_id,
    payment_by_external_id,
    payment_by_id,
    payload_sha256,
    record_pending_payment,
    require_plan_amount,
    utc_stamp,
)
from storage import db

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30
ORDER_STATUS_PAID = 2

STATUS_BY_ORDER = {
    0: "pending",
    1: "pending",
    2: "succeeded",
    3: "failed",
    4: "refunded",
    5: "pending",
    6: "failed",
}

CALLBACK_REJECT_CODES = frozenset({"invalid_callback", "unknown_payment", "invalid_amount"})


def _setting(env: Mapping[str, str], name: str) -> str:
    return str(env.get(name) or "").strip()


def _secret(env: Mapping[str, str], name: str) -> str:
    """Секрет: пробелы значимы, значение не обрезается."""
    return str(env.get(name) or "")


def _is_loopback_host(host: str) -> bool:
    if host in ("localhost", "::1") or host.endswith(".localhost"):
        return True
    try:
        import ipaddress

        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _secure_gateway(gateway: str) -> str:
    """Gateway обязан быть https; http допустим только для localhost."""
    parsed = urllib.parse.urlsplit(gateway)
    if parsed.scheme == "https" and parsed.hostname:
        return gateway
    if parsed.scheme == "http" and parsed.hostname and _is_loopback_host(parsed.hostname):
        return gateway
    raise PaymentError(
        "not_configured", "ALFABANK_GATEWAY must be an https URL (http only for localhost)"
    )


class AlfaBankProvider:
    """REST-клиент Альфа-Банка с ленивой конфигурацией из окружения."""

    name = "alfabank"

    def __init__(
        self,
        gateway: str,
        username: str,
        password: str = "",
        token: str = "",
        return_url: str = "",
    ):
        self.gateway = gateway.strip().rstrip("/")
        self.username = username.strip()
        self.password = password
        self.token = token
        self.return_url = return_url.strip()
        if not (self.gateway and self.username and (self.password or self.token)):
            raise PaymentError("not_configured", "Alfa-Bank provider is not configured")
        self.gateway = _secure_gateway(self.gateway)

    @classmethod
    def from_env_with(cls, env: Mapping[str, str]) -> "AlfaBankProvider":
        """Собрать провайдер из явного отображения переменных окружения."""
        return cls(
            gateway=_setting(env, "ALFABANK_GATEWAY"),
            username=_setting(env, "ALFABANK_USERNAME"),
            password=_secret(env, "ALFABANK_PASSWORD"),
            token=_secret(env, "ALFABANK_TOKEN"),
            return_url=_setting(env, "ALFABANK_RETURN_URL"),
        )

    @classmethod
    def from_env(cls) -> "AlfaBankProvider | None":
        """Провайдер из окружения или `None`, если конфигурация неполная."""
        try:
            return cls.from_env_with(os.environ)
        except PaymentError:
            return None

    def _auth(self) -> dict:
        params = {"userName": self.username}
        if self.token:
            params["token"] = self.token
        else:
            params["password"] = self.password
        return params

    def _post(self, endpoint: str, params: dict) -> dict:
        """POST form-urlencoded в банк и разбор JSON-ответа."""
        url = f"{self.gateway}/{endpoint}"
        data = urllib.parse.urlencode({**params, **self._auth()}).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=DEFAULT_TIMEOUT) as response:
                raw = response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            # Тело ошибки банка может содержать данные заказа — не читаем его.
            raise PaymentError(
                "provider_error", f"alfabank HTTP {exc.code}"
            ) from exc
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise PaymentError(
                "provider_unavailable", f"alfabank network error: {reason}"
            ) from exc
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            raise PaymentError(
                "provider_error", "alfabank returned invalid JSON"
            ) from None
        if not isinstance(payload, dict):
            raise PaymentError("provider_error", "alfabank returned non-object JSON")
        return payload

    @staticmethod
    def _check_error(payload: dict) -> None:
        code = str(payload.get("errorCode", "")).strip()
        if code in ("", "0"):
            return
        message = str(
            payload.get("errorMessage") or payload.get("error_message") or ""
        ).strip()
        detail = f"alfabank error {code}"
        if message:
            detail = f"{detail}: {message}"
        raise PaymentError("provider_error", detail[:200])

    def create_payment(
        self, owner: str, plan_code: str, amount_rub: int, return_url: str = ""
    ) -> dict:
        """Создать заказ в банке; `amount_rub` — целые копейки.

        Локальная pending-строка пишется до вызова банка: если банк недоступен,
        строка помечается `failed` и оплатить «осиротевший» заказ нечем.
        """
        amount = require_plan_amount(plan_code, amount_rub)
        target = (return_url or self.return_url).strip()
        if not target:
            raise ValueError("return_url is required")

        payment_id = new_payment_id()
        record_pending_payment(payment_id, owner, self.name, amount, plan_code, "")
        try:
            payload = self._post(
                "register.do",
                {
                    "orderNumber": payment_id,
                    "amount": amount,
                    "returnUrl": target,
                    "failUrl": target,
                    "description": f"MAIS MCP {plan_code}",
                },
            )
            self._check_error(payload)
            external_id = str(payload.get("orderId") or "").strip()
            form_url = str(payload.get("formUrl") or "").strip()
            if not external_id or not form_url:
                raise PaymentError(
                    "provider_error", "alfabank register.do returned no orderId/formUrl"
                )
            db.execute(
                "UPDATE payments SET external_id=? WHERE payment_id=?",
                (external_id, payment_id),
            )
        except sqlite3.IntegrityError:
            self._mark_failed(payment_id)
            raise PaymentError(
                "provider_error", "alfabank order is already registered"
            ) from None
        except Exception:
            self._mark_failed(payment_id)
            raise
        log.info(
            "alfabank payment created payment_id=%s order_id=%s amount=%s",
            payment_id,
            external_id,
            amount,
        )
        return {
            "payment_id": payment_id,
            "external_id": external_id,
            "form_url": form_url,
        }

    @staticmethod
    def _mark_failed(payment_id: str) -> None:
        """Пометить локальный платёж неуспешным; repeated callback его не найдёт."""
        try:
            db.execute(
                "UPDATE payments SET status='failed' WHERE payment_id=? AND status='pending'",
                (payment_id,),
            )
        except Exception:  # pragma: no cover - компенсация не маскирует ошибку
            pass

    def fetch_status(self, external_id: str) -> dict:
        """Статус заказа по `orderId`; `orderStatus == 2` — оплачено."""
        order_id = str(external_id or "").strip()
        if not order_id:
            raise PaymentError("invalid_callback", "orderId is required")
        payload = self._post("getOrderStatusExtended.do", {"orderId": order_id})
        self._check_error(payload)
        try:
            order_status = int(payload.get("orderStatus"))
        except (TypeError, ValueError):
            order_status = None
        raw_amount = payload.get("amount")
        try:
            amount_rub = int(raw_amount) if raw_amount is not None else None
        except (TypeError, ValueError):
            amount_rub = None
        status = STATUS_BY_ORDER.get(order_status, "pending")
        return {
            "paid": order_status == ORDER_STATUS_PAID,
            "status": status,
            "order_status": order_status,
            "amount_rub": amount_rub,
            "order_number": str(payload.get("orderNumber") or ""),
        }

    def verify_callback(self, headers: Mapping[str, str], body: dict) -> dict:
        """Проверить callback: найти платёж и перепроверить статус в банке."""
        body = body if isinstance(body, dict) else {}
        order_id = str(
            body.get("orderId") or body.get("mdOrder") or ""
        ).strip()
        order_number = str(body.get("orderNumber") or "").strip()
        payment = payment_by_external_id(order_id) if order_id else None
        if payment is None and order_number:
            payment = payment_by_id(order_number)
            if payment is not None:
                order_id = str(payment["external_id"] or "").strip()
        if payment is None:
            if not order_id:
                raise PaymentError(
                    "invalid_callback", "callback has neither orderId nor orderNumber"
                )
            raise PaymentError(
                "unknown_payment", "callback refers to an unknown order"
            )

        status = self.fetch_status(order_id)
        reported_amount = status.get("amount_rub")
        if reported_amount is not None and int(reported_amount) != int(
            payment["amount_rub"]
        ):
            raise PaymentError("invalid_amount", "callback amount does not match order")

        log.info(
            "alfabank callback verified order_id=%s status=%s amount=%s",
            order_id,
            status.get("status"),
            payment["amount_rub"],
        )
        paid = bool(status.get("paid"))
        return {
            "payment_id": payment["payment_id"],
            "external_id": order_id,
            "owner": payment["owner"],
            "plan_code": payment["plan_code"],
            "amount_rub": int(payment["amount_rub"]),
            "status": status.get("status", "pending"),
            "kind": payment["kind"] or "subscription",
            "provider": self.name,
            "paid_at": utc_stamp() if paid else None,
            "raw_sha256": payload_sha256(body),
        }
