import datetime as dt
import math
import random
import struct
import subprocess
import sys
import time
from decimal import Decimal

import polars as pl
import pytest
from polars.testing import assert_series_equal

from tafl.api import ActionError, dtypes, ranges


@pytest.mark.parametrize(
    ("excel", "strftime"),
    [
        ("dd.mm.yyyy", "%d.%m.%Y"),
        ("yyyy-mm-dd hh:mm:ss", "%Y-%m-%d %H:%M:%S"),
        ("dd.mm.yy hh:mm", "%d.%m.%y %H:%M"),
        ("d.m.yyyy", "%-d.%-m.%Y"),
        ("mmmm yyyy", "%B %Y"),
        ("hh:mm \"Uhr\"", "%H:%M Uhr"),
        ("hh:mm:ss.000", "%H:%M:%S%.3f"),
        ("%d/%m/%Y", "%d/%m/%Y"),
    ],
)
def test_to_strftime(excel, strftime):
    assert dtypes.to_strftime(excel) == strftime


@pytest.mark.parametrize(
    ("fmt", "letters"),
    [
        ("TT.MM.JJJJ", ["T", "J"]),  # another language's codes: TT.12.JJJJ
        ("JJJJ-MM-TT hh:mm", ["J", "T"]),  # TT isn't the T between a date and a time
        ("dd.mm.yyyy hh:mm Uhr", ["U", "r"]),  # the h of Uhr is the hour
        ('dd.mm.yyyy hh:mm "Uhr"', []),
        ("dd.mm.yyyy hh:mm \\U\\h\\r", []),
        ("yyyy-mm-ddThh:mm:ss", []),
        ("yyyymmddThhmmss", []),
        ("yyyy-mm-ddThh:mm:ssZ", ["Z"]),
        ("yyyy-mm-dd Thh:mm", ["T"]),
        ("h:mm AM/PM", []),
        ("h:mm am/pm", []),
        ("h:mm A/P", ["A", "P"]),
        ("dddd, d. mmmm yyyy", []),
        ("General", ["G", "e", "n", "r", "a", "l"]),
        ("%d.%m.%Y Uhr", []),  # strftime's codes: the rest is text
    ],
)
def test_letters_without_codes(fmt, letters):
    assert dtypes.letters_without_codes(fmt) == letters


@pytest.mark.parametrize(
    ("fmt", "dates", "problem"),
    [
        ("General", False, "writes no part of a date"),  # no code: not its letters
        ("General", True, "writes no part of a date"),
        ("0.00", True, "writes no part of a date"),
        ("00000", False, "writes no part of a date"),
        ('"day"', False, "writes no part of a date"),
        (".000", False, "writes no part of a date"),
        ("%%", False, "writes no part of a date"),
        ("TT.MM.JJJJ", False, "has letters that are no codes: T, J"),
        ("TT.MM.JJJJ", True, "has letters that are no codes: T, J"),
        ("hh:mm", True, "writes no part of a date"),  # 00:00 for each date
        ("hh:mm", False, None),
        ("dd.mm.yyyy", True, None),
        ("dd.mm.yyyy hh:mm", True, None),  # dates at midnight
        ("yyyy-mm-ddThh:mm:ss", False, None),
        ("dddd", True, None),
        ("hh:mm:ss.00", False, None),  # Polars can't write it: the callers say that
        ("%Y-%m-%d", True, None),
    ],
)
def test_format_problem(fmt, dates, problem):
    assert dtypes.format_problem(fmt, dates) == problem


@pytest.mark.parametrize(("fmt", "letters"), [("dd.mm.åååå", ["å"]), ("yyyy年mm月dd日", ["年", "月", "日"]), ("dd.mm.yyyy г.", ["г"])])
def test_letters_of_other_scripts_are_no_codes(fmt, letters):
    """They are written as they are: å is the year in Swedish, Norwegian and Danish Excel, so
    dd.mm.åååå would write 31.12.åååå. Text in quotes is the way out, as Excel's own formats write
    it (yyyy"年"m"月"d"日")."""
    assert dtypes.letters_without_codes(fmt) == letters
    assert dtypes.format_problem(fmt) == f"has letters that are no codes: {', '.join(letters)}"


def test_a_format_of_only_another_languages_codes_writes_no_part_of_a_date():
    assert dtypes.format_problem("ДД.ММ.ГГГГ") == "writes no part of a date"


@pytest.mark.parametrize("fmt", ["Thh:mm", "yyyy-mm-ddT", "ddTmm.yyyy"])
def test_a_t_outside_its_place_is_a_letter_without_a_code(fmt):
    """A T is ISO's separator only right between a date code and an hour code: before the first
    code, after the last one, or between a date code and another code it is a letter."""
    assert dtypes.letters_without_codes(fmt) == ["T"]


def test_a_fraction_of_a_second_alone_writes_no_part_of_a_date():
    """Also in strftime's codes."""
    assert dtypes.format_problem("%f") == "writes no part of a date"


def test_infer_types_german_values():
    df = pl.DataFrame(
        {
            "id": ["1", "2", "3"],
            "zip": ["01067", "10115", "80331"],
            "amount": ["1.234,50", "12,5", "-3"],
            "date": ["31.12.2025", "1.2.2025", None],
            "stamp": ["31.12.2025 23:59", "01.01.2026 00:00", ""],
            "flag": ["true", "FALSE", "true"],
            "text": ["a", "1", "b"],
        }
    )
    out = dtypes.infer_types(df, decimal=",")
    assert out.schema == {
        "id": pl.Int64,
        "zip": pl.String,  # leading zero: stays text
        "amount": pl.Float64,
        "date": pl.Date,
        "stamp": pl.Datetime("us"),
        "flag": pl.Boolean,
        "text": pl.String,
    }
    assert out["amount"].to_list() == [1234.5, 12.5, -3.0]
    assert out["date"].to_list() == [dt.date(2025, 12, 31), dt.date(2025, 2, 1), None]
    assert out["stamp"][2] is None


def test_infer_types_point_decimal_and_iso_dates():
    df = pl.DataFrame({"n": ["1,234.5", "2.25"], "d": ["2025-01-31", "2025-02-01"]})
    out = dtypes.infer_types(df, decimal=".")
    assert out["n"].to_list() == [1234.5, 2.25]
    assert out.schema["d"] == pl.Date


def test_detected_date_times_keep_digits_below_a_microsecond():
    """A text with nanoseconds became a date-time of microseconds without a word: 08:30:00.000000001
    was 08:30:00. Now the column gets nanoseconds when its date-times fit their years (1677 to
    2262); else it keeps microseconds, with a warning. Texts without such digits stay as before."""
    second = 1_735_720_200  # 2025-01-01 08:30:00

    def detect(*texts):
        warnings = []
        out = dtypes.infer_series(pl.Series("When", list(texts)), ".", warnings.append)
        return out, warnings

    out, warnings = detect("2025-01-01 08:30:00.000000001", "2025-01-01 08:30:00.1234567", None, "2025-01-01 08:30:00")
    assert out.dtype == pl.Datetime("ns") and not warnings
    assert out.cast(pl.Int64).to_list() == [second * 10**9 + 1, second * 10**9 + 123_456_700, None, second * 10**9]
    assert detect("2025-01-01T08:30:00.000000001")[0].cast(pl.Int64).to_list() == [second * 10**9 + 1]
    for texts in (("2025-01-01 08:30:00.5", "2025-01-01 08:30:00.500000000"), ("2025-01-01 08:30:00.123456",)):
        assert detect(*texts)[0].dtype == pl.Datetime("us")  # nothing below a microsecond: as before
    out, warnings = detect("2025-01-01 08:30:00.000000001", "3000-01-01 08:30:00")  # 3000 is beyond nanoseconds
    assert out.dtype == pl.Datetime("us") and out.dt.year().to_list() == [2025, 3000]
    assert warnings == [
        "When: the digits below a microsecond were cut, e.g. in '2025-01-01 08:30:00.000000001': nanoseconds fit only "
        "from 1677 to 2262, and the column has date-times beyond"
    ]
    out, warnings = detect("2025-01-01 08:30:00.000000001999", "2025-01-01 08:30:00.000000002")
    assert out.cast(pl.Int64).to_list() == [second * 10**9 + 1, second * 10**9 + 2]
    assert warnings == ["When: the digits below a nanosecond were cut, e.g. in '2025-01-01 08:30:00.000000001999'"]
    # nanoseconds are taken in from 1677-09-22 to 2262-04-10: on the day before or after, microseconds
    assert detect("2262-04-10 23:59:59.999999999", "1677-09-22 00:00:00.000000001")[0].dtype == pl.Datetime("ns")
    for edge in ("2262-04-11 00:00:00", "1677-09-21 23:59:59"):
        out, warnings = detect("2025-01-01 08:30:00.000000001", edge)
        assert out.dtype == pl.Datetime("us") and warnings[0].startswith("When: the digits below a microsecond were cut")


_WIDE_NANOSECONDS = """
import polars as pl
from tafl.api import dtypes

df = pl.DataFrame({f"c{i}": ["2025-01-01 08:30:00.000000001"] for i in range(4_001)})
out = dtypes.infer_types(df, ".")
assert set(out.schema.values()) == {pl.Datetime("ns")}, set(out.schema.values())
"""


