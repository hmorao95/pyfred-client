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
