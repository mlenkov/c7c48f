"""Compat shim: canonical backend lives in integrations.plugins.wordstat.backend."""

from integrations.plugins.wordstat.backend import *  # noqa: F401,F403
import integrations.plugins.wordstat.backend as _mod

globals().update({k: getattr(_mod, k) for k in dir(_mod) if not k.startswith('__')})

from integrations.plugins.wordstat.backend import WordstatBackend  # noqa: F401,E402
from integrations.plugins.wordstat.backend import BACKEND  # noqa: F401,E402

if hasattr(_mod, '__all__'):
    __all__ = list(_mod.__all__)
