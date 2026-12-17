"""
Shared pytest fixtures.

The autouse fixture below records the throttle's sleeps instead of sleeping,
so the suite runs without waiting and never depends on earlier tests. The
``client`` fixture is a client answered by the fake service (``fake``).
"""

from __future__ import annotations

import pytest
from wrapkit.testing import cli_logger_fixture

from fakes import FAKE_KEY, FakeFred
from pyfred import KEY_ENV, FredClient
from pyfred import cli as cli_module

# wrapkit's fixtures: fresh throttles and a fake clock.
pytest_plugins = ["wrapkit.testing"]


@pytest.fixture(autouse=True)
def sleeps(wrapkit_fresh_throttles: None, wrapkit_sleeps: list[float]) -> list[float]:
    """
    Record wrapkit's sleeps instead of sleeping, with a fresh throttle history.

    Every client shares one throttle per host (one request every 2 seconds),
    which cannot be turned off; the tests run without waiting and can assert
    the waits. Each test starts as if no request had been sent yet, on a
    clock that only the sleeps move (and without jitter). The live test
    really sleeps, so it keeps to FRED's limit.

    Args:
        wrapkit_fresh_throttles (None): Clears the shared throttle history.
        wrapkit_sleeps (list[float]): wrapkit's recorded sleeps.

    Returns:
        list[float]: The seconds each sleep would have lasted, in order.
    """
    return wrapkit_sleeps


# Remove the handlers a CLI run attached, so no log file stays open.
_close_cli_log_handlers = cli_logger_fixture("pyfred", cli_module._CLI_HANDLER_FLAG)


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
