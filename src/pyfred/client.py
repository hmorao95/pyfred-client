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

Data source (a free API key is required):
    https://fred.stlouisfed.org/docs/api/fred/

Example:
    >>> from pyfred import FredClient
    >>> fred = FredClient()  # reads FRED_API_KEY
    >>> fred.search("consumer price index", max_results=10)
    >>> fred.observations(["GDP", "UNRATE"], start="2020", tidy=True)
    >>> fred.observations("GDP", realtime_start="1776-07-04", realtime_end="9999-12-31")
"""

from __future__ import annotations

import os  # Reads the API key from the environment.
from email.utils import parsedate_to_datetime  # Reads the HTTP Date header.
from importlib import metadata  # The installed version, for the User-Agent.
from pathlib import Path  # Cross-platform paths for the outputs.
from typing import TYPE_CHECKING, Any, Literal, overload

import pandas as pd  # The tabular data type returned throughout.
import requests  # HTTP client for the FRED API.

# Shared plumbing of the wrappers (logging, retries, frames, CLI).
from wrapkit.frames import as_polars as _to_polars
from wrapkit.http import RateLimit, RetryPolicy, Throttle, get_with_retries, user_agent
from wrapkit.incremental import read_existing, select_new, upsert
from wrapkit.io import write_frame
from wrapkit.log import RedactFilter, loggable, package_logger

from pyfred.frames import (
    _days,
    _last_date,
    _listing,
    _observation_frame,
    _observation_rows,
    _tidy,
    _unit_label,
)
from pyfred.queries import (
    _REALTIME,
    UNITS,
    _choice,
    _ids,
    _is_realtime,
    _observation_queries,
    _output_type,
    _raw_value,
    _realtime_params,
    _release_id,
    _span,
    _tag_list,
)

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    import datetime as dt
    from collections.abc import Iterable, Mapping, Sequence

    import polars as pl
    from wrapkit.io import FrameFormat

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

# Observations per page of v2 ``release/observations`` (its documented maximum).
_V2_PAGE = 500_000

# Times a v2 read of a release starts over when one of its series is updated
# while it is read (FRED's advice: reprocess the whole release).
_V2_RESTARTS = 2

# The package logger. As a library it only emits records; the NullHandler keeps
# them silent until an application (or the CLI) attaches a handler.
_log = package_logger(_PACKAGE)

# Masks ``api_key=<value>`` and every registered key in any log record, on the
# package logger and on the HTTP loggers (urllib3 logs full URLs at DEBUG).
_REDACT = RedactFilter([_KEY_PARAM]).install(_PACKAGE)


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
