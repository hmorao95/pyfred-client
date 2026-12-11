"""
Client and helpers for the St. Louis Fed's FRED and ALFRED API.

FRED (Federal Reserve Economic Data) publishes several hundred thousand
economic time series; ALFRED, served by the same API, keeps every past vintage
of them, so a series can be read as it stood on any date since its first
release. The API lives at ``https://api.stlouisfed.org/fred/``: one GET per
endpoint (``series``, ``series/observations``, ``series/search``,
``category/series``, ``release/series``, ``tags``, ...), every request carrying
an ``api_key`` and ``file_type=json``, list answers paged by ``limit`` and
``offset``, every observation value as text (``"."`` when missing).

This module hides that behind a small, typed client. :class:`FredClient`:

  * reads series observations into a typed DataFrame
    (:meth:`~FredClient.observations`), one request per series and paged for
    you, with FRED's own transformations (``units``: changes, percent changes,
    logs), frequency aggregation and the ALFRED real-time options
    (``realtime_start``/``realtime_end``, ``vintage_dates``, ``output_type``),
  * reads every series of a release in bulk through API version 2
    (:meth:`~FredClient.release_observations`),
  * reshapes it to the tidy long shape shared with the other wrappers
    (``tidy=True``), with the unit taken from the series metadata,
  * describes series (:meth:`~FredClient.series`), searches them
    (:meth:`~FredClient.search`), lists their vintages
    (:meth:`~FredClient.vintage_dates`) and walks categories, releases and
    tags,
  * calls any other endpoint (:meth:`~FredClient.raw`), writes CSV/Excel/
    Parquet/JSON and keeps a CSV current with incremental upserts
    (:meth:`~FredClient.update_csv`).

The API key is a secret that travels in the query string: it is never logged
and never quoted in an error message.

The module also defines a small :class:`_Cli` facade that `python-fire
<https://github.com/google/python-fire>`_ turns into a command-line interface.

Data source (a free API key is required):
    https://fred.stlouisfed.org/docs/api/fred/

Example:
    >>> from pyfred import FredClient
    >>> fred = FredClient()  # reads FRED_API_KEY
    >>> fred.search("consumer price index", max_results=10)
    >>> fred.observations(["GDP", "UNRATE"], start="2020", tidy=True)
    >>> fred.observations("GDP", realtime_start="1776-07-04", realtime_end="9999-12-31")

Command line:
    pyfred-client search "industrial production" --max-results 5
    pyfred-client observations GDP,GDPC1 --start 2000 --units pc1 --out gdp.csv
    pyfred-client update-csv rates.csv DGS10,DGS2 --start 2020 --tidy
"""

from __future__ import annotations

import datetime as dt  # Validates ISO dates, including FRED's 9999-12-31.
import json  # Renders raw answers in the CLI.
import os  # Reads the API key from the environment.
import re  # Splits series ids, recognises vintage keys and dates.
from collections.abc import Iterable  # Tells one value from several.
from email.utils import parsedate_to_datetime  # Reads the HTTP Date header.
from importlib import metadata  # The installed version, for the User-Agent.
from pathlib import Path  # Cross-platform paths for the outputs.
from typing import TYPE_CHECKING, Any, Literal, overload

import pandas as pd  # The tabular data type returned throughout.
import requests  # HTTP client for the FRED API.

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.cli import as_text, resolve_out, run, set_parse_fns
from wrapkit.frames import as_polars as _to_polars
from wrapkit.frames import period_end, period_start, tidy_frame
from wrapkit.http import (
    RateLimit,
    RateLimitError,
    RetryPolicy,
    Throttle,
    get_with_retries,
    user_agent,
)
from wrapkit.incremental import read_existing, select_new, upsert
from wrapkit.io import write_frame
from wrapkit.log import RedactFilter, configure_logging, loggable, package_logger

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Mapping, Sequence

    import polars as pl
    from wrapkit.io import FrameFormat

# Only the public surface is exported; helpers and the CLI facade stay private.
__all__ = [
    "AGGREGATIONS",
    "BASE_URL",
    "DEFAULT_RATE",
    "EARLIEST",
    "FREQUENCIES",
    "KEY_ENV",
    "LATEST",
    "OUTPUT_TYPES",
    "RATE_LIMIT",
    "UNITS",
    "V2_URL",
    "FredClient",
    "RateLimitError",
    "main",
]

# Package name.
_PACKAGE = "pyfred"

# Distribution name, for the polars install hint.
_DIST = "pyfred-client"

#: Root of the FRED API.
BASE_URL = "https://api.stlouisfed.org/fred"

#: Root of FRED API version 2 (whole releases in bulk; the key travels in an
#: ``Authorization: Bearer`` header instead of the query string).
V2_URL = f"{BASE_URL}/v2"

#: Environment variable read for the API key.
KEY_ENV = "FRED_API_KEY"

#: The earliest real-time date FRED knows (``realtime_start`` for all vintages).
EARLIEST = "1776-07-04"

#: The latest real-time date: a ``realtime_end`` of this means "still current".
LATEST = "9999-12-31"

#: FRED's ``units`` transformations: code to description.
UNITS: dict[str, str] = {
    "lin": "Levels (No transformation)",
    "chg": "Change",
    "ch1": "Change from Year Ago",
    "pch": "Percent Change",
    "pc1": "Percent Change from Year Ago",
    "pca": "Compounded Annual Rate of Change",
    "cch": "Continuously Compounded Rate of Change",
    "cca": "Continuously Compounded Annual Rate of Change",
    "log": "Natural Log",
}

#: FRED's ``frequency`` codes, for aggregating to a lower frequency.
FREQUENCIES: dict[str, str] = {
    "d": "Daily",
    "w": "Weekly",
    "bw": "Biweekly",
    "m": "Monthly",
    "q": "Quarterly",
    "sa": "Semiannual",
    "a": "Annual",
    "wef": "Weekly, Ending Friday",
    "weth": "Weekly, Ending Thursday",
    "wew": "Weekly, Ending Wednesday",
    "wetu": "Weekly, Ending Tuesday",
    "wem": "Weekly, Ending Monday",
    "wesu": "Weekly, Ending Sunday",
    "wesa": "Weekly, Ending Saturday",
    "bwew": "Biweekly, Ending Wednesday",
    "bwem": "Biweekly, Ending Monday",
}

#: FRED's ``aggregation_method`` codes (used with ``frequency``).
AGGREGATIONS: dict[str, str] = {
    "avg": "Average",
    "sum": "Sum",
    "eop": "End of Period",
}

#: FRED's ``output_type`` codes for observations.
OUTPUT_TYPES: dict[int, str] = {
    1: "Observations by real-time period",
    2: "Observations by vintage date, all observations",
    3: "Observations by vintage date, new and revised observations only",
    4: "Observations, initial release only",
}


def _version() -> str:
    """
    Return the installed version of this distribution.

    Returns:
        str: The version, or ``"0"`` when the package is not installed.
    """
    try:
        return metadata.version(_DIST)
    except metadata.PackageNotFoundError:  # pragma: no cover - not installed
        return "0"


# Browser-like User-Agent naming this project and its version.
_USER_AGENT = user_agent(
    "pyfred-client", _version(), "https://github.com/hmorao95/pyfred-client"
)

# The query parameter that carries the key.
_KEY_PARAM = "api_key"

#: FRED's request limit, the ceiling no client may exceed: 120 requests a
#: minute per key for API version 1 (``errors.html``) and 2 a second for
#: version 2 (``v2/errors.html``), so one request every 0.5 seconds.
RATE_LIMIT = RateLimit(
    per_minute=120,
    source=(
        "https://fred.stlouisfed.org/docs/api/fred/errors.html (120 requests "
        "a minute) and https://fred.stlouisfed.org/docs/api/fred/v2/errors.html "
        "(2 requests a second), read 2026-12-11"
    ),
)

#: The default rate, in requests a second: one request every 2 seconds, the
#: ``Crawl-delay: 2`` of https://api.stlouisfed.org/robots.txt (read
#: 2026-12-05). Pass a faster ``requests_per_second``, up to
#: :data:`RATE_LIMIT` (2 a second), to opt into the API's own limit.
DEFAULT_RATE = 0.5

# Throttle key: every client in the process shares one budget for this host.
_RATE_KEY = "api.stlouisfed.org"

# FRED counts its limit per minute and sends no Retry-After, so a 429 is only
# retried once a whole minute has passed.
_RATE_WINDOW = 60.0


class _FredRetryPolicy(RetryPolicy):
    """A :class:`RetryPolicy` that waits out FRED's one-minute window on a 429."""

    def wait(
        self, attempt: int, status: int | None = None, retry_after: str | None = None
    ) -> float:
        """
        Return how long to wait after failed attempt ``attempt``.

        A 429 waits at least :data:`_RATE_WINDOW` seconds, so the retry falls
        in a fresh window; other failures back off as usual.

        Args:
            attempt (int): The attempt that just failed, starting at 1.
            status (int | None): Its HTTP status, or ``None`` for a transport
                error.
            retry_after (str | None): Its ``Retry-After`` header, if any.

        Returns:
            float: Seconds to wait.
        """
        wait = super().wait(attempt, status, retry_after)
        if status == 429:  # ruff: ignore[magic-value-comparison] - HTTP Too Many Requests
            return max(wait, _RATE_WINDOW)
        return wait


# Page sizes: the documented maximum ``limit`` of each kind of list.
_OBSERVATION_PAGE = 100_000
_VINTAGE_PAGE = 10_000
_LIST_PAGE = 1_000

# Vintage dates per JSON request (the documented cap for output types 1-4).
_MAX_VINTAGES = 2_000

# Observations per page of v2 ``release/observations`` (its documented maximum).
_V2_PAGE = 500_000

# Times a v2 read of a release starts over when one of its series is updated
# while it is read (FRED's advice: reprocess the whole release).
_V2_RESTARTS = 2

