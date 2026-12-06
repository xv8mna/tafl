"""The supported ranges (tafl.api.ranges): each limit, and just beyond it."""

import datetime as dt
import sys
from decimal import Decimal as D

import polars as pl
import pytest

from tafl.api import ranges
from tafl.api.ranges import OutsideRange

FIRST_DAY =(dt.date(1, 1, 1) - dt.date(1970, 1, 1)).days
LAST_DAY = (dt.date(9999, 12, 31) - dt.date(1970, 1, 1)).days
US = 86_400 * 1_000_000  # microseconds of a day


def _dates(*days: int | None) -> pl.DataFrame:
    return pl.DataFrame([pl.Series("Due", list(days), dtype=pl.Int32).cast(pl.Date)])


def _times(values: list[int | None], unit: str = "us", zone: str | None = None, name: str = "At") -> pl.DataFrame:
    return pl.DataFrame([pl.Series(name, values, dtype=pl.Int64).cast(pl.Datetime(unit, zone))])


def test_dates_of_the_years_1_to_9999_come_in():
    df = _dates(FIRST_DAY, LAST_DAY, None)
    assert ranges.check_frame(df).equals(df)
    times = _times([FIRST_DAY * US, (LAST_DAY + 1) * US - 1])  # 0001-01-01 00:00 and 9999-12-31 23:59:59.999999
    assert ranges.check_frame(times).equals(times)
    millis = _times([FIRST_DAY * 86_400_000, (LAST_DAY + 1) * 86_400_000 - 1], "ms")
    assert ranges.check_frame(millis).equals(millis)


@pytest.mark.parametrize(("day", "shown"), [(LAST_DAY + 1, "10000-01-01"), (FIRST_DAY - 1, "0000-12-31")])
def test_a_date_just_beyond_stops_the_import(day, shown):
    with pytest.raises(OutsideRange) as stop:
        ranges.check_frame(_dates(0, day, day), cuttable=True)
    assert str(stop.value) == (
        f"Column “Due”: 2 values are outside the dates that Tafl takes in, the years 1 to 9999: e.g. {shown}. "
        "The step's setting “Values outside Tafl's ranges” can cut them to 0001-01-01 and 9999-12-31"
    )
    assert stop.value.remedy == {"outside": "cut"}


def test_a_date_time_just_beyond_stops_and_steps_that_cant_cut_say_nothing_about_it():
    with pytest.raises(OutsideRange) as stop:
        ranges.check_frame(_times([0, (LAST_DAY + 1) * US]))
    assert str(stop.value) == (
        "Column “At”: 1 value is outside the date-times that Tafl takes in, the years 1 to 9999: e.g. 10000-01-01 00:00:00"
    )
    assert stop.value.remedy is None
    with pytest.raises(OutsideRange, match="e.g. 0000-12-31 23:59:59.999999$"):
        ranges.check_values(_times([FIRST_DAY * US - 1])["At"])


def test_the_cut_makes_the_first_or_the_last_moment_and_says_how_many():
    warnings = []
    df = pl.DataFrame([_dates(LAST_DAY + 5, None, FIRST_DAY - 400, 0, LAST_DAY + 1)["Due"], pl.Series("n", [1, 2, 3, 4, 5])])
    out = ranges.check_frame(df, cuttable=True, cut=True, warn=warnings.append)
    assert out["Due"].to_list() == [dt.date(9999, 12, 31), None, dt.date(1, 1, 1), dt.date(1970, 1, 1), dt.date(9999, 12, 31)]
    assert out["n"].to_list() == [1, 2, 3, 4, 5]
    assert warnings == ["3 values of [Due] were cut: 1 to 0001-01-01 and 2 to 9999-12-31"]
    warnings.clear()
    out = ranges.check_frame(_times([0, 10**18, None], "ms"), cuttable=True, cut=True, warn=warnings.append)
    assert out["At"].to_list() == [dt.datetime(1970, 1, 1), dt.datetime(9999, 12, 31, 23, 59, 59, 999000), None]
    assert warnings == ["1 value of [At] was cut to 9999-12-31 23:59:59.999"]


def test_a_time_zone_counts_with_its_local_time():
    """9999-12-31 23:00 in UTC is 10000-01-01 08:00 in Tokyo, which the grid would show; 0001-01-01
    01:00 in UTC is 0000-12-31 in New York (UTC-4:56 then)."""
    tokyo = _times([(LAST_DAY + 1) * US - 3600 * 1_000_000, (LAST_DAY + 1) * US - 9 * 3600 * 1_000_000 - 1], zone="Asia/Tokyo")
    with pytest.raises(OutsideRange) as stop:
        ranges.check_frame(tokyo)
    assert "1 value is outside the date-times that Tafl takes in, the years 1 to 9999, in UTC and in the local time of its time zone" in str(stop.value)
    assert "e.g. 10000-01-01 08:00:00 in Asia/Tokyo (9999-12-31 23:00:00 in UTC)" in str(stop.value)
    warnings = []
    out = ranges.check_frame(tokyo, cuttable=True, cut=True, warn=warnings.append)
    local = out["At"].dt.replace_time_zone(None).to_list()
    assert local == [dt.datetime(9999, 12, 31, 23, 59, 59, 999999)] * 2
    assert warnings == ["1 value of [At] was cut to 9999-12-31 23:59:59.999999 in Asia/Tokyo"]
    new_york = _times([FIRST_DAY * US + 3600 * 1_000_000, FIRST_DAY * US + 5 * 3600 * 1_000_000], zone="America/New_York")
    with pytest.raises(OutsideRange, match="e.g. 0000-12-31 20:03:58 in America/New_York"):
        ranges.check_frame(new_york)
    far = _times([900 * 10**16, 0], zone="Europe/Berlin")  # about 287,000 years on: it has no local time
    with pytest.raises(OutsideRange, match=r"e.g. 287168-08-24 16:00:00 in UTC$"):
        ranges.check_frame(far)


def test_a_time_zone_counts_by_its_moment_in_utc_too():
    """9999-12-31 23:30 in New York is 10000-01-01 04:30 in UTC: Python holds no such moment (Polars'
    to_list() ended with a crash), so it is outside, as a formula's date-time with a time zone. The
    cut makes it the last moment that is inside in both (9999-12-31 18:59:59.999999 there)."""
    last = (LAST_DAY + 1) * US - 1  # 9999-12-31 23:59:59.999999 in UTC
    new_york = _times([last + 5 * 3600 * 1_000_000 - 30 * 60 * 1_000_000 + 1, last], zone="America/New_York")
    with pytest.raises(OutsideRange) as stop:
        ranges.check_frame(new_york)
    assert "e.g. 9999-12-31 23:30:00 in America/New_York (10000-01-01 04:30:00 in UTC)" in str(stop.value)
    warnings = []
    out = ranges.check_frame(new_york, cuttable=True, cut=True, warn=warnings.append)
    assert out["At"].to_physical().to_list() == [last, last] and out["At"].to_list()[0].year == 9999
    assert warnings == ["1 value of [At] was cut to 9999-12-31 18:59:59.999999 in America/New_York"]  # as the grid shows it
    early = _times([FIRST_DAY * US - 1, FIRST_DAY * US], zone="Asia/Kolkata")  # 0001-01-01 05:53:27.999999 there (the local mean time)
    with pytest.raises(OutsideRange, match=r"e\.g\. 0001-01-01 05:53:27\.999999 in Asia/Kolkata \(0000-12-31 23:59:59\.999999 in UTC\)"):
        ranges.check_frame(early)


@pytest.mark.parametrize("dtype", [pl.Date, pl.Datetime("ms"), pl.Datetime("us"), pl.Datetime("ns"), pl.Datetime("us", "UTC")])
def test_duckdbs_infinity_is_named_in_the_message_of_a_formula(dtype):
    """A formula's highest value of the type (and -infinity its negative) is DuckDB's infinity:
    5881580-07-11 or 294247-01-10 04:00:54.775807 as a date told nothing. Any other step's (a
    file's, Change type's) is named as the date it is: before, infinity there too."""
    end = 2**31 - 1 if dtype == pl.Date else 2**63 - 1
    for physical, word in ((end, "infinity"), (-end, "-infinity")):
        values = pl.Series("At", [physical, None], dtype=pl.Int32 if dtype == pl.Date else pl.Int64).cast(dtype)
        with pytest.raises(OutsideRange) as stop:
            ranges.check_values(values, "At", infinity=True)
        assert str(stop.value).endswith(f": e.g. {word}"), str(stop.value)
        with pytest.raises(OutsideRange) as stop:
            ranges.check_values(values, "At")
        assert "infinity" not in str(stop.value)
        with pytest.raises(OutsideRange) as stop:
            ranges.check_frame(values.to_frame())
        assert "infinity" not in str(stop.value)


