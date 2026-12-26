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

- `src/pyfred/`: the package.
  - `__init__.py`: re-exports the public API and holds `__version__`.
  - `__main__.py`: only enables `python -m pyfred` (runs `cli.cli`).
  - `cli.py`: the Fire CLI (`_Cli`, `main()`) and the console-script entry
    point `cli()`.
  - `client.py`: `FredClient` (a wrapkit `BaseClient`), the only module
    that makes HTTP requests (`_request`, the retry policy), with `BASE_URL`,
    `V2_URL`, `KEY_ENV`, `RATE_LIMIT` and `DEFAULT_RATE`.
  - `exceptions.py`: wrapkit's `RateLimitError`, re-exported.
  - `queries.py`: the argument checks and query parameters, with `UNITS`,
    `FREQUENCIES`, `AGGREGATIONS`, `OUTPUT_TYPES`, `EARLIEST` and `LATEST`.
  - `frames.py`: the typed listings, observation frames, the tidy shape and
    the series and dates of a stored extract.
- `tests/`: network-mocked pytest suite, one `test_<module>.py` per module,
  plus `test_live.py` (one test marked `live`, skipped without
  `FRED_API_KEY`). `fakes.py` holds the fake service and session;
  `conftest.py` the shared fixtures. `tests/fixtures/` holds synthetic answers
  in the shape of FRED API answers, with made-up values, titles and names;
  keep any new fixture synthetic (see below).
- `docs/`: Sphinx site (the Docs workflow builds it; Pages deploys only once
  the repo is public).
- `outputs/`: default destination for CLI extracts (contents gitignored).

