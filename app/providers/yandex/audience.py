"""Compat shim: canonical backend lives in integrations.plugins.audience.backend."""

from integrations.plugins.audience.backend import *  # noqa: F401,F403
import integrations.plugins.audience.backend as _mod

globals().update({k: getattr(_mod, k) for k in dir(_mod) if not k.startswith('__')})

from integrations.plugins.audience.backend import AudienceBackend  # noqa: F401,E402
from integrations.plugins.audience.backend import BACKEND  # noqa: F401,E402

if hasattr(_mod, '__all__'):
    __all__ = list(_mod.__all__)
