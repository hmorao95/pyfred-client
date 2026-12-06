# Agent guide

Instructions for AI coding agents working in this repository. Human contributors
may find it useful too.

## What this is

`pyfred-client` is a small, typed Python wrapper for the FRED and ALFRED API of the
Federal Reserve Bank of St. Louis (`api.stlouisfed.org/fred/`): economic time
series, their revision histories (vintages), series search, categories,
releases and tags. The import package is `pyfred`. It mirrors the design of
[`cftc-cot-api`](https://github.com/hmorao95/cftc-cot-api) and
[`eia-api`](https://github.com/hmorao95/eia-api): one client class
(`FredClient`), typed pandas DataFrames with an opt-in tidy shape and polars
output, automatic paging, CSV/Excel/Parquet/JSON export, incremental CSV
updates and a python-fire CLI. There is no response cache: every call goes
to the API (FRED's terms prohibit storing its content); do not add one.

Layout:

- `src/pyfred/`: the package (`core.py` is the whole implementation;
  `__init__.py` re-exports; `__main__.py` enables `python -m`).
- `tests/`: network-mocked pytest suite, plus one test marked `live` (skipped
  without `FRED_API_KEY`); `tests/fixtures/` holds small answers modelled on
  the examples in the FRED API documentation (see below).
- `docs/`: Sphinx site (the Docs workflow builds it; Pages deploys only once
  the repo is public).
- `outputs/`: default destination for CLI extracts (contents gitignored).

Shared plumbing comes from [`wrapkit`](https://github.com/hmorao95/wrapkit),
pinned by git tag in `pyproject.toml`: the package logger, secret redaction,
the CLI log handlers and the `main()` runner, retries and the throttle, the User-Agent, period parsing,
the tidy frame and polars conversion, the incremental helpers
(`read_existing`, `select_new`, `upsert`), the file writer and the Fire
helpers. Fix shared bugs there, release a tag, then bump the pin here.

What stays here: the FRED codes (`UNITS`, `FREQUENCIES`, `AGGREGATIONS`,
`OUTPUT_TYPES`), date and option checking, the key handling, paging by
`limit`/`offset`, parsing observations (including the by-vintage output
types), typing the listings, the unit of the tidy shape, the FRED error
message, the incremental keys and the CLI commands.

## Setup

```bash
uv sync
uv run pyfred-client --help
```

`.python-version` pins the local environment to Python 3.12, the supported
floor. CI runs the checks there by setting `UV_PYTHON` for the job. Keep that
variable. A `--python` flag on `uv sync` alone does not hold, because the next
`uv run` reads `.python-version` and rebuilds `.venv` on 3.12.

The API needs a key (free, from <https://fredaccount.stlouisfed.org/apikeys>)
in the `FRED_API_KEY` environment variable; the test suite does not need one
(it sets a fake key). Never ask a user for their key, never read `.env`
files and never print environment variables.

## Quality gate (must pass before every commit)

CI runs exactly these; run them locally first:

```bash
uv run ruff check .
uv run ruff format --check .
uv run codespell src tests README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests         # docstring coverage >= 95%
uv run mypy                                             # strict
uv run ty check
uv run pytest                                           # also checks pyproject == CITATION
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html
```

`uv run pytest` also enforces test coverage >= 95% (`fail_under` in
`[tool.coverage.report]`). CI runs the checks and the docs build on
Python 3.12.

`uv run pytest -m live` runs one smoke test against the real API; it needs
`FRED_API_KEY` and skips without it. CI does not run it.

Do not weaken the gate to make it pass. Fix the code, or if a rule is genuinely
wrong for a case, add a narrowly-scoped ignore with a comment explaining why.

## The API, as found

The wrapper was written without an API key, so most of what follows comes from
the [documentation](https://fred.stlouisfed.org/docs/api/fred/) only. Each
point says which.

**Confirmed live** (keyless requests, November 2026):

- `GET https://api.stlouisfed.org/fred/series?series_id=GNPCA&file_type=json`
  without a key answers HTTP 400 with
  `{"error_code":400,"error_message":"Bad Request.  Variable api_key is not set.  Read https:\/\/fred.stlouisfed.org\/docs\/api\/api_key.html for more information."}`
  (two spaces between sentences, collapsed by `_error_text`; the fixture
  `error_no_key.json` is that answer).
- The keyless graph download `https://fred.stlouisfed.org/graph/fredgraph.csv?id=GDP`
  answers a CSV with the header `observation_date,GDP` and plain numbers
  (`1947-01-01,243.164`). With two series (`id=DGS10,DCOILWTICO`) the
  columns are outer-joined on date and a missing value is an **empty cell**
  (holidays such as `2024-12-25,,`), not `.`; a single `cosd`/`coed` pair
  limited only the first series. That host reset plain `curl` connections
  from the development machine (it was read through a fetch tool instead),
  so scripted access to it is not reliable.

**From the documentation only** (not checked against a live answer):

- Every endpoint takes `api_key` (32 lower-case letters and digits) and
  `file_type=json` (the default is XML). List answers carry `count`,
  `offset`, `limit` and the list (`seriess`, `observations`,
  `vintage_dates`, `releases`, `tags`); `category` and `category/children`
  answer `{"categories": [...]}` without paging.
- Maximum `limit`: 100,000 for `series/observations`, 10,000 for
  `series/vintagedates`, 1,000 for `series/search`, `category/series`,
  `releases`, `release/series` and `tags`. `_paged` uses those, stopping at a
  short page or when `count` is reached.
- Observation values are text (`"1065.9"`). That a missing value is `"."`
  comes from common knowledge of the API (and the brief for this wrapper):
  the observations page does not say, and the fixtures' `.` rows were added
  by hand. `_numbers` turns `.` into NaN.
- `realtime_start`/`realtime_end` default to today (so a plain request's
  rows all carry today's real-time period); `1776-07-04` and `9999-12-31`
  are the extremes. `vintage_dates` replaces a real-time period, up to 2,000
  dates per JSON request. `units`, `frequency` and `aggregation_method` take
  the codes in `UNITS`, `FREQUENCIES` and `AGGREGATIONS`; asking for a
  higher frequency than the series' own is an API error.
- `output_type` 1 and 4 answer `{realtime_start, realtime_end, date, value}`
  rows. For 2 and 3 the docs only note that the XML attribute names begin
  with the series id (with a leading `_` when the id starts with a digit);
  the JSON shape assumed here, one object per date with a
  `<ID>_<YYYYMMDD>` key per vintage, is not confirmed. `_observation_rows`
  turns each such key into a row whose real-time period is that day.
- Series objects: `id`, `realtime_start`, `realtime_end`, `title`,
  `observation_start`, `observation_end`, `frequency(_short)`,
  `units(_short)`, `seasonal_adjustment(_short)`, `last_updated`
  (`2013-07-31 09:26:16-05`: an hour-only UTC offset, which `_stamps` pads
  before parsing), `popularity`, `notes`; search results add
  `group_popularity`.
- Errors are HTTP 400, 404, 423, 429 or 500 with
  `{"error_code": ..., "error_message": ...}`. Up to 120 requests a minute
  are allowed before a 429, and persistent excess can block a key; the
  API host's robots.txt sets `Crawl-delay: 2`. `RATE_LIMIT` encodes both
  (one request every 2 seconds); the shared throttle enforces it and cannot
  be turned off or made faster. FRED sends no `Retry-After`, so a 429 is
  retried only after a full minute (`_FredRetryPolicy`).

**Decided:**

- No keyless fallback to `fredgraph.csv`: it cannot do real-time queries,
  differs in format (empty cells, joined columns, per-series date bounds), and
  the host refused scripted connections here. The key is free.
- `9999-12-31` ("still current") becomes NaT, since pandas cannot hold that
  date; `1776-07-04` fits.
- Upsert keys: `series_id` + `date`; a real-time extract (any of
  `realtime_start`, `realtime_end`, `vintage_dates`, or `output_type` 2 to
  4) adds `realtime_start`. Only `value` (and `unit` in the tidy shape) is
  compared for revisions: a plain request's real-time period is always today
  and a superseded vintage's `realtime_end` changes, so comparing them would
  flag rows that did not change. Plain extracts re-fetch a look-back window
  (730 days before the earliest of the series' last dates); real-time
  extracts are re-fetched whole, since a new vintage can revise any date.

Keep live exploration small and polite: a few requests, one at a time.

## Conventions

- **Docstrings**: Google style with typed `Args:` / `Returns:` / `Raises:`;
  `interrogate` and the ruff `D`/`DOC` rules enforce this.
- **Typing**: `mypy --strict` and `ty` must pass; annotate everything.
- **Exceptions**: assign the message to a `msg` variable, then `raise` (ruff `EM`).
- **HTTP**: every request goes through the single `FredClient._request` choke
  point, which adds the key and `file_type`, handles retries and FRED
  error messages. Tests mock that method (or put a fake session
  underneath); never hit the network in the default test run.
- **Secrets**: the API key travels as the `api_key` query parameter. It is
  added only to the parameters handed to the session: log lines and error
  messages are built without it. `RedactFilter(["api_key"])`
  on the package and HTTP loggers masks it as a safety net; error answers
  are redacted, and transport errors are re-raised (same type) with the key
  masked and `from None`, so the original message never reaches a
  traceback. The CLI reads it only from `FRED_API_KEY`. Tests cover each of
  these; keep them.
- **Imports**: this package never imports fire directly; wrapkit's CLI helpers
  import it lazily.

## Tests

- `tests/conftest.py` records the throttle's sleeps instead of sleeping
  (autouse `sleeps`), with a fresh throttle history for every test.
- An autouse fixture sets `FRED_API_KEY` to a fake key for every test except
  the live one.
- Feed the fake FRED service in `tests/test_pyfred.py` (`FakeFred.request`,
  which applies the observation-date bounds and pages by `limit`/`offset`) by
  monkeypatching `FredClient._request` (the `client` fixture), or pass a
  `FakeSession`.
- New fixtures: keep them small, and say where they come from (a documented
  example or a live answer).
- CLI tests drive fire directly: `fire.Fire(core._Cli, command=[...])`.
- Add tests for every new behavior; keep coverage healthy.

## Citation and data terms

Both ship with the package, so they are part of the code's contract.

- **Citation.** `CITATION.cff` is the source of truth: `title` is the PyPI
  name (`pyfred-client`), `version` and `date-released` match the release, and
  the author e-mail is the GitHub no-reply address, never a personal one. The
  README "Citation" block repeats the version and points at the PyPI page. A
  release changes `pyproject.toml`, `CITATION.cff`, the README block and
  `uv.lock` together (a test and `publish.yml` check that they agree).
- **Data and terms.** The README section "Data and terms" opens with "The MIT
  License covers this code only, not the data." It names the provider, links
  its terms with the date they were read, gives the credit line users must
  use, lists the restrictions that apply (here: FRED's ban on storing,
  caching or archiving its content, and third-party copyrighted series) and
  says the project is not affiliated with or endorsed by the provider.
  Re-read the terms and update the section whenever the provider's terms
  change or a feature starts to keep or export data.
- **No data in the repo or the package.** Never commit data the terms do not
  let us redistribute, and never ship any in the sdist or wheel (the sdist
  holds only `src`, README, LICENSE, CHANGELOG, CITATION.cff and
  `pyproject.toml`). Test fixtures are small hand-written or documented
  examples, and `tests/fixtures/NOTICE.md` says where they come from.

## Git and releases

- Work on a branch (`feature/…`, `fix/…`, `chore/…`), open a PR, and squash-merge
  once CI is green.
- **Commit as the repo owner.** Do not skip hooks or bypass signing.
- **Releasing** (SemVer): move the `[Unreleased]` changelog items under a new
  version; bump the version in `pyproject.toml`, `CITATION.cff`, the README
  citation and `uv.lock` (`uv lock`); commit, push, wait for CI; then
  `git tag -a vX.Y.Z` and `gh release create vX.Y.Z`.
- Publishing: a published GitHub release triggers `.github/workflows/publish.yml` (uv build +
  `uv publish` via PyPI Trusted Publishing, environment `pypi`, no token). It checks that the
  tag, `pyproject.toml` and `CITATION.cff` agree first. wrapkit comes from PyPI (`>=0.4,<0.5`).
