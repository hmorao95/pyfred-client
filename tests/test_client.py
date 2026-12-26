"""This module tests pyfred.client; the network is faked throughout."""

from __future__ import annotations  # For postponed evaluation of annotations

import builtins  # For hiding polars from the import system
import io  # For the body of a real answer
import json  # For checking headers and written JSON
import logging  # For capturing DEBUG log lines
import sys  # For removing polars from loaded modules
from importlib import metadata  # For the installed package version
from pathlib import Path  # For the temporary folder
from typing import Any, cast  # For loose types and casts

import pandas as pd  # For missing-value checks and expected frames
import polars as pl  # For checking polars results
import pytest  # For approximate values, raises and fixtures
import requests  # For the default session type and transport errors
from requests.adapters import HTTPAdapter  # For answering a real session
from wrapkit.incremental import SchemaChangeError  # For the column-change error

from fakes import (
    FAKE_KEY,  # For the fake key
    SERVED,  # For the server's Date header
    FakeFred,  # For the fake service
    FakeResponse,  # For canned responses
    FakeSession,  # For a queued fake session
    gdp_pages,  # For two pages of release 53
    load_fixture,  # For reading fixtures
    series_meta,  # For the metadata of a made-up series
    session_client,  # For clients on a fake session
    v2_page,  # For building v2 pages
    v2_series,  # For building v2 series objects
)
from pyfred import (
    DEFAULT_RATE,  # For checking the default rate
    EARLIEST,  # For the earliest real-time day
    KEY_ENV,  # For the key's variable name
    LATEST,  # For the latest real-time day
    RATE_LIMIT,  # For checking FRED's request limit
    FredClient,  # For the client under test
    RateLimitError,  # For checking refused rates
    frames,  # For the unit labels
)
from pyfred import client as client_module  # For shrinking the observation page size


# --------------------------------------------------------------------------- #
# Observations
# --------------------------------------------------------------------------- #
def test_observations_frame(client: FredClient, fake: FakeFred) -> None:
    """This function checks the default frame: series, date and float values; '.' is NaN."""
    frame = client.observations("gnpca", "1929", "1932")
    assert list(frame.columns) == ["series_id", "date", "value"]
    assert frame["date"].dtype == "datetime64[ns]"
    assert frame["value"].dtype == "float64"
    assert str(frame["series_id"].dtype) == "string"
    assert list(frame["date"].dt.year) == [1929, 1930, 1931, 1932]
    assert frame["value"].iloc[0] == pytest.approx(100.5)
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
    """This function checks one request per series, with rows sorted by series and date."""
    frame = client.observations(["GNPCA", "GDP"])
    assert list(dict.fromkeys(frame["series_id"])) == ["GDP", "GNPCA"]
    assert [p["series_id"] for p in fake.observation_calls()] == ["GNPCA", "GDP"]
    assert frame.groupby("series_id")["date"].is_monotonic_increasing.all()


def test_observations_transformations(client: FredClient, fake: FakeFred) -> None:
    """This function checks that units, frequency and aggregation are checked and passed on."""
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
    """This function checks that a real-time query keeps the real-time period; 9999-12-31 is NaT."""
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
    assert list(first_quarter["value"]) == [2000.5, 2010.25, 2005.0]
    assert pd.isna(first_quarter["realtime_end"].iloc[-1])  # still current
    assert frame["realtime_start"].min() == pd.Timestamp(EARLIEST)
    params = fake.observation_calls()[-1]
    assert params["realtime_start"] == EARLIEST
    assert params["realtime_end"] == LATEST
    # Initial releases only: real-time columns, output_type passed on.
    first = client.observations("GDP", output_type=4)
    assert "realtime_start" in first.columns
    assert fake.observation_calls()[-1]["output_type"] == "4"


def test_first_releases_cover_every_vintage(client: FredClient, fake: FakeFred) -> None:
    """This function checks that output type 4 asks for all of history, unless told which part."""

    def period(**kwargs: Any) -> tuple[str | None, str | None]:
        """This function returns the real-time period a query sent."""
        client.observations("GDP", **kwargs)
        sent = fake.observation_calls()[-1]
        return sent.get("realtime_start"), sent.get("realtime_end")

    assert period(output_type=4) == (EARLIEST, LATEST)
    assert period(output_type="4") == (EARLIEST, LATEST)
    assert period(output_type=4, realtime_start="2013-07-01") == ("2013-07-01", None)
    assert period(output_type=4, realtime_end="2013-07-31") == (None, "2013-07-31")
    assert period(output_type=4, vintage_dates="2013-07-31") == (None, None)
    for kind in (None, 1, 2, 3):
        assert period(output_type=kind) == (None, None)