# A plain ISO day; FRED's 9999-12-31 is one, though pandas cannot hold it.
_ISO_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# A UTC offset given in hours only (FRED's ``2013-07-31 09:26:16-05``).
_HOUR_OFFSET = re.compile(r"[+-]\d{2}$")

# Columns of the observation frames.
_REALTIME = ("realtime_start", "realtime_end")

# Typed columns of the listing frames (series, releases, categories, tags).
_DAY_COLUMNS = (
    "realtime_start",
    "realtime_end",
    "observation_start",
    "observation_end",
)
_STAMP_COLUMNS = ("last_updated", "created")
_INT_COLUMNS = ("popularity", "group_popularity", "series_count", "parent_id")

# Columns left out when a series listing is printed.
_LONG_TEXT = ("notes",)

# The package logger. As a library it only emits records; the NullHandler keeps
# them silent until an application (or the CLI) attaches a handler.
_log = package_logger(_PACKAGE)

# Masks ``api_key=<value>`` and every registered key in any log record, on the
# package logger and on the HTTP loggers (urllib3 logs full URLs at DEBUG).
_REDACT = RedactFilter([_KEY_PARAM]).install(_PACKAGE)

# Marks the handlers the CLI installs, so reconfiguring replaces them.
_CLI_HANDLER_FLAG = "_pyfred_cli_handler"


# --------------------------------------------------------------------------- #
# Arguments
# --------------------------------------------------------------------------- #
# FRED's semicolon-delimited list parameters; the others (``vintage_dates``)
# are comma-separated.
_SEMICOLON_LISTS = frozenset({"tag_names", "exclude_tag_names"})


def _texts(values: object, seps: str = r"[,;\s]+") -> list[str]:
    """
    Normalise a multi-value argument to a list of trimmed strings.

    A string is split on ``seps``: by default commas, semicolons and blanks
    (FRED ids and dates contain none).

    Args:
        values (object): A string, a scalar or an iterable of them.
        seps (str): The separator pattern for a string.

    Returns:
        list[str]: The non-empty values.
    """
    if isinstance(values, str):
        items: Iterable[object] = re.split(seps, values)
    elif isinstance(values, Iterable):
        items = values
    else:
        items = [values]
    return [str(v).strip() for v in items if str(v).strip()]


def _ids(values: object) -> list[str]:
    """
    Normalise series ids (``"gdp, unrate"``) to an upper-case list.

    Args:
        values (object): One id, a comma-separated string or several ids.

    Returns:
        list[str]: The ids, in order, without duplicates.

    Raises:
        ValueError: If no id is given.
    """
    ids = list(dict.fromkeys(v.upper() for v in _texts(values)))
    if not ids:
        msg = "No series id given."
        raise ValueError(msg)
    return ids


def _day(value: str | dt.date | None, *, end: bool = False) -> str | None:
    """
    Turn a date argument into the ``YYYY-MM-DD`` text FRED expects.

    An ISO day is passed through (``9999-12-31`` included). A coarser period
    label (``2024``, ``2024-Q2``, ``2024-06``) means its first day, or with
    ``end`` its last day, so an end bound covers its whole period.

    Args:
        value (str | dt.date | None): A day, a period label or ``None``.
        end (bool): Read a period label as an end bound.

    Returns:
        str | None: The day, or ``None`` when not given.

    Raises:
        ValueError: If the value cannot be parsed.
    """
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    text = str(value).strip()
    if _ISO_DAY.match(text):
        try:
            return dt.date.fromisoformat(text).isoformat()
        except ValueError as exc:
            msg = f"Cannot parse date {value!r}."
            raise ValueError(msg) from exc
    first = period_start(text)
    if not end:
        return first.date().isoformat()
    upper = period_end(text)
    if upper != first:  # a year, quarter or month: the day before the next one
        upper -= pd.Timedelta(days=1)
    return upper.date().isoformat()


def _span(
    start: str | dt.date | None, end: str | dt.date | None, what: str
) -> tuple[str | None, str | None]:
    """
    Parse an inclusive pair of date bounds.

    Args:
        start (str | dt.date | None): The first day or period.
        end (str | dt.date | None): The last day or period.
        what (str): What the bounds are, for the error message.

    Returns:
        tuple[str | None, str | None]: The two days.

    Raises:
        ValueError: If ``start`` is after ``end``.
    """
    lower, upper = _day(start), _day(end, end=True)
    if lower is not None and upper is not None and lower > upper:
        msg = f"{what} start ({start}) is after its end ({end})."
        raise ValueError(msg)
    return lower, upper


def _choice(name: str, value: str | None, allowed: Mapping[str, str]) -> str | None:
    """
    Check a coded option against FRED's documented values.

    Args:
        name (str): The option.
        value (str | None): The value given, or ``None``.
        allowed (Mapping[str, str]): The documented codes.

    Returns:
        str | None: The code in lower case, or ``None``.

    Raises:
        ValueError: If the code is not documented.
    """
    if value is None:
        return None
    code = str(value).strip().lower()
    if code not in allowed:
        msg = f"Unknown {name} {value!r}: use one of {', '.join(allowed)}."
        raise ValueError(msg)
    return code


def _output_type(value: int | str | None) -> int | None:
    """
    Check an ``output_type`` (1 to 4).

    Args:
        value (int | str | None): The value given, or ``None``.

    Returns:
        int | None: The type, or ``None``.

    Raises:
        ValueError: If it is not 1, 2, 3 or 4.
    """
    if value is None:
        return None
    try:
        code = int(value)
    except (TypeError, ValueError):
        code = 0
    if code not in OUTPUT_TYPES:
        msg = f"Unknown output_type {value!r}: use 1, 2, 3 or 4."
        raise ValueError(msg)
    return code


def _release_id(value: object) -> int:
    """
    Check a release id (a positive integer).

    Args:
        value (object): The id given.

    Returns:
        int: The id.

    Raises:
        ValueError: If it is not a positive integer.
    """
    try:
        rid = int(str(value).strip())
    except ValueError:
        rid = 0
    if rid <= 0 or isinstance(value, bool):
        msg = f"release_id must be a positive integer, got {value!r}."
        raise ValueError(msg)
    return rid


def _vintages(values: object) -> list[str]:
    """
    Normalise ``vintage_dates`` to a sorted list of ISO days.

    Args:
        values (object): Comma-separated text, or dates.

    Returns:
        list[str]: The days, sorted and without duplicates.

    Raises:
        ValueError: If no date is given.
    """
    if isinstance(values, str):
        items: list[object] = list(_texts(values))
    elif isinstance(values, Iterable):
        items = list(values)
    else:
        items = [values]
    days = sorted(
        {d for v in items if (d := _day(v if isinstance(v, dt.date) else str(v)))}
    )
    if not days:
        msg = "vintage_dates is empty."
        raise ValueError(msg)
    return days


def _tag_list(values: object) -> str | None:
    """
    Join tag names the way FRED wants them (``usa;m2``).

    Tag names may contain blanks (``interest rate``), so a string is split on
    ``;`` and ``,`` only.

    Args:
        values (object): Tags separated by ``;`` or ``,``, or a list of tags,
            or ``None``.

    Returns:
        str | None: The semicolon-delimited tags, or ``None``.
    """
    if values is None:
        return None
    return ";".join(_texts(values, r"[,;]+")) or None


def _raw_value(name: str, value: object) -> str:
    """
    Render one :meth:`FredClient.raw` parameter as query text.

    Args:
        name (str): The parameter name.
        value (object): Its value; a list or tuple is joined.

    Returns:
        str: The text sent to the API.
    """
    if isinstance(value, (list, tuple)):
        sep = ";" if name in _SEMICOLON_LISTS else ","
        return sep.join(str(v).strip() for v in value)
    return str(value)


def _observation_queries(
    start: str | dt.date | None,
    end: str | dt.date | None,
    units: str | None,
    frequency: str | None,
    aggregation_method: str | None,
    realtime_start: str | dt.date | None,
    realtime_end: str | dt.date | None,
    vintage_dates: object,
    output_type: int | str | None,
) -> list[list[tuple[str, str]]]:
    """
    Check the observation options and build their query parameters.

    Args:
        start (str | dt.date | None): First observation date or period.
        end (str | dt.date | None): Last observation date or period.
        units (str | None): A code of :data:`UNITS`.
        frequency (str | None): A code of :data:`FREQUENCIES`.
        aggregation_method (str | None): A code of :data:`AGGREGATIONS`.
        realtime_start (str | dt.date | None): First real-time day.
        realtime_end (str | dt.date | None): Last real-time day.
        vintage_dates (object): Vintage days, or ``None``.
        output_type (int | str | None): A key of :data:`OUTPUT_TYPES`.

    Returns:
        list[list[tuple[str, str]]]: The parameters of each request a series
        needs (one, or one per 2,000 vintage dates), without ``series_id``.

    Raises:
        ValueError: If an option is unknown or the options contradict each
            other.
    """
    obs_start, obs_end = _span(start, end, "Observation")
    rt_start, rt_end = _span(realtime_start, realtime_end, "Real-time")
    options = {
        "observation_start": obs_start,
        "observation_end": obs_end,
        "units": _choice("units", units, UNITS),
        "frequency": _choice("frequency", frequency, FREQUENCIES),
        "aggregation_method": _choice(
            "aggregation_method", aggregation_method, AGGREGATIONS
        ),
        "output_type": _output_type(output_type),
        "realtime_start": rt_start,
        "realtime_end": rt_end,
    }
    if options["aggregation_method"] is not None and options["frequency"] is None:
        msg = "aggregation_method needs a frequency."
        raise ValueError(msg)
    base = [(k, str(v)) for k, v in options.items() if v is not None]
    if vintage_dates is None:
        return [base]
    if rt_start is not None or rt_end is not None:
        msg = "Pass either vintage_dates or a real-time period, not both."
        raise ValueError(msg)
    days = _vintages(vintage_dates)
    return [
        [*base, ("vintage_dates", ",".join(days[i : i + _MAX_VINTAGES]))]
        for i in range(0, len(days), _MAX_VINTAGES)
    ]