def test_detected_nanoseconds_in_a_wide_table():
    """4,001 columns of date-times with nanoseconds: each is looked at on its own, and a deep Polars
    expression would end the process (in a process of its own, so that such an end shows as a failed
    test)."""
    done = subprocess.run([sys.executable, "-c", _WIDE_NANOSECONDS], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, f"exit code {done.returncode:#x}: {done.stderr[-800:]}"


def test_two_digit_year_is_not_read_as_year_25():
    out = dtypes.infer_types(pl.DataFrame({"d": ["01.02.25", "31.12.24"]}))
    assert out["d"].to_list() == [dt.date(2025, 2, 1), dt.date(2024, 12, 31)]


def test_parse_numbers_handles_currency_spaces_and_trailing_minus():
    s = pl.Series(["1.234,56 €", "12,5-", " 7 ", "abc", None])
    assert dtypes.parse_numbers(s, ",").to_list() == [1234.56, -12.5, 7.0, None, None]


def test_a_sign_before_the_currency_sign_and_no_digit_before_the_separator(act):
    """-$3.00 and -€3,00 were no numbers for Change type and for typed values (Filter rows, Fill,
    Replace), while the CSV import read them: the sign could only come after the currency sign. One
    rule now, also for ,5 (0.5), which they read already. What they read gives the same."""
    texts = ["-$3.00", "+$3.00", "-€3,00", "- € 3,00", ",5", "-,5", ".5", "$-3.00", "-3,00 €", "1.234,50 €", "123,45-", "1.000", "--$3", "-$"]
    numbers = [-3.0, 3.0, -3.0, -3.0, 0.5, -0.5, 0.5, -3.0, -3.0, 1234.5, -123.45, 1000.0, None, None]
    for text, number in zip(texts, numbers, strict=True):
        decimal = dtypes.decimal_separator(text)
        assert dtypes.parse_numbers(pl.Series([text]), decimal)[0] == number, text
        assert dtypes.parse_decimal(text, decimal) == (None if number is None else Decimal(str(number))), text
    assert dtypes.parse_integers(pl.Series(["-$3.00", "-€3,00", ",5", "$-3.00"]), ",").to_list() == [-3, -3, 1, -3]
    df = pl.DataFrame({"t": ["-$3.00", "-€3,00", ",5", "2,5"]})
    change = {"columns": [{"column": "t", "type": "number", "format": ""}], "decimal": ","}
    assert act("columns.change_type", df.slice(1), change)["t"].to_list() == [-3.0, 0.5, 2.5]
    assert act("columns.change_type", df.head(1), change | {"decimal": "."})["t"].to_list() == [-3.0]
    values = pl.DataFrame({"x": [-3.0, 0.5, None]})
    for typed in ("-$3.00", "-€3,00"):
        assert act("rows.filter", values, {"conditions": [{"column": "x", "operator": "=", "value": typed}]})["x"].to_list() == [-3.0]
        assert act("rows.fill", values, {"columns": ["x"], "method": "value", "value": typed})["x"].to_list() == [-3.0, 0.5, -3.0]
        replaced = act("text.replace", values, {"columns": ["x"], "match": "whole", "replacements": [{"find": typed, "replace": "7"}]})
        assert replaced["x"].to_list() == [7.0, 0.5, None]


@pytest.mark.parametrize(
    ("fmt", "decimal", "expected"),
    [
        ("0.00", ",", ["1234,57", "-0,50", "2,68"]),
        ("#,##0.00", ",", ["1.234,57", "-0,50", "2,68"]),
        ("#,##0.00", ".", ["1,234.57", "-0.50", "2.68"]),
        ("0", ",", ["1235", "-1", "3"]),
        ("", ",", ["1234,567", "-0,5", "2,675"]),
    ],
)
def test_format_numbers(fmt, decimal, expected):
    s = pl.Series([1234.567, -0.5, 2.675])  # 2.675 rounds half up like Excel
    assert dtypes.format_numbers(s, fmt, decimal).to_list() == expected


def test_format_numbers_zero_padding():
    assert dtypes.format_numbers(pl.Series([1067, 80331]), "00000").to_list() == ["01067", "80331"]


def test_excel_serial_numbers():
    out = dtypes.excel_serial_to_datetime(pl.Series([45658.0, 45658.5]))
    assert out.to_list() == [dt.datetime(2025, 1, 1), dt.datetime(2025, 1, 1, 12)]


def test_the_common_type_of_columns():
    """The rule of Unpivot and Append for columns of different types (see their tests)."""
    whole, decimal = pl.Series("a", [1, None]), pl.Series("b", [1.5])
    assert dtypes.common_type([whole, decimal]) == dtypes.CommonType(pl.Float64, (True, True))
    empty = pl.Series("^a.*$", [None, None], dtype=pl.String)  # nothing in it: it doesn't count
    assert dtypes.common_type([whole, empty]) == dtypes.CommonType(pl.Int64, (True, False))
    assert dtypes.common_type([decimal, pl.Series("*", [2**53 + 1])]) == dtypes.CommonType(pl.String, (True, True), lost=1)
    assert dtypes.common_type([whole, pl.Series("d", [[1]])]).dtype is None  # a list beside a number has no text
    no_rows = [whole.clear(), pl.Series("e", [], dtype=pl.Date), pl.Series("f", [], dtype=pl.Null)]
    assert dtypes.common_type(no_rows) == dtypes.CommonType(pl.String, (True, True, False))  # the types decide
    assert dtypes.common_type([pl.Series("g", [None])]) == dtypes.CommonType(pl.Null, (False,))
    two, seven = dtypes.to_common_type(pl.lit(2.0), pl.Float64, pl.String), dtypes.to_common_type(pl.lit(7), pl.Int64, pl.Float64)
    assert pl.select(two.alias("a"), seven.alias("b")).row(0) == ("2", 7.0)
    assert dtypes.type_word(pl.Decimal(38, 2)) == "exact decimal" and dtypes.type_word(pl.Datetime("us", "UTC")) == "date-time (UTC)"


def test_parse_booleans():
    s = pl.Series(["Ja", "nein", "X", "0", "maybe", None])
    assert dtypes.parse_booleans(s).to_list() == [True, False, True, False, None, None]


def test_normalize_types():
    assert dtypes.normalize(pl.Series([1, 2], dtype=pl.Int32)).dtype == pl.Int64
    assert dtypes.normalize(pl.Series([None, None])).dtype == pl.String
    assert dtypes.normalize(pl.Series(["1.50"]).cast(pl.Decimal(10, 2))).dtype == pl.Float64


def test_normalize_can_keep_every_digit_of_decimals():
    ids = pl.Series([Decimal("12345678901234567890123"), Decimal("12345678901234567890124")], dtype=pl.Decimal(30, 0))
    amounts = pl.Series([Decimal("12345678901234.5678"), Decimal("1.1000"), None], dtype=pl.Decimal(18, 4))
    counts = pl.Series([Decimal("9223372036854775807"), None], dtype=pl.Decimal(20, 0))
    assert dtypes.normalize(ids, exact=True).equals(ids)  # a decimal number would make both IDs equal
    assert dtypes.normalize(amounts, exact=True).equals(amounts)
    assert dtypes.normalize(counts, exact=True).dtype == pl.Int64
    assert dtypes.normalize(counts, exact=True).to_list() == [2**63 - 1, None]
    assert dtypes.normalize(pl.Series([1, 2], dtype=pl.UInt8), exact=True).dtype == pl.Int64
    assert dtypes.normalize(ids).equals(ids, check_dtypes=True)  # formulas too: whole numbers keep their digits
    assert dtypes.normalize(amounts).dtype == pl.Float64  # formulas: the others as before


@pytest.mark.parametrize("exact", [True, False])
def test_normalize_keeps_every_digit_of_whole_numbers_of_128_bits(exact):
    """In a Parquet file from Polars: beyond Int64 the import stopped with "conversion from `i128`
    to `i64` failed". They follow the rules of decimals: exact decimals, or text beyond 38 digits."""
    nines = 10**38 - 1  # the most an exact decimal holds
    for values, dtype in [([2**64, -5, None], pl.Int128), ([2**64, 5, None], pl.UInt128), ([nines, -nines], pl.Int128)]:
        out = dtypes.normalize(pl.Series("Id", values, dtype=dtype), exact=exact)
        assert out.dtype == pl.Decimal(38, 0) and out.to_list() == [None if v is None else Decimal(v) for v in values]
    for values, dtype in [([2**127 - 1, -(2**127), None], pl.Int128), ([2**128 - 1, 5], pl.UInt128), ([10**38, 5], pl.Int128)]:
        out = dtypes.normalize(pl.Series("Id", values, dtype=dtype), exact=exact)
        assert out.to_list() == [None if v is None else str(v) for v in values]
    assert dtypes.normalize(pl.Series([2**63 - 1, None], dtype=pl.UInt128), exact=exact).dtype == pl.Int64  # as before


def test_decimals_that_lose_digits_as_decimal_numbers():
    s = pl.Series(
        [Decimal("12345678901234.5678"), Decimal("1.1000"), Decimal("2.6750"), Decimal("-0.0001"), None],
        dtype=pl.Decimal(18, 4),
    )
    assert dtypes.float_loses_digits(s).to_list() == [True, False, False, False, False]
    big = pl.Series([Decimal("9" * 38), Decimal("10" + "0" * 20)], dtype=pl.Decimal(38, 0))
    assert dtypes.float_loses_digits(big).to_list() == [True, False]


def test_format_numbers_without_a_format_writes_tiny_numbers_with_all_their_digits():
    """10 decimal places wrote 1e-12 and 4e-11 as 0, 6e-11 as 0,0000000001 and 1.23456789012e-05
    as 0,0000123457: values changed without a message. A number below 0.0001 whose digits need
    more places is written with all of them, without an exponent, as text_expr writes it. As in the
    grid, a digit that only comes from computing in binary is none (2.9999999999999997e-05 stays
    0,00003); the other numbers are written as before."""
    tiny = pl.Series([1e-12, -1e-12, 4e-11, 6e-11, 1.5e-10, 1.23456789012e-05])
    assert dtypes.format_numbers(tiny, "", ".").to_list() == pl.select(dtypes.text_expr(pl.lit(tiny), pl.Float64)).to_series().to_list()
    assert dtypes.format_numbers(tiny, "", ",").to_list() == [
        "0,000000000001", "-0,000000000001", "0,00000000004", "0,00000000006", "0,00000000015", "0,0000123456789012"
    ]  # fmt: skip
    others = pl.Series([1e-10, 0.1 * 0.0003, 0.00001, 0.00012345678901, -0.0, 2 / 3, 0.1 + 0.2, 1234.5, 1e20, math.nan, math.inf, None])
    assert dtypes.format_numbers(others, "", ",").to_list() == [
        "0,0000000001", "0,00003", "0,00001", "0,0001234568", "0", "0,6666666667", "0,3", "1234,5", "100000000000000000000", "nan",
        "inf", None,
    ]  # fmt: skip
    single = pl.Series([1e-12, 4e-11, 3e-05], dtype=pl.Float32)  # their own digits, not those of 9.999999960041972e-13
    assert dtypes.format_numbers(single, "", ",").to_list() == ["0,000000000001", "0,00000000004", "0,00003"]


def test_format_numbers_without_a_format_of_numbers_just_below_0_0001():
    """Their shortest form, or their 15 digits, is 0.0001, with no exponent: the step stopped with
    "invalid literal for int()" (0.0003 / 3 is 9.999999999999999e-05; the 32-bit 0.0001 is
    9.999999747378752e-05). They are written 0,0001, as in 0.6.4."""
    doubles = pl.Series([0.0003 / 3, -(0.0003 / 3), 0.0001 - 1e-20, 0.0001])
    assert dtypes.format_numbers(doubles, "", ",").to_list() == ["0,0001", "-0,0001", "0,0001", "0,0001"]
    singles = pl.Series([0.0001, -0.0001], dtype=pl.Float32)
    assert dtypes.format_numbers(singles, "", ",").to_list() == ["0,0001", "-0,0001"]


@pytest.mark.parametrize("name", ["v", "^a.*$"])
def test_format_numbers_without_a_format_writes_32_bit_numbers_with_their_own_digits(name):
    """A 32-bit number (from a Parquet file) went to Python with the digits of its 64-bit number:
    0.1 was written 0,1000000015, 3.14159 3,1415901184 and 123456.7 123456,703125. Now each has its
    own shortest digits, as text_expr (Pivot, Split column) writes them. A format still rounds."""
    values = [0.1, 3.14159, 123456.7, 1e-12, 0.0001, 1e20, -0.0, float("nan"), float("inf"), None]
    single = pl.Series(name, values, dtype=pl.Float32)
    assert dtypes.format_numbers(single, "", ",").to_list() == [
        "0,1", "3,14159", "123456,7", "0,000000000001", "0,0001", "100000000000000000000", "0", "nan", "inf", None
    ]  # fmt: skip
    assert dtypes.format_numbers(single, "", ".").to_list()[:3] == ["0.1", "3.14159", "123456.7"]
    assert dtypes.format_numbers(single, "0.00", ",").to_list()[:3] == ["0,10", "3,14", "123456,70"]


def test_decimals_to_text_keep_their_digits():
    values = [Decimal("0.123456789012345678"), Decimal("-1.100000000000000000"), Decimal("0")]
    s = pl.Series(values, dtype=pl.Decimal(38, 18))
    assert dtypes.format_numbers(s).to_list() == ["0,123456789012345678", "-1,1", "0"]
    ids = pl.Series([Decimal("12345678901234567890123"), Decimal("100")], dtype=pl.Decimal(30, 0))
    assert dtypes.format_numbers(ids, "", ".").to_list() == ["12345678901234567890123", "100"]
    assert dtypes.format_numbers(ids, "#,##0", ".").to_list() == ["12,345,678,901,234,567,890,123", "100"]


@pytest.mark.parametrize(
    ("fmt", "expected"),
    [
        (
            "#,##0.00",
            ["99,999,999,999,999,999,999,999,999,999.00", "-12,345,678,901,234,567,890,123,456,789,012,345,678.00"],
        ),
        ("0;(0)", ["99999999999999999999999999999", "(12345678901234567890123456789012345678)"]),
        ("0%", ["9999999999999999999999999999900%", "-1234567890123456789012345678901234567800%"]),
        ("#,##0,", ["100,000,000,000,000,000,000,000,000", "-12,345,678,901,234,567,890,123,456,789,012,346"]),
    ],
)
def test_format_numbers_keeps_all_38_digits_of_decimals(fmt, expected):
    ids = pl.Series([Decimal("9" * 29), Decimal("-12345678901234567890123456789012345678")], dtype=pl.Decimal(38, 0))
    assert dtypes.format_numbers(ids, fmt, ".").to_list() == expected


def test_format_numbers_keeps_all_decimal_places_of_long_decimals():
    s = pl.Series([Decimal("1234567890123456789012345678.0123456789"), Decimal("-0.5")], dtype=pl.Decimal(38, 10))
    assert dtypes.format_numbers(s, "0.0000", ",").to_list() == ["1234567890123456789012345678,0123", "-0,5000"]
    assert dtypes.format_numbers(s, "0.00000000;-0.00000000", ".").to_list() == [
        "1234567890123456789012345678.01234568",
        "-0.50000000",
    ]


@pytest.mark.parametrize(
    ("text", "decimal", "expected"),
    [
        ("12345678901234,5678", ",", Decimal("12345678901234.5678")),
        ("1.234.567.890.123.456.789.012", ",", Decimal("1234567890123456789012")),
        (" 1,10 € ", ",", Decimal("1.10")),
        ("12,5-", ",", Decimal("-12.5")),
        ("1e5", ".", Decimal("100000")),
        ("x", ",", None),
        ("inf", ".", None),
        ("", ",", None),
    ],
)
def test_parse_decimal_is_exact(text, decimal, expected):
    parsed = dtypes.parse_decimal(text, decimal)
    assert parsed == expected and str(parsed) == str(expected)


def test_whole_numbers_and_midnight_dates():
    df = pl.DataFrame(
        {
            "a": [1.0, 2.0, None],
            "b": [1.0, 2.5, None],
            "c": [dt.datetime(2025, 1, 1), dt.datetime(2025, 1, 2), None],
            "d": [dt.datetime(2025, 1, 1, 8), dt.datetime(2025, 1, 2), None],
        }
    )
    out = dtypes.midnight_to_date(dtypes.whole_numbers_to_int(df))
    assert out.schema == {"a": pl.Int64, "b": pl.Float64, "c": pl.Date, "d": pl.Datetime("us")}


def test_long_whole_numbers_keep_all_digits():
    df = pl.DataFrame(
        {
            "ID": ["98765432109876543210", "98765432109876543211"],
            "Code": ["1234567890123456789", "1111111111111111111"],
            "Big": ["9223372036854775807", "-9223372036854775808"],
            "Over": ["9223372036854775808", "1"],
            "Amount": ["1234567890123456789,5", "1"],
            "Short": ["1234567890123,5", "1"],
        }
    )
    warnings = []
    out = dtypes.infer_types(df, ",", warnings.append)
    assert out.schema == {
        "ID": pl.String,  # a decimal number would make both IDs 98765432109876540000
        "Code": pl.Int64,
        "Big": pl.Int64,
        "Over": pl.String,  # one more than Int64 holds
        "Amount": pl.String,
        "Short": pl.Float64,
    }
    assert out["Code"].to_list() == [1234567890123456789, 1111111111111111111]
    assert out["Big"].to_list() == [2**63 - 1, -(2**63)]
    assert warnings == [
        "ID stays text: its numbers are too long to be kept exactly, e.g. '98765432109876543210'",
        "Over stays text: its numbers are too long to be kept exactly, e.g. '9223372036854775808'",
        "Amount stays text: its numbers are too long to be kept exactly, e.g. '1234567890123456789,5'",
    ]
    assert dtypes.infer_types(df).schema == out.schema  # without anyone to warn


def test_parse_integers_is_exact_and_rounds_like_excel():
    s = pl.Series(
        ["1234567890123456789", "-9223372036854775808", "9223372036854775808", "1.234,5", "2,5", "-2,5", "0,49",
         "12,5-", " 1 000 € ", ",5", "1e5", "7\r", "x", "", None]  # fmt: skip
    )
    assert dtypes.parse_integers(s, ",").to_list() == [
        1234567890123456789, -(2**63), None, 1235, 3, -3, 0, -13, 1000, 1, 100000, 7, None, None, None
    ]  # fmt: skip
    assert dtypes.parse_integers(pl.Series(["1,234,567,890,123,456,789", "2.5"]), ".").to_list() == [1234567890123456789, 3]


def test_float_loses_digits():
    text = pl.Series(["1234567890123456789", "9007199254740993", "9007199254740992", "123456789012345,678", "x", None])
    assert dtypes.float_loses_digits(text, ",").to_list() == [True, True, False, True, False, False]
    numbers = pl.Series([2**53, 2**53 + 1, -5, None])
    assert dtypes.float_loses_digits(numbers).to_list() == [False, True, False, False]
    assert not dtypes.float_loses_digits(pl.Series([1.5])).any()
    # Rounded beyond the type: 2^127 - 1 counted as kept, and a UInt128 column stopped with
    # "conversion from `u128` to `i128` failed"
    wide = pl.Series([2**127 - 1, 2**127 - 2**74, -(2**127), None], dtype=pl.Int128)
    assert dtypes.float_loses_digits(wide).to_list() == [True, False, False, False]
    top = pl.Series([2**128 - 1, 2**127, 2**64 - 1, None], dtype=pl.UInt128)
    assert dtypes.float_loses_digits(top).to_list() == [True, False, True, False]


def test_float_loses_digits_of_numbers_with_an_exponent():
    """A text of up to 15 characters wasn't looked at: an exponent can move its digits beyond 2^53,
    below the smallest decimal numbers or beyond the largest. Whole numbers count as in
    test_float_loses_digits (10^22 is a decimal number, 10^23 isn't)."""
    texts = ["1e23", "1e22", "1,5e3", "9007199254740993e0", "1,234567890123e-315", "1e-310", "1e-400", "1e400", "0e-400", "0e400"]
    lost = [True, False, False, True, True, False, True, True, False, False]
    assert dtypes.float_loses_digits(pl.Series(texts), ",").to_list() == lost
    texts = ["0,0045035996273704970e19", "45035996273704970000e-3", "1,2345678901234567e-5", "1,2345678901234567e5"]
    assert dtypes.float_loses_digits(pl.Series(texts), ",").to_list() == [True, True, True, False]
    # zeros before the first digit: 0,000000001e25 is 10^16, a decimal number (10^25 isn't)
    assert dtypes.float_loses_digits(pl.Series(["0,000000001e25", "0,000000001e34"]), ",").to_list() == [False, True]
    words = pl.Series(["Peter", "e", "1e", "E5", "Donaudampfschiffahrtsgesellschaft", None])  # no numbers: nothing lost
    assert not dtypes.float_loses_digits(words, ",").any()


def test_float_loses_digits_counts_all_significant_digits():
    """Of a text, only the whole part counted: 12345678901234,5678 and …5677 both became
    12345678901234.568 with no value counted. A value with decimal places loses digits when its
    decimal number reads back with other digits; 16 and 17 digits that read back as they are stay.
    Of an exact decimal with many decimal places, the decimal number made exact again counted, with
    digits that it never showed: 1.1 became 1.100000000000000128 there, a value that lost digits."""
    text = [
        "12345678901234,5678", "0,12345678901234567", "0,1234567890123456", "1152921504606846976,5", "1152921504606846976",
        "1.000.000.000.000,25", "1,0000000000000001e16", "1,5e3", "1234567890123456789012345678901234567890abc", None,
    ]  # fmt: skip
    assert dtypes.float_loses_digits(pl.Series(text), ",").to_list() == [True, True, False, True, False, False, True, False, False, False]
    assert dtypes.float_loses_digits(pl.Series(["12,345,678,901,234.5678", "0.1234567890123456"]), ".").to_list() == [True, False]
    rates = ["1.1", "0.123456789012345678", "0.3", "1152921504606846976", "-0.000000000000000001", "123.456789012345678", None]
    exact = pl.Series([None if v is None else Decimal(v) for v in rates], dtype=pl.Decimal(38, 18))
    assert dtypes.float_loses_digits(exact).to_list() == [False, True, False, False, False, True, False]
    amounts = ["12345678901234.5678", "1152921504606846976.0000", "9007199254740993.0000", "-123456789012.3450", "-9999999999999.9999"]
    exact = pl.Series([Decimal(v) for v in amounts], dtype=pl.Decimal(38, 4))
    assert dtypes.float_loses_digits(exact).to_list() == [True, False, True, False, True]
    sixteen = pl.Series([Decimal("9999999999999.999"), Decimal("1.5")] * 300, dtype=pl.Decimal(38, 3))  # 9999999999999.998
    assert sixteen.len() > dtypes._PYTHON_DECIMALS and dtypes.float_loses_digits(sixteen).to_list() == [True, False] * 300


def test_float_loses_digits_of_exact_decimals_takes_the_quick_ways_first(monkeypatch):
    """A column of up to 500 exact decimals was looked at value by value, also when its smallest and
    largest values tell that all keep their digits (amounts in a decimal(18, 4)), and amounts in a
    decimal(38, 18) were compared digit by digit: 4,000 such columns of 500 rows took twice as long.
    The decimal places that the values use tell that too."""
    amounts = [Decimal(f"{k * 7919 % 100000}.{k * 37 % 10000:04d}") for k in range(300)]
    long = pl.Series([*amounts, Decimal("1234567890123.4567")], dtype=pl.Decimal(38, 18))
    assert dtypes.float_loses_digits(long).to_list() == [False] * 300 + [True]  # 17 digits: still looked at
    sixteen = pl.Series([*amounts, Decimal("574120618637.9953")], dtype=pl.Decimal(38, 18))  # 574120618637.9952
    assert dtypes.float_loses_digits(sixteen).to_list() == [False] * 300 + [True]

    def looked_at(*_):
        raise AssertionError("looked at value by value")

    monkeypatch.setattr(dtypes, "_decimal_lost", looked_at)
    monkeypatch.setattr(dtypes, "_decimal_digits_lost", looked_at)
    for dtype in (pl.Decimal(18, 4), pl.Decimal(38, 18), pl.Decimal(20, 10)):
        assert not dtypes.float_loses_digits(pl.Series(amounts, dtype=dtype)).any()


def _changes_as_float(number: Decimal) -> bool:
    """What ``float_loses_digits`` says, worked out with Python for one number: a whole number
    changes when its nearest decimal number is another number, one with decimal places when that
    reads back as another number."""
    nearest = float(number)
    if number == number.to_integral_value():
        return Decimal(nearest) != number
    return Decimal(repr(nearest)) != number


@pytest.mark.parametrize("scale", [0, 2, 4, 10, 18, 25])
def test_float_loses_digits_as_python_says_for_random_numbers(scale):
    """1 to 20 significant digits, at every place the scale allows: the quick ways of the check (up
    to 15 digits kept, from 18 on lost, only 16 and 17 looked at closely) give Python's answer."""
    rng = random.Random(scale)
    numbers = []
    while len(numbers) < 1500:
        digits = rng.randint(1, 20)
        number = Decimal(rng.randint(10 ** (digits - 1), 10**digits - 1)).scaleb(-rng.randint(0, scale))
        if number.adjusted() < 38 - scale:
            numbers.append(-number if rng.random() < 0.3 else number)
    expected = [_changes_as_float(number) for number in numbers]
    exact = pl.Series(numbers, dtype=pl.Decimal(38, scale))
    assert dtypes.float_loses_digits(exact).to_list() == expected
    few = [value for start in range(0, exact.len(), 50) for value in dtypes.float_loses_digits(exact.slice(start, 50)).to_list()]
    assert few == expected  # a column of a few values: Python looks at them
    texts = pl.Series([format(number, "f").replace(".", ",") for number in numbers])
    assert dtypes.float_loses_digits(texts, ",").to_list() == expected
    small = [number for number in numbers if abs(number) < Decimal(10) ** (15 - scale)] * 50  # all below 10^15 units
    assert len(small) > dtypes._PYTHON_DECIMALS and not dtypes.float_loses_digits(pl.Series(small, dtype=pl.Decimal(38, scale))).any()


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("1.000", 1000), ("1.234.567", 1234567), ("-1.000", -1000), (" 1.000 ", 1000), ("1.5", 1.5), ("1.0000", 1.0),
        ("12.34", 12.34), ("0.500", 0.5), ("1,5", 1.5), ("1,000", 1.0), ("1.234,5", 1234.5), ("1,234.5", 1234.5),
        ("1,234,567.5", 1234567.5), ("7", 7),
        # decided without currency signs, spaces and a minus at the end, as the number is read
        ("-€1.000", -1000), ("-$1.000", -1000), ("€1.000", 1000), ("1.000 €", 1000), ("1.000-", -1000), ("-1.000 €", -1000),
        ("€ 1.234,5", 1234.5), ("$1,234.5", 1234.5), ("1.5 €", 1.5),
    ],
)  # fmt: skip
def test_the_decimal_separator_of_a_typed_number(text, number):
    """One rule for numbers typed into a setting (Filter rows, Fill empty values, Replace)."""
    assert dtypes.parse_numbers(pl.Series([text]), dtypes.decimal_separator(text))[0] == number
    assert dtypes.parse_decimal(text, dtypes.decimal_separator(text)) == Decimal(str(number))


