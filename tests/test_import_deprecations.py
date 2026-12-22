"""Import-time deprecation checks."""

from __future__ import annotations

import pkgutil
import subprocess
import sys

import custom_components.dolphin_boiler as integration

IMPORT_ALL = """
import importlib
import sys

import homeassistant.core

for name in sys.argv[1:]:
    importlib.import_module(name)
"""


def test_import_logs_no_deprecations() -> None:
    """Import every module in a fresh interpreter, where nothing is reported yet."""
    modules = [
        module.name
        for module in pkgutil.walk_packages(
            integration.__path__, f"{integration.__name__}."
        )
    ]
    result = subprocess.run(
        [sys.executable, "-W", "ignore", "-c", IMPORT_ALL, *modules],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "deprecated" not in result.stderr, result.stderr
