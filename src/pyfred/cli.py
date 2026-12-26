"""
This module provides the command-line interface for :mod:`pyfred`, built with python-fire.

The ``pyfred-client`` console script and ``python -m pyfred`` both run
:func:`cli`, which calls :func:`main`; each method of :class:`_Cli` is a
subcommand. The key is read from ``FRED_API_KEY``.

Command line:
    pyfred-client search "industrial production" --max-results 5
    pyfred-client observations GDP,GDPC1 --start 2000 --units pc1 --out gdp.csv
    pyfred-client update-csv rates.csv DGS10,DGS2 --start 2020 --tidy
"""

from __future__ import annotations  # For postponed evaluation of annotations

import io  # For telling redirected text streams
import json  # For rendering raw answers in the CLI
import sys  # For the standard streams
from pathlib import Path  # For the CSV paths of incremental updates
from typing import (
    TYPE_CHECKING,  # For the type-checking guard
    Any,  # For loose option types
    Literal,  # For the literal search and sort options
)

import requests  # For catching request errors as expected failures

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.cli import (
    as_text,  # For passing dates on as text
    resolve_out,  # For resolving output paths
    run,  # For the shared Fire runner
    set_parse_fns,  # For keeping text arguments as text
)
from wrapkit.log import configure_logging  # For the CLI's logging set-up

from pyfred.client import (
    FredClient,  # For the client the commands call
    _log,  # For the package logger the CLI configures
    _write_frame,  # For writing a frame by its file suffix
)
from pyfred.frames import _last_date  # For telling whether a CSV already has rows

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    from collections.abc import Sequence  # For annotating raw parameter values

    import pandas as pd  # For annotating the frames the commands show

# Columns left out when a series listing is printed.
_LONG_TEXT = ("notes",)

# Marks the handlers the CLI installs, so reconfiguring replaces them.
_CLI_HANDLER_FLAG = "_pyfred_cli_handler"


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
    This class is the command-line facade over :class:`FredClient`, exposed through python-fire.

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
        This method sets up CLI logging and a default :class:`FredClient`.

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
        This method renders a frame as text, or writes it to ``out``.

        Args:
            frame (pd.DataFrame): The result.
            out (str | None): Destination; the suffix picks the format.

        Returns:
            str: The table (without long notes), or a status line naming the
            file written.
        """
        if out:
            written = _write_frame(frame, resolve_out(out))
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
        This method describes series.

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
        This method searches series.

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
        This method fetches observations and prints them or writes them to ``out``.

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
        This method lists the vintage dates of a series.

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
        This method describes a category.

        Args:
            category_id (int): The category (``0``, the root, by default).

        Returns:
            str: The table.
        """
        return self._show(self._fred.category(category_id), None)

    def categories(self, parent_id: int = 0, out: str | None = None) -> str:
        """
        This method lists the child categories of a category.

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
        This method lists the series in a category.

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
        This method lists every release.

        Args:
            out (str | None): Write here instead of printing.

        Returns:
            str: The table, or a status line when ``out`` is used.
        """
        return self._show(self._fred.releases(), out)

    def release(self, release_id: int) -> str:
        """
        This method describes a release.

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
        This method lists the series of a release.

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
        This method lists tags.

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
        This method fetches every series of a release in bulk (API version 2).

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
        This method calls any endpoint and prints its JSON answer.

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
        This method incrementally updates a CSV and reports the row count.

        Args:
            path (str): CSV to create or update; a bare name goes to ``outputs/``.
            series_ids (str): Series ids, separated by ``,`` or ``;``. One
                the CSV does not hold yet is fetched from its first date.
            start (str | None): First observation date on the initial run
                (while the CSV is missing, empty or holds no rows). Later
                runs ignore it, so the same command can be scheduled: a plain
                query re-fetches from the look-back, which can begin before a
                recent ``start``, but a real-time query has none and
                re-fetches every observation, those before ``start``
                included. :meth:`FredClient.update_csv` keeps to a
                ``start`` passed on every run, and re-fetches from an
                earlier one passed once.
            lookback_days (int): Days re-fetched before the last stored date
                (or before today, when every series runs into the future);
                not used by a real-time query.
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
    This function runs the Fire-generated command-line interface.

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


def _utf8_pipes() -> None:
    """
    This function writes UTF-8 to stdout and stderr when they are pipes or files.

    On Windows, Python writes to a pipe or a file in the ANSI code page
    (cp1252), so text outside it piped to another program or redirected to a
    file arrives garbled. An interactive console is left alone: Python already
    writes Unicode to it. The original streams are changed, as colorama
    (imported with colorlog) wraps ``sys.stdout`` on Windows and writes through
    to them.
    """
    for stream in (sys.__stdout__, sys.__stderr__):
        if isinstance(stream, io.TextIOWrapper) and not stream.isatty():
            stream.reconfigure(encoding="utf-8")


def cli() -> None:
    """
    This function runs the ``pyfred-client`` console script (and ``python -m pyfred``).

    The console-script wrapper passes the entry point's return value to
    ``sys.exit``; this returns ``None``, so a successful command exits 0
    after Fire has printed its output. Piped output is UTF-8.
    """
    _utf8_pipes()
    main()
