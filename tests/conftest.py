"""
Shared pytest fixtures.

The autouse fixture below records the throttle's sleeps instead of sleeping,
so the suite runs without waiting and never depends on earlier tests. The
``client`` fixture is a client answered by the fake service (``fake``).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest

from fakes import FAKE_KEY, FakeFred
from pyfred import KEY_ENV, FredClient
from pyfred import cli as cli_module

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def sleeps(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> list[float]:
    """
    Record wrapkit's sleeps instead of sleeping, with a fresh throttle history.

    Every client shares one throttle per host (one request every 2 seconds),
    which cannot be turned off; the tests run without waiting and can assert
    the waits. Each test starts as if no request had been sent yet. The live
    test really sleeps, so it keeps to FRED's limit.

    Args:
        request (pytest.FixtureRequest): Tells whether the test is live.
        monkeypatch (pytest.MonkeyPatch): Patches the sleep and the history.

    Returns:
        list[float]: The seconds each sleep would have lasted, in order.
    """
    recorded: list[float] = []
    if request.node.get_closest_marker("live") is None:
        monkeypatch.setattr("wrapkit.http.time.sleep", recorded.append)
    monkeypatch.setattr("wrapkit.http._SHARED", {})
    return recorded


@pytest.fixture(autouse=True)
def _close_cli_log_handlers() -> Iterator[None]:
    """Remove the handlers a CLI run attached, so no log file stays open."""
    yield
    logger = logging.getLogger("pyfred")
    for handler in list(logger.handlers):
        if getattr(handler, cli_module._CLI_HANDLER_FLAG, False):
            logger.removeHandler(handler)
            handler.close()
    logger.setLevel(logging.NOTSET)


@pytest.fixture(autouse=True)
def _fake_key(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a fake key in the environment (except for the live test)."""
    if request.node.get_closest_marker("live") is None:
        monkeypatch.setenv(KEY_ENV, FAKE_KEY)


@pytest.fixture
def fake() -> FakeFred:
    """The fake FRED service behind the ``client`` fixture."""
    return FakeFred()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, fake: FakeFred) -> FredClient:
    """A client answered by the fake service."""
    monkeypatch.setattr(
        FredClient,
        "_request",
        lambda self, endpoint, params=(): fake.request(endpoint, params),
    )
    return FredClient(requests_per_second=None)
