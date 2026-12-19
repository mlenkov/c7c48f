"""Compat shim: canonical backend lives in integrations.plugins.disk.backend."""

from integrations.plugins.disk.backend import *  # noqa: F401,F403
import integrations.plugins.disk.backend as _mod

globals().update({k: getattr(_mod, k) for k in dir(_mod) if not k.startswith('__')})

from integrations.plugins.disk.backend import DiskBackend  # noqa: F401,E402
from integrations.plugins.disk.backend import BACKEND  # noqa: F401,E402

if hasattr(_mod, '__all__'):
    __all__ = list(_mod.__all__)
