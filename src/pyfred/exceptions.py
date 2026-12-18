"""
This module defines the exception types raised by pyfred.

:class:`RateLimitError` is wrapkit's: a client built with a
``requests_per_second`` above :data:`pyfred.client.RATE_LIMIT` raises it.
Other errors are ``ValueError`` (bad arguments), ``RuntimeError`` (an error
answer from FRED) and the ``requests`` exceptions.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from wrapkit.http import RateLimitError  # For wrapkit's rate-limit error, re-exported

__all__ = ["RateLimitError"]
