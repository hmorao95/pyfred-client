"""
This module is the public package interface for :mod:`pyfred`.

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

from __future__ import annotations  # For postponed evaluation of annotations

from pyfred.cli import main  # For the console-script entry point
from pyfred.client import (
    BASE_URL,  # For re-exporting the API root URL
    DEFAULT_RATE,  # For re-exporting the default request rate
    KEY_ENV,  # For re-exporting the API key's variable name
    RATE_LIMIT,  # For re-exporting FRED's request limit
    V2_URL,  # For re-exporting the version 2 root URL
    FredClient,  # For re-exporting the client class
)
from pyfred.exceptions import RateLimitError  # For re-exporting the rate-limit error
from pyfred.queries import (
    AGGREGATIONS,  # For re-exporting the aggregation codes
    EARLIEST,  # For re-exporting the earliest real-time day
    FREQUENCIES,  # For re-exporting the frequency codes
    LATEST,  # For re-exporting the latest real-time day
    OUTPUT_TYPES,  # For re-exporting the output-type codes
    UNITS,  # For re-exporting the units transformations
)

__version__ = "0.5.2"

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
