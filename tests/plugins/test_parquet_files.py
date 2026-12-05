import datetime as dt
import decimal
import subprocess
import sys

import openpyxl
import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from tafl.api import ActionError, Mode
from tafl.api.testing import StubContext

D = decimal.Decimal


def test_decimals_and_small_types_become_the_usual_ones(act, tmp_path):
    pl.DataFrame(
        {
            "Price": pl.Series([D("1.50"), None], dtype=pl.Decimal(10, 2)),
            "Count": pl.Series([D("3"), D("4")], dtype=pl.Decimal(10, 0)),
            "Small": pl.Series([1, 2], dtype=pl.Int32),
            "Rate": pl.Series([0.5, 0.25], dtype=pl.Float32),
            "Kind": pl.Series(["a", "b"], dtype=pl.Categorical),
        }
    ).write_parquet(tmp_path / "data.parquet")
    df = act("parquet.import", None, {"file": str(tmp_path / "data.parquet")})
    assert df.schema == {
        "Price": pl.Decimal(10, 2),  # exact, as in the file
        "Count": pl.Int64,
        "Small": pl.Int64,
        "Rate": pl.Float64,
        "Kind": pl.String,
    }
    assert df.to_dict(as_series=False) == {
        "Price": [D("1.50"), None],
        "Count": [3, 4],
        "Small": [1, 2],
        "Rate": [0.5, 0.25],
        "Kind": ["a", "b"],
    }


def test_decimal_numbers_of_32_bits_keep_the_digits_they_show(act, tmp_path):
    """A Float32 column became Float64 with the digits of its binary values: 0.1 was
    0.10000000149011612 (the grid showed 0.1000000015), and so it compared, calculated and was
    exported. It becomes the decimal numbers of the digits that each value shows."""
    single = [0.1, 1 / 3, 2.5, 16_777_217.0, 3.4028234663852886e38, 1e-45, -0.0, float("nan"), float("inf"), None, 1e16]
    frame = pl.DataFrame({"Rate": pl.Series(single, dtype=pl.Float32), "^R.*$": pl.Series([0.7, None, *single[2:]], dtype=pl.Float32)})
    frame.write_parquet(tmp_path / "f.parquet")
    df = act("parquet.import", None, {"file": str(tmp_path / "f.parquet")})
    assert df.schema == {"Rate": pl.Float64, "^R.*$": pl.Float64}
    expected = [0.1, 0.33333334, 2.5, 16_777_216.0, 3.4028235e38, 1e-45, -0.0, "nan", float("inf"), None, 1e16]
    assert [v if v == v else "nan" for v in df["Rate"].to_list()] == expected
    assert str(df["Rate"][6]) == "-0.0"
    assert df["^R.*$"].to_list()[:3] == [0.7, None, 2.5]
    assert act("rows.filter", df, {"conditions": [{"column": "Rate", "operator": "=", "value": "0,1"}]}).height == 1
    ctx = StubContext(project_dir=tmp_path, mode=Mode.RUN)
    act("csv.export", df.head(2), {"file": "f.csv", "decimal": "."}, ctx)
    assert (tmp_path / "f.csv").read_text(encoding="utf-8-sig").splitlines() == ["Rate;^R.*$", "0.1;0.7", "0.33333334;"]
    (tmp_path / "folder").mkdir()
    frame.write_parquet(tmp_path / "folder" / "a.parquet")
    pl.DataFrame({"Rate": [0.25]}).write_parquet(tmp_path / "folder" / "b.parquet")
    both = act("parquet.import", None, {"source": "folder", "folder": str(tmp_path / "folder")})
    assert both["Rate"].to_list()[:2] == [0.1, 0.33333334] and both["Rate"].to_list()[-1] == 0.25


def test_categories_of_a_name_of_their_own_become_text(act, tmp_path):
    """Polars 2.0 writes categories with a name of their own (pl.Categories) into a Parquet file, also
    with small numbers inside. They stayed categories, while other categories became text. They become
    text too."""
    texts = ["Łódź", "日本"]
    pl.DataFrame({
        "Named": pl.Series(texts, dtype=pl.Categorical(pl.Categories("tafl_test"))),
        "Small": pl.Series(texts, dtype=pl.Categorical(pl.Categories("tafl_test_8", physical=pl.UInt8))),
    }).write_parquet(tmp_path / "c.parquet")  # fmt: skip
    df = act("parquet.import", None, {"file": str(tmp_path / "c.parquet")})
    assert df.schema == {"Named": pl.String, "Small": pl.String}
    assert df.rows() == [("Łódź", "Łódź"), ("日本", "日本")]


