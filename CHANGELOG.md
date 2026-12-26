# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com),
and this project adheres to [Semantic Versioning](https://semver.org).

## [Unreleased]

## [0.5.2] - 2026-12-26

### Fixed

- A client that replays a wrapkit snapshot (`WRAPKIT_SNAPSHOT=replay`) needs no
  API key. It stopped with "No FRED API key", although a replay sends nothing.
  Without a snapshot, or while one is recorded, a missing key gives the same
  error as before. A snapshot stores FRED content: the "Data and terms" section
  of the README now names it.

## [0.5.1] - 2026-12-26

### Fixed

- `update_csv` and `update-csv` left old values in a file whose series all run
  into the future: potential output (`GDPPOT`, `NGDPPOT`), the natural rate of
  unemployment (`NROU`), the Federal Reserve's projections (`FEDTARMD` and its
  sister series). The look-back was counted from the last projected date, so a
  later run of `GDPPOT` asked only for 2034 on, and one of `FEDTARMD` missed the
  current or the next year. It is now counted from today when the last stored
  date lies in the future. A file that also holds an ordinary series, such as
  `GDP`, was not affected. Every release since 0.1.0 has the fault. **Fetch such
  a file again**: run `update_csv` once with the file's first date as `start`
  (`update_csv(path, "GDPPOT", start="1949")`), or delete the file and run the
  command again. `update-csv` ignores `--start` once the file has rows.
- A series added to an existing file got only the two years of the look-back,
  without a message, and later runs never filled the gap. It is now fetched from
  the first date stored in the file. Every release since 0.1.0 has the fault,
  and a later run cannot tell such a gap from a short series. **If you added a
  series to a file**, run `update_csv` once for that series with the file's first
  date as `start` (`update_csv(path, "DGS30", start="2020")`), or delete the file
  and run the command again.
- Excel output stored days before 1900 as negative numbers, which Excel shows as
  `#####`: pandas and openpyxl write them so, and Excel has no such dates. A
  date column that holds one is now written as `YYYY-MM-DD` text, the whole
  column, with a warning in the log; `pandas.read_excel` returns text for it, no
  longer dates. This applies to `to_excel` and to `--out` with an `.xlsx` name.
  Write such workbooks again if you open them in Excel; the values were right.
- `vintage_dates` and `vintage-dates` given several series answered for the first
  one and dropped the others without a message. They now raise `ValueError`.
- `update_csv` on a file with other columns (the tidy shape against the default
  one) advised `allow_schema_change=True`, an option it does not have. The error
  now names both sets of columns and says to use the options the file was made
  with, or another file.

### Documentation

- The help text of `update-csv --start` said that every later run uses the
  look-back. A real-time query has none: from the second run on it re-fetches
  every observation, those before `--start` included. The help text and the
  README now say so, and that `update_csv` in Python keeps to a `start` passed on
  every run.
- The second `update-csv` example of the README updates the same file as the
  first and lacked its `--tidy`, so it stopped with an error.

## [0.5.0] - 2026-12-24

### Fixed

- `observations(..., output_type=4)` (first releases) without a real-time
  period asked FRED for today only, its default, so it returned the values
  first released today: usually none. It now asks for the whole period,
  `EARLIEST` to `LATEST`, as does `--output-type 4` on the command line. A
  real-time period or `vintage_dates` you pass is sent unchanged, and output
  types 2 and 3 still cover today's vintage unless you pass one. If you kept a
  CSV with `update_csv(..., output_type=4)` and no period, delete it and run
  `update_csv` again.
- A series that begins before 1677, such as `CPIUKA` (consumer prices in the
  United Kingdom), raised `OutOfBoundsDatetime` in `observations`, as did a
  listing or a release that includes one. Its `date` column (in a listing,
  `observation_start`) is now `datetime64[us]`; for every other request it
  stays `datetime64[ns]`.

### Changed

