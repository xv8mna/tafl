"""The periods in which Tafl's rules of a time zone (Polars' own copy) give other local times than
the zone's current rules (Python's zoneinfo with the tzdata package): the table that
tools/zone_periods.py writes into tafl.api._zone_periods."""

import concurrent.futures
import datetime as dt
import importlib.util
import zoneinfo
from pathlib import Path

import polars as pl
import pytest
import tzdata

from tafl.api import _zone_periods

ROOT = Path(__file__).resolve().parents[1]


def _tool():
    spec = importlib.util.spec_from_file_location("zone_periods", ROOT / "tools" / "zone_periods.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


def _offsets(zone: str, moment: dt.datetime) -> tuple[dt.timedelta, dt.timedelta]:
    """The offsets of ``zone`` at ``moment`` by Polars' rules and by Python's."""
    polars = pl.Series([moment]).dt.convert_time_zone(zone).dt.replace_time_zone(None)[0] - moment.replace(tzinfo=None)
    return polars, moment.astimezone(zoneinfo.ZoneInfo(zone)).utcoffset()


def test_the_table_is_of_the_versions_of_polars_and_tzdata_that_tafl_runs_with():
    """After an update of either, tools/zone_periods.py writes the table again."""
    assert (_zone_periods.POLARS, _zone_periods.TZDATA) == (pl.__version__, tzdata.__version__)


def test_the_comparison_finds_the_periods_of_the_table_again():
    """The tool compares all zones; a zone that the table leaves out has the same local times in
    both (with the versions above). Here only the zones of the table, a third of a second each."""
    tool = _tool()
    zones = list(_zone_periods.PERIODS)
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        found = dict(zip(zones, pool.map(tool.periods, zones), strict=True))
    assert {zone: tuple(periods) for zone, periods in found.items()} == _zone_periods.PERIODS
    assert tool.module_text(found) == (ROOT / "src" / "tafl" / "api" / "_zone_periods.py").read_text(encoding="utf-8")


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
