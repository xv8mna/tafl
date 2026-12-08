"""The periods in which Tafl's rules of a time zone (Polars' own copy) give other local times than
the zone's current rules (Python's zoneinfo with the tzdata package): the table that
tools/zone_periods.py writes into tafl.api._zone_periods."""

import concurrent.futures
import datetime as dt
import functools
import importlib.util
import re
import zoneinfo
from pathlib import Path

import polars as pl
import pytest

from tafl.api import _zone_periods, expressions, ranges

tzdata = pytest.importorskip("tzdata")  # a dependency on Windows only (pyproject.toml): the table is of its rules

ROOT = Path(__file__).resolve().parents[1]


def _locked(package: str) -> str:
    """The version of ``package`` in requirements.lock: the tests of a release and the download use it."""
    lock = (ROOT / "requirements.lock").read_text(encoding="utf-8")
    return re.search(rf"^{package}==([^\s;\\]+)", lock, re.MULTILINE)[1]


# The weekly run with the newest versions has others: there the table can't be of the versions that Tafl runs
# with, but its periods must still be found again (a newer Polars or tzdata with other periods shows there).
_LOCKED_ONLY = pytest.mark.skipif(
    (pl.__version__, tzdata.__version__) != (_locked("polars"), _locked("tzdata")),
    reason="not the versions of requirements.lock (the weekly run with the newest versions)",
)


def _tool():
    spec = importlib.util.spec_from_file_location("zone_periods", ROOT / "tools" / "zone_periods.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


def _offsets(zone: str, moment: dt.datetime) -> tuple[dt.timedelta, dt.timedelta]:
    """The offsets of ``zone`` at ``moment`` by Polars' rules and by Python's."""
    polars = pl.Series([moment]).dt.convert_time_zone(zone).dt.replace_time_zone(None)[0] - moment.replace(tzinfo=None)
    return polars, moment.astimezone(zoneinfo.ZoneInfo(zone)).utcoffset()


@_LOCKED_ONLY
def test_the_table_is_of_the_versions_of_polars_and_tzdata_that_tafl_runs_with():
    """After an update of either, tools/zone_periods.py writes the table again."""
    assert (_zone_periods.POLARS, _zone_periods.TZDATA) == (pl.__version__, tzdata.__version__)


@functools.cache
def _compared():
    """The tool, its comparison of the zones of the table (a third of a second each) and the periods
    that it finds."""
    tool = _tool()
    zones = list(_zone_periods.PERIODS)
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        compared = dict(zip(zones, pool.map(tool.offsets, zones), strict=True))
    return tool, compared, {zone: tool.periods(zone, compared[zone]) for zone in zones}


def test_the_comparison_finds_the_periods_of_the_table_again():
    """The tool compares all zones; a zone that the table leaves out has the same local times in
    both (with the versions above; the release compares all of them). Here only the zones of the
    table. In the periods both rules' local times differ by an hour at most: by that, Filter rows
    and Find take a typed local time two hours or more inside a period
    (ranges.typed_period_problem)."""
    _, compared, found = _compared()
    assert {zone: tuple(periods) for zone, periods in found.items()} == _zone_periods.PERIODS
    largest = max(abs(theirs - ours) for _, polars, python in compared.values() for theirs, ours in zip(polars, python, strict=True))
    assert largest == 3600 and largest < ranges._TYPED_MARGIN  # an hour (Africa/Casablanca, America/Vancouver, ...)


@_LOCKED_ONLY
def test_the_tool_writes_the_file_of_the_table_as_it_is():
    """With the versions of the table in its first lines."""
    tool, _, found = _compared()
    assert tool.module_text(found) == (ROOT / "src" / "tafl" / "api" / "_zone_periods.py").read_text(encoding="utf-8")


def test_the_zones_whose_formulas_have_the_older_rules_too_are_those_that_ranges_names():
    """In their periods a formula's timezone() gives other local times than the current rules too:
    DuckDB's copy of the rules is older there as well (America/Winnipeg, Cuba, the zones of Brazil
    in 1965, Europe/Dublin in 1925, ...). A stop's advice that names UTC says so for them, and puts
    date-times without a time zone first. At the start, the middle and the last second of each
    period (from 1800 on: neither rules have a clock change before)."""
    since = int(dt.datetime(1800, 1, 1, tzinfo=dt.UTC).timestamp())
    moments = [
        (zone, second)
        for zone, periods in _zone_periods.PERIODS.items()
        for start, end in periods
        for second in sorted({max(start, since), (max(start, since) + end) // 2, end - 1})
    ]
    frame = pl.DataFrame({"Z": [zone for zone, _ in moments], "S": [second * 1_000_000 for _, second in moments]})
    frame = frame.with_columns(pl.col("S").cast(pl.Datetime("us", "UTC")))
    local = expressions.evaluate(frame, "timezone([Z], [S])").to_list()
    epoch = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
    current = [(epoch + dt.timedelta(seconds=second)).astimezone(zoneinfo.ZoneInfo(zone)).replace(tzinfo=None) for zone, second in moments]
    old = {zone for (zone, _), theirs, ours in zip(moments, local, current, strict=True) if theirs != ours}
    assert old == ranges._OLD_IN_FORMULAS
    assert "America/Vancouver" not in old  # DuckDB has its current rules: -07:00 all year from 2026-11-01 on


@pytest.mark.parametrize(
    ("zone", "start", "end"),
    [
        ("America/Vancouver", dt.datetime(2026, 11, 1, 9), dt.datetime(2027, 3, 14, 10)),  # from then on: -07:00 all year
        ("Africa/Casablanca", dt.datetime(2026, 9, 20, 1), dt.datetime(2027, 2, 7, 2)),
        ("Europe/Chisinau", dt.datetime(2022, 3, 27), dt.datetime(2022, 3, 27, 1)),  # an hour at each clock change
        ("America/Winnipeg", dt.datetime(2026, 11, 1, 7), dt.datetime(2027, 3, 14, 8)),
    ],
)
def test_a_period_of_the_table_is_where_polars_and_python_differ(zone, start, end):
    """Told by the offsets themselves, without the tool: the same just before the period and at
    its end, others in its first and its last second."""
    start, end = start.replace(tzinfo=dt.UTC), end.replace(tzinfo=dt.UTC)
    second = dt.timedelta(seconds=1)
    assert (int(start.timestamp()), int(end.timestamp())) in _zone_periods.PERIODS[zone]
    for moment, same in ((start - second, True), (start, False), (end - second, False), (end, True)):
        polars, python = _offsets(zone, moment)
        assert (polars == python) is same, (zone, moment, polars, python)


@pytest.mark.parametrize("zone", ["Europe/Berlin", "America/New_York", "Asia/Tokyo", "UTC"])
def test_a_zone_that_the_table_leaves_out_has_the_same_offsets(zone):
    assert zone not in _zone_periods.PERIODS
    for year in (1850, 1950, 2026, 2027, 2050, 2099):
        for month in (1, 7):
            assert len(set(_offsets(zone, dt.datetime(year, month, 15, 12, tzinfo=dt.UTC)))) == 1