def _realtime_params(start: str | None, end: str | None) -> list[tuple[str, str]]:
    """
    Return the real-time period parameters that are set.

    Args:
        start (str | None): ``realtime_start``.
        end (str | None): ``realtime_end``.

    Returns:
        list[tuple[str, str]]: Zero, one or two parameters.
    """
    period = {"realtime_start": start, "realtime_end": end}
    return [(k, v) for k, v in period.items() if v is not None]


def _is_realtime(options: Mapping[str, Any]) -> bool:
    """
    Tell whether observation options ask for real-time (ALFRED) data.

    Args:
        options (Mapping[str, Any]): :meth:`FredClient.observations` arguments.

    Returns:
        bool: True when a real-time period, vintage dates or an output type
        other than 1 is given.
    """
    if any(options.get(k) is not None for k in (*_REALTIME, "vintage_dates")):
        return True
    return _output_type(options.get("output_type")) in {2, 3, 4}


# --------------------------------------------------------------------------- #
# Frames
# --------------------------------------------------------------------------- #
def _days(values: pd.Series) -> pd.Series:
    """
    Parse FRED day strings; ``9999-12-31`` (still current) becomes NaT.

    Args:
        values (pd.Series): ``YYYY-MM-DD`` text.

    Returns:
        pd.Series: ``datetime64[ns]`` values.
    """
    text = values.astype("string")
    return pd.to_datetime(
        text.mask(text.eq(LATEST)), format="%Y-%m-%d", errors="coerce"
    ).astype("datetime64[ns]")


