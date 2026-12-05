"""Write src/tafl/api/_zone_periods.py: the periods in which Polars' local times of a time zone
differ from Python's (zoneinfo with the tzdata package). Polars has its own copy of the rules of
the time zones, older than tzdata's; where a zone's rules changed after that copy, Polars' local
times there are wrong, and Tafl stops at such values (tafl.api.ranges).

    .venv\\Scripts\\python tools\\zone_periods.py           (writes the module)
    .venv\\Scripts\\python tools\\zone_periods.py --check   (only compares; exit code 1 if it would change)

Run it after an update of Polars or tzdata. For each zone that both know, it takes Python's
transitions (exact, from the zone's file and its rule for the later years) and Polars' (found hour
by hour, then to the second), and compares the offsets of both from each transition to the next:
the periods are exact to the second. It compares the moments from the year 1 to the end of 2099:
Polars knows clock changes only up to 2099, a known limit of its own. Neither has a clock change
before 1800 (Python's first is in 1844; Polars' offsets are checked twice a year before 1800), so
Polars' are looked for from 1800 on; a zone's first offset can still differ (before 1883 the zone
CST6CDT has -06:00 in Python's rules, and the local mean time of Chicago in Polars' copy).
"""

from __future__ import annotations

import argparse
import datetime as dt
import sys
import zoneinfo
from pathlib import Path
from zoneinfo import _zoneinfo

import polars as pl
import tzdata

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "src" / "tafl" / "api" / "_zone_periods.py"
FIRST = int(dt.datetime(1, 1, 1, tzinfo=dt.UTC).timestamp())  # the first moment that Tafl takes in
SCAN = int(dt.datetime(1800, 1, 1, tzinfo=dt.UTC).timestamp())  # neither has a clock change before
END = int(dt.datetime(2100, 1, 1, tzinfo=dt.UTC).timestamp())  # Polars knows clock changes up to 2099
EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
HOUR, DAY = 3600, 86_400
CENTURY = 876_600 * HOUR  # 100 years of 365.25 days
# Twice a year before 1800: Polars' offset is the same at all of them (else it has a clock change there)
EARLY = [int(dt.datetime(year, month, 1, tzinfo=dt.UTC).timestamp()) for year in range(1, 1800) for month in (1, 7)]


def polars_offsets(zone: str, seconds: list[int] | pl.Series) -> pl.Series:
    """Polars' offsets (in seconds) of ``zone`` at these moments (seconds since 1970, UTC)."""
    moments = pl.Series("t", seconds, dtype=pl.Int64)
    utc = (moments * 1_000_000).cast(pl.Datetime("us", "UTC"))
    local = utc.dt.convert_time_zone(zone).dt.replace_time_zone(None).cast(pl.Int64) // 1_000_000
    return local - moments


def python_offset(zone: zoneinfo.ZoneInfo, second: int) -> int:
    """Python's offset (in seconds) of ``zone`` at this moment (seconds since 1970, UTC). In the
    first days of the year 1 that of the third day, the same (there is no clock change before
    1800): Python has no year 0 for the local time of a zone west of Greenwich."""
    moment = EPOCH + dt.timedelta(seconds=max(second, FIRST + 2 * DAY))
    return int(moment.astimezone(zone).utcoffset().total_seconds())


def python_transitions(name: str) -> list[int]:
    """Python's transitions of the zone up to END, in seconds since 1970 (UTC): those of its file,
    and after them those of its rule (the TZ string at the end of the file), year by year."""
    zone = _zoneinfo.ZoneInfo.no_cache(name)  # the pure-Python class shows its transitions
    after = zone._tz_after
    if not zone._trans_utc:  # one offset for ever (UTC, Etc/GMT+5), unless a rule makes clock changes in every year
        if isinstance(after, _zoneinfo._TZStr):
            raise SystemExit(f"{name}: Python has clock changes in every year: look for Polars' from earlier")
        return []
    if zone._trans_utc[0] < SCAN:
        raise SystemExit(f"{name}: Python's first clock change is before 1800: look for Polars' from earlier")
    found = [t for t in zone._trans_utc if t < END]
    last = zone._trans_utc[-1]
    if isinstance(after, _zoneinfo._TZStr):
        for year in range((EPOCH + dt.timedelta(seconds=last)).year, 2101):
            start, end = after.transitions(year)
            for moment in (start - after.std.utcoff.total_seconds(), end - after.dst.utcoff.total_seconds()):
                if last < moment < END:
                    found.append(int(moment))
    return sorted(set(found))


