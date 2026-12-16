"""CSS собирается из исходников и не расходится с theme.css."""

from __future__ import annotations

import runpy
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "build_css.py"


class CssBuildTest(unittest.TestCase):
    def test_theme_is_built_from_sources(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--check"],
                                cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_all_css_sources_are_in_the_build(self):
        module = runpy.run_path(str(SCRIPT))
        listed = set(module["SOURCES"])
        actual = {str(path.relative_to(ROOT))
                  for path in (ROOT / "static" / "css").rglob("*.css")}
        self.assertEqual(actual, listed)

    def test_check_detects_drift(self):
        output = ROOT / "static" / "theme.css"
        original = output.read_text(encoding="utf-8")
        try:
            output.write_text(original + "\n/* drift */\n", encoding="utf-8")
            result = subprocess.run([sys.executable, str(SCRIPT), "--check"],
                                    cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
        finally:
            output.write_text(original, encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
