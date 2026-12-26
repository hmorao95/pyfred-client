# pyfred-client
*This project is independent and not affiliated with or endorsed by the Federal Reserve Bank of St. Louis.*
*It was built to make research data extraction from FRED and ALFRED less burdensome and more reproducible: every request is rate-limited, logged and recorded with its provenance.*

[![Tests](https://github.com/hmorao95/pyfred-client/actions/workflows/ci.yml/badge.svg)](https://github.com/hmorao95/pyfred-client/actions/workflows/ci.yml)
[![Docs](https://github.com/hmorao95/pyfred-client/actions/workflows/docs.yml/badge.svg)](https://github.com/hmorao95/pyfred-client/actions/workflows/docs.yml)
[![PyPI](https://img.shields.io/pypi/v/pyfred-client.svg)](https://pypi.org/project/pyfred-client/)
[![Downloads](https://static.pepy.tech/badge/pyfred-client/month)](https://pepy.tech/projects/pyfred-client)
[![GitHub release](https://img.shields.io/github/v/release/hmorao95/pyfred-client)](https://github.com/hmorao95/pyfred-client/releases)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2.svg)](https://mypy-lang.org/)
[![zizmor](https://img.shields.io/badge/%F0%9F%8C%88-zizmor-white?labelColor=white)](https://zizmor.sh/)
[![Keep a Changelog](https://img.shields.io/badge/changelog-Keep%20a%20Changelog-orange.svg)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

A small, typed Python wrapper for the
[FRED API](https://fred.stlouisfed.org/docs/api/fred/) of the Federal Reserve
Bank of St. Louis.

FRED (Federal Reserve Economic Data) publishes several hundred thousand
economic time series: GDP, prices, employment, interest rates, exchange
rates, regional data. ALFRED, served by the same API, keeps every past
vintage of them, so a series can be read as it stood on any date since its
first release. This wrapper handles the API's habits for you:

- Reads the observations of one or more series into typed `pandas`
  DataFrames, **paging** through long histories automatically, with FRED's
  own **transformations** (changes, percent changes, compounded rates, logs)
  and **frequency aggregation** (monthly to quarterly, daily to weekly, ...).
- Reads **real-time data**: a series as of past vintages, its whole revision
  history, its initial releases, with the real-time period of every value.
- Reads **every series of a release in bulk** through FRED's API version 2
  (`release_observations`): all of GDP's 12,700 series in a few requests
  instead of one request per series.
- Returns the API's rows as typed frames (FRED's `.` for a missing value as
  NaN), or the **tidy long frame** shared by these wrappers, with each
  series' unit.
- Describes and searches series, lists their vintage dates and walks
  FRED's categories, releases and tags; calls any other endpoint raw.
- Returns polars on request, exports to CSV/Excel/Parquet/JSON and keeps a
  CSV current with incremental upserts.
- Keeps to FRED's request limit (one request every 2 seconds by default, up
  to FRED's 120 a minute on request) and retries throttled or failed calls.
  Nothing is cached on disk: every call goes to the API.

The API needs a free API key, which is treated as a secret throughout.

## Quickstart

You need Python 3.12 or newer and a FRED API key (free: create an account and request one at
<https://fredaccount.stlouisfed.org/apikeys>).

```bash
pip install pyfred-client      # or: uv add pyfred-client
export FRED_API_KEY=...   # PowerShell: $env:FRED_API_KEY = "..."

# Find series, then fetch two of them since 2000, saved to outputs/
uv run pyfred-client search "real gross domestic product" --max-results 5
uv run pyfred-client observations GDPC1,UNRATE --start 2000 --out macro.csv
```

A bare output filename is written into an `outputs/` folder under the current directory. Pass a path with a directory to write elsewhere.

The import name is `pyfred`; the command is `pyfred-client`. The optional polars output
needs the extra: `pip install "pyfred-client[polars]"`.

## Usage from Python

```python
from pyfred import EARLIEST, LATEST, FredClient

fred = FredClient()  # the key from FRED_API_KEY, or FredClient(api_key=...)

# Find and describe series
fred.search("consumer price index", tags="usa;monthly", max_results=20)
fred.search("DGS*", search_type="series_id")
fred.series(["GDP", "CPIAUCSL"])  # title, units, frequency, last update, ...

# Observations: one or more series, inclusive periods
gdp = fred.observations("GDP", start="2010", end="2024-Q2")
rates = fred.observations(["DGS10", "DGS2"], start="2024-01", tidy=True)

# FRED's own transformations and aggregation
inflation = fred.observations("CPIAUCSL", start="2000", units="pc1")
monthly_oil = fred.observations("DCOILWTICO", frequency="m", aggregation_method="eop")

# Real-time data (ALFRED): every vintage, a past vintage, first releases
history = fred.observations(
    "GDP", start="2019", realtime_start=EARLIEST, realtime_end=LATEST
)
fred.vintage_dates("GDP", realtime_start="2024")
as_of = fred.observations("GDP", vintage_dates=["2020-04-29", "2020-07-30"])
first = fred.observations("GDP", start="2015", output_type=4)  # as first published

# Every series of a release at once (API v2): current values, with units
gdp_release = fred.release_observations(53, tidy=True)

# Categories, releases, tags, anything else
fred.categories()  # the top level; fred.categories(13) for the children of 13
fred.category_series(125, filter_variable="frequency", filter_value="Monthly")
fred.releases()
fred.release_series(53, max_results=50)  # Gross Domestic Product
fred.tags(tag_group_id="geo", max_results=20)
fred.raw("release/dates", release_id=53, limit=5)

# Export and incremental update
fred.to_parquet("macro.parquet", ["GDPC1", "UNRATE", "CPIAUCSL"], start="1990")
fred.update_csv("rates.csv", ["DGS10", "DGS2"], start="2020", tidy=True)
```

A wide table (one column per series) is one pivot away:

```python
wide = rates.pivot(index="date", columns="series_id", values="value")
```

## Data

### Observations

`observations(series_ids, start, end, ...)` makes one request per series
(paged by 100,000 observations) and stacks the answers. Its options are
FRED's own:

| Option | Values |
|---|---|
| `units` | `lin` (levels, the default), `chg` (change), `ch1` (change from a year ago), `pch` (percent change), `pc1` (percent change from a year ago), `pca` (compounded annual rate), `cch` (continuously compounded rate), `cca` (continuously compounded annual rate), `log` (natural log) |
| `frequency` | aggregate to a lower frequency: `d`, `w`, `bw`, `m`, `q`, `sa`, `a`, or a weekly or biweekly code with a fixed end day (`wef` ending Friday, ..., `bwew`, `bwem`) |
| `aggregation_method` | `avg` (the default), `sum` or `eop` (end of period); needs `frequency` |
| `realtime_start`, `realtime_end` | the real-time period (ALFRED); `EARLIEST` (`1776-07-04`) and `LATEST` (`9999-12-31`) for every vintage |
| `vintage_dates` | read the series as it stood on these days (instead of a real-time period) |
| `output_type` | `1` by real-time period (the default), `2` by vintage date, `3` new and revised observations by vintage date, `4` initial release only |

`start`, `end` and the real-time bounds are inclusive and accept `2024`,
`2024-Q2`, `2024-06` or a day. FRED refuses to aggregate a series to a
higher frequency than its own; its error message is passed on.

### Real-time data

By default FRED answers with the values as they stand today. A real-time
query (any of `realtime_start`, `realtime_end`, `vintage_dates`, or an
`output_type` of 2 to 4) adds the real-time period of each value:
`realtime_start` is the day the value was published, `realtime_end` the last
day it was the current one (NaT while it still is). With
`realtime_start=EARLIEST, realtime_end=LATEST` the frame holds a series' whole
revision history, one row per date and vintage. Output types 2 and 3 come
back with the vintage day as both ends of the period.

FRED's default real-time period is today. Output type 4 (first releases) needs
the whole period to find them, so without a real-time period or `vintage_dates`
the client asks for `EARLIEST` to `LATEST`. A period you pass is sent as it is;
pass a shorter one if FRED refuses the whole period of a series revised very
often.
Types 2 and 3 are left at FRED's default, today's vintage alone: every vintage
of a long series can exceed the number FRED allows in one request, so pass the
period or the `vintage_dates` you want. More than 2,000
`vintage_dates` (FRED's cap per request) are sent in several requests.

To read a series as of a day, keep the rows whose period covers it:

```python
day = pd.Timestamp("2020-06-01")
as_known = history[
    (history["realtime_start"] <= day)
    & (history["realtime_end"].isna() | (history["realtime_end"] >= day))
]
```

### Whole releases (API version 2)

`release_observations(release_id)` reads every series of a release through
[`fred/v2/release/observations`](https://fred.stlouisfed.org/docs/api/fred/v2/release_observations.html):
up to 500,000 observations a request, chained by FRED's cursor. Release 53
(Gross Domestic Product: 12,715 series, 1.4 million observations) takes three
requests and about 20 seconds; through `observations`, one request per series,
it would take hours. The frame has the default or tidy shape of
`observations`; the tidy `unit` comes from the same answer, with no extra
requests.

Version 2 has no options beyond the release: no observation dates,
transformations, frequency aggregation or real-time (ALFRED) queries. It returns
each series' current values; use `observations` for anything else.

FRED may update a release while it is being read, so a read can mix old and new
series. FRED's advice is to read the whole release again, and the client does
that when a series' `last_updated` changes between pages or falls after the read
began (by the server's clock). It tries up to three times, then raises
`RuntimeError`. Version 2 takes the key in an `Authorization: Bearer` header, so
the key never appears in the URL.

### Listings

| Method | Returns |
|---|---|
| `series(ids)` | one row per series: `series_id`, `title`, `frequency`, `units`, `seasonal_adjustment` (each with a `_short` twin), `observation_start`, `observation_end`, `last_updated` (UTC), `popularity`, `notes` |
| `search(text, ...)` | the same, plus `group_popularity`; 1,000 results by default (`max_results=None` for all) |
| `vintage_dates(id)` | `series_id`, `vintage_date`; one series per call |
| `category(id)`, `categories(parent_id)` | `category_id`, `name`, `parent_id` (`0` is the root) |
| `category_series(id, ...)`, `release_series(id, ...)` | series, as `series` |
| `releases()`, `release(id)` | `release_id`, `name`, `press_release`, `link`, ... |
| `tags(...)` | `name`, `group_id`, `notes`, `created` (UTC), `popularity`, `series_count` |

The series lists take `tags` and `exclude_tags` (`"usa;monthly"` or a list),
`filter_variable` (`frequency`, `units` or `seasonal_adjustment`) with
`filter_value`, `order_by` and `sort_order`.

## Output shapes

### Default output

One row per series and observation date (and real-time period, for a
real-time query), as the API answers: `series_id`, `date`,
(`realtime_start`, `realtime_end`,) `value` (float64, NaN where FRED
publishes `.`). Rows are sorted by series, date and real-time start.

Dates are `datetime64[ns]`, which begins in 1677. When a series starts earlier
(`CPIUKA`, consumer prices in the United Kingdom, starts in the thirteenth
century), the whole `date` column is `datetime64[us]` instead.

Excel has no dates before 1900 and shows them as `#####`. In an `.xlsx` file, a
date column that holds such a day is therefore written as `YYYY-MM-DD` text, all
of it so that it stays one type, with a warning in the log. `pandas.read_excel`
returns text for it. The other formats keep the dates.

### Tidy output

`tidy=True` returns the long shape shared by these wrappers:

| Column | Holds |
|---|---|
| `date` | the observation date (`datetime64[ns]`; `datetime64[us]` when a series starts before 1677) |
| `series_id` | the series (and `realtime_start`, `realtime_end` for a real-time query) |
| `value` | float |
| `unit` | the series' unit from its metadata (one extra request per series, remembered by the client); with a transformation, its name with the unit in brackets (`Percent Change from Year Ago (Index 1982-1984=100)`) |

### Polars

With the extra installed (`pyfred-client[polars]`), `as_polars=True` on
`observations` returns a `polars.DataFrame`, with or without `tidy`.

### Incremental updates

`update_csv(path, series_ids, ...)` keeps a CSV of observations, default or
tidy. The first run writes the full extract (from `start`, if given). Later
runs re-fetch from `lookback_days` (730 by default: FRED's sources revise
recent history) before the last stored date of the series that lags most,
upsert, and leave the file untouched when nothing changed. It returns only the
new or revised rows. The update is wrapkit's `update_frame`, so the file is
sorted by the key and has the same bytes on every run. Use the same options on
every run: a stored file with other columns (the tidy shape against the default
one) raises `wrapkit.incremental.SchemaChangeError` instead of mixing rows.

- **Projections.** Some series run into the future: potential output (`GDPPOT`),
  the natural rate of unemployment (`NROU`), the Federal Reserve's projections
  (`FEDTARMD`). When every series in the file does, the look-back is counted from
  today.
- **Older revisions.** A revision older than the window needs one run with an
  early `start`. The Congressional Budget Office, for one, can revise the whole
  path of `GDPPOT` and `NROU`, past years included.
- **A series added later.** A series the file does not hold yet is fetched from
  the first date stored in the file, not from its own first observation. A
  monthly series added to a daily file that begins on 2 January therefore begins
  in February. Pass an earlier `start` once for more.
- **Real-time queries.** They have no look-back: each run re-fetches every
  observation, or those from `start` if you pass it on every run. The command
  line uses `--start` on the first run only, so its second run adds the
  observations before it.

The upsert key is `series_id` and `date`; a real-time extract adds
`realtime_start`, so each vintage of a value is its own row and a new vintage
is appended rather than overwriting the old one. Only `value` (and `unit`
in the tidy shape) is compared to detect a revision: the real-time period of
a plain request is always today, so comparing it would mark every row as
revised every day. `new_observations(existing, series_ids, ...)` returns
the same delta for a DataFrame or CSV path without writing anything.

```python
fred.update_csv("gdp_vintages.csv", "GDP", realtime_start=EARLIEST, realtime_end=LATEST)
delta = fred.new_observations(
    "rates.csv", ["DGS10", "DGS2"], start="2026-10", tidy=True
)
```

## API key

FRED requires a key on every request. Request one (free) at
<https://fredaccount.stlouisfed.org/apikeys>, then put it in the
`FRED_API_KEY` environment variable or pass `FredClient(api_key=...)`. Without
one the client stops at once with an error that says where to get it. Only a
client that replays a [wrapkit](https://github.com/hmorao95/wrapkit) snapshot
(`WRAPKIT_SNAPSHOT=replay` and the folder in `WRAPKIT_SNAPSHOT_DIR`) needs no key,
since it sends no request. A snapshot is a stored copy of FRED content: see
"Data and terms" below before you record one.

The key travels as a query parameter, so it is handled as a secret: log lines
are built without it, and the package and HTTP loggers (urllib3 logs full
URLs) mask it should it ever appear; it is never written to an output file;
error answers and transport errors are re-raised with it masked. The CLI
reads it only from the environment, never from a flag.

## Request limits

FRED allows [120 requests a minute per key](https://fred.stlouisfed.org/docs/api/fred/errors.html)
before it answers 429 (version 2: [2 a second](https://fred.stlouisfed.org/docs/api/fred/v2/errors.html)),
and may block a key that keeps exceeding it. The
[robots.txt](https://api.stlouisfed.org/robots.txt) of the API host sets
`Crawl-delay: 2`. Read 5 and 11 December 2026.

By default the client keeps to the stricter of the two: one request every 2
seconds (`pyfred.DEFAULT_RATE`). FRED's own limit is the ceiling
(`pyfred.RATE_LIMIT`). To use it, pass `requests_per_second` up to `2`:

```python
fred = FredClient(requests_per_second=2)  # 120 a minute, FRED's documented limit
```

A faster rate raises `pyfred.RateLimitError` when the client is built. `None` or
`0` means the default rate, and the throttle cannot be turned off. Every network
request waits its turn, including each page of a listing and each retry. All
clients in one process share one budget. Separate processes do not coordinate,
and FRED counts per key, so two processes with one key can exceed the limit
together. Stay at the default if you run several processes with one key.

A 500, 502, 503 or 504 answer or a dropped connection is retried with
exponential back-off (`max_retries`). FRED sends no `Retry-After`, so a 429
is retried only after a full minute, when a new window has begun.
Pages are as large as each endpoint allows: 100,000 observations, 10,000
vintage dates, 1,000 series, releases or tags.

## Command line

Every method of the CLI is a subcommand; run `uv run pyfred-client --help`.

```bash
uv run pyfred-client search "consumer price index" --tags "usa;monthly" --max-results 10
uv run pyfred-client series GDP,CPIAUCSL
uv run pyfred-client vintage-dates GDP --realtime-start 2024
uv run pyfred-client categories
uv run pyfred-client category-series 125 --filter-variable frequency --filter-value Monthly
uv run pyfred-client releases --out releases.csv
uv run pyfred-client release-series 53 --max-results 20
uv run pyfred-client tags --tag-group-id geo --max-results 20

uv run pyfred-client observations GDP,GDPC1 --start 2000 --units pc1
uv run pyfred-client observations DCOILWTICO --start 2024 --frequency m --aggregation-method eop --tidy
uv run pyfred-client observations GDP --start 2019 --realtime-start 1776-07-04 --realtime-end 9999-12-31 --out gdp_vintages.parquet
uv run pyfred-client observations GDP --vintage-dates 2020-04-29,2020-07-30 --out gdp_asof.xlsx

uv run pyfred-client release-observations 53 --tidy --out gdp_release.parquet

uv run pyfred-client raw release/dates --release-id 53 --limit 5
uv run pyfred-client update-csv rates.csv DGS10,DGS2 --start 2020 --tidy
```

Series ids and vintage dates are separated by `,` or `;`, tags by `;`.
`--out` picks the format from the suffix (`.csv`, `.xlsx`, `.parquet`,
`.json`); printed series listings leave out the long `notes`. A failed
command prints a one-line `Error: ...` and exits with code 1.

## Logging

The library logs to the `pyfred` logger and stays silent until you attach a
handler. Requests (without the key), throttle sleeps and each
page go out at `DEBUG`; retries after a 429/5xx answer at `WARNING`; one
summary line per fetch, search, export or incremental update at `INFO`.

```python
import logging

logging.basicConfig(format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("pyfred").setLevel(logging.INFO)
```

On the command line, two flags work with any command (before or after it):

```bash
# Colored log lines on stderr; stdout keeps only the command's output
uv run pyfred-client observations GDP --start 2024 --log-level info

# Also append a full DEBUG log with timestamps (bare names go to outputs/)
uv run pyfred-client update-csv rates.csv DGS10,DGS2 --tidy --log-file fred.log
```

`--log-level` takes `debug`, `info`, `warning` (the default, which keeps the
CLI quiet) or `error`. When a command fails, the full traceback goes to the log
(visible with `--log-level debug`, always kept in `--log-file`).

## Layout

<!-- docs-layout-start -->

The package follows the [layout shared by every wrapkit-based
wrapper](https://github.com/hmorao95/wrapkit#wrapper-layout): `client.py` is
the only module that makes HTTP requests and `cli.py` holds the command line
and its entry point `pyfred.cli:cli`.

```text
src/pyfred/
  __init__.py         Public package interface for `pyfred`.
  __main__.py         Run the command-line interface as `python -m pyfred`.
  cli.py              Command-line interface for `pyfred`, built with
                      python-fire.
  client.py           Client and helpers for the St. Louis Fed's FRED and
                      ALFRED API.
  exceptions.py       Exception types raised by pyfred.
  frames.py           Build the frames the client returns from FRED's answers.
  queries.py          Check the arguments callers give and build FRED's query
                      parameters.
tests/
  conftest.py         Shared pytest fixtures.
  fakes.py            Fakes shared by the tests.
  test_cli.py         Tests for pyfred.cli; the network is faked throughout.
  test_client.py      Tests for pyfred.client; the network is faked throughout.
  test_exceptions.py  Tests for pyfred.exceptions.
  test_frames.py      Tests for pyfred.frames.
  test_init.py        Tests for the package interface: exports and versions.
  test_live.py        Live smoke test against the real FRED API (run with -m
                      live).
  test_main.py        Tests for python -m pyfred.
  test_queries.py     Tests for pyfred.queries: argument checks and query
                      parameters.
  fixtures/           Synthetic answers; NOTICE.md says how they were made.
docs/                 Sphinx site.
```

<!-- docs-layout-end -->

## Development

```bash
uv sync
uv run pytest               # network-mocked tests + coverage
uv run pytest -m live       # one smoke test against the real API (needs FRED_API_KEY)
```

Full quality gate (mirrors CI):

```bash
uv run ruff check . && uv run ruff format --check .
uv run codespell src tests README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests   # docstring coverage >= 95%
uv run mypy
uv run ty check
uv run pytest
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

## Citation

If you use this wrapper, please cite it (see [CITATION.cff](CITATION.cff)):

> Morão, H. (2026). *pyfred-client* (v0.5.2) [Software].
> https://pypi.org/project/pyfred-client/

Please also credit the data source: Federal Reserve Bank of St. Louis, FRED
(Federal Reserve Economic Data) and ALFRED (Archival FRED),
https://fred.stlouisfed.org/, and the original source of each series, which
FRED names on the series' page.

## Data and terms

The MIT License covers this code only, not the data.

Data: [FRED](https://fred.stlouisfed.org/) and
[ALFRED](https://alfred.stlouisfed.org/), Federal Reserve Bank of St. Louis,
through the [FRED API](https://fred.stlouisfed.org/docs/api/fred/), under the
[FRED terms of use](https://fred.stlouisfed.org/legal) (read 5 December
2026):

- The terms prohibit storing, caching or archiving any portion of FRED
  content, and incorporating it in any other database or compilation. This
  package keeps nothing on disk by itself, but `update_csv`, `to_parquet`, the
  `--out` files and a recorded wrapkit snapshot store FRED content: use them for
  your own transient work only. You are responsible for complying with the terms.
- Series whose notes contain the word "Copyright" are owned by third parties.
  Using them beyond what the terms allow needs the data owner's permission;
  the St. Louis Fed cannot give it.
- Attribute every use: cite the original source of the data and say that it
  was accessed through FRED (the "Cite" tab under each FRED graph gives the
  wording).

The files in `tests/fixtures/` are synthetic: made-up values in the shape of
FRED API answers, with no FRED content (see `tests/fixtures/NOTICE.md`).

This project is independent and not affiliated with or endorsed by the
Federal Reserve Bank of St. Louis. This product uses the FRED® API but is not
endorsed or certified by the Federal Reserve Bank of St. Louis.