- `update_csv` runs on wrapkit's shared update, `update_frame`, instead of
  chaining `read_existing`, `select_new` and `upsert` itself. What it adds,
  keeps and returns is unchanged, but:
  - the first run sorts the extract by the key (series, date, and
    `realtime_start` for a real-time query) as later runs already did; it used
    to keep the fetch order;
  - a stored file with other columns (the tidy shape against the default
    one, for example) raises `wrapkit.incremental.SchemaChangeError` instead
    of being merged into a mixed file.
- Require wrapkit 0.11.8 (`wrapkit>=0.11.8,<0.12`), which updates a CSV with
  dates before 1677 with pandas 2 too. Since 0.11.7 it also keeps rows whose
  text codes differ only in trailing zeros (`12` and `12.0`).
- Require wrapkit 0.10 (`wrapkit>=0.10,<0.11`). Every answer the client receives is now recorded with its time and hashes, the client can record and replay snapshots, and files written through `wrapkit.io.write_frame` are now the same bytes on every run and OS (CSV with `\n` line endings).
- The test fixtures are now synthetic: every value, title, name, note and
  count from FRED's documentation examples was replaced with made-up ones.
- Require wrapkit 0.9 (`wrapkit>=0.9,<0.10`).
- Require wrapkit 0.8 (`wrapkit>=0.8,<0.9`).
- Error messages built from FRED's answers are masked by the client's own
  filter (`BaseClient._mask`), which masks the key and `api_key=<value>` as
  the module's separate `RedactFilter` did; that filter is gone. Messages
  are unchanged.
- `FredClient` is built on wrapkit's `BaseClient` (`wrapkit.client`), which
  now provides the session handling, the User-Agent, the timeout, the
  throttle, the retries and the masking of the key. The constructor,
  methods, return values, errors (a missing key is still a `ValueError`),
  the rate limit, how the key is sent and the CLI are unchanged. Small
  differences:
  - `repr()` also shows the timeout (`FredClient(api_key=set, timeout=60.0)`);
  - the client can be closed (`close()`, or a `with` block), which closes a
    session it created; `session` is now a read-only property, and the
    client has `user_agent`, `retries` and `base_url` attributes;
  - the User-Agent is sent with each request rather than set on the
    client's own session; a caller's session that sets a User-Agent of its
    own still keeps it, but one left with requests' default now sends the
    client's;
  - the DEBUG line of an API version 2 request lists its query like a
    version 1 one (`GET v2/release/observations release_id=53&limit=500000&format=json`)
    instead of as a Python list.
- Require wrapkit 0.7 (`wrapkit>=0.7,<0.8`).
- Require wrapkit 0.6 (`wrapkit>=0.6,<0.7`), whose `write_frame`
  refuses Excel output to a `.xls` name instead of writing an `.xlsx`
  workbook under it.
- Every import carries a comment on what the module uses it for, and every
  docstring summary starts with "This module", "This class", "This method" or
  "This function".

## [0.4.1] - 2026-12-14

### Security

- Requires wrapkit 0.5 (was 0.4.0 or later), which carries wrapkit 0.4.1's
  security fixes. Excel output stored text starting with `=` from the API as a
  live formula, which ran when the file was opened; it is now stored as text.
  A key logged by a child logger reached the console and `--log-file`
  unmasked. An unexpected CLI error printed its traceback, with any key in a
  URL, in clear; it is now masked and exits 1.

## [0.4.0] - 2026-12-12

### Changed

- Pre-commit hooks are pinned to commit SHAs and also check `pyproject.toml`,
  the lockfile and the GitHub workflows (validate-pyproject, uv-lock, zizmor,
  actionlint, check-github-workflows).
- `CLAUDE.md` now only points to `AGENTS.md`, which gains guidance on writing
  for human readers and on code review. An `.editorconfig` and a
  pull-request template are added.
- Code moved to the standard wrapper layout: `core.py` is split into
  `cli.py` (the Fire CLI and `main`, plus a new `cli` entry point),
  `client.py` (`FredClient` and its constants), `exceptions.py`
  (`RateLimitError`), `queries.py` (argument checks, `UNITS`, `FREQUENCIES`,
  `AGGREGATIONS`, `OUTPUT_TYPES`, `EARLIEST`, `LATEST`) and `frames.py`;
  `__version__` is defined in `pyfred/__init__.py`. The `pyfred-client`
  console script now targets `pyfred.cli:cli`. Public imports from `pyfred`
  are unchanged.

