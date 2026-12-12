"""Fakes shared by the tests.

The tests never touch the network: a small in-memory FRED service
(:class:`FakeFred`) answers the client with JSON trimmed from live answers
(``tests/fixtures``), fed to it by monkeypatching
:meth:`FredClient._request`, or a fake ``requests.Session``
(:class:`FakeSession`) is put underneath it.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import requests

from pyfred import FredClient

if TYPE_CHECKING:
    from collections.abc import Callable

FIXTURES = Path(__file__).parent / "fixtures"

# A fake key: 32 lower-case letters and digits, like a real one.
FAKE_KEY = "0123456789abcdef0123456789abcdef"


def load_fixture(name: str) -> Any:
    """Read one fixture."""
    return json.loads((FIXTURES / name).read_text("utf-8"))


# --------------------------------------------------------------------------- #
# A fake FRED service
# --------------------------------------------------------------------------- #
LISTS = {
    "series/search": ("search_monetary.json", "seriess"),
    "category/series": ("search_monetary.json", "seriess"),
    "release/series": ("search_monetary.json", "seriess"),
    "series/vintagedates": ("vintagedates_gnpca.json", "vintage_dates"),
    "releases": ("releases.json", "releases"),
    "tags": ("tags.json", "tags"),
}


def series_meta(series_id: str, units: str) -> dict[str, Any]:
    """The documented GNPCA metadata, renamed."""
    answer = load_fixture("series_gnpca.json")
    answer["seriess"][0].update(id=series_id, units=units)
    return cast("dict[str, Any]", answer)


class FakeFred:
    """An in-memory stand-in for the FRED API."""

    def __init__(self) -> None:
        """Set up the fake."""
        self.series = {
            "GNPCA": load_fixture("series_gnpca.json"),
            "GDP": series_meta("GDP", "Billions of Dollars"),
        }
        plain = load_fixture("observations_gnpca.json")["observations"]
        self.observations: dict[str, list[dict[str, Any]]] = {
            "GNPCA": plain,
            "GDP": copy.deepcopy(plain),
        }
        self.vintages = load_fixture("observations_gdp_vintages.json")["observations"]
        self.by_vintage = load_fixture("observations_gdp_by_vintage.json")[
            "observations"
        ]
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
        if endpoint in LISTS:
            name, field = LISTS[endpoint]
            return self._page(load_fixture(name), field, query)
        unpaged: dict[str, Callable[[], Any]] = {
            "category": lambda: load_fixture("category_125.json"),
            "category/children": lambda: load_fixture("category_children_13.json"),
            "release": lambda: {
                "releases": load_fixture("releases.json")["releases"][1:]
            },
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


def session_client(session: FakeSession, **kwargs: Any) -> FredClient:
    """Build a client on a fake session, at the default rate (sleeps are faked)."""
    kwargs.setdefault("requests_per_second", None)
    return FredClient(session=cast("requests.Session", session), **kwargs)


# --------------------------------------------------------------------------- #
# Whole releases (API version 2)
# --------------------------------------------------------------------------- #
# Pages modelled on the documented example of v2/release/observations and a
# live answer for release 53 (December 2026): one object per series with its
# metadata and observations, a series cut by a page boundary appearing on both
# pages, ``has_more`` as a JSON boolean and ``next_cursor`` as "<id>,<date>".
SERVED = "Fri, 11 Dec 2026 12:00:00 GMT"


def v2_series(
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


def v2_page(
    series: list[dict[str, Any]], cursor: str | None = None, *, served: str = SERVED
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


def gdp_pages(updated: str = "2026-09-30T12:59:40Z") -> list[FakeResponse]:
    """Two pages of release 53; GDP is cut by the page boundary."""
    return [
        v2_page(
            [
                v2_series("A191RL1Q225SBEA", [("2024-01-01", "1.6")], "Percent"),
                v2_series("GDP", [("2024-01-01", "28000.1")], updated=updated),
            ],
            "GDP,2024-04-01",
        ),
        v2_page(
            [
                v2_series("GDP", [("2024-04-01", "28500.2"), ("2024-07-01", ".")]),
                v2_series("GDPC1", [("2024-01-01", "23000.5")]),
            ]
        ),
    ]
