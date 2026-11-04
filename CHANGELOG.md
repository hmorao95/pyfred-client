# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com),
and this project adheres to [Semantic Versioning](https://semver.org).

## [Unreleased]

### Fixed

- wrapkit is now pinned at v0.2.4 (was v0.2.2). Incremental updates keep
  codes such as `"NA"` as text when they read back the stored CSV (they
  were read as missing, so those rows turned into duplicates), and no
  longer crash when a compared column goes between missing and a value. A
  cache entry left half-written by a crash is re-fetched instead of raising.
- wrapkit is now pinned at v0.2.5 (was v0.2.4). Incremental updates match
  a numeric key whether it reads `110` or `110.0` (a key column turns
  float when a fetch has a gap in it), so a revised row replaces the
  stored one instead of being added next to it.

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

[Unreleased]: https://github.com/hmorao95/fred-api/compare/v0.1.1...HEAD
[0.1.1]: https://github.com/hmorao95/fred-api/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/hmorao95/fred-api/releases/tag/v0.1.0