@pytest.mark.parametrize(
    ("dtype", "physical", "shown"),
    [
        (pl.Date, 2**31 - 1, ": e.g. 5881580-07-11. "),
        (pl.Datetime("ms"), 2**63 - 1, ": e.g. 292278994-08-17 07:12:55.807. "),
        (pl.Datetime("us"), 2**63 - 1, ": e.g. 294247-01-10 04:00:54.775807. "),
        (pl.Datetime("us", "Asia/Tokyo"), 2**63 - 1, ": e.g. 294247-01-10 04:00:54.775807 in UTC. "),
        (pl.Datetime("ns"), 2**63 - 1, " (e.g. 2262-04-11 23:47:16.854775807); "),
        (pl.Datetime("ns"), -(2**63 - 1), " (e.g. 1677-09-21 00:12:43.145224193); "),
        (pl.Datetime("ns", "UTC"), 2**63 - 1, " (e.g. 2262-04-11 23:47:16.854775807 in UTC); "),
        (pl.Datetime("ns", "Asia/Tokyo"), -(2**63 - 1), " (e.g. 1677-09-21 00:12:43.145224193 in UTC); "),
    ],
)
def test_the_highest_value_of_a_type_is_named_as_the_date_it_is(dtype, physical, shown):
    """An import's (and Change type's) highest value of a type and its negative: the last
    nanosecond, 2262-04-11 23:47:16.854775807, which many programs write as their latest
    date-time; the date-time of a column with a time zone by its moment, in UTC."""
    values = pl.Series("At", [physical, 0], dtype=pl.Int32 if dtype == pl.Date else pl.Int64).cast(dtype)
    with pytest.raises(OutsideRange) as stop:
        ranges.check_frame(values.to_frame(), cuttable=True)
    assert shown in str(stop.value)


def test_nanoseconds_beyond_their_days_become_microseconds_unless_digits_would_go():
    first, last = ranges.NANOSECONDS
    inside = _times([first, last], "ns")
    assert ranges.check_frame(inside).equals(inside)
    for beyond in (first - 1000, last + 1, 2**63 - 807):
        out = ranges.check_frame(_times([beyond - beyond % 1000, 0], "ns"))
        assert out.schema["At"] == pl.Datetime("us") and out["At"].to_physical()[0] == (beyond - beyond % 1000) // 1000
    with pytest.raises(OutsideRange) as stop:
        ranges.check_frame(_times([last + 1, 1], "ns"))
    assert str(stop.value) == (
        "Column “At” holds date-times in nanoseconds, which Tafl takes in from 1677-09-22 to 2262-04-10, and 1 is beyond "
        "(e.g. 2262-04-11 00:00:00); in microseconds, which reach further, 1 value would lose its digits below a "
        "microsecond (e.g. 1970-01-01 00:00:00.000000001)"
    )


@pytest.mark.parametrize("unit", ["ms", "us"])
def test_time_spans_of_up_to_10000_years(unit):
    most = ranges.SPAN_DAYS * 86_400 * {"ms": 1000, "us": 10**6}[unit]
    spans = pl.DataFrame([pl.Series("Span", [most, -most, None], dtype=pl.Int64).cast(pl.Duration(unit))])
    assert ranges.check_frame(spans).equals(spans)
    with pytest.raises(OutsideRange) as stop:
        ranges.check_frame(spans.with_columns(pl.col("Span") * 2))
    assert str(stop.value).startswith("Column “Span”: 2 time spans are longer than the 10,000 years that Tafl takes in")
    with pytest.raises(OutsideRange, match="1 time span is longer"):
        ranges.check_values(pl.Series("Span", [-most - 1], dtype=pl.Int64).cast(pl.Duration(unit)))


def test_column_names():
    ranges.check_names(["a\tb", "line\nbreak\r", "x" * 1000, "ä€😀"])
    with pytest.raises(OutsideRange) as stop:
        ranges.check_names(["ok", "a\x00b"])
    assert str(stop.value) == (
        "Column 2 (“a␀b”) can't be used: it holds the control character U+0000, and a column's name can hold no control "
        "characters other than tabs and line breaks"
    )
    for name in ("\x1fname", "x\x7f", "\x0bx", "\x0c"):
        with pytest.raises(OutsideRange, match="control character U\\+00"):
            ranges.check_names([name])
    with pytest.raises(OutsideRange, match="it has 1,001 characters, and a column's name can have at most 1,000"):
        ranges.check_frame(pl.DataFrame({"x" * 1001: [1]}))


@pytest.mark.parametrize("brk", ["\x85", "\u2028", "\u2029"], ids=["U+0085", "U+2028", "U+2029"])
def test_a_name_with_next_line_or_a_unicode_line_break_is_shown_on_one_line(brk):
    """U+0085 (next line), U+2028 (line separator) and U+2029 (paragraph separator) end a line, as a
    line feed does, and a column's name can hold them: a message shows them as ␤. Before (0.7.1), a
    message showed them as they are, and the console printed the rest of it on a line of its own."""
    assert ranges.name_problem("A" + brk + "B") is None
    assert ranges.shown_name("A" + brk + "B") == "A␤B"
    assert ranges.shown_name("^A" + brk + ".*$") == "^A␤.*$"
    assert ranges.shown_name(brk * 70) == "␤" * 59 + "…"
    with pytest.raises(OutsideRange) as stop:
        ranges.check_names(["A" + brk + "B\x00"])
    assert str(stop.value).startswith("Column 1 (“A␤B␀”) can't be used: it holds the control character U+0000")


def test_a_shown_name_stays_on_one_line_whatever_line_break_it_holds():
    """Every character at which str.splitlines ends a line (the console splits messages at the same
    ones): found by trying all characters, not from a list."""
    breaks = [chr(code) for code in range(sys.maxunicode + 1) if len(("a" + chr(code) + "b").splitlines()) > 1]
    assert {"\n", "\r", "\x0b", "\x85", "\u2028", "\u2029"} <= set(breaks)
    for brk in [*breaks, "\r\n"]:
        assert len(ranges.shown_name("a" + brk + "b").splitlines()) == 1, ascii(brk)


def test_numbers_read_from_text_reach_as_far_as_decimal_numbers_do():
    texts = ["1.7976931348623157e308", "1.7976931348623159e308", "2.2250738585072014e-308", "2.2250738585072011e-308",
             "1e-400", "0,0e-999", "inf", "-infinity", "nan", "0", "-0.0", "1e400"]  # fmt: skip
    numbers = pl.Series([float(t.replace(",", ".")) for t in texts])
    outside = ranges.floats_outside(pl.Series(texts), numbers).to_list()
    assert outside == [False, True, False, True, True, False, False, False, False, False, False, True]
    assert ranges.typed_float_problem("1e400", float("inf"), "Net") == (
        "'1e400' is too big for a decimal number (column 'Net'): decimal numbers reach up to 1.7976931348623157e+308"
    )
    assert ranges.typed_float_problem(" 1e-400 ", 0.0, "Net") == (
        "'1e-400' is too close to 0 for a decimal number (column 'Net'): a value other than 0 needs to be at least "
        "2.2250738585072014e-308"
    )
    assert ranges.typed_float_problem("inf", float("inf"), "Net") is None
    long = ranges.typed_float_problem("0," + "0" * 400 + "1", 0.0, "Net")  # a message shows the start of a long one
    assert long.startswith("'0," + "0" * 57 + "…' is too close to 0 for a decimal number (column 'Net')")


