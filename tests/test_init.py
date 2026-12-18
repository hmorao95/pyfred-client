"""This module tests the package interface: exports and versions."""

from __future__ import annotations  # For postponed evaluation of annotations

from pathlib import Path  # For the project root

import pyfred  # For the package version and exports
from pyfred import client as client_module  # For the module the client comes from


# --------------------------------------------------------------------------- #
# Packaging
# --------------------------------------------------------------------------- #
def test_version_matches_citation() -> None:
    """This function checks that the version in pyproject.toml, __version__ and CITATION.cff agree."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    citation = (root / "CITATION.cff").read_text("utf-8")
    version = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert pyfred.__version__ == version
    assert f'version: "{version}"' in citation


def test_exports() -> None:
    """This function checks that the package exports its public names, the client from pyfred.client."""
    assert sorted(pyfred.__all__) == [
        "AGGREGATIONS",
        "BASE_URL",
        "DEFAULT_RATE",
        "EARLIEST",
        "FREQUENCIES",
        "FredClient",
        "KEY_ENV",
        "LATEST",
        "OUTPUT_TYPES",
        "RATE_LIMIT",
        "RateLimitError",
        "UNITS",
        "V2_URL",
        "main",
    ]
    assert pyfred.FredClient is client_module.FredClient