def polars_transitions(name: str) -> list[int]:
    """Polars' transitions of the zone from SCAN to END: the hours at whose end its offset differs
    from their start, then each second of these hours (more than one change within an hour too)."""
    if polars_offsets(name, EARLY).n_unique() != 1:
        raise SystemExit(f"{name}: Polars has a clock change before 1800: look for its clock changes from earlier")
    parts = []
    for low in range(SCAN, END, CENTURY):  # a hundred years at a time, with the first hour of the next: less memory
        hours = pl.int_range(low // HOUR, min(low + CENTURY, END) // HOUR + 1, eager=True, dtype=pl.Int64) * HOUR
        offsets = polars_offsets(name, hours)
        parts.append(hours.filter((offsets != offsets.shift(-1)).fill_null(False)))  # the next hour has another offset
    starts = pl.concat(parts)
    if starts.is_empty():
        return []
    seconds = (
        pl.DataFrame({"start": starts})
        .select("start", second=pl.int_ranges(pl.col("start"), pl.col("start") + HOUR + 1))
        .explode("second")
    )
    seconds = seconds.with_columns(offset=polars_offsets(name, seconds["second"]))
    changes = (pl.col("offset") != pl.col("offset").shift(1)) & (pl.col("start") == pl.col("start").shift(1))
    return seconds.filter(changes)["second"].to_list()


def offsets(name: str) -> tuple[list[int], list[int], list[int]]:
    """The moments from FIRST on at which Polars' or Python's offset of the zone changes, in seconds
    since 1970 (UTC), and Polars' and Python's offsets from each of them to the next."""
    zone = zoneinfo.ZoneInfo(name)
    points = sorted({FIRST, *python_transitions(name), *polars_transitions(name)})
    return points, polars_offsets(name, points).to_list(), [python_offset(zone, point) for point in points]


def periods(name: str, compared: tuple[list[int], list[int], list[int]] | None = None) -> list[tuple[int, int]]:
    """The periods [start, end) in seconds since 1970 (UTC), from FIRST to END, in which Polars'
    local time of the zone differs from Python's; ``compared``: the zone's ``offsets``, if known."""
    points, theirs, ours = compared or offsets(name)
    found: list[tuple[int, int]] = []
    for index, point in enumerate(points):
        if theirs[index] == ours[index]:
            continue
        end = points[index + 1] if index + 1 < len(points) else END
        if found and found[-1][1] == point:
            found[-1] = (found[-1][0], end)
        else:
            found.append((point, end))
    return found


def known_zones() -> list[str]:
    """The zones of tzdata that Polars knows too."""
    names = []
    for name in sorted(zoneinfo.available_timezones()):
        try:
            polars_offsets(name, [0])
        except Exception:  # a zone that Polars' copy doesn't have
            print(f"  Polars doesn't know {name}", file=sys.stderr)
            continue
        names.append(name)
    return names


def text(second: int) -> str:
    """A moment (seconds since 1970) as UTC's date and time: 0001-01-01 00:00:00 (strftime may write the year 1 as 1)."""
    return (EPOCH + dt.timedelta(seconds=second)).replace(tzinfo=None).isoformat(sep=" ")


def module_text(found: dict[str, list[tuple[int, int]]]) -> str:
    lines = [
        '"""The periods in which Polars\' local times of a time zone differ from Python\'s, whose rules',
        "(the tzdata package) are newer: written by tools/zone_periods.py, don't change it by hand.",
        "",
        f"Polars {pl.__version__}, tzdata {tzdata.__version__} (IANA {tzdata.IANA_VERSION}). For each zone: the periods",
        "[start, end) in seconds since 1970 (UTC), from the year 1 to the end of 2099 (Polars knows clock",
        'changes only up to 2099). tafl.api.ranges stops at a value in such a period."""',
        "",
        f'POLARS, TZDATA = "{pl.__version__}", "{tzdata.__version__}"',
        "",
        "PERIODS: dict[str, tuple[tuple[int, int], ...]] = {",
    ]
    for name, spans in found.items():
        lines.append(f'    "{name}": (')
        for start, end in spans:
            lines.append(f"        ({start}, {end}),  # {text(start)} to {text(end)} UTC")
        lines.append("    ),")
    lines.append("}")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Write the periods in which Polars' local times differ from Python's.")
    parser.add_argument("--check", action="store_true", help="only compare with the module: exit code 1 if it would change")
    parser.add_argument("zones", nargs="*", help="only these zones (and print their periods)")
    arguments = parser.parse_args()
    names = arguments.zones or known_zones()
    found = {}
    for name in names:
        spans = periods(name)
        if spans:
            found[name] = spans
            print(f"{name}: {len(spans)} period(s), first {text(spans[0][0])} UTC, last ends {text(spans[-1][1])} UTC")
    if arguments.zones:
        for name, spans in found.items():
            for start, end in spans:
                print(f"  {name}  {text(start)}  {text(end)}")
        return
    new = module_text(found)
    if arguments.check:
        same = MODULE.exists() and MODULE.read_text(encoding="utf-8") == new
        print("the module is up to date" if same else "the module would change")
        raise SystemExit(0 if same else 1)
    MODULE.write_text(new, encoding="utf-8", newline="\n")
    print(f"wrote {MODULE.relative_to(ROOT)}: {len(found)} zones")


if __name__ == "__main__":
    main()