def test_a_zero_with_its_exponent_before_a_currency_sign_or_a_minus_is_0():
    """A number is read without spaces and currency signs, with its minus first: 0e5 €, 0e5- and
    0e1 1 are 0, and the digits of their exponent are none of the number's. They were "too close to
    0 for a decimal number"; 1e-400 € still is. With the number as the step read it (plain), a 0
    takes no query."""
    texts = ["0e5 €", "0e5€", "0e5$", "0e-5 €", "0,0e5 €", "0e5-", "0E5-", "0e5 -", "0e1 1", "1e-400 €", "1e-400-", "0e5"]
    numbers = pl.Series([0.0] * 5 + [-0.0] * 3 + [0.0, 0.0, -0.0, 0.0])
    assert ranges.floats_outside(pl.Series(texts), numbers).to_list() == [False] * 9 + [True, True, False]
    for text, number in zip(texts[:9], numbers, strict=False):
        assert ranges.typed_float_problem(text, number, "Net") is None
    assert ranges.typed_float_problem("1e-400 €", 0.0, "Net") == (
        "'1e-400 €' is too close to 0 for a decimal number (column 'Net'): a value other than 0 needs to be at least "
        "2.2250738585072014e-308"
    )
    assert ranges.typed_float_problem("0e5 €", 0.0, "Net", plain="0e5") is None
    assert ranges.typed_float_problem("1e-400 €", 0.0, "Net", plain="1e-400").startswith("'1e-400 €' is too close")


def test_digits_of_a_decimal_number():
    assert ranges.typed_digits_problem("123456789012345", 123456789012345.0, "Net", ".") is None  # 15 digits
    assert ranges.typed_digits_problem("0,1", 0.1, "Net", ",") is None
    assert ranges.typed_digits_problem("12345678901234567", 12345678901234567.0, "Net", ".") == (
        "'12345678901234567' has more digits than a decimal number keeps (about 15), so in column 'Net' it would be "
        "12345678901234568"
    )


_BIG_32 = "is too big for a decimal number of 32 bits (column 'Net'): decimal numbers of 32 bits reach up to 3.4028235e+38"
_SMALL_32 = (
    "is too close to 0 for a decimal number of 32 bits (column 'Net'): a value other than 0 needs to be at least "
    "1.1754944e-38"
)


def test_numbers_typed_for_decimal_numbers_of_32_bits_reach_as_far_as_those_do():
    """A plugin's column of decimal numbers of 32 bits (Float32): the largest one and a number that
    becomes it fit, one that becomes infinite there doesn't; the smallest that keeps all its digits
    fits, one below it (fewer digits, or 0) doesn't; 0, nan and the word inf are what they say.
    Before, the limits of 64 bits applied: 3.5e38 became infinity, 1e-46 became 0."""
    f32 = pl.Float32
    for text in ["3.4028234663852886e38", "3,4028235e38", "-3,4028235e38", "1.1754943508222875e-38", "0", "0e5 €", "nan", "inf", "1,5"]:
        number = float(text.replace(",", ".").replace(" €", ""))
        assert ranges.typed_float_problem(text, number, "Net", dtype=f32) is None, text
    for text, number, message in [
        ("3,4028236e38", 3.4028236e38, _BIG_32),  # beyond the largest (and the halfway point to the next power of 2)
        ("-3,5e38", -3.5e38, _BIG_32),
        ("1e300", 1e300, _BIG_32),
        ("1e400", float("inf"), _BIG_32),
        ("1,1754942e-38", 1.1754942e-38, _SMALL_32),  # below the smallest: fewer digits
        ("-1e-46", -1e-46, _SMALL_32),  # becomes 0
        ("1e-400", 0.0, _SMALL_32),
    ]:
        assert ranges.typed_float_problem(text, number, "Net", dtype=f32) == f"'{text}' {message}", text
    assert ranges.typed_float_problem("3,5e38", 3.5e38, "Net") is None  # in 64 bits as before
    assert ranges.typed_float_problem("1e-400 €", 0.0, "Net", plain="1e-400", dtype=f32) == f"'1e-400 €' {_SMALL_32}"


def test_digits_of_a_decimal_number_of_32_bits():
    """Every number of up to 6 significant digits keeps them in 32 bits, many of 7 or more do (as the
    grid shows them); one that doesn't stops, as in 64 bits. Before, 16777217 became 16777216."""
    f32 = pl.Float32
    kept = [("999999", 999999.0), ("1234567", 1234567.0), ("16777216", 16777216.0), ("123456,7", 123456.7), ("0,1", 0.1),
            ("3,4028235e38", 3.4028235e38), ("1,1754944e-38", 1.1754944e-38)]  # fmt: skip
    for text, number in kept:  # the limits as the message names them, too
        assert ranges.typed_digits_problem(text, number, "Net", ",", dtype=f32) is None, text
    assert ranges.typed_digits_problem("1,1754943508222875e-38", 1.1754943508222875e-38, None, ",", dtype=f32) == (
        "'1,1754943508222875e-38' has more digits than a decimal number of 32 bits keeps (about 7), so it would be "
        "0.000000000000000000000000000000000000011754944"
    )
    assert ranges.typed_digits_problem("16777217", 16777217.0, "Net", ",", dtype=f32) == (
        "'16777217' has more digits than a decimal number of 32 bits keeps (about 7), so in column 'Net' it would be 16777216"
    )
    assert ranges.typed_digits_problem("0,12345678", 0.12345678, None, ",", dtype=f32) is None  # the grid shows 0.12345678
    assert ranges.typed_digits_problem("8589973000", 8589973000.0, None, ",", dtype=f32) == (  # 7 significant digits
        "'8589973000' has more digits than a decimal number of 32 bits keeps (about 7), so it would be 8589974000"
    )
    assert ranges.typed_digits_problem("16777217", 16777217.0, "Net", ",") is None  # 64 bits keep it


def test_exact_decimals_of_up_to_38_digits():
    fits = [D("1" * 30 + ".12345678"), D("-0.5"), None]
    assert ranges.fit_decimals("Amount", fits) == (fits, 8)
    long = [D("1" * 30 + ".123456789"), D("2.5")]  # 39 digits
    with pytest.raises(OutsideRange) as stop:
        ranges.fit_decimals("Amount", long)
    assert str(stop.value) == (
        "Column “Amount”: an exact decimal holds 38 digits, which Tafl takes in, decimal places included; beside the column's "
        f"longest whole part, 8 decimal places fit, and 1 value has more: e.g. {long[0]}"
    )
    assert stop.value.remedy is None
    warnings = []
    with ranges.importing({"outside": "stop"}, warnings.append), pytest.raises(OutsideRange) as stop:
        ranges.fit_decimals("Amount", long)
    assert str(stop.value).endswith(f"e.g. {long[0]}. The step's setting “Values outside Tafl's ranges” can round them to 8 decimal places")
    assert stop.value.remedy == {"outside": "cut"}
    with ranges.importing({"outside": "cut"}, warnings.append):
        assert ranges.fit_decimals("Amount", long) == ([D("1" * 30 + ".12345679"), D("2.50000000")], 8)
    assert warnings == ["1 value of [Amount] was rounded to 8 decimal places, to fit into the 38 digits of an exact decimal"]
    whole = [D("1" * 39)]
    with ranges.importing({"outside": "cut"}, warnings.append), pytest.raises(OutsideRange) as stop:
        ranges.fit_decimals("Id", whole)
    assert str(stop.value) == (
        "Column “Id”: an exact decimal holds 38 digits, which Tafl takes in, and 1 value has more before the decimal point: "
        f"e.g. {'1' * 39}. No number of decimal places makes it fit"
    )
    assert stop.value.remedy is None
    assert ranges.literal_digits("1200000000000000000000000000000000003.02") == 39
    assert ranges.literal_digits("000123.4500") == 7 and ranges.literal_digits(".5") == 1


def test_texts_of_dates_far_beyond():
    assert ranges.text_of(FIRST_DAY - 1, pl.Date) == "0000-12-31"
    assert ranges.text_of(LAST_DAY + 1, pl.Date) == "10000-01-01"
    assert ranges.text_of(-(10**8), pl.Date) == "-271821-04-20"
    assert ranges.text_of(1_500, pl.Datetime("ms")) == "1970-01-01 00:00:01.5"
    for day in (0, 1, 59, 60, 365, 11_016, -1, -719_162, 2_932_896):
        assert ranges.text_of(day, pl.Date) == (dt.date(1970, 1, 1) + dt.timedelta(days=day)).isoformat()


