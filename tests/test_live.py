"""This module holds a live smoke test against the real FRED API (run with -m live)."""

from __future__ import annotations  # For postponed evaluation of annotations

import os  # For checking the key is set

import pytest  # For the live marker

from pyfred import KEY_ENV, FredClient  # For the key's variable name and the client


# --------------------------------------------------------------------------- #
# Live smoke test (opt in with -m live; needs FRED_API_KEY)
# --------------------------------------------------------------------------- #
@pytest.mark.live
def test_live_gdp_and_vintages() -> None:
    """This function checks live GDP observations, a transformation and its first vintages."""
    if not os.environ.get(KEY_ENV):
        pytest.skip(f"{KEY_ENV} is not set")
    fred = FredClient()
    gdp = fred.observations("GDP", start="2020", end="2020", units="pch", tidy=True)
    assert len(gdp) == 4
    assert gdp["unit"].str.startswith("Percent Change").all()
    vintages = fred.vintage_dates("GDP", realtime_end="1992-12-31")
    assert not vintages.empty
    first = fred.observations(
        "GDP", start="1991", end="1991", vintage_dates=vintages["vintage_date"].iloc[:1]
    )
    assert {"realtime_start", "realtime_end"} <= set(first.columns)