Shared plumbing comes from [`wrapkit`](https://github.com/hmorao95/wrapkit),
pinned by git tag in `pyproject.toml`: the package logger, secret redaction,
the client base class (`wrapkit.client.BaseClient`: the session and its
closing, the User-Agent, the timeout, the throttle, the retries, the request
log line and the key's masking, configured by class attributes such as
`rate_limit`, `default_rate`, `retry_policy`, `key_env`, `key_params` and
`force_user_agent`), the CLI log handlers and the `main()` runner, period parsing,
the tidy frame and polars conversion, the incremental helpers
(`read_existing`, `select_new`, `update_frame`), the file writer and the Fire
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

`uvx pre-commit run --all-files` runs the hooks in `.pre-commit-config.yaml`
(install them once with `uvx pre-commit install`). Besides ruff, codespell,
mypy and ty, they check `pyproject.toml` (validate-pyproject), that `uv.lock`
matches it (uv-lock), and the workflows (zizmor, actionlint,
check-github-workflows). mypy and ty run through `uv run` at the locked
versions; every other hook is pinned to a commit SHA. Update them with
`uvx pre-commit autoupdate --freeze`, then set ruff and codespell back to the
versions in `uv.lock` if it moved them past those.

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

**Confirmed live, API version 2** (with a key, 11 December 2026):

- `GET https://api.stlouisfed.org/fred/v2/release/observations?release_id=53&limit=3`
  with `Authorization: Bearer <key>` answers `{"has_more": true,
  "next_cursor": "A001RD3A086NBEA,1932-01-01", "release": {...}, "series":
  [{"series_id", "title", "frequency", "units", "seasonal_adjustment",
  "last_updated": "2026-09-30T12:59:40Z", "copyright_id", "notes",
  "observations": [{"date", "value"}]}]}`. `has_more` is a JSON boolean
  (the docs say a string, so `_truthy` accepts both). A series cut by a page
  boundary appears on both pages. The answer carries a `Date` header; FRED
  sends no rate-limit headers.
- Errors are `{"code": 404, "message": "The release does not exist."}`, and
  without the header `401` `"Missing or invalid credentials."`.
- Release 53 in full (default `limit` 500,000): 12,715 series, 1,405,806
  observations, three pages, about 20 s at 2 requests a second.
- The docs: no date, transformation or real-time parameters; `last_updated`
  may change while a release is read, and FRED advises reprocessing the
  whole release then. `release_observations` re-reads (at most
  `_V2_RESTARTS` times) when a series' stamp differs between pages or is no
  earlier than the server's `Date` of the first answer.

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
- Observation values are text (`"100.5"`). That a missing value is `"."`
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
  API host's robots.txt sets `Crawl-delay: 2`. `RATE_LIMIT` is FRED's
  ceiling (120 a minute; v2 documents 2 a second, the same spacing);
  `DEFAULT_RATE` is the polite default, the `Crawl-delay` (one request every
  2 seconds), used when `requests_per_second` is `None` or `0`. Callers may
  opt into any rate up to the ceiling, never beyond; the shared throttle
  cannot be turned off. FRED sends no `Retry-After`, so a 429 is retried
  only after a full minute (`_FredRetryPolicy`).

**Decided:**

- No keyless fallback to `fredgraph.csv`: it cannot do real-time queries,
  differs in format (empty cells, joined columns, per-series date bounds), and
  the host refused scripted connections here. The key is free.
- `9999-12-31` ("still current") becomes NaT, since pandas cannot hold that
  date; `1776-07-04` fits.
- A `date` or `observation_start` column with a day before 1677 is
  `datetime64[us]`; every other date column stays `datetime64[ns]`.
- `output_type=4` without a real-time period or vintage dates sends `EARLIEST`
  to `LATEST`. Types 2 and 3 keep FRED's default (today), because every vintage
  of a long series can exceed the cap of 2,000 per request.
- Upsert keys: `series_id` + `date`; a real-time extract (any of
  `realtime_start`, `realtime_end`, `vintage_dates`, or `output_type` 2 to
  4) adds `realtime_start`. Only `value` (and `unit` in the tidy shape) is
  compared for revisions: a plain request's real-time period is always today
  and a superseded vintage's `realtime_end` changes, so comparing them would
  flag rows that did not change. Plain extracts re-fetch a look-back window
  (730 days before the earliest of the series' last dates, or before today
  when that date is a projection's); a series the file does not hold is
  fetched from the file's first date. Real-time extracts are re-fetched
  whole, since a new vintage can revise any date.
- Excel output writes a date column with a day before 1900 as ISO text
  (`_write_frame`): pandas with openpyxl stores such days as negative numbers.

Keep live exploration small and polite: a few requests, one at a time.

## Conventions

- **Docstrings**: Google style with typed `Args:` / `Returns:` / `Raises:`;
  `interrogate` and the ruff `D`/`DOC` rules enforce this.
- **Typing**: `mypy --strict` and `ty` must pass; annotate everything.
- **Exceptions**: assign the message to a `msg` variable, then `raise` (ruff `EM`).
- **HTTP**: every request goes through `BaseClient._send` (throttle,
  retries, transport-error redaction): v1 calls through `_request`, which
  adds the key and `file_type`; v2 calls through `_request_v2`, which sends
  the key as an `Authorization: Bearer` header and returns the server's
  `Date`. Behaviour specific to FRED lives in documented `BaseClient` hooks:
  `_resolve_key` (a missing key is a `ValueError` at construction, unless a
  snapshot is replayed), `_check` (an error answer becomes a short, keyless
  `RuntimeError`) and `_decode_json` (the answer must be a JSON object without
  `error_message`); `retry_policy` is `_FredRetryPolicy` (a 429 waits a full
  minute). Never override other private `BaseClient` methods.
  `force_user_agent` is off: a caller's session that sets a User-Agent keeps
  it. Tests mock `_request` (or put a fake session underneath); never hit
  the network in the default test run.
- **Secrets**: the API key travels as the `api_key` query parameter. It is
  added only to the parameters handed to the session: log lines and error
  messages are built without it. `BaseClient` (through `key_params`)
  installs a `RedactFilter` for `api_key` on the package and HTTP loggers as
  a safety net; error messages built from answers are masked with the same
  filter (`self._mask`, which also masks the key in use by value), and
  transport errors
  are re-raised (same type) with the key masked and `from None`, so the original message never reaches a
  traceback. The CLI reads it only from `FRED_API_KEY`. Never write the key
  to a file or put it in a file name. Tests cover each of these; keep them.
- **Imports**: this package never imports fire directly; wrapkit's CLI helpers
  import it lazily.

## Tests

- `tests/conftest.py` records the throttle's sleeps instead of sleeping
  (autouse `sleeps`, built on the `wrapkit.testing` fixtures
  `wrapkit_fresh_throttles` and `wrapkit_sleeps`: a fake clock that only
  sleeps move, and no jitter), with a fresh throttle history for every
  test. `cli_logger_fixture` removes the CLI's log handlers after each test.
- An autouse fixture sets `FRED_API_KEY` to a fake key for every test except
  the live one.
- Feed the fake FRED service in `tests/fakes.py` (`FakeFred.request`,
  which applies the observation-date bounds and pages by `limit`/`offset`) by
  monkeypatching `FredClient._request` (the `client` fixture), or pass a
  `FakeSession`.
- New fixtures: keep them small, and say where they come from (a documented
  example or a live answer).
- CLI tests drive fire directly: `fire.Fire(cli._Cli, command=[...])`.
- Add tests for every new behavior; keep coverage healthy.

## Citation and data terms

Keep `CITATION.cff` and the README citation in step with each release (the
author e-mail is the GitHub no-reply address), and keep the README "Data and
terms" section true: the MIT License covers the code only, FRED's terms and
credit line are stated, and nothing that FRED's terms forbid redistributing is
committed or shipped in the package.

## Writing for human readers

- Code comments, docstrings, docs, changelog entries, commit messages and PR
  descriptions are read later by someone who was not in the session that
  wrote them. Write for that person.
- Describe the final code and what you verified, not what you tried. Start
  with the behaviour a user sees, or the problem being fixed, then the
  implementation. Name functions, files and parameters as they are spelled
  in the code.
- Leave out rejected approaches, intermediate edits, the tools and local
  commands you used, branch or draft status and the history of the session,
  unless the reader needs them to understand the change.
- A PR description says what changed and why. It does not list the checks CI
  runs; it does mention what a reviewer cannot see from CI, such as a run
  against the live service or a decision about the source's data terms.
- Keep existing comments that are still useful; change them only when the
  change makes them wrong.
- Before you finish, reread each text you changed as a reader who has none of
  the session's context.

## Code review

- Review thoroughly: report bugs, regressions, missing or weak tests, unclear
  code, needless complexity and anything that departs from this guide.
- Number the findings and order them from most to least severe. Give the file
  and line for each, and say whether it blocks the merge.
- Review the change itself: leave pre-existing problems in code it does not
  touch out of the review, and do not hold human authors to rules meant only
  for agents (committing as the repo owner, for example).

## Git and releases

- Work on a branch (`feature/…`, `fix/…`, `chore/…`), open a PR, and squash-merge
  once CI is green.
- **Commit as the repo owner.** Do not skip hooks or bypass signing.
- **Releasing** (SemVer): move the `[Unreleased]` changelog items under a new
  version; bump the version in `pyproject.toml`, `__version__` in
  `src/pyfred/__init__.py`, `CITATION.cff`, the README citation and
  `uv.lock` (`uv lock`); commit, push, wait for CI; then
  `git tag -a vX.Y.Z` and `gh release create vX.Y.Z`.
- Publishing: a published GitHub release triggers `.github/workflows/publish.yml` (uv build +
  `uv publish` via PyPI Trusted Publishing, environment `pypi`, no token). It checks that the
  tag, `pyproject.toml`, `__version__` and `CITATION.cff` agree first. wrapkit comes from PyPI (`>=0.10,<0.11`).
