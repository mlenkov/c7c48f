"""Process-singleton runtime registry for integration plugins.

Explicit init/reset lifecycle. Import-time side effects are limited to module
loading (no filesystem scan). Consumers obtain the registry lazily via
``get_registry()`` which initializes on first use.

Default init (discovery=None): if ``integrations/plugins`` exists and contains
entries, load plugin folders. Otherwise fall back to legacy flat manifests in
``integrations/manifests`` with explicit ``SOURCE_ORDER`` (P1b compat path) so
consumers see the real integration set without requiring plugin folders.
The legacy path is fail-closed on missing/extra/mismatch, same as the old
``integrations.registry`` loader.
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from integrations.manager import (
    DiscoverySource,
    IntegrationRegistry,
    ManifestDirDiscovery,
    PluginManager,
    RepoConventionDiscovery,
)

_registry: IntegrationRegistry | None = None


def _default_plugins_root() -> Path:
    return Path(__file__).resolve().parent / "plugins"


def _has_plugin_entries(root: Path) -> bool:
    if not root.exists() or not root.is_dir():
        return False
    for child in root.iterdir():
        if child.is_dir() and (child / "manifest.json").is_file():
            return True
    return False


class _MergedDiscovery:
    """Merge plugin-folder locations with legacy manifest locations.

    Plugin folders take precedence for a code; legacy manifests fill gaps.
    This keeps P2 pilot plugins self-contained while preserving the legacy
    manifest source for not-yet-migrated integrations.
    """

    def __init__(self, plugins_root: Path, manifests_dir: Path):
        self._plugins_root = Path(plugins_root)
        self._manifests_dir = Path(manifests_dir)

    def discover(self):
        plugin_locs = []
        if _has_plugin_entries(self._plugins_root):
            plugin_locs = RepoConventionDiscovery(self._plugins_root).discover()
        by_code = {loc.code: loc for loc in plugin_locs}
        # Legacy fills only missing codes.
        for loc in ManifestDirDiscovery(self._manifests_dir).discover():
            if loc.code in by_code:
                continue
            by_code[loc.code] = loc
        # Return deterministic by code; manager/public_order enforce final order.
        return [by_code[code] for code in sorted(by_code)]


def init_registry(
    discovery: DiscoverySource | None = None,
    *,
    public_order: Sequence[str] | None = None,
    force: bool = False,
) -> IntegrationRegistry:
    """Build and store the process singleton registry.

    - If already initialized and not force: returns the existing registry.
    - If discovery is None: discover plugin folders under
      ``integrations/plugins`` AND legacy manifests under
      ``integrations/manifests`` (plugin wins on same code), then load with
      explicit ``SOURCE_ORDER`` (fail-closed).
    - force=True rebuilds and replaces the singleton.
    """
    global _registry
    if _registry is not None and not force:
        return _registry

    if discovery is None:
        # Lazy import to avoid circular import with integrations.registry shim.
        from integrations.registry import MANIFESTS_DIR, SOURCE_ORDER

        discovery = _MergedDiscovery(_default_plugins_root(), MANIFESTS_DIR)
        if public_order is None:
            public_order = SOURCE_ORDER

    _registry = PluginManager().load(discovery, public_order=public_order)
    return _registry


def get_registry() -> IntegrationRegistry:
    """Return the initialized singleton registry.

    Lazily initializes from the default (legacy manifest) source on first use so
    consumers do not need an explicit boot step.
    """
    if _registry is None:
        init_registry()
    return _registry


def reset_registry() -> None:
    """Clear the singleton (tests/support only)."""
    global _registry
    _registry = None