def test_wide_frames_are_checked_in_one_query():
    """4,000 date columns: their lowest and highest values come from one query."""
    import time

    df = pl.DataFrame({f"d{i}": pl.Series([0, 100, None], dtype=pl.Int32).cast(pl.Date) for i in range(4_000)})
    start = time.perf_counter()
    assert ranges.check_frame(df) is df
    assert time.perf_counter() - start < 2


class _Cut(dict):
    """The settings of an import step that cuts values outside the ranges."""


def _fitted(values: list[D | None], cut: bool = True) -> tuple[list[D | None], int, list[str]]:
    warnings: list[str] = []
    with ranges.importing(_Cut(outside="cut" if cut else "stop"), warnings.append):
        fitted, places = ranges.fit_decimals("x", values)
    return fitted, places, warnings


def test_a_cut_that_rounds_up_into_one_more_whole_digit_takes_one_decimal_place_fewer():
    """9…9.95 (37 nines) rounded to the 1 decimal place that fits beside 37 digits is 10…0.0, of 39
    digits: Arrow or Polars stopped the import with their own words. It gets one place fewer; the
    stop names that number of places, which the cut then keeps."""
    fitted, places, warnings = _fitted([D("9" * 37 + ".95"), D("1.5"), None])
    assert (fitted, places) == ([D(10**37), D(2), None], 0)
    assert warnings == ["2 values of [x] were rounded to 0 decimal places, to fit into the 38 digits of an exact decimal"]
    fitted, places, _ = _fitted([D("0." + "9" * 38 + "5")])  # 39 places: 38 of them round it up to 1
    assert (fitted, places) == ([D(1)], 37)
    with pytest.raises(OutsideRange, match="beside the column's longest whole part, 0 decimal places fit, and 1 value"):
        _fitted([D("9" * 37 + ".95")], cut=False)
    with pytest.raises(OutsideRange) as stop:  # 38 nines and a half: 38 digits before the point, 39 when rounded
        _fitted([D("9" * 38 + ".5"), D("-" + "9" * 38 + ".5"), D("9" * 38 + ".4")])
    assert str(stop.value) == (
        "Column “x”: an exact decimal holds 38 digits, which Tafl takes in, and 2 values have 38 digits before the decimal "
        "point, which become 39 when they are rounded to a whole number: e.g. 99999999999999999999999999999999999999.5. "
        "No number of decimal places makes them fit"
    )
    with pytest.raises(OutsideRange, match="1 value has 38 digits before the decimal point, which become 39 when it is rounded"):
        _fitted([D("9" * 38 + ".5")])


def test_the_advice_to_cut_names_one_decimal_place_in_the_singular():
    """36 nines and .995 beside 1.123: 2 places would round it up to 37 whole digits, so 1 fits."""
    values = [D("9" * 36 + ".995"), D("1.123")]
    with pytest.raises(OutsideRange) as stop:
        _fitted(values, cut=False)
    assert "1 decimal place fits, and 2 values have more" in str(stop.value)
    assert str(stop.value).endswith("can round them to 1 decimal place")
    fitted, places, warnings = _fitted(values)
    assert (fitted, places) == ([D("1" + "0" * 36 + ".0"), D("1.1")], 1)
    assert warnings == ["2 values of [x] were rounded to 1 decimal place, to fit into the 38 digits of an exact decimal"]


def test_values_beyond_38_digits_only_by_zeros_at_the_end_of_their_scale_come_in():
    """decimal(40, 10) with 29 whole digits: 1.1200000000 needs 39 digits only for its last zeros.
    The stop ended with the bare message "StopIteration"; no value changes without them."""
    values = [D("1" * 29 + ".1200000000"), D("1.5000000000"), None]
    for cut in (False, True):
        fitted, places, warnings = _fitted(values, cut)
        assert (fitted, places, warnings) == ([D("1" * 29 + ".12"), D("1.5"), None], 9, [])


def test_the_cut_rounds_half_away_from_zero():
    """As a person rounds (and Excel): 5 at the first place that goes rounds up, also after an even
    digit (half to even would make .12345678)."""
    fitted, places, _ = _fitted([D("1" * 30 + ".123456785"), D("-" + "1" * 30 + ".123456785")])
    assert places == 8 and fitted == [D("1" * 30 + ".12345679"), D("-" + "1" * 30 + ".12345679")]


@pytest.mark.parametrize("name", ["*", "^a.*$", "^x$"])
def test_the_checks_take_a_column_named_like_a_pattern(name):
    """Polars' Series methods find a Series by its name, which they read as a pattern (an IndexError,
    or every column): the checks give it a fixed name."""
    nanoseconds = pl.DataFrame({name: pl.Series([-9_223_372_000_000_000_000, 0], dtype=pl.Int64).cast(pl.Datetime("ns"))})
    assert ranges.check_frame(nanoseconds).schema == {name: pl.Datetime("us")}  # whole microseconds beyond their days
    assert ranges.check_values(nanoseconds[name], name).dtype == pl.Datetime("us")
    dates = pl.DataFrame({name: [dt.date(2020, 1, 1)], "abc": [dt.date(10, 1, 1)]})
    assert ranges.check_frame(dates).equals(dates)
    span = pl.Series(name, [ranges.SPAN_DAYS * 86_400_000_001], dtype=pl.Int64).cast(pl.Duration("us"))
    with pytest.raises(OutsideRange, match="1 time span is longer"):
        ranges.check_spans(span, name)
    outside = ranges.floats_outside(pl.Series(name, ["1", "1e400"]), pl.Series(name, [1.0, float("inf")]))
    assert outside.name == "outside" and outside.to_list() == [False, True]


@pytest.mark.parametrize(
    ("zone", "first", "last"),
    [
        ("America/New_York", "0001-01-01 00:00:00", "9999-12-31 18:59:59.999999"),
        ("Etc/GMT+12", "0001-01-01 00:00:00", "9999-12-31 11:59:59.999999"),
        ("Asia/Tokyo", "0001-01-01 09:18:59", "9999-12-31 23:59:59.999999"),
    ],
)
def test_the_cut_of_a_time_zone_names_the_moments_that_are_inside(zone, first, last):
    """In UTC and in the local time: the stop's advice and the cut's warning name the first and last
    moment that are inside in both, in the zone's local time, as the grid shows them."""
    beyond = _times([(LAST_DAY + 1) * US + 13 * 3600 * 1_000_000, FIRST_DAY * US - 13 * 3600 * 1_000_000, 0], zone=zone)
    with pytest.raises(OutsideRange) as stop:
        ranges.check_frame(beyond, cuttable=True)
    assert str(stop.value).endswith(f"can cut them to {first} in {zone} and {last} in {zone}")
    warnings = []
    out = ranges.check_frame(beyond, cuttable=True, cut=True, warn=warnings.append)
    assert warnings == [f"2 values of [At] were cut: 1 to {first} in {zone} and 1 to {last} in {zone}"]
    lowest, highest = ranges._ends(pl.Datetime("us", zone))
    assert out["At"].to_physical().to_list() == [highest, lowest, 0]


# --- time zones whose rules in Tafl are older than their current rules ---------------------------------

VANCOUVER = "America/Vancouver"
WINTER = (1793523600, 1805018400)  # its first such period: 2026-11-01 09:00 to 2027-03-14 10:00 in UTC, in seconds
PER_SECOND = {"ms": 1_000, "us": 1_000_000, "ns": 1_000_000_000}
LAST_OF_WINTER = {"ms": "2027-03-14 09:59:59.999", "us": "2027-03-14 09:59:59.999999", "ns": "2027-03-14 09:59:59.999999999"}


def _zone_stop(count: int, example: str, period: str, advice: str, name: str = "Start", zone: str = VANCOUVER) -> str:
    values = f"{count} value{'s are' if count != 1 else ' is'}"
    return (
        f"Column “{name}”: Tafl's rules of the time zone {zone} are older than its current rules, and give other local "
        f"times in some periods. {values} in such a period, e.g. {example} in UTC (the period from {period} in UTC). {advice}"
    )