TYPED = [
    "1.000", "1.234.567", "-1.000", " 1.000 ", "1.5", "1.0000", "0.500", "1,5", "1,000", "1.234,5", "1,234.5", "7", "-€1.000",
    "1.000 €", "1.000-", "€ 1.234,5", "$1,234.5", "1e3", "-1,5e2", "1e400", "1e-400", "9223372036854775807", "9223372036854775808",
    "18446744073709551615", "12345678901234567890123,45", "0,1", ",5", "", " ", "x", "1x", "nan", "inf", "1_000", "١٢٣",
    "\x1c1.000", "1 000", "3--", "1.2.3",
]  # fmt: skip


@pytest.mark.parametrize("strip", [True, False])
def test_typed_numbers_are_read_all_at_once_as_one_at_a_time(strip):
    """parse_typed_numbers reads what decimal_separator, parse_numbers, parse_integers and parse_decimal
    read of each text, in one query: the separator from the text as it is, the number without the spaces
    around it (Python's strip, which takes control characters at the ends too)."""
    texts = [text.strip() for text in TYPED] if strip else TYPED
    read = dtypes.parse_typed_numbers(texts)
    assert read.columns == ["number", "integer", "plain"] and read.height == len(texts)
    for text, number, integer, plain in zip(texts, read["number"], read["integer"], read["plain"], strict=True):
        decimal = dtypes.decimal_separator(text)
        one = pl.Series([text.strip()])
        expected = dtypes.parse_numbers(one, decimal)[0]
        assert number == expected or (number != number and expected != expected), text  # NaN as NaN
        assert integer == dtypes.parse_integers(one, decimal)[0], text
        assert str(dtypes.exact_decimal(plain)) == str(dtypes.parse_decimal(text.strip(), decimal)), text  # also 1.50 as 1.50
    assert dtypes.parse_typed_numbers([]).height == 0