def test_observations_vintage_dates(client: FredClient, fake: FakeFred) -> None:
    """This function checks that vintage dates are sent 2,000 at a time and exclude a real-time period."""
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
    """This function checks that output type 2 becomes one row per date and vintage."""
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


def test_observations_empty(client: FredClient, fake: FakeFred) -> None:
    """This function checks that no observations give an empty frame with the columns and dtypes."""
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
    """This function checks that long answers are paged by offset until the count is reached."""
    monkeypatch.setattr(client_module, "_OBSERVATION_PAGE", 2)
    frame = client.observations("GNPCA")
    assert len(frame) == 5
    assert [c["offset"] for c in fake.observation_calls()] == ["0", "2", "4"]


def test_tidy_shape_and_units(client: FredClient, fake: FakeFred) -> None:
    """This function checks that the tidy shape takes its unit from the series metadata, once."""
    tidy = client.observations(["GNPCA", "GDP"], tidy=True)
    assert list(tidy.columns) == ["date", "series_id", "value", "unit"]
    units = dict(zip(tidy["series_id"], tidy["unit"], strict=False))
    assert units == {
        "GDP": "Billions of Dollars",
        "GNPCA": "Index 2009=100",
    }
    client.observations("GDP", units="pch", tidy=True)
    series_calls = [p["series_id"] for e, p in fake.calls if e == "series"]
    assert sorted(series_calls) == ["GDP", "GNPCA"]  # memoised
    pch = client.observations("GDP", units="pch", tidy=True)
    assert set(pch["unit"]) == {"Percent Change (Billions of Dollars)"}
    log = client.observations("GDP", units="log", tidy=True)
    assert set(log["unit"]) == {"Natural Log (Billions of Dollars)"}
    assert frames._unit_label(None, "pch") == "Percent Change"


def test_tidy_realtime_keeps_days(client: FredClient) -> None:
    """This function checks that in the tidy shape the real-time columns stay days."""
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
    """This function checks that a series whose metadata is empty gets no unit."""
    fake.series["GDP"] = {"seriess": []}
    tidy = client.observations("GDP", tidy=True)
    assert tidy["unit"].isna().all()


def test_polars_output(client: FredClient) -> None:
    """This function checks polars output, wide or tidy."""
    frame = client.observations("GNPCA", as_polars=True)
    assert isinstance(frame, pl.DataFrame)
    assert frame.columns == ["series_id", "date", "value"]
    assert client.observations("GNPCA", tidy=True, as_polars=True).height == 5