@pytest.mark.parametrize("unit", ["ms", "us", "ns"])
def test_a_date_time_in_a_period_of_older_rules_of_its_time_zone_stops(unit):
    """From the first moment of the period to the last one, in the column's unit; not just before
    it, nor at its end. The step's setting to cut doesn't help: there is no limit to cut to."""
    per = PER_SECOND[unit]
    start, end = WINTER[0] * per, WINTER[1] * per
    outside = _times([start - 1, end, None], unit, VANCOUVER, "Start")
    assert ranges.check_frame(outside).equals(outside)
    assert ranges.check_values(outside["Start"], "Start").equals(outside["Start"])
    period = "2026-11-01 09:00:00 to 2027-03-14 10:00:00"
    for value, shown in ((start, "2026-11-01 09:00:00"), (end - 1, LAST_OF_WINTER[unit])):
        inside = _times([start - 1, end, value, None], unit, VANCOUVER, "Start")
        with pytest.raises(OutsideRange) as stop:
            ranges.check_frame(inside, cuttable=True, cut=True)
        assert str(stop.value) == _zone_stop(1, shown, period, ranges.ZONE_FILE)
        assert stop.value.remedy is None
        with pytest.raises(OutsideRange) as stop:
            ranges.check_values(inside["Start"], "Start")
        assert str(stop.value) == _zone_stop(1, shown, period, ranges.ZONE_STEP)


def test_the_stop_counts_the_values_of_all_periods_and_shows_the_first():
    seconds = [WINTER[0] - 1, 1828000000, WINTER[0] + 86_400, None, WINTER[0] + 3600]  # 1828000000: in the next winter
    df = _times([s * 1_000_000 if s is not None else None for s in seconds], zone=VANCOUVER, name="Start")
    with pytest.raises(OutsideRange) as stop:
        ranges.check_frame(df)
    assert str(stop.value) == _zone_stop(3, "2027-12-05 09:46:40", "2027-11-07 09:00:00 to 2028-03-12 10:00:00", ranges.ZONE_FILE)


def test_date_times_before_after_and_between_the_periods_come_in():
    """Also those beyond the days of the periods, which the quick look by day doesn't hold."""
    seconds = [
        int(dt.datetime(year, month, day, tzinfo=dt.UTC).timestamp())
        for year, month, day in ((1, 1, 2), (1990, 1, 1), (2026, 10, 31), (2027, 7, 1), (2099, 7, 1), (2100, 1, 1), (9999, 12, 31))
    ]
    df = _times([s * 1_000_000 for s in seconds], zone=VANCOUVER, name="Start")
    assert ranges.check_frame(df).equals(df)
    inside = _times([s * 1_000_000 for s in [*seconds, WINTER[0]]], zone=VANCOUVER, name="Start")
    with pytest.raises(OutsideRange, match=r"1 value is in such a period, e\.g\. 2026-11-01 09:00:00 in UTC"):
        ranges.check_frame(inside)


@pytest.mark.parametrize("zone", ["Europe/Berlin", None, "UTC"])
def test_a_column_of_another_time_zone_or_without_one_has_no_such_periods(zone):
    df = _times([WINTER[0] * 1_000_000, None], zone=zone, name="Start")
    assert ranges.check_frame(df).equals(df)
    assert ranges.check_values(df["Start"], "Start").equals(df["Start"])


def test_a_period_from_the_year_1_in_nanoseconds():
    """CST6CDT had -06:00 before 1883 in Python's rules; Polars has the local mean time of Chicago
    there. Nanoseconds start in 1677: the period is named from the year 1, as it is."""
    df = _times([ranges.NANOSECONDS[0], None], "ns", "CST6CDT", "Start")
    with pytest.raises(OutsideRange) as stop:
        ranges.check_frame(df)
    assert str(stop.value) == _zone_stop(
        1, "1677-09-22 00:00:00", "0001-01-01 00:00:00 to 1883-11-18 18:00:00", ranges.ZONE_FILE, zone="CST6CDT"
    )


def test_the_quick_look_by_day_finds_what_a_look_at_each_value_finds():
    """20,000 moments of 2020 to 2099 in Vancouver (many near the clock changes): those whose local
    time Polars and Python give differently are the values that stop, no other. (After 2099 they
    differ too: Polars knows clock changes only up to 2099, a known limit of its own.)"""
    import random
    import zoneinfo

    rng = random.Random(7)
    zone = zoneinfo.ZoneInfo(VANCOUVER)
    low, high = int(dt.datetime(2020, 1, 1, tzinfo=dt.UTC).timestamp()), int(dt.datetime(2100, 1, 1, tzinfo=dt.UTC).timestamp())
    near = [min(s + rng.randrange(-7200, 7200), high - 1) for s in rng.choices(ranges._zone_ends(VANCOUVER), k=10_000)]
    seconds = [rng.randrange(low, high) for _ in range(10_000)] + near
    moments = pl.Series("Start", [s * 1_000_000 for s in seconds], dtype=pl.Int64).cast(pl.Datetime("us", VANCOUVER))
    polars = moments.dt.replace_time_zone(None).to_list()
    python = [dt.datetime.fromtimestamp(s, zone).replace(tzinfo=None) for s in seconds]
    differ = [a != b for a, b in zip(polars, python, strict=True)]
    assert 0 < sum(differ) < len(seconds)
    with pytest.raises(OutsideRange, match=rf"Column “Start”: .* {sum(differ):,} values are in such a period"):
        ranges.check_values(moments, "Start")
    agree = moments.filter(~pl.Series(differ))
    assert ranges.check_values(agree, "Start").equals(agree)


def test_a_typed_date_time_in_such_a_period():
    first, last = WINTER[0] * 1_000_000, WINTER[1] * 1_000_000 - 1
    message = (
        "'2026-12-01 12:00' (column 'Start') is in a period in which Tafl's rules of the time zone America/Vancouver "
        "are older than its current rules and give other local times: from 2026-11-01 09:00:00 to 2027-03-14 10:00:00 "
        f"in UTC. {ranges.ZONE_STEP}"
    )
    for moment in (first, last):
        assert ranges.typed_period_problem(" 2026-12-01 12:00 ", VANCOUVER, moment, "Start") == message
    assert ranges.typed_period_problem("x", VANCOUVER, first, None).startswith("'x' is in a period in which")
    for moment in (first - 1, last + 1):
        assert ranges.typed_period_problem("x", VANCOUVER, moment, "Start") is None
    assert ranges.typed_period_problem("x", "Europe/Berlin", first, "Start") is None
    assert ranges.typed_period_problem("x", None, first, "Start") is None


def test_a_compared_local_time_stops_only_within_two_hours_of_the_ends_of_its_period():
    """Filter rows and Find: two hours or more inside the period, the local time is a moment in it
    by the current rules too (they differ by an hour at most), and no value of a column is there;
    outside the periods both rules read it as the same moment (see ranges.typed_period_problem).
    The periods of Europe/Chisinau are an hour long: each of their local times stops."""
    hours = 7_200
    start, end = WINTER

    def stops(second: int, zone: str = VANCOUVER, text: str = "x") -> bool:
        return ranges.typed_period_problem(text, zone, second * 1_000_000, "Start", compared=True) is not None

    assert [stops(s) for s in (start, start + hours - 1, start + hours, end - hours - 1, end - hours, end - 1)] == [True, True, False, False, True, True]
    assert not stops(start - 1) and not stops(end) and not stops(start - 86_400) and not stops(end + 3_600)
    assert ranges.typed_period_problem("x", VANCOUVER, (start + hours) * 1_000_000, "Start") is not None  # written: always
    chisinau = ranges._zone_ends("Europe/Chisinau")  # periods of an hour, at the clock changes
    assert all(stops(second, "Europe/Chisinau") for second in (chisinau[0], chisinau[0] + 1800, chisinau[1] - 1))
    # 'today' is a moment by the current rules (see rows._today): no rules of its own here any more
    assert [stops(s, text="today") for s in (start - 1, start + 86_400, end, end + 3_600)] == [False, False, False, False]