def test_the_exact_decimal_of_a_read_number():
    assert dtypes.exact_decimal("1e5") == Decimal(100000) and str(dtypes.exact_decimal("1e5")) == "100000"
    assert str(dtypes.exact_decimal("-1.50")) == "-1.50"
    assert [dtypes.exact_decimal(text) for text in ("inf", "nan", "", "x", None)] == [None] * 5


def test_rounded_to_whole_of_exact_decimals_near_their_38_digits():
    """Polars rounds an exact decimal in its own type: -9999999999999999999999999999.9999999999 of
    a decimal(38, 10) would need 39 digits, and stopped with "overflow in decimal rounding"."""
    values = pl.Series([Decimal("-9999999999999999999999999999.9999999999"), Decimal("1.5"), Decimal("7"), None], dtype=pl.Decimal(38, 10))
    assert dtypes.rounded_to_whole(values).to_list() == [True, True, False, False]


def test_two_digit_years_like_excel():
    s = pl.Series(["31.12.25", "01.01.26", "29.02.24", "1.1.29", "1.1.30", "31.12.99", "01.01.00"])
    expected = [
        dt.date(2025, 12, 31), dt.date(2026, 1, 1), dt.date(2024, 2, 29), dt.date(2029, 1, 1), dt.date(1930, 1, 1),
        dt.date(1999, 12, 31), dt.date(2000, 1, 1),
    ]  # fmt: skip
    assert dtypes.parse_dates(s).to_list() == expected
    assert dtypes.parse_dates(s, "dd.mm.yy").to_list() == expected
    assert dtypes.parse_datetimes(s).to_list() == [dt.datetime.combine(d, dt.time()) for d in expected]
    assert dtypes.infer_types(pl.DataFrame({"d": s}))["d"].to_list() == expected
    assert dtypes.parse_datetimes(pl.Series(["31.12.45 08:15"]), "dd.mm.yy hh:mm").to_list() == [dt.datetime(1945, 12, 31, 8, 15)]