def test_polars_missing_gives_hint(
    client: FredClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that without polars the error names the extra to install."""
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
    """This function checks that series metadata is typed; last_updated is UTC."""
    meta = client.series("GNPCA,GDP")
    assert list(meta["series_id"]) == ["GNPCA", "GDP"]
    row = meta.iloc[0]
    assert row["title"] == "Synthetic Annual Series"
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
    """This function checks that search passes its filters and pages up to max_results."""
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
    """This function checks that vintage dates come back as days."""
    frame = client.vintage_dates("gnpca", realtime_end="1960")
    assert list(frame.columns) == ["series_id", "vintage_date"]
    assert frame["vintage_date"].iloc[0] == pd.Timestamp("1958-12-21")
    assert set(frame["series_id"]) == {"GNPCA"}
    assert fake.calls[-1][1]["realtime_end"] == "1960-12-31"
    assert fake.calls[-1][1]["limit"] == "10000"


@pytest.mark.parametrize("ids", ["GDP,UNRATE", "gdp;unrate", ["GDP", "UNRATE"]])
def test_vintage_dates_of_one_series_only(
    client: FredClient, fake: FakeFred, ids: Any
) -> None:
    """This function checks that a second series is refused, not dropped."""
    with pytest.raises(ValueError, match="one series, got 2: GDP, UNRATE"):
        client.vintage_dates(ids)
    assert not fake.calls


def test_categories_releases_tags(client: FredClient, fake: FakeFred) -> None:
    """This function checks that categories, releases and tags are listed and typed."""
    assert client.category(125).to_dict("records") == [
        {"category_id": 125, "name": "Category Four", "parent_id": 13}
    ]
    children = client.categories(13)
    assert list(children["category_id"])[:2] == [16, 17]
    assert fake.calls[-1] == ("category/children", {"category_id": "13"})
    in_category = client.category_series(125, tags="usa", max_results=1)
    assert list(in_category["series_id"]) == ["MSIM2"]
    releases = client.releases()
    assert list(releases["release_id"]) == [9, 53]
    assert bool(releases["press_release"].iloc[0])
    assert client.release(53)["name"].iloc[0] == "Test Release Two"
    in_release = client.release_series(53, order_by="title")
    assert len(in_release) == 3
    assert fake.calls[-1][1]["order_by"] == "title"
    tags = client.tags("country", tag_group_id="geot", tag_names="nation;nsa")
    assert list(tags["name"]) == ["nation", "nsa"]
    assert tags["created"].iloc[0] == pd.Timestamp("2012-02-27 16:18:19", tz="UTC")
    assert fake.calls[-1][1]["tag_names"] == "nation;nsa"


def test_raw(client: FredClient, fake: FakeFred) -> None:
    """This function checks that any endpoint can be called; the client owns the key and format."""
    answer = client.raw("/fred/release/dates", release_id=53, limit=5)
    assert answer == {
        "endpoint": "release/dates",
        "params": {"release_id": "53", "limit": "5"},
    }
    with pytest.raises(ValueError, match="sets api_key and file_type"):
        client.raw("series", api_key="x")


def test_raw_joins_lists(client: FredClient) -> None:
    """This function checks that list values are joined as FRED expects, not sent as Python reprs."""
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
    """This function checks that a list field that is not a list is an error."""
    monkeypatch.setattr(
        FredClient, "_request", lambda self, endpoint, params=(): {"seriess": "oops"}
    )
    with pytest.raises(RuntimeError, match="seriess is not a list"):
        client.search("x")


def test_request_sends_key_and_always_calls_the_api() -> None:
    """This function checks that the key goes only into the request; a repeat call asks the API again."""
    session = FakeSession(
        FakeResponse(200, {"seriess": []}), FakeResponse(200, {"seriess": []})
    )
    fred = session_client(session)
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
    """This function checks the default session and a repr without the key."""
    fred = FredClient()
    assert repr(fred) == "FredClient(api_key=set, timeout=60.0)"
    assert repr(FredClient(timeout=5)) == "FredClient(api_key=set, timeout=5)"
    assert isinstance(fred.session, requests.Session)
    assert "pyfred-client" in fred.user_agent
    assert "https://github.com/hmorao95/pyfred-client" in fred.user_agent
    assert FAKE_KEY not in repr(fred)
    assert FAKE_KEY not in json.dumps(dict(fred.session.headers))
    fred.close()
    # A session without a User-Agent of its own gets the client's on every
    # request; the key stays out of the headers.
    session = FakeSession(FakeResponse(200, {"ok": 1}))
    with session_client(session) as own:
        own._request("series")
    assert session.calls[0]["headers"] == {"User-Agent": own.user_agent}
    assert session.calls[0]["timeout"] == pytest.approx(60.0)


def test_callers_session_keeps_its_user_agent() -> None:
    """This function checks that a caller's session that sets a User-Agent keeps it (force_user_agent off)."""
    assert FredClient.force_user_agent is False
    session = FakeSession(FakeResponse(200, {"ok": 1}))
    session.headers["User-Agent"] = "my-app/1.0"
    session_client(session)._request("series")
    assert "User-Agent" not in (session.calls[0].get("headers") or {})


def test_missing_key_is_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that without a key the client refuses to start and says how to get one."""
    monkeypatch.delenv(KEY_ENV)
    with pytest.raises(ValueError, match=r"No FRED API key.*FRED_API_KEY.*apikeys"):
        FredClient()
    with pytest.raises(ValueError, match="No FRED API key"):
        FredClient(api_key="  ")
    assert FredClient(api_key=f" {FAKE_KEY} ")._api_key == FAKE_KEY


def test_snapshot_is_replayed_without_a_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that a snapshot recorded with a key is read back without one, and nothing is sent."""
    sent: list[str] = []

    def send(
        _self: HTTPAdapter, request: requests.PreparedRequest, **_kwargs: object
    ) -> requests.Response:
        """This function answers every request with the same JSON object."""
        sent.append(str(request.url))
        answer = requests.Response()
        answer.status_code, answer.url = 200, str(request.url)
        answer.raw = io.BytesIO(b'{"ok": 1}')
        return answer

    def read(fred: FredClient) -> list[object]:
        """This function makes one request to each version of the API."""
        second, _ = fred._request_v2("release/observations", [("release_id", "53")])
        return [fred.raw("series", series_id="GDP"), second]

    monkeypatch.setattr(HTTPAdapter, "send", send)
    monkeypatch.setenv("WRAPKIT_SNAPSHOT_DIR", str(tmp_path))
    monkeypatch.setenv("WRAPKIT_SNAPSHOT", "record")
    recorded = read(FredClient())
    assert len(sent) == 2

    monkeypatch.delenv(KEY_ENV)
    monkeypatch.setenv("WRAPKIT_SNAPSHOT", "replay")
    fred = FredClient()
    assert read(fred) == recorded
    with pytest.raises(LookupError):  # Not recorded: refused, not asked for.
        fred.raw("series", series_id="CPIAUCSL")
    assert len(sent) == 2

    # A client that sends requests, or records them, still needs the key.
    for mode in ("record", "off"):
        monkeypatch.setenv("WRAPKIT_SNAPSHOT", mode)
        with pytest.raises(ValueError, match=r"No FRED API key.*FRED_API_KEY.*apikeys"):
            FredClient()
    assert len(sent) == 2


def test_key_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    """This function checks that log lines are built without the key; the filter masks any that quote it."""
    session = FakeSession(FakeResponse(200, {"ok": 1}))
    fred = session_client(session)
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
    """This function checks that error answers become short messages without the key."""
    echo = {"error_code": 400, "error_message": f"Bad Request.  Bad key {FAKE_KEY}."}
    session = FakeSession(
        FakeResponse(400, load_fixture("error_no_key.json")),
        FakeResponse(400, echo),
        FakeResponse(404, None, "<html>Not found</html>"),
        FakeResponse(403, None, ""),
        FakeResponse(400, ["odd"]),
        FakeResponse(200, None, "not json"),
        FakeResponse(200, [1, 2]),
        FakeResponse(200, {"error_code": 400, "error_message": "Odd."}),
    )
    fred = session_client(session)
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


def test_messages_mask_any_key_after_api_key() -> None:
    """This function checks that a message masks the key in use and any value after ``api_key=``."""
    session = FakeSession(
        FakeResponse(200, None, f"oops api_key=other-key-123&x=1 {FAKE_KEY}"),
    )
    fred = session_client(session)
    with pytest.raises(RuntimeError) as excinfo:
        fred._request("series")
    assert str(excinfo.value) == (
        "Unexpected answer for series: oops api_key=***&x=1 ***"
    )


def test_transport_errors_are_keyless() -> None:
    """This function checks that a transport error keeps its type but loses the key, and its original."""
    url = f"/fred/series?series_id=GDP&file_type=json&api_key={FAKE_KEY}"
    session = FakeSession(
        requests.ConnectionError(f"Max retries exceeded with url: {url}"),
        requests.exceptions.InvalidURL(f"bad url {url}"),
    )
    fred = session_client(session, max_retries=0)
    with pytest.raises(requests.ConnectionError) as excinfo:
        fred._request("series", [("series_id", "GDP")])
    assert FAKE_KEY not in str(excinfo.value)
    assert "api_key=***" in str(excinfo.value)
    assert excinfo.value.__cause__ is None
    assert excinfo.value.__suppress_context__
    with pytest.raises(requests.exceptions.InvalidURL, match=r"api_key=\*\*\*$"):
        fred._request("series")


def test_retries_on_server_errors() -> None:
    """This function checks that a 503 is retried."""
    session = FakeSession(
        FakeResponse(503, {"error_code": 503, "error_message": "busy"}),
        FakeResponse(200, {"ok": 1}),
    )
    fred = session_client(session, max_retries=2)
    assert fred._request("series") == {"ok": 1}
    assert len(session.calls) == 2


# --------------------------------------------------------------------------- #
# Request limit
# --------------------------------------------------------------------------- #
def test_rate_limit_is_freds() -> None:
    """This function checks that the ceiling is FRED's own: 120 a minute (v1), 2 a second (v2)."""
    assert RATE_LIMIT.per_minute == 120
    assert RATE_LIMIT.interval == pytest.approx(0.5)
    assert "errors.html" in RATE_LIMIT.source
    assert "v2/errors.html" in RATE_LIMIT.source


def test_default_rate_is_the_crawl_delay() -> None:
    """This function checks that by default one request every 2 seconds, under the shared ceiling."""
    assert pytest.approx(2.0) == 1 / DEFAULT_RATE
    fred = FredClient()
    assert fred._throttle.limit is RATE_LIMIT
    assert fred._throttle.interval == pytest.approx(2.0)


@pytest.mark.parametrize("rate", [None, 0])
def test_throttle_cannot_be_disabled(rate: float | None) -> None:
    """This function checks that ``None`` and ``0`` mean the default rate, not no throttle."""
    assert FredClient(requests_per_second=rate)._throttle.interval == pytest.approx(2.0)


def test_opt_into_the_api_limit_but_not_beyond() -> None:
    """This function checks that any rate up to 2 a second is kept; a faster one is refused."""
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
    """This function checks that at the opted-in limit, requests go out every half second."""
    session = FakeSession(*(FakeResponse(200, {"n": n}) for n in range(3)))
    fred = session_client(session, requests_per_second=2)
    for _ in range(3):
        fred._request("series")
    assert len(sleeps) == 2
    assert all(0.4 < s <= 0.5 for s in sleeps)


def test_every_request_waits_its_turn(sleeps: list[float]) -> None:
    """This function checks that each request after the first waits its turn, a repeated one included."""
    session = FakeSession(*(FakeResponse(200, {"n": n}) for n in range(4)))
    fred = session_client(session)
    for n in range(3):
        assert fred._request("series", [("series_id", f"S{n}")]) == {"n": n}
    assert len(sleeps) == 2
    assert all(1.9 < s <= 2.0 for s in sleeps)
    assert fred._request("series", [("series_id", "S0")]) == {"n": 3}
    assert len(sleeps) == 3
    assert len(session.calls) == 4


def test_pages_wait_their_turn(sleeps: list[float]) -> None:
    """This function checks that every page of a paged listing passes the throttle."""
    session = FakeSession(
        FakeResponse(200, {"count": 5, "seriess": [{"id": "A"}, {"id": "B"}]}),
        FakeResponse(200, {"count": 5, "seriess": [{"id": "C"}, {"id": "D"}]}),
        FakeResponse(200, {"count": 5, "seriess": [{"id": "E"}]}),
    )
    fred = session_client(session)
    items = fred._paged("series/search", [("search_text", "x")], "seriess", 2)
    assert [item["id"] for item in items] == ["A", "B", "C", "D", "E"]
    assert len(session.calls) == 3
    assert len(sleeps) == 2
    assert all(s > 1.9 for s in sleeps)


def test_clients_share_one_budget(sleeps: list[float]) -> None:
    """This function checks that a second client's first request waits on the first client's request."""
    first = session_client(FakeSession(FakeResponse(200, {"ok": 1})))
    second = session_client(FakeSession(FakeResponse(200, {"ok": 2})))
    first._request("series")
    second._request("series")
    assert len(sleeps) == 1
    assert sleeps[0] > 1.9


def test_retries_wait_on_the_throttle(sleeps: list[float]) -> None:
    """This function checks that a retry backs off, then still waits its turn at the throttle."""
    session = FakeSession(
        FakeResponse(503, {"error_code": 503, "error_message": "busy"}),
        FakeResponse(200, {"ok": 1}),
    )
    fred = session_client(session, max_retries=1)
    assert fred._request("series") == {"ok": 1}
    backoff, turn = sleeps
    assert backoff == pytest.approx(1.0)
    # The clock moves only by the sleeps: the retry waits out the rest of the
    # throttle's 2 seconds after the back-off.
    assert backoff + turn == pytest.approx(2.0)


def test_a_429_waits_a_full_minute(sleeps: list[float]) -> None:
    """This function checks that FRED sends no Retry-After; a 429 is retried only in a fresh minute."""
    session = FakeSession(
        FakeResponse(429, {"error_code": 429, "error_message": "Too Many Requests."}),
        FakeResponse(200, {"ok": 1}),
    )
    fred = session_client(session, max_retries=1)
    assert fred._request("series") == {"ok": 1}
    assert sleeps[0] == pytest.approx(60.0)
    policy = client_module._FredRetryPolicy()
    assert policy.wait(4, 429) == pytest.approx(60.0)
    assert policy.wait(1, 429, "90") == pytest.approx(90.0)
    assert policy.wait(1, 503) < 2.0


def test_release_observations_pages_by_cursor() -> None:
    """This function checks that pages chain by cursor and that the key travels only in a Bearer header."""
    session = FakeSession(*gdp_pages())
    fred = session_client(session)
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
        assert call["headers"] == {
            "Authorization": f"Bearer {FAKE_KEY}",
            "User-Agent": fred.user_agent,
        }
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
    """This function checks that the tidy units come from the same answer; polars on request."""
    session = FakeSession(*gdp_pages(), *gdp_pages())
    fred = session_client(session)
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
    """This function checks that a series updated after the read began makes the release be read again."""
    session = FakeSession(*gdp_pages(updated="2026-12-11T12:00:05Z"), *gdp_pages())
    fred = session_client(session)
    with caplog.at_level(logging.WARNING, logger="pyfred"):
        frame = fred.release_observations(53)
    assert len(session.calls) == 4
    assert len(frame) == 5
    assert "updated while it was read; reading it again (1 of 2)" in caplog.text


def test_release_observations_spots_a_change_between_pages() -> None:
    """This function checks that a series whose last_updated differs between pages is a mid-read update."""
    pages = gdp_pages()
    pages[1].json()["series"][0]["last_updated"] = "2026-10-30T12:00:00Z"
    session = FakeSession(*pages, *gdp_pages())
    fred = session_client(session)
    assert len(fred.release_observations(53)) == 5
    assert len(session.calls) == 4


def test_release_observations_gives_up_on_a_moving_release() -> None:
    """This function checks that a release that keeps changing raises after three reads."""
    later = "2026-12-11T13:00:00Z"
    session = FakeSession(*(p for _ in range(3) for p in gdp_pages(updated=later)))
    fred = session_client(session)
    with pytest.raises(RuntimeError, match=r"kept being updated .*3 attempts"):
        fred.release_observations(53)
    assert len(session.calls) == 6


def test_release_observations_without_date_header_uses_local_time() -> None:
    """This function checks that without a Date header the local clock marks the start of the read."""
    page = v2_page([v2_series("GDP", [("2024-01-01", "1")])])
    del page.headers["Date"]
    session = FakeSession(page)
    assert len(session_client(session).release_observations(53)) == 1


def test_release_observations_errors() -> None:
    """This function checks that bad ids, v2 error answers and malformed pages are clear errors."""
    fred = session_client(FakeSession())
    for bad in (0, -1, "abc", True, None):
        with pytest.raises(ValueError, match="positive integer"):
            fred.release_observations(cast("int", bad))
    no_cursor = v2_page([])
    no_cursor.json()["has_more"] = "true"
    same_cursor = v2_page([], "GDP,2024-01-01")
    oops = v2_page([])
    oops.json()["series"] = "oops"
    session = FakeSession(
        FakeResponse(404, {"code": 404, "message": "The release does not exist."}),
        FakeResponse(401, {"code": 401, "message": f"Bad key {FAKE_KEY}."}),
        oops,
        no_cursor,
        same_cursor,
        v2_page([], "GDP,2024-01-01"),
    )
    fred = session_client(session, max_retries=0)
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
    """This function checks that flags may be text; a bad Date header is ignored."""
    assert client_module._truthy(value=True)
    assert client_module._truthy(" TRUE ")
    assert not client_module._truthy("false")
    assert not client_module._truthy(None)
    resp = FakeResponse(200, {})
    assert client_module._served_at(cast("requests.Response", resp)) is None
    resp.headers["Date"] = "not a date"
    assert client_module._served_at(cast("requests.Response", resp)) is None
    resp.headers["Date"] = SERVED
    served = client_module._served_at(cast("requests.Response", resp))
    assert served == pd.Timestamp("2026-12-11 12:00:00", tz="UTC")


def test_user_agent_names_the_installed_version() -> None:
    """This function checks that the User-Agent carries the package version, not a stale constant."""
    version = metadata.version("pyfred-client")
    assert f"pyfred-client/{version}" in FredClient().user_agent


def test_v2_request_log_line(caplog: pytest.LogCaptureFixture) -> None:
    """This function checks that a v2 request is logged with its query, never with the key."""
    session = FakeSession(*gdp_pages())
    fred = session_client(session)
    with caplog.at_level(logging.DEBUG, logger="pyfred"):
        fred.release_observations(53)
    line = "GET v2/release/observations release_id=53&limit=500000&format=json"
    assert line in caplog.text
    assert FAKE_KEY not in caplog.text


# --------------------------------------------------------------------------- #
# Writers and incremental updates
# --------------------------------------------------------------------------- #
def test_writers(client: FredClient, tmp_path: Path) -> None:
    """This function checks that every format writes, and no file holds the key."""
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
    """This function checks new and revised rows against a frame or a CSV."""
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
    """This function checks a create, a re-run, then the upsert of a new observation and a revision."""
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
    """This function checks that real-time extracts keep every vintage, keyed by realtime_start."""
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
    """This function checks that a CSV that is not a FRED extract is refused, not overwritten."""
    path = tmp_path / "x.csv"
    path.write_text("a,b\n1,2\n")
    with pytest.raises(ValueError, match="no 'series_id' and 'date' columns"):
        client.update_csv(path, "GNPCA")


def test_update_csv_empty_files(client: FredClient, tmp_path: Path) -> None:
    """This function checks that an empty file, or one without rows, is written from scratch."""
    path = tmp_path / "x.csv"
    path.write_text("")
    assert len(client.update_csv(path, "GNPCA")) == 5
    path.write_text("series_id,date,value\n")
    assert frames._last_date(path) is None


def test_update_csv_refuses_another_shape(client: FredClient, tmp_path: Path) -> None:
    """This function checks that a tidy run on a default extract raises instead of mixing rows."""
    path = tmp_path / "gnp.csv"
    client.update_csv(path, "GNPCA")
    written = path.read_bytes()
    with pytest.raises(
        SchemaChangeError, match="tidy and real-time options"
    ) as excinfo:
        client.update_csv(path, "GNPCA", tidy=True)
    # update_csv has no such option, which wrapkit's own message advises.
    assert "allow_schema_change" not in str(excinfo.value)
    assert path.read_bytes() == written


def test_update_csv_refreshes_projections(
    client: FredClient, fake: FakeFred, tmp_path: Path
) -> None:
    """This function checks that the look-back of a file that runs into the future is counted from today."""
    path = tmp_path / "projection.csv"
    year = pd.Timestamp.now().year
    fake.observations["GNPCA"] = [
        {"date": f"{y}-01-01", "value": "1"} for y in range(year - 6, year + 5)
    ]
    client.update_csv(path, "GNPCA")
    # A new projection replaces every value.
    for row in fake.observations["GNPCA"]:
        row["value"] = "2"
    client.update_csv(path, "GNPCA")
    stored = pd.read_csv(path).set_index("date")["value"]
    assert set(stored.loc[f"{year - 1}-01-01" :]) == {2}
    assert stored.iloc[0] == 1  # before the look-back


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_added_series(
    client: FredClient, fake: FakeFred, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that a series the file does not hold is fetched from the file's first date."""
    path = tmp_path / "gnp.csv"
    client.update_csv(path, "GNPCA", start="1930", tidy=tidy)
    both = ["GNPCA", "GDP"]
    added = client.update_csv(path, iter(both), lookback_days=365, tidy=tidy)
    assert set(added["series_id"]) == {"GDP"}
    assert list(added["date"].dt.year) == [1930, 1931, 1932, 1933]
    starts = [c["observation_start"] for c in fake.observation_calls()[-2:]]
    assert starts == ["1932-01-02", "1930-01-01"]  # 1932 is a leap year
    # The file holds both now: the look-back applies to both.
    assert client.update_csv(path, both, lookback_days=365, tidy=tidy).empty
    starts = [c["observation_start"] for c in fake.observation_calls()[-2:]]
    assert starts == ["1932-01-02", "1932-01-02"]
    # Only a new series, and a look-back that reaches behind the first date.
    fake.series["NEW"] = series_meta("NEW", "Index")
    fake.observations["NEW"] = fake.observations["GDP"]
    assert len(client.update_csv(path, "NEW", lookback_days=3650, tidy=tidy)) == 5
    assert len(pd.read_csv(path)) == 13


# --------------------------------------------------------------------------- #
# Series that begin before 1677
# --------------------------------------------------------------------------- #
@pytest.fixture
def old(fake: FakeFred) -> FakeFred:
    """This function adds a made-up series with observations from 1209 on."""
    fake.series["OLD"] = series_meta("OLD", "Index")
    fake.observations["OLD"] = [
        {"realtime_start": "2026-12-23", "realtime_end": "2026-12-23"}
        | {"date": f"{year}-01-01", "value": str(i)}
        for i, year in enumerate((1209, 1676, 1800, 2015, 2016))
    ]
    return fake


OLD_DAYS = ["1209-01-01", "1676-01-01", "1800-01-01", "2015-01-01", "2016-01-01"]


@pytest.mark.parametrize("tidy", [False, True])
def test_old_series(
    client: FredClient, old: FakeFred, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks that dates before 1677 survive in the frame, polars, CSV, Parquet, JSON and Excel."""
    frame = client.observations("OLD", tidy=tidy)
    assert frame["date"].dtype == "datetime64[us]"
    assert [d.date().isoformat() for d in frame["date"]] == OLD_DAYS
    assert frame["value"].tolist() == [0, 1, 2, 3, 4]
    both = client.observations(["OLD", "GNPCA"], tidy=tidy)
    assert both["date"].notna().all()
    assert client.observations("GNPCA", tidy=tidy)["date"].dtype == "datetime64[ns]"
    as_polars = client.observations("OLD", tidy=tidy, as_polars=True)
    assert [d.date().isoformat() for d in as_polars["date"]] == OLD_DAYS
    csv = client.to_csv(tmp_path / "o.csv", "OLD", tidy=tidy)
    assert pd.read_csv(csv)["date"].tolist() == OLD_DAYS
    parquet = client.to_parquet(tmp_path / "o.parquet", "OLD", tidy=tidy)
    assert pd.read_parquet(parquet)["date"].tolist() == frame["date"].tolist()
    records = json.loads(client.to_json(tmp_path / "o.json", "OLD").read_text())
    assert [r["date"][:10] for r in records] == OLD_DAYS
    # Excel has no dates before 1900: the whole column is text.
    xlsx = client.to_excel(tmp_path / "o.xlsx", "OLD", tidy=tidy)
    assert pd.read_excel(xlsx)["date"].tolist() == OLD_DAYS
    xlsx = client.to_excel(tmp_path / "g.xlsx", "GNPCA", tidy=tidy)
    assert pd.read_excel(xlsx)["date"].iloc[0] == pd.Timestamp("1929-01-01")


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_old_series(
    client: FredClient, old: FakeFred, tmp_path: Path, *, tidy: bool
) -> None:
    """This function checks a create, a re-run, a look-back update and a full update of an old series."""
    path = tmp_path / "old.csv"
    rows = old.observations["OLD"]
    latest = rows.pop()
    assert len(client.update_csv(path, "OLD", tidy=tidy)) == 4
    before = path.read_bytes()
    assert client.update_csv(path, "OLD", tidy=tidy).empty
    assert path.read_bytes() == before
    rows.append(latest)
    assert client.update_csv(path, "OLD", tidy=tidy)["value"].tolist() == [4]
    assert old.observation_calls()[-1]["observation_start"] == "2013-01-01"
    rows[0]["value"] = "7"
    changed = client.update_csv(path, "OLD", start="1200", tidy=tidy)
    assert changed["value"].tolist() == [7]
    assert old.observation_calls()[-1]["observation_start"] == "1200-01-01"
    stored = pd.read_csv(path)
    assert stored["date"].tolist() == OLD_DAYS
    assert stored["value"].tolist() == [7, 1, 2, 3, 4]
    assert client.new_observations(path, "OLD", tidy=tidy).empty
    # A series added to the file starts at its first date, 1209.
    assert len(client.update_csv(path, ["OLD", "GNPCA"], tidy=tidy)) == 5
    assert old.observation_calls()[-1]["observation_start"] == "1209-01-01"
    # Another old series: its dates are in microseconds, the look-back's are not.
    old.series["OLDER"] = series_meta("OLDER", "Index")
    old.observations["OLDER"] = old.observations["OLD"]
    added = client.update_csv(path, ["OLD", "OLDER"], tidy=tidy)
    assert [d.date().isoformat() for d in added["date"]] == OLD_DAYS
