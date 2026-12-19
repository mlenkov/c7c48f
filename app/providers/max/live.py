"""Compat shim: canonical MAX backend lives in integrations.plugins.max.backend."""

from integrations.plugins.max.backend import *  # noqa: F401,F403
from integrations.plugins.max.backend import BACKEND, MaxBackend

__all__ = ["BACKEND", "MaxBackend"]
