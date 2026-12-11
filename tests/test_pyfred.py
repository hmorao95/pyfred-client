"""Unit tests for :mod:`pyfred`.

The tests never touch the network: a small in-memory FRED service answers the
client from fixtures modelled on the examples of the FRED API documentation
(``tests/fixtures``; values are illustrative, ``"."`` rows were added to cover
missing values, and the missing-key error is the one the API answered live).
It is fed to the client by monkeypatching :meth:`FredClient._request` (the
single HTTP choke point), or a fake ``requests.Session`` is put underneath it.
"""

from __future__ import annotations

import builtins
import copy
import json
import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import fire
import pandas as pd
import polars as pl
import pytest
import requests

from pyfred import (
    DEFAULT_RATE,
    EARLIEST,
    KEY_ENV,
    LATEST,
    RATE_LIMIT,
    UNITS,
    FredClient,
    RateLimitError,
    core,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

FIXTURES = Path(__file__).parent / "fixtures"

# A fake key: 32 lower-case letters and digits, like a real one.
FAKE_KEY = "0123456789abcdef0123456789abcdef"


def _load(name: str) -> Any:
    """Read one fixture."""
    return json.loads((FIXTURES / name).read_text("utf-8"))


# --------------------------------------------------------------------------- #
# A fake FRED service
# --------------------------------------------------------------------------- #
_LISTS = {
    "series/search": ("search_monetary.json", "seriess"),
    "category/series": ("search_monetary.json", "seriess"),
    "release/series": ("search_monetary.json", "seriess"),
    "series/vintagedates": ("vintagedates_gnpca.json", "vintage_dates"),
    "releases": ("releases.json", "releases"),
    "tags": ("tags.json", "tags"),
}


def _series_meta(series_id: str, units: str) -> dict[str, Any]:
    """The documented GNPCA metadata, renamed."""
    answer = _load("series_gnpca.json")
    answer["seriess"][0].update(id=series_id, units=units)
    return cast("dict[str, Any]", answer)


class FakeFred:
    """An in-memory stand-in for the FRED API."""

    def __init__(self) -> None:
        """Set up the fake."""
        self.series = {
            "GNPCA": _load("series_gnpca.json"),
            "GDP": _series_meta("GDP", "Billions of Dollars"),
        }
        plain = _load("observations_gnpca.json")["observations"]
        self.observations: dict[str, list[dict[str, Any]]] = {
            "GNPCA": plain,
            "GDP": copy.deepcopy(plain),
        }
        self.vintages = _load("observations_gdp_vintages.json")["observations"]
        self.by_vintage = _load("observations_gdp_by_vintage.json")["observations"]
        self.calls: list[tuple[str, dict[str, str]]] = []

    def observation_calls(self) -> list[dict[str, str]]:
        """The parameters of the observation requests so far."""
        return [p for e, p in self.calls if e == "series/observations"]

    def request(self, endpoint: str, params: Any = ()) -> dict[str, Any]:
        """Answer one request like the API would."""
        query = dict(params)
        self.calls.append((endpoint, query))
        if endpoint == "series":
            sid = query["series_id"]
            if sid not in self.series:
                msg = "FRED API error (HTTP 400) for series: Bad Request.  The series does not exist."
                raise RuntimeError(msg)
            return copy.deepcopy(self.series[sid])
        if endpoint == "series/observations":
            return self._observations(query)
        if endpoint in _LISTS:
            name, field = _LISTS[endpoint]
            return self._page(_load(name), field, query)
        unpaged: dict[str, Callable[[], Any]] = {
            "category": lambda: _load("category_125.json"),
            "category/children": lambda: _load("category_children_13.json"),
            "release": lambda: {"releases": _load("releases.json")["releases"][1:]},
        }
        if endpoint in unpaged:
            return cast("dict[str, Any]", unpaged[endpoint]())
        return {"endpoint": endpoint, "params": query}

    def _observations(self, query: dict[str, str]) -> dict[str, Any]:
        """Answer an observation request, filtered by observation date."""
        if query.get("output_type") in {"2", "3"}:
            rows = self.by_vintage
        elif {"realtime_start", "realtime_end", "vintage_dates"} & set(query):
            rows = self.vintages
        else:
            rows = self.observations[query["series_id"]]
        lower = query.get("observation_start", "0000")
        upper = query.get("observation_end", "9999")
        kept = [r for r in rows if lower <= r["date"] <= upper]
        return self._page({"observations": kept}, "observations", query)

    @staticmethod
    def _page(
        answer: dict[str, Any], field: str, query: dict[str, str]
    ) -> dict[str, Any]:
        """Cut one page out of a list answer."""
        items = answer[field]
        offset, limit = int(query.get("offset", 0)), int(query.get("limit", 1000))
        return {
            **answer,
            "count": len(items),
            "offset": offset,
            "limit": limit,
            field: copy.deepcopy(items[offset : offset + limit]),
        }


@pytest.fixture(autouse=True)
def _close_cli_log_handlers() -> Iterator[None]:
    """Remove the handlers a CLI run attached, so no log file stays open."""
    yield
    logger = logging.getLogger("pyfred")
    for handler in list(logger.handlers):
        if getattr(handler, core._CLI_HANDLER_FLAG, False):
            logger.removeHandler(handler)
            handler.close()
    logger.setLevel(logging.NOTSET)


@pytest.fixture(autouse=True)
def _fake_key(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put a fake key in the environment (except for the live test)."""
    if request.node.get_closest_marker("live") is None:
        monkeypatch.setenv(KEY_ENV, FAKE_KEY)


@pytest.fixture
def fake() -> FakeFred:
    """The fake FRED service behind the ``client`` fixture."""
    return FakeFred()


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, fake: FakeFred) -> FredClient:
    """A client answered by the fake service."""
    monkeypatch.setattr(
        FredClient,
        "_request",
        lambda self, endpoint, params=(): fake.request(endpoint, params),
    )
    return FredClient(requests_per_second=None)


# --------------------------------------------------------------------------- #
# Arguments
# --------------------------------------------------------------------------- #
def test_ids_and_lists() -> None:
    """Ids are split, upper-cased and deduplicated; tags keep their blanks."""
    assert core._ids("gdp, unrate;GDP") == ["GDP", "UNRATE"]
    assert core._ids(["dgs10", "dgs2"]) == ["DGS10", "DGS2"]
    assert core._texts(10) == ["10"]
    with pytest.raises(ValueError, match="No series id"):
        core._ids(" ")
    assert core._tag_list("usa; interest rate") == "usa;interest rate"
    assert core._tag_list(["usa", "m2"]) == "usa;m2"
    assert core._tag_list(None) is None
    assert core._tag_list(";") is None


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
    """Dates and periods become ISO days; an end covers its whole period."""
    assert core._day(value, end=end) == expected


def test_day_and_span_errors() -> None:
    """Bad dates and reversed bounds are refused."""
    with pytest.raises(ValueError, match="Cannot parse date '2024-02-30'"):
        core._day("2024-02-30")
    with pytest.raises(ValueError, match="Cannot parse period"):
        core._day("someday")
    with pytest.raises(ValueError, match="Observation start"):
        core._span("2024-02", "2024-01", "Observation")


def test_choices() -> None:
    """Coded options are checked against the documented codes."""
    assert core._choice("units", " PCH ", UNITS) == "pch"
    assert core._choice("units", None, UNITS) is None
    with pytest.raises(ValueError, match="Unknown units 'pct'"):
        core._choice("units", "pct", UNITS)
    assert core._output_type("2") == 2
    assert core._output_type(None) is None
    for bad in (5, "x"):
        with pytest.raises(ValueError, match="Unknown output_type"):
            core._output_type(bad)


def test_vintages() -> None:
    """Vintage dates are parsed, sorted and deduplicated."""
    assert core._vintages("2020-02-01,2019-01-01, 2020-02-01") == [
        "2019-01-01",
        "2020-02-01",
    ]
    assert core._vintages(pd.Timestamp("2021-05-05")) == ["2021-05-05"]
    assert core._vintages([pd.Timestamp("2021-05-05").date(), "2020"]) == [
        "2020-01-01",
        "2021-05-05",
    ]
    with pytest.raises(ValueError, match="vintage_dates is empty"):
        core._vintages("")


def test_is_realtime() -> None:
    """Real-time mode follows the real-time options."""
    assert not core._is_realtime({})
    assert not core._is_realtime({"output_type": 1, "units": "pch"})
    assert core._is_realtime({"output_type": "4"})
    assert core._is_realtime({"vintage_dates": "2020-01-01"})
    assert core._is_realtime({"realtime_end": LATEST})


# --------------------------------------------------------------------------- #
# Observations
# --------------------------------------------------------------------------- #
def test_observations_frame(client: FredClient, fake: FakeFred) -> None:
    """The default frame: series, date and float values; '.' is NaN."""
    frame = client.observations("gnpca", "1929", "1932")
    assert list(frame.columns) == ["series_id", "date", "value"]
    assert frame["date"].dtype == "datetime64[ns]"
    assert frame["value"].dtype == "float64"
    assert str(frame["series_id"].dtype) == "string"
    assert list(frame["date"].dt.year) == [1929, 1930, 1931, 1932]
    assert frame["value"].iloc[0] == pytest.approx(1065.9)
    assert pd.isna(frame["value"].iloc[-1])
    params = fake.observation_calls()[0]
    assert params == {
        "series_id": "GNPCA",
        "observation_start": "1929-01-01",
        "observation_end": "1932-12-31",
        "limit": "100000",
        "offset": "0",
    }


def test_observations_several_series_sorted(client: FredClient, fake: FakeFred) -> None:
    """One request per series; rows sorted by series and date."""
    frame = client.observations(["GNPCA", "GDP"])
    assert list(dict.fromkeys(frame["series_id"])) == ["GDP", "GNPCA"]
    assert [p["series_id"] for p in fake.observation_calls()] == ["GNPCA", "GDP"]
    assert frame.groupby("series_id")["date"].is_monotonic_increasing.all()


def test_observations_transformations(client: FredClient, fake: FakeFred) -> None:
    """Units, frequency and aggregation are checked and passed on."""
    client.observations("GNPCA", units="PC1", frequency="A", aggregation_method="eop")
    params = fake.observation_calls()[-1]
    assert params["units"] == "pc1"
    assert params["frequency"] == "a"
    assert params["aggregation_method"] == "eop"
    with pytest.raises(ValueError, match="Unknown frequency 'hourly'"):
        client.observations("GNPCA", frequency="hourly")
    with pytest.raises(ValueError, match="aggregation_method needs a frequency"):
        client.observations("GNPCA", aggregation_method="sum")
    with pytest.raises(ValueError, match="Unknown aggregation_method"):
        client.observations("GNPCA", frequency="a", aggregation_method="median")


def test_observations_realtime(client: FredClient, fake: FakeFred) -> None:
    """A real-time query keeps the real-time period; 9999-12-31 is NaT."""
    frame = client.observations("GDP", realtime_start=EARLIEST, realtime_end=LATEST)
    assert list(frame.columns) == [
        "series_id",
        "date",
        "realtime_start",
        "realtime_end",
        "value",
    ]
    assert frame["realtime_end"].dtype == "datetime64[ns]"
    first_quarter = frame[frame["date"] == pd.Timestamp("2013-01-01")]
    assert list(first_quarter["value"]) == [15965.6, 15984.1, 15963.4]
    assert pd.isna(first_quarter["realtime_end"].iloc[-1])  # still current
    assert frame["realtime_start"].min() == pd.Timestamp(EARLIEST)
    params = fake.observation_calls()[-1]
    assert params["realtime_start"] == EARLIEST
    assert params["realtime_end"] == LATEST
    # Initial releases only: real-time columns, output_type passed on.
    first = client.observations("GDP", output_type=4)
    assert "realtime_start" in first.columns
    assert fake.observation_calls()[-1]["output_type"] == "4"


def test_observations_vintage_dates(client: FredClient, fake: FakeFred) -> None:
    """Vintage dates are sent 2,000 at a time and exclude a real-time period."""
    days = pd.date_range("2000-01-01", periods=2_500).strftime("%Y-%m-%d")
    frame = client.observations("GDP", vintage_dates=list(days))
    calls = fake.observation_calls()
    assert [len(c["vintage_dates"].split(",")) for c in calls] == [2000, 500]
    assert calls[1]["vintage_dates"].startswith("2005-06-23,")
    assert len(frame) == 10  # the fake answers the same rows per chunk
    client.observations("GDP", vintage_dates="2013-06-26")
    assert fake.observation_calls()[-1]["vintage_dates"] == "2013-06-26"
    with pytest.raises(ValueError, match="either vintage_dates or a real-time"):
        client.observations("GDP", vintage_dates="2013-06-26", realtime_end=LATEST)


def test_observations_by_vintage(client: FredClient) -> None:
    """Output type 2 becomes one row per date and vintage."""
    frame = client.observations("GDP", output_type=2)
    assert len(frame) == 4
    assert list(frame["realtime_start"].dt.strftime("%Y-%m-%d")) == [
        "2013-06-26",
        "2013-07-31",
        "2013-06-26",
        "2013-07-31",
    ]
    assert (frame["realtime_start"] == frame["realtime_end"]).all()
    assert frame["value"].isna().sum() == 1


def test_observation_rows_with_leading_digit() -> None:
    """A series id that starts with a digit gets a leading underscore."""
    rows = core._observation_rows(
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


def test_observations_empty(client: FredClient, fake: FakeFred) -> None:
    """No observations give an empty frame with the columns and dtypes."""
    fake.observations["GNPCA"] = []
    frame = client.observations("GNPCA")
    assert frame.empty
    assert list(frame.columns) == ["series_id", "date", "value"]
    assert frame["value"].dtype == "float64"
    tidy = client.observations("GNPCA", tidy=True)
    assert list(tidy.columns) == ["date", "series_id", "value", "unit"]


def test_observations_page(
    client: FredClient, fake: FakeFred, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Long answers are paged by offset until the count is reached."""
    monkeypatch.setattr(core, "_OBSERVATION_PAGE", 2)
    frame = client.observations("GNPCA")
    assert len(frame) == 5
    assert [c["offset"] for c in fake.observation_calls()] == ["0", "2", "4"]


def test_tidy_shape_and_units(client: FredClient, fake: FakeFred) -> None:
    """The tidy shape takes its unit from the series metadata, once."""
    tidy = client.observations(["GNPCA", "GDP"], tidy=True)
    assert list(tidy.columns) == ["date", "series_id", "value", "unit"]
    units = dict(zip(tidy["series_id"], tidy["unit"], strict=False))
    assert units == {
        "GDP": "Billions of Dollars",
        "GNPCA": "Billions of Chained 2009 Dollars",
    }
    client.observations("GDP", units="pch", tidy=True)
    series_calls = [p["series_id"] for e, p in fake.calls if e == "series"]
    assert sorted(series_calls) == ["GDP", "GNPCA"]  # memoised
    pch = client.observations("GDP", units="pch", tidy=True)
    assert set(pch["unit"]) == {"Percent Change (Billions of Dollars)"}
    log = client.observations("GDP", units="log", tidy=True)
    assert set(log["unit"]) == {"Natural Log (Billions of Dollars)"}
    assert core._unit_label(None, "pch") == "Percent Change"


def test_tidy_realtime_keeps_days(client: FredClient) -> None:
    """In the tidy shape the real-time columns stay days."""
    tidy = client.observations("GDP", realtime_start=EARLIEST, tidy=True)
    assert list(tidy.columns) == [
        "date",
        "series_id",
        "realtime_start",
        "realtime_end",
        "value",
        "unit",
    ]
    assert tidy["realtime_start"].dtype == "datetime64[ns]"
    assert tidy["realtime_end"].isna().sum() == 2


def test_tidy_unknown_series_unit(client: FredClient, fake: FakeFred) -> None:
    """A series whose metadata is empty gets no unit."""
    fake.series["GDP"] = {"seriess": []}
    tidy = client.observations("GDP", tidy=True)
    assert tidy["unit"].isna().all()


def test_polars_output(client: FredClient) -> None:
    """Polars output, wide or tidy."""
    frame = client.observations("GNPCA", as_polars=True)
    assert isinstance(frame, pl.DataFrame)
    assert frame.columns == ["series_id", "date", "value"]
    assert client.observations("GNPCA", tidy=True, as_polars=True).height == 5


def test_polars_missing_gives_hint(
    client: FredClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without polars the error names the extra to install."""
    real_import = builtins.__import__

    def no_polars(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "polars":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "polars", raising=False)
    monkeypatch.setattr(builtins, "__import__", no_polars)
    with pytest.raises(ImportError, match=r"pyfred-client\[polars\]"):
        client.observations("GNPCA", as_polars=True)


# --------------------------------------------------------------------------- #
# Metadata and browsing
# --------------------------------------------------------------------------- #
def test_series_metadata(client: FredClient, fake: FakeFred) -> None:
    """Series metadata is typed; last_updated is UTC."""
    meta = client.series("GNPCA,GDP")
    assert list(meta["series_id"]) == ["GNPCA", "GDP"]
    row = meta.iloc[0]
    assert row["title"] == "Real Gross National Product"
    assert row["observation_start"] == pd.Timestamp("1929-01-01")
    assert row["last_updated"] == pd.Timestamp("2013-07-31 14:26:16", tz="UTC")
    assert str(meta["popularity"].dtype) == "Int64"
    # As of a real-time period: passed on, not memoised for the units.
    client.series("GDP", realtime_start="2013-01-01")
    assert fake.calls[-1] == (
        "series",
        {"series_id": "GDP", "realtime_start": "2013-01-01"},
    )
    with pytest.raises(RuntimeError, match="does not exist"):
        client.series("NOPE")


def test_search(client: FredClient, fake: FakeFred) -> None:
    """Search passes its filters and pages up to max_results."""
    found = client.search(
        "monetary services",
        tags="usa; m2",
        exclude_tags=["discontinued"],
        filter_variable="frequency",
        filter_value="Monthly",
        order_by="popularity",
        sort_order="desc",
        max_results=2,
    )
    assert list(found["series_id"]) == ["MSIM2", "MSIALLP"]
    assert found["group_popularity"].iloc[0] == 33
    endpoint, params = fake.calls[-1]
    assert endpoint == "series/search"
    assert params == {
        "search_text": "monetary services",
        "search_type": "full_text",
        "tag_names": "usa;m2",
        "exclude_tag_names": "discontinued",
        "filter_variable": "frequency",
        "filter_value": "Monthly",
        "order_by": "popularity",
        "sort_order": "desc",
        "limit": "2",
        "offset": "0",
    }
    assert len(client.search("money", max_results=None)) == 3
    with pytest.raises(ValueError, match="filter_variable and filter_value together"):
        client.search("money", filter_variable="units")


def test_vintage_dates(client: FredClient, fake: FakeFred) -> None:
    """Vintage dates come back as days."""
    frame = client.vintage_dates("gnpca", realtime_end="1960")
    assert list(frame.columns) == ["series_id", "vintage_date"]
    assert frame["vintage_date"].iloc[0] == pd.Timestamp("1958-12-21")
    assert set(frame["series_id"]) == {"GNPCA"}
    assert fake.calls[-1][1]["realtime_end"] == "1960-12-31"
    assert fake.calls[-1][1]["limit"] == "10000"


def test_categories_releases_tags(client: FredClient, fake: FakeFred) -> None:
    """Categories, releases and tags are listed and typed."""
    assert client.category(125).to_dict("records") == [
        {"category_id": 125, "name": "Trade Balance", "parent_id": 13}
    ]
    children = client.categories(13)
    assert list(children["category_id"])[:2] == [16, 17]
    assert fake.calls[-1] == ("category/children", {"category_id": "13"})
    in_category = client.category_series(125, tags="usa", max_results=1)
    assert list(in_category["series_id"]) == ["MSIM2"]
    releases = client.releases()
    assert list(releases["release_id"]) == [9, 53]
    assert bool(releases["press_release"].iloc[0])
    assert client.release(53)["name"].iloc[0] == "Gross Domestic Product"
    in_release = client.release_series(53, order_by="title")
    assert len(in_release) == 3
    assert fake.calls[-1][1]["order_by"] == "title"
    tags = client.tags("country", tag_group_id="geot", tag_names="nation;nsa")
    assert list(tags["name"]) == ["nation", "nsa"]
    assert tags["created"].iloc[0] == pd.Timestamp("2012-02-27 16:18:19", tz="UTC")
    assert fake.calls[-1][1]["tag_names"] == "nation;nsa"


def test_raw(client: FredClient, fake: FakeFred) -> None:
    """Any endpoint can be called; the client owns the key and format."""
    answer = client.raw("/fred/release/dates", release_id=53, limit=5)
    assert answer == {
        "endpoint": "release/dates",
        "params": {"release_id": "53", "limit": "5"},
    }
    with pytest.raises(ValueError, match="sets api_key and file_type"):
        client.raw("series", api_key="x")


def test_raw_joins_lists(client: FredClient) -> None:
    """List values are joined as FRED expects, not sent as Python reprs."""
    answer = client.raw(
        "tags/series",
        tag_names=["usa", "m2"],
        exclude_tag_names=("nsa",),
        vintage_dates=["2013-06-26", "2013-07-31"],
    )
    assert answer["params"] == {
        "tag_names": "usa;m2",
        "exclude_tag_names": "nsa",
        "vintage_dates": "2013-06-26,2013-07-31",
    }


def test_paged_rejects_bad_payload(
    client: FredClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A list field that is not a list is an error."""
    monkeypatch.setattr(
        FredClient, "_request", lambda self, endpoint, params=(): {"seriess": "oops"}
    )
    with pytest.raises(RuntimeError, match="seriess is not a list"):
        client.search("x")


# --------------------------------------------------------------------------- #
# HTTP layer and the key
# --------------------------------------------------------------------------- #
class FakeResponse:
    """A minimal stand-in for :class:`requests.Response`."""

    def __init__(self, status: int, body: Any = None, text: str = "") -> None:
        """Set up the fake."""
        self.status_code = status
        self._body = body
        self.text = text if body is None else json.dumps(body)
        self.reason = "Reason"
        self.headers: dict[str, str] = {}

    def json(self) -> Any:
        """Return the decoded body, or fail like a non-JSON answer."""
        if self._body is None:
            msg = "not JSON"
            raise ValueError(msg)
        return self._body


class FakeSession:
    """Answers GETs from a queue of responses (or errors) and records the calls."""

    def __init__(self, *responses: FakeResponse | Exception) -> None:
        """Set up the fake."""
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {}

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        """Return (or raise) the next queued response."""
        self.calls.append({"url": url, **kwargs})
        answer = self.responses.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _session_client(session: FakeSession, **kwargs: Any) -> FredClient:
    """Build a client on a fake session, at the default rate (sleeps are faked)."""
    kwargs.setdefault("requests_per_second", None)
    return FredClient(session=cast("requests.Session", session), **kwargs)


def test_request_sends_key_and_always_calls_the_api() -> None:
    """The key goes only into the request; a repeat call asks the API again."""
    session = FakeSession(
        FakeResponse(200, {"seriess": []}), FakeResponse(200, {"seriess": []})
    )
    fred = _session_client(session)
    assert fred._request("series", [("series_id", "GDP")]) == {"seriess": []}
    call = session.calls[0]
    assert call["url"] == "https://api.stlouisfed.org/fred/series"
    assert call["params"] == [
        ("series_id", "GDP"),
        ("file_type", "json"),
        ("api_key", FAKE_KEY),
    ]
    # Nothing is stored between calls: the same request goes out again.
    assert fred._request("series", [("series_id", "GDP")]) == {"seriess": []}
    assert len(session.calls) == 2
    assert not hasattr(fred, "cache_dir")


def test_default_session_and_repr() -> None:
    """Default session and a repr without the key."""
    fred = FredClient()
    assert repr(fred) == "FredClient(api_key=set)"
    assert "pyfred-client" in str(fred.session.headers["User-Agent"])
    assert repr(fred).endswith("api_key=set)")
    assert FAKE_KEY not in repr(fred)


def test_missing_key_is_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a key the client refuses to start and says how to get one."""
    monkeypatch.delenv(KEY_ENV)
    with pytest.raises(ValueError, match=r"No FRED API key.*FRED_API_KEY.*apikeys"):
        FredClient()
    with pytest.raises(ValueError, match="No FRED API key"):
        FredClient(api_key="  ")
    assert FredClient(api_key=f" {FAKE_KEY} ")._api_key == FAKE_KEY


def test_key_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    """Log lines are built without the key; the filter masks any that quote it."""
    session = FakeSession(FakeResponse(200, {"ok": 1}))
    fred = _session_client(session)
    with caplog.at_level(logging.DEBUG):
        fred._request("series", [("series_id", "GDP")])
        # As urllib3 logs a request URL, and a careless line in the package.
        logging.getLogger("urllib3.connectionpool").debug(
            "GET /fred/series?series_id=GDP&api_key=%s HTTP/1.1", FAKE_KEY
        )
        logging.getLogger("pyfred").warning("leak %s", FAKE_KEY)
    assert "GET series series_id=GDP&file_type=json" in caplog.text
    assert FAKE_KEY not in caplog.text
    assert "api_key=***" in caplog.text
    assert "leak ***" in caplog.text


def test_error_answers_are_short_and_keyless() -> None:
    """Error answers become short messages without the key."""
    echo = {"error_code": 400, "error_message": f"Bad Request.  Bad key {FAKE_KEY}."}
    session = FakeSession(
        FakeResponse(400, _load("error_no_key.json")),
        FakeResponse(400, echo),
        FakeResponse(404, None, "<html>Not found</html>"),
        FakeResponse(403, None, ""),
        FakeResponse(400, ["odd"]),
        FakeResponse(200, None, "not json"),
        FakeResponse(200, [1, 2]),
        FakeResponse(200, {"error_code": 400, "error_message": "Odd."}),
    )
    fred = _session_client(session)
    with pytest.raises(
        RuntimeError,
        match=r"HTTP 400\) for series: Bad Request\. Variable api_key is not set\.",
    ):
        fred._request("series")
    with pytest.raises(RuntimeError) as excinfo:
        fred._request("series")
    assert FAKE_KEY not in str(excinfo.value)
    assert "Bad key ***" in str(excinfo.value)
    with pytest.raises(RuntimeError, match="<html>Not found</html>"):
        fred._request("series")
    with pytest.raises(RuntimeError, match=r"HTTP 403.*Reason"):
        fred._request("series")
    with pytest.raises(RuntimeError, match=r"\['odd'\]"):
        fred._request("series")
    with pytest.raises(RuntimeError, match="Unexpected answer for series: not json"):
        fred._request("series")
    with pytest.raises(RuntimeError, match="Unexpected answer"):
        fred._request("series")
    with pytest.raises(RuntimeError, match=r"FRED API error for series: Odd\.$"):
        fred._request("series")


def test_transport_errors_are_keyless(monkeypatch: pytest.MonkeyPatch) -> None:
    """A transport error keeps its type but loses the key, and its original."""
    monkeypatch.setattr("wrapkit.http.time.sleep", lambda _s: None)
    url = f"/fred/series?series_id=GDP&file_type=json&api_key={FAKE_KEY}"
    session = FakeSession(
        requests.ConnectionError(f"Max retries exceeded with url: {url}"),
        requests.exceptions.InvalidURL(f"bad url {url}"),
    )
    fred = _session_client(session, max_retries=0)
    with pytest.raises(requests.ConnectionError) as excinfo:
        fred._request("series", [("series_id", "GDP")])
    assert FAKE_KEY not in str(excinfo.value)
    assert "api_key=***" in str(excinfo.value)
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__
    with pytest.raises(requests.exceptions.InvalidURL, match=r"api_key=\*\*\*$"):
        fred._request("series")


def test_retries_on_server_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 503 is retried."""
    monkeypatch.setattr("wrapkit.http.time.sleep", lambda _s: None)
    session = FakeSession(
        FakeResponse(503, {"error_code": 503, "error_message": "busy"}),
        FakeResponse(200, {"ok": 1}),
    )
    fred = _session_client(session, max_retries=2)
    assert fred._request("series") == {"ok": 1}
    assert len(session.calls) == 2


# --------------------------------------------------------------------------- #
# Request limit
# --------------------------------------------------------------------------- #
def test_rate_limit_is_freds() -> None:
    """The ceiling is FRED's own: 120 a minute (v1), 2 a second (v2)."""
    assert RATE_LIMIT.per_minute == 120
    assert RATE_LIMIT.interval == pytest.approx(0.5)
    assert "errors.html" in RATE_LIMIT.source
    assert "v2/errors.html" in RATE_LIMIT.source


def test_default_rate_is_the_crawl_delay() -> None:
    """By default one request every 2 seconds, under the shared ceiling."""
    assert pytest.approx(2.0) == 1 / DEFAULT_RATE
    fred = FredClient()
    assert fred._throttle.limit is RATE_LIMIT
    assert fred._throttle.interval == pytest.approx(2.0)


@pytest.mark.parametrize("rate", [None, 0])
def test_throttle_cannot_be_disabled(rate: float | None) -> None:
    """``None`` and ``0`` mean the default rate, not no throttle."""
    assert FredClient(requests_per_second=rate)._throttle.interval == pytest.approx(2.0)


def test_opt_into_the_api_limit_but_not_beyond() -> None:
    """Any rate up to 2 a second is kept; a faster one is refused."""
    assert FredClient(requests_per_second=0.25)._throttle.interval == pytest.approx(4.0)
    assert FredClient(requests_per_second=1.5)._throttle.interval == pytest.approx(
        1 / 1.5
    )
    assert FredClient(requests_per_second=2)._throttle.interval == pytest.approx(0.5)
    with pytest.raises(RateLimitError, match="exceeds the provider's limit"):
        FredClient(requests_per_second=2.5)
    with pytest.raises(ValueError, match="120 requests"):
        FredClient(requests_per_second=10)


def test_the_api_limit_paces_requests(sleeps: list[float]) -> None:
    """At the opted-in limit, requests go out every half second."""
    session = FakeSession(*(FakeResponse(200, {"n": n}) for n in range(3)))
    fred = _session_client(session, requests_per_second=2)
    for _ in range(3):
        fred._request("series")
    assert len(sleeps) == 2
    assert all(0.4 < s <= 0.5 for s in sleeps)


def test_every_request_waits_its_turn(sleeps: list[float]) -> None:
    """Each request after the first waits its turn, a repeated one included."""
    session = FakeSession(*(FakeResponse(200, {"n": n}) for n in range(4)))
    fred = _session_client(session)
    for n in range(3):
        assert fred._request("series", [("series_id", f"S{n}")]) == {"n": n}
    assert len(sleeps) == 2
    assert all(1.9 < s <= 2.0 for s in sleeps)
    assert fred._request("series", [("series_id", "S0")]) == {"n": 3}
    assert len(sleeps) == 3
    assert len(session.calls) == 4


def test_pages_wait_their_turn(sleeps: list[float]) -> None:
    """Every page of a paged listing passes the throttle."""
    session = FakeSession(
        FakeResponse(200, {"count": 5, "seriess": [{"id": "A"}, {"id": "B"}]}),
        FakeResponse(200, {"count": 5, "seriess": [{"id": "C"}, {"id": "D"}]}),
        FakeResponse(200, {"count": 5, "seriess": [{"id": "E"}]}),
    )
    fred = _session_client(session)
    items = fred._paged("series/search", [("search_text", "x")], "seriess", 2)
    assert [item["id"] for item in items] == ["A", "B", "C", "D", "E"]
    assert len(session.calls) == 3
    assert len(sleeps) == 2
    assert all(s > 1.9 for s in sleeps)


def test_clients_share_one_budget(sleeps: list[float]) -> None:
    """A second client's first request waits on the first client's request."""
    first = _session_client(FakeSession(FakeResponse(200, {"ok": 1})))
    second = _session_client(FakeSession(FakeResponse(200, {"ok": 2})))
    first._request("series")
    second._request("series")
    assert len(sleeps) == 1
    assert sleeps[0] > 1.9


def test_retries_wait_on_the_throttle(sleeps: list[float]) -> None:
    """A retry backs off, then still waits its turn at the throttle."""
    session = FakeSession(
        FakeResponse(503, {"error_code": 503, "error_message": "busy"}),
        FakeResponse(200, {"ok": 1}),
    )
    fred = _session_client(session, max_retries=1)
    assert fred._request("series") == {"ok": 1}
    backoff, turn = sleeps
    assert backoff < 2.0
    assert 1.9 < turn <= 2.0


def test_a_429_waits_a_full_minute(sleeps: list[float]) -> None:
    """FRED sends no Retry-After; a 429 is retried only in a fresh minute."""
    session = FakeSession(
        FakeResponse(429, {"error_code": 429, "error_message": "Too Many Requests."}),
        FakeResponse(200, {"ok": 1}),
    )
    fred = _session_client(session, max_retries=1)
    assert fred._request("series") == {"ok": 1}
    assert sleeps[0] == pytest.approx(60.0)
    policy = core._FredRetryPolicy()
    assert policy.wait(4, 429) == pytest.approx(60.0)
    assert policy.wait(1, 429, "90") == pytest.approx(90.0)
    assert policy.wait(1, 503) < 2.0


# --------------------------------------------------------------------------- #
# Whole releases (API version 2)
# --------------------------------------------------------------------------- #
# Pages modelled on the documented example of v2/release/observations and a
# live answer for release 53 (December 2026): one object per series with its
# metadata and observations, a series cut by a page boundary appearing on both
# pages, ``has_more`` as a JSON boolean and ``next_cursor`` as "<id>,<date>".
_SERVED = "Fri, 11 Dec 2026 12:00:00 GMT"


def _v2_series(
    series_id: str,
    rows: list[tuple[str, str]],
    units: str = "Billions of Dollars",
    updated: str = "2026-09-30T12:59:40Z",
) -> dict[str, Any]:
    """One series object of a v2 answer."""
    return {
        "series_id": series_id,
        "title": f"Title of {series_id}",
        "frequency": "Quarterly",
        "units": units,
        "seasonal_adjustment": "Seasonally Adjusted Annual Rate",
        "last_updated": updated,
        "copyright_id": "public domain: citation requested",
        "notes": "Notes.",
        "observations": [{"date": d, "value": v} for d, v in rows],
    }


def _v2_page(
    series: list[dict[str, Any]], cursor: str | None = None, *, served: str = _SERVED
) -> FakeResponse:
    """One v2 page, with the server's Date header."""
    body: dict[str, Any] = {
        "has_more": cursor is not None,
        "release": {"release_id": 53, "name": "Gross Domestic Product"},
        "series": series,
    }
    if cursor is not None:
        body["next_cursor"] = cursor
    resp = FakeResponse(200, body)
    resp.headers["Date"] = served
    return resp


def _gdp_pages(updated: str = "2026-09-30T12:59:40Z") -> list[FakeResponse]:
    """Two pages of release 53; GDP is cut by the page boundary."""
    return [
        _v2_page(
            [
                _v2_series("A191RL1Q225SBEA", [("2024-01-01", "1.6")], "Percent"),
                _v2_series("GDP", [("2024-01-01", "28000.1")], updated=updated),
            ],
            "GDP,2024-04-01",
        ),
        _v2_page(
            [
                _v2_series("GDP", [("2024-04-01", "28500.2"), ("2024-07-01", ".")]),
                _v2_series("GDPC1", [("2024-01-01", "23000.5")]),
            ]
        ),
    ]


def test_release_observations_pages_by_cursor() -> None:
    """Pages chain by cursor, the key travels only in a Bearer header."""
    session = FakeSession(*_gdp_pages())
    fred = _session_client(session)
    frame = fred.release_observations(53)
    first, second = session.calls
    assert first["url"] == "https://api.stlouisfed.org/fred/v2/release/observations"
    assert first["params"] == [
        ("release_id", "53"),
        ("limit", "500000"),
        ("format", "json"),
    ]
    assert ("next_cursor", "GDP,2024-04-01") in second["params"]
    for call in session.calls:
        assert call["headers"] == {"Authorization": f"Bearer {FAKE_KEY}"}
        assert FAKE_KEY not in str(call["params"])
    assert list(frame.columns) == ["series_id", "date", "value"]
    assert frame["series_id"].tolist() == [
        "A191RL1Q225SBEA",
        "GDP",
        "GDP",
        "GDP",
        "GDPC1",
    ]
    gdp = frame[frame["series_id"] == "GDP"]
    assert gdp["date"].dt.strftime("%Y-%m-%d").tolist() == [
        "2024-01-01",
        "2024-04-01",
        "2024-07-01",
    ]
    assert gdp["value"].iloc[0] == pytest.approx(28000.1)
    assert pd.isna(gdp["value"].iloc[2])
    assert str(frame["date"].dtype) == "datetime64[ns]"


def test_release_observations_tidy_and_polars() -> None:
    """The tidy units come from the same answer; polars on request."""
    session = FakeSession(*_gdp_pages(), *_gdp_pages())
    fred = _session_client(session)
    tidy = fred.release_observations(53, tidy=True)
    assert list(tidy.columns) == ["date", "series_id", "value", "unit"]
    units = dict(zip(tidy["series_id"], tidy["unit"], strict=False))
    assert units == {
        "A191RL1Q225SBEA": "Percent",
        "GDP": "Billions of Dollars",
        "GDPC1": "Billions of Dollars",
    }
    assert len(session.calls) == 2  # no metadata requests
    polars_frame = fred.release_observations(53, as_polars=True)
    assert isinstance(polars_frame, pl.DataFrame)
    assert polars_frame.height == 5


def test_release_observations_rereads_an_updated_release(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A series updated after the read began makes the release be read again."""
    session = FakeSession(*_gdp_pages(updated="2026-12-11T12:00:05Z"), *_gdp_pages())
    fred = _session_client(session)
    with caplog.at_level(logging.WARNING, logger="pyfred"):
        frame = fred.release_observations(53)
    assert len(session.calls) == 4
    assert len(frame) == 5
    assert "updated while it was read; reading it again (1 of 2)" in caplog.text


def test_release_observations_spots_a_change_between_pages() -> None:
    """A series whose last_updated differs between pages is a mid-read update."""
    pages = _gdp_pages()
    pages[1].json()["series"][0]["last_updated"] = "2026-10-30T12:00:00Z"
    session = FakeSession(*pages, *_gdp_pages())
    fred = _session_client(session)
    assert len(fred.release_observations(53)) == 5
    assert len(session.calls) == 4


def test_release_observations_gives_up_on_a_moving_release() -> None:
    """A release that keeps changing raises after three reads."""
    later = "2026-12-11T13:00:00Z"
    session = FakeSession(*(p for _ in range(3) for p in _gdp_pages(updated=later)))
    fred = _session_client(session)
    with pytest.raises(RuntimeError, match=r"kept being updated .*3 attempts"):
        fred.release_observations(53)
    assert len(session.calls) == 6


def test_release_observations_without_date_header_uses_local_time() -> None:
    """Without a Date header the local clock marks the start of the read."""
    page = _v2_page([_v2_series("GDP", [("2024-01-01", "1")])])
    del page.headers["Date"]
    session = FakeSession(page)
    assert len(_session_client(session).release_observations(53)) == 1


def test_release_observations_errors() -> None:
    """Bad ids, v2 error answers and malformed pages are clear errors."""
    fred = _session_client(FakeSession())
    for bad in (0, -1, "abc", True, None):
        with pytest.raises(ValueError, match="positive integer"):
            fred.release_observations(cast("int", bad))
    no_cursor = _v2_page([])
    no_cursor.json()["has_more"] = "true"
    same_cursor = _v2_page([], "GDP,2024-01-01")
    oops = _v2_page([])
    oops.json()["series"] = "oops"
    session = FakeSession(
        FakeResponse(404, {"code": 404, "message": "The release does not exist."}),
        FakeResponse(401, {"code": 401, "message": f"Bad key {FAKE_KEY}."}),
        oops,
        no_cursor,
        same_cursor,
        _v2_page([], "GDP,2024-01-01"),
    )
    fred = _session_client(session, max_retries=0)
    with pytest.raises(
        RuntimeError,
        match=r"HTTP 404\) for v2/release/observations: The release does not exist\.",
    ):
        fred.release_observations(999999)
    with pytest.raises(RuntimeError) as excinfo:
        fred.release_observations(53)
    assert FAKE_KEY not in str(excinfo.value)
    with pytest.raises(RuntimeError, match="series is not a list"):
        fred.release_observations(53)
    with pytest.raises(RuntimeError, match="has_more without a new next_cursor"):
        fred.release_observations(53)
    with pytest.raises(RuntimeError, match="has_more without a new next_cursor"):
        fred.release_observations(53)


def test_v2_helpers() -> None:
    """Flags may be text; a bad Date header is ignored."""
    assert core._truthy(value=True)
    assert core._truthy(" TRUE ")
    assert not core._truthy("false")
    assert not core._truthy(None)
    resp = FakeResponse(200, {})
    assert core._served_at(cast("requests.Response", resp)) is None
    resp.headers["Date"] = "not a date"
    assert core._served_at(cast("requests.Response", resp)) is None
    resp.headers["Date"] = _SERVED
    served = core._served_at(cast("requests.Response", resp))
    assert served == pd.Timestamp("2026-12-11 12:00:00", tz="UTC")


def test_user_agent_names_the_installed_version() -> None:
    """The User-Agent carries the package version, not a stale constant."""
    assert core._version() in core._USER_AGENT
    assert core._version() != "0"


# --------------------------------------------------------------------------- #
# Writers and incremental updates
# --------------------------------------------------------------------------- #
def test_writers(client: FredClient, tmp_path: Path) -> None:
    """Every format writes, and no file holds the key."""
    csv = client.to_csv(tmp_path / "o.csv", "GNPCA", as_polars=True)
    assert len(pd.read_csv(csv)) == 5
    xlsx = client.to_excel(tmp_path / "o.xlsx", "GNPCA", tidy=True)
    assert pd.read_excel(xlsx, sheet_name="data")["unit"].notna().all()
    parquet = client.to_parquet(tmp_path / "o.parquet", "GDP", realtime_end=LATEST)
    assert pd.read_parquet(parquet)["realtime_end"].isna().sum() == 2
    records = json.loads(client.to_json(tmp_path / "o.json", "GNPCA").read_text())
    assert records[0]["date"].startswith("1929-01-01")
    for path in tmp_path.iterdir():
        assert FAKE_KEY.encode() not in path.read_bytes()


def test_new_observations(client: FredClient, fake: FakeFred, tmp_path: Path) -> None:
    """New and revised rows against a frame or a CSV."""
    old = client.observations("GNPCA", tidy=True)
    first = old[old["date"] < pd.Timestamp("1931-01-01")]
    new = client.new_observations(first, "GNPCA", tidy=True)
    assert list(new["date"].dt.year) == [1931, 1932, 1933]
    fake.observations["GNPCA"][0]["value"] = "1"
    revised = client.new_observations(old, "GNPCA", tidy=True)
    assert list(revised["value"]) == [1]
    assert client.new_observations(
        old, "GNPCA", tidy=True, include_revisions=False
    ).empty
    path = tmp_path / "g.csv"
    client.to_csv(path, "GNPCA")
    assert client.new_observations(path, "GNPCA").empty
    assert len(client.new_observations(tmp_path / "none.csv", "GNPCA")) == 5


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_cycle(
    client: FredClient, fake: FakeFred, tmp_path: Path, *, tidy: bool
) -> None:
    """Create, re-run, then upsert a new observation and a revision."""
    path = tmp_path / "gnp.csv"
    rows = fake.observations["GNPCA"]
    latest = rows.pop()
    created = client.update_csv(path, "GNPCA", start="1929", tidy=tidy)
    assert len(created) == 4
    assert fake.observation_calls()[-1]["observation_start"] == "1929-01-01"
    # Nothing new: the file is left alone; the look-back sets the start.
    before = path.read_bytes()
    assert client.update_csv(path, "GNPCA", lookback_days=365, tidy=tidy).empty
    assert path.read_bytes() == before
    assert fake.observation_calls()[-1]["observation_start"] == "1931-01-01"
    # A new year arrives and an old value is revised.
    rows.append(latest)
    rows[0]["value"] = "1"
    delta = client.update_csv(path, "GNPCA", tidy=tidy)
    assert list(delta["date"].dt.year) == [1933]  # 1929 is outside the window
    full = client.update_csv(path, "GNPCA", start="1900", tidy=tidy)
    assert list(full["date"].dt.year) == [1929]
    stored = pd.read_csv(path)
    assert len(stored) == 5
    assert stored["value"].iloc[0] == 1
    assert stored.columns[0] == ("date" if tidy else "series_id")


def test_update_csv_realtime(
    client: FredClient, fake: FakeFred, tmp_path: Path
) -> None:
    """Real-time extracts keep every vintage, keyed by realtime_start."""
    path = tmp_path / "gdp.csv"
    created = client.update_csv(
        path, "GDP", realtime_start=EARLIEST, realtime_end=LATEST
    )
    assert len(created) == 5
    assert "observation_start" not in fake.observation_calls()[-1]
    assert client.update_csv(
        path, "GDP", realtime_start=EARLIEST, realtime_end=LATEST
    ).empty
    # A new vintage supersedes the current value of 2013-04-01.
    fake.vintages[-1]["realtime_end"] = "2013-08-28"
    fake.vintages.append(
        {
            "realtime_start": "2013-08-29",
            "realtime_end": LATEST,
            "date": "2013-04-01",
            "value": "16661.0",
        }
    )
    delta = client.update_csv(path, "GDP", realtime_start=EARLIEST, realtime_end=LATEST)
    assert list(delta["value"]) == [16661.0]
    stored = pd.read_csv(path)
    assert len(stored) == 6
    assert stored["realtime_end"].isna().sum() == 2
    assert "2013-08-28" in set(stored["realtime_end"].dropna())


def test_update_csv_refuses_other_files(client: FredClient, tmp_path: Path) -> None:
    """A CSV that is not a FRED extract is refused, not overwritten."""
    path = tmp_path / "x.csv"
    path.write_text("a,b\n1,2\n")
    with pytest.raises(ValueError, match="no 'series_id' and 'date' columns"):
        client.update_csv(path, "GNPCA")


def test_update_csv_empty_files(client: FredClient, tmp_path: Path) -> None:
    """An empty file, or one without rows, is written from scratch."""
    path = tmp_path / "x.csv"
    path.write_text("")
    assert len(client.update_csv(path, "GNPCA")) == 5
    path.write_text("series_id,date,value\n")
    assert core._last_date(path) is None


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
@pytest.fixture
def cli(client: FredClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """The CLI class, building the fake-backed client, run from ``tmp_path``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(core, "FredClient", lambda: client)
    return core._Cli


def test_cli_browsing(cli: Any, fake: FakeFred) -> None:
    """Listings print without long notes."""
    listing = fire.Fire(cli, command=["series", "GNPCA,GDP"])
    assert "Real Gross National Product" in listing
    assert "BEA Account Code" not in listing
    found = fire.Fire(
        cli, command=["search", "monetary", "--tags", "usa;m2", "--max-results", "1"]
    )
    assert "MSIM2" in found
    assert fake.calls[-1][1]["tag_names"] == "usa;m2"
    assert "1958-12-21" in fire.Fire(cli, command=["vintage-dates", "GNPCA"])
    assert "Trade Balance" in fire.Fire(cli, command=["category", "125"])
    assert "Exports" in fire.Fire(cli, command=["categories", "13"])
    assert "MSIALLP" in fire.Fire(cli, command=["category-series", "125"])
    assert "Advance Monthly Sales" in fire.Fire(cli, command=["releases"])
    assert "Gross Domestic Product" in fire.Fire(cli, command=["release", "53"])
    assert "MSIM1P" in fire.Fire(
        cli, command=["release-series", "53", "--max-results", "5"]
    )
    assert "nation" in fire.Fire(cli, command=["tags", "--tag-group-id", "geot"])
    raw = fire.Fire(cli, command=["raw", "sources", "--limit", "2"])
    assert json.loads(raw) == {"endpoint": "sources", "params": {"limit": "2"}}
    fire.Fire(cli, command=["raw", "tags/series", "--tag-names", "usa,m2"])
    assert fake.calls[-1][1] == {"tag_names": "usa;m2"}


def test_cli_release_observations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The bulk read prints a table or writes a file."""
    monkeypatch.chdir(tmp_path)
    session = FakeSession(*_gdp_pages(), *_gdp_pages())
    monkeypatch.setattr(core, "FredClient", lambda: _session_client(session))
    shown = fire.Fire(core._Cli, command=["release-observations", "53", "--tidy"])
    assert "A191RL1Q225SBEA" in shown
    assert "Percent" in shown
    status = fire.Fire(
        core._Cli, command=["release-observations", "53", "--out", "gdp.csv"]
    )
    assert "Wrote 5 rows" in status
    assert (tmp_path / "outputs" / "gdp.csv").exists()


def test_cli_observations_and_out(cli: Any, tmp_path: Path, fake: FakeFred) -> None:
    """Observations print, or are written to outputs/."""
    text = fire.Fire(
        cli,
        command=[
            "observations",
            "GNPCA,GDP",
            "--start",
            "1930",
            "--end",
            "1931",
            "--units",
            "pch",
        ],
    )
    assert "1930-01-01" in text
    params = fake.observation_calls()[-1]
    assert params["observation_start"] == "1930-01-01"
    assert params["observation_end"] == "1931-12-31"
    status = fire.Fire(
        cli,
        command=[
            "observations",
            "GDP",
            "--vintage-dates",
            "2013-06-26,2013-07-31",
            "--tidy",
            "--out",
            "gdp.csv",
        ],
    )
    assert status == f"Wrote 5 rows -> {Path('outputs') / 'gdp.csv'}"
    assert fake.observation_calls()[-1]["vintage_dates"] == "2013-06-26,2013-07-31"
    assert "unit" in pd.read_csv(tmp_path / "outputs" / "gdp.csv").columns
    fire.Fire(cli, command=["series", "GNPCA", "--out", "meta.json"])
    assert "notes" in json.loads((tmp_path / "outputs" / "meta.json").read_text())[0]


def test_cli_update_csv(cli: Any, fake: FakeFred) -> None:
    """The look-back applies on later runs, not --start."""
    command = [
        "update-csv",
        "gnp.csv",
        "GNPCA",
        "--start",
        "1929",
        "--lookback-days",
        "365",
    ]
    status = fire.Fire(cli, command=command)
    assert status == f"Wrote 5 new/revised rows -> {Path('outputs') / 'gnp.csv'}"
    assert fake.observation_calls()[-1]["observation_start"] == "1929-01-01"
    status = fire.Fire(cli, command=[*command, "--units", "lin"])
    assert status.startswith("Wrote 0 new/revised rows")
    assert (
        fake.observation_calls()[-1]["observation_start"] == "1932-01-02"
    )  # 1932 is a leap year
    fire.Fire(
        cli, command=["update-csv", "rt.csv", "GDP", "--realtime-start", EARLIEST]
    )
    assert fake.observation_calls()[-1]["realtime_start"] == EARLIEST


@pytest.mark.parametrize("content", ["", "series_id,date,value\n"])
def test_cli_update_csv_start_on_empty_file(
    cli: Any, fake: FakeFred, tmp_path: Path, content: str
) -> None:
    """A zero-byte or header-only CSV is still a first run: --start applies."""
    target = tmp_path / "outputs" / "gnp.csv"
    target.parent.mkdir()
    target.write_text(content)
    fire.Fire(cli, command=["update-csv", "gnp.csv", "GNPCA", "--start", "1930"])
    assert fake.observation_calls()[-1]["observation_start"] == "1930-01-01"


def test_main_turns_errors_into_exit_code(
    cli: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An expected error prints one line and exits with code 1."""
    monkeypatch.setattr(
        sys, "argv", ["pyfred-client", "observations", "GDP", "--units", "pct"]
    )
    with pytest.raises(SystemExit) as excinfo:
        core.main()
    assert excinfo.value.code == 1
    assert "Error: Unknown units 'pct'" in capsys.readouterr().err


def test_main_without_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The CLI without a key says how to set one."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(KEY_ENV)
    monkeypatch.setattr(sys, "argv", ["pyfred-client", "series", "GDP"])
    with pytest.raises(SystemExit):
        core.main()
    assert "Error: No FRED API key" in capsys.readouterr().err


def test_main_runs_and_logs_to_file_without_key(
    cli: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The log file records the run, never the key."""
    monkeypatch.setattr(
        sys,
        "argv",
        ["x", "observations", "GNPCA", "--log-file", "run.log", "--log-level", "info"],
    )
    core.main()
    logging.getLogger("pyfred").debug("GET /fred/series?api_key=%s", FAKE_KEY)
    log = (tmp_path / "outputs" / "run.log").read_text("utf-8")
    assert "Fetched 5 observations of GNPCA" in log
    assert FAKE_KEY not in log


# --------------------------------------------------------------------------- #
# Packaging
# --------------------------------------------------------------------------- #
def test_version_matches_citation() -> None:
    """The version in pyproject.toml and CITATION.cff agree."""
    root = Path(__file__).resolve().parents[1]
    pyproject = (root / "pyproject.toml").read_text("utf-8")
    citation = (root / "CITATION.cff").read_text("utf-8")
    version = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert f'version: "{version}"' in citation


# --------------------------------------------------------------------------- #
# Live smoke test (opt in with -m live; needs FRED_API_KEY)
# --------------------------------------------------------------------------- #
@pytest.mark.live
def test_live_gdp_and_vintages() -> None:
    """Live GDP observations, a transformation and its first vintages."""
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