def test_decimals_keep_all_their_digits(act, tmp_path):
    pl.DataFrame(
        {
            "ID": pl.Series([D("12345678901234567890123"), D("12345678901234567890124")], dtype=pl.Decimal(30, 0)),
            "Amount": pl.Series([D("12345678901234.5678"), D("1.1000")], dtype=pl.Decimal(18, 4)),
            "Big": pl.Series([D("9223372036854775807"), D("-9223372036854775808")], dtype=pl.Decimal(19, 0)),
        }
    ).write_parquet(tmp_path / "d.parquet")
    ctx = StubContext(project_dir=tmp_path)
    df = act("parquet.import", None, {"file": "d.parquet"}, ctx)
    assert df.schema == {"ID": pl.Decimal(30, 0), "Amount": pl.Decimal(18, 4), "Big": pl.Int64}
    assert df["ID"].n_unique() == 2  # as decimal numbers both IDs would be 1.2346e22
    assert df["Amount"].to_list() == [D("12345678901234.5678"), D("1.1000")]
    assert df["Big"].to_list() == [2**63 - 1, -(2**63)]
    assert act("rows.dedupe", df, {"columns": ["ID"]}).height == 2
    assert not ctx.warnings

    act("csv.export", df, {"file": "d.csv"}, StubContext(project_dir=tmp_path, mode=Mode.RUN))
    assert (tmp_path / "d.csv").read_text(encoding="utf-8-sig").splitlines() == [
        "ID;Amount;Big",
        "12345678901234567890123;12345678901234,5678;9223372036854775807",
        "12345678901234567890124;1,1000;-9223372036854775808",
    ]


def test_decimals_go_to_excel_with_the_number_format(act, tmp_path):
    prices = pl.Series([D("1.10"), D("19.99")], dtype=pl.Decimal(10, 2))
    pl.DataFrame({"Price": prices}).write_parquet(tmp_path / "p.parquet")
    df = act("parquet.import", None, {"file": str(tmp_path / "p.parquet")})
    act("excel.export", df, {"file": str(tmp_path / "p.xlsx")}, StubContext(mode=Mode.RUN))
    sheet = openpyxl.load_workbook(tmp_path / "p.xlsx").active
    assert [sheet["A2"].value, sheet["A3"].value] == [1.1, 19.99]
    assert sheet["A2"].number_format == "#,##0.00"


def test_files_of_a_folder_get_one_type(act, tmp_path):
    for name, number in (("a", "1"), ("b", "12345678901234567890123")):  # Int64 holds only the first
        pl.DataFrame({"Nr": pl.Series([D(number)], dtype=pl.Decimal(25, 0))}).write_parquet(tmp_path / f"{name}.parquet")
    out = act("parquet.import", None, {"source": "folder", "folder": str(tmp_path), "pattern": "*.parquet"})
    assert out["Nr"].dtype == pl.Decimal(25, 0)
    assert sorted(out["Nr"].to_list()) == [D("1"), D("12345678901234567890123")]
    (tmp_path / "b.parquet").unlink()
    alone = act("parquet.import", None, {"source": "folder", "folder": str(tmp_path), "pattern": "*.parquet"})
    assert alone["Nr"].dtype == pl.Int64