def test_a_column_of_nanoseconds_that_becomes_microseconds_is_still_checked_for_the_periods():
    """A value within the last day of the nanoseconds makes the column microseconds (see check_frame):
    the one in the period still stops."""
    last = ranges.NANOSECONDS[1] + 3_600_000_000_001  # 2262-04-11 01:00 in UTC: beyond the nanoseconds' last day
    df = _times([1_796_155_200 * 1_000_000_000, last], "ns", VANCOUVER, "Start")  # 2026-12-01 20:00 in UTC
    with pytest.raises(OutsideRange, match="1 value is in such a period, e.g. 2026-12-01 20:00:00 in UTC"):
        ranges.check_frame(df)


@pytest.mark.parametrize(
    ("zone", "moment"),
    [
        ("CST6CDT", dt.datetime(1883, 11, 18, 12)),  # the last day of the period from the year 1 (it ends at 18:00 in UTC)
        ("America/Sao_Paulo", dt.datetime(1965, 4, 1, 1)),  # in the period 1965-03-31 02:00 to 1965-04-01 02:00 in UTC
    ],
)
def test_a_value_before_1970_on_the_last_day_of_a_period_stops(zone, moment):
    """The day of a value before 1970 is the earlier one, not the one toward 1970."""
    s = pl.Series("S", [moment], dtype=pl.Datetime("us")).dt.replace_time_zone("UTC").dt.convert_time_zone(zone)
    with pytest.raises(OutsideRange, match="1 value is in such a period"):
        ranges.check_values(s, "S")


def _zoned(name: str, seconds: list[int | None], zone: str = VANCOUVER, unit: str = "us") -> pl.Series:
    per = PER_SECOND[unit]
    return pl.Series(name, [s * per if s is not None else None for s in seconds], dtype=pl.Int64).cast(pl.Datetime(unit, zone))


IN_WINTER = WINTER[0] + 86_400 * 30  # 2026-12-01 09:00 in UTC
SUMMER = 1_782_932_400  # 2026-07-01 19:00 in UTC: no period


@pytest.mark.parametrize("width", [0, 60], ids=["narrow", "wide"])
def test_check_zones_looks_at_each_column_whose_time_zone_has_periods(width):
    """Columns named like a pattern too, and of each unit; those of other zones, without one and of
    other types are left out (in a table of more than 50 columns, Polars tells them). The message
    names a column with a value in a period, how many of its values are, the first of them, and
    the advice."""
    others = [
        _zoned("*", [SUMMER, None, SUMMER]),
        _zoned("Berlin", [IN_WINTER] * 3, "Europe/Berlin"),
        pl.Series("Plain", [dt.datetime(2026, 12, 1, 12)] * 3),
        pl.Series("Day", [dt.date(2026, 12, 1)] * 3),
        *(pl.Series(f"n{k}", [k] * 3) for k in range(width)),
    ]
    pattern = _zoned("^a.*$", [SUMMER, IN_WINTER, IN_WINTER + 1], unit="ms")
    last = _zoned("Last", [IN_WINTER, SUMMER, None], unit="ns")
    with pytest.raises(OutsideRange) as stop:
        ranges.check_zones(pl.DataFrame([*others, pattern, last]), ranges.ZONE_RESULT)
    period = "2026-11-01 09:00:00 to 2027-03-14 10:00:00"
    assert str(stop.value) == _zone_stop(2, "2026-12-01 09:00:00", period, ranges.ZONE_RESULT, name="^a.*$")
    assert stop.value.row == 1
    for outside in (pl.DataFrame(others), pl.DataFrame([*others, pattern, last]).head(0), pl.DataFrame()):
        ranges.check_zones(outside, ranges.ZONE_RESULT)
    with pytest.raises(OutsideRange) as stop:
        ranges.check_zones(pl.DataFrame([*others, last]), ranges.ZONE_FILE)
    assert str(stop.value) == _zone_stop(1, "2026-12-01 09:00:00", period, ranges.ZONE_FILE, name="Last")


@pytest.mark.parametrize("together", [1, 7, 1_000_000])
def test_check_zones_names_the_right_column_and_row_when_it_looks_at_columns_together(together, monkeypatch):
    """Columns of one type are looked at together, a million values at a time (here also one and
    seven at a time): the first value in a period, in the order of the columns, and the count of
    its own column."""
    monkeypatch.setattr(ranges, "_TOGETHER", together * 5)
    columns = [_zoned(f"c{k}", [SUMMER, SUMMER + k, None, SUMMER, SUMMER]) for k in range(20)]
    columns[3] = _zoned("c3", [SUMMER, WINTER[1], None, SUMMER, SUMMER])  # around the period, not in it: looked at
    columns[13] = _zoned("c13", [SUMMER, None, IN_WINTER, SUMMER, IN_WINTER + 5])
    columns[17] = _zoned("c17", [IN_WINTER, IN_WINTER, IN_WINTER, IN_WINTER, 5_646_000_000])  # and one in 2148
    columns.append(_zoned("ms", [IN_WINTER] * 5, unit="ms"))  # another type: looked at after those of the first
    with pytest.raises(OutsideRange) as stop:
        ranges.check_zones(pl.DataFrame(columns), ranges.ZONE_RESULT)
    assert str(stop.value).startswith("Column “c13”: ") and "2 values are in such a period, e.g. 2026-12-01 09:00:00 in UTC" in str(stop.value)
    assert stop.value.row == 2
    # the days of all the columns looked at together: the first one's are all days of the table, the next one's not
    within = _zoned("within", [WINTER[1], SUMMER + 365 * 86_400, None, WINTER[1], WINTER[1]])  # the end, 2027-07-01
    beyond = _zoned("beyond", [SUMMER, 5_646_000_000, None, SUMMER, SUMMER])  # from 2026-07-01 to 2148
    ranges.check_zones(pl.DataFrame([within, beyond]), ranges.ZONE_RESULT)  # neither has a value in a period


_ZONES_WIDE = """
import polars as pl
from tafl.api import ranges

summer, winter = 1_782_932_400_000_000, 1_796_115_600_000_000
zone = pl.Datetime("us", "America/Vancouver")
frame = pl.DataFrame({f"c{k}": pl.Series([summer + k] * 999 + [summer], dtype=pl.Int64) for k in range(4_000)})
frame = frame.with_columns(pl.all().cast(zone))
lists = pl.DataFrame({name: values.reshape((1_000, 1)).cast(pl.List(zone)) for name, values in frame.to_dict().items()})
ranges.check_zones(frame, ranges.ZONE_RESULT)
ranges.check_zones(lists, ranges.ZONE_RESULT)
years = pl.Series([[summer, summer + 365 * 86_400_000_000]] * 1_000).cast(pl.List(zone))  # 2026-07-01 and 2027-07-01
ranges.check_zones(pl.DataFrame({f"c{k}": years for k in range(4_000)}), ranges.ZONE_RESULT)  # on none of a period's days
last = pl.Series("c3999", [summer] * 999 + [winter], dtype=pl.Int64).cast(zone)
records = pl.DataFrame({"*": [1] * 1_000, "^a.*$": last.reshape((1_000, 1)).cast(pl.List(zone))}).to_struct("c3999")
for wide in (frame.with_columns(last), lists.with_columns(records)):  # the last column: lists of records of lists
    try:
        ranges.check_zones(wide, ranges.ZONE_RESULT)
    except ranges.OutsideRange as e:
        assert str(e).startswith("Column “c3999”: ") and " 1 value is in such a period" in str(e) and e.row == 999, e
    else:
        raise AssertionError("no stop")
"""


def test_check_zones_in_a_table_of_4000_columns():
    """Of date-times and of lists of them (also of values on both sides of a period). In a process
    of its own, so that a crash shows as a failed test."""
    import subprocess
    import sys

    done = subprocess.run([sys.executable, "-c", _ZONES_WIDE], capture_output=True, encoding="utf-8", errors="replace", timeout=300)
    assert done.returncode == 0, f"exit code {done.returncode:#x}: {done.stderr[-500:]}"


