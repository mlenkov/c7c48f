"""Compat shim: canonical backend lives in integrations.plugins.mediametrica.backend."""

from __future__ import annotations

import sys
import types

from integrations.plugins.mediametrica import backend as _impl

# Re-export public names
from integrations.plugins.mediametrica.backend import *  # noqa: F401,F403

# Install wrappers for callable/module attrs so monkeypatching this shim module
# (e.g. providers.yandex.wordstat._api_key) affects backend code that imported
# these names at definition time.
_SKIP = {"__builtins__", "__cached__", "__doc__", "__file__", "__loader__", "__name__", "__package__", "__spec__"}

def _make_wrapper(_name, _original):
    def wrapper(*args, **kwargs):
        shim = sys.modules.get(__name__)
        current = getattr(shim, _name, _original) if shim is not None else _original
        if current is wrapper:
            current = _original
        if callable(current):
            return current(*args, **kwargs)
        return current
    wrapper.__name__ = getattr(_original, "__name__", _name)
    wrapper.__qualname__ = getattr(_original, "__qualname__", _name)
    try:
        wrapper.__wrapped__ = _original
    except Exception:
        pass
    return wrapper

for _name, _val in list(_impl.__dict__.items()):
    if _name in _SKIP:
        continue
    if isinstance(_val, types.FunctionType):
        _wrapper = _make_wrapper(_name, _val)
        globals()[_name] = _wrapper
        setattr(_impl, _name, _wrapper)
    elif not _name.startswith("__"):
        # keep constants/classes in sync reference
        globals().setdefault(_name, _val)

# Ensure common patch points exist on shim too
for _name in ("BACKEND",):
    if hasattr(_impl, _name):
        globals()[_name] = getattr(_impl, _name)
