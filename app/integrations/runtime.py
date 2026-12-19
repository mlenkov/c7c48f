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


def init_registry(
    discovery: DiscoverySource | None = None,
    *,
    public_order: Sequence[str] | None = None,
    force: bool = False,
) -> IntegrationRegistry:
    """Build and store the process singleton registry.

    - If already initialized and not force: returns the existing registry.
    - If discovery is None: prefer real plugin folders under
      ``integrations/plugins``; if absent/empty, load legacy manifests from
      ``integrations/manifests`` in ``SOURCE_ORDER`` (fail-closed).
    - force=True rebuilds and replaces the singleton.
    """
    global _registry
    if _registry is not None and not force:
        return _registry

    if discovery is None:
        root = _default_plugins_root()
        if _has_plugin_entries(root):
            discovery = RepoConventionDiscovery(root)
        else:
            # Lazy import to avoid circular import with integrations.registry shim.
            from integrations.registry import MANIFESTS_DIR, SOURCE_ORDER

            discovery = ManifestDirDiscovery(MANIFESTS_DIR)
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
