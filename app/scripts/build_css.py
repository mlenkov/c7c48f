#!/usr/bin/env python3
"""Собирает static/theme.css из слоёв static/css/."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = [
    "static/css/tokens.css",
    "static/css/base.css",
    "static/css/components.css",
    "static/css/pages/landing.css",
    "static/css/pages/docs.css",
    "static/css/pages/design.css",
    "static/css/pages/icons.css",
    "static/css/pages/cabinet.css",
    "static/css/pages/status.css",
    "static/css/pages/data.css",
    "static/css/pages/billing.css",
]
OUT = ROOT / "static" / "theme.css"


def build() -> str:
    return "".join((ROOT / name).read_text(encoding="utf-8") for name in SOURCES)


def main() -> int:
    built = build()
    if "--check" in sys.argv:
        current = OUT.read_text(encoding="utf-8")
        if current != built:
            print("static/theme.css расходится с static/css/*. Запустите scripts/build_css.py")
            return 1
        print("static/theme.css собран из слоёв")
        return 0
    OUT.write_text(built, encoding="utf-8")
    print("static/theme.css пересобран")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
