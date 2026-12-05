"""Dates, date-times, times and true/false values typed into Filter rows, Fill empty values and Replace (Whole
cell value): a step reads all of them in one query for each kind (4,000 typed dates took 7 to 15 s one at a
time), with the same results as one at a time."""

import datetime as dt
import functools

import polars as pl
import pytest

import tafl.plugins.rows as rows
import tafl.plugins.text as text_plugin
from tafl.api import ActionError, dtypes
from tafl.api.testing import StubContext

TEXTS = [
    "2025-12-31", "31.12.2025", "31.12.25", "2025/12/31", "1.1.2025", "30.02.2024", "today", " 2025-12-31 ", "2025-12-31 00:00",
    "2025-12-31 08:30", "2025-12-31T08:30", "2025-12-31T08:30:15", "2025-12-31 08:30:15.123456789", "2025-12-31 00:00:00.000000001",
    "31.12.2025 08:30", "1677-09-21 00:12:43", "2262-04-12 00:00", "9999-12-31 23:59:59.999999", "2025-12-31T08:30:00Z",
    "2025-12-31T08:30:00+02:00", "2025-12-31 08:30-0530", "2025-12-31T08:30:00.5+01:00", "2026-03-29 02:30", "2026-10-25 02:30",
    "2026-03-08 02:30", "2026-11-01 01:30", "2025-12-31 08:30:00.0005", "2025-12-31 08:30:00.1234567891", "08:30", "8:30",
    "08:30:15.250", "08:30:15.123456789", "08:30:15.1234567891", "24:00", "true", "no", "1", "ja", "x", " Yes ", "", "abc",
    "2025-13-01", "12/31/2025",
]  # fmt: skip

TYPES = [
    pl.Date, pl.Datetime("us"), pl.Datetime("ms"), pl.Datetime("ns"), pl.Datetime("us", "UTC"), pl.Datetime("ns", "Europe/Berlin"),
    pl.Datetime("ms", "America/New_York"), pl.Time, pl.Boolean,
]  # fmt: skip


def one(text: str, dtype: pl.DataType):
    """The value that Filter rows and Fill empty values read of a typed text alone, or its message."""
    try:
        return rows._literal(text, dtype, "c")
    except ActionError as e:
        return f"stop: {e}"


@pytest.mark.parametrize("dtype", TYPES, ids=str)
def test_typed_dates_read_together_as_one_at_a_time_in_filter_rows_and_fill(dtype):
    typed = {}
    rows._read_dates([(text, dtype) for text in TEXTS], typed)
    for text in TEXTS:
        try:
            together = rows._typed(text, dtype, "c", typed)
        except ActionError as e:
            together = f"stop: {e}"
        expected = one(text, dtype)
        if text.strip() == "today" and dtype == pl.Datetime:  # this moment's day, as a moment of the column's unit
            continue
        assert together == expected, text


@pytest.mark.parametrize("dtype", [pl.Date, pl.Datetime("us"), pl.Datetime("ns", "Europe/Berlin"), pl.Boolean], ids=str)
def test_typed_dates_read_together_as_one_at_a_time_in_replace(dtype):
    alone = {text: text_plugin._typed_pairs([(text, "")], dtype) for text in TEXTS if text.strip()}
    fitting = [text for text, value in alone.items() if value is not None]
    together = text_plugin._typed_pairs([(text, "") for text in fitting], dtype)
    assert [pair for pair in together] == [alone[text][0] for text in fitting]
    assert text_plugin._typed_pairs([(text, "") for text in alone], dtype) is None or len(fitting) == len(alone)


@pytest.fixture
def parsed(monkeypatch) -> dict[str, list[int]]:
    """The queries that read typed dates, date-times, times and true/false values, and the ones that
    find the moments of local times in a time zone: the number of values of each."""
    calls = {}
    for module, name in [(dtypes, name) for name in ("parse_dates", "parse_datetimes", "parse_times", "parse_booleans")] + [(rows, "_in_zones")]:
        read = getattr(module, name)

        def counted(s, *args, name=name, read=read, **options):
            calls.setdefault(name, []).append(len(s))
            return read(s, *args, **options)

        monkeypatch.setattr(module, name, counted)
    return calls


