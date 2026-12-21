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
    "direct2",
    "metrica",
    "wordstat",
    "callibri",
    "disk",
    "audience",
    "max",
    "vk_ads",
    "appmetrica",
    "mediametrica",
    "webmaster",
    "tovary",
    "eda",
    "market",
    "spravochnik",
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


def _load_manifest_dir(directory: Path) -> dict[str, IntegrationDescriptor]:
    descriptors: dict[str, IntegrationDescriptor] = {}
    origins: dict[str, Path] = {}
    if not directory.exists() or not directory.is_dir():
        return descriptors
    for file in sorted(directory.glob(MANIFEST_GLOB)):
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


def load_manifests(path: str | Path | None = None) -> dict[str, IntegrationDescriptor]:
    """Загрузить все манифесты каталога (по умолчанию ``MANIFESTS_DIR``).

    Проверяет читаемость и структуру каждого файла, уникальность ``code`` и
    соответствие ``code`` имени файла. Любая ошибка — ``ValueError`` с именем
    файла: молчаливый пропуск битого манифеста скрыл бы потерю источника.

    Для default path также подмешивает plugin-folder manifests
    (``integrations/plugins/*/manifest.json``), plugin wins on same code.
    """
    directory = Path(path) if path is not None else MANIFESTS_DIR
    descriptors = _load_manifest_dir(directory)

    # Plugin-aware compat for default manifest dir.
    if path is None:
        plugins_root = Path(__file__).resolve().parent / "plugins"
        if plugins_root.is_dir():
            for plugin_dir in sorted(plugins_root.iterdir(), key=lambda p: p.name):
                manifest = plugin_dir / "manifest.json"
                if not manifest.is_file():
                    continue
                descriptor = _parse_manifest(manifest)
                if descriptor.code != plugin_dir.name:
                    raise ValueError(
                        f"{manifest}: code {descriptor.code!r} does not match plugin dir"
                    )
                descriptors[descriptor.code] = descriptor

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
    directory = Path(path)
    discovery = ManifestDirDiscovery(directory)
    discovered = {p.stem for p in directory.glob(MANIFEST_GLOB)}
    public_order = tuple(c for c in SOURCE_ORDER if c in discovered)
    init_registry(discovery, public_order=public_order, force=True)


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
        if not files:
            raise ValueError(f"{directory}: no manifest files matched {MANIFEST_GLOB}")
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
