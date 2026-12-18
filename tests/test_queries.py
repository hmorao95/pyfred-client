"""This module tests pyfred.queries: argument checks and query parameters."""

from __future__ import annotations  # For postponed evaluation of annotations

from typing import Any  # For loose parameter types

import pandas as pd  # For timestamp arguments
import pytest  # For parametrised cases and raises

from pyfred import (
    EARLIEST,  # For the earliest real-time day
    LATEST,  # For the latest real-time day
    UNITS,  # For the units codes
    queries,  # For the query helpers under test
)


# --------------------------------------------------------------------------- #
# Arguments
# --------------------------------------------------------------------------- #
def test_ids_and_lists() -> None:
    """This function checks that ids are split, upper-cased and deduplicated; tags keep their blanks."""
    assert queries._ids("gdp, unrate;GDP") == ["GDP", "UNRATE"]
    assert queries._ids(["dgs10", "dgs2"]) == ["DGS10", "DGS2"]
    assert queries._texts(10) == ["10"]
    with pytest.raises(ValueError, match="No series id"):
        queries._ids(" ")
    assert queries._tag_list("usa; interest rate") == "usa;interest rate"
    assert queries._tag_list(["usa", "m2"]) == "usa;m2"
    assert queries._tag_list(None) is None
    assert queries._tag_list(";") is None


@pytest.mark.parametrize(
    ("value", "end", "expected"),
    [
        ("2024", False, "2024-01-01"),
        ("2024", True, "2024-12-31"),
        ("2024-Q2", True, "2024-06-30"),
        ("2024-02", True, "2024-02-29"),
        ("2024-06-15", True, "2024-06-15"),
        ("2024-06-15T12:00", True, "2024-06-15"),
        (LATEST, True, LATEST),
        (EARLIEST, False, EARLIEST),
        (pd.Timestamp("2024-03-01 10:00"), False, "2024-03-01"),
        (pd.Timestamp("2024-03-01").date(), True, "2024-03-01"),
        (None, True, None),
    ],
)
def test_day(value: Any, *, end: bool, expected: str | None) -> None:
    """This function checks that dates and periods become ISO days; an end covers its whole period."""
    assert queries._day(value, end=end) == expected


def test_day_and_span_errors() -> None:
    """This function checks that bad dates and reversed bounds are refused."""
    with pytest.raises(ValueError, match="Cannot parse date '2024-02-30'"):
        queries._day("2024-02-30")
    with pytest.raises(ValueError, match="Cannot parse period"):
        queries._day("someday")
    with pytest.raises(ValueError, match="Observation start"):
        queries._span("2024-02", "2024-01", "Observation")


def test_choices() -> None:
    """This function checks that coded options are checked against the documented codes."""
    assert queries._choice("units", " PCH ", UNITS) == "pch"
    assert queries._choice("units", None, UNITS) is None
    with pytest.raises(ValueError, match="Unknown units 'pct'"):
        queries._choice("units", "pct", UNITS)
    assert queries._output_type("2") == 2
    assert queries._output_type(None) is None
    for bad in (5, "x"):
        with pytest.raises(ValueError, match="Unknown output_type"):
            queries._output_type(bad)


def test_vintages() -> None:
    """This function checks that vintage dates are parsed, sorted and deduplicated."""
    assert queries._vintages("2020-02-01,2019-01-01, 2020-02-01") == [
        "2019-01-01",
        "2020-02-01",
    ]
    assert queries._vintages(pd.Timestamp("2021-05-05")) == ["2021-05-05"]
    assert queries._vintages([pd.Timestamp("2021-05-05").date(), "2020"]) == [
        "2020-01-01",
        "2021-05-05",
    ]
    with pytest.raises(ValueError, match="vintage_dates is empty"):
        queries._vintages("")


def test_is_realtime() -> None:
    """This function checks that real-time mode follows the real-time options."""
    assert not queries._is_realtime({})
    assert not queries._is_realtime({"output_type": 1, "units": "pch"})
    assert queries._is_realtime({"output_type": "4"})
    assert queries._is_realtime({"vintage_dates": "2020-01-01"})
    assert queries._is_realtime({"realtime_end": LATEST})
