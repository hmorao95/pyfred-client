"""Tests for pyfred.exceptions."""

from __future__ import annotations

from wrapkit import http

import pyfred
from pyfred import exceptions


def test_rate_limit_error_is_wrapkits() -> None:
    """RateLimitError is wrapkit's, re-exported by the package."""
    assert exceptions.RateLimitError is http.RateLimitError
    assert pyfred.RateLimitError is exceptions.RateLimitError