def test_date_times_with_nanoseconds():
    s = pl.Series(["2025-12-31 08:30:00.000000001", "2025-12-31T08:30:00.5", "31.12.25 08:30", "2025-12-31", None])
    stamps = dtypes.parse_datetimes(s, time_unit="ns")
    assert stamps.dtype == pl.Datetime("ns")
    assert stamps.dt.to_string("%Y-%m-%d %H:%M:%S%.f").to_list() == [
        "2025-12-31 08:30:00.000000001", "2025-12-31 08:30:00.500", "2025-12-31 08:30:00", "2025-12-31 00:00:00", None
    ]  # fmt: skip
    assert dtypes.parse_datetimes(s).to_list()[:2] == [dt.datetime(2025, 12, 31, 8, 30), dt.datetime(2025, 12, 31, 8, 30, 0, 500000)]
    assert dtypes.parse_datetimes(pl.Series(["31.12.2025 08:30"]), "dd.mm.yyyy hh:mm", time_unit="ns").dtype == pl.Datetime("ns")


def test_date_times_with_two_digit_years():
    s = pl.Series(["31.12.25 08:30", "1.1.45 23:59:30", "29.02.24 0:00", "31.12.25 25:00", None])
    expected = [
        dt.datetime(2025, 12, 31, 8, 30), dt.datetime(1945, 1, 1, 23, 59, 30), dt.datetime(2024, 2, 29), None, None
    ]  # fmt: skip
    assert dtypes.parse_datetimes(s).to_list() == expected
    assert dtypes.parse_dates(s).to_list() == [d and d.date() for d in expected]
    stamps = pl.DataFrame(
        {"T": ["31.12.25 08:30", "01.01.30 17:05", ""], "S": ["31.12.99 08:30:15", "1.1.00 0:00:00", None]}
    )
    assert dtypes.infer_types(stamps).to_dict(as_series=False) == {
        "T": [dt.datetime(2025, 12, 31, 8, 30), dt.datetime(1930, 1, 1, 17, 5), None],
        "S": [dt.datetime(1999, 12, 31, 8, 30, 15), dt.datetime(2000, 1, 1), None],
    }


def test_parse_times():
    s = pl.Series(["08:30", "8:30", "08:30:15", " 08:30:15.250 ", "23:59:59.999999", "24:00", "8", "abc", "", None])
    expected = [dt.time(8, 30), dt.time(8, 30), dt.time(8, 30, 15), dt.time(8, 30, 15, 250_000), dt.time(23, 59, 59, 999_999)]
    assert dtypes.parse_times(s).to_list() == [*expected, None, None, None, None, None]


def test_parse_dates_reads_each_value_in_its_own_format():
    s = pl.Series(["31.12.2025", "2025-12-30", "29.12.25", "2025/12/28", "2025-12-27 10:30", "31.02.2025", "soon", None])
    assert dtypes.parse_dates(s).to_list() == [
        dt.date(2025, 12, 31), dt.date(2025, 12, 30), dt.date(2025, 12, 29), dt.date(2025, 12, 28),
        dt.date(2025, 12, 27), None, None, None,
    ]  # fmt: skip
    assert dtypes.parse_datetimes(s)[4] == dt.datetime(2025, 12, 27, 10, 30)


@pytest.mark.parametrize(
    ("fmt", "expected"),
    [
        ("0%", ["5%", "13%", "-123450%", "0%"]),
        ("0.0 %", ["5,0 %", "12,5 %", "-123450,0 %", "0,0 %"]),
        ("#,##0.00 €", ["0,05 €", "0,13 €", "-1.234,50 €", "0,00 €"]),
        ('"No. "000', ["No. 000", "No. 000", "-No. 1235", "No. 000"]),
        ("[$€-407] #,##0.00", ["€ 0,05", "€ 0,13", "-€ 1.234,50", "€ 0,00"]),
        ("#,##0.00 €;-#,##0.00 €", ["0,05 €", "0,13 €", "-1.234,50 €", "0,00 €"]),
        ("#,##0.00;[Red](#,##0.00);\"-\"", ["0,05", "0,13", "(1.234,50)", "-"]),
        ("_-* #,##0 €_-", [" 0 € ", " 0 € ", "- 1.235 € ", " 0 € "]),
        ("#,##0.0,", ["0,0", "0,0", "-1,2", "0,0"]),
        ("0 \\k\\g", ["0 kg", "0 kg", "-1235 kg", "0 kg"]),
    ],
)
def test_format_numbers_with_percent_and_text(fmt, expected):
    s = pl.Series([0.05, 0.125, -1234.5, 0.0])
    assert dtypes.format_numbers(s, fmt, ",").to_list() == expected


def test_format_numbers_keeps_whole_numbers_exact():
    s = pl.Series([2**63 - 1, None])
    assert dtypes.format_numbers(s, "#,##0", ".").to_list() == ["9,223,372,036,854,775,807", None]
    assert dtypes.format_numbers(pl.Series([float("inf"), float("nan")]), "0.00").to_list() == ["inf", "nan"]


@pytest.mark.parametrize(
    ("fmt", "message"),
    [
        ("0.00E+00", "exponent"),
        ("abc", "has no digits"),
        ("000-000", "text between its digits"),
        ("#.##0,00", "a comma for thousands and a point for decimals"),
        ("[>100]0", r"\[>100\] is not supported"),
    ],
)
def test_format_numbers_refuses_what_it_cant_write(fmt, message):
    with pytest.raises(ActionError, match=message):
        dtypes.format_numbers(pl.Series([1.5]), fmt)


def _unicode_keys(s: pl.Series) -> pl.Series:
    """The sort key worked out the plain way, for every text."""
    folded = s.str.normalize("NFKD").str.to_lowercase().str.replace_all(r"\p{M}+", "")
    fold = {"ß": "ss", "æ": "ae", "œ": "oe", "ø": "o", "đ": "d", "ð": "d", "ł": "l", "þ": "th", "ı": "i"}
    return folded.str.replace_many(list(fold), list(fold.values()))


def test_text_sort_key_takes_shortcuts_with_the_same_result():
    chars = pl.Series([chr(c) for c in range(1, 0x30000) if not 0xD800 <= c < 0xE000])  # every character alone
    assert dtypes.text_sort_key(chars).equals(_unicode_keys(chars))
    rng = random.Random(7)
    pool = "aZ 9-Äöüßé́̈ŁłØİıǅﬁ²ΣσςΟΔΟΣ日本😀 "
    texts = ["".join(rng.choice(pool) for _ in range(rng.randint(0, 8))) for _ in range(5000)]
    s = pl.Series([*texts, None, "ΟΔΟΣ", "Ἀθῆναι"])
    assert dtypes.text_sort_key(s).equals(_unicode_keys(s))
    repeated = pl.Series(texts[:100] * 300)  # many repeated values: each one is worked out once
    assert dtypes.text_sort_key(repeated).equals(_unicode_keys(repeated))
    assert pl.DataFrame({"t": repeated}).select(dtypes.text_sort_key(pl.col("t")))["t"].equals(_unicode_keys(repeated))
    assert dtypes.text_sort_key(pl.Series([], dtype=pl.String)).len() == 0


