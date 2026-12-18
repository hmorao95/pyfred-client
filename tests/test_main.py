"""This module tests python -m pyfred."""

from __future__ import annotations  # For postponed evaluation of annotations

import os  # For the system root the child process needs
import subprocess  # For the child process  # ruff: ignore[suspicious-subprocess-import] - runs python -m pyfred --help
import sys  # For the running interpreter
from pathlib import Path  # For the project root

from pyfred import __main__ as entry  # For the __main__ module under test
from pyfred import cli  # For the CLI module __main__ calls

ROOT = Path(__file__).parents[1]


def test_main_module_runs_cli() -> None:
    """This function checks that python -m pyfred runs the console-script entry point."""
    assert vars(entry)["cli"] is cli.cli


def test_python_dash_m_help() -> None:
    """This function checks that python -m pyfred --help shows the help and exits 0."""
    result = subprocess.run(
        [sys.executable, "-m", "pyfred", "--help"],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PAGER": "cat",
            "PYTHONPATH": str(ROOT / "src"),
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        },
        timeout=120,
    )
    assert result.returncode == 0
    assert "--log_level" in result.stdout + result.stderr
