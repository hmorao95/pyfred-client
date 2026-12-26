"""
This module provides the client and helpers for the St. Louis Fed's FRED and ALFRED API.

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

The session, the User-Agent, the timeout, the throttle, the retries and the
masking of the key come from :class:`wrapkit.client.BaseClient`.

Data source (a free API key is required):
    https://fred.stlouisfed.org/docs/api/fred/

Example:
    >>> from pyfred import FredClient
    >>> fred = FredClient()  # reads FRED_API_KEY
    >>> fred.search("consumer price index", max_results=10)
    >>> fred.observations(["GDP", "UNRATE"], start="2020", tidy=True)
    >>> fred.observations("GDP", realtime_start="1776-07-04", realtime_end="9999-12-31")
"""

from __future__ import annotations  # For postponed evaluation of annotations

from email.utils import parsedate_to_datetime  # For reading the HTTP Date header
from pathlib import Path  # For the paths of written files
from typing import (
    TYPE_CHECKING,  # For the type-checking guard
    Any,  # For loose JSON types
    Literal,  # For literal options and the as_polars overloads
    overload,  # For typing pandas and polars results apart
    override,  # For marking overridden base-client methods
)

import pandas as pd  # For the tabular data type returned throughout

# Shared plumbing of the wrappers (the client base, logging, frames, CLI).
from wrapkit.client import BaseClient  # For the shared HTTP client base
from wrapkit.frames import as_polars as _to_polars  # For converting results to polars
from wrapkit.http import (
    RateLimit,  # For FRED's rate limits
    RetryPolicy,  # For the retry policy base
)
from wrapkit.incremental import (
    SchemaChangeError,  # For explaining a stored file with other columns
    read_existing,  # For reading a stored extract
    select_new,  # For picking new and revised rows
    update_frame,  # For updating a stored CSV extract
)
from wrapkit.io import (
    frame_format,  # For telling Excel output by the file suffix
    write_frame,  # For writing a frame in the chosen format
)
from wrapkit.log import package_logger  # For the package logger

from pyfred.frames import (
    _days,  # For parsing day columns
    _held,  # For the series and the first date a CSV holds
    _join,  # For joining the look-back with the series added to a CSV
    _last_date,  # For the last stored date of a CSV
    _listing,  # For typed listing frames
    _observation_frame,  # For stacking observation rows into a frame
    _observation_rows,  # For turning observations into long rows
    _tidy,  # For the shared tidy shape
    _unit_label,  # For describing transformed units
)
from pyfred.queries import (
    _REALTIME,  # For the real-time column names
    UNITS,  # For the units transformations
    _choice,  # For checking coded options
    _ids,  # For normalising series ids
    _is_realtime,  # For telling real-time queries
    _observation_queries,  # For the observation query parameters
    _output_type,  # For checking the output type
    _raw_value,  # For rendering raw parameters
    _realtime_params,  # For the real-time period parameters
    _release_id,  # For checking release ids
    _span,  # For parsing pairs of date bounds
    _tag_list,  # For joining tag names
)