def test_a_step_reads_its_typed_dates_in_one_query(act, parsed):
    """A query for each value took a millisecond or more: is one of with 4,000 typed dates 7 s, 4,000
    rows of Replace in a date column 15 s."""
    days = [dt.date(2020, 1, 1) + dt.timedelta(days=k) for k in range(4000)]
    stamps = pl.Series([dt.datetime(2020, 1, 1, 8, 30) + dt.timedelta(hours=k) for k in range(10)]).dt.replace_time_zone("Europe/Berlin")
    df = pl.DataFrame({"D": days[:10], "T": stamps, "H": [dt.time(8, k) for k in range(10)], "B": [k % 2 == 0 for k in range(10)]})
    conditions = [{"column": "D", "operator": "=", "value": day.strftime("%d.%m.%Y")} for day in days[:1996]]
    conditions += [{"column": "T", "operator": ">", "value": f"{day.isoformat()} 08:30"} for day in days[:1996]]  # 3,999 in all
    conditions += [{"column": "H", "operator": "in", "value": ";".join(f"{8 + k // 3600:02d}:{k // 60 % 60:02d}:{k % 60:02d}" for k in range(4000))}]
    conditions += [{"column": "B", "operator": "=", "value": word} for word in ("yes", "no", "1", "0", "ja", "nein")]
    assert act("rows.filter", df, {"conditions": conditions, "match": "any"}).height == 10
    assert {name: len(sizes) for name, sizes in parsed.items()} == {
        "parse_dates": 1, "parse_datetimes": 1, "parse_times": 1, "parse_booleans": 1, "_in_zones": 1
    }  # fmt: skip
    parsed.clear()
    pairs = [{"find": a.strftime("%d.%m.%Y"), "replace": b.isoformat()} for a, b in zip(days, days[1:])]
    replaced = act("text.replace", df, {"columns": ["D"], "match": "whole", "replacements": pairs})
    assert replaced["D"].to_list() == days[1:11]
    assert len(parsed["parse_dates"]) == 1 and len(parsed.get("parse_datetimes", [])) <= 1
    parsed.clear()
    ctx = StubContext()  # the first value that isn't a date, for the warning: all values at once too
    made_text = act("text.replace", df, {"columns": ["D"], "match": "whole", "replacements": [*pairs, {"find": "x", "replace": "y"}]}, ctx)
    assert made_text["D"].to_list() == [day.isoformat() for day in days[1:11]]  # the Finds that are dates find their cells
    assert ctx.warnings == ["'D' was converted to text because 'x' isn't a date"]
    assert len(parsed["parse_dates"]) == 3  # the values in the column's type, the Finds as dates, the first that isn't one
    parsed.clear()
    pairs = [{"find": f"{day.isoformat()} 08:30", "replace": f"{day.isoformat()}T08:31"} for day in days]
    replaced = act("text.replace", df, {"columns": ["T"], "match": "whole", "replacements": pairs})
    assert replaced["T"].to_list() == [stamps[0] + dt.timedelta(minutes=1), *stamps[1:]]
    assert len(parsed["parse_datetimes"]) == 1
    parsed.clear()
    pairs = [{"find": "ja", "replace": "nein"}, {"find": "nein", "replace": "ja"}]
    pairs += [{"find": word, "replace": word} for word in ("yes", "no", "1", "0", "true", "false", " Y ", "N") * 500]
    replaced = act("text.replace", df, {"columns": ["B"], "match": "whole", "replacements": pairs})
    assert replaced["B"].to_list() == [k % 2 == 1 for k in range(10)]
    assert len(parsed["parse_booleans"]) == 1
    parsed.clear()
    local = stamps.dt.replace_time_zone(None).extend_constant(None, 1)  # an empty cell to fill
    wide = pl.DataFrame({f"c{k}": local.dt.replace_time_zone(("UTC", "Europe/Berlin", None)[k % 3]).dt.cast_time_unit(("ms", "us", "ns")[k % 4 % 3]) for k in range(300)})
    filled = act("rows.fill", wide, {"columns": wide.columns, "method": "value", "value": "2025-12-31 08:30"})
    assert filled.select(pl.all().last().is_not_null().all()).row(0) == (True,) * 300
    assert len(parsed["parse_datetimes"]) == 1 and len(parsed["_in_zones"]) == 2  # one for each time zone


LOCAL_TIMES = [
    dt.datetime(1, 1, 1), dt.datetime(1677, 9, 21, 0, 12, 44), dt.datetime(1969, 12, 31, 23, 59, 59, 999000),
    dt.datetime(1969, 12, 31, 23, 59, 59, 999999), dt.datetime(1970, 1, 1), dt.datetime(1970, 1, 1, 0, 0, 0, 1000),
    dt.datetime(2020, 3, 29, 1, 59, 59), dt.datetime(2020, 3, 29, 3), dt.datetime(2020, 10, 25, 1, 59, 59, 999000),
    dt.datetime(2020, 10, 25, 3), dt.datetime(2020, 3, 8, 1, 59), dt.datetime(2020, 11, 1, 2), dt.datetime(2262, 4, 11, 23, 47, 16),
    dt.datetime(2262, 4, 12), dt.datetime(9999, 12, 31, 23, 59, 59, 999000),
]  # fmt: skip


