"""
Shared pytest fixtures.

The autouse fixture below records the throttle's sleeps instead of sleeping,
so the suite runs without waiting and never depends on earlier tests.
"""

from __future__ import annotations

import pytest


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
