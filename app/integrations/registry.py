"""Compat shim: integration metadata sourced from the runtime plugin registry.

P1b routes consumers through a single registry (PluginManager/runtime) while
preserving the legacy public API and values. The real source of truth is the
legacy manifests in ``integrations/manifests/*.json`` + explicit
``SOURCE_ORDER`` (until P2/P3 migrate to plugin folders).

Public API preserved: ``get``, ``available``, ``oauth_sources``,
``source_summaries``, ``default_units``, ``DESCRIPTORS``, ``ORDER``,
``reset_cache``, ``load_manifests``, ``SOURCE_ORDER``, ``MANIFESTS_DIR``.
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


def _plugin_manifest_locations(plugins_root: Path) -> list[Path]:
    """Manifest paths from plugin folders (<root>/<code>/manifest.json)."""
    root = Path(plugins_root)
    if not root.exists() or not root.is_dir():
        return []
    locations: list[Path] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name):
        if not child.is_dir():
            continue
        manifest = child / "manifest.json"
        if manifest.is_file():
            locations.append(manifest)
    return locations


def load_manifests(path: str | Path | None = None) -> dict[str, IntegrationDescriptor]:
    """Загрузить все манифесты каталога (по умолчанию ``MANIFESTS_DIR``).

    Проверяет читаемость и структуру каждого файла, уникальность ``code`` и
    соответствие ``code`` имени файла. Любая ошибка — ``ValueError`` с именем
    файла: молчаливый пропуск битого манифеста скрыл бы потерю источника.

    Для default-пути (``path is None``) загрузка plugin-aware: манифесты из
    ``integrations/plugins/*/manifest.json`` имеют приоритет, плоские legacy-
    манифесты из ``MANIFESTS_DIR`` дополняют недостающие коды. Это позволяет
    мигрированным интеграциям не держать дубликат в ``manifests/*.json`` при
    сохранении fail-closed проверки набора против ``SOURCE_ORDER``.
    Для явного ``path`` читается только указанный каталог (legacy-поведение),
    чтобы тесты валидации оставались детерминированными.
    """
    if path is None:
        return _load_manifests_merged(MANIFESTS_DIR)

    directory = Path(path)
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


def _load_manifests_merged(manifests_dir: Path) -> dict[str, IntegrationDescriptor]:
    """Merge plugin-folder manifests (priority) with flat legacy manifests."""
    plugins_root = Path(__file__).resolve().with_name("plugins")

    descriptors: dict[str, IntegrationDescriptor] = {}
    origins: dict[str, Path] = {}

    # Plugin folders first (canonical for migrated integrations).
    for manifest_path in _plugin_manifest_locations(plugins_root):
        descriptor = _parse_manifest(manifest_path)
        folder_name = manifest_path.parent.name
        if descriptor.code != folder_name:
            raise ValueError(
                f"{manifest_path.name}: code {descriptor.code!r} does not match plugin folder name {folder_name!r}"
            )
        if descriptor.code in descriptors:
            first = origins[descriptor.code]
            raise ValueError(
                f"{manifest_path.name}: duplicate code {descriptor.code!r} "
                f"(already defined in {first.name})"
            )
        descriptors[descriptor.code] = descriptor
        origins[descriptor.code] = manifest_path

    # Legacy flat manifests fill gaps only.
    directory = Path(manifests_dir)
    if directory.exists() and directory.is_dir():
        for file in sorted(directory.glob(MANIFEST_GLOB)):
            descriptor = _parse_manifest(file)
            if descriptor.code != file.stem:
                raise ValueError(
                    f"{file.name}: code {descriptor.code!r} does not match file name"
                )
            if descriptor.code in descriptors:
                # Plugin folder takes precedence; duplicate legacy is ignored.
                continue
            descriptors[descriptor.code] = descriptor
            origins[descriptor.code] = file

    if not descriptors:
        raise ValueError(f"{directory}: no manifest files matched {MANIFEST_GLOB}")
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


def _runtime_registry():
    # Lazy import to avoid import-time side effects / cycles.
    from integrations.runtime import get_registry

    return get_registry()


def _ordered_descriptors() -> list[IntegrationDescriptor]:
    reg = _runtime_registry()
    return [reg.get(code).manifest for code in reg.ordered_codes()]


def get(code: str) -> IntegrationDescriptor:
    """Дескриптор по коду; неизвестный код — ``KeyError``."""
    return _runtime_registry().get(code).manifest


def available() -> list[IntegrationDescriptor]:
    """Доступные в фасаде источники в порядке ``ORDER``."""
    return [d for d in _ordered_descriptors() if d.available]


def oauth_sources() -> tuple[str, ...]:
    """Источники с OAuth-приложением в порядке ``ORDER``."""
    return tuple(d.code for d in _ordered_descriptors() if d.oauth)


def source_summaries() -> dict[str, str]:
    """Описания доступных источников для карточек кабинета."""
    return {d.code: d.cabinet_summary for d in available()}


def default_units() -> int:
    """Стоимость read-действия по умолчанию, общая для всех источников."""
    values = {d.default_units for d in _ordered_descriptors()}
    if not values:
        raise ValueError("integration registry is empty")
    if len(values) != 1:
        raise ValueError("integration descriptors disagree on default_units")
    return values.pop()


def reset_cache(path: str | Path | None = None) -> None:
    """Перечитать манифесты; для тестов можно указать временный каталог."""
    from integrations.runtime import init_registry, reset_registry

    reset_registry()
    if path is None:
        init_registry(force=True)
        return
    discovery = ManifestDirDiscovery(Path(path))
    init_registry(discovery, public_order=SOURCE_ORDER, force=True)


class ManifestDirDiscovery:
    """Discovery over a flat manifests dir, enforcing SOURCE_ORDER membership.

    Kept here as a compat helper (mirrors manager.ManifestDirDiscovery) so
    ``reset_cache(path=...)`` can rebind to a temp dir without importing plugin
    backends. Validation remains fail-closed via PluginManager.
    """

    def __init__(self, manifests_dir: Path):
        self._dir = Path(manifests_dir)

    def discover(self):
        from integrations.manager import PluginLocation

        directory = self._dir
        if not directory.exists() or not directory.is_dir():
            raise ValueError(
                f"manifests directory does not exist or is not a directory: {directory}"
            )
        files = sorted(directory.glob(MANIFEST_GLOB))
        locations = []
        for file in files:
            locations.append(
                PluginLocation(code=file.stem, path=directory, manifest_path=file)
            )
        locations.sort(key=lambda loc: loc.code)
        return locations


def __getattr__(name: str):
    if name == "ORDER":
        return _runtime_registry().ordered_codes()
    if name == "DESCRIPTORS":
        reg = _runtime_registry()
        return {code: reg.get(code).manifest for code in reg.ordered_codes()}
    raise AttributeError(name)
