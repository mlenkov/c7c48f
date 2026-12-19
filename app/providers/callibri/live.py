"""Compat shim: canonical backend lives in integrations.plugins.callibri.backend."""

from integrations.plugins.callibri.backend import *  # noqa: F401,F403
import integrations.plugins.callibri.backend as _mod

globals().update({k: getattr(_mod, k) for k in dir(_mod) if not k.startswith('__')})

from integrations.plugins.callibri.backend import CallibriBackend  # noqa: F401,E402
from integrations.plugins.callibri.backend import BACKEND, LiveBackend, fetch_sites, ACTIVE_SITE_ID, ACTIVE_TOKEN_REF, ACTIVE_USER_EMAIL  # noqa: F401,E402

if hasattr(_mod, '__all__'):
    __all__ = list(_mod.__all__)