### Removed

- The `pyfred.core` module, whose code moved to the modules listed
  above. It was never documented; import from `pyfred` instead.

### Security

- GitHub Actions are pinned to commit SHAs, checkouts no longer keep the
  token, workflows default to read-only permissions (write access only in
  the job that needs it), and Dependabot waits seven days before proposing
  a new release.

## [0.3.0] - 2026-12-11

### Added

- `FredClient.release_observations(release_id)` and the
  `release-observations` command: every series of a release in bulk, through
  FRED API version 2 (`fred/v2/release/observations`, launched 4 November
  2025). It reads up to 500,000 observations a request and follows FRED's
  cursor. Release 53 (12,715 series) takes three requests and about 20 seconds.
  The output has the default or tidy shape of `observations`, and the tidy units
  come from the same answer. The key goes in an `Authorization: Bearer` header.
  When a series is updated during the read, the whole release is read again (up
  to three reads in all), as FRED advises.
- `pyfred.DEFAULT_RATE` (0.5 a second, the `Crawl-delay: 2`) and `pyfred.V2_URL`.

### Changed

- The request rate can now go up to FRED's documented limit:
  `FredClient(requests_per_second=2)` sends 120 requests a minute. The
  default is unchanged: one request every 2 seconds (`DEFAULT_RATE`), which
  `None` and `0` still mean. `pyfred.RATE_LIMIT` is now that ceiling: 120 a
  minute for v1 and 2 a second for v2 (its `requests_per_second` is now
  `None`, its `interval` 0.5 s). A rate above 2 a second still raises
  `RateLimitError`.

### Fixed

- The User-Agent now names the installed version (it said `0.1`).

## [0.2.0] - 2026-12-06

### Changed

- Renamed to `pyfred-client` (was `fred-api`): the PyPI distribution, the console command and
  the repository. The import package stays `pyfred`.
- Published to PyPI as `pyfred-client`; wrapkit now comes from PyPI (`wrapkit>=0.4,<0.5`).

### Added

- README section "Data and terms" (replaces "Data source & license"): the MIT
  License covers the code only; FRED's terms prohibit storing, caching or
  archiving FRED content, which `update_csv`, `to_parquet` and `--out` files
  do; copyrighted series need their owner's permission. The terms link now
  goes to https://fred.stlouisfed.org/legal.
- `tests/fixtures/NOTICE.md`: where the fixtures come from.

### Changed

- **Breaking:** Python 3.12 is now the minimum supported version (3.10 reached
  end of life in October 2026); 3.10 and 3.11 users keep the last release that
  supports them (0.1.4). CI runs on 3.12.
- Lock refreshed; soupsieve 4.x (security fixes).
- Author contact in `pyproject.toml` and `CITATION.cff` is now the GitHub
  noreply address.