def _inside_in_utc(local_times: list[dt.datetime], zone: str | None) -> pl.Series:
    """Which local times of ``zone`` have a moment in the years 1 to 9999 in UTC (0001-01-01 00:00 in
    Berlin is in the year 0 there, 9999-12-31 23:59 in New York in the year 10000): only those does
    Tafl take in."""
    moments = pl.Series(local_times).dt.replace_time_zone(zone)
    return (moments.dt.convert_time_zone("UTC") if zone else moments).dt.year().is_between(1, 9999)


@pytest.mark.parametrize("zone", [None, "UTC", "Europe/Berlin", "America/New_York", "Asia/Kolkata"])
@pytest.mark.parametrize("unit", ["ms", "us", "ns"])
def test_replace_makes_its_date_times_as_polars_does(act, monkeypatch, unit, zone):
    """Replace makes the date-times of Find and Replace with from their numbers, and their moments in
    a column's time zone in one query: the same values as Polars makes them one at a time, from the
    year 1 to 9999 (nanoseconds reach from 1677 to 2262), next to clock changes; each cell gets the
    next value."""
    local = pl.Series(LOCAL_TIMES)
    moments = local.dt.replace_time_zone(zone)  # no clock change skips or repeats them
    fits = local.cast(pl.Datetime(unit), strict=False).is_not_null() & moments.cast(pl.Datetime(unit, zone), strict=False).is_not_null()
    fits &= _inside_in_utc(LOCAL_TIMES, zone)  # Tafl takes in the years 1 to 9999 in UTC too
    df = pl.DataFrame({"t": moments.filter(fits).cast(pl.Datetime(unit, zone))})
    texts = [value.isoformat(sep=" ") for value, fit in zip(LOCAL_TIMES, fits, strict=True) if fit]
    params = {"columns": ["t"], "match": "whole", "replacements": [{"find": a, "replace": b} for a, b in zip(texts, texts[1:] + texts[:1])]}

    def outcome():
        try:
            return act("text.replace", df, params)
        except Exception as e:  # noqa: BLE001 - Polars' own error, as before
            return f"{type(e).__name__}: {e}"

    new = outcome()
    monkeypatch.setattr(text_plugin, "_local_lit", lambda local, dtype, moments=None: pl.lit(local, dtype=dtype))
    old = outcome()
    assert isinstance(new, pl.DataFrame) and new.equals(old) and new.schema["t"].time_zone == zone


@pytest.mark.parametrize("zone", [None, "UTC", "Europe/Berlin", "America/New_York", "Asia/Kolkata"])
@pytest.mark.parametrize("unit", ["ms", "us", "ns"])
def test_a_date_time_made_from_its_number_is_the_one_polars_makes(unit, zone):
    """Also where the column's unit doesn't hold the local time or its moment exactly (digits below a
    millisecond, nanoseconds before 1677 or after 2262): there it is Polars' own, or its message."""
    dtype = pl.Datetime(unit, zone)
    inside = [t for t, fit in zip(LOCAL_TIMES, _inside_in_utc(LOCAL_TIMES, zone), strict=True) if fit]
    moments = None if zone is None else text_plugin._check_clock("t", zone, [("", "")] * len(inside), [(t, None) for t in inside])

    def made(make, local):
        try:
            return pl.select(make(local).to_physical()).item()
        except Exception as e:  # noqa: BLE001 - Polars' own error, as before
            return f"{type(e).__name__}: {e}"

    ours, polars_own = functools.partial(text_plugin._local_lit, dtype=dtype, moments=moments), functools.partial(pl.lit, dtype=dtype)
    for local in inside:
        assert made(ours, local) == made(polars_own, local), local


def test_replace_puts_the_local_times_of_its_rows_into_the_time_zone_in_one_query(act, monkeypatch):
    """Polars made a query for each typed date-time of a column with a time zone: 4,000 rows of
    Replace took 2 s."""
    calls = []
    replace_time_zone = pl.series.datetime.DateTimeNameSpace.replace_time_zone

    def counted(self, *args, **options):
        calls.append(1)
        return replace_time_zone(self, *args, **options)

    monkeypatch.setattr(pl.series.datetime.DateTimeNameSpace, "replace_time_zone", counted)
    days = [dt.date(2020, 1, 1) + dt.timedelta(days=k) for k in range(4000)]
    stamps = pl.Series([dt.datetime(2020, 1, k + 1, 8, 30) for k in range(10)]).dt.replace_time_zone("Europe/Berlin")
    df = pl.DataFrame({"T": stamps, "N": stamps.dt.cast_time_unit("ns")})
    pairs = [{"find": f"{day.isoformat()} 08:30", "replace": f"{day.isoformat()}T08:31:00.5"} for day in days]
    calls.clear()
    replaced = act("text.replace", df, {"columns": ["T", "N"], "match": "whole", "replacements": pairs})
    shifted = [stamp + dt.timedelta(minutes=1, milliseconds=500) for stamp in stamps]
    assert replaced["T"].to_list() == shifted and replaced["N"].to_list() == shifted
    assert len(calls) == 2  # one for each type of column
