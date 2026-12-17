"""Реестр интеграций MAIS MCP по манифестам «инфоблок».

Один источник = один ``integrations/manifests/<code>.json``. Манифест —
единственное место, где живут метаданные интеграции; реестр только читает,
проверяет и индексирует их при импорте. Потребители (``mcp.handlers``,
``storage.cabinet``, ``webapp.views.cabinet``, ``auth.oauth_apps``,
``billing.units``) читают реестр, чтобы не держать собственные копии.

Порядок ``ORDER`` задан явно списком ``SOURCE_ORDER``, а не порядком файлов:
каталог не гарантирует стабильную сортировку между файловыми системами, а
публичный порядок выдачи (сначала источники фасада и кабинета, затем
OAuth-only приложения) — часть контракта. Список перекрёстно проверяется с
манифестами: расхождение — ошибка конфигурации, а не повод что-то пропустить.
"""

from __future__ import annotations

import json
from pathlib import Path

from integrations.descriptor import IntegrationDescriptor

MANIFESTS_DIR = Path(__file__).resolve().with_name("manifests")
MANIFEST_GLOB = "*.json"

# Публичный порядок источников. Меняется только вместе с контрактом фасада.
SOURCE_ORDER: tuple[str, ...] = (
    "direct",
    "metrica",
    "wordstat",
    "callibri",
    "disk",
    "audience",
    "max",
    "vk_ads",
)


def _parse_manifest(path: Path) -> IntegrationDescriptor:
    """Разобрать и проверить содержимое одного манифеста; ошибки называют файл."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"{path.name}: cannot read manifest: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path.name}: invalid JSON: {exc}") from exc
    try:
        return IntegrationDescriptor.from_dict(data)
    except ValueError as exc:
        raise ValueError(f"{path.name}: {exc}") from exc


def load_manifests(path: str | Path | None = None) -> dict[str, IntegrationDescriptor]:
    """Загрузить все манифесты каталога (по умолчанию ``MANIFESTS_DIR``).

    Проверяет читаемость и структуру каждого файла, уникальность ``code`` и
    соответствие ``code`` имени файла. Любая ошибка — ``ValueError`` с именем
    файла: молчаливый пропуск битого манифеста скрыл бы потерю источника.
    """
    directory = Path(path) if path is not None else MANIFESTS_DIR
    files = sorted(directory.glob(MANIFEST_GLOB))
    if not files:
        raise ValueError(f"{directory}: no manifest files matched {MANIFEST_GLOB}")

    descriptors: dict[str, IntegrationDescriptor] = {}
    origins: dict[str, Path] = {}
    for file in files:
        descriptor = _parse_manifest(file)
        if descriptor.code in descriptors:
            first = origins[descriptor.code]
            raise ValueError(
                f"{file.name}: duplicate code {descriptor.code!r} "
                f"(already defined in {first.name})"
            )
        if descriptor.code != file.stem:
            raise ValueError(
                f"{file.name}: code {descriptor.code!r} does not match file name"
            )
        descriptors[descriptor.code] = descriptor
        origins[descriptor.code] = file
    return descriptors


def _resolve_order(descriptors: dict[str, IntegrationDescriptor]) -> tuple[str, ...]:
    """Сверить набор манифестов с ``SOURCE_ORDER`` и вернуть публичный порядок."""
    missing = [code for code in SOURCE_ORDER if code not in descriptors]
    unexpected = sorted(set(descriptors) - set(SOURCE_ORDER))
    if missing or unexpected:
        raise ValueError(
            "integration manifests do not match SOURCE_ORDER: "
            f"missing={missing}, unexpected={unexpected}"
        )
    return SOURCE_ORDER


def _initialize(path: str | Path | None = None) -> None:
    """(Пере)загрузить реестр. Вызывается при импорте и из ``reset_cache``."""
    global DESCRIPTORS, ORDER
    loaded = load_manifests(path)
    ORDER = _resolve_order(loaded)
    # Сам словарь тоже в публичном порядке, а не в порядке файлов.
    DESCRIPTORS = {code: loaded[code] for code in ORDER}


DESCRIPTORS: dict[str, IntegrationDescriptor] = {}
ORDER: tuple[str, ...] = ()

_initialize(MANIFESTS_DIR)


def reset_cache(path: str | Path | None = None) -> None:
    """Перечитать манифесты; для тестов можно указать временный каталог."""
    _initialize(path)


def get(code: str) -> IntegrationDescriptor:
    """Дескриптор по коду; неизвестный код — ``KeyError``."""
    return DESCRIPTORS[code]


def available() -> list[IntegrationDescriptor]:
    """Доступные в фасаде источники в порядке ``ORDER``."""
    return [DESCRIPTORS[code] for code in ORDER if DESCRIPTORS[code].available]


def oauth_sources() -> tuple[str, ...]:
    """Источники с OAuth-приложением в порядке ``ORDER``."""
    return tuple(code for code in ORDER if DESCRIPTORS[code].oauth)


def source_summaries() -> dict[str, str]:
    """Описания доступных источников для карточек кабинета."""
    return {d.code: d.cabinet_summary for d in available()}


def default_units() -> int:
    """Стоимость read-действия по умолчанию, общая для всех источников."""
    values = {d.default_units for d in DESCRIPTORS.values()}
    if len(values) != 1:
        raise ValueError("integration descriptors disagree on default_units")
    return values.pop()