@pytest.mark.parametrize(
    ("zone", "advice", "shown"),
    [
        (VANCOUVER, ranges.ZONE_FILE, ranges.ZONE_FILE),
        ("America/Winnipeg", ranges.ZONE_FILE, ranges._ZONE_FILE_LOCAL),
        (VANCOUVER, ranges.ZONE_SOURCE, ranges.ZONE_SOURCE),
        ("America/Winnipeg", ranges.ZONE_SOURCE, ranges._ZONE_SOURCE_LOCAL),
        ("Cuba", ranges.ZONE_MERGE, ranges.ZONE_MERGE + ranges._FORMULAS_TOO),  # UTC only for another time zone's key
        ("Cuba", ranges.ZONE_RESULT, ranges.ZONE_RESULT),  # names no UTC
        ("America/Winnipeg", ranges.ZONE_STEP, ranges.ZONE_STEP),
    ],
)
def test_the_advice_for_a_zone_whose_formulas_have_older_rules_too(zone, advice, shown):
    """A formula's timezone() gives other local times there too: an advice that names UTC says so,
    and puts date-times without a time zone first."""
    with pytest.raises(OutsideRange) as stop:
        ranges.check_zones(pl.DataFrame([_zoned("Start", [IN_WINTER], zone)]), advice)
    assert str(stop.value).endswith(f". {shown}")
    assert ranges._ZONE_FILE_LOCAL.startswith("Save the column as date-times without a time zone, or in UTC, in the file (formulas")


def test_the_check_of_the_files_of_a_folder_names_the_file_of_the_value():
    """When that file has the column without a time zone, putting the files together made its
    values (here a date) local times of the zone of the other files: the advice is for all files."""
    from pathlib import Path

    a = pl.DataFrame({"Start": [dt.date(2026, 12, 1)]})  # midnight in Vancouver: 08:00 in UTC by Tafl's rules
    b = pl.DataFrame({"Start": _zoned("Start", [SUMMER, SUMMER])})
    c = pl.DataFrame({"Start": _zoned("Start", [IN_WINTER, SUMMER])})  # in the first row of the file
    period = "2026-11-01 09:00:00 to 2027-03-14 10:00:00"

    def message(frames: list[pl.DataFrame], together: list[int]) -> str:
        """``together``: the values of all files put together (as files.combine does), in seconds."""
        parts = [(Path("folder") / f"{name}.parquet", None, frame) for name, frame in zip("abc", frames, strict=True)]
        with pytest.raises(OutsideRange) as stop:
            ranges.check_frame(pl.DataFrame([_zoned("Start", together)]), parts=parts)
        return str(stop.value)

    from_file = _zone_stop(1, "2026-12-01 09:00:00", period, ranges.ZONE_FILE).replace(" in UTC (", " in UTC from c.parquet (")
    assert message([b, b, c], [SUMMER, SUMMER, SUMMER, SUMMER, IN_WINTER, SUMMER]) == from_file
    no_zone = _zone_stop(2, "2026-12-01 08:00:00", period, ranges._ZONE_FILES).replace(" in UTC (", " in UTC from a.parquet (")
    assert message([a, b, c], [IN_WINTER - 3600, SUMMER, SUMMER, IN_WINTER, SUMMER]) == no_zone
    assert ranges._ZONE_FILES.startswith("In that file the column has no time zone")
    with pytest.raises(OutsideRange) as stop:
        ranges.check_frame(c, parts=[(Path("c.parquet"), None, c)])  # one file: named by the step
    assert str(stop.value) == _zone_stop(1, "2026-12-01 09:00:00", period, ranges.ZONE_FILE)


def _lists(name: str, rows: list[list[int | None] | None]) -> pl.Series:
    """A column of lists of date-times of Vancouver (seconds since 1970)."""
    return pl.Series(name, [None if row is None else _zoned("v", row) for row in rows], dtype=pl.List(pl.Datetime("us", VANCOUVER)))


NESTED = {  # each with the values of two rows: [SUMMER] in the first, ``values`` in the second
    "list": lambda values: _lists("L", [[SUMMER], values]),
    "array": lambda values: _lists("L", [[SUMMER] * len(values), values]).cast(pl.Array(pl.Datetime("us", VANCOUVER), len(values))),
    "record": lambda values: pl.DataFrame({"x": [1, 2], "*": _lists("*", [[SUMMER], values])}).to_struct("L"),
    "list of records": lambda values: pl.Series("L", [pl.DataFrame({"*": _zoned("*", row)}).to_struct() for row in ([SUMMER], values)]),
    "record of a list of records": lambda values: pl.DataFrame(
        {"^a.*$": pl.Series([pl.DataFrame({"t": _zoned("t", row)}).to_struct() for row in ([SUMMER], values)])}
    ).to_struct("L"),
}


@pytest.mark.parametrize("width", [0, 60], ids=["narrow", "wide"])
@pytest.mark.parametrize("kind", NESTED)
def test_check_zones_looks_into_lists_arrays_and_records(kind, width):
    """At any depth, the fields of records by their place (named like a pattern here); the grid and
    the Excel export show such values with Polars' local times too. The message names the column,
    the error's row is the row of the list or record."""
    others = [pl.Series(f"n{k}", [k] * 2) for k in range(width)]
    with pytest.raises(OutsideRange) as stop:
        ranges.check_zones(pl.DataFrame([*others, NESTED[kind]([SUMMER, IN_WINTER, IN_WINTER + 60])]), ranges.ZONE_RESULT)
    period = "2026-11-01 09:00:00 to 2027-03-14 10:00:00"
    assert str(stop.value) == _zone_stop(2, "2026-12-01 09:00:00", period, ranges.ZONE_RESULT, name="L")
    assert stop.value.row == 1
    ranges.check_zones(pl.DataFrame([*others, NESTED[kind]([SUMMER, SUMMER + 60, WINTER[1]])]), ranges.ZONE_RESULT)
    assert ranges.check_frame(pl.DataFrame([NESTED[kind]([SUMMER, SUMMER + 60, WINTER[1]])])).width == 1


def test_check_zones_looks_further_only_at_the_lists_with_a_value_on_a_day_of_a_period(monkeypatch):
    """The lowest and the highest value of each kind come from one query, and for those that reach
    a day of a period, whether a value is on such a day from one more: a look at each of 4,000
    columns of lists took 6 s, also when their values were only on both sides of periods."""
    looked = []
    each = ranges._check_nested
    monkeypatch.setattr(ranges, "_check_nested", lambda df, name, *rest: (looked.append(name), each(df, name, *rest))[1])
    far = [NESTED[kind]([SUMMER, SUMMER + 60]).alias(f"far {kind}") for kind in NESTED]
    around = [NESTED[kind]([SUMMER, SUMMER + 365 * 86_400]).alias(f"around {kind}") for kind in NESTED]  # 2026-07-01, 2027-07-01
    near = NESTED["record of a list of records"]([SUMMER, WINTER[1]]).alias("near")  # the day a period ends, after its end
    second = ranges._zone_ends(VANCOUVER)[2]  # the start of the next period (2027-11-07 09:00 in UTC)
    start = NESTED["list"]([second - second % 86_400, SUMMER]).alias("start")  # 00:00 in UTC that day, before it
    ranges.check_zones(pl.DataFrame([*far, *around, near, start]), ranges.ZONE_RESULT)
    assert looked == ["near", "start"]


@pytest.mark.parametrize("name", ["*", "^a.*$", "^x$"])
def test_check_zones_looks_further_at_lists_named_like_a_pattern(name, monkeypatch):
    """The query of the days of the periods reads a column named like a pattern as itself, not as
    a pattern (beside a column "x" of summers, which "^x$" would find)."""
    looked = []
    each = ranges._check_nested
    monkeypatch.setattr(ranges, "_check_nested", lambda df, column, *rest: (looked.append(column), each(df, column, *rest))[1])
    summers = _lists("x", [[SUMMER], [SUMMER + 60]])
    second = ranges._zone_ends(VANCOUVER)[2]  # the start of the next period (2027-11-07 09:00 in UTC)
    ranges.check_zones(pl.DataFrame([summers, _lists(name, [[SUMMER], [second - second % 86_400]])]), ranges.ZONE_RESULT)
    assert looked == [name]
    with pytest.raises(OutsideRange) as stop:
        ranges.check_zones(pl.DataFrame([summers, _lists(name, [[SUMMER], [SUMMER, IN_WINTER]])]), ranges.ZONE_RESULT)
    period = "2026-11-01 09:00:00 to 2027-03-14 10:00:00"
    assert str(stop.value) == _zone_stop(1, "2026-12-01 09:00:00", period, ranges.ZONE_RESULT, name=name)
    assert stop.value.row == 1


