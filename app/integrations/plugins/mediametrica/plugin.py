from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from integrations.plugin import IntegrationPlugin, PluginInfo

from .backend import BACKEND, MediaMetricaBackend


class MediaMetricaConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MediaMetricaPlugin(IntegrationPlugin):
    info = PluginInfo(
        code="mediametrica",
        version="0.0.0",
        api_version="1",
        dependencies=(),
        requires=(),
        provides=(),
        manifest="manifest.json",
    )

    def config_schema(self) -> type[BaseModel]:
        return MediaMetricaConfig

    def backend(self):
        return BACKEND

    def units(self) -> dict[str, int]:
        units_path = Path(__file__).with_name("units.json")
        data = json.loads(units_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("mediametrica units.json must be a JSON object")
        out: dict[str, int] = {}
        for key, value in data.items():
            if not isinstance(key, str) or isinstance(value, bool) or not isinstance(value, int):
                raise ValueError("mediametrica units.json must map action_id to int units")
            out[key] = value
        return out


PLUGIN = MediaMetricaPlugin()
