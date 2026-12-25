"""
This module builds the frames the client returns from FRED's answers.

Typed listings, observation frames (one row per date and real-time period),
the tidy shape and the series and dates of a stored extract. No HTTP requests.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import datetime as dt  # For days outside the range of nanosecond timestamps
import re  # For hour offsets in timestamps
from typing import TYPE_CHECKING, Any  # For the type-checking guard and loose types

import pandas as pd  # For the frames built here

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.frames import tidy_frame  # For the shared tidy shape
from wrapkit.incremental import last_date  # For the last stored date of each series

from pyfred.queries import (
    _ISO_DAY,  # For telling a plain ISO day
    _REALTIME,  # For the real-time column names
    EARLIEST,  # For a day every timestamp unit holds
    LATEST,  # For the latest real-time day
    UNITS,  # For the units transformations
)

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Mapping, Sequence  # For mapping and sequence hints
    from pathlib import Path  # For annotating the CSV path


# A UTC offset given in hours only (FRED's ``2013-07-31 09:26:16-05``).
_HOUR_OFFSET = re.compile(r"[+-]\d{2}$")

# The first and last whole days a ``datetime64[ns]`` can hold.
_NS_DAYS = ("1677-09-22", "2262-04-10")

# Typed columns of the listing frames (series, releases, categories, tags).
_DAY_COLUMNS = (
    "realtime_start",
    "realtime_end",
    "observation_start",
    "observation_end",
)
_STAMP_COLUMNS = ("last_updated", "created")
_INT_COLUMNS = ("popularity", "group_popularity", "series_count", "parent_id")


# --------------------------------------------------------------------------- #
# Frames
# --------------------------------------------------------------------------- #
def _days(values: pd.Series) -> pd.Series:
    """
    This function parses FRED day strings; ``9999-12-31`` (still current) becomes NaT.

    Nanosecond timestamps begin in September 1677. A few historical series
    (``CPIUKA``, consumer prices in the United Kingdom) begin earlier; a column
    with such a day is returned in microseconds instead.

    Args:
        values (pd.Series): ``YYYY-MM-DD`` text.

    Returns:
        pd.Series: ``datetime64[ns]`` values, or ``datetime64[us]`` when a day
        does not fit in nanoseconds.
    """
    text = values.astype("string")
    text = text.mask(text.eq(LATEST))
    outside = (text.lt(_NS_DAYS[0]) | text.gt(_NS_DAYS[1])).fillna(value=False)
    outside &= text.str.fullmatch(_ISO_DAY).fillna(value=False)
    days = pd.to_datetime(
        text.mask(outside), format="%Y-%m-%d", errors="coerce"
    ).astype("datetime64[ns]")
    if not outside.any():
        return days
    # Parsed with datetime: pandas 2 turns these days into NaT.
    days = days.astype("datetime64[us]")
    days[outside] = pd.Series(
        [dt.datetime.fromisoformat(day) for day in text[outside]],
        index=text.index[outside],
        dtype="datetime64[us]",
    )
    return days


def _stamps(values: pd.Series) -> pd.Series:
    """
    This function parses FRED timestamps (``2013-07-31 09:26:16-05``) to UTC.

    Args:
        values (pd.Series): The text.

    Returns:
        pd.Series: Time-zone aware UTC timestamps.
    """
    text = values.astype("string").str.strip()
    text = text.where(~text.str.contains(_HOUR_OFFSET, na=False), text + "00")
    return pd.to_datetime(text, format="%Y-%m-%d %H:%M:%S%z", errors="coerce", utc=True)


def _numbers(values: pd.Series) -> pd.Series:
    """
    This function parses observation values; FRED's ``"."`` (missing) becomes NaN.

    Args:
        values (pd.Series): The text values.

    Returns:
        pd.Series: float64 values.
    """
    return pd.to_numeric(values.mask(values.eq(".")), errors="coerce").astype("float64")


def _listing(
    items: Sequence[Mapping[str, Any]], id_name: str | None = None
) -> pd.DataFrame:
    """
    This function builds a typed frame of series, releases, categories or tags.

    Args:
        items (Sequence[Mapping[str, Any]]): The decoded objects.
        id_name (str | None): What to call their ``id`` (``series_id``, ...);
            tags have none.

    Returns:
        pd.DataFrame: One row per object; days as timestamps (``9999-12-31``
        as NaT), ``last_updated``/``created`` as UTC timestamps, counts as
        nullable integers.
    """
    frame = pd.DataFrame(list(items))
    if id_name:
        frame = frame.rename(columns={"id": id_name})
    for col in frame.columns:
        if col in _DAY_COLUMNS:
            frame[col] = _days(frame[col])
        elif col in _STAMP_COLUMNS:
            frame[col] = _stamps(frame[col])
        elif col in _INT_COLUMNS:
            frame[col] = pd.to_numeric(frame[col], errors="coerce").astype("Int64")
    return frame


def _observation_rows(
    observations: Sequence[Mapping[str, Any]], series_id: str, output_type: int | None
) -> pd.DataFrame:
    """
    This function turns one series' observations into long rows.

    Output types 1 and 4 answer one object per observation and real-time
    period. Output types 2 and 3 answer one object per date with a key per
    vintage (``GDP_20130731``, with a leading ``_`` for an id that starts with
    a digit); each becomes a row whose real-time period is that vintage day.

    Args:
        observations (Sequence[Mapping[str, Any]]): The ``observations`` list.
        series_id (str): The series.
        output_type (int | None): The output type asked for.

    Returns:
        pd.DataFrame: Columns ``series_id``, ``date``, ``realtime_start``,
        ``realtime_end``, ``value``, as text.
    """
    rows: list[tuple[Any, Any, Any, Any]] = []
    if output_type in {2, 3}:
        vintage = re.compile(rf"^_?{re.escape(series_id)}_(\d{{8}})$", re.IGNORECASE)
        for obs in observations:
            for key, value in obs.items():
                if match := vintage.match(str(key)):
                    day = f"{match[1][:4]}-{match[1][4:6]}-{match[1][6:]}"
                    rows.append((obs.get("date"), day, day, value))
    else:
        rows = [
            (
                o.get("date"),
                o.get("realtime_start"),
                o.get("realtime_end"),
                o.get("value"),
            )
            for o in observations
        ]
    frame = pd.DataFrame(rows, columns=["date", *_REALTIME, "value"], dtype=object)
    frame.insert(0, "series_id", series_id)
    return frame


def _observation_frame(
    parts: Sequence[pd.DataFrame], *, realtime: bool
) -> pd.DataFrame:
    """
    This function stacks and types the observation rows of several series.

    Args:
        parts (Sequence[pd.DataFrame]): Rows from :func:`_observation_rows`.
        realtime (bool): Keep the real-time period columns.

    Returns:
        pd.DataFrame: ``series_id``, ``date``, (``realtime_start``,
        ``realtime_end``,) ``value``; sorted by series, date and real-time
        start.
    """
    columns = ["series_id", "date", *(_REALTIME if realtime else ()), "value"]
    frame = (
        pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=columns)
    )
    frame = frame[columns].copy()
    frame["series_id"] = frame["series_id"].astype("string")
    for col in ("date", *(_REALTIME if realtime else ())):
        frame[col] = _days(frame[col])
    frame["value"] = _numbers(frame["value"])
    order = ["series_id", "date", *(("realtime_start",) if realtime else ())]
    return frame.sort_values(order, kind="stable").reset_index(drop=True)


def _unit_label(base: str | None, units: str | None) -> str | None:
    """
    This function describes the unit of transformed values.

    Args:
        base (str | None): The series' own unit (``Billions of Dollars``).
        units (str | None): The ``units`` transformation, or ``None``.

    Returns:
        str | None: ``base`` for levels, otherwise the transformation with the
        base in brackets (``Percent Change (Billions of Dollars)``).
    """
    if units in {None, "lin"}:
        return base
    label = UNITS[str(units)]
    return f"{label} ({base})" if base else label


def _tidy(
    frame: pd.DataFrame, unit_of: Mapping[str, str | None], *, realtime: bool
) -> pd.DataFrame:
    """
    This function puts an observation frame into the shared tidy shape.

    Args:
        frame (pd.DataFrame): From :func:`_observation_frame`.
        unit_of (Mapping[str, str | None]): The unit of each series.
        realtime (bool): Whether it has the real-time columns.

    Returns:
        pd.DataFrame: ``date``, ``series_id`` (``realtime_start``,
        ``realtime_end``), ``value``, ``unit``.
    """
    dims = ["series_id", *(_REALTIME if realtime else ())]
    long = frame.sort_values([*dims, "date"], kind="stable", ignore_index=True)
    long["unit"] = long["series_id"].map(dict(unit_of))
    dates = long["date"]
    # tidy_frame casts dates to nanoseconds, which days before 1677 do not fit.
    # The rows are already in its order, so it gets one constant date and the
    # real ones are put back.
    tidy = tidy_frame(long.assign(date=pd.Timestamp(EARLIEST)), dims)
    if not tidy.empty:
        tidy["date"] = dates
    # tidy_frame makes every dimension text; the real-time days stay days.
    for col in _REALTIME if realtime else ():
        tidy[col] = pd.to_datetime(tidy[col]).astype("datetime64[ns]")
    return tidy


def _last_date(path: Path) -> pd.Timestamp | None:
    """
    This function returns the last stored date of the series that lags most in a CSV.

    Args:
        path (Path): The CSV.

    Returns:
        pd.Timestamp | None: The earliest of the series' last dates, or
        ``None`` for a missing or empty file.

    Raises:
        ValueError: If the file has no ``series_id`` and ``date`` columns.
    """
    if not path.exists() or not path.stat().st_size:
        return None
    header = pd.read_csv(path, nrows=0).columns
    if not {"series_id", "date"} <= set(header):
        msg = f"{path} has no 'series_id' and 'date' columns; is it a FRED extract?"
        raise ValueError(msg)
    return last_date(path, by=["series_id"])


def _join(parts: Sequence[pd.DataFrame], keys: Sequence[str]) -> pd.DataFrame:
    """
    This function joins observation frames of different series, sorted by the key.

    Args:
        parts (Sequence[pd.DataFrame]): Frames with the same columns; ``date``
            may differ in unit (see :func:`_days`).
        keys (Sequence[str]): The columns to sort by.

    Returns:
        pd.DataFrame: All the rows.
    """
    if any(part["date"].dtype == "datetime64[us]" for part in parts):
        # pandas would join mixed units in nanoseconds, which days before 1677
        # do not fit.
        parts = [part.astype({"date": "datetime64[us]"}) for part in parts]
    joined = pd.concat(parts, ignore_index=True)
    return joined.sort_values(list(keys), kind="stable", ignore_index=True)


def _held(path: Path) -> tuple[set[str], str]:
    """
    This function returns the series a CSV holds and its first date.

    Args:
        path (Path): A CSV with at least one observation (see :func:`_last_date`).

    Returns:
        tuple[set[str], str]: The series ids and the first ``YYYY-MM-DD`` day.
    """
    stored = pd.read_csv(
        path,
        dtype=str,
        keep_default_na=False,
        na_values=[""],
        usecols=["series_id", "date"],
    )
    # Compared as text: ISO days sort by date, and days before 1677 fit.
    first = str(stored["date"].dropna().min())[:10]
    return set(stored["series_id"].dropna()), first
