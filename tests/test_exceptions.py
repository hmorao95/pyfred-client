"""This module tests pyfred.exceptions."""

from __future__ import annotations  # For postponed evaluation of annotations

from wrapkit import http  # For wrapkit's own rate-limit error

import pyfred  # For the package's re-export
from pyfred import exceptions  # For the exceptions module under test


def test_rate_limit_error_is_wrapkits() -> None:
    """This function checks that RateLimitError is wrapkit's, re-exported by the package."""
    assert exceptions.RateLimitError is http.RateLimitError
    assert pyfred.RateLimitError is exceptions.RateLimitError
