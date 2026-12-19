"""Контракт интеграции-плагина (P1a).

Определяет единственный программный контракт, который ядро ожидает от
интеграции: паспорт ``PluginInfo`` (frozen, без секретов), протокол живого
бэкенда ``Provider`` и базовый класс ``IntegrationPlugin``. Валидация
манифеста делегируется data-first валидатору ``IntegrationDescriptor`` —
код интеграции при этом не импортируется.

Термины: домен = «интеграция», техмеханизм поставки = «плагин».
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from integrations.descriptor import IntegrationDescriptor


class PluginInfo(BaseModel):
    """Паспорт плагина. Только метаданные, без секретов.

    Frozen/extra=forbid: опечатка или попытка пронести секретное поле — ошибка
    на этапе загрузки, а не молчаливое поле в реестре/логах.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str = Field(min_length=1)
    version: str
    api_version: str
    dependencies: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    provides: tuple[str, ...] = ()
    manifest: str = "manifest.json"


class Provider(Protocol):
    """Минимальный протокол живого бэкенда, который вызывает ядро.

    ``context`` — ConnectionContext; тип намеренно свободный, чтобы контракт не
    тянул storage/auth-зависимости и не создавал циклических импортов.
    """

    def read(self, action_id: str, args: dict, *, context: Any) -> dict: ...


class IntegrationPlugin(ABC):
    """Базовый класс интеграции-плагина.

    Обязательное: ``info`` и ``config_schema()``. Остальное — безопасные дефолты,
    чтобы простая интеграция не тянула лишнюю поверхность.
    """

    info: PluginInfo

    @abstractmethod
    def config_schema(self) -> type[BaseModel]:
        """Схема админ-настроек (pydantic-модель)."""

    def backend(self) -> Provider | None:
        """Живой бэкенд или None (accountless/fixture-only)."""
        return None

    def units(self) -> dict[str, int]:
        """Переопределения стоимости действий (action_id -> units)."""
        return {}

    def oauth(self) -> Any:
        """OAuth-специфика источника или None."""
        return None

    def initialize(self, config: BaseModel) -> None:
        """Однократная инициализация с уже валидным конфигом."""
        return None


def validate_manifest_dict(
    manifest_dict: dict,
    *,
    source: str = "<manifest>",
) -> IntegrationDescriptor:
    """Провалидировать манифест data-first и вернуть дескриптор.

    Оборачивает ошибку именем источника/файла — как это делает registry,
    чтобы падение загрузки называло конкретный манифест (fail-closed).
    """
    try:
        return IntegrationDescriptor.from_dict(manifest_dict)
    except ValueError as exc:
        raise ValueError(f"{source}: {exc}") from exc


def validate_plugin_info(info: PluginInfo, manifest: dict) -> None:
    """Сверить паспорт плагина с манифестом. Расхождение = fail-closed.

    ``code`` обязан совпадать. ``version`` сравнивается, только если он объявлен
    в манифесте: это сохраняет обратную совместимость на время миграции (в
    текущих манифестах поля version ещё нет). Любое несовпадение — ValueError с
    именами и обоими значениями.
    """
    manifest_code = manifest.get("code")
    if manifest_code != info.code:
        raise ValueError(
            f"plugin/manifest code mismatch: plugin code={info.code!r}, "
            f"manifest code={manifest_code!r}"
        )

    manifest_version = manifest.get("version")
    if manifest_version is not None and manifest_version != info.version:
        raise ValueError(
            f"plugin/manifest version mismatch for {info.code!r}: "
            f"plugin version={info.version!r}, manifest version={manifest_version!r}"
        )
