# fred-api

[![CI](https://github.com/hmorao95/fred-api/actions/workflows/ci.yml/badge.svg)](https://github.com/hmorao95/fred-api/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2.svg)](https://mypy-lang.org/)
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
- Returns the API's rows as typed frames (FRED's `.` for a missing value as
  NaN), or the **tidy long frame** shared by these wrappers, with each
  series' unit.
- Describes and searches series, lists their vintage dates and walks
  FRED's categories, releases and tags; calls any other endpoint raw.
- Returns polars on request, exports to CSV/Excel/Parquet/JSON and keeps a
  CSV current with incremental upserts.
- Keeps to FRED's request limit (one request every 2 seconds) and retries
  throttled or failed calls. An on-disk cache of raw answers is available
  but off by default (see "Cache").

The API needs a free API key, which is treated as a secret throughout.

## Quickstart

You need [git](https://git-scm.com/downloads), [uv](https://docs.astral.sh/uv/)
and a FRED API key (free: create an account and request one at
<https://fredaccount.stlouisfed.org/apikeys>).

```bash
git clone https://github.com/hmorao95/fred-api.git
cd fred-api
uv sync
export FRED_API_KEY=...   # PowerShell: $env:FRED_API_KEY = "..."

# Find series, then fetch two of them since 2000, saved to outputs/
uv run fred-api search "real gross domestic product" --max-results 5
uv run fred-api observations GDPC1,UNRATE --start 2000 --out macro.csv
```

A bare output filename is written into the repo's `outputs/` folder (its
contents are gitignored). Pass a path with a directory to write elsewhere.

The package is not on PyPI. It depends on
[wrapkit](https://github.com/hmorao95/wrapkit), which is installed from GitHub
by tag, so install it from a clone (as above) or from GitHub. The import name
is `pyfred`.

In a clone, `uv sync` uses Python 3.12, set in `.python-version` (uv downloads
it if needed). On Windows, avoid 3.10 and 3.11 in a clone whose path has
non-ASCII characters, such as `C:\Users\João\...`. Those versions read the
editable install's `.pth` file in the ANSI code page, so the path comes out
garbled and `import pyfred` fails with `ModuleNotFoundError`. On 3.10, setting
`PYTHONUTF8=1` fixes it. On 3.11 it does not, so move the clone to an
ASCII-only path or set `PYTHONPATH=src`. A regular, non-editable install is not
affected.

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
first = fred.observations("GDP", start="2015", output_type=4)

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
back with the vintage day as both ends of the period. More than 2,000
`vintage_dates` (FRED's cap per request) are sent in several requests.

To read a series as of a day, keep the rows whose period covers it:

```python
day = pd.Timestamp("2020-06-01")
as_known = history[
    (history["realtime_start"] <= day)
    & (history["realtime_end"].isna() | (history["realtime_end"] >= day))
]
```

### Listings

| Method | Returns |
|---|---|
| `series(ids)` | one row per series: `series_id`, `title`, `frequency`, `units`, `seasonal_adjustment` (each with a `_short` twin), `observation_start`, `observation_end`, `last_updated` (UTC), `popularity`, `notes` |
| `search(text, ...)` | the same, plus `group_popularity`; 1,000 results by default (`max_results=None` for all) |
| `vintage_dates(id)` | `series_id`, `vintage_date` |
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

### Tidy output

`tidy=True` returns the long shape shared by these wrappers:

| Column | Holds |
|---|---|
| `date` | the observation date (`datetime64[ns]`) |
| `series_id` | the series (and `realtime_start`, `realtime_end` for a real-time query) |
| `value` | float |
| `unit` | the series' unit from its metadata (one extra, cached request per series); with a transformation, its name with the unit in brackets (`Percent Change from Year Ago (Index 1982-1984=100)`) |

### Polars

With the extra installed (`fred-api[polars]`), `as_polars=True` on
`observations` returns a `polars.DataFrame`, with or without `tidy`.

### Incremental updates

`update_csv(path, series_ids, ...)` keeps a CSV of observations, default or
tidy. The first run writes the full extract (from `start`, if given). Later
runs re-fetch from `lookback_days` (730 by default: FRED's sources revise
recent history) before the last stored date of the series that lags most,
upsert, and leave the file untouched when nothing changed. A real-time query
is re-fetched whole. It returns only the new or revised rows. Use the same
series and options on every run; a comprehensive revision older than the
window needs a run with an early `start`.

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
one the client stops at once with an error that says where to get it.

The key travels as a query parameter, so it is handled as a secret: log lines
are built without it, and the package and HTTP loggers (urllib3 logs full
URLs) mask it should it ever appear; if you turn the cache on, it is not
part of any cache key or cache file name (two keys share one cache); it is never written to an output file;
error answers and transport errors are re-raised with it masked. The CLI
reads it only from the environment, never from a flag.

## Cache

Nothing is cached on disk by default. FRED's terms prohibit storing, caching
or archiving FRED content (see "Data and terms"), so the cache is opt-in:
turning it on is your choice and your responsibility under those terms.

When a `cache_dir` is given, raw JSON answers are cached there and reused for
`cache_ttl_hours` (12 by default):

```python
from pyfred import DEFAULT_CACHE_DIR, FredClient

FredClient()  # default: no on-disk cache
FredClient(cache_dir=None)  # the same, spelled out
FredClient(cache_dir=DEFAULT_CACHE_DIR)  # cache in ~/.cache/pyfred
FredClient(cache_dir="my_cache")  # cache in a directory of your choice
```

`DEFAULT_CACHE_DIR` is resolved when the client is built. The CLI caches
nothing unless given `--cache-dir DIR`.

Versions up to 0.1.4 cached in `~/.cache/pyfred` by default; delete that
directory if you do not want to keep what they stored.

## Request limits

FRED allows [120 requests a minute per key](https://fred.stlouisfed.org/docs/api/fred/errors.html)
before it answers 429, and may block a key that keeps exceeding it. The
[robots.txt](https://api.stlouisfed.org/robots.txt) of the API host sets
`Crawl-delay: 2`. Both read 5 December 2026.

The client enforces the stricter of the two: one request every 2 seconds
(`pyfred.RATE_LIMIT`). Every network request waits its turn, including each
page of a listing and each retry; cache hits do not wait. All clients in one
process share this budget. Separate processes do not coordinate, and FRED
counts per key, so two processes with one key can exceed the limit together.

To go slower, pass a lower `requests_per_second` (e.g. `0.2`). `None` or `0`
means the limit's rate; the throttle cannot be turned off, and a faster rate
raises `pyfred.RateLimitError` when the client is built.

A 500, 502, 503 or 504 answer or a dropped connection is retried with
exponential back-off (`max_retries`). FRED sends no `Retry-After`, so a 429
is retried only after a full minute, when a new window has begun.
Pages are as large as each endpoint allows: 100,000 observations, 10,000
vintage dates, 1,000 series, releases or tags.

## Command line

Every method of the CLI is a subcommand; run `uv run fred-api --help`.

```bash
uv run fred-api search "consumer price index" --tags "usa;monthly" --max-results 10
uv run fred-api series GDP,CPIAUCSL
uv run fred-api vintage-dates GDP --realtime-start 2024
uv run fred-api categories
uv run fred-api category-series 125 --filter-variable frequency --filter-value Monthly
uv run fred-api releases --out releases.csv
uv run fred-api release-series 53 --max-results 20
uv run fred-api tags --tag-group-id geo --max-results 20

uv run fred-api observations GDP,GDPC1 --start 2000 --units pc1
uv run fred-api observations DCOILWTICO --start 2024 --frequency m --aggregation-method eop --tidy
uv run fred-api observations GDP --start 2019 --realtime-start 1776-07-04 --realtime-end 9999-12-31 --out gdp_vintages.parquet
uv run fred-api observations GDP --vintage-dates 2020-04-29,2020-07-30 --out gdp_asof.xlsx

uv run fred-api raw release/dates --release-id 53 --limit 5
uv run fred-api update-csv rates.csv DGS10,DGS2 --start 2020 --tidy
```

Series ids and vintage dates are separated by `,` or `;`, tags by `;`.
`--out` picks the format from the suffix (`.csv`, `.xlsx`, `.parquet`,
`.json`); printed series listings leave out the long `notes`. A failed
command prints a one-line `Error: ...` and exits with code 1.

## Logging

The library logs to the `pyfred` logger and stays silent until you attach a
handler. Requests (without the key), cache hits, throttle sleeps and each
page go out at `DEBUG`; retries after a 429/5xx answer at `WARNING`; one
summary line per fetch, search, export or incremental update at `INFO`.

```python
import logging

logging.basicConfig(format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("pyfred").setLevel(logging.INFO)
```

On the command line, `--log-level`, `--log-file` and `--cache-dir` (see
"Cache") work with any command (before or after it):

```bash
# Colored log lines on stderr; stdout keeps only the command's output
uv run fred-api observations GDP --start 2024 --log-level info

# Also append a full DEBUG log with timestamps (bare names go to outputs/)
uv run fred-api update-csv rates.csv DGS10 --log-file fred.log
```

`--log-level` takes `debug`, `info`, `warning` (the default, which keeps the
CLI quiet) or `error`. When a command fails, the full traceback goes to the log
(visible with `--log-level debug`, always kept in `--log-file`).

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

> Morão, H. (2026). *fred-api* (v0.1.4) [Software].
> https://github.com/hmorao95/fred-api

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
  content, and incorporating it in any other database or compilation. For
  that reason this package's disk cache is off by default; turning it on
  (`cache_dir=...`, `--cache-dir`) is your responsibility under those terms.
  `update_csv`, `to_parquet` and the `--out` files also store FRED content:
  use them for your own transient work only. You are responsible for
  complying with the terms.
- Series whose notes contain the word "Copyright" are owned by third parties.
  Using them beyond what the terms allow needs the data owner's permission;
  the St. Louis Fed cannot give it.
- Attribute every use: cite the original source of the data and say that it
  was accessed through FRED (the "Cite" tab under each FRED graph gives the
  wording).

The files in `tests/fixtures/` are small answers modelled on the examples in
the FRED API documentation (see `tests/fixtures/NOTICE.md`).

This project is independent and not affiliated with or endorsed by the
Federal Reserve Bank of St. Louis. This product uses the FRED® API but is not
endorsed or certified by the Federal Reserve Bank of St. Louis.
