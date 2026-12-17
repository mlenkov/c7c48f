"""Платёжный провайдер: протокол, фейковый провайдер и общие helpers.

Суммы в таблице `payments.amount_rub` — целые копейки (так названа колонка в
DDL, но копейки выбраны, чтобы не терять точность). Секреты провайдера здесь
не хранятся: адаптеры читают их из окружения и не логируют.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Mapping, Protocol, runtime_checkable

from billing.plans import get_plan
from storage import db

PAYMENT_PENDING = "pending"
PAYMENT_SUCCEEDED = "succeeded"  # legacy alias: treated as applied
PAYMENT_REFUNDED = "refunded"

# Explicit D6 state machine (created/pending/paid/applied/failed/refunded/unknown).
# `paid` means provider confirmed money; `applied` means subscription activated.
# `succeeded` remains accepted as legacy alias for already-applied payments.
PAYMENT_CREATED = "created"
PAYMENT_PAID = "paid"
PAYMENT_APPLIED = "applied"
PAYMENT_FAILED = "failed"
PAYMENT_UNKNOWN = "unknown"

PAID_STATES = frozenset({PAYMENT_PAID, PAYMENT_APPLIED, PAYMENT_SUCCEEDED})
APPLIED_STATES = frozenset({PAYMENT_APPLIED, PAYMENT_SUCCEEDED})
TERMINAL_FAILURE_STATES = frozenset({PAYMENT_FAILED, PAYMENT_REFUNDED})

# `register.do` ограничивает orderNumber 32 символами и требует уникальности.
PAYMENT_ID_PREFIX = "pay-"
PAYMENT_ID_HEX = 24


class PaymentError(RuntimeError):
    """Ошибка платёжного провайдера с машинным кодом.

    `code` используется callback-маршрутом для выбора HTTP-статуса; сообщение
    не должно содержать секретов, тела callback или платёжных данных.
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@runtime_checkable
class PaymentProvider(Protocol):
    """Контракт платёжного провайдера.

    `create_payment` принимает сумму в копейках (см. `payments.amount_rub`) и
    возвращает `{"payment_id", "external_id", "form_url"}`.
    """

    def create_payment(
        self, owner: str, plan_code: str, amount_rub: int, return_url: str = ""
    ) -> dict:
        ...

    def fetch_status(self, external_id: str) -> dict:
        ...

    def verify_callback(self, headers: Mapping[str, str], body: dict) -> dict:
        ...


def utc_stamp(now: datetime | None = None) -> str:
    """ISO 8601 UTC с точностью до секунды и суффиксом `Z`."""
    value = now or datetime.now(timezone.utc)
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace(
        "+00:00", "Z"
    )


def to_kopecks(amount_rub: Any) -> int:
    """Перевести сумму в рублях в целые копейки.

    Плановая цена задана в рублях (`billing.plans`), банк принимает копейки.
    Дробные копейки округляются по правилам арифметики.
    """
    try:
        value = Decimal(str(amount_rub))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("amount must be numeric") from None
    if not value.is_finite():
        raise ValueError("amount must be finite")
    return int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def payload_sha256(payload: Any) -> str:
    """SHA-256 канонического JSON payload; само тело не сохраняется."""
    if isinstance(payload, (bytes, bytearray)):
        return hashlib.sha256(bytes(payload)).hexdigest()
    if isinstance(payload, str):
        raw = payload
    elif isinstance(payload, (dict, list, tuple)):
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    else:
        raw = str(payload)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def new_payment_id() -> str:
    """Уникальный `payment_id` (он же `orderNumber` для банка)."""
    return PAYMENT_ID_PREFIX + uuid.uuid4().hex[:PAYMENT_ID_HEX]


def plan_price_kopecks(plan_code: str) -> int:
    """Цена тарифа в копейках; Free и неизвестный код не оплачиваются."""
    try:
        plan = get_plan(plan_code)
    except KeyError:
        raise PaymentError(
            "invalid_amount", f"unknown plan: {plan_code!r}"
        ) from None
    price = int(plan.get("price_rub") or 0)
    if price <= 0:
        raise PaymentError(
            "invalid_amount", f"plan has no price: {plan_code!r}"
        )
    return to_kopecks(price)