def test_numbers_of_more_than_38_digits_stop_or_are_rounded(act, tmp_path):
    """Tafl takes in exact decimals of up to 38 digits. Up to 0.7.0 longer ones became text, with a
    warning; now they stop the step. As the step's setting says, they get fewer decimal places,
    rounded, until they fit, with a warning; a whole part of more than 38 digits can't fit."""
    long = D("1234567890" * 4 + "1")  # 41 digits
    table = pa.table(
        {
            "Long": pa.array([long, D("1"), None], type=pa.decimal256(45, 0)),
            "Short": pa.array([D("1.50"), D("-2.25"), None], type=pa.decimal256(40, 2)),
        }
    )
    pq.write_table(table, tmp_path / "wide.parquet")
    for outside in ("stop", "cut"):
        with pytest.raises(ActionError) as stop:
            act("parquet.import", None, {"file": str(tmp_path / "wide.parquet"), "outside": outside})
        assert str(stop.value) == (
            "Column “Long”: an exact decimal holds 38 digits, which Tafl takes in, and 1 value has more before the decimal "
            f"point: e.g. {long}. No number of decimal places makes it fit"
        )
    places = D("1234567890" * 3 + ".1234567891")  # 30 + 10 digits
    table = pa.table({"Amount": pa.array([places, D("-2.25"), None], type=pa.decimal256(40, 10))})
    pq.write_table(table, tmp_path / "places.parquet")
    with pytest.raises(ActionError) as stop:
        act("parquet.import", None, {"file": str(tmp_path / "places.parquet")})
    assert str(stop.value) == (
        "Column “Amount”: an exact decimal holds 38 digits, which Tafl takes in, decimal places included; beside the column's "
        f"longest whole part, 8 decimal places fit, and 1 value has more: e.g. {places}. The step's setting “Values outside "
        "Tafl's ranges” can round them to 8 decimal places"
    )
    assert stop.value.remedy == {"outside": "cut"}
    ctx = StubContext()
    df = act("parquet.import", None, {"file": str(tmp_path / "places.parquet"), "outside": "cut"}, ctx)
    assert df.schema == {"Amount": pl.Decimal(38, 8)}
    assert df["Amount"].to_list() == [D("1234567890" * 3 + ".12345679"), D("-2.25"), None]
    assert ctx.warnings == ["1 value of [Amount] was rounded to 8 decimal places, to fit into the 38 digits of an exact decimal"]
    pq.write_table(table.select([]).append_column("Short", pa.array([D("1.50"), D("-2.25"), None], type=pa.decimal256(40, 2))), tmp_path / "short.parquet")
    ctx = StubContext()
    short = act("parquet.import", None, {"file": str(tmp_path / "short.parquet")}, ctx)  # short enough: as they are
    assert short.schema == {"Short": pl.Decimal(38, 2)} and short["Short"].to_list() == [D("1.50"), D("-2.25"), None]
    assert ctx.warnings == []


def test_whole_numbers_of_128_bits_follow_the_rules_of_decimals(act, tmp_path):
    """Polars writes them. Beyond Int64 the import stopped with "conversion from `i128` to `i64`
    failed": they become exact decimals now; beyond 38 digits they stop the step (up to 0.7.0
    they became text)."""
    pl.DataFrame(
        {
            "Small": pl.Series([2**40, None], dtype=pl.Int128),
            "Id": pl.Series([2**64, -5], dtype=pl.Int128),
            "Unsigned": pl.Series([2**64, 5], dtype=pl.UInt128),
            "Top": pl.Series([10**38 - 1, 5], dtype=pl.UInt128),
        }
    ).write_parquet(tmp_path / "wide.parquet")
    ctx = StubContext()
    df = act("parquet.import", None, {"file": str(tmp_path / "wide.parquet")}, ctx)
    assert df.schema == {"Small": pl.Int64, "Id": pl.Decimal(38, 0), "Unsigned": pl.Decimal(38, 0), "Top": pl.Decimal(38, 0)}
    assert df.rows() == [(2**40, D(2**64), D(2**64), D(10**38 - 1)), (None, D(-5), D(5), D(5))]
    assert ctx.warnings == []
    top = pl.Series([2**128 - 1, 10**38, 10**38 - 1, 5], dtype=pl.UInt128)  # 39, 39, 38 and 1 digits
    pl.DataFrame({"Top": top}).write_parquet(tmp_path / "top.parquet")
    with pytest.raises(ActionError) as stop:
        act("parquet.import", None, {"file": str(tmp_path / "top.parquet"), "outside": "cut"})
    assert str(stop.value) == (
        "Column “Top”: an exact decimal holds 38 digits, which Tafl takes in, and 2 values have more before the decimal "
        f"point: e.g. {2**128 - 1}. No number of decimal places makes them fit"
    )


_WIDE = """
import sys
import time

import polars as pl
from tafl.api.testing import StubContext
from tafl.core import Registry

registry = Registry()
registry.load_builtin()
columns = {f"c{i}": ["a", None] for i in range(6_000)} | {"Id": pl.Series([2**100, 5], dtype=pl.UInt128)}
pl.DataFrame(columns).write_parquet(sys.argv[1])
ctx = StubContext()
start = time.perf_counter()
df = registry.actions["parquet.import"](None, {"file": sys.argv[1]}, ctx)
seconds = time.perf_counter() - start
assert seconds < 3, seconds
assert df.width == 6_001 and df.schema["c0"] == pl.String and df["Id"].cast(pl.String).to_list() == [str(2**100), "5"]
assert ctx.warnings == [], ctx.warnings
"""