def test_lists_of_another_time_zone_or_without_one_are_left_out():
    """Only the date-times of the zones with periods are looked at, also in a record beside them."""
    naive = pl.Series("N", [[dt.datetime(2026, 12, 1, 12)]])
    berlin = pl.Series("B", [_zoned("v", [IN_WINTER], "Europe/Berlin")])
    empty = pl.Series("E", [[]], dtype=pl.List(pl.Datetime("us", VANCOUVER)))

    def record(seconds: int) -> pl.Series:
        return pl.DataFrame({"b": berlin, "s": _lists("s", [[seconds]]), "n": [1]}).to_struct("R")

    ranges.check_zones(pl.DataFrame([naive, berlin, empty, record(SUMMER)]), ranges.ZONE_FILE)
    with pytest.raises(OutsideRange, match="^Column “R”: .* 1 value is in such a period, e.g. 2026-12-01 09:00:00 in UTC"):
        ranges.check_zones(pl.DataFrame([naive, berlin, empty, record(IN_WINTER)]), ranges.ZONE_FILE)


def test_check_frame_looks_at_lists_and_names_the_file_of_their_row():
    """An import of a file whose only date-times are in lists; a folder's file is named by the row
    of the list."""
    from pathlib import Path

    a = pl.DataFrame({"L": _lists("L", [[SUMMER], [SUMMER, None]])})
    b = pl.DataFrame({"L": _lists("L", [None, [SUMMER, IN_WINTER]])})
    together = pl.concat([a, b])
    period = "2026-11-01 09:00:00 to 2027-03-14 10:00:00"
    with pytest.raises(OutsideRange) as stop:
        ranges.check_frame(together, advice=ranges.ZONE_SOURCE)
    assert str(stop.value) == _zone_stop(1, "2026-12-01 09:00:00", period, ranges.ZONE_SOURCE, name="L")
    with pytest.raises(OutsideRange) as stop:
        ranges.check_frame(together, parts=[(Path("folder") / "a.parquet", None, a), (Path("folder") / "b.parquet", None, b)])
    message = _zone_stop(1, "2026-12-01 09:00:00", period, ranges.ZONE_FILE, name="L").replace(" in UTC (", " in UTC from b.parquet (")
    assert str(stop.value) == message


def test_check_frame_looks_at_the_periods_of_all_columns_at_once(monkeypatch):
    """With ``check_zones``, once: a look at each column took 1.4 s for 4,000 of them. The values
    looked at are those that come in (here a column cut to the year 9999)."""
    looked = {"together": 0, "alone": 0}
    together, alone = ranges.check_zones, ranges.check_zone_periods
    monkeypatch.setattr(ranges, "check_zones", lambda *a, **k: (looked.__setitem__("together", looked["together"] + 1), together(*a, **k))[1])
    monkeypatch.setattr(ranges, "check_zone_periods", lambda *a, **k: (looked.__setitem__("alone", looked["alone"] + 1), alone(*a, **k))[1])
    frame = pl.DataFrame([_zoned(name, [SUMMER, SUMMER]) for name in ("a", "*", "c")])
    assert ranges.check_frame(frame).equals(frame) and looked == {"together": 1, "alone": 0}
    beyond = pl.DataFrame([_zoned("far", [SUMMER, 253_402_300_800 + 86_400 * 3])])  # 10000-01-04: cut to the last moment
    assert ranges.check_frame(beyond, cuttable=True, cut=True, warn=lambda _: None)["far"].dt.year().to_list() == [2026, 9999]
    with pytest.raises(OutsideRange, match="^Column “c”: "):
        ranges.check_frame(frame.with_columns(_zoned("c", [SUMMER, IN_WINTER])))
    assert looked == {"together": 3, "alone": 0}


def test_check_zones_puts_many_small_chunks_together(monkeypatch):
    """After Filter rows each column has 16 chunks, and the look at them took 3.5 times as long;
    a long table of few chunks stays as it is (putting it together would cost more)."""
    parts = [pl.DataFrame([_zoned(name, [SUMMER + k] * 100) for name in ("a", "*")]) for k in range(16)]
    parts[9] = parts[9].with_columns(_zoned("*", [SUMMER] * 50 + [IN_WINTER] + [SUMMER] * 49))
    chunks, one = pl.concat(parts, rechunk=False), pl.concat(parts[:9], rechunk=True)
    long = pl.concat([pl.DataFrame([_zoned("a", [SUMMER] * 20_000)])] * 2, rechunk=False)
    put = []
    rechunk = pl.DataFrame.rechunk
    monkeypatch.setattr(pl.DataFrame, "rechunk", lambda self: (put.append(self.n_chunks()), rechunk(self))[1])
    with pytest.raises(OutsideRange) as stop:
        ranges.check_zones(chunks, ranges.ZONE_RESULT)
    assert str(stop.value).startswith("Column “*”: ") and stop.value.row == 950 and put == [16]
    ranges.check_zones(one, ranges.ZONE_RESULT)
    ranges.check_zones(long, ranges.ZONE_RESULT)
    assert put == [16] and long.n_chunks() == 2


def test_check_zones_puts_small_chunks_together_only_up_to_256_mib(monkeypatch):
    """A copy of more costs more memory than the time it saves (200 columns of a million values in
    200 chunks took 1.5 GB more): bigger columns stay as they are, and a value in a period stops as
    well (here a limit of 20,000 bytes, for 2 columns of 1,600 values: 25,600)."""
    assert ranges._CHUNK_BYTES == 256 * 2**20
    parts = [pl.DataFrame([_zoned(name, [SUMMER + k] * 100) for name in ("a", "*")]) for k in range(16)]
    parts[9] = parts[9].with_columns(_zoned("*", [SUMMER] * 50 + [IN_WINTER] + [SUMMER] * 49))
    chunks = pl.concat(parts, rechunk=False)
    put = []
    rechunk = pl.DataFrame.rechunk
    monkeypatch.setattr(pl.DataFrame, "rechunk", lambda self: (put.append(self.n_chunks()), rechunk(self))[1])
    monkeypatch.setattr(ranges, "_CHUNK_BYTES", 20_000)
    with pytest.raises(OutsideRange) as stop:
        ranges.check_zones(chunks, ranges.ZONE_RESULT)
    assert str(stop.value).startswith("Column “*”: ") and stop.value.row == 950 and put == []
    monkeypatch.setattr(ranges, "_CHUNK_BYTES", 25_600)
    with pytest.raises(OutsideRange):
        ranges.check_zones(chunks, ranges.ZONE_RESULT)
    assert put == [16]


@pytest.mark.parametrize("width", [0, 60], ids=["narrow", "wide"])
@pytest.mark.parametrize("kind", ["zoned", "zoned in a period", "list", "list in a period", "record", "record in a period"])
def test_check_zones_takes_a_column_named_with_empty_text(kind, width):
    """A frame made of a list of columns names a column "" column_0 (Polars): the check looked for
    the column "" there and crashed at every such column (ColumnNotFoundError), also when all of
    its values were right."""
    values = [SUMMER, IN_WINTER] if kind.endswith("in a period") else [SUMMER, SUMMER]
    column = {
        "zoned": lambda: _zoned("", values),
        "list": lambda: _lists("", [[SUMMER], values]),
        "record": lambda: pl.DataFrame({"t": _zoned("t", values)}).to_struct(""),
    }[kind.removesuffix(" in a period")]()
    frame = pl.DataFrame({**{f"n{k}": [k] * 2 for k in range(width)}, "": column, "n": [1, 2]})
    if values == [SUMMER, SUMMER]:
        ranges.check_zones(frame, ranges.ZONE_RESULT)
        return
    with pytest.raises(OutsideRange) as stop:
        ranges.check_zones(frame, ranges.ZONE_RESULT)
    period = "2026-11-01 09:00:00 to 2027-03-14 10:00:00"
    assert str(stop.value) == _zone_stop(1, "2026-12-01 09:00:00", period, ranges.ZONE_RESULT, name="")
    assert stop.value.row == 1