def require_plan_amount(plan_code: str, amount_rub: Any) -> int:
    """Сумма платежа обязана совпадать с ценой тарифа (в копейках)."""
    try:
        amount = int(amount_rub)
    except (TypeError, ValueError):
        raise PaymentError("invalid_amount", "amount must be numeric") from None
    expected = plan_price_kopecks(plan_code)
    if amount != expected:
        raise PaymentError(
            "invalid_amount",
            f"amount {amount} does not match plan price {expected}",
        )
    return amount


def payment_by_external_id(external_id: str) -> dict | None:
    """Платёж по идентификатору провайдера (`orderId`) или `None`."""
    if not external_id:
        return None
    row = db.query_one(
        "SELECT * FROM payments WHERE external_id=? ORDER BY rowid DESC LIMIT 1",
        (str(external_id),),
    )
    return dict(row) if row is not None else None


def payment_by_id(payment_id: str) -> dict | None:
    """Платёж по внутреннему `payment_id` (`orderNumber`) или `None`."""
    if not payment_id:
        return None
    row = db.query_one(
        "SELECT * FROM payments WHERE payment_id=? LIMIT 1", (str(payment_id),)
    )
    return dict(row) if row is not None else None


def record_pending_payment(
    payment_id: str,
    owner: str,
    provider: str,
    amount_rub: int,
    plan_code: str,
    external_id: str,
    kind: str = "subscription",
) -> None:
    """Сохранить созданный провайдером платёж до подтверждения оплаты."""
    db.execute(
        "INSERT INTO payments(payment_id,owner,provider,amount_rub,status,kind,"
        "plan_code,external_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
        (
            payment_id,
            owner,
            provider,
            int(amount_rub),
            PAYMENT_PENDING,
            kind,
            plan_code,
            external_id,
            utc_stamp(),
        ),
    )


class FakeProvider:
    """Детерминированный провайдер для тестов и локальных прогонов."""

    name = "fake"

    def __init__(self, status: str = PAYMENT_SUCCEEDED):
        self.status = status

    def create_payment(
        self, owner: str, plan_code: str, amount_rub: int, return_url: str = ""
    ) -> dict:
        amount = require_plan_amount(plan_code, amount_rub)
        payment_id = new_payment_id()
        external_id = "ext-" + payment_id
        record_pending_payment(
            payment_id, owner, self.name, amount_rub, plan_code, external_id
        )
        return {
            "payment_id": payment_id,
            "external_id": external_id,
            "form_url": f"https://pay.test/{payment_id}",
        }

    def fetch_status(self, external_id: str) -> dict:
        paid = self.status == PAYMENT_SUCCEEDED
        return {
            "paid": paid,
            "status": self.status,
            "order_status": 2 if paid else 6,
            "amount_rub": None,
            "order_number": "",
        }

    def make_event(
        self,
        payment_id: str,
        owner: str,
        plan_code: str,
        amount_rub: int,
        status: str = PAYMENT_SUCCEEDED,
        *,
        external_id: str | None = None,
        kind: str = "subscription",
    ) -> dict:
        """Собрать событие оплаты в форме, которую принимает `apply_payment`."""
        external_id = external_id or "ext-" + payment_id
        payload = {
            "payment_id": payment_id,
            "external_id": external_id,
            "status": status,
            "amount": int(amount_rub),
        }
        return {
            "payment_id": payment_id,
            "external_id": external_id,
            "owner": owner,
            "plan_code": plan_code,
            "amount_rub": int(amount_rub),
            "status": status,
            "kind": kind,
            "provider": self.name,
            "paid_at": utc_stamp() if status == PAYMENT_SUCCEEDED else None,
            "raw_sha256": payload_sha256(payload),
        }

    def verify_callback(self, headers: Mapping[str, str], body: dict) -> dict:
        """Проверка callback по состоянию провайдера, а не по телу запроса."""
        body = body if isinstance(body, dict) else {}
        external_id = str(body.get("external_id") or body.get("orderId") or "").strip()
        payment = payment_by_external_id(external_id)
        if payment is None:
            raise PaymentError("unknown_payment", "callback refers to unknown payment")
        status = self.fetch_status(external_id)
        return {
            "payment_id": payment["payment_id"],
            "external_id": external_id,
            "owner": payment["owner"],
            "plan_code": payment["plan_code"],
            "amount_rub": int(payment["amount_rub"]),
            "status": status.get("status", PAYMENT_PENDING),
            "kind": payment["kind"] or "subscription",
            "paid_at": utc_stamp() if status.get("paid") else None,
            "raw_sha256": payload_sha256(body),
        }
