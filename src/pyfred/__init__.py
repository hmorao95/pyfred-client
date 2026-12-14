"""
Public package interface for :mod:`pyfred`.

This package wraps the FRED and ALFRED API of the Federal Reserve Bank of
St. Louis: hundreds of thousands of economic time series, each with its
history of revisions (vintages), organised by categories, releases and tags.
The client lives in :mod:`pyfred.client`, the argument checks and constants
in :mod:`pyfred.queries` and the command line in :mod:`pyfred.cli`; the names
most callers need are re-exported here, so ``from pyfred import FredClient``
is enough.

Exports:
    FredClient: The client for series, observations, vintages and listings.
    UNITS: FRED's ``units`` transformations (``pch``, ``pc1``, ``log``, ...).
    FREQUENCIES: FRED's ``frequency`` aggregation codes.
    AGGREGATIONS: FRED's ``aggregation_method`` codes.
    OUTPUT_TYPES: FRED's ``output_type`` codes for real-time observations.
    EARLIEST: The earliest real-time day (``1776-07-04``).
    LATEST: The latest real-time day (``9999-12-31``, "still current").
    BASE_URL: Root of the FRED API.
    V2_URL: Root of FRED API version 2 (whole releases in bulk).
    DEFAULT_RATE: The default request rate (one every 2 seconds).
    RATE_LIMIT: FRED's request limit, the fastest rate allowed (120 a minute).
    KEY_ENV: The environment variable read for the API key.
    main: Entry point for the ``python-fire`` command-line interface.
"""

from __future__ import annotations

from pyfred.cli import main
from pyfred.client import (
    BASE_URL,
    DEFAULT_RATE,
    KEY_ENV,
    RATE_LIMIT,
    V2_URL,
    FredClient,
)
from pyfred.exceptions import RateLimitError
from pyfred.queries import (
    AGGREGATIONS,
    EARLIEST,
    FREQUENCIES,
    LATEST,
    OUTPUT_TYPES,
    UNITS,
)

__version__ = "0.4.1"

__all__ = [
    "AGGREGATIONS",
    "BASE_URL",
    "DEFAULT_RATE",
    "EARLIEST",
    "FREQUENCIES",
    "KEY_ENV",
    "LATEST",
    "OUTPUT_TYPES",
    "RATE_LIMIT",
    "UNITS",
    "V2_URL",
    "FredClient",
    "RateLimitError",
    "main",
]
