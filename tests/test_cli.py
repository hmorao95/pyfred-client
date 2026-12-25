"""This module tests pyfred.cli; the network is faked throughout."""

from __future__ import annotations  # For postponed evaluation of annotations

import json  # For reading raw JSON output
import logging  # For logging a line that quotes the key
import re  # For finding the README's commands
import shlex  # For splitting a command line
import sys  # For setting the command line main() reads
from pathlib import Path  # For the temporary folder
from typing import Any  # For loose fixture types

import fire  # For running commands the way the console script does
import pandas as pd  # For reading written CSV files
import pytest  # For fixtures, monkeypatching and raises

from fakes import (
    FAKE_KEY,  # For the fake key
    FakeFred,  # For the fake service
    FakeSession,  # For a queued fake session
    gdp_pages,  # For two pages of release 53
    series_meta,  # For the metadata of a made-up series
    session_client,  # For clients on a fake session
)
from pyfred import (
    EARLIEST,  # For the earliest real-time day
    KEY_ENV,  # For the key's variable name
    FredClient,  # For annotating the client
)
from pyfred import cli as cli_module  # For the CLI module under test


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #
@pytest.fixture
def cli(client: FredClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """This function returns the CLI class, building the fake-backed client, run from ``tmp_path``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli_module, "FredClient", lambda: client)
    return cli_module._Cli


def test_cli_browsing(cli: Any, fake: FakeFred) -> None:
    """This function checks that listings print without long notes."""
    listing = fire.Fire(cli, command=["series", "GNPCA,GDP"])
    assert "Synthetic Annual Series" in listing
    assert "Account Code" not in listing
    found = fire.Fire(
        cli, command=["search", "monetary", "--tags", "usa;m2", "--max-results", "1"]
    )
    assert "MSIM2" in found
    assert fake.calls[-1][1]["tag_names"] == "usa;m2"
    assert "1958-12-21" in fire.Fire(cli, command=["vintage-dates", "GNPCA"])
    assert "Category Four" in fire.Fire(cli, command=["category", "125"])
    assert "Category One" in fire.Fire(cli, command=["categories", "13"])
    assert "MSIALLP" in fire.Fire(cli, command=["category-series", "125"])
    assert "Test Release One" in fire.Fire(cli, command=["releases"])
    assert "Test Release Two" in fire.Fire(cli, command=["release", "53"])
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
    """This function checks that the bulk read prints a table or writes a file."""
    monkeypatch.chdir(tmp_path)
    session = FakeSession(*gdp_pages(), *gdp_pages())
    monkeypatch.setattr(cli_module, "FredClient", lambda: session_client(session))
    shown = fire.Fire(cli_module._Cli, command=["release-observations", "53", "--tidy"])
    assert "A191RL1Q225SBEA" in shown
    assert "Percent" in shown
    status = fire.Fire(
        cli_module._Cli, command=["release-observations", "53", "--out", "gdp.csv"]
    )
    assert "Wrote 5 rows" in status
    assert (tmp_path / "outputs" / "gdp.csv").exists()


def test_cli_observations_and_out(cli: Any, tmp_path: Path, fake: FakeFred) -> None:
    """This function checks that observations print, or are written to outputs/."""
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
    """This function checks that the look-back applies on later runs, not --start."""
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
    """This function checks that a zero-byte or header-only CSV is still a first run: --start applies."""
    target = tmp_path / "outputs" / "gnp.csv"
    target.parent.mkdir()
    target.write_text(content)
    fire.Fire(cli, command=["update-csv", "gnp.csv", "GNPCA", "--start", "1930"])
    assert fake.observation_calls()[-1]["observation_start"] == "1930-01-01"


def test_cli_update_csv_added_series(cli: Any, fake: FakeFred) -> None:
    """This function checks that a series added to a scheduled command is fetched from the file's first date."""
    options = ["--start", "1930", "--lookback-days", "365"]
    fire.Fire(cli, command=["update-csv", "gnp.csv", "GNPCA", *options])
    status = fire.Fire(cli, command=["update-csv", "gnp.csv", "GNPCA,GDP", *options])
    assert status.startswith("Wrote 4 new/revised rows")
    assert fake.observation_calls()[-1]["series_id"] == "GDP"
    assert fake.observation_calls()[-1]["observation_start"] == "1930-01-01"


def test_readme_update_commands(cli: Any, fake: FakeFred) -> None:
    """This function checks that the README's update-csv examples run one after the other."""
    readme = (Path(__file__).parents[1] / "README.md").read_text("utf-8")
    commands = re.findall(
        r"^uv run pyfred-client (update-csv .+)$", readme, re.MULTILINE
    )
    assert len(commands) > 1
    for series_id in ("DGS10", "DGS2"):
        fake.series[series_id] = series_meta(series_id, "Percent")
        fake.observations[series_id] = [{"date": "2026-11-02", "value": "1.5"}]
    for command in commands:
        assert "new/revised rows" in fire.Fire(cli, command=shlex.split(command))


def test_cli_excel_days_before_1900(
    cli: Any, fake: FakeFred, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that --out writes a column with days before 1900 as text, and says so."""
    fake.series["GDP"]["seriess"][0]["observation_start"] = "1899-12-31"
    fire.Fire(cli, command=["series", "GNPCA,GDP", "--out", "meta.xlsx"])
    listing = pd.read_excel(tmp_path / "outputs" / "meta.xlsx")
    assert list(listing["observation_start"]) == ["1929-01-01", "1899-12-31"]
    assert listing["observation_end"].dtype.kind == "M"
    assert "observation_start" in caplog.text
    fake.series["GDP"]["seriess"][0]["observation_start"] = "1900-01-01"
    fire.Fire(cli, command=["series", "GDP", "--out", "meta.xlsx"])
    listing = pd.read_excel(tmp_path / "outputs" / "meta.xlsx")
    assert list(listing["observation_start"]) == [pd.Timestamp("1900-01-01")]


def test_main_turns_errors_into_exit_code(
    cli: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """This function checks that an expected error prints one line and exits with code 1."""
    monkeypatch.setattr(
        sys, "argv", ["pyfred-client", "observations", "GDP", "--units", "pct"]
    )
    with pytest.raises(SystemExit) as excinfo:
        cli_module.main()
    assert excinfo.value.code == 1
    assert "Error: Unknown units 'pct'" in capsys.readouterr().err


def test_main_without_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """This function checks that the CLI without a key says how to set one."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(KEY_ENV)
    monkeypatch.setattr(sys, "argv", ["pyfred-client", "series", "GDP"])
    with pytest.raises(SystemExit):
        cli_module.main()
    assert "Error: No FRED API key" in capsys.readouterr().err


def test_main_runs_and_logs_to_file_without_key(
    cli: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that the log file records the run, never the key."""
    monkeypatch.setattr(
        sys,
        "argv",
        ["x", "observations", "GNPCA", "--log-file", "run.log", "--log-level", "info"],
    )
    cli_module.main()
    logging.getLogger("pyfred").debug("GET /fred/series?api_key=%s", FAKE_KEY)
    log = (tmp_path / "outputs" / "run.log").read_text("utf-8")
    assert "Fetched 5 observations of GNPCA" in log
    assert FAKE_KEY not in log


def test_cli_entry_point_runs_main(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that cli() runs main(), the console script's entry point."""
    calls: list[str] = []
    monkeypatch.setattr(cli_module, "main", lambda: calls.append("main"))
    cli_module.cli()
    assert calls == ["main"]
