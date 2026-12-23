"""This module tests pyfred.frames."""

from __future__ import annotations  # For postponed evaluation of annotations

from pyfred import frames  # For the frame helpers under test


def test_observation_rows_with_leading_digit() -> None:
    """This function checks that a series id that starts with a digit gets a leading underscore."""
    rows = frames._observation_rows(
        [{"date": "2020-01-01", "_4BIGEURORECP_20200105": "1.5", "other": "x"}],
        "4BIGEURORECP",
        3,
    )
    assert rows.to_dict("records") == [
        {
            "series_id": "4BIGEURORECP",
            "date": "2020-01-01",
            "realtime_start": "2020-01-05",
            "realtime_end": "2020-01-05",
            "value": "1.5",
        }
    ]


def test_listing_with_a_day_before_1677() -> None:
    """This function checks that an early first day changes only its own column to microseconds."""
    frame = frames._listing(
        [
            {
                "id": series_id,
                "realtime_start": "2026-12-23",
                "realtime_end": "9999-12-31",
                "observation_start": first,
                "observation_end": "2016-01-01",
            }
            for series_id, first in (("OLD", "1209-01-01"), ("GDP", "1947-01-01"))
        ],
        "series_id",
    )
    assert [d.year for d in frame["observation_start"]] == [1209, 1947]
    assert frame["observation_start"].dtype == "datetime64[us]"
    assert frame["observation_end"].dtype == "datetime64[ns]"
    assert frame["realtime_end"].isna().all()
