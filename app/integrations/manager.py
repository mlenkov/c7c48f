"""PluginManager (P1a): discover/validate/resolve/register/freeze.

Детерминированная загрузка интеграций-плагинов из папок. Контракт данных
валидируется через ``validate_manifest_dict``/``validate_plugin_info``;
зависимости проверяются топосортом. Публичный порядок — авторитетный
контракт; топосорт используется только для порядка init (tie-break по
публичному порядку). Реестр замораживается после сборки.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol, Sequence

from integrations.descriptor import IntegrationDescriptor
from integrations.plugin import PluginInfo, validate_manifest_dict, validate_plugin_info


@dataclass(frozen=True)
class PluginLocation:
    code: str
    path: Path
    manifest_path: Path


class DiscoverySource(Protocol):
    def discover(self) -> list[PluginLocation]: ...


class RepoConventionDiscovery:
    """Обнаружение плагинов по конвенции ``<root>/<code>/manifest.json``."""

    def __init__(self, root: Path):
        self._root = Path(root)

    def discover(self) -> list[PluginLocation]:
        root = self._root
        if not root.exists() or not root.is_dir():
            raise ValueError(f"plugin discovery root does not exist or is not a directory: {root}")
        locations: list[PluginLocation] = []
        for child in sorted(root.iterdir(), key=lambda p: p.name):
            if not child.is_dir():
                continue
            manifest_path = child / "manifest.json"
            if not manifest_path.is_file():
                continue
            locations.append(
                PluginLocation(
                    code=child.name,
                    path=child,
                    manifest_path=manifest_path,
                )
            )
        # Stable sorted by code name (deterministic) — already ensured by iteration order.
        locations.sort(key=lambda loc: loc.code)
        return locations


class ManifestDirDiscovery:
    """Legacy discovery: flat ``<manifests_dir>/<code>.json`` files.

    Used as the P1b compat path when no plugin folders exist. Builds
    ``PluginLocation`` entries from existing manifest JSON files; validation
    and public-order enforcement remain in ``PluginManager`` (fail-closed).
    Does not import plugin backend code.

    An existing-but-empty manifests dir yields no locations: migrated
    integrations may be supplied by plugin folders, while the final
    public-order/missing-set check remains fail-closed in PluginManager.
    """

    def __init__(self, manifests_dir: Path):
        self._dir = Path(manifests_dir)

    def discover(self) -> list[PluginLocation]:
        directory = self._dir
        if not directory.exists() or not directory.is_dir():
            raise ValueError(
                f"manifests directory does not exist or is not a directory: {directory}"
            )
        files = sorted(directory.glob("*.json"))
        locations: list[PluginLocation] = []
        for file in files:
            locations.append(
                PluginLocation(
                    code=file.stem,
                    path=directory,
                    manifest_path=file,
                )
            )
        locations.sort(key=lambda loc: loc.code)
        return locations


@dataclass(frozen=True)
class LoadedPlugin:
    info: PluginInfo
    manifest: IntegrationDescriptor
    path: Path
    status: str = "loaded"
    error: str | None = None


# Manifest keys that are plugin-metadata (not part of IntegrationDescriptor schema).
# They are read from the raw dict for PluginInfo/defaults and stripped from the
# copy passed to manifest-schema validation, so descriptor validation stays
# unchanged/strict for everything else.
_META_KEYS = ("version", "dependencies", "requires", "provides")


class IntegrationRegistry:
    """Frozen, read-only registry of loaded plugins in public order."""

    __slots__ = ("_ordered", "_index")

    def __init__(self, plugins: Sequence[LoadedPlugin]):
        ordered = tuple(plugins)
        index: dict[str, LoadedPlugin] = {}
        for plugin in ordered:
            code = plugin.info.code
            if code in index:
                raise ValueError(f"duplicate plugin code in registry: {code!r}")
            index[code] = plugin
        object.__setattr__(self, "_ordered", ordered)
        object.__setattr__(self, "_index", MappingProxyType(index))

    def ordered_codes(self) -> tuple[str, ...]:
        return tuple(plugin.info.code for plugin in self._ordered)

    def get(self, code: str) -> LoadedPlugin:
        try:
            return self._index[code]
        except KeyError as exc:
            raise KeyError(code) from exc

    def available(self) -> tuple[LoadedPlugin, ...]:
        return tuple(p for p in self._ordered if p.manifest.available)

    def accountless_codes(self) -> frozenset[str]:
        return frozenset(
            p.info.code for p in self._ordered if not p.manifest.requires_connection
        )

    def __contains__(self, code: object) -> bool:
        return code in self._index

    def __len__(self) -> int:
        return len(self._ordered)

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("IntegrationRegistry is frozen")

    def __repr__(self) -> str:
        return f"IntegrationRegistry(ordered_codes={self.ordered_codes()!r})"


class PluginManager:
    def load(
        self,
        discovery: DiscoverySource,
        *,
        public_order: Sequence[str] | None = None,
    ) -> IntegrationRegistry:
        locations = list(discovery.discover())
        loaded_by_code: dict[str, LoadedPlugin] = {}

        for loc in locations:
            manifest_dict = self._read_manifest(loc.manifest_path)
            manifest_code = manifest_dict.get("code")
            code_hint = repr(manifest_code) if isinstance(manifest_code, str) and manifest_code else None

            # Read plugin metadata from raw dict with defaults (manifest schema stays as-is).
            version = self._meta_str(manifest_dict, "version", "0.0.0", loc.manifest_path, code_hint)
            dependencies = self._meta_str_tuple(manifest_dict, "dependencies", loc.manifest_path, code_hint)
            requires = self._meta_str_tuple(manifest_dict, "requires", loc.manifest_path, code_hint)
            provides = self._meta_str_tuple(manifest_dict, "provides", loc.manifest_path, code_hint)

            # Validate manifest schema (strict, unchanged) on a copy without meta keys.
            manifest_for_validation = {
                k: v for k, v in manifest_dict.items() if k not in _META_KEYS
            }
            descriptor = validate_manifest_dict(
                manifest_for_validation,
                source=str(loc.manifest_path),
            )

            info = PluginInfo(
                code=descriptor.code,
                version=version,
                api_version="1",
                dependencies=dependencies,
                requires=requires,
                provides=provides,
                manifest="manifest.json",
            )
            # Validate plugin info against the original raw manifest dict.
            validate_plugin_info(info, manifest_dict)

            # Folder name == manifest.code == info.code (fail-closed, names path).
            if loc.code != descriptor.code or loc.code != info.code:
                raise ValueError(
                    f"plugin folder/manifest code mismatch at {loc.path}: "
                    f"folder={loc.code!r}, manifest.code={descriptor.code!r}, info.code={info.code!r}"
                )

            if info.code in loaded_by_code:
                other = loaded_by_code[info.code]
                raise ValueError(
                    f"duplicate plugin code {info.code!r}: {other.path} and {loc.path}"
                )

            loaded_by_code[info.code] = LoadedPlugin(
                info=info,
                manifest=descriptor,
                path=loc.path,
                status="loaded",
                error=None,
            )

        discovered_codes = tuple(loc.code for loc in locations)
        resolved_public_order = self._resolve_public_order(
            discovered_codes=discovered_codes,
            public_order=public_order,
            loaded_by_code=loaded_by_code,
        )

        # Dependency validation / topo init order (tie-break by public order).
        self._resolve_init_order(loaded_by_code, public_order=resolved_public_order)

        # Register in public order.
        ordered_plugins = tuple(loaded_by_code[code] for code in resolved_public_order)
        return IntegrationRegistry(ordered_plugins)

    def _meta_str(
        self,
        manifest_dict: dict,
        key: str,
        default: str,
        manifest_path: Path,
        code_hint: str | None,
    ) -> str:
        if key not in manifest_dict:
            return default
        value = manifest_dict[key]
        if not isinstance(value, str):
            where = f" for {code_hint}" if code_hint else ""
            raise ValueError(
                f"{manifest_path}: field {key!r}{where} must be a string, got {type(value).__name__}"
            )
        return value

    def _meta_str_tuple(
        self,
        manifest_dict: dict,
        key: str,
        manifest_path: Path,
        code_hint: str | None,
    ) -> tuple[str, ...]:
        if key not in manifest_dict:
            return ()
        value = manifest_dict[key]
        if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
            where = f" for {code_hint}" if code_hint else ""
            raise ValueError(
                f"{manifest_path}: field {key!r}{where} must be a list of strings"
            )
        result: list[str] = []
        for i, item in enumerate(value):
            if not isinstance(item, str):
                where = f" for {code_hint}" if code_hint else ""
                raise ValueError(
                    f"{manifest_path}: field {key!r}{where} must contain only strings (index {i} is {type(item).__name__})"
                )
            result.append(item)
        return tuple(result)

    def _read_manifest(self, manifest_path: Path) -> dict:
        try:
            raw = manifest_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"{manifest_path}: cannot read manifest: {exc}") from exc
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{manifest_path}: invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"{manifest_path}: manifest must be a JSON object")
        return data

    def _resolve_public_order(
        self,
        *,
        discovered_codes: tuple[str, ...],
        public_order: Sequence[str] | None,
        loaded_by_code: dict[str, LoadedPlugin],
    ) -> tuple[str, ...]:
        discovered_set = set(discovered_codes)
        # Sanity: discovered codes must match loaded keys (same set).
        loaded_set = set(loaded_by_code)
        if discovered_set != loaded_set:
            missing = sorted(loaded_set - discovered_set)
            extra = sorted(discovered_set - loaded_set)
            raise ValueError(
                "discovered plugin set does not match loaded plugin set: "
                f"missing={missing}, extra={extra}"
            )

        if public_order is None:
            # Deterministic discovered order (discovery already sorts by code).
            return discovered_codes

        order = tuple(public_order)
        missing = [code for code in order if code not in loaded_set]
        unexpected = sorted(loaded_set - set(order))
        if missing or unexpected:
            raise ValueError(
                "public_order does not match discovered plugins: "
                f"missing={missing}, unexpected={unexpected}"
            )
        # Also reject duplicates in public_order.
        if len(order) != len(set(order)):
            seen: set[str] = set()
            dupes: list[str] = []
            for code in order:
                if code in seen and code not in dupes:
                    dupes.append(code)
                seen.add(code)
            raise ValueError(f"public_order contains duplicates: {dupes}")
        return order

    def _resolve_init_order(
        self,
        loaded_by_code: dict[str, LoadedPlugin],
        *,
        public_order: tuple[str, ...],
    ) -> tuple[str, ...]:
        """Validate deps and return deterministic init order (topo, tie-broken by public order).

        The returned init order is computed for validation/determinism; the registry
        itself stores plugins in public order (authoritative).
        """
        public_index = {code: i for i, code in enumerate(public_order)}
        # Validate missing deps explicitly for clear error.
        for code in public_order:
            info = loaded_by_code[code].info
            for dep in info.dependencies:
                if dep not in loaded_by_code:
                    raise ValueError(
                        f"plugin {code!r} depends on unknown plugin {dep!r}"
                    )

        ts: TopologicalSorter[str] = TopologicalSorter()
        for code in public_order:
            info = loaded_by_code[code].info
            ts.add(code, *info.dependencies)

        try:
            ts.prepare()
        except CycleError as exc:
            # CycleError.args[1] contains the cycle nodes when available.
            cycle = exc.args[1] if len(exc.args) > 1 else None
            detail = f" involving {cycle!r}" if cycle else ""
            raise ValueError(f"dependency cycle detected{detail}") from exc

        init_order: list[str] = []
        while ts.is_active():
            ready = list(ts.get_ready())
            # tie-break by public order
            ready.sort(key=lambda c: public_index.get(c, len(public_index)))
            for node in ready:
                init_order.append(node)
                ts.done(node)

        # Sanity check: same set
        if set(init_order) != set(public_order):
            raise ValueError(
                "internal error: init order does not match public order set: "
                f"init={init_order}, public={public_order}"
            )
        return tuple(init_order)