def test_many_text_columns_are_read_fast(tmp_path):
    """The check for long whole numbers asked Polars for the types of all columns again for each
    text column: the time grew with the square of the columns (6,000 took about 20 s). In a process
    of its own, so that a deep Polars expression, which would end the process, shows as a failed
    test."""
    done = subprocess.run([sys.executable, "-c", _WIDE, str(tmp_path / "wide.parquet")], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, f"exit code {done.returncode:#x}: {done.stderr[-800:]}"


@pytest.mark.parametrize("name", ["x[1]/data.parquet", "Data [old]/data.parquet", "x[1].parquet", "a[b.parquet"])
def test_a_bracket_in_a_path_is_part_of_the_name(act, tmp_path, name):
    path = tmp_path / name
    path.parent.mkdir(exist_ok=True)
    pl.DataFrame({"mine": [1]}).write_parquet(path)
    pl.DataFrame({"other": [2]}).write_parquet(tmp_path / "x1.parquet")
    assert act("parquet.import", None, {"file": str(path)}).columns == ["mine"]


def test_dates_beyond_the_years_1_to_9999_stop_or_are_cut(act, tmp_path):
    """Tafl takes in dates and date-times of the years 1 to 9999, in the local time that the grid
    shows. Up to 0.7.0 they came in: the grid couldn't show their block of rows, and some steps
    ended with a crash of Polars (contains on one 300,000 years away)."""
    days = pl.Series("Due", [0, 2_932_897, None, -719_163, 2_932_897], dtype=pl.Int32).cast(pl.Date)  # 10000-01-01, 0000-12-31
    far = pl.Series("At", [9 * 10**18, 0, None, None, None], dtype=pl.Int64).cast(pl.Datetime("us", "Europe/Berlin"))
    pl.DataFrame([days, far]).write_parquet(tmp_path / "far.parquet")
    with pytest.raises(ActionError) as stop:
        act("parquet.import", None, {"file": str(tmp_path / "far.parquet")})
    assert str(stop.value) == (
        "Column “Due”: 3 values are outside the dates that Tafl takes in, the years 1 to 9999: e.g. 10000-01-01. "
        "The step's setting “Values outside Tafl's ranges” can cut them to 0001-01-01 and 9999-12-31"
    )
    assert stop.value.remedy == {"outside": "cut"}
    ctx = StubContext()
    df = act("parquet.import", None, {"file": str(tmp_path / "far.parquet"), "outside": "cut"}, ctx)
    assert df["Due"].to_list() == [dt.date(1970, 1, 1), dt.date(9999, 12, 31), None, dt.date(1, 1, 1), dt.date(9999, 12, 31)]
    assert df["At"].dt.replace_time_zone(None).to_list()[:2] == [dt.datetime(9999, 12, 31, 23, 59, 59, 999999), dt.datetime(1970, 1, 1, 1)]
    assert ctx.warnings == [
        "3 values of [Due] were cut: 1 to 0001-01-01 and 2 to 9999-12-31",
        "1 value of [At] was cut to 9999-12-31 23:59:59.999999 in Europe/Berlin",  # its last moment in UTC and local time
    ]
    contains = act("rows.filter", df, {"conditions": [{"column": "At", "operator": "contains", "value": "9999"}]})
    assert contains.height == 1  # the crash of 0.7.0


def test_nanoseconds_at_their_ends_become_microseconds_and_spans_reach_10000_years(act, tmp_path):
    """DuckDB keeps the first and the last nanosecond for -infinity and infinity: a column with a
    value on the day before 1677-09-22 or after 2262-04-10 becomes microseconds, when no value has
    digits below a microsecond. Time spans reach 10,000 years either way."""
    at = pl.Series("At", [-9_223_372_000_000_000_000, 0], dtype=pl.Int64).cast(pl.Datetime("ns"))  # 1677-09-21 00:13
    pl.DataFrame([at]).write_parquet(tmp_path / "ns.parquet")
    df = act("parquet.import", None, {"file": str(tmp_path / "ns.parquet")})
    assert df.schema == {"At": pl.Datetime("us")} and df["At"].to_physical().to_list() == [-9_223_372_000_000_000, 0]
    pl.DataFrame([at.to_physical().cast(pl.Int64).__add__(1).cast(pl.Datetime("ns"))]).write_parquet(tmp_path / "digits.parquet")
    with pytest.raises(ActionError, match="2 values would lose their digits below a microsecond"):
        act("parquet.import", None, {"file": str(tmp_path / "digits.parquet"), "outside": "cut"})
    most = 3_652_425 * 86_400_000
    spans = pl.Series("Span", [most, -most, None], dtype=pl.Int64).cast(pl.Duration("ms"))
    pl.DataFrame([spans]).write_parquet(tmp_path / "spans.parquet")
    assert act("parquet.import", None, {"file": str(tmp_path / "spans.parquet")})["Span"].to_physical().to_list() == [most, -most, None]
    pl.DataFrame([spans + pl.Series([1, 0, 0], dtype=pl.Int64).cast(pl.Duration("ms"))]).write_parquet(tmp_path / "long.parquet")
    with pytest.raises(ActionError, match="1 time span is longer than the 10,000 years that Tafl takes in"):
        act("parquet.import", None, {"file": str(tmp_path / "long.parquet"), "outside": "cut"})


def test_the_last_nanosecond_is_named_as_it_is(act, tmp_path):
    """The highest value of 64 bits in nanoseconds, 2262-04-11 23:47:16.854775807, which many programs
    write as their latest date-time, is beyond the nanoseconds that Tafl takes in, and its digits below
    a microsecond stop the import, also one that cuts. Before, the message called it infinity; so did
    it the highest value of microseconds, which a cut makes 9999-12-31 23:59:59.999999, as before."""
    last = pl.Series("At", [2**63 - 1, 0], dtype=pl.Int64)
    for unit, shown in (("ns", "(e.g. 2262-04-11 23:47:16.854775807); "), ("us", ": e.g. 294247-01-10 04:00:54.775807. ")):
        pl.DataFrame([last.cast(pl.Datetime(unit))]).write_parquet(tmp_path / f"{unit}.parquet")
        for outside in ("stop", "cut") if unit == "ns" else ("stop",):
            with pytest.raises(ActionError) as stop:
                act("parquet.import", None, {"file": str(tmp_path / f"{unit}.parquet"), "outside": outside})
            assert shown in str(stop.value) and "infinity" not in str(stop.value), str(stop.value)
    cut = act("parquet.import", None, {"file": str(tmp_path / "us.parquet"), "outside": "cut"})
    assert cut["At"].to_list() == [dt.datetime(9999, 12, 31, 23, 59, 59, 999999), dt.datetime(1970, 1, 1)]


def test_a_column_name_with_a_control_character_stops_the_import(act, tmp_path):
    """Every formula on such a table ended with a crash of DuckDB (U+0000)."""
    pl.DataFrame({"A\x00B": [1], "Tab\there": [2]}).write_parquet(tmp_path / "names.parquet")
    with pytest.raises(ActionError) as stop:
        act("parquet.import", None, {"file": str(tmp_path / "names.parquet")})
    assert str(stop.value) == (
        "Column 1 (“A␀B”) can't be used: it holds the control character U+0000, and a column's name can hold no control "
        "characters other than tabs and line breaks"
    )


def test_steps_of_version_2_stop_at_values_outside_the_ranges(registry):
    action = registry.actions["parquet.import"]
    assert action.version == 3 and action.upgrade({"file": "a.parquet"}, 2) == {"file": "a.parquet", "outside": "stop"}
    assert action.upgrade({"file": "a.parquet"}, 1) == {"file": "a.parquet", "no_files": "error", "outside": "stop"}
    assert next(p for p in action.params if p.key == "outside").default == "stop"


def test_a_file_that_isnt_parquet(act, tmp_path):
    (tmp_path / "broken.parquet").write_text("no parquet", encoding="utf-8")
    with pytest.raises(ActionError, match=r"^Could not read broken\.parquet: "):
        act("parquet.import", None, {"file": str(tmp_path / "broken.parquet")})


@pytest.mark.parametrize("zone", ["+05:30", "-03:30", "+0545"])
def test_a_time_zone_that_is_an_offset_with_minutes_stops_with_a_message(act, tmp_path, zone):
    """Polars can't read such a zone: the step stopped with a technical crash ("unable to parse time
    zone"). Now it names the column. A folder of files names the file too."""
    table = pa.table({"N": [1, 2], "At": pa.array([0, 3_600_000_000], type=pa.timestamp("us", tz=zone))})
    pq.write_table(table, tmp_path / "times.parquet")
    message = (
        f"Could not read times.parquet: column 'At' has the time zone {zone}, an offset with minutes, which Tafl "
        "can't read. Write the file with the name of a time zone (such as Asia/Kolkata) or in UTC"
    )
    with pytest.raises(ActionError) as raised:
        act("parquet.import", None, {"file": str(tmp_path / "times.parquet")})
    assert str(raised.value) == message
    pq.write_table(pa.table({"N": [3]}), tmp_path / "other.parquet")
    with pytest.raises(ActionError) as raised:
        act("parquet.import", None, {"source": "folder", "folder": str(tmp_path), "pattern": "*.parquet"})
    assert str(raised.value) == message


@pytest.mark.parametrize(("zone", "read"), [("+00:00", "UTC"), ("-08:00", "Etc/GMT+8"), ("+05:00", "Etc/GMT-5"), ("Asia/Kolkata", "Asia/Kolkata")])
def test_a_time_zone_of_whole_hours_is_read_as_before(act, tmp_path, zone, read):
    pq.write_table(pa.table({"At": pa.array([0], type=pa.timestamp("us", tz=zone))}), tmp_path / "times.parquet")
    df = act("parquet.import", None, {"file": str(tmp_path / "times.parquet")})
    assert df.schema["At"] == pl.Datetime("us", read) and df["At"].dt.epoch("us").to_list() == [0]


def test_a_cut_that_rounds_up_into_one_more_whole_digit_takes_one_decimal_place_fewer(act, tmp_path):
    """9…9.95 (37 nines) rounded to the 1 decimal place that fits beside 37 digits is 10…0.0 of 39
    digits: the import stopped with Arrow's "Decimal type with precision 39 does not fit"."""
    nines = [decimal.Decimal("9" * 37 + ".95"), decimal.Decimal("-" + "9" * 37 + ".95")]  # (a minus sign of Python rounds)
    table = pa.table({"x": pa.array(nines, type=pa.decimal256(40, 2))})
    pq.write_table(table, tmp_path / "nines.parquet")
    ctx = StubContext()
    df = act("parquet.import", None, {"file": str(tmp_path / "nines.parquet"), "outside": "cut"}, ctx)
    assert df.schema == {"x": pl.Decimal(38, 0)} and df["x"].to_list() == [decimal.Decimal(10**37), decimal.Decimal(-(10**37))]
    assert ctx.warnings == ["2 values of [x] were rounded to 0 decimal places, to fit into the 38 digits of an exact decimal"]
    with pytest.raises(ActionError, match="beside the column's longest whole part, 0 decimal places fit"):
        act("parquet.import", None, {"file": str(tmp_path / "nines.parquet")})


def test_decimals_beyond_38_digits_only_by_zeros_of_their_scale_come_in(act, tmp_path):
    """decimal(40, 10) with 29 whole digits needs 39 digits only for the zeros at the end of 1.12:
    the import stopped with the bare message "StopIteration". No value changes without them: they
    come in as exact decimals, without a stop or a warning."""
    values = [decimal.Decimal("1" * 29 + ".1200000000"), decimal.Decimal("1.5000000000")]
    pq.write_table(pa.table({"x": pa.array(values, type=pa.decimal256(40, 10))}), tmp_path / "zeros.parquet")
    ctx = StubContext()
    df = act("parquet.import", None, {"file": str(tmp_path / "zeros.parquet")}, ctx)
    assert df.schema == {"x": pl.Decimal(38, 9)} and df["x"].to_list() == [decimal.Decimal("1" * 29 + ".12"), decimal.Decimal("1.5")]
    assert ctx.warnings == []


def test_a_date_time_in_a_period_of_older_rules_of_its_time_zone_stops_the_import(act, tmp_path):
    """America/Vancouver keeps -07:00 from 2026-11-01 on; Tafl's rules still have its clock changes,
    so the grid would show 12:00 for 13:00 there. The setting to cut values doesn't help. The
    advice works: the same moments in UTC, or as local times without a time zone, come in."""
    moments = [dt.datetime(2026, 7, 1, 19), dt.datetime(2026, 12, 1, 20), None]  # in UTC
    utc = pl.Series("Start", moments).dt.replace_time_zone("UTC")
    pl.DataFrame({"Start": utc.dt.convert_time_zone("America/Vancouver")}).write_parquet(tmp_path / "times.parquet")
    for cut in ("stop", "cut"):
        with pytest.raises(ActionError) as stop:
            act("parquet.import", None, {"file": str(tmp_path / "times.parquet"), "outside": cut})
        assert str(stop.value) == (
            "Column “Start”: Tafl's rules of the time zone America/Vancouver are older than its current rules, and give "
            "other local times in some periods. 1 value is in such a period, e.g. 2026-12-01 20:00:00 in UTC (the period "
            "from 2026-11-01 09:00:00 to 2027-03-14 10:00:00 in UTC). Save the column in UTC, or as date-times without a "
            "time zone, in the file"
        )
    pl.DataFrame({"Start": utc}).write_parquet(tmp_path / "utc.parquet")
    assert act("parquet.import", None, {"file": str(tmp_path / "utc.parquet")})["Start"].equals(utc)
    local = pl.Series("Start", [dt.datetime(2026, 7, 1, 12), dt.datetime(2026, 12, 1, 13), None])  # the zone's local times
    pl.DataFrame({"Start": local}).write_parquet(tmp_path / "local.parquet")
    assert act("parquet.import", None, {"file": str(tmp_path / "local.parquet")})["Start"].equals(local)


def test_a_value_in_such_a_period_is_still_found_when_the_import_cuts_another_value(act, tmp_path):
    """The setting "Cut them to the limit": a value of the year 10000 is cut, the one in the period
    stops."""
    seconds = [1_796_155_200, 253_402_300_800 + 86_400 * 10]  # 2026-12-01 20:00 and 10000-01-11 00:00, in UTC
    at = pl.Series("S", [s * 1_000_000 for s in seconds], dtype=pl.Int64).cast(pl.Datetime("us", "UTC"))
    pl.DataFrame({"S": at.dt.convert_time_zone("America/Vancouver")}).write_parquet(tmp_path / "f.parquet")
    with pytest.raises(ActionError, match="1 value is in such a period, e.g. 2026-12-01 20:00:00 in UTC"):
        act("parquet.import", None, {"file": str(tmp_path / "f.parquet"), "outside": "cut"})


def test_the_import_of_a_folder_names_the_file_of_a_value_in_such_a_period(act, tmp_path):
    """Also when the file has the column without a time zone: putting the files together made its
    dates midnight in America/Vancouver, by Tafl's older rules (08:00 in UTC, by the current ones
    07:00). The advice for that case works: without a time zone in all the files, they come in."""
    def zoned(*moments):
        return pl.Series("Start", list(moments)).dt.replace_time_zone("UTC").dt.convert_time_zone("America/Vancouver")

    pl.DataFrame({"Start": zoned(dt.datetime(2026, 7, 1, 19))}).write_parquet(tmp_path / "a.parquet")
    pl.DataFrame({"Start": zoned(dt.datetime(2026, 7, 2, 19), dt.datetime(2026, 12, 1, 20))}).write_parquet(tmp_path / "b.parquet")
    folder = {"source": "folder", "folder": str(tmp_path), "pattern": "*.parquet"}
    period = "(the period from 2026-11-01 09:00:00 to 2027-03-14 10:00:00 in UTC)"
    with pytest.raises(ActionError) as stop:
        act("parquet.import", None, folder)
    assert f"1 value is in such a period, e.g. 2026-12-01 20:00:00 in UTC from b.parquet {period}. Save the column in UTC" in str(stop.value)
    pl.DataFrame({"Start": [dt.date(2026, 12, 1)]}).write_parquet(tmp_path / "b.parquet")
    with pytest.raises(ActionError) as stop:
        act("parquet.import", None, folder)
    assert str(stop.value) == (
        "Column “Start”: Tafl's rules of the time zone America/Vancouver are older than its current rules, and give other "
        f"local times in some periods. 1 value is in such a period, e.g. 2026-12-01 08:00:00 in UTC from b.parquet {period}. "
        "In that file the column has no time zone, and putting the files together made its values local times of this "
        "time zone. Save the column without a time zone in all the files, or in UTC in all of them"
    )
    pl.DataFrame({"Start": [dt.datetime(2026, 7, 1, 12)]}).write_parquet(tmp_path / "a.parquet")  # its local time
    out = act("parquet.import", None, folder)
    assert out["Start"].to_list() == [dt.datetime(2026, 7, 1, 12), dt.datetime(2026, 12, 1)]