def test_text_sort_key_decomposes_only_what_needs_it(monkeypatch):
    seen = []
    plain = dtypes._unicode_keys
    dtypes._latin_keys()  # the table, worked out once
    monkeypatch.setattr(dtypes, "_unicode_keys", lambda s: seen.append(s.to_list()) or plain(s))
    words = ("Äpfel", "Straße", "élan", "Zebra", "Ölkanne")
    names = pl.Series([f"Kunde {i} {w}" for i in range(30_000) for w in words])  # all different
    repeated = pl.Series(["Äpfel", "Straße", "日本", "Zebra"] * 25_000)
    assert dtypes.text_sort_key(names)[:3].to_list() == ["kunde 0 apfel", "kunde 0 strasse", "kunde 0 elan"]
    assert dtypes.text_sort_key(repeated)[:3].to_list() == ["apfel", "strasse", "日本"]
    assert seen == [["日本"]]  # once, for all its rows


def test_text_sort_key_sorts_like_excel():
    words = ["Zebra", "apfel", "Äpfel", "Apfel", "Özdemir", "zebra", "Peter", "Straße", "Strasse", "Stras", "été", "Ætna", "ẞ"]
    expected = ["Ætna", "apfel", "Äpfel", "Apfel", "été", "Özdemir", "Peter", "ẞ", "Stras", "Straße", "Strasse", "Zebra", "zebra"]
    df = pl.DataFrame({"w": words})
    assert df.sort(dtypes.text_sort_key(pl.col("w")), maintain_order=True)["w"].to_list() == expected
    assert sorted(words, key=dtypes.text_key) == expected
    keys = df.select(dtypes.text_sort_key(pl.col("w")))["w"].to_list()
    assert keys == [dtypes.text_key(w) for w in words]
    assert dtypes.text_sort_key(df["w"]).to_list() == keys
    assert dtypes.text_key("é") == dtypes.text_key("é") == "e"  # also with a separate accent


def _texts(values, dtype=None) -> list:
    s = pl.Series("v", values, dtype=dtype, strict=False)
    return s.to_frame().select(dtypes.text_expr(pl.col("v"), s.dtype))["v"].to_list()


def test_text_expr_writes_values_the_same_on_every_pc():
    assert _texts(["x", " y ", None]) == ["x", " y ", None]
    assert _texts([1234, -5, None]) == ["1234", "-5", None]
    assert _texts([Decimal("5.00"), Decimal("-0.50")], pl.Decimal(10, 2)) == ["5.00", "-0.50"]
    assert _texts([dt.date(2025, 12, 31)]) == ["2025-12-31"]
    moments = [dt.datetime(2025, 12, 31, 8, 30), dt.datetime(2025, 12, 31, 8, 30, 0, 500_000)]
    assert _texts(moments) == ["2025-12-31 08:30:00", "2025-12-31 08:30:00.500"]
    zoned = pl.Series(moments).dt.replace_time_zone("Europe/Berlin")
    assert _texts(zoned.to_list(), zoned.dtype) == ["2025-12-31 08:30:00", "2025-12-31 08:30:00.500"]  # no offset
    assert _texts([dt.time(8, 30), dt.time(8, 30, 0, 500_000)]) == ["08:30:00", "08:30:00.500"]
    assert _texts([dt.timedelta(days=1, hours=2, minutes=3)]) == ["1d 2h 3m"]
    assert _texts([True, False]) == ["true", "false"]
    assert _texts([b"\x01\xff"]) == ["0x01FF"]


def test_bytes_are_text():
    assert dtypes.bytes_are_text(pl.Series([b"abc", "ä".encode(), b"", b"\x00", None]))
    assert dtypes.bytes_are_text(pl.Series([None], dtype=pl.Binary))
    assert not dtypes.bytes_are_text(pl.Series([b"abc", b"\x00\xff"]))
    assert not dtypes.bytes_are_text(pl.Series(["ä".encode()[:1]]))  # half of a character


@pytest.mark.parametrize(
    ("values", "dtype", "label"),
    [
        (["a"], pl.String, "text"),
        ([1], pl.Int64, "integer"),
        ([1.5], pl.Float64, "number"),
        ([dt.datetime(2025, 1, 2)], pl.Datetime("us", "UTC"), "date-time"),
        ([dt.timedelta(1)], pl.Duration("ms"), "duration"),
        ([None], pl.Null, "empty"),
        ([["a", "b"]], pl.List(pl.String), "list"),  # Polars' own words were list(string), ...
        ([[[1]]], pl.List(pl.List(pl.Int64)), "list"),
        ([[1, 2]], pl.Array(pl.Int64, 2), "list"),
        ([{"x": 1, "y": "a"}], pl.Struct({"x": pl.Int64, "y": pl.String}), "record"),
        ([object()], pl.Object, "object"),
    ],
)
def test_type_label_says_list_record_and_object_in_plain_words(values, dtype, label):
    """The word under a column's name in the grid, and in messages such as "“Tags” holds list
    values, which can't be split"."""
    assert dtypes.type_label(pl.Series(values, dtype=dtype).dtype) == label


@pytest.mark.parametrize("dtype", [pl.Categorical, pl.Enum(["a", "b"])], ids=["Categorical", "Enum"])
def test_type_label_calls_categories_text(dtype):
    """The grid shows categories (from Parquet files or plugins) as text. Before: categorical and
    enum(categories=['a', 'b'])."""
    assert dtypes.type_label(pl.Series(["a", None], dtype=dtype).dtype) == "text"


def test_text_expr_writes_decimal_numbers_with_all_their_digits_and_no_exponent():
    values = [2.0, 1.5, -0.0, 0.1 + 0.2, 1 / 3, 1e16, -1e20, 1e-7, 2.5e-8, 123456789012345.0, 2.0**53, 2.0**53 + 2]
    assert _texts(values) == [
        "2", "1.5", "0", "0.30000000000000004", "0.3333333333333333", "10000000000000000", "-100000000000000000000",
        "0.0000001", "0.000000025", "123456789012345", "9007199254740992", "9007199254740994",
    ]
    assert _texts([float("nan"), float("inf"), float("-inf"), None]) == ["NaN", "inf", "-inf", None]
    assert _texts([0.1, 2.0, 1e16], pl.Float32) == ["0.1", "2", "10000000000000000"]  # the digits it shows
    rng = random.Random(7)
    numbers = [rng.gauss(0, 1e6) for _ in range(3000)] + [rng.random() for _ in range(3000)]
    numbers += [10.0 ** rng.uniform(-30, 30) for _ in range(3000)]
    assert [float(text) for text in _texts(numbers)] == numbers  # every value reads back as it was


def test_text_expr_writes_the_digits_of_an_exponent_without_it():
    """The same digits as Polars shows with the exponent (1.5e-7 is 0.00000015), also at the ends
    of the range and for Float32 values."""
    rng = random.Random(3)
    doubles = [struct.unpack("<d", rng.getrandbits(64).to_bytes(8, "little"))[0] for _ in range(20_000)]
    singles = [struct.unpack("<f", rng.getrandbits(32).to_bytes(4, "little"))[0] for _ in range(5_000)]
    for dtype, values in (
        (pl.Float64, [5e-324, -2.2250738585072014e-308, 1.7976931348623157e308, -1.2345678901234568e17, 1e16, *doubles]),
        (pl.Float32, [3.4028234663852886e38, 1e-45, 1.1754943508222875e-38, -2.5e-8, *singles]),
    ):
        numbers = pl.Series([value for value in values if math.isfinite(value)], dtype=dtype)
        with_exponent = numbers.filter(numbers.cast(pl.String).str.contains("e"))
        assert with_exponent.len() > numbers.len() / 2
        expected = [format(Decimal(text), "f") for text in with_exponent.cast(pl.String)]
        assert _texts(with_exponent.to_list(), dtype) == expected


def test_text_expr_of_decimal_numbers_is_quick():
    rng = random.Random(1)
    numbers = pl.Series("v", [rng.random() for _ in range(1_000_000)])
    start = time.perf_counter()
    numbers.to_frame().select(dtypes.text_expr(pl.col("v"), pl.Float64))
    assert time.perf_counter() - start < 1.5  # Polars itself: about 0.1 s


def test_text_expr_of_decimal_numbers_with_an_exponent_is_quick():
    """Below 1e-4 and from 1e16 on, Polars writes most numbers with an exponent."""
    rng = random.Random(2)
    numbers = pl.Series("v", [rng.random() * 1e-5 for _ in range(500_000)] + [rng.uniform(1e16, 1e20) for _ in range(500_000)])
    frame = numbers.to_frame()
    assert numbers.cast(pl.String).str.contains("e").sum() > 990_000

    def seconds(run) -> float:
        start = time.perf_counter()
        run()
        return time.perf_counter() - start

    # by turns: a busy PC slows both alike
    times = [(seconds(lambda: frame.select(pl.col("v").cast(pl.String))), seconds(lambda: frame.select(dtypes.text_expr(pl.col("v"), pl.Float64)))) for _ in range(3)]
    plain, step = min(plain for plain, _ in times), min(step for _, step in times)
    texts = frame.select(dtypes.text_expr(pl.col("v"), pl.Float64))["v"]
    assert not texts.str.contains("e").any() and texts.cast(pl.Float64).equals(numbers)
    # 0.5 s against 0.04 s here, 0.75 s on a busy PC; written again in Python one by one: 2.2 s
    assert step < 10 * plain + 1.0, (step, plain)