def _stamps(values: pd.Series) -> pd.Series:
    """
    Parse FRED timestamps (``2013-07-31 09:26:16-05``) to UTC.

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
    Parse observation values; FRED's ``"."`` (missing) becomes NaN.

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
    Build a typed frame of series, releases, categories or tags.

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
    Turn one series' observations into long rows.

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
    Stack and type the observation rows of several series.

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
    Describe the unit of transformed values.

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
    Put an observation frame into the shared tidy shape.

    Args:
        frame (pd.DataFrame): From :func:`_observation_frame`.
        unit_of (Mapping[str, str | None]): The unit of each series.
        realtime (bool): Whether it has the real-time columns.

    Returns:
        pd.DataFrame: ``date``, ``series_id`` (``realtime_start``,
        ``realtime_end``), ``value``, ``unit``.
    """
    dims = ["series_id", *(_REALTIME if realtime else ())]
    long = frame.copy()
    long["unit"] = long["series_id"].map(dict(unit_of))
    tidy = tidy_frame(long, dims)
    # tidy_frame makes every dimension text; the real-time days stay days.
    for col in _REALTIME if realtime else ():
        tidy[col] = pd.to_datetime(tidy[col]).astype("datetime64[ns]")
    return tidy


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class FredClient:  # ruff: ignore[too-many-public-methods] - one method per FRED endpoint
    """
    Client for the FRED and ALFRED API of the Federal Reserve Bank of St. Louis.

    One instance describes, searches and browses series and reads their
    observations (current or as of past vintages) into typed DataFrames,
    paging for you. Network access, retries, the throttle and the API key
    are handled internally; every call goes to the API.

    Args:
        api_key (str | None): FRED API key (free, from
            https://fredaccount.stlouisfed.org/apikeys). Defaults to the
            ``FRED_API_KEY`` environment variable. It is sent as a query
            parameter, never logged and never quoted in an error.
        timeout (float): Per-request timeout in seconds.
        requests_per_second (float | None): Rate of network requests.
            ``None`` (the default) or ``0`` means :data:`DEFAULT_RATE`, one
            request every 2 seconds (the API host's ``Crawl-delay``). Up to
            2 (FRED's documented 120 a minute, :data:`RATE_LIMIT`) is
            allowed; a faster rate raises ``RateLimitError``. The throttle
            cannot be turned off.
        max_retries (int): Retries after a 429/5xx answer or a dropped
            connection, with exponential back-off; a 429 waits a full minute.
        session (requests.Session | None): Optional pre-configured session.
    """

    def __init__(
        self,
        api_key: str | None = None,
        timeout: float = 60.0,
        requests_per_second: float | None = None,
        max_retries: int = 4,
        session: requests.Session | None = None,
    ) -> None:
        """
        Initialise the client; performs no network access.

        Args:
            api_key (str | None): FRED API key; the ``FRED_API_KEY``
                environment variable when ``None``.
            timeout (float): Per-request timeout in seconds.
            requests_per_second (float | None): Network-request rate, at most
                :data:`RATE_LIMIT` (2 a second); ``None`` or ``0`` for
                :data:`DEFAULT_RATE` (0.5 a second).
            max_retries (int): Retries for 429/5xx answers and transport errors.
            session (requests.Session | None): Optional pre-built HTTP session.

        Raises:
            ValueError: If no API key is given or set in ``FRED_API_KEY``
                (and ``RateLimitError``, a ``ValueError``, if
                ``requests_per_second`` is faster than :data:`RATE_LIMIT`).
        """
        key = (api_key if api_key is not None else os.environ.get(KEY_ENV, "")).strip()
        if not key:
            msg = (
                f"No FRED API key: pass FredClient(api_key=...) or set the {KEY_ENV} "
                "environment variable. Keys are free: "
                "https://fredaccount.stlouisfed.org/apikeys"
            )
            raise ValueError(msg)
        self._api_key = key
        # Belt and braces: log lines are built without the key, but should one
        # ever quote it (urllib3 logs full URLs), it is masked.
        _REDACT.register(key)
        self.timeout = timeout
        self._policy = _FredRetryPolicy(max_retries=max_retries)
        if session is None:
            session = requests.Session()
            session.headers["User-Agent"] = _USER_AGENT
        self.session = session
        # Shared by every client in the process: one budget per host. None or
        # 0 means the polite default, never "no throttle" nor the ceiling.
        self._throttle = Throttle(
            requests_per_second or DEFAULT_RATE, _log, limit=RATE_LIMIT, key=_RATE_KEY
        )
        # Per-process memo of series metadata, for the tidy units.
        self._meta: dict[str, dict[str, Any]] = {}

    def __repr__(self) -> str:
        """
        Describe the client without revealing the API key.

        Returns:
            str: ``FredClient(api_key=set)``.
        """
        return "FredClient(api_key=set)"

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    def _request(
        self, endpoint: str, params: Sequence[tuple[str, str]] = ()
    ) -> dict[str, Any]:
        """
        Perform one GET below :data:`BASE_URL` and return the decoded JSON.

        Calls the API (retrying 429/5xx answers and dropped connections) and
        turns an error answer into a short message. The key is added only to
        the request itself: the log lines and any error message are built
        without it.

        Args:
            endpoint (str): Path below the base URL, e.g. ``"series/observations"``.
            params (Sequence[tuple[str, str]]): Query parameters, without the
                key and ``file_type``.

        Returns:
            dict[str, Any]: The decoded JSON object.

        An error answer, or one that is not a JSON object, raises
        ``RuntimeError``; a transport failure (refused connection, timeout)
        re-raises the ``requests`` error with the key masked in its message
        and without the original chained to it (see :meth:`_get`).
        """
        query = [*params, ("file_type", "json")]
        _log.debug("GET %s %s", endpoint, loggable(query, (_KEY_PARAM,)))
        resp = self._get(
            f"{BASE_URL}/{endpoint}",
            endpoint,
            params=[*query, (_KEY_PARAM, self._api_key)],
        )
        return _payload(resp, endpoint)

    def _request_v2(
        self, endpoint: str, params: Sequence[tuple[str, str]] = ()
    ) -> tuple[dict[str, Any], pd.Timestamp | None]:
        """
        Perform one GET below :data:`V2_URL` and return the decoded JSON.

        API version 2 takes the key in an ``Authorization: Bearer`` header
        (never in the URL) and answers errors as ``{"code", "message"}``.

        Args:
            endpoint (str): Path below the v2 root, e.g.
                ``"release/observations"``.
            params (Sequence[tuple[str, str]]): Query parameters.

        Returns:
            tuple[dict[str, Any], pd.Timestamp | None]: The decoded JSON
            object, and the server's time of the answer (its ``Date``
            header, UTC) or ``None`` when it sent none.

        An error answer, or one that is not a JSON object, raises
        ``RuntimeError``, as in :meth:`_request`.
        """
        label = f"v2/{endpoint}"
        _log.debug("GET %s %s", label, list(params))
        resp = self._get(
            f"{V2_URL}/{endpoint}",
            label,
            params=[*params, ("format", "json")],
            headers={"Authorization": f"Bearer {self._api_key}"},
        )
        return _payload(resp, label), _served_at(resp)

    def _get(self, url: str, label: str, **kwargs: Any) -> requests.Response:
        """
        GET ``url`` through the throttle and retries; fail on an error status.

        Args:
            url (str): The full URL, without the key.
            label (str): Secret-free name of the request, for logs and errors.
            **kwargs (Any): Passed to the session (``params``, ``headers``).

        Returns:
            requests.Response: A successful answer.

        A transport failure (refused connection, timeout) re-raises the
        ``requests`` error with the key masked in its message and without the
        original chained to it.

        Raises:
            RuntimeError: If the API answers with an HTTP error status.
        """
        try:
            resp = get_with_retries(
                self.session,
                url,
                policy=self._policy,
                throttle=self._throttle,
                logger=_log,
                label=label,
                timeout=self.timeout,
                **kwargs,
            )
        except requests.RequestException as exc:
            # The message of a transport error quotes the URL, key included.
            # ``from None`` keeps the original (and its text) out of tracebacks.
            error = _redacted(exc)
            raise error from None
        if resp.status_code >= 400:  # ruff: ignore[magic-value-comparison] - HTTP error statuses
            msg = f"FRED API error (HTTP {resp.status_code}) for {label}: {_error_text(resp)}"
            raise RuntimeError(_REDACT.redact(msg))
        return resp

    def _paged(
        self,
        endpoint: str,
        params: Sequence[tuple[str, str]],
        field: str,
        page_size: int,
        max_rows: int | None = None,
    ) -> list[Any]:
        """
        Read every item of a list endpoint, one page of ``page_size`` at a time.

        Args:
            endpoint (str): The endpoint.
            params (Sequence[tuple[str, str]]): Its parameters, without
                ``limit`` and ``offset``.
            field (str): The answer's list field (``seriess``, ``observations``).
            page_size (int): The endpoint's maximum ``limit``.
            max_rows (int | None): Stop after this many items.

        Returns:
            list[Any]: The items.

        Raises:
            RuntimeError: If an answer's list field is not a list.
        """
        items: list[Any] = []
        while max_rows is None or len(items) < max_rows:
            limit = (
                page_size if max_rows is None else min(page_size, max_rows - len(items))
            )
            payload = self._request(
                endpoint, [*params, ("limit", str(limit)), ("offset", str(len(items)))]
            )
            page = payload.get(field, [])
            if not isinstance(page, list):
                msg = f"Unexpected answer for {endpoint}: {field} is not a list."
                raise RuntimeError(msg)  # ruff: ignore[type-check-without-type-error] - a bad payload, not a bad argument
            items.extend(page)
            count = payload.get("count")
            _log.debug(
                "%s: page of %d %s (%d so far, of %s)",
                endpoint,
                len(page),
                field,
                len(items),
                count,
            )
            if len(page) < limit or (isinstance(count, int) and len(items) >= count):
                break
        return items

    def raw(
        self, endpoint: str, **params: str | int | Sequence[str | int]
    ) -> dict[str, Any]:
        """
        Call any FRED endpoint and return its decoded JSON answer.

        The escape hatch for endpoints without a method here (``sources``,
        ``release/dates``, ``series/categories``, ``related_tags``, ...). The
        client adds the key and ``file_type=json``; nothing is paged. A list
        or tuple value is joined the way FRED documents its list parameters:
        with ``;`` for ``tag_names`` and ``exclude_tag_names``, with ``,``
        otherwise (``vintage_dates``).

        Args:
            endpoint (str): The endpoint below ``/fred/``, such as
                ``"release/dates"`` (a leading ``/`` or ``fred/`` is ignored).
            **params (str | int | Sequence[str | int]): Its query parameters.

        Returns:
            dict[str, Any]: The answer.

        Raises:
            ValueError: If ``api_key`` or ``file_type`` is passed.

        Example:
            >>> fred.raw("release/dates", release_id=53, limit=5)
        """
        if {_KEY_PARAM, "file_type"} & set(params):
            msg = "raw() sets api_key and file_type itself."
            raise ValueError(msg)
        path = endpoint.strip().strip("/").removeprefix("fred/")
        return self._request(path, [(k, _raw_value(k, v)) for k, v in params.items()])

    # ------------------------------------------------------------------ #
    # Series metadata and browsing
    # ------------------------------------------------------------------ #
    def series(
        self,
        series_ids: str | Iterable[str],
        realtime_start: str | dt.date | None = None,
        realtime_end: str | dt.date | None = None,
    ) -> pd.DataFrame:
        """
        Describe one or more series (one request per series).

        Args:
            series_ids (str | Iterable[str]): Series ids, such as ``"GDP"`` or
                ``"GDP,UNRATE"``.
            realtime_start (str | dt.date | None): Describe the series as of
                this real-time period (ALFRED); today when ``None``.
            realtime_end (str | dt.date | None): End of that period.

        Returns:
            pd.DataFrame: One row per series (and real-time period):
            ``series_id``, ``title``, ``frequency``, ``units``,
            ``seasonal_adjustment`` (each with a ``_short`` twin),
            ``observation_start``, ``observation_end``, ``last_updated``
            (UTC), ``popularity``, ``notes``, ``realtime_start``,
            ``realtime_end``.
        """
        start, end = _span(realtime_start, realtime_end, "Real-time")
        items: list[dict[str, Any]] = []
        for series_id in _ids(series_ids):
            params = [("series_id", series_id)]
            params += _realtime_params(start, end)
            found = self._request("series", params).get("seriess") or []
            items.extend(found)
            if start is None and end is None and found:
                self._meta[series_id] = found[-1]
        return _listing(items, "series_id")

    def search(
        self,
        text: str,
        *,
        search_type: Literal["full_text", "series_id"] = "full_text",
        tags: str | Iterable[str] | None = None,
        exclude_tags: str | Iterable[str] | None = None,
        filter_variable: Literal["frequency", "units", "seasonal_adjustment"]
        | None = None,
        filter_value: str | None = None,
        order_by: str | None = None,
        sort_order: Literal["asc", "desc"] | None = None,
        max_results: int | None = 1000,
    ) -> pd.DataFrame:
        """
        Search series by words in their title and notes, or by id.

        Args:
            text (str): The words (``"real gdp"``); with
                ``search_type="series_id"`` an id pattern (``"GDP*"``).
            search_type (str): ``full_text`` or ``series_id``.
            tags (str | Iterable[str] | None): Keep series with all these tags
                (``"usa;quarterly"``).
            exclude_tags (str | Iterable[str] | None): Drop series with any of
                these tags (needs ``tags``).
            filter_variable (str | None): ``frequency``, ``units`` or
                ``seasonal_adjustment``.
            filter_value (str | None): The value it must have (``"Monthly"``).
            order_by (str | None): ``search_rank`` (default), ``popularity``,
                ``title``, ``last_updated``, ``observation_start``, ...
            sort_order (str | None): ``asc`` or ``desc``.
            max_results (int | None): Stop after this many series (1,000 by
                default); ``None`` for every match.

        Returns:
            pd.DataFrame: One row per series, as in :meth:`series` plus
            ``group_popularity``.
        """
        params = [("search_text", text), ("search_type", search_type)]
        params += self._series_filters(
            tags, exclude_tags, filter_variable, filter_value, order_by, sort_order
        )
        items = self._paged("series/search", params, "seriess", _LIST_PAGE, max_results)
        _log.info("Search %r: %d series", text, len(items))
        return _listing(items, "series_id")

    @staticmethod
    def _series_filters(
        tags: str | Iterable[str] | None,
        exclude_tags: str | Iterable[str] | None,
        filter_variable: str | None,
        filter_value: str | None,
        order_by: str | None,
        sort_order: str | None,
    ) -> list[tuple[str, str]]:
        """
        Build the filter and order parameters shared by the series lists.

        Args:
            tags (str | Iterable[str] | None): Required tags.
            exclude_tags (str | Iterable[str] | None): Excluded tags.
            filter_variable (str | None): The attribute to filter on.
            filter_value (str | None): Its value.
            order_by (str | None): Sort attribute.
            sort_order (str | None): ``asc`` or ``desc``.

        Returns:
            list[tuple[str, str]]: The parameters that are set.

        Raises:
            ValueError: If only one of ``filter_variable`` and
                ``filter_value`` is given.
        """
        if (filter_variable is None) != (filter_value is None):
            msg = "Pass filter_variable and filter_value together."
            raise ValueError(msg)
        options = {
            "tag_names": _tag_list(tags),
            "exclude_tag_names": _tag_list(exclude_tags),
            "filter_variable": filter_variable,
            "filter_value": filter_value,
            "order_by": order_by,
            "sort_order": sort_order,
        }
        return [(k, str(v)) for k, v in options.items() if v is not None]

    def vintage_dates(
        self,
        series_id: str,
        realtime_start: str | dt.date | None = None,
        realtime_end: str | dt.date | None = None,
    ) -> pd.DataFrame:
        """
        List the dates on which a series was released or revised (ALFRED).

        Pass any of them back as ``vintage_dates`` to
        :meth:`observations` to read the series as it stood that day.

        Args:
            series_id (str): The series.
            realtime_start (str | dt.date | None): First vintage to list (all
                of them by default).
            realtime_end (str | dt.date | None): Last vintage to list.

        Returns:
            pd.DataFrame: Columns ``series_id`` and ``vintage_date``, oldest
            first.
        """
        sid = _ids(series_id)[0]
        start, end = _span(realtime_start, realtime_end, "Real-time")
        params = [("series_id", sid)]
        params += _realtime_params(start, end)
        days = self._paged(
            "series/vintagedates", params, "vintage_dates", _VINTAGE_PAGE
        )
        return pd.DataFrame(
            {
                "series_id": pd.Series([sid] * len(days), dtype="string"),
                "vintage_date": _days(pd.Series(days, dtype="string")),
            }
        )

    def category(self, category_id: int = 0) -> pd.DataFrame:
        """
        Describe a category (``0`` is the root).

        Args:
            category_id (int): The category.

        Returns:
            pd.DataFrame: One row: ``category_id``, ``name``, ``parent_id``.
        """
        found = self._request("category", [("category_id", str(category_id))])
        return _listing(found.get("categories") or [], "category_id")

    def categories(self, parent_id: int = 0) -> pd.DataFrame:
        """
        List the child categories of a category (the top level by default).

        Args:
            parent_id (int): The parent category; ``0`` is the root.

        Returns:
            pd.DataFrame: ``category_id``, ``name``, ``parent_id``.
        """
        found = self._request("category/children", [("category_id", str(parent_id))])
        return _listing(found.get("categories") or [], "category_id")

    def category_series(
        self,
        category_id: int,
        *,
        tags: str | Iterable[str] | None = None,
        exclude_tags: str | Iterable[str] | None = None,
        filter_variable: Literal["frequency", "units", "seasonal_adjustment"]
        | None = None,
        filter_value: str | None = None,
        order_by: str | None = None,
        sort_order: Literal["asc", "desc"] | None = None,
        max_results: int | None = None,
    ) -> pd.DataFrame:
        """
        List the series in a category.

        Args:
            category_id (int): The category.
            tags (str | Iterable[str] | None): Keep series with all these tags.
            exclude_tags (str | Iterable[str] | None): Drop series with any of
                these tags (needs ``tags``).
            filter_variable (str | None): ``frequency``, ``units`` or
                ``seasonal_adjustment``.
            filter_value (str | None): The value it must have.
            order_by (str | None): Sort attribute (``series_id`` by default).
            sort_order (str | None): ``asc`` or ``desc``.
            max_results (int | None): Stop after this many series.

        Returns:
            pd.DataFrame: One row per series, as in :meth:`series`.
        """
        params = [("category_id", str(category_id))]
        params += self._series_filters(
            tags, exclude_tags, filter_variable, filter_value, order_by, sort_order
        )
        items = self._paged(
            "category/series", params, "seriess", _LIST_PAGE, max_results
        )
        return _listing(items, "series_id")

    def releases(self, max_results: int | None = None) -> pd.DataFrame:
        """
        List every release of economic data (GDP, the employment situation, ...).

        Args:
            max_results (int | None): Stop after this many releases.

        Returns:
            pd.DataFrame: ``release_id``, ``name``, ``press_release``,
            ``link``, ``notes`` (when given), ``realtime_start``,
            ``realtime_end``.
        """
        items = self._paged("releases", [], "releases", _LIST_PAGE, max_results)
        return _listing(items, "release_id")

    def release(self, release_id: int) -> pd.DataFrame:
        """
        Describe one release.

        Args:
            release_id (int): The release (``53`` is Gross Domestic Product).

        Returns:
            pd.DataFrame: One row, as in :meth:`releases`.
        """
        found = self._request("release", [("release_id", str(release_id))])
        return _listing(found.get("releases") or [], "release_id")

    def release_series(
        self,
        release_id: int,
        *,
        tags: str | Iterable[str] | None = None,
        exclude_tags: str | Iterable[str] | None = None,
        filter_variable: Literal["frequency", "units", "seasonal_adjustment"]
        | None = None,
        filter_value: str | None = None,
        order_by: str | None = None,
        sort_order: Literal["asc", "desc"] | None = None,
        max_results: int | None = None,
    ) -> pd.DataFrame:
        """
        List the series of a release.

        Args:
            release_id (int): The release.
            tags (str | Iterable[str] | None): Keep series with all these tags.
            exclude_tags (str | Iterable[str] | None): Drop series with any of
                these tags (needs ``tags``).
            filter_variable (str | None): ``frequency``, ``units`` or
                ``seasonal_adjustment``.
            filter_value (str | None): The value it must have.
            order_by (str | None): Sort attribute (``series_id`` by default).
            sort_order (str | None): ``asc`` or ``desc``.
            max_results (int | None): Stop after this many series.

        Returns:
            pd.DataFrame: One row per series, as in :meth:`series`.
        """
        params = [("release_id", str(release_id))]
        params += self._series_filters(
            tags, exclude_tags, filter_variable, filter_value, order_by, sort_order
        )
        items = self._paged(
            "release/series", params, "seriess", _LIST_PAGE, max_results
        )
        return _listing(items, "series_id")

    def tags(
        self,
        search_text: str | None = None,
        *,
        tag_names: str | Iterable[str] | None = None,
        tag_group_id: str | None = None,
        order_by: str | None = None,
        sort_order: Literal["asc", "desc"] | None = None,
        max_results: int | None = 1000,
    ) -> pd.DataFrame:
        """
        List FRED tags (the labels series are filtered by).

        Args:
            search_text (str | None): Words to match in tag names and notes.
            tag_names (str | Iterable[str] | None): Only these tags.
            tag_group_id (str | None): Only this group: ``freq``, ``gen``,
                ``geo``, ``geot``, ``rls``, ``seas``, ``src`` or ``cc``.
            order_by (str | None): ``series_count`` (default), ``popularity``,
                ``created``, ``name`` or ``group_id``.
            sort_order (str | None): ``asc`` or ``desc``.
            max_results (int | None): Stop after this many tags (1,000 by
                default); ``None`` for all.

        Returns:
            pd.DataFrame: ``name``, ``group_id``, ``notes``, ``created``
            (UTC), ``popularity``, ``series_count``.
        """
        options = {
            "search_text": search_text,
            "tag_names": _tag_list(tag_names),
            "tag_group_id": tag_group_id,
            "order_by": order_by,
            "sort_order": sort_order,
        }
        params = [(k, str(v)) for k, v in options.items() if v is not None]
        items = self._paged("tags", params, "tags", _LIST_PAGE, max_results)
        return _listing(items)

    # ------------------------------------------------------------------ #
    # Observations
    # ------------------------------------------------------------------ #
    def _unit(self, series_id: str, units: str | None) -> str | None:
        """
        Return the unit of a series' values, fetching its metadata once.

        Args:
            series_id (str): The series.
            units (str | None): The ``units`` transformation applied.

        Returns:
            str | None: The unit (see :func:`_unit_label`).
        """
        if series_id not in self._meta:
            self.series(series_id)
        base = self._meta.get(series_id, {}).get("units")
        return _unit_label(str(base) if base else None, units)

    @overload
    def observations(
        self,
        series_ids: str | Iterable[str],
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        units: str | None = ...,
        frequency: str | None = ...,
        aggregation_method: str | None = ...,
        realtime_start: str | dt.date | None = ...,
        realtime_end: str | dt.date | None = ...,
        vintage_dates: str | Iterable[str | dt.date] | None = ...,
        output_type: int | None = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def observations(
        self,
        series_ids: str | Iterable[str],
        start: str | dt.date | None = ...,
        end: str | dt.date | None = ...,
        *,
        units: str | None = ...,
        frequency: str | None = ...,
        aggregation_method: str | None = ...,
        realtime_start: str | dt.date | None = ...,
        realtime_end: str | dt.date | None = ...,
        vintage_dates: str | Iterable[str | dt.date] | None = ...,
        output_type: int | None = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def observations(
        self,
        series_ids: str | Iterable[str],
        start: str | dt.date | None = None,
        end: str | dt.date | None = None,
        *,
        units: str | None = None,
        frequency: str | None = None,
        aggregation_method: str | None = None,
        realtime_start: str | dt.date | None = None,
        realtime_end: str | dt.date | None = None,
        vintage_dates: str | Iterable[str | dt.date] | None = None,
        output_type: int | None = None,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch the observations of one or more series, paging automatically.

        The default frame holds the API's rows, stacked: ``series_id``,
        ``date`` and ``value`` (float64; FRED's ``"."`` for a missing value
        becomes NaN), sorted by series and date. A real-time query (any of
        ``realtime_start``, ``realtime_end``, ``vintage_dates`` or an
        ``output_type`` of 2 to 4) adds ``realtime_start`` and
        ``realtime_end``: the real-time period during which each value was
        the published one (``realtime_end`` NaT for "still current"). Output
        types 2 and 3 come back one row per date and vintage, with the vintage
        day as both ends of the period.

        With ``tidy=True`` the result is the long shape shared with the other
        wrappers: ``date``, ``series_id`` (and the real-time columns),
        ``value`` and ``unit`` (from the series metadata, with the
        transformation, such as ``Percent Change (Billions of Dollars)``).

        ``start`` and ``end`` bound the observation dates and are inclusive
        periods: ``2024``, ``2024-Q2``, ``2024-06`` or a day.

        An unknown option, a bad date, ``start`` after ``end`` or both a
        real-time period and vintage dates raise ``ValueError``; an error
        answer from the API raises ``RuntimeError``.

        Args:
            series_ids (str | Iterable[str]): Series ids (``"GDP"``,
                ``"GDP,UNRATE"`` or a list); one request per series.
            start (str | dt.date | None): First observation date.
            end (str | dt.date | None): Last observation date.
            units (str | None): A transformation of :data:`UNITS`: ``chg``,
                ``ch1``, ``pch``, ``pc1``, ``pca``, ``cch``, ``cca`` or
                ``log`` (``lin``, levels, by default).
            frequency (str | None): Aggregate to a lower frequency of
                :data:`FREQUENCIES` (``m``, ``q``, ``a``, ``wef``, ...).
            aggregation_method (str | None): How to aggregate: ``avg``
                (default), ``sum`` or ``eop``; needs ``frequency``.
            realtime_start (str | dt.date | None): First day of the real-time
                period (ALFRED); :data:`EARLIEST` for every vintage.
            realtime_end (str | dt.date | None): Last day of the real-time
                period; :data:`LATEST` for "until now".
            vintage_dates (str | Iterable[str | dt.date] | None): Read the
                series as it stood on these days instead of a real-time period
                (sent 2,000 at a time).
            output_type (int | None): A key of :data:`OUTPUT_TYPES`: 1 by
                real-time period (default), 2 by vintage date, 3 new and
                revised observations by vintage date, 4 initial release only.
            tidy (bool): Return the tidy long shape.
            as_polars (bool): Return a polars DataFrame (needs the ``polars``
                extra).

        Returns:
            pd.DataFrame | pl.DataFrame: The observations.
        """
        ids = _ids(series_ids)
        queries = _observation_queries(
            start, end, units, frequency, aggregation_method,
            realtime_start, realtime_end, vintage_dates, output_type,
        )  # fmt: skip
        kind = _output_type(output_type)
        parts = []
        for series_id in ids:
            for query in queries:
                params = [("series_id", series_id), *query]
                rows = self._paged(
                    "series/observations", params, "observations", _OBSERVATION_PAGE
                )
                parts.append(_observation_rows(rows, series_id, kind))
        realtime = _is_realtime(
            {
                "realtime_start": realtime_start,
                "realtime_end": realtime_end,
                "vintage_dates": vintage_dates,
                "output_type": kind,
            }
        )
        frame = _observation_frame(parts, realtime=realtime)
        _log.info("Fetched %d observations of %s", len(frame), ", ".join(ids))
        if tidy:
            frame = self._to_tidy(
                frame, _choice("units", units, UNITS), realtime=realtime
            )
        return _to_polars(frame, _DIST) if as_polars else frame

    def _to_tidy(
        self, frame: pd.DataFrame, units: str | None, *, realtime: bool
    ) -> pd.DataFrame:
        """
        Put an observation frame into the shared tidy shape.

        Args:
            frame (pd.DataFrame): From :func:`_observation_frame`.
            units (str | None): The transformation applied.
            realtime (bool): Whether it has the real-time columns.

        Returns:
            pd.DataFrame: ``date``, ``series_id`` (``realtime_start``,
            ``realtime_end``), ``value``, ``unit``.
        """
        ids = frame["series_id"].dropna().unique()
        return _tidy(frame, {s: self._unit(s, units) for s in ids}, realtime=realtime)

    # ------------------------------------------------------------------ #
    # Whole releases (API version 2)
    # ------------------------------------------------------------------ #
    @overload
    def release_observations(
        self,
        release_id: int,
        *,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def release_observations(
        self,
        release_id: int,
        *,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    def release_observations(
        self,
        release_id: int,
        *,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        """
        Fetch the observations of every series of a release in bulk (API v2).

        One request returns up to 500,000 observations across all the series
        of a release (``53`` is Gross Domestic Product), so a whole release
        takes a few requests instead of one per series. Pages are chained
        with FRED's cursor. FRED's advice is followed when a release is
        updated mid-read (a series' ``last_updated`` changes between pages,
        or falls after the read began): the whole release is read again, up
        to twice, after which ``RuntimeError`` is raised.

        Version 2 offers no observation dates, transformations, frequency
        aggregation or real-time (ALFRED) options: it returns the current
        values of every observation; use :meth:`observations` for those.

        Args:
            release_id (int): The release (see :meth:`releases`).
            tidy (bool): Return the tidy long shape, with each series' unit
                taken from the same answer (no extra requests).
            as_polars (bool): Return a polars DataFrame (needs the ``polars``
                extra).

        Returns:
            pd.DataFrame | pl.DataFrame: ``series_id``, ``date``, ``value``
            (float64, NaN for FRED's ``"."``), sorted by series and date; or
            the tidy shape (``date``, ``series_id``, ``value``, ``unit``).

        A ``release_id`` that is not a positive integer raises ``ValueError``.

        Raises:
            RuntimeError: If the API answers with an error, or the release
                keeps changing while it is read.
        """
        rid = _release_id(release_id)
        for attempt in range(1, _V2_RESTARTS + 2):
            series, changed = self._release_pages(rid)
            if not changed:
                break
            if attempt <= _V2_RESTARTS:
                _log.warning(
                    "Release %d was updated while it was read; reading it again "
                    "(%d of %d)",
                    rid,
                    attempt,
                    _V2_RESTARTS,
                )
        else:
            msg = (
                f"Release {rid} kept being updated while it was read "
                f"({_V2_RESTARTS + 1} attempts); try again once FRED has "
                "finished updating it."
            )
            raise RuntimeError(msg)
        parts = [
            pd.DataFrame(
                [
                    (s.get("series_id"), o.get("date"), o.get("value"))
                    for o in s.get("observations") or []
                ],
                columns=["series_id", "date", "value"],
                dtype=object,
            )
            for s in series
        ]
        frame = _observation_frame(parts, realtime=False)
        _log.info(
            "Fetched %d observations of %d series in release %d",
            len(frame),
            frame["series_id"].nunique(),
            rid,
        )
        if tidy:
            unit_of = {
                str(s.get("series_id")): str(s["units"]) if s.get("units") else None
                for s in series
            }
            frame = _tidy(frame, unit_of, realtime=False)
        return _to_polars(frame, _DIST) if as_polars else frame

    def _release_pages(self, release_id: int) -> tuple[list[dict[str, Any]], bool]:
        """
        Read every page of a release once, following the cursor.

        Args:
            release_id (int): The release.

        Returns:
            tuple[list[dict[str, Any]], bool]: The series objects of every
            page (a series cut by a page boundary appears once per page), and
            whether the release changed during the read: a series whose
            ``last_updated`` differs between pages, or is no earlier than the
            server's time of the first answer.

        Raises:
            RuntimeError: If an answer is malformed or the cursor does not
                advance.
        """
        series: list[dict[str, Any]] = []
        stamps: dict[str, str] = {}
        began: pd.Timestamp | None = None
        changed = False
        cursor: str | None = None
        local_start = pd.Timestamp.now(tz="UTC")
        while True:
            params = [("release_id", str(release_id)), ("limit", str(_V2_PAGE))]
            if cursor is not None:
                params.append(("next_cursor", cursor))
            payload, served = self._request_v2("release/observations", params)
            if began is None:
                # The server's clock, which stamps last_updated; ours if absent.
                began = served or local_start
            page = payload.get("series") or []
            if not isinstance(page, list):
                msg = "Unexpected answer for v2/release/observations: series is not a list."
                raise RuntimeError(msg)  # ruff: ignore[type-check-without-type-error] - a bad payload, not a bad argument
            for item in page:
                stamp = str(item.get("last_updated") or "")
                if stamps.setdefault(str(item.get("series_id")), stamp) != stamp:
                    changed = True
                updated = pd.to_datetime(stamp, utc=True, errors="coerce")
                if pd.notna(updated) and updated >= began:
                    changed = True
            series.extend(page)
            _log.debug(
                "v2/release/observations: page of %d series (%d so far)",
                len(page),
                len(series),
            )
            if not _truthy(payload.get("has_more")):
                return series, changed
            following = payload.get("next_cursor")
            if not following or following == cursor:
                msg = (
                    "Unexpected answer for v2/release/observations: has_more "
                    f"without a new next_cursor ({following!r})."
                )
                raise RuntimeError(msg)
            cursor = str(following)

    def _fetch(
        self, series_ids: str | Iterable[str], kwargs: Mapping[str, Any]
    ) -> pd.DataFrame:
        """
        Run :meth:`observations` for a pandas result, ignoring ``as_polars``.

        Args:
            series_ids (str | Iterable[str]): The series.
            kwargs (Mapping[str, Any]): Further :meth:`observations` arguments.

        Returns:
            pd.DataFrame: The observations.
        """
        options = {k: v for k, v in kwargs.items() if k != "as_polars"}
        return self.observations(series_ids, **options, as_polars=False)

    # ------------------------------------------------------------------ #
    # Export
    # ------------------------------------------------------------------ #
    def _write(
        self,
        path: str | Path,
        fmt: FrameFormat,
        series_ids: str | Iterable[str],
        kwargs: Mapping[str, Any],
    ) -> Path:
        """
        Fetch with :meth:`observations` and write the result.

        Args:
            path (str | Path): Destination.
            fmt (FrameFormat): Output format.
            series_ids (str | Iterable[str]): The series.
            kwargs (Mapping[str, Any]): Further :meth:`observations` arguments.

        Returns:
            Path: The path written.
        """
        frame = self._fetch(series_ids, kwargs)
        written = write_frame(frame, path, fmt)
        _log.info("Wrote %d rows to %s", len(frame), written)
        return written

    def to_csv(
        self, path: str | Path, series_ids: str | Iterable[str], **kwargs: Any
    ) -> Path:
        """
        Fetch with :meth:`observations` and write a CSV.

        Args:
            path (str | Path): Destination ``.csv`` path.
            series_ids (str | Iterable[str]): The series.
            **kwargs (Any): Further :meth:`observations` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "csv", series_ids, kwargs)

    def to_excel(
        self, path: str | Path, series_ids: str | Iterable[str], **kwargs: Any
    ) -> Path:
        """
        Fetch with :meth:`observations` and write an Excel workbook (sheet ``data``).

        Args:
            path (str | Path): Destination ``.xlsx`` path.
            series_ids (str | Iterable[str]): The series.
            **kwargs (Any): Further :meth:`observations` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "excel", series_ids, kwargs)

    def to_parquet(
        self, path: str | Path, series_ids: str | Iterable[str], **kwargs: Any
    ) -> Path:
        """
        Fetch with :meth:`observations` and write a Parquet file.

        Args:
            path (str | Path): Destination ``.parquet`` path.
            series_ids (str | Iterable[str]): The series.
            **kwargs (Any): Further :meth:`observations` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "parquet", series_ids, kwargs)

    def to_json(
        self, path: str | Path, series_ids: str | Iterable[str], **kwargs: Any
    ) -> Path:
        """
        Fetch with :meth:`observations` and write JSON records (ISO dates).

        Args:
            path (str | Path): Destination ``.json`` path.
            series_ids (str | Iterable[str]): The series.
            **kwargs (Any): Further :meth:`observations` arguments.

        Returns:
            Path: The path written.
        """
        return self._write(path, "json", series_ids, kwargs)

    # ------------------------------------------------------------------ #
    # Incremental update
    # ------------------------------------------------------------------ #
    @staticmethod
    def _keys(
        kwargs: Mapping[str, Any],
    ) -> tuple[list[str], list[str], tuple[str, ...]]:
        """
        Return the key, compared and date columns of an extract.

        A plain extract is keyed by series and observation date; a real-time
        one also by ``realtime_start``, so every vintage of a value is its own
        row. Only the value (and the unit, in the tidy shape) is compared: the
        default real-time period of a plain request is today, which would
        otherwise make every row look revised every day.

        Args:
            kwargs (Mapping[str, Any]): The :meth:`observations` arguments.

        Returns:
            tuple[list[str], list[str], tuple[str, ...]]: Key columns, value
            columns and the date columns present.
        """
        realtime = _is_realtime(kwargs)
        keys = ["series_id", "date", *(["realtime_start"] if realtime else [])]
        values = ["value", *(["unit"] if kwargs.get("tidy") else [])]
        dates = ("date", *(_REALTIME if realtime else ()))
        return keys, values, dates

    def new_observations(
        self,
        existing: pd.DataFrame | str | Path,
        series_ids: str | Iterable[str],
        *,
        include_revisions: bool = True,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        Fetch only the observations missing from an already-extracted set.

        The file-free building block behind :meth:`update_csv`: it fetches with
        :meth:`observations` and returns the rows whose key (series and date;
        for a real-time query also ``realtime_start``) is not in ``existing``,
        plus, with ``include_revisions``, rows whose value has since changed.
        Pass ``start`` to limit the fetch.

        Args:
            existing (pd.DataFrame | str | Path): The prior extract, or a path
                to its CSV (a missing file counts as empty).
            series_ids (str | Iterable[str]): The series.
            include_revisions (bool): Also return revised rows.
            **kwargs (Any): Further :meth:`observations` arguments (``start``,
                ``units``, ``realtime_start``, ``tidy``, ...).

        Returns:
            pd.DataFrame: The new (and revised) rows.
        """
        fresh = self._fetch(series_ids, kwargs)
        keys, values, dates = self._keys(kwargs)
        prior = read_existing(existing, fresh, ["value"])
        new = select_new(
            fresh,
            prior,
            keys,
            values,
            include_revisions=include_revisions,
            date_cols=dates,
        )
        _log.info("%d new/revised observations versus the existing extract", len(new))
        return new

    def update_csv(
        self,
        path: str | Path,
        series_ids: str | Iterable[str],
        lookback_days: int = 730,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        Incrementally update a CSV with new and revised observations.

        On the first run the full extract is written. Later runs of a plain
        query re-fetch only from ``lookback_days`` (two years by default)
        before the last stored date of the series that lags most, since
        FRED's sources revise recent history; a real-time query is re-fetched
        whole. The fresh rows are then upserted on the key (series and date;
        for a real-time query also ``realtime_start``): new rows are appended
        and changed values overwrite stale ones; stored history is kept. Use
        the same series and options on every run.

        Args:
            path (str | Path): CSV to create or update in place.
            series_ids (str | Iterable[str]): The series.
            lookback_days (int): Days re-fetched before the last stored date.
            **kwargs (Any): Further :meth:`observations` arguments (``units``,
                ``frequency``, ``realtime_start``, ``tidy``, ...). An explicit
                ``start`` overrides the look-back.

        Returns:
            pd.DataFrame: The rows newly added or revised; empty when the file
            was already up to date.
        """
        path = Path(path)
        options = dict(kwargs)
        keys, values, dates = self._keys(options)
        if (
            "start" not in options
            and not _is_realtime(options)
            and (last := _last_date(path)) is not None
        ):
            options["start"] = (last - pd.Timedelta(days=lookback_days)).date()
        fresh = self._fetch(series_ids, options)
        prior = read_existing(path, fresh, ["value"])
        if prior.empty:
            write_frame(fresh, path, "csv")
            _log.info("Created %s with %d rows", path, len(fresh))
            return fresh
        delta = select_new(fresh, prior, keys, values, date_cols=dates)
        if delta.empty:
            _log.info("%s is already up to date", path)
            return delta
        combined = upsert(prior, fresh, keys, date_cols=dates)
        write_frame(combined, path, "csv")
        _log.info(
            "Upserted %d new/revised rows into %s (%d rows total)",
            len(delta),
            path,
            len(combined),
        )
        return delta


def _last_date(path: Path) -> pd.Timestamp | None:
    """
    Return the last stored date of the series that lags most in a CSV.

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
    stored = pd.read_csv(path, usecols=["series_id", "date"], dtype=str).dropna()
    if stored.empty:
        return None
    dates = pd.to_datetime(stored["date"], format="ISO8601")
    return dates.groupby(stored["series_id"]).max().min()


def _error_text(resp: requests.Response) -> str:
    """
    Extract a short error message from a FRED error answer.

    FRED answers errors with JSON such as ``{"error_code": 400,
    "error_message": "Bad Request.  ..."}`` (version 2: ``{"code": 404,
    "message": "The release does not exist."}``). Anything else is shown as
    (truncated) text.

    Args:
        resp (requests.Response): The failed answer.

    Returns:
        str: The message.
    """
    try:
        body = resp.json()
    except ValueError:
        return resp.text.strip()[:200] or resp.reason or "no details"
    if isinstance(body, dict):
        message = body.get("error_message") or body.get("message")
        if message:
            return " ".join(str(message).split())[:300]
    return str(body)[:200]


def _payload(resp: requests.Response, label: str) -> dict[str, Any]:
    """
    Decode a successful answer, which must be a JSON object.

    Args:
        resp (requests.Response): The answer.
        label (str): Secret-free name of the request, for errors.

    Returns:
        dict[str, Any]: The decoded object.

    Raises:
        RuntimeError: If the answer is not a JSON object, or is FRED's error
            object.
    """
    try:
        payload = resp.json()
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        msg = f"Unexpected answer for {label}: {resp.text.strip()[:200]}"
        raise RuntimeError(_REDACT.redact(msg))  # ruff: ignore[type-check-without-type-error] - a bad payload, not a bad argument
    if "error_message" in payload:
        msg = f"FRED API error for {label}: {payload['error_message']}"
        raise RuntimeError(_REDACT.redact(msg))
    return payload


def _served_at(resp: requests.Response) -> pd.Timestamp | None:
    """
    Read the server's time of an answer from its ``Date`` header.

    Args:
        resp (requests.Response): The answer.

    Returns:
        pd.Timestamp | None: The time in UTC, or ``None`` when the header is
        missing or unreadable.
    """
    header = resp.headers.get("Date")
    if not header:
        return None
    try:
        return pd.Timestamp(parsedate_to_datetime(header)).tz_convert("UTC")
    except (TypeError, ValueError):
        return None


def _truthy(value: object) -> bool:
    """
    Read a flag that FRED may send as a JSON boolean or as text.

    Args:
        value (object): ``True``, ``"true"``, ``False``, ``"false"`` or ``None``.

    Returns:
        bool: Whether the flag is set.
    """
    return value is True or str(value).strip().lower() == "true"


def _redacted(exc: requests.RequestException) -> requests.RequestException:
    """
    Copy a transport error with the API key masked in its message.

    Args:
        exc (requests.RequestException): The error, whose message may quote
            the request URL.

    Returns:
        requests.RequestException: An error of the same type (or a plain
        ``RequestException``) with a redacted message.
    """
    text = _REDACT.redact(str(exc))
    try:
        return type(exc)(text)
    except TypeError:  # pragma: no cover - every requests error takes a message
        return requests.RequestException(text)


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
# Bare boolean flags pinned to True by main(), so ``--tidy`` works anywhere.
_BOOL_FLAGS = ("tidy",)

# CLI arguments kept as typed: python-fire would read ``GDP,UNRATE`` as a
# tuple, ``2024-01-01`` as a subtraction and ``2024`` as a number.
_RAW_TEXT_ARGS = (
    "series_ids",
    "series_id",
    "text",
    "start",
    "end",
    "realtime_start",
    "realtime_end",
    "vintage_dates",
    "tags",
    "exclude_tags",
    "filter_value",
    "search_text",
    "tag_names",
    "endpoint",
)


class _Cli:
    """
    Command-line facade over :class:`FredClient`, exposed through python-fire.

    Each method becomes a subcommand. Tables are returned as text; with
    ``--out`` the result is written instead (the suffix picks CSV, Excel,
    Parquet or JSON) and a bare filename goes into ``outputs/``. Several
    series ids, vintage dates or tags are separated by ``,`` or ``;``.

    The constructor's parameters become global flags, accepted with any
    command: ``--log-level`` and ``--log-file``. The API key is read from the
    ``FRED_API_KEY`` environment variable, never from a flag (flags end up in
    shell histories and process listings).
    """

    def __init__(self, log_level: str = "WARNING", log_file: str | None = None) -> None:
        """
        Set up CLI logging and a default :class:`FredClient`.

        Tests replace ``FredClient`` with a client fed by a fake API.

        Args:
            log_level (str): Console log threshold: ``DEBUG``, ``INFO``,
                ``WARNING`` (default, quiet) or ``ERROR``. Log lines go to
                stderr, so command output on stdout stays clean.
            log_file (str | None): Append a full DEBUG log with timestamps to
                this file. A bare filename is written into ``outputs/``.
        """
        configure_logging(
            _log,
            log_level,
            resolve_out(log_file) if log_file else None,
            flag=_CLI_HANDLER_FLAG,
        )
        self._fred = FredClient()

    @staticmethod
    def _show(frame: pd.DataFrame, out: str | None) -> str:
        """
        Render a frame as text, or write it to ``out``.

        Args:
            frame (pd.DataFrame): The result.
            out (str | None): Destination; the suffix picks the format.

        Returns:
            str: The table (without long notes), or a status line naming the
            file written.
        """
        if out:
            written = write_frame(frame, resolve_out(out))
            _log.info("Wrote %d rows to %s", len(frame), written)
            return f"Wrote {len(frame):,} rows -> {written}"
        shown = frame.drop(columns=[c for c in _LONG_TEXT if c in frame.columns])
        return shown.to_string(index=False)

    def series(
        self,
        series_ids: str,
        realtime_start: str | None = None,
        realtime_end: str | None = None,
        out: str | None = None,
    ) -> str:
        """
        Describe series.

        Args:
            series_ids (str): Series ids, separated by ``,`` or ``;``.
            realtime_start (str | None): Describe them as of this real-time
                period.
            realtime_end (str | None): End of that period.
            out (str | None): Write here instead of printing.

        Returns:
            str: The table, or a status line when ``out`` is used.
        """
        frame = self._fred.series(series_ids, realtime_start, realtime_end)
        return self._show(frame, out)

    def search(
        self,
        text: str,
        search_type: Literal["full_text", "series_id"] = "full_text",
        tags: str | None = None,
        exclude_tags: str | None = None,
        filter_variable: Literal["frequency", "units", "seasonal_adjustment"]
        | None = None,
        filter_value: str | None = None,
        order_by: str | None = None,
        sort_order: Literal["asc", "desc"] | None = None,
        max_results: int = 1000,
        out: str | None = None,
    ) -> str:
        """
        Search series.

        Args:
            text (str): The words, or an id pattern with ``--search-type series_id``.
            search_type (str): ``full_text`` or ``series_id``.
            tags (str | None): Required tags, separated by ``;``.
            exclude_tags (str | None): Excluded tags, separated by ``;``.
            filter_variable (str | None): ``frequency``, ``units`` or
                ``seasonal_adjustment``.
            filter_value (str | None): The value it must have.
            order_by (str | None): Sort attribute.
            sort_order (str | None): ``asc`` or ``desc``.
            max_results (int): Stop after this many series.
            out (str | None): Write here instead of printing.

        Returns:
            str: The table, or a status line when ``out`` is used.
        """
        frame = self._fred.search(
            text, search_type=search_type, tags=tags, exclude_tags=exclude_tags,
            filter_variable=filter_variable, filter_value=filter_value,
            order_by=order_by, sort_order=sort_order, max_results=max_results,
        )  # fmt: skip
        return self._show(frame, out)

    def observations(
        self,
        series_ids: str,
        start: str | None = None,
        end: str | None = None,
        units: str | None = None,
        frequency: str | None = None,
        aggregation_method: str | None = None,
        realtime_start: str | None = None,
        realtime_end: str | None = None,
        vintage_dates: str | None = None,
        output_type: int | None = None,
        out: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Fetch observations and print them or write them to ``out``.

        Args:
            series_ids (str): Series ids, separated by ``,`` or ``;``.
            start (str | None): First observation date or period.
            end (str | None): Last observation date or period.
            units (str | None): Transformation (``pch``, ``pc1``, ``log``, ...).
            frequency (str | None): Aggregate to this frequency (``m``, ``q``, ``a``).
            aggregation_method (str | None): ``avg``, ``sum`` or ``eop``.
            realtime_start (str | None): First day of the real-time period.
            realtime_end (str | None): Last day of the real-time period.
            vintage_dates (str | None): Vintage days, separated by ``,``.
            output_type (int | None): 1 to 4 (see the library docs).
            out (str | None): Write here instead of printing.
            tidy (bool): Return the tidy long shape.

        Returns:
            str: The table, or a status line when ``out`` is used.
        """
        frame = self._fred.observations(
            series_ids, as_text(start), as_text(end), units=units, frequency=frequency,
            aggregation_method=aggregation_method, realtime_start=as_text(realtime_start),
            realtime_end=as_text(realtime_end), vintage_dates=vintage_dates,
            output_type=output_type, tidy=tidy,
        )  # fmt: skip
        return self._show(frame, out)

    def vintage_dates(
        self,
        series_id: str,
        realtime_start: str | None = None,
        realtime_end: str | None = None,
        out: str | None = None,
    ) -> str:
        """
        List the vintage dates of a series.

        Args:
            series_id (str): The series.
            realtime_start (str | None): First vintage to list.
            realtime_end (str | None): Last vintage to list.
            out (str | None): Write here instead of printing.

        Returns:
            str: The table, or a status line when ``out`` is used.
        """
        frame = self._fred.vintage_dates(
            series_id, as_text(realtime_start), as_text(realtime_end)
        )
        return self._show(frame, out)

    def category(self, category_id: int = 0) -> str:
        """
        Describe a category.

        Args:
            category_id (int): The category (``0``, the root, by default).

        Returns:
            str: The table.
        """
        return self._show(self._fred.category(category_id), None)

    def categories(self, parent_id: int = 0, out: str | None = None) -> str:
        """
        List the child categories of a category.

        Args:
            parent_id (int): The parent (``0``, the root, by default).
            out (str | None): Write here instead of printing.

        Returns:
            str: The table, or a status line when ``out`` is used.
        """
        return self._show(self._fred.categories(parent_id), out)

    def category_series(
        self,
        category_id: int,
        tags: str | None = None,
        filter_variable: Literal["frequency", "units", "seasonal_adjustment"]
        | None = None,
        filter_value: str | None = None,
        max_results: int | None = None,
        out: str | None = None,
    ) -> str:
        """
        List the series in a category.

        Args:
            category_id (int): The category.
            tags (str | None): Required tags, separated by ``;``.
            filter_variable (str | None): ``frequency``, ``units`` or
                ``seasonal_adjustment``.
            filter_value (str | None): The value it must have.
            max_results (int | None): Stop after this many series.
            out (str | None): Write here instead of printing.

        Returns:
            str: The table, or a status line when ``out`` is used.
        """
        frame = self._fred.category_series(
            category_id, tags=tags, filter_variable=filter_variable,
            filter_value=filter_value, max_results=max_results,
        )  # fmt: skip
        return self._show(frame, out)

    def releases(self, out: str | None = None) -> str:
        """
        List every release.

        Args:
            out (str | None): Write here instead of printing.

        Returns:
            str: The table, or a status line when ``out`` is used.
        """
        return self._show(self._fred.releases(), out)

    def release(self, release_id: int) -> str:
        """
        Describe a release.

        Args:
            release_id (int): The release.

        Returns:
            str: The table.
        """
        return self._show(self._fred.release(release_id), None)

    def release_series(
        self,
        release_id: int,
        tags: str | None = None,
        filter_variable: Literal["frequency", "units", "seasonal_adjustment"]
        | None = None,
        filter_value: str | None = None,
        max_results: int | None = None,
        out: str | None = None,
    ) -> str:
        """
        List the series of a release.

        Args:
            release_id (int): The release.
            tags (str | None): Required tags, separated by ``;``.
            filter_variable (str | None): ``frequency``, ``units`` or
                ``seasonal_adjustment``.
            filter_value (str | None): The value it must have.
            max_results (int | None): Stop after this many series.
            out (str | None): Write here instead of printing.

        Returns:
            str: The table, or a status line when ``out`` is used.
        """
        frame = self._fred.release_series(
            release_id, tags=tags, filter_variable=filter_variable,
            filter_value=filter_value, max_results=max_results,
        )  # fmt: skip
        return self._show(frame, out)

    def tags(
        self,
        search_text: str | None = None,
        tag_names: str | None = None,
        tag_group_id: str | None = None,
        max_results: int = 1000,
        out: str | None = None,
    ) -> str:
        """
        List tags.

        Args:
            search_text (str | None): Words to match.
            tag_names (str | None): Only these tags, separated by ``;``.
            tag_group_id (str | None): Only this group (``geo``, ``freq``, ...).
            max_results (int): Stop after this many tags.
            out (str | None): Write here instead of printing.

        Returns:
            str: The table, or a status line when ``out`` is used.
        """
        frame = self._fred.tags(
            search_text, tag_names=tag_names, tag_group_id=tag_group_id,
            max_results=max_results,
        )  # fmt: skip
        return self._show(frame, out)

    def release_observations(
        self,
        release_id: int,
        out: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Fetch every series of a release in bulk (API version 2).

        Args:
            release_id (int): The release (``53`` is Gross Domestic Product).
            out (str | None): Write here instead of printing.
            tidy (bool): Return the tidy long shape, with units.

        Returns:
            str: The table, or a status line when ``out`` is used.
        """
        frame = self._fred.release_observations(release_id, tidy=tidy)
        return self._show(frame, out)

    def raw(self, endpoint: str, **params: str | int | Sequence[str | int]) -> str:
        """
        Call any endpoint and print its JSON answer.

        Args:
            endpoint (str): The endpoint below ``/fred/`` (``release/dates``).
            **params (str | int | Sequence[str | int]): Its query parameters
                (``--release-id 53``); a list (``--tag-names usa,m2``, which
                fire reads as a tuple) is joined as FRED expects.

        Returns:
            str: The answer as indented JSON.
        """
        return json.dumps(self._fred.raw(endpoint, **params), indent=2)

    def update_csv(
        self,
        path: str,
        series_ids: str,
        start: str | None = None,
        lookback_days: int = 730,
        units: str | None = None,
        frequency: str | None = None,
        aggregation_method: str | None = None,
        realtime_start: str | None = None,
        realtime_end: str | None = None,
        *,
        tidy: bool = False,
    ) -> str:
        """
        Incrementally update a CSV and report the row count.

        Args:
            path (str): CSV to create or update; a bare name goes to ``outputs/``.
            series_ids (str): Series ids, separated by ``,`` or ``;``.
            start (str | None): First observation date on the initial run
                (while the CSV is missing, empty or holds no rows). Later
                runs re-fetch from the look-back instead, so the same command
                can be scheduled; to re-fetch from an earlier date, pass
                ``start`` to :meth:`FredClient.update_csv`.
            lookback_days (int): Days re-fetched before the last stored date.
            units (str | None): Transformation (``pch``, ``pc1``, ...).
            frequency (str | None): Aggregate to this frequency.
            aggregation_method (str | None): ``avg``, ``sum`` or ``eop``.
            realtime_start (str | None): First day of the real-time period.
            realtime_end (str | None): Last day of the real-time period.
            tidy (bool): Keep the CSV in the tidy long shape.

        Returns:
            str: A status line with the number of rows added or revised.
        """
        path = resolve_out(path)
        options = {
            "units": units,
            "frequency": frequency,
            "aggregation_method": aggregation_method,
            "realtime_start": as_text(realtime_start),
            "realtime_end": as_text(realtime_end),
        }
        kwargs: dict[str, Any] = {k: v for k, v in options.items() if v is not None}
        kwargs["tidy"] = tidy
        # --start applies until the file holds an observation: a missing,
        # zero-byte or header-only CSV is still a first run.
        if start and _last_date(Path(path)) is None:
            kwargs["start"] = as_text(start)
        changed = self._fred.update_csv(
            path, series_ids, lookback_days=lookback_days, **kwargs
        )
        return f"Wrote {len(changed):,} new/revised rows -> {path}"


# Fire stores parse functions on the methods themselves; registering them here
# means fire.Fire(_Cli, ...) behaves the same in tests as through main().
set_parse_fns(_Cli, dict.fromkeys(_RAW_TEXT_ARGS, str))


def main() -> None:
    """
    Run the Fire-generated command-line interface.

    An expected error (missing API key, unknown option, bad date, HTTP
    failure) prints a concise ``Error: ...`` message on stderr and exits with
    code 1 (a :class:`SystemExit`); the traceback goes to the log.
    """
    run(
        _Cli,
        name="pyfred-client",
        logger=_log,
        expected=(ValueError, RuntimeError, requests.RequestException),
        bool_flags=_BOOL_FLAGS,
    )


if __name__ == "__main__":
    main()
