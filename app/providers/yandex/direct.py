"""Compat shim: canonical backend lives in integrations.plugins.direct.backend."""

from integrations.plugins.direct.backend import *  # noqa: F401,F403
import integrations.plugins.direct.backend as _mod

globals().update({k: getattr(_mod, k) for k in dir(_mod) if not k.startswith('__')})

from integrations.plugins.direct.backend import DirectBackend  # noqa: F401,E402
from integrations.plugins.direct.backend import BACKEND  # noqa: F401,E402

if hasattr(_mod, '__all__'):
    __all__ = list(_mod.__all__)