_OF_A_SERIES = [
    pytest.param(dtypes.parse_numbers, ["1.234,5", None, "x"], id="parse_numbers"),
    pytest.param(dtypes.parse_integers, ["1.234", None, "12345678901234567890"], id="parse_integers"),
    pytest.param(dtypes.parse_dates, [" 31.12.2025", None, "x"], id="parse_dates"),
    pytest.param(lambda s: dtypes.parse_datetimes(s, "dd.mm.yyyy hh:mm"), ["31.12.2025 08:30", None], id="parse_datetimes"),
    pytest.param(dtypes.parse_times, ["08:30", None, "x"], id="parse_times"),
    pytest.param(dtypes.parse_booleans, ["ja", "No", None, "x"], id="parse_booleans"),
    pytest.param(dtypes.excel_serial_to_datetime, [45658, None, 45658.5], id="excel_serial_to_datetime"),
    pytest.param(lambda s: dtypes.numbers_to_datetimes(s, "ddmmyyyy"), [31012026.0, None, 1012026.5], id="numbers_to_datetimes"),
    pytest.param(lambda s: dtypes.format_dates(s, "dd.mm.yyyy"), [dt.date(2025, 1, 2), None], id="format_dates"),
    pytest.param(lambda s: dtypes.format_numbers(s, "#,##0.00"), [1234.5, None], id="format_numbers"),
    pytest.param(dtypes.float_loses_digits, ["12345678901234567890", "1", None], id="float_loses_digits of texts"),
    pytest.param(dtypes.float_loses_digits, [2**60 + 1, 1, None], id="float_loses_digits of whole numbers"),
    pytest.param(dtypes.infer_series, ["1", " 2", None], id="infer_series of whole numbers"),
    pytest.param(dtypes.infer_series, ["31.12.2025", None], id="infer_series of dates"),
    pytest.param(dtypes.infer_series, ["true", "False", None], id="infer_series of true/false"),
    pytest.param(dtypes.infer_series, ["0815", None], id="infer_series of codes"),
    pytest.param(lambda s: dtypes.whole_numbers_to_int(s.to_frame()).to_series(), [1.0, None, 3.0], id="whole_numbers_to_int"),
    pytest.param(lambda s: dtypes.midnight_to_date(s.to_frame()).to_series(), [dt.datetime(2025, 1, 2), None], id="midnight_to_date"),
    pytest.param(dtypes.text_sort_key, ["B", "é", None, "a"], id="text_sort_key"),
    pytest.param(dtypes.text_sort_key, ["B", "é", None, "a"] * 6_000, id="text_sort_key of many repeated values"),
]


@pytest.mark.parametrize("name", ["*", "^a.*$", "^x$"])
@pytest.mark.parametrize(("function", "values"), _OF_A_SERIES)
def test_the_functions_of_a_series_work_for_a_name_like_a_pattern(function, values, name):
    """Polars' own Series methods read a name like ^a.*$ as a pattern (one that finds nothing:
    they stop with an IndexError). The result keeps the Series' own name."""
    s = pl.Series("v", values, strict=False)
    assert_series_equal(function(s.alias(name)), function(s).alias(name))


def test_day_numbers_beyond_the_years_1_to_9999_become_empty():
    """Before, 20250101 became a day in the year 57342 (which no export can write), and very big
    numbers, NaN and infinity stopped with "conversion from f64 to i64 failed". -693594 is
    0001-01-01: the days before Excel's day 60 count from 1899-12-31 (before, -693593 was)."""
    days = [2958465.5, 2958466, -693594, -693594.5, 20250101, 1e300, math.nan, math.inf, -math.inf, None, 1.5]
    out = dtypes.excel_serial_to_datetime(pl.Series("Amount", days))
    assert out.name == "Amount" and out.dtype == pl.Datetime("us")
    first, last = dt.datetime(1, 1, 1), dt.datetime(9999, 12, 31, 12)
    assert out.to_list() == [last, None, first, None, None, None, None, None, None, None, dt.datetime(1900, 1, 1, 12)]
    whole = dtypes.excel_serial_to_datetime(pl.Series([2**63 - 1, 2958465, None], dtype=pl.Int64))
    assert whole.to_list() == [None, dt.datetime(9999, 12, 31), None]


def test_excel_day_numbers_count_as_excel_counts_them():
    """Day 1 is 1900-01-01, day 59 1900-02-28 and day 61 1900-03-01: the days before 60 count from
    1899-12-31 (0 is Excel's 1900-01-00, lower numbers go on backwards), the days from 61 on from
    1899-12-30. Day 60, Excel's 1900-02-29, doesn't exist: it stops, also with a time; to the
    millisecond, 59.9999999999 is that day too, and 60.99999999999 is 1900-03-01. Before, the days up
    to 60 came out one day earlier."""
    days = [-1, -0.5, 0, 1, 1.25, 59, 59.99999999, 60.99999999999, 61, 45658]
    out = dtypes.excel_serial_to_datetime(pl.Series("Day", days, dtype=pl.Float64))
    assert out.to_list() == [
        dt.datetime(1899, 12, 30),
        dt.datetime(1899, 12, 30, 12),
        dt.datetime(1899, 12, 31),
        dt.datetime(1900, 1, 1),
        dt.datetime(1900, 1, 1, 6),
        dt.datetime(1900, 2, 28),
        dt.datetime(1900, 2, 28, 23, 59, 59, 999000),
        dt.datetime(1900, 3, 1),
        dt.datetime(1900, 3, 1),
        dt.datetime(2025, 1, 1),
    ]
    for values, shown in (([60], "1 value (e.g. 60): correct it"), ([1, 60.5, 59.9999999999], "2 values (e.g. 60.5): correct them")):
        with pytest.raises(ranges.OutsideRange) as raised:
            dtypes.excel_serial_to_datetime(pl.Series("Day", values, strict=False))  # whole numbers, or decimal numbers
        assert str(raised.value) == (
            "Day: Excel's day number 60 is 1900-02-29, a day that doesn't exist (1900 was no leap year), although Excel "
            f"counts it; with a fraction, such as 60.25, it is a time of day on that day. {shown} before this step"
        )
        empty = dtypes.excel_serial_to_datetime(pl.Series("Day", values, strict=False), empty_day_60=True)
        assert empty.name == "Day" and [value is None for value in empty.to_list()] == [value != 1 for value in values]
    assert dtypes.excel_day_60(pl.Series("^a.*$", [59.99999999, 59.9999999999, 60.5, 60.99999999999, None, math.nan])).to_list() == [
        False,
        True,
        True,
        False,
        False,
        False,
    ]


_ENDS = [2**63 - 1, 2**63 - 1 - 3600 * 10**9, 2**63 - 1 - 2 * 86_400 * 10**9, -(2**63) + 1, -(2**63) + 7200 * 10**9, 0, -1500, -(10**18) - 7, 10**18 + 999]


@pytest.mark.parametrize("zone", ["UTC", "Europe/Berlin", "Asia/Tokyo", "Etc/GMT+12", "Etc/GMT-14", "America/New_York", "Australia/Lord_Howe"])
def test_local_datetimes_are_never_another_value(zone):
    """The local times of nanoseconds with a time zone near both ends of them, as the grid shows them
    (Polars' own text is right there): in nanoseconds empty where they don't hold the local time; in
    microseconds always, cut toward the earlier time, and so their dates. Polars' replace_time_zone(None)
    and dt.date() give values of the other end there. The local times are the moments again."""
    s = pl.Series([*_ENDS, None], dtype=pl.Int64).cast(pl.Datetime("ns", zone))
    shown = s.dt.to_string("%Y-%m-%d %H:%M:%S%.9f").to_list()
    frame = s.alias("v").to_frame()
    local = frame.select(dtypes.local_datetimes(pl.col("v"), s.dtype)).to_series()
    micros = frame.select(dtypes.local_datetimes(pl.col("v"), s.dtype, "us")).to_series()
    assert local.dtype == pl.Datetime("ns") and micros.dtype == pl.Datetime("us")
    inside = [text is not None and "1677-09-21 00:12:43.145224192" <= text <= "2262-04-11 23:47:16.854775807" for text in shown]
    assert local.dt.to_string("%Y-%m-%d %H:%M:%S%.9f").to_list() == [t if ok else None for t, ok in zip(shown, inside, strict=True)]
    assert micros.dt.to_string("%Y-%m-%d %H:%M:%S%.6f").to_list() == [t and t[:26] for t in shown]
    assert micros.dt.date().to_list() == [t and dt.date.fromisoformat(t[:10]) for t in shown]
    for values in (s, s.slice(5, 5)):  # near the ends, and with no moment near them (Polars' own conversion)
        series = dtypes.local_datetimes_series(values.alias("^a.*$"))
        assert series.name == "^a.*$" and series.alias("x").dt.to_string("%Y-%m-%d %H:%M:%S%.9f").to_list() == [
            t if ok else None for t, ok in zip(shown, inside, strict=True)
        ][(5 if values.len() == 5 else 0) :]
        assert dtypes.local_datetimes_series(values, "us").to_list() == micros.to_list()[(5 if values.len() == 5 else 0) :]
    assert zone == "UTC" or not all(inside[:-1])  # some local times are beyond nanoseconds in each zone but UTC
    back = local.to_frame("l").select(dtypes.zoned_datetimes(pl.col("l"), "ns", zone)).to_series()
    assert [b for b, ok in zip(back.to_physical().to_list(), inside, strict=True) if ok] == [e for e, ok in zip(_ENDS, inside, strict=False) if ok]


