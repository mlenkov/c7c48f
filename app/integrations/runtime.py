"""Process-singleton runtime registry for integration plugins (P1a).

Explicit init/reset lifecycle. P1a keeps this fail-closed and side-effect free
at import time: no discovery, no filesystem scans, no consumer wiring.

Default discovery (when init_registry is called with discovery=None) points at
``integrations/plugins`` next to this module. If that directory does not exist
yet (P1a ships no plugin folders), init_registry returns an empty frozen
registry rather than failing import/startup.
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from integrations.manager import (
    DiscoverySource,
    IntegrationRegistry,
    PluginManager,
    RepoConventionDiscovery,
)

_registry: IntegrationRegistry | None = None


def _default_plugins_root() -> Path:
    return Path(__file__).resolve().parent / "plugins"


def init_registry(
    discovery: DiscoverySource | None = None,
    *,
    public_order: Sequence[str] | None = None,
    force: bool = False,
) -> IntegrationRegistry:
    """Build and store the process singleton registry.

    - If already initialized and not force: returns the existing registry.
    - If discovery is None: uses RepoConventionDiscovery over the default
      ``integrations/plugins`` directory; a missing default directory yields an
      empty registry (safe explicit default for P1a).
    - force=True rebuilds and replaces the singleton.
    """
    global _registry
    if _registry is not None and not force:
        return _registry

    if discovery is None:
        root = _default_plugins_root()
        if not root.exists():
            _registry = IntegrationRegistry(())
            return _registry
        discovery = RepoConventionDiscovery(root)

    _registry = PluginManager().load(discovery, public_order=public_order)
    return _registry


def get_registry() -> IntegrationRegistry:
    """Return the initialized singleton registry.

    Raises:
        RuntimeError: if init_registry() has not been called.
    """
    if _registry is None:
        raise RuntimeError("integration registry not initialized")
    return _registry


def reset_registry() -> None:
    """Clear the singleton (tests/support only)."""
    global _registry
    _registry = None