if TYPE_CHECKING:
    # Imported only for type checking; these names are used purely in annotations.
    import datetime as dt  # For annotating date arguments
    from collections.abc import (
        Iterable,  # For annotating id iterables
        Mapping,  # For annotating option mappings
        Sequence,  # For annotating parameter sequences
    )

    import polars as pl  # For annotating polars results
    import requests  # For annotating the session and responses
    from wrapkit.io import FrameFormat  # For annotating the output format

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
    """This class is a :class:`RetryPolicy` that waits out FRED's one-minute window on a 429."""

    def wait(
        self, attempt: int, status: int | None = None, retry_after: str | None = None
    ) -> float:
        """
        This method returns how long to wait after failed attempt ``attempt``.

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

# The first day Excel can show as a date.
_EXCEL_FIRST = pd.Timestamp("1900-01-01")

# The package logger. As a library it only emits records; the NullHandler keeps
# them silent until an application (or the CLI) attaches a handler.
_log = package_logger(_PACKAGE)


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #
class FredClient(BaseClient):
    """
    This class is the client for the FRED and ALFRED API of the Federal Reserve Bank of St. Louis.

    One instance describes, searches and browses series and reads their
    observations (current or as of past vintages) into typed DataFrames,
    paging for you. Network access (the session, closed by ``close()`` or a
    ``with`` block when the client created it), retries, the throttle and
    the API key are handled internally; every call goes to the API.

    Args:
        api_key (str | None): FRED API key (free, from
            https://fredaccount.stlouisfed.org/apikeys). Defaults to the
            ``FRED_API_KEY`` environment variable. It is sent as a query
            parameter, never logged and never quoted in an error. A client
            that replays a wrapkit snapshot needs none.
        timeout (float): Per-request timeout in seconds.
        requests_per_second (float | None): Rate of network requests.
            ``None`` (the default) or ``0`` means :data:`DEFAULT_RATE`, one
            request every 2 seconds (the API host's ``Crawl-delay``). Up to
            2 (FRED's documented 120 a minute, :data:`RATE_LIMIT`) is
            allowed; a faster rate raises ``RateLimitError``. The throttle
            cannot be turned off.
        max_retries (int): Retries after a 429/5xx answer or a dropped
            connection, with exponential back-off; a 429 waits a full minute.
        session (requests.Session | None): Optional pre-configured session;
            a User-Agent it sets is kept.
    """

    distribution = _DIST
    project_url = "https://github.com/hmorao95/pyfred-client"
    default_base_url = BASE_URL
    default_timeout = 60.0
    rate_limit = RATE_LIMIT
    # None or 0 means the polite default, never "no throttle" nor the ceiling.
    default_rate = DEFAULT_RATE
    # Shared by every client in the process: one budget per host.
    throttle_key = _RATE_KEY
    retry_policy = _FredRetryPolicy()
    logger = _log
    error_class = RuntimeError
    key_env = KEY_ENV
    # The key travels in this query parameter (API version 1): it is left out
    # of the request log line and masked in any log record or error.
    key_params = (_KEY_PARAM,)
    # A caller's session keeps a User-Agent of its own, as it always has; the
    # client's is sent otherwise.
    force_user_agent = False

    def __init__(
        self,
        api_key: str | None = None,
        timeout: float = 60.0,
        requests_per_second: float | None = None,
        max_retries: int = 4,
        session: requests.Session | None = None,
    ) -> None:
        """
        This method initialises the client; performs no network access.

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
            ValueError: If no API key is given or set in ``FRED_API_KEY``,
                unless the client replays a snapshot (and ``RateLimitError``,
                a ``ValueError``, if ``requests_per_second`` is faster than
                :data:`RATE_LIMIT`).
        """  # ruff: ignore[extraneous-docstring-exception] - raised by _resolve_key and the throttle, through BaseClient
        super().__init__(
            api_key=api_key,
            timeout=timeout,
            requests_per_second=requests_per_second,
            max_retries=max_retries,
            session=session,
        )
        # Per-process memo of series metadata, for the tidy units.
        self._meta: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    @override
    def _resolve_key(self, api_key: str | None) -> str | None:
        """
        This method returns the API key (``api_key``, else ``FRED_API_KEY``), stripped.

        Args:
            api_key (str | None): The ``api_key`` argument.

        Returns:
            str | None: The key; ``None`` only when a snapshot is replayed,
            which sends no request.

        Raises:
            ValueError: If there is no key (blank counts as none) and requests
                would be sent.
        """
        key = super()._resolve_key(api_key)
        if key is None and not self._replaying:
            msg = (
                f"No FRED API key: pass FredClient(api_key=...) or set the {KEY_ENV} "
                "environment variable. Keys are free: "
                "https://fredaccount.stlouisfed.org/apikeys"
            )
            raise ValueError(msg)
        return key

    @override
    def _check(self, resp: requests.Response, label: str) -> None:
        """
        This method turns an HTTP error answer into a short, keyless ``RuntimeError``.

        FRED's error answers can quote the key: the message is masked with
        :meth:`~wrapkit.client.BaseClient._mask`, as every message built
        from an answer is.

        Args:
            resp (requests.Response): The answer.
            label (str): Secret-free name of the request.

        Raises:
            RuntimeError: If the API answers with an HTTP error status.
        """
        if resp.status_code >= 400:  # ruff: ignore[magic-value-comparison] - HTTP error statuses
            msg = f"FRED API error (HTTP {resp.status_code}) for {label}: {_error_text(resp)}"
            raise RuntimeError(self._mask(msg))

    @override
    def _decode_json(self, resp: requests.Response, label: str) -> dict[str, Any]:
        """
        This method decodes a successful answer, which must be a JSON object.

        Args:
            resp (requests.Response): The answer.
            label (str): Secret-free name of the request, for errors.

        Returns:
            dict[str, Any]: The decoded object.

        Raises:
            RuntimeError: If the answer is not a JSON object, or is FRED's
                error object.
        """
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            msg = f"Unexpected answer for {label}: {resp.text.strip()[:200]}"
            raise RuntimeError(self._mask(msg))  # ruff: ignore[type-check-without-type-error] - a bad payload, not a bad argument
        if "error_message" in payload:
            msg = f"FRED API error for {label}: {payload['error_message']}"
            raise RuntimeError(self._mask(msg))
        return payload

    def _request(
        self, endpoint: str, params: Sequence[tuple[str, str]] = ()
    ) -> dict[str, Any]:
        """
        This method performs one GET below :data:`BASE_URL` and returns the decoded JSON.

        Calls the API through :meth:`~wrapkit.client.BaseClient._send`
        (retrying 429/5xx answers and dropped connections) and turns an error
        answer into a short message (:meth:`_check`, :meth:`_decode_json`).
        The key is added only to the request itself: the log lines and any
        error message are built without it.

        Args:
            endpoint (str): Path below the base URL, e.g. ``"series/observations"``.
            params (Sequence[tuple[str, str]]): Query parameters, without the
                key and ``file_type``.

        Returns:
            dict[str, Any]: The decoded JSON object.

        An error answer, or one that is not a JSON object, raises
        ``RuntimeError``; a transport failure (refused connection, timeout)
        re-raises the ``requests`` error with the key masked in its message
        and without the original chained to it.
        """
        query = [*params, ("file_type", "json"), (_KEY_PARAM, self._require_key())]
        resp = self._send("GET", endpoint, params=query)
        return self._decode_json(resp, endpoint)

    def _request_v2(
        self, endpoint: str, params: Sequence[tuple[str, str]] = ()
    ) -> tuple[dict[str, Any], pd.Timestamp | None]:
        """
        This method performs one GET below :data:`V2_URL` and returns the decoded JSON.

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
        resp = self._send(
            "GET",
            label,
            params=[*params, ("format", "json")],
            headers={"Authorization": f"Bearer {self._require_key()}"},
        )
        return self._decode_json(resp, label), _served_at(resp)

    def _paged(
        self,
        endpoint: str,
        params: Sequence[tuple[str, str]],
        field: str,
        page_size: int,
        max_rows: int | None = None,
    ) -> list[Any]:
        """
        This method reads every item of a list endpoint, one page of ``page_size`` at a time.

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
        This method calls any FRED endpoint and returns its decoded JSON answer.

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
        This method describes one or more series (one request per series).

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
        This method searches series by words in their title and notes, or by id.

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
        This method builds the filter and order parameters shared by the series lists.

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
        This method lists the dates on which a series was released or revised (ALFRED).

        Pass any of them back as ``vintage_dates`` to
        :meth:`observations` to read the series as it stood that day.

        Args:
            series_id (str): The series, one per call.
            realtime_start (str | dt.date | None): First vintage to list (all
                of them by default).
            realtime_end (str | dt.date | None): Last vintage to list.

        Returns:
            pd.DataFrame: Columns ``series_id`` and ``vintage_date``, oldest
            first.

        Raises:
            ValueError: If more than one series is given.
        """
        sid, *others = _ids(series_id)
        if others:
            msg = (
                f"vintage_dates takes one series, got {len(others) + 1}: "
                f"{', '.join([sid, *others])}. Call it once per series."
            )
            raise ValueError(msg)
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
        This method describes a category (``0`` is the root).

        Args:
            category_id (int): The category.

        Returns:
            pd.DataFrame: One row: ``category_id``, ``name``, ``parent_id``.
        """
        found = self._request("category", [("category_id", str(category_id))])
        return _listing(found.get("categories") or [], "category_id")

    def categories(self, parent_id: int = 0) -> pd.DataFrame:
        """
        This method lists the child categories of a category (the top level by default).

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
        This method lists the series in a category.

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
        This method lists every release of economic data (GDP, the employment situation, ...).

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
        This method describes one release.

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
        This method lists the series of a release.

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
        This method lists FRED tags (the labels series are filtered by).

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
        This method returns the unit of a series' values, fetching its metadata once.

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
        This method fetches the observations of one or more series, paging automatically.

        The default frame holds the API's rows, stacked: ``series_id``,
        ``date`` and ``value`` (float64; FRED's ``"."`` for a missing value
        becomes NaN), sorted by series and date. A real-time query (any of
        ``realtime_start``, ``realtime_end``, ``vintage_dates`` or an
        ``output_type`` of 2 to 4) adds ``realtime_start`` and
        ``realtime_end``: the real-time period during which each value was
        the published one (``realtime_end`` NaT for "still current"). Output
        types 2 and 3 come back one row per date and vintage, with the vintage
        day as both ends of the period.

        ``date`` is ``datetime64[ns]``, or ``datetime64[us]`` when a series
        begins before 1677 (``CPIUKA``), which nanoseconds cannot hold.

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
                Type 4 covers every release unless a real-time period or
                vintage dates are given; types 2 and 3 then cover only the
                vintage of today, FRED's default.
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
        This method puts an observation frame into the shared tidy shape.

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
        This method fetches the observations of every series of a release in bulk (API v2).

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
        This method reads every page of a release once, following the cursor.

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
        This method runs :meth:`observations` for a pandas result, ignoring ``as_polars``.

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
        This method fetches with :meth:`observations` and writes the result.

        Args:
            path (str | Path): Destination.
            fmt (FrameFormat): Output format.
            series_ids (str | Iterable[str]): The series.
            kwargs (Mapping[str, Any]): Further :meth:`observations` arguments.

        Returns:
            Path: The path written.
        """
        frame = self._fetch(series_ids, kwargs)
        written = _write_frame(frame, path, fmt)
        _log.info("Wrote %d rows to %s", len(frame), written)
        return written

    def to_csv(
        self, path: str | Path, series_ids: str | Iterable[str], **kwargs: Any
    ) -> Path:
        """
        This method fetches with :meth:`observations` and writes a CSV.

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
        This method fetches with :meth:`observations` and writes an Excel workbook (sheet ``data``).

        Excel has no dates before 1900: when a series begins earlier, the
        ``date`` column is written as ``YYYY-MM-DD`` text, with a warning in
        the log.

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
        This method fetches with :meth:`observations` and writes a Parquet file.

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
        This method fetches with :meth:`observations` and writes JSON records (ISO dates).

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
        This method returns the key, compared and date columns of an extract.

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
        This method fetches only the observations missing from an already-extracted set.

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

    @staticmethod
    def _windows(
        path: Path, ids: list[str], lookback_days: int
    ) -> list[tuple[list[str], str]]:
        """
        This method returns which series an update re-fetches from which day.

        Args:
            path (Path): The CSV to update.
            ids (list[str]): The series asked for.
            lookback_days (int): Days re-fetched before the last stored date.

        Returns:
            list[tuple[list[str], str]]: The series the CSV holds with the
            start of the look-back, then the others with the first date
            stored; empty when the CSV holds no observation.
        """
        last = _last_date(path)
        if last is None:
            return []
        # Projections (GDPPOT, FEDTARMD) carry future dates; counted from the
        # last of them, the look-back would leave out the years being revised.
        last = min(last, pd.Timestamp.now().normalize())
        start = (last - pd.Timedelta(days=lookback_days)).date().isoformat()
        held, first = _held(path)
        first = min(first, start)
        added = [i for i in ids if i not in held]
        if added:
            _log.info(
                "%s holds no rows of %s yet: fetching from %s",
                path,
                ", ".join(added),
                first,
            )
        groups = (([i for i in ids if i in held], start), (added, first))
        return [(group, day) for group, day in groups if group]

    def update_csv(
        self,
        path: str | Path,
        series_ids: str | Iterable[str],
        lookback_days: int = 730,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        This method incrementally updates a CSV with new and revised observations.

        On the first run the full extract is written. Later runs of a plain
        query re-fetch only from ``lookback_days`` (two years by default)
        before the last stored date of the series that lags most, since
        FRED's sources revise recent history. When every series runs into the
        future (projections such as ``GDPPOT`` or ``FEDTARMD``), the look-back
        is counted from today. A series the file does not hold yet is fetched
        from the first date stored; pass ``start`` for an earlier one. A
        real-time query is re-fetched whole, or from ``start`` if you pass it.
        The fresh rows are then upserted on the key (series and date;
        for a real-time query also ``realtime_start``): new rows are appended
        and changed values overwrite stale ones; stored history is kept. The
        update is wrapkit's ``update_frame``: the file is sorted by the key
        and has the same bytes on every run. Use the same options on every
        run: a stored file with other columns (the tidy shape against the
        default one, for example) raises
        ``wrapkit.incremental.SchemaChangeError``.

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

        Raises:
            SchemaChangeError: If the stored file has other columns.
        """
        path = Path(path)
        ids = _ids(series_ids)
        options = dict(kwargs)
        keys, values, dates = self._keys(options)
        windows = (
            []
            if "start" in options or _is_realtime(options)
            else self._windows(path, ids, lookback_days)
        )
        if windows:
            parts = [self._fetch(i, {**options, "start": day}) for i, day in windows]
            fresh = _join(parts, keys)
        else:
            fresh = self._fetch(ids, options)
        try:
            result = update_frame(
                path,
                fresh,
                keys,
                value_cols=values,
                number_cols=["value"],
                date_cols=dates,
            )
        except SchemaChangeError as exc:
            stored = pd.read_csv(path, nrows=0).columns
            msg = (
                f"{path} has the columns {', '.join(stored)}, but this request "
                f"gives {', '.join(fresh.columns)}. Use the tidy and real-time "
                "options the file was made with, or another file."
            )
            raise SchemaChangeError(msg) from exc
        if result.created:
            _log.info("Created %s with %d rows", path, result.rows)
        elif not result.written:
            _log.info("%s is already up to date", path)
        else:
            _log.info(
                "Upserted %d new/revised rows into %s (%d rows total)",
                len(result.changes),
                path,
                result.rows,
            )
        return result.changes


def _write_frame(
    frame: pd.DataFrame, path: str | Path, fmt: FrameFormat | None = None
) -> Path:
    """
    This function writes a frame; for Excel, a column with days before 1900 becomes text.

    Excel has no dates before 1900. Such a day would be stored as a negative
    number, which Excel shows as ``#####``.

    Args:
        frame (pd.DataFrame): The data.
        path (str | Path): Destination.
        fmt (FrameFormat | None): Output format; by the file suffix when
            ``None``.

    Returns:
        Path: The path written.
    """
    if (fmt or frame_format(path)) == "excel":
        days = frame.select_dtypes("datetime")
        early = [str(c) for c in days if days[c].lt(_EXCEL_FIRST).any()]
        if early:
            text = {c: days[c].dt.strftime("%Y-%m-%d") for c in early}
            frame = frame.assign(**text)
            _log.warning(
                "Excel has no dates before 1900: wrote %s to %s as YYYY-MM-DD text",
                ", ".join(early),
                path,
            )
    return write_frame(frame, path, fmt)


def _error_text(resp: requests.Response) -> str:
    """
    This function extracts a short error message from a FRED error answer.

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


def _served_at(resp: requests.Response) -> pd.Timestamp | None:
    """
    This function reads the server's time of an answer from its ``Date`` header.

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
    This function reads a flag that FRED may send as a JSON boolean or as text.

    Args:
        value (object): ``True``, ``"true"``, ``False``, ``"false"`` or ``None``.

    Returns:
        bool: Whether the flag is set.
    """
    return value is True or str(value).strip().lower() == "true"