- FRED's request limit is enforced strictly. `pyfred.RATE_LIMIT` states it:
  120 requests a minute per key
  ([errors](https://fred.stlouisfed.org/docs/api/fred/errors.html)) and
  `Crawl-delay: 2` in the API host's robots.txt, so one request every
  2 seconds. The default `requests_per_second` is now `None`, the limit's
  rate (0.5 a second; was 1.5). `None` and `0` no longer turn the throttle
  off, and a faster rate raises the new `pyfred.RateLimitError` (a
  `ValueError`) when the client is built. All clients in a process share
  one budget.
- A 429 is retried only after a full minute: FRED sends no `Retry-After` and
  counts its limit per minute, so an earlier retry would fall in the same
  window.

### Removed

- **Breaking:** the on-disk response cache is gone, since FRED's terms
  prohibit storing or caching its content. The `cache_dir` and
  `cache_ttl_hours` arguments of `FredClient`, its `cache_dir` attribute and
  the `pyfred.DEFAULT_CACHE_DIR` constant are removed (passing either
  argument now raises `TypeError`), and the CLI no longer caches. Every call
  now goes to the API, so a repeated call is a new request; each one still
  waits its turn at the strict shared throttle (one request every 2
  seconds). The client still remembers each series' metadata for the tidy
  `unit` column while it lives. The old cache folder, `~/.cache/pyfred`, is
  no longer read or written and can be deleted by hand.

## [0.1.4] - 2026-12-01

### Added

- CI runs the live smoke test against the real FRED API, with the
  `FRED_API_KEY` repository secret. Pull requests from forks skip it.

### Fixed

- wrapkit is now pinned at
  [v0.2.10](https://github.com/hmorao95/wrapkit/releases/tag/v0.2.10) (was
  v0.2.9): a cached answer whose file time is ahead of the clock is now
  fetched again instead of being served as fresh.
- `update-csv --start` was dropped when the CSV existed but was empty or held
  only a header, although such a file is written from scratch like a missing
  one. `--start` now applies until the file holds an observation; later runs
  re-fetch from the look-back, as documented.
- `raw()` (and `fred-api raw`) sent a list or tuple value as its Python repr
  (`['usa', 'm2']`). Lists are now joined as FRED expects: with `;` for
  `tag_names` and `exclude_tag_names`, with `,` otherwise (`vintage_dates`).

## [0.1.3] - 2026-11-18

### Fixed

- On Windows, a clone whose path has non-ASCII characters (such as
  `C:\Users\João\...`) left `pyfred` unimportable when `uv sync` built the
  environment on Python 3.10 or 3.11, which read the editable install's `.pth`
  file in the ANSI code page. The development environment now defaults to
  Python 3.12 (`.python-version`), which reads it as UTF-8. CI still runs the
  checks on 3.10. The README gives workarounds for 3.10 and 3.11.

### Security

- wrapkit is now pinned at
  [v0.2.9](https://github.com/hmorao95/wrapkit/releases/tag/v0.2.9) (was
  v0.2.6), which brings these fixes:
  - The API key is now also masked in records from `urllib3.connection`,
    `urllib3.poolmanager` and `httpcore`. urllib3 logs the full request URL,
    key included, at WARNING when a response's headers fail to parse. Those
    loggers were not covered, so a script or notebook with root log handlers
    could log the key in clear.
  - Cache entries are written through a temp file created exclusively under a
    random name, owner-only on POSIX. Another account that can write the
    cache directory can no longer redirect the write to another file, and two
    writes of the same entry no longer break each other. An entry that is not
    a regular file is ignored.
  - The CLI's one-line error message is masked by wrapkit too. pyfred
    already masked the key in HTTP and transport errors, so this is a second
    layer; the output is unchanged.
  - Also from v0.2.7 and v0.2.8:
    - Month bounds written `2024-6`, `06/2024`, `Jun 2024` or `2024.06` now
      cover the whole month; as an `end` they used to stop at the month's
      first day.
    - The SDMX month spelling `2024-M06` now means June 2024. It was read as
      1 January 2024, so an `end` bound kept only that day.
    - With `--log-file`, the traceback of a failed command now has the key
      masked as the log lines do. pyfred already re-raises transport errors
      with the key masked, so this too is a second layer.
    - A failed TLS certificate check now fails at once. It used to be retried
      four times, about 15 s of waiting, before the same error.
    - A cache lifetime of 0 now always refetches. An entry written a moment
      earlier could still be served when its file time was a hair ahead of
      the clock.
    - `--out ./data.csv` now writes to the current directory, as a path with
      a folder should; it used to land in `outputs/data.csv`.

## [0.1.2] - 2026-11-04

### Fixed

- wrapkit is now pinned at v0.2.6 (was v0.2.2), which brings these fixes:
  - Codes such as `"NA"` (Namibia) stay text when the stored CSV is read back;
    they used to turn blank, so those rows were re-added as duplicates.
  - Stored numbers read back exactly, so on pandas before 3.1 unchanged values
    no longer count as revisions and rewrite the file on every run.
  - Comparing a column that goes between missing and a value no longer crashes
    the update.
  - A numeric key matches whether it reads `110` or `110.0`, so a revised row
    replaces the stored one instead of being added next to it.
  - A cache entry left half-written by a crash is fetched again instead of
    raising.

## [0.1.1] - 2026-11-03

### Changed

- `.gitignore` now also ignores LaTeX build files (`*.aux`, `*.log`,
  `*.synctex.gz`, `*.fdb_latexmk` and the like) and Jupyter checkpoints
  (`.ipynb_checkpoints/`). No change to the package.

## [0.1.0] - 2026-11-03

### Added

- `FredClient` for the FRED and ALFRED API of the Federal Reserve Bank of
  St. Louis: `observations`, `series`, `search`, `vintage_dates`, `category`,
  `categories`, `category_series`, `releases`, `release`, `release_series`,
  `tags`, any other endpoint (`raw`), the `to_csv`/`to_excel`/`to_parquet`/
  `to_json` writers, `new_observations` and `update_csv`.
- Observations of several series at once (one request each), with FRED's
  `units` transformations (`UNITS`), `frequency` aggregation (`FREQUENCIES`,
  `AGGREGATIONS`) and inclusive observation periods (`2024`, `2024-Q2`,
  `2024-06`, a day).
- ALFRED real-time data: `realtime_start`/`realtime_end` (`EARLIEST`,
  `LATEST`), `vintage_dates` (sent 2,000 at a time) and `output_type` 1 to 4
  (`OUTPUT_TYPES`); real-time frames carry the real-time period of every
  value, with `realtime_end` NaT for "still current".
- Typed frames: values as float64 (FRED's `.` as NaN), days as timestamps,
  `last_updated`/`created` as UTC timestamps; a tidy long frame
  (`tidy=True`) with the unit from the series metadata and the
  transformation; polars output (`as_polars=True`, `polars` extra).
- Paging at each endpoint's documented maximum `limit` (100,000
  observations, 10,000 vintage dates, 1,000 for the listings).
- The API key from `api_key` or `FRED_API_KEY`, with a clear error when it
  is missing. It is never logged (log lines are built without it; a redaction
  filter masks it on the package and HTTP loggers), never part of a cache key
  or file name and never quoted in an error message (error answers and
  transport errors are redacted).
- Incremental CSV updates (long or tidy) that re-fetch a look-back window
  (two years by default) and upsert on series and date, plus
  `realtime_start` for real-time extracts.
- On-disk JSON cache (12 h), a client-side throttle under FRED's 120 requests
  a minute, retries with back-off.
- python-fire CLI (`fred-api`) with `observations`, `series`, `search`,
  `vintage-dates`, `category`, `categories`, `category-series`, `releases`,
  `release`, `release-series`, `tags`, `raw` and `update-csv`, `--out` to
  CSV/Excel/Parquet/JSON, `--log-level` and `--log-file`.
- Shared plumbing from [wrapkit](https://github.com/hmorao95/wrapkit) v0.2.2
  (logging and redaction, cache, retries and throttle, tidy and polars
  helpers, incremental upserts, writers, the CLI runner).
- Network-mocked test suite with fixtures modelled on the documented
  examples, one opt-in live test (needs a key), Sphinx docs.

[Unreleased]: https://github.com/hmorao95/pyfred-client/compare/v0.5.2...HEAD
[0.5.2]: https://github.com/hmorao95/pyfred-client/compare/v0.5.1...v0.5.2
[0.5.1]: https://github.com/hmorao95/pyfred-client/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/hmorao95/pyfred-client/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/hmorao95/pyfred-client/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/hmorao95/pyfred-client/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/hmorao95/pyfred-client/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/hmorao95/pyfred-client/compare/v0.1.4...v0.2.0
[0.1.4]: https://github.com/hmorao95/pyfred-client/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/hmorao95/pyfred-client/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/hmorao95/pyfred-client/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/hmorao95/pyfred-client/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/hmorao95/pyfred-client/releases/tag/v0.1.0
