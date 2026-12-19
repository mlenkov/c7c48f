from __future__ import annotations
from pydantic import BaseModel, ConfigDict
from integrations.plugin import IntegrationPlugin, PluginInfo

class _Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

class Plugin(IntegrationPlugin):
    info = PluginInfo(code="mediametrica", version="0.0.0", api_version="1", dependencies=(), requires=(), provides=(), manifest="manifest.json")
    def config_schema(self):
        return _Config
