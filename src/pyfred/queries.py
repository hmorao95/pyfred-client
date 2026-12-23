"""
This module checks the arguments callers give and builds FRED's query parameters.

Series and release ids, dates and real-time periods, the transformation
choices (:data:`UNITS`, :data:`FREQUENCIES`, :data:`AGGREGATIONS`,
:data:`OUTPUT_TYPES`), vintage dates and tag lists. No HTTP requests.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import datetime as dt  # For ISO dates, including FRED's 9999-12-31
import re  # For splitting series ids and recognising dates
from collections.abc import Iterable  # For telling one value from several
from typing import TYPE_CHECKING, Any  # For the type-checking guard and loose types

import pandas as pd  # For date arithmetic on period bounds

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.frames import period_end, period_start  # For the start and end of periods

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Mapping  # For annotating option and code mappings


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

# The output type that answers first releases.
_INITIAL_RELEASE = 4

# Vintage dates per JSON request (the documented cap for output types 1-4).
_MAX_VINTAGES = 2_000

# A plain ISO day; FRED's 9999-12-31 is one, though pandas cannot hold it.
_ISO_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Columns of the observation frames.
_REALTIME = ("realtime_start", "realtime_end")


# --------------------------------------------------------------------------- #
# Arguments
# --------------------------------------------------------------------------- #
# FRED's semicolon-delimited list parameters; the others (``vintage_dates``)
# are comma-separated.
_SEMICOLON_LISTS = frozenset({"tag_names", "exclude_tag_names"})


def _texts(values: object, seps: str = r"[,;\s]+") -> list[str]:
    """
    This function normalises a multi-value argument to a list of trimmed strings.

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
    This function normalises series ids (``"gdp, unrate"``) to an upper-case list.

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
    This function turns a date argument into the ``YYYY-MM-DD`` text FRED expects.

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
    This function parses an inclusive pair of date bounds.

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
    This function checks a coded option against FRED's documented values.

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
    This function checks an ``output_type`` (1 to 4).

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
    This function checks a release id (a positive integer).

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
    This function normalises ``vintage_dates`` to a sorted list of ISO days.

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
    This function joins tag names the way FRED wants them (``usa;m2``).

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
    This function renders one :meth:`FredClient.raw` parameter as query text.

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
    This function checks the observation options and builds their query parameters.

    FRED's default real-time period is today, in which almost no value was
    first released, so output type 4 without a period or vintage dates asks
    for the whole period, :data:`EARLIEST` to :data:`LATEST`.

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
    kind = _output_type(output_type)
    no_period = rt_start is None and rt_end is None and vintage_dates is None
    if kind == _INITIAL_RELEASE and no_period:
        rt_start, rt_end = EARLIEST, LATEST
    options = {
        "observation_start": obs_start,
        "observation_end": obs_end,
        "units": _choice("units", units, UNITS),
        "frequency": _choice("frequency", frequency, FREQUENCIES),
        "aggregation_method": _choice(
            "aggregation_method", aggregation_method, AGGREGATIONS
        ),
        "output_type": kind,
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
    This function returns the real-time period parameters that are set.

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
    This function tells whether observation options ask for real-time (ALFRED) data.

    Args:
        options (Mapping[str, Any]): :meth:`FredClient.observations` arguments.

    Returns:
        bool: True when a real-time period, vintage dates or an output type
        other than 1 is given.
    """
    if any(options.get(k) is not None for k in (*_REALTIME, "vintage_dates")):
        return True
    return _output_type(options.get("output_type")) in {2, 3, 4}