def test_zoned_datetimes_are_empty_beyond_nanoseconds_and_for_unclear_local_times():
    """1677-09-21 00:30 in Tokyo is 1677-09-20 15:30 in UTC, beyond nanoseconds (Polars gave one of
    2262); 02:30 on 2026-03-29 doesn't happen in Berlin, 02:30 on 2026-10-25 happens twice."""
    local = pl.Series(
        [dt.datetime(1677, 9, 21, 0, 30), dt.datetime(2262, 4, 11, 23, 0), dt.datetime(2026, 3, 29, 2, 30), dt.datetime(2026, 10, 25, 2, 30), None],
        dtype=pl.Datetime("us"),
    )
    for unit in ("us", "ns"):
        values = local.cast(pl.Datetime(unit))
        tokyo = values.to_frame("l").select(dtypes.zoned_datetimes(pl.col("l"), unit, "Asia/Tokyo")).to_series()
        berlin = values.to_frame("l").select(dtypes.zoned_datetimes(pl.col("l"), unit, "Europe/Berlin")).to_series()
        assert tokyo.dtype == pl.Datetime(unit, "Asia/Tokyo") and tokyo.dt.to_string("%Y-%m-%d %H:%M").to_list() == [
            None if unit == "ns" else "1677-09-21 00:30", "2262-04-11 23:00", "2026-03-29 02:30", "2026-10-25 02:30", None
        ]
        assert berlin.is_null().to_list() == [unit == "ns", False, True, True, True]  # 1677-09-20 23:36:32 in UTC


def test_detection_keeps_dates_beyond_the_years_1_to_9999_as_text():
    """0000-12-31 became a date of the year 0; such a column stays text now, with a warning."""
    warnings = []
    df = pl.DataFrame({"d": ["0000-12-31", "2025-01-01"], "t": ["0000-12-31 08:30", "2025-01-01 08:30"], "ok": ["0001-01-01", None]})
    out = dtypes.infer_types(df, warn=warnings.append)
    assert out.schema == {"d": pl.String, "t": pl.String, "ok": pl.Date}
    assert warnings == [
        "d stays text: its dates are outside the years 1 to 9999 that Tafl takes in, e.g. '0000-12-31'",
        "t stays text: its date-times are outside the years 1 to 9999 that Tafl takes in, e.g. '0000-12-31 08:30'",
    ]


def test_numbers_so_close_to_0_that_a_decimal_number_is_0_lose_their_digits():
    """0,000...1 with 400 zeros: its decimal number is 0. The detection of a database
    import kept it as 0; it stays text now, as numbers too long to be kept."""
    tiny = "0," + "0" * 400 + "1"
    assert dtypes.float_loses_digits(pl.Series([tiny, "0,5", "0,0", "-0," + "0" * 320 + "5"]), ",").to_list() == [True, False, False, True]
    warnings = []
    assert dtypes.infer_types(pl.DataFrame({"n": [tiny, "1,5"]}), warn=warnings.append).schema == {"n": pl.String}
    assert warnings == [f"n stays text: its numbers are too long to be kept exactly, e.g. '{tiny}'"]


def test_a_typed_number_of_more_digits_than_tafl_takes_in_stops_before_they_are_written():
    """1e999999999 against a column of exact decimals wrote a text of a billion digits (about 34 s
    and 1 GB). A typed number has at most 1,000 digits before the decimal separator and 1,000
    after it, written out: up to them it is read exactly (beyond every column: it compares as
    such), and beyond them the exponent tells at once."""
    started = time.perf_counter()
    for text in ("1e1000", "9" * 1001, "0." + "0" * 1000 + "1", "1.5" + "0" * 1000, "1e999999999", "-1e-999999999", "0e-999999999"):
        with pytest.raises(ActionError) as stop:
            dtypes.parse_decimal(text, ".", "Amount")
        shown = text if len(text) <= 60 else text[:59] + "…"
        assert str(stop.value) == (
            f"'{shown}' has more digits than Tafl takes in (column 'Amount'): a typed number has at most 1,000 before the "
            "decimal separator and 1,000 after it"
        )
    assert time.perf_counter() - started < 1
    with pytest.raises(ActionError, match=r"^'1e1000' has more digits than Tafl takes in: a typed"):
        dtypes.parse_decimal("1e1000", ".")  # no column
    with pytest.raises(ActionError, match=r"^'-1e-1001' has more digits than Tafl takes in: a typed"):
        dtypes.exact_decimal("-1e-1001")  # a number as it is read: nothing written either
    assert dtypes.exact_decimal("1e999") == Decimal(10) ** 999 and dtypes.exact_decimal("0e999999999") == 0
    assert dtypes.parse_decimal("1e999", ".") == Decimal(10) ** 999  # 1,000 digits
    assert dtypes.parse_decimal("-" + "9" * 1000, ".") == Decimal("-" + "9" * 1000)
    assert dtypes.parse_decimal("0." + "0" * 999 + "1", ".") == Decimal("1e-1000")  # 1,000 decimal places
    assert dtypes.parse_decimal("1.5" + "0" * 999, ".") == Decimal("1.5")  # zeros at the end count, as written
    assert dtypes.parse_decimal("0e999999999", ".") == 0 and dtypes.parse_decimal("0e-1000", ".").as_tuple().exponent == -1000
    assert dtypes.parse_decimal("1,50", ",") == Decimal("1.50") and dtypes.parse_decimal("1,5e3", ",").as_tuple().exponent == 0


@pytest.mark.parametrize(
    ("value", "scale", "expected"),
    [
        ("1.5000", 2, "1.50"),  # zeros beyond the column's decimal places cut nothing
        ("7.00", 0, "7"),
        ("0e-400", 2, "0.00"),
        ("1.505", 2, None),  # another digit there does
        ("9" * 36 + ".99", 2, "9" * 36 + ".99"),  # 38 digits: the limit
        ("1" + "0" * 36, 2, None),  # 39 digits with the decimal places
        ("0." + "0" * 37 + "1", 38, "0." + "0" * 37 + "1"),
        ("1", 38, None),  # no digit before the decimal point
    ],
)
def test_decimal_on_scale_writes_a_value_with_the_decimal_places_of_a_column(value, scale, expected):
    found = dtypes.decimal_on_scale(Decimal(value), scale)
    assert (found, None if found is None else -found.as_tuple().exponent) == (
        (None, None) if expected is None else (Decimal(expected), scale)
    )
    assert dtypes.decimal_on_scale(float("nan"), 2) is None  # no exact decimal


@pytest.mark.parametrize(
    ("dtype", "value", "expected"),
    [
        (pl.Decimal(10, 2), "1.5", pl.Decimal(10, 2)),
        (pl.Decimal(10, 2), "1.0000", pl.Decimal(10, 2)),
        (pl.Decimal(10, 2), "0.005", pl.Decimal(11, 3)),
        (pl.Decimal(10, 0), "1.50", pl.Decimal(12, 2)),  # the decimal places as written, when it needs more of them
        (pl.Decimal(10, 2), "123456789012", pl.Decimal(14, 2)),  # more digits before the decimal point
        (pl.Decimal(38, 2), "0.001", pl.Decimal(38, 3)),  # at most 38 digits
    ],
)
def test_decimal_type_with_gives_a_column_the_digits_that_a_value_needs(dtype, value, expected):
    assert dtypes.decimal_type_with(dtype, Decimal(value)) == expected


def test_decimal_problem_tells_what_doesnt_fit_an_exact_decimal():
    """At 38 digits and just beyond them: of the value (with the column's decimal places), and of the
    column's longest value with the decimal places of the value; NaN and infinity are no exact
    decimals."""
    values = pl.Series([Decimal("-1234.5"), None, Decimal(7)], dtype=pl.Decimal(10, 2))
    digits = "'t' has too many digits for column 'C': an exact decimal holds 38, decimal places included"
    places = (
        "'t' has too many decimal places for the values of column 'C' (e.g. -1234.50): an exact decimal holds 38 digits, "
        "decimal places included"
    )
    for value, expected in (
        ("9" * 36 + ".5", None),  # 36 digits and the column's 2 decimal places: 38
        ("1" + "0" * 36, digits),  # 37 and 2
        ("9" * 38, digits),
        ("0." + "0" * 33 + "1", None),  # 34 decimal places: -1234.5 has 4 and 34 digits then
        ("0." + "0" * 34 + "1", places),
        ("0." + "0" * 37 + "1", places),
        ("0." + "0" * 38 + "1", digits),  # 39 decimal places
    ):
        assert dtypes.decimal_problem(values, Decimal(value), "t", "C") == expected, value
    small = pl.Series([Decimal("0.5"), None], dtype=pl.Decimal(10, 2))
    assert dtypes.decimal_problem(small, Decimal("0." + "0" * 37 + "1"), "t", "C") is None  # 38 decimal places
    for value in (float("nan"), float("-inf")):
        assert dtypes.decimal_problem(values, value, "t", "C") == (
            "'t' doesn't fit column 'C': an exact decimal holds no NaN or infinity (a decimal number does)"
        )


@pytest.mark.parametrize(
    ("values", "lost"),
    [
        ([2**53, -(2**53), None], None),  # a decimal number keeps every whole number up to 2^53
        ([2**53 + 1], 2**53 + 1),
        ([None, 3, 2**53 + 1], 2**53 + 1),
        ([-(2**53) - 1, 0], -(2**53) - 1),
        ([None, None], None),
        ([], None),
    ],
)
def test_whole_number_problem_names_a_whole_number_that_a_decimal_number_doesnt_keep(values, lost):
    """At 2^53 and just beyond, on both sides of 0: a decimal number (which the column becomes with a
    number with decimal places) keeps every whole number up to 2^53, and some beyond."""
    problem = dtypes.whole_number_problem(pl.Series(values, dtype=pl.Int64), 1.5, "1.5")
    if lost is None:
        assert problem is None
    else:
        assert problem == (
            "with it the column holds decimal numbers, which keep about 15 digits, but it has longer whole numbers "
            f"(e.g. {lost} would become {int(float(lost))})"
        )
