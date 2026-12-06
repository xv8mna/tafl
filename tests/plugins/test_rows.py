import bisect
import datetime as dt
import re
import subprocess
import sys
from decimal import Decimal as D
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import polars as pl
import pytest

from tafl.api import ActionError, dtypes, ranges
from tafl.api.parameters import DateTimeText
from tafl.api.testing import StubContext

KIRITIMATI = "Pacific/Kiritimati"  # 14 hours ahead of UTC: another zone than this PC's


def names(df):
    return df["Name"].to_list()


def flt(act, df, *conditions, **options):
    keys = ("column", "operator", "value")
    return act("rows.filter", df, {"conditions": [dict(zip(keys, c)) for c in conditions], **options})


def test_numbers_accept_a_decimal_comma(act, people):
    assert names(flt(act, people, ("Score", ">=", "1,5"))) == ["Anna", "Carla", None]


def test_text_is_case_insensitive_by_default_and_any_works(act, people):
    out = flt(act, people, ("Name", "=", "BEN"), ("City", "starts", "ber"), match="any")
    assert names(out) == ["Anna", "ben", "Carla"]
    assert names(flt(act, people, ("Name", "=", "BEN"), case_sensitive=True)) == []


def test_not_equal_and_not_contains_include_empty_cells(act, people):
    assert names(flt(act, people, ("City", "!=", "Berlin"))) == ["ben", None, "Dieter"]
    assert names(flt(act, people, ("City", "not_contains", "er"))) == ["ben", None, "Dieter"]


def test_empty_lists_and_removing(act, people):
    assert names(flt(act, people, ("City", "empty", ""))) == ["Dieter"]
    assert names(flt(act, people, ("Age", "in", "19; 58"))) == [None, "Dieter"]
    assert names(flt(act, people, ("Age", ">", "30"), keep="remove")) == ["ben", None]


def test_dates_including_today(act):
    today = dt.date.today()
    df = pl.DataFrame({"Name": ["a", "b", "c"], "Day": [today, today - dt.timedelta(days=1), None]})
    assert names(flt(act, df, ("Day", "=", "today"))) == ["a"]
    assert names(flt(act, df, ("Day", "<", today.strftime("%d.%m.%Y")))) == ["b"]


@pytest.mark.parametrize(
    ("operator", "value", "kind"),
    [(">", "-16", "number"), ("<", "31.03.2026", "date"), (">=", " 1.234,5 ", "number"), ("<=", "2026-03-31 08:30", "date")],
)
def test_text_compared_in_order_with_a_number_or_a_date_says_that_it_compares_text(act, operator, value, kind):
    """As the guide says, a text column compares text: "-14,2" is not greater than "-16", and
    "2026-05-01" is less than "31.03.2026". The rows stay as they were; the step now says so."""
    texts = ["-14,2", "-20,5", "2026-01-15", "2026-05-01", "abc", None]
    df = pl.DataFrame({"Name": list("abcdef"), "Due": texts})
    ctx = StubContext()
    out = act("rows.filter", df, {"conditions": [{"column": "Due", "operator": operator, "value": value}]}, ctx)
    keep = {">": "__gt__", ">=": "__ge__", "<": "__lt__", "<=": "__le__"}[operator]
    assert names(out) == [n for n, t in zip("abcdef", texts) if t is not None and getattr(t.lower(), keep)(value.lower())]
    label = {">": "is greater than", ">=": "is greater than or equal to", "<": "is less than", "<=": "is less than or equal to"}
    assert ctx.warnings == [
        f"Column 'Due' holds text, so the condition {label[operator]} '{value.strip()}' compares the texts character by "
        f"character, not as {kind}s: to compare {kind}s, change the column's type before this step (Change type / format)"
    ]


@pytest.mark.parametrize(("operator", "value"), [("<", "08:30"), (">=", " 8:30:15 "), (">", "17:00:00.5")])
def test_text_compared_in_order_with_a_time_says_that_it_compares_text_and_which_formula_compares_times(act, operator, value):
    """Text order puts "8:15" after "08:30" and "10:00" before "9:00". Change type makes no times,
    so the step names a formula that compares them, and that formula does."""
    texts = ["8:15", "08:45", "10:00", "9:00", "17:00", "x", None]
    df = pl.DataFrame({"Name": list("abcdefg"), "Start]": texts})
    ctx = StubContext()
    out = act("rows.filter", df, {"conditions": [{"column": "Start]", "operator": operator, "value": value}]}, ctx)
    keep = {">": "__gt__", ">=": "__ge__", "<": "__lt__", "<=": "__le__"}[operator]
    assert names(out) == [n for n, t in zip("abcdefg", texts) if t is not None and getattr(t, keep)(value)]  # as before
    label = {">": "is greater than", ">=": "is greater than or equal to", "<": "is less than"}[operator]
    formula = f"TRY_CAST([Start]]] AS TIME) {operator} TIME '{value.strip()}'"
    assert ctx.warnings == [
        f"Column 'Start]' holds text, so the condition {label} '{value.strip()}' compares the texts character by "
        f"character, not as times: to compare times, use Filter rows by formula, e.g. {formula}"
    ]
    moments = [None if t in ("x", None) else dt.time.fromisoformat(t.zfill(5)) for t in texts]
    typed = dt.time.fromisoformat(value.strip().zfill(5) if value.strip().count(":") == 1 else value.strip().zfill(8))
    in_time_order = [n for n, t in zip("abcdefg", moments) if t is not None and getattr(t, keep)(typed)]
    assert names(act("rows.filter_formula", df, {"condition": formula})) == in_time_order


@pytest.mark.parametrize(("count", "last"), [(3, None), (4, "1 more condition compares texts character by character: 'c3'"),
                                             (6, "3 more conditions compare texts character by character: 'c3', 'c4', 'c5'"),
                                             (4000, "3,997 more conditions compare texts character by character: 'c3', 'c4', 'c5', …")])
def test_text_compared_in_order_in_many_conditions_warns_three_times_and_counts_the_others(act, count, last):
    """One warning for each condition: 4,000 conditions gave 4,000 warnings (827,000 characters),
    which the step's messages show in one text. As Append does: 3 of them, then one line."""
    df = pl.DataFrame({f"c{i}": ["1", "2"] for i in range(count)})
    ctx = StubContext()
    out = act("rows.filter", df, {"conditions": [{"column": c, "operator": ">", "value": "1"} for c in df.columns]}, ctx)
    assert out.height == 1  # the rows don't change
    assert [w.split(",")[0] for w in ctx.warnings[:3]] == [f"Column 'c{i}' holds text" for i in range(3)]
    assert ctx.warnings[3:] == ([] if last is None else [last])


@pytest.mark.parametrize(
    ("operator", "value"),
    [
        ("=", "-16"),
        ("!=", "31.03.2026"),
        (">", "Berlin"),
        ("in", "-16"),
        ("contains", "1"),
        ("<", ""),
        ("=", "08:30"),
        ("<", "25:00"),
        # words that Polars reads as numbers: they warned "not as numbers"
        (">", "Nan"),
        (">", "Inf"),
        ("<=", "infinity"),
        ("<", "-INF"),
    ],
)
def test_text_compared_otherwise_says_nothing(act, operator, value):
    ctx = StubContext()
    act("rows.filter", pl.DataFrame({"Due": ["-16", "x"]}), {"conditions": [{"column": "Due", "operator": operator, "value": value}]}, ctx)
    assert ctx.warnings == []


def test_bad_values_are_reported(act, people):
    with pytest.raises(ActionError, match="'abc' is not a number"):
        flt(act, people, ("Age", "=", "abc"))


def test_filter_by_formula(act, people):
    out = act("rows.filter_formula", people, {"condition": "[Age] BETWEEN 20 AND 40 OR [Name] IS NULL"})
    assert names(out) == ["Anna", "ben", None]


def test_sort_by_several_columns_with_empty_last(act, people):
    out = act("rows.sort", people, {"by": [{"column": "City"}, {"column": "Age", "order": "desc"}]})
    assert names(out) == ["Carla", "Anna", "ben", None, "Dieter"]


def test_remove_duplicates(act):
    df = pl.DataFrame({"k": [1, 1, 2, 3, 3], "v": ["a", "b", "c", "d", "e"]})
    assert act("rows.dedupe", df, {"columns": ["k"]})["v"].to_list() == ["a", "c", "d"]
    assert act("rows.dedupe", df, {"columns": ["k"], "keep": "last"})["v"].to_list() == ["b", "c", "e"]
    assert act("rows.dedupe", df, {"columns": ["k"], "keep": "none"})["v"].to_list() == ["c"]
    assert act("rows.dedupe", df, {})["v"].to_list() == ["a", "b", "c", "d", "e"]


def test_fill_empty_values(act):
    df = pl.DataFrame({"Group": ["A", None, "  ", "B", None], "n": [1, None, 3, None, 5]})
    assert act("rows.fill", df, {"columns": ["Group"]})["Group"].to_list() == ["A", "A", "A", "B", "B"]
    assert act("rows.fill", df, {"columns": ["n"], "method": "up"})["n"].to_list() == [1, 3, 3, 5, 5]
    assert act("rows.fill", df, {"columns": ["n"], "method": "value", "value": "0"})["n"].to_list() == [1, 0, 3, 0, 5]


@pytest.mark.parametrize("method", ["down", "up", "value"])
def test_fill_empty_values_of_a_column_named_twice_fills_it_once(act, method):
    """Only a project file written by hand or by a program can name a column twice: the result is
    that of the name once. Before, the step stopped with a technical message."""
    df = pl.DataFrame({"Group": ["A", None, "  ", "B", None], "n": [1, None, 3, None, 5]})
    params = {"method": method, "value": "0"}
    twice = act("rows.fill", df, {"columns": ["n", "Group", "n"], **params})
    assert twice.equals(act("rows.fill", df, {"columns": ["n", "Group"], **params}))
    assert twice["n"].null_count() == 0


def test_sort_text_like_excel(act):
    df = pl.DataFrame({"Name": ["Zebra", "apfel", "Äpfel", "Apfel", "Özdemir", "zebra", "Peter", None, "Straße", "Strasse"]})
    ascending = act("rows.sort", df, {"by": [{"column": "Name"}]})
    assert names(ascending) == ["apfel", "Äpfel", "Apfel", "Özdemir", "Peter", "Straße", "Strasse", "Zebra", "zebra", None]
    descending = act("rows.sort", df, {"by": [{"column": "Name", "order": "desc"}], "empty_last": False})
    assert names(descending) == [None, "Zebra", "zebra", "Straße", "Strasse", "Peter", "Özdemir", "apfel", "Äpfel", "Apfel"]


def test_sort_categories_like_text_and_an_enum_in_its_order(act):
    """Filter rows compares a plugin's categories as text, but Sort used Polars' order of them
    (A, B, Low, a, b, ... with capitals first): the two disagreed. Categories are sorted as text
    now, in Sort and in the order of Number rows; an Enum keeps its own order in both steps, as
    is greater or less than does."""
    values = ["low", "B", "a", "Low", "ä", None, "c", "A", "high", "b"]
    text = pl.DataFrame({"Name": values})
    expected = names(act("rows.sort", text, {"by": [{"column": "Name"}]}))
    categories = text.with_columns(pl.col("Name").cast(pl.Categorical))
    out = act("rows.sort", categories, {"by": [{"column": "Name"}]})
    assert names(out) == expected and out.schema == categories.schema
    assert names(act("rows.sort", categories, {"by": [{"column": "Name", "order": "desc"}]})) == names(
        act("rows.sort", text, {"by": [{"column": "Name", "order": "desc"}]})
    )
    numbered = act("calc.enumerate", categories.with_row_index("Row"), {"order_by": [{"column": "Name"}]})
    assert names(numbered.sort("No")) == expected
    enum = pl.DataFrame({"Name": pl.Series(["low", "high", None, "medium"], dtype=pl.Enum(["low", "medium", "high"]))})
    assert names(act("rows.sort", enum, {"by": [{"column": "Name"}]})) == ["low", "medium", "high", None]
    numbered = act("calc.enumerate", enum, {"order_by": [{"column": "Name"}]})
    assert names(numbered.sort("No")) == ["low", "medium", "high", None]


def test_two_digit_years_in_typed_values(act):
    df = pl.DataFrame({"Name": ["a", "b", "c"], "Day": [dt.date(2025, 12, 31), dt.date(1975, 1, 1), None]})
    assert names(flt(act, df, ("Day", "=", "31.12.25"))) == ["a"]
    assert names(flt(act, df, ("Day", "in", "01.01.75; 1.1.2000"))) == ["b"]
    filled = act("rows.fill", df, {"columns": ["Day"], "method": "value", "value": "01.02.26"})
    assert filled["Day"][2] == dt.date(2026, 2, 1)


def test_long_whole_numbers_in_typed_values(act):
    df = pl.DataFrame({"Name": ["a", "b"], "Code": [1234567890123456789, 1234567890123456768]})
    assert names(flt(act, df, ("Code", "=", "1234567890123456789"))) == ["a"]
    assert names(flt(act, df, ("Code", "<", "1234567890123456789"))) == ["b"]


def test_a_typed_number_that_is_no_whole_number_of_the_column_keeps_its_digits(act):
    """It was compared as a decimal number, whose last digits are lost: 2**63 was equal to the
    highest Int64 and the one below it."""
    top = 2**63 - 1
    df = pl.DataFrame({"Name": ["a", "b", "c"], "Code": [top, top - 1, 1]})
    beyond = str(2**63)
    assert names(flt(act, df, ("Code", "=", beyond))) == []
    assert names(flt(act, df, ("Code", "!=", beyond))) == ["a", "b", "c"]
    assert names(flt(act, df, ("Code", "<", beyond))) == ["a", "b", "c"]
    assert names(flt(act, df, ("Code", ">", beyond))) == []
    assert names(flt(act, df, ("Code", ">", "-" + beyond))) == ["a", "b", "c"]
    assert names(flt(act, df, ("Code", ">=", f"{top - 1}.5"))) == ["a"]  # decimal places beyond a float's
    assert names(flt(act, df, ("Code", "<", "1e400"))) == ["a", "b", "c"]
    unsigned = df.with_columns(pl.Series("Code", [2**64 - 1, 2**64 - 2, 1], dtype=pl.UInt64))
    assert names(flt(act, unsigned, ("Code", "=", str(2**64)))) == []
    assert names(flt(act, unsigned, ("Code", "<", str(2**64)))) == ["a", "b", "c"]
    wide = 150000000000000000000000000000000000000  # beyond the 38 digits of an exact decimal
    huge = df.with_columns(pl.Series("Code", [wide + 1, wide, -wide], dtype=pl.Int128))
    assert names(flt(act, huge, ("Code", "<", "2.5"))) == ["c"]
    assert names(flt(act, huge, ("Code", ">", f"{wide}.5"))) == ["a"]
    assert names(flt(act, huge, ("Code", "=", f"{wide}.5"))) == []
    assert names(flt(act, huge, ("Code", "<=", f"-{wide}.5"))) == []


def test_typed_values_for_exact_decimals(act):
    ids = [D("12345678901234567890123"), D("12345678901234567890124"), D("5"), None]
    amounts = [D("12345678901234.5678"), D("12345678901234.5679"), D("1.10"), None]
    df = pl.DataFrame(
        {
            "Name": ["a", "b", "c", "d"],
            "ID": pl.Series(ids, dtype=pl.Decimal(30, 0)),
            "Amount": pl.Series(amounts, dtype=pl.Decimal(18, 4)),
        }
    )
    assert names(flt(act, df, ("ID", "=", "12345678901234567890124"))) == ["b"]
    assert names(flt(act, df, ("ID", "in", "12345678901234567890123; 5"))) == ["a", "c"]
    assert names(flt(act, df, ("Amount", "=", "12.345.678.901.234,5679"))) == ["b"]
    assert names(flt(act, df, ("Amount", "in", "1,1; 2"))) == ["c"]
    assert names(flt(act, df, ("Amount", "not_in", "1.1"))) == ["a", "b", "d"]
    assert names(flt(act, df, ("Amount", "<", "1e14"))) == ["a", "b", "c"]
    filled = act("rows.fill", df, {"columns": ["ID", "Amount"], "method": "value", "value": "0,005"})
    assert isinstance(filled.schema["Amount"], pl.Decimal) and filled["Amount"][3] == D("0.005")
    assert filled["Amount"][0] == D("12345678901234.5678")


FORTY = "1234567890123456789012345678901234567890"  # more digits than an exact decimal holds
TINY = "0," + "0" * 39 + "1"  # 40 decimal places


@pytest.fixture
def decimals():
    ids = [D("12345678901234567890123"), D("12345678901234567890124"), D(-5), None]
    return pl.DataFrame(
        {
            "Name": ["a", "b", "c", "d"],
            "ID": pl.Series(ids, dtype=pl.Decimal(30, 0)),
            "Small": pl.Series([D("1.50"), D("0.00"), D("-2.25"), None], dtype=pl.Decimal(10, 2)),
            "Max": pl.Series([D("9" * 38), D("0"), D("-" + "9" * 38), None], dtype=pl.Decimal(38, 0)),
        }
    )


@pytest.mark.parametrize(
    ("column", "value", "expected"),
    [
        ("ID", FORTY, {"=": [], "!=": "abcd", ">": [], ">=": [], "<": "abc", "<=": "abc"}),
        ("ID", "-" + FORTY, {"=": [], "!=": "abcd", ">": "abc", ">=": "abc", "<": [], "<=": []}),
        ("Small", TINY, {"=": [], "!=": "abcd", ">": "a", ">=": "a", "<": "bc", "<=": "bc"}),
        ("Small", "-" + TINY, {"=": [], "!=": "abcd", ">": "ab", ">=": "ab", "<": "c", "<=": "c"}),
        ("Small", "1,505", {"=": [], "!=": "abcd", ">": [], ">=": [], "<": "abc", "<=": "abc"}),
        ("Small", "1,5" + "0" * 40, {"=": "a", "!=": "bcd", ">": [], ">=": "a", "<": "bc", "<=": "abc"}),
        ("Max", "9" * 38 + ",5", {"=": [], "!=": "abcd", ">": [], ">=": [], "<": "abc", "<=": "abc"}),
        ("Max", "-" + "9" * 38 + ",5", {"=": [], "!=": "abcd", ">": "abc", ">=": "abc", "<": [], "<=": []}),
        ("Max", "9" * 38, {"=": "a", "!=": "bcd", ">": [], ">=": "a", "<": "bc", "<=": "abc"}),
        ("ID", "12345678901234567890123", {"=": "a", "!=": "bcd", ">": "b", ">=": "ab", "<": "c", "<=": "ac"}),
    ],
)
def test_typed_values_with_more_digits_than_exact_decimals_hold(act, decimals, column, value, expected):
    for operator, rows in expected.items():
        assert names(flt(act, decimals, (column, operator, value))) == list(rows), operator


def test_lists_with_more_digits_than_exact_decimals_hold(act, decimals):
    assert names(flt(act, decimals, ("ID", "in", f"{FORTY}; -5"))) == ["c"]
    assert names(flt(act, decimals, ("ID", "not_in", f"{FORTY}; -5"))) == ["a", "b", "d"]
    assert names(flt(act, decimals, ("Small", "in", f"{TINY}; 1,505; 1,5{'0' * 40}"))) == ["a"]
    assert names(flt(act, decimals, ("Small", "in", TINY))) == []
    assert names(flt(act, decimals, ("Small", "not_in", TINY))) == ["a", "b", "c", "d"]
    assert names(flt(act, decimals, ("Max", "in", f"{'9' * 38}; {'9' * 39}"))) == ["a"]


@pytest.mark.parametrize(("column", "value"), [("ID", FORTY), ("Small", TINY), ("Small", "1" * 37)])
def test_fill_with_more_digits_than_exact_decimals_hold(act, decimals, column, value):
    message = rf"^'{value}' has too many digits for column '{column}': an exact decimal holds 38, decimal places"
    with pytest.raises(ActionError, match=message + " included$"):
        act("rows.fill", decimals, {"columns": [column], "method": "value", "value": value})


def test_fill_with_more_decimal_places_than_the_values_of_the_column_allow(act):
    """The column gets the decimal places of the value: 123.45 with 37 of them would have 40
    digits. Before, Polars stopped with "conversion from decimal[10,2] to decimal[38,37] failed"."""
    df = pl.DataFrame({"d": pl.Series([D("1.5"), None, D("-123.45")], dtype=pl.Decimal(10, 2))})
    for places in (37, 36):
        value = "0," + "1" * places
        message = rf"^'{value}' has too many decimal places for the values of column 'd' \(e\.g\. -123\.45\): an exact"
        with pytest.raises(ActionError, match=message + " decimal holds 38 digits, decimal places included$"):
            act("rows.fill", df, {"columns": ["d"], "method": "value", "value": value})
    filled = act("rows.fill", df, {"columns": ["d"], "method": "value", "value": "0," + "1" * 35})  # 3 + 35 digits fit
    assert filled["d"].to_list() == [D("1.5"), D("0." + "1" * 35), D("-123.45")]
    empty = pl.DataFrame({"d": pl.Series([None], dtype=pl.Decimal(10, 2))})
    assert act("rows.fill", empty, {"columns": ["d"], "method": "value", "value": "0," + "1" * 37})["d"][0] == D("0." + "1" * 37)


def test_filling_exact_decimals_keeps_their_type(act):
    """Polars made a filled column of exact decimals one of 38 digits: a decimal(10, 2) filled with 0
    became a decimal(38, 2), with -0,00001 a decimal(38, 5), and an ID of decimal(30, 0) a
    decimal(38, 0); a SQLite export then wrote text where it wrote numbers, and a new SQL Server
    table got decimal(38, 2). The column keeps its type when the value fits it, and gets only the
    decimal places and the digits before the point that the value needs."""
    df = pl.DataFrame(
        {
            "Small": pl.Series([D("1.50"), None, D("-12345678.99")], dtype=pl.Decimal(10, 2)),
            "ID": pl.Series([D("12345678901234567890123"), None, D("5")], dtype=pl.Decimal(30, 0)),
        }
    )
    filled = act("rows.fill", df, {"columns": ["Small", "ID"], "method": "value", "value": "0"})
    assert filled.schema == df.schema
    assert filled.rows() == [(D("1.50"), D("12345678901234567890123")), (D("0.00"), D("0")), (D("-12345678.99"), D("5"))]
    tiny = act("rows.fill", df, {"columns": ["Small", "ID"], "method": "value", "value": "-0,00001"})
    assert tiny.schema == {"Small": pl.Decimal(13, 5), "ID": pl.Decimal(35, 5)}
    assert tiny["Small"].to_list() == [D("1.5"), D("-0.00001"), D("-12345678.99")] and tiny["ID"][1] == D("-0.00001")
    big = act("rows.fill", df, {"columns": ["Small"], "method": "value", "value": "123.456.789.012,5"})
    assert big.schema["Small"] == pl.Decimal(14, 2) and big["Small"].to_list() == [D("1.5"), D("123456789012.5"), D("-12345678.99")]
    wide = pl.DataFrame({"Max": pl.Series([D("5"), None], dtype=pl.Decimal(38, 0))})
    assert act("rows.fill", wide, {"columns": ["Max"], "method": "value", "value": "0,5"}).schema["Max"] == pl.Decimal(38, 1)


@pytest.mark.parametrize("value", ["NaN", "inf", "-Infinity"])
def test_filling_exact_decimals_with_nan_or_infinity_says_why_it_cant(act, value):
    """Polars made the column decimal numbers (Float64) without a word: an exact decimal holds no
    NaN and no infinity. With no empty cell nothing changes, as with other values."""
    df = pl.DataFrame({"d": pl.Series([D("1.50"), None], dtype=pl.Decimal(10, 2))})
    message = rf"^'{value}' doesn't fit column 'd': an exact decimal holds no NaN or infinity \(a decimal number does\)$"
    with pytest.raises(ActionError, match=message):
        act("rows.fill", df, {"columns": ["d"], "method": "value", "value": value})
    full = df.drop_nulls()
    assert act("rows.fill", full, {"columns": ["d"], "method": "value", "value": value}).equals(full)


def test_fill_exact_decimals_with_long_values_that_fit(act, decimals):
    filled = act("rows.fill", decimals, {"columns": ["ID", "Small"], "method": "value", "value": "1" * 36})
    assert filled["ID"].to_list()[3] == D("1" * 36) and filled["Small"].to_list()[3] == D("1" * 36)
    places = act("rows.fill", decimals, {"columns": ["Small"], "method": "value", "value": "0," + "0" * 35 + "1"})
    assert places["Small"].to_list() == [D("1.5"), D("0"), D("-2.25"), D("1e-36")]


def test_typed_date_times(act):
    stamps = [dt.datetime(2025, 12, 31, 8, 30), dt.datetime(1945, 1, 1, 8, 30), None]
    df = pl.DataFrame({"Name": ["a", "b", "c"], "At": stamps})
    assert names(flt(act, df, ("At", "=", "31.12.25 08:30"))) == ["a"]
    assert names(flt(act, df, ("At", "<", "01.01.46 00:00:00"))) == ["b"]
    filled = act("rows.fill", df, {"columns": ["At"], "method": "value", "value": "1.2.26 9:15"})
    assert filled["At"][2] == dt.datetime(2026, 2, 1, 9, 15)
    with pytest.raises(ActionError, match=r"^'soon' is not a date-time \(column 'At'\); use e\.g\. 31\.12\.2025 08:30"):
        flt(act, df, ("At", "=", "soon"))


def test_typed_times(act):
    """Before, a time stayed text: Polars stopped with "cannot compare 'date/datetime/time' to a
    string value"."""
    df = pl.DataFrame({"Name": ["a", "b", "c", "d"], "Start": [dt.time(8), dt.time(8, 0, 0, 500_000), dt.time(17, 30), None]})
    assert names(flt(act, df, ("Start", "=", "08:00:00"))) == ["a"]
    assert names(flt(act, df, ("Start", "=", "8:00"))) == ["a"]
    assert names(flt(act, df, ("Start", "=", " 08:00:00.5 "))) == ["b"]
    assert names(flt(act, df, ("Start", "!=", "08:00"))) == ["b", "c", "d"]
    assert names(flt(act, df, ("Start", ">", "08:00"))) == ["b", "c"]
    assert names(flt(act, df, ("Start", "<=", "08:00:00.500"))) == ["a", "b"]
    assert names(flt(act, df, ("Start", "in", "17:30; 08:00:00"))) == ["a", "c"]
    assert names(flt(act, df, ("Start", "not_in", "17:30; 08:00:00"))) == ["b", "d"]
    assert act("rows.fill", df, {"columns": ["Start"], "method": "value", "value": "6:45"})["Start"][3] == dt.time(6, 45)


def test_typed_times_keep_their_nanoseconds(act):
    """A time with nanoseconds (from a Parquet file or a formula) and a typed one: Python's time
    has microseconds, so 08:00:00.000000001 was 08:00:00."""
    eight = 8 * 3600 * 10**9  # in nanoseconds
    df = pl.DataFrame({"Name": list("abcd"), "Start": pl.Series([eight, eight + 1, eight + 1000, None]).cast(pl.Time)})
    assert names(flt(act, df, ("Start", "=", "08:00:00.000000001"))) == ["b"]
    assert names(flt(act, df, ("Start", "!=", "08:00:00.000000001"))) == ["a", "c", "d"]
    assert names(flt(act, df, ("Start", ">", "08:00:00.000000001"))) == ["c"]
    assert names(flt(act, df, ("Start", "<=", "08:00:00.000000999"))) == ["a", "b"]
    assert names(flt(act, df, ("Start", "in", "08:00:00.000000001; 08:00:00.000001"))) == ["b", "c"]
    assert names(flt(act, df, ("Start", "not_in", "08:00:00.000000001"))) == ["a", "c", "d"]
    filled = act("rows.fill", df, {"columns": ["Start"], "method": "value", "value": "08:00:00.000000002"})
    assert filled.schema["Start"] == pl.Time and filled["Start"].to_physical().to_list() == [eight, eight + 1, eight + 1000, eight + 2]


def test_typed_date_times_keep_their_nanoseconds(act):
    """A date-time with nanoseconds (Parquet files of other programs often have them) and a typed
    one: Polars compared it with Python's date-time in microseconds, so 08:30:00 found
    08:30:00.000000001 too, and a fill made the whole column microseconds."""
    start = dt.datetime(2025, 1, 1, 8, 30)
    stamps = pl.Series([start] * 3 + [None], dtype=pl.Datetime("ns")) + pl.Series([0, 1, 1000, 0], dtype=pl.Duration("ns"))
    df = pl.DataFrame({"Name": list("abcd"), "At": stamps})
    assert names(flt(act, df, ("At", "=", "2025-01-01 08:30:00"))) == ["a"]
    assert names(flt(act, df, ("At", "=", "01.01.2025 08:30"))) == ["a"]
    assert names(flt(act, df, ("At", "=", "2025-01-01 08:30:00.000000001"))) == ["b"]
    assert names(flt(act, df, ("At", "!=", "2025-01-01 08:30:00"))) == ["b", "c", "d"]
    assert names(flt(act, df, ("At", ">", "2025-01-01 08:30"))) == ["b", "c"]
    assert names(flt(act, df, ("At", "<=", "2025-01-01 08:30:00.000000999"))) == ["a", "b"]
    assert names(flt(act, df, ("At", "in", "2025-01-01 08:30:00.000000001; 2025-01-01 08:30:00.000001"))) == ["b", "c"]
    assert names(flt(act, df, ("At", "not_in", "2025-01-01 08:30:00"))) == ["b", "c", "d"]
    assert names(flt(act, df, ("At", "<", "today"))) == ["a", "b", "c"]
    filled = act("rows.fill", df, {"columns": ["At"], "method": "value", "value": "2025-01-01 08:30:00.000000002"})
    first = stamps.to_physical()[0]
    assert filled.schema["At"] == pl.Datetime("ns") and filled["At"].to_physical().to_list() == [first, first + 1, first + 1000, first + 2]
    now = act("rows.fill", df, {"columns": ["At"], "method": "value", "value": "now"})["At"]
    assert now.dtype == pl.Datetime("ns") and now.to_physical().to_list()[:3] == [first, first + 1, first + 1000]


def test_typed_date_times_with_a_time_zone_are_its_local_time(act):
    """As the grid shows them (Parquet files can have such columns). Before, Polars stopped with
    "could not evaluate comparison between series 'At' of dtype: Datetime('ns', 'Europe/Berlin') and ..."."""
    utc = pl.Series([dt.datetime(2025, 1, 1, 7, 30)] * 3 + [None], dtype=pl.Datetime("ns")).dt.replace_time_zone("UTC")
    utc = utc + pl.Series([0, 1, 3600 * 10**9, 0], dtype=pl.Duration("ns"))  # 07:30, a nanosecond later, 08:30
    df = pl.DataFrame({"Name": list("abcd"), "Berlin": utc.dt.convert_time_zone("Europe/Berlin"), "UTC": utc.dt.cast_time_unit("us")})
    assert names(flt(act, df, ("Berlin", "=", "2025-01-01 08:30"))) == ["a"]  # 07:30 in UTC
    assert names(flt(act, df, ("UTC", "=", "01.01.2025 08:30"))) == ["c"]
    assert names(flt(act, df, ("Berlin", "=", "2025-01-01 08:30:00.000000001"))) == ["b"]
    assert names(flt(act, df, ("Berlin", "!=", "2025-01-01 08:30"))) == ["b", "c", "d"]
    assert names(flt(act, df, ("Berlin", ">", "2025-01-01 08:30"))) == ["b", "c"]
    assert names(flt(act, df, ("Berlin", "<", "2025-01-01 09:30"))) == ["a", "b"]
    assert names(flt(act, df, ("Berlin", "in", "2025-01-01 09:30; 2025-01-01 08:30"))) == ["a", "c"]
    assert names(flt(act, df, ("Berlin", "not_in", "2025-01-01 09:30"))) == ["a", "b", "d"]
    assert names(flt(act, df, ("UTC", "in", "2025-03-30 02:30; 2025-10-26 02:30"))) == []  # no clock changes in UTC
    filled = act("rows.fill", df, {"columns": ["Berlin", "UTC"], "method": "value", "value": "2025-07-01 08:30:00.000000002"})
    # the column of microseconds holds nanoseconds for the 2 below them, which it lost before
    assert filled.schema["Berlin"] == pl.Datetime("ns", "Europe/Berlin") and filled.schema["UTC"] == pl.Datetime("ns", "UTC")
    summer = int(dt.datetime(2025, 7, 1, 6, 30, tzinfo=dt.UTC).timestamp()) * 10**9  # 08:30 in Berlin
    assert filled["Berlin"].to_physical()[3] == summer + 2 and filled["UTC"].to_physical()[3] == summer + 2 * 3600 * 10**9 + 2
    assert filled["UTC"].to_physical()[:3].to_list() == [v * 1000 for v in df["UTC"].to_physical()[:3]]


@pytest.mark.parametrize("operator", ["=", ">=", "in", "not_in", "fill"])
@pytest.mark.parametrize(
    ("value", "happens"),
    [("2025-03-30 02:30", "doesn't happen"), ("2025-03-30 02:59:59.999999999", "doesn't happen"), ("26.10.2025 02:00", "happens twice")],
)
def test_a_typed_time_that_a_clock_change_skips_or_repeats_says_so(act, operator, value, happens):
    df = pl.DataFrame({"At": pl.Series([dt.datetime(2025, 1, 1)], dtype=pl.Datetime("ns")).dt.replace_time_zone("Europe/Berlin")})
    change = "skips" if happens == "doesn't happen" else "repeats"
    message = rf"^'{value}' {happens} in the time zone of column 'At' \(Europe/Berlin\): a clock change {change} it$"
    with pytest.raises(ActionError, match=message):
        if operator == "fill":
            act("rows.fill", df, {"columns": ["At"], "method": "value", "value": value})
        else:
            flt(act, df, ("At", operator, f"2025-01-01; {value}" if "in" in operator else value))


@pytest.mark.parametrize("zone", [None, "UTC", "Europe/Berlin"])
def test_typed_date_times_beyond_nanoseconds_stay_what_they_are(act, zone):
    """Nanoseconds reach only from 1677 to 2262: 31.12.9999 23:59:59 became 1816-03-30 05:56:07
    without a word, and 31.12.9999 stopped with "conversion from `date` to `datetime[ns]` failed".
    Such a value stays in microseconds, in which Polars then compares, as in 0.6.2."""
    stamps = pl.Series([dt.datetime(2024, 1, 1), None, dt.datetime(2025, 6, 30, 12)], dtype=pl.Datetime("ns"))
    df = pl.DataFrame({"Name": list("abc"), "At": stamps.dt.replace_time_zone(zone)})
    for value in ("31.12.9999 23:59:59", "31.12.9999", "2300-01-01", "2262-04-12 00:00", "2262-04-11 23:47:16.8547759"):
        assert names(flt(act, df, ("At", "<", value))) == ["a", "c"], value
        assert names(flt(act, df, ("At", ">=", value))) == [], value
        assert names(flt(act, df, ("At", "!=", value))) == ["a", "b", "c"], value
    for value in ("01.01.1600 00:00", "0001-01-02", "1677-09-21 00:00"):  # 0001-01-01 in Berlin is the year 0 in UTC
        assert names(flt(act, df, ("At", ">", value))) == ["a", "c"], value
        assert names(flt(act, df, ("At", "<=", value))) == [], value
    assert names(flt(act, df, ("At", "in", "31.12.9999 23:59:59; 01.01.2024 00:00"))) == ["a"]
    assert names(flt(act, df, ("At", "not_in", "01.01.2024; 01.01.1600"))) == ["b", "c"]
    assert names(flt(act, df, ("At", "in", "31.12.9999; 01.01.1600"))) == []
    for value, cell in [("31.12.9999 23:59:59", dt.datetime(9999, 12, 31, 23, 59, 59)), ("01.01.1600", dt.datetime(1600, 1, 1))]:
        filled = act("rows.fill", df, {"columns": ["At"], "method": "value", "value": value})["At"]
        assert filled.dtype == pl.Datetime("us", zone)  # as in 0.6.2
        assert filled.dt.replace_time_zone(None).to_list() == [dt.datetime(2024, 1, 1), cell, dt.datetime(2025, 6, 30, 12)]
    millis = act("rows.fill", df.with_columns(pl.col("At").dt.cast_time_unit("ms")), {"columns": ["At"], "method": "value", "value": "31.12.9999"})
    assert millis.schema["At"] == pl.Datetime("ms", zone) and millis["At"].dt.replace_time_zone(None)[1] == dt.datetime(9999, 12, 31)


@pytest.mark.parametrize("zone", [None, "UTC", "America/New_York"])
def test_a_date_time_beyond_nanoseconds_is_compared_without_converting_the_column(act, zone):
    """Such a value was a Series of one value: Polars made all values of the nanosecond column
    microseconds to compare them with it, and Filter rows took up to 8 times as long as in 0.6.2.
    Polars now plans the condition as for 0.6.2's Python date-time: no value of the column reaches it.
    In New York the last that Tafl takes in is 18:59:59 (23:59:59 is in the year 10000 in UTC)."""
    from tafl.plugins.rows import _condition

    last, hour = ("31.12.9999 18:59:59", 18) if zone == "America/New_York" else ("31.12.9999 23:59:59", 23)
    stamps = pl.Series([dt.datetime(2024, 1, 1), None, dt.datetime(2025, 6, 30, 12)], dtype=pl.Datetime("ns"))
    df = pl.DataFrame({"Name": list("abc"), "At": stamps.dt.replace_time_zone(zone)})
    far = SimpleNamespace(column="At", operator="<", value=last)
    mask = pl.all_horizontal([_condition(df, far, False)]).fill_null(False)  # as Filter rows makes it
    python = pl.all_horizontal([pl.col("At") < dt.datetime(9999, 12, 31, hour, 59, 59)]).fill_null(False)
    naive = df.with_columns(pl.col("At").dt.replace_time_zone(None))
    assert df.lazy().filter(mask).explain() == naive.lazy().filter(python).explain()
    assert names(flt(act, df, ("At", "<", last))) == ["a", "c"]
    assert names(flt(act, df, ("At", "<=", last))) == ["a", "c"]
    assert names(flt(act, df, ("At", "=", last))) == []
    assert names(flt(act, df, ("At", "!=", last))) == ["a", "b", "c"]
    assert names(flt(act, df, ("At", ">", last))) == []
    assert names(flt(act, df, ("At", "<", last), ("At", ">", "01.01.1600"), keep="remove")) == ["b"]


@pytest.mark.parametrize("zone", ["Europe/Berlin", "America/New_York"])
def test_filling_with_a_date_time_beyond_nanoseconds_keeps_the_typed_time(act, zone):
    """In the column's time zone, as Polars and the grid show it: Python's rules have summer time
    in 2300 there, Polars' don't, so 12:00 would become 13:00 through a Python date-time. And
    31.12.9999 23:59:59 in New York is in the year 10000 in UTC, which a Python date-time can't be:
    the last that Tafl takes in there is 18:59:59 (see test_a_typed_date_time_counts_by_its_moment_in_utc_too)."""
    stamps = pl.Series([dt.datetime(2025, 1, 1), None], dtype=pl.Datetime("ns")).dt.replace_time_zone(zone)
    hour = 18 if zone == "America/New_York" else 23
    for value, cell in [("01.07.2300 12:00", dt.datetime(2300, 7, 1, 12)), (f"31.12.9999 {hour}:59:59", dt.datetime(9999, 12, 31, hour, 59, 59))]:
        filled = act("rows.fill", pl.DataFrame({"At": stamps}), {"columns": ["At"], "method": "value", "value": value})["At"]
        assert filled.dtype == pl.Datetime("us", zone)
        assert filled.dt.replace_time_zone(None).to_list() == [dt.datetime(2025, 1, 1), cell], value


@pytest.mark.parametrize("zone", [None, "Europe/Berlin"])
def test_filling_nanoseconds_with_a_date_time_beyond_them_says_which_would_change(act, zone):
    """With such a value the column holds microseconds, which cut its nanoseconds."""
    stamps = pl.Series([dt.datetime(2025, 6, 30, 12), None], dtype=pl.Datetime("ns")) + pl.Series([1, 0], dtype=pl.Duration("ns"))
    df = pl.DataFrame({"At": stamps.dt.replace_time_zone(zone)})
    message = r"^'31\.12\.9999' doesn't fit column 'At': nanoseconds reach only from 1677 to 2262, so with it the column holds"
    cut = r"\(e\.g\. 2025-06-30 12:00:00\.000000001 would become 2025-06-30 12:00:00\)$"
    with pytest.raises(ActionError, match=message + " microseconds, but it has values with nanoseconds " + cut):
        act("rows.fill", df, {"columns": ["At"], "method": "value", "value": "31.12.9999"})
    near = act("rows.fill", df, {"columns": ["At"], "method": "value", "value": "31.12.2261"})["At"]  # the nanoseconds stay
    assert near.dtype == pl.Datetime("ns", zone) and near.to_physical()[0] == df["At"].to_physical()[0]


LOWEST, HIGHEST = -(2**63), 2**63 - 1  # nanoseconds hold 1677-09-21 00:12:43.145224192 to 2262-04-11 23:47:16.854775807 (UTC)


def local_text(moment: int, zone: str | None) -> str:
    """The local time of a moment (nanoseconds since 1970 in UTC) in a time zone, typed with all
    its digits, worked out with Python's zoneinfo and whole numbers, not with Polars."""
    micros, below = divmod(moment, 1000)
    local = dt.datetime(1970, 1, 1, tzinfo=dt.UTC) + dt.timedelta(microseconds=micros)
    if zone is not None:
        local = local.astimezone(ZoneInfo(zone))
    return f"{local:%Y-%m-%d %H:%M:%S}.{local.microsecond:06d}{below:03d}"


def nanosecond_stamps(moments: list[int | None], zone: str | None) -> pl.Series:
    """Date-times in nanoseconds of these moments, in a time zone, or without one (the time in UTC)."""
    utc = pl.Series(moments, dtype=pl.Int64).cast(pl.Datetime("ns", "UTC"))
    return utc.dt.replace_time_zone(None) if zone is None else utc.dt.convert_time_zone(zone)


@pytest.mark.parametrize(
    ("zone", "moment", "text"),
    [
        # Python has the standard time of Lord Howe there, Polars (and so Tafl) its summer time
        ("Australia/Lord_Howe", HIGHEST - 35_236_854_775_000, "2262-04-12 01:00:00.000000807"),
        ("Asia/Tokyo", HIGHEST - 10**12, None),  # zones without summer time: Python agrees with Polars
        ("Pacific/Kiritimati", HIGHEST - 3_600 * 10**9 - 1, None),
        ("Australia/Brisbane", HIGHEST - 10**12 + 999, None),
        ("America/New_York", LOWEST + 10**12 + 5, None),  # in 1677 its local mean time: 1677-09-20 19:33:21.145224197
        ("America/Los_Angeles", LOWEST + 60 * 10**9 + 7, None),
        ("Asia/Tokyo", LOWEST + 10**12 + 5, None),  # the moment and its local time are both inside: as before
        ("Europe/Berlin", LOWEST + 10**12 + 999, None),
    ],
)
def test_a_typed_date_time_near_the_ends_of_nanoseconds_is_the_moment_of_its_local_time(act, zone, moment, text):
    """In a zone east of UTC the local time can be after 2262-04-11 23:47:16.854775807 while the
    moment is before it, in a zone west of UTC before 1677-09-21 00:12:43.145224192. Polars read
    such a text in nanoseconds as a time of the other end, in the zone's old local mean time: the
    moment was 23 min 40 s off in Lord Howe, 3 min 58 s in New York, without a word."""
    df = pl.DataFrame({"Name": list("abcd"), "At": nanosecond_stamps([moment, moment - 1, moment + 1, None], zone)})
    text = text or local_text(moment, zone)
    assert names(flt(act, df, ("At", "=", text))) == ["a"]
    assert names(flt(act, df, ("At", "<", text))) == ["b"]
    assert names(flt(act, df, ("At", ">=", text))) == ["a", "c"]
    assert names(flt(act, df, ("At", "in", f"2025-01-01; {text}"))) == ["a"]
    filled = act("rows.fill", df, {"columns": ["At"], "method": "value", "value": text})["At"]
    assert filled.dtype == pl.Datetime("ns", zone) and filled.to_physical().to_list() == [moment, moment - 1, moment + 1, moment]


@pytest.mark.parametrize("zone", [None, "UTC", "Asia/Tokyo"])
@pytest.mark.parametrize("moment", [LOWEST, LOWEST + 1, LOWEST + 808, LOWEST + 999, HIGHEST, HIGHEST - 807, HIGHEST - 999])
def test_a_typed_date_time_less_than_a_microsecond_inside_nanoseconds_is_in_nanoseconds(act, zone, moment):
    """The microsecond at each end of nanoseconds counted as beyond them: Fill empty values made
    the column microseconds, or stopped when one of its values had digits below a microsecond
    ("doesn't fit column 'At': nanoseconds reach only from 1677 to 2262"), and Filter rows compared
    in microseconds, so that 1677-09-21 00:12:43.145225 equaled 00:12:43.145225001 too."""
    other = moment + 1 if moment < HIGHEST else moment - 1
    df = pl.DataFrame({"Name": list("abc"), "At": nanosecond_stamps([moment, other, None], zone)})
    for text in {local_text(moment, zone), local_text(moment, zone).rstrip("0")}:  # 1677-09-21 00:12:43.145225 too
        assert names(flt(act, df, ("At", "=", text))) == ["a"], text
        assert names(flt(act, df, ("At", "!=", text))) == ["b", "c"], text
        assert names(flt(act, df, ("At", "<", text))) == ([] if other > moment else ["b"]), text
        assert names(flt(act, df, ("At", ">", text))) == (["b"] if other > moment else []), text
        assert names(flt(act, df, ("At", "in", text))) == ["a"], text
        filled = act("rows.fill", df, {"columns": ["At"], "method": "value", "value": text})["At"]
        assert filled.dtype == pl.Datetime("ns", zone) and filled.to_physical().to_list() == [moment, other, moment], text


def test_a_typed_date_time_just_beyond_nanoseconds_is_beyond_all_of_them(act):
    """2262-04-11 23:47:16.854775808 is in the microsecond of the last nanosecond: Polars compared
    in microseconds, so that it equaled the values of that microsecond, and a fill cut it to
    2262-04-11 23:47:16.854775 without a word."""
    df = pl.DataFrame({"Name": list("abcde"), "At": nanosecond_stamps([HIGHEST, HIGHEST - 807, LOWEST, LOWEST + 808, None], None)})
    for value, lower in [("2262-04-11 23:47:16.854775808", "abcd"), ("2262-04-11 23:47:16.8547759", "abcd"), ("1677-09-21 00:12:43.145224191", "")]:
        assert names(flt(act, df, ("At", "=", value))) == [], value
        assert names(flt(act, df, ("At", "!=", value))) == ["a", "b", "c", "d", "e"], value
        assert names(flt(act, df, ("At", "<", value))) == list(lower), value
        assert names(flt(act, df, ("At", ">=", value))) == [c for c in "abcd" if c not in lower], value
        assert names(flt(act, df, ("At", "in", value))) == [], value
        with pytest.raises(ActionError, match=r"its digits below a microsecond need nanoseconds, which reach only from 1677 to 2262$"):
            act("rows.fill", df.filter(pl.col("Name") == "e"), {"columns": ["At"], "method": "value", "value": value})


def nanoseconds_of(local: dt.datetime, zone: str | None) -> int:
    """The moment of a local time in nanoseconds since 1970 in UTC, with Python's zoneinfo and
    whole numbers (a time without a zone: as if it were UTC, as Polars keeps it)."""
    if local.tzinfo is None:
        local = local.replace(tzinfo=dt.UTC if zone is None else ZoneInfo(zone))
    delta = local - dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
    return (delta.days * 86_400 + delta.seconds) * 10**9 + delta.microseconds * 1000


def stamps_in(moments: list[int | None], unit: str, zone: str | None) -> pl.Series:
    """Date-times of these moments (nanoseconds since 1970 in UTC) in ``unit``, which holds them."""
    size = {"ms": 10**6, "us": 10**3, "ns": 1}[unit]
    numbers = pl.Series([None if m is None else m // size for m in moments], dtype=pl.Int64)
    return numbers.cast(pl.Datetime(unit)) if zone is None else numbers.cast(pl.Datetime(unit, "UTC")).dt.convert_time_zone(zone)


def matching(cells: list[int | None], operator: str, value: int) -> list[str]:
    """The names of the rows (a, b, c, ...) whose cell an operator keeps, worked out with Python."""
    keep = {"=": "__eq__", "!=": "__ne__", "<": "__lt__", "<=": "__le__", ">": "__gt__", ">=": "__ge__"}[operator]
    return [chr(97 + i) for i, cell in enumerate(cells) if (cell is None and operator == "!=") or (cell is not None and getattr(cell, keep)(value))]


@pytest.mark.parametrize("zone", [None, "Europe/Berlin"])
@pytest.mark.parametrize("day", [dt.datetime(2025, 1, 1, 8, 30), dt.datetime(1960, 7, 1, 8, 30)], ids=["2025", "1960"])
@pytest.mark.parametrize(("unit", "fraction"), [("ms", "0005"), ("ms", "000000001"), ("ms", "9999999"), ("us", "0000005"), ("us", "000000999")])
def test_a_typed_date_time_with_digits_below_the_unit_of_its_column_is_compared_exactly(act, zone, day, unit, fraction):
    """Polars left out the digits that the column's unit doesn't hold: in a column of milliseconds
    08:30:00.0005 equaled 08:30:00 and was neither greater nor less. It is between two values of
    the column, and Fill empty values makes the unit finer, so that it keeps its digits."""
    size = {"ms": 10**6, "us": 10**3}[unit]
    typed = nanoseconds_of(day, zone) + int(fraction.ljust(9, "0"))
    below = typed // size * size  # the value of the column below it
    cells = [below - size, below, below + size, None]
    df = pl.DataFrame({"Name": list("abcd"), "At": stamps_in(cells, unit, zone)})
    text = f"{day:%Y-%m-%d %H:%M:%S}.{fraction}"
    for operator in ("=", "!=", "<", "<=", ">", ">="):
        assert names(flt(act, df, ("At", operator, text))) == matching(cells, operator, typed), operator
    assert names(flt(act, df, ("At", "in", f"{text}; {day:%Y-%m-%d %H:%M}"))) == matching(cells, "=", nanoseconds_of(day, zone))
    assert names(flt(act, df, ("At", "not_in", text))) == ["a", "b", "c", "d"]
    finer = "ns" if typed % 1000 else "us"
    filled = act("rows.fill", df, {"columns": ["At"], "method": "value", "value": text})["At"]
    assert filled.dtype == pl.Datetime(finer, zone)  # Polars wrote the value below it
    assert filled.to_physical().to_list() == [m // {"us": 1000, "ns": 1}[finer] for m in cells[:3] + [typed]]


def test_a_typed_time_or_date_time_with_digits_below_a_nanosecond_is_compared_exactly(act):
    """No column holds them: Polars left them out, so 08:00:00.0000000005 equaled 08:00:00."""
    eight = 8 * 3600 * 10**9
    times = pl.DataFrame({"Name": list("abc"), "Start": pl.Series([eight, eight + 1, None]).cast(pl.Time)})
    stamps = pl.DataFrame({"Name": list("abc"), "At": stamps_in([eight, eight + 1, None], "ns", "Europe/Berlin")})
    for df, column, whole in [(times, "Start", "08:00:00"), (stamps, "At", "1970-01-01 09:00:00")]:  # 08:00 in UTC
        value = whole + ".0000000005"
        assert names(flt(act, df, (column, "=", value))) == []
        assert names(flt(act, df, (column, "!=", value))) == ["a", "b", "c"]
        assert names(flt(act, df, (column, "<", value))) == names(flt(act, df, (column, "<=", value))) == ["a"]
        assert names(flt(act, df, (column, ">", value))) == names(flt(act, df, (column, ">=", value))) == ["b"]
        assert names(flt(act, df, (column, "in", f"{value}; {whole}.000000001"))) == ["b"]
        assert names(flt(act, df, (column, "=", whole + ".0000000000"))) == ["a"]  # zeros below a nanosecond: as before
        kind = "times" if column == "Start" else "date-times"
        message = rf"^'{re.escape(value)}' doesn't fit column '{column}': {kind} hold no digits below a nanosecond$"
        with pytest.raises(ActionError, match=message):
            act("rows.fill", df, {"columns": [column], "method": "value", "value": value})


@pytest.mark.parametrize("unit", ["ms", "us"])
def test_a_date_time_parameter_with_digits_below_the_unit_of_its_column(act, unit):
    """A moment of this PC's clock, such as {Now}, has microseconds: in a column of milliseconds
    with a time zone Polars left them out, as for a typed date-time."""
    local = dt.datetime(2026, 7, 1, 10, 0, 0, 123_457)  # on this PC's clock
    moment = nanoseconds_of(local.astimezone(dt.UTC), None)
    value = DateTimeText(local.isoformat(sep=" "), local)
    size = {"ms": 10**6, "us": 10**3}[unit]
    below = moment // size * size
    cells = [below - size, below, below + size, None]
    df = pl.DataFrame({"Name": list("abcd"), "At": stamps_in(cells, unit, KIRITIMATI)})
    for operator in ("=", "!=", "<", ">="):
        assert names(flt(act, df, ("At", operator, value))) == matching(cells, operator, moment), operator
    filled = act("rows.fill", df, {"columns": ["At"], "method": "value", "value": value})["At"]
    assert filled.dtype == pl.Datetime("us", KIRITIMATI) and filled.to_physical()[3] == moment // 1000


@pytest.mark.parametrize(
    ("values", "value"),
    [
        (pl.Series([1, 2]), "1,5"),  # became decimal numbers
        (pl.Series([2**60 + 1, 1]), "0,5"),  # and lost the last digit
        (pl.Series([1, 2]), "99999999999999999999"),  # stopped: "doesn't fit column 'V'"
        (pl.Series([1, 2], dtype=pl.Int8), "300"),  # became Int16
        (pl.Series([2**64 - 1], dtype=pl.UInt64), "-1"),  # stopped: with numbers below 0 ...
        (pl.Series([D("1.50"), D("2.00")], dtype=pl.Decimal(10, 2)), "0,005"),  # got 3 decimal places
        (pl.Series([D("1.50")], dtype=pl.Decimal(38, 2)), "0," + "1" * 37),  # stopped: too many digits
        (pl.Series([0.1, 2.0], dtype=pl.Float32), "1,5"),  # became Float64
        (pl.Series([dt.time(8, 30)]), "08:30:00.0000000005"),  # stopped: no digits below a nanosecond
        (pl.Series([True, False]), "nein"),
        (pl.Series([dt.date(2025, 12, 31)]), "1.1.2026"),
    ],
)
def test_filling_a_column_without_empty_cells_leaves_it_as_it_is(act, values, value):
    """No cell gets the value, but Polars made the column the type of the value, and the checks of
    what it would change stopped the step. A value that the column's type can't take at all, such
    as 'abc' for numbers, still stops it: the setting is wrong."""
    df = pl.DataFrame({"V": values})
    filled = act("rows.fill", df, {"columns": ["V"], "method": "value", "value": value})
    assert filled.schema == df.schema and filled.equals(df)
    if values.dtype.is_numeric():
        with pytest.raises(ActionError, match=r"^'abc' is not a number \(column 'V'\)$"):
            act("rows.fill", df, {"columns": ["V"], "method": "value", "value": "abc"})


def test_filling_a_column_of_fixed_values_with_another_one_says_which_it_holds(act):
    """A column whose values come from a fixed list (an Enum, from a plugin) left its empty cells
    empty with any other value, without a word."""
    df = pl.DataFrame({"Size": pl.Series(["S", None, "M"], dtype=pl.Enum(["S", "M", "L"]))})
    filled = act("rows.fill", df, {"columns": ["Size"], "method": "value", "value": "L"})
    assert filled.schema == df.schema and filled["Size"].to_list() == ["S", "L", "M"]
    for value, frame in [("XL", df), (" L", df), ("XL", df.drop_nulls())]:  # also without empty cells: the setting is wrong
        with pytest.raises(ActionError, match=rf"^'{value}' doesn't fit column 'Size': it holds only these values: 'S', 'M', 'L'$"):
            act("rows.fill", frame, {"columns": ["Size"], "method": "value", "value": value})
    many = pl.DataFrame({"N": pl.Series([None], dtype=pl.Enum([f"v{i}" for i in range(12)]))})
    with pytest.raises(ActionError, match=r"'v0', 'v1', 'v2', 'v3', 'v4', 'v5', 'v6', 'v7', 'v8', 'v9' and 2 more$"):
        act("rows.fill", many, {"columns": ["N"], "method": "value", "value": "x"})


CATEGORY_VALUES = ["a", "b", None, "c", "a", "A", " ", "10", "9"]
IN_ORDER = (">", ">=", "<", "<=")
CATEGORY_CONDITIONS = [
    *((op, value) for op in ("=", "!=", *IN_ORDER) for value in ("A", "a", "x", "B", " ", "9")),
    ("in", "A;B"), ("in", "x; 10"), ("not_in", "A"), ("not_in", "x;c"),
    ("contains", "A"), ("not_contains", "a"), ("starts", "1"), ("ends", "A"), ("empty", ""), ("not_empty", ""),
]  # fmt: skip


@pytest.mark.parametrize("dtype", [pl.Categorical, pl.Enum(["a", "b", "c", "A", " ", "10", "9"])], ids=["categorical", "enum"])
@pytest.mark.parametrize("case_sensitive", [False, True])
def test_categories_are_compared_as_text(act, dtype, case_sensitive):
    """Columns of categories (a plugin's Categorical or Enum) are text, as the grid shows them, so
    Filter rows compares them as it compares text; only an Enum keeps the order of its values for
    is greater or less than (see below). Before, "Upper/lower case matters" off was ignored (= 'A'
    kept no 'a'), and a value of nothing but spaces was not empty."""
    text = pl.DataFrame({"Name": list("abcdefghi"), "V": pl.Series(CATEGORY_VALUES, dtype=pl.String)})
    categories = text.with_columns(pl.col("V").cast(dtype))
    for op, value in CATEGORY_CONDITIONS:
        if isinstance(dtype, pl.Enum) and op in IN_ORDER:
            continue
        options = {"case_sensitive": case_sensitive}
        text_ctx, categories_ctx = StubContext(), StubContext()
        expected = act("rows.filter", text, {"conditions": [{"column": "V", "operator": op, "value": value}], **options}, text_ctx)
        out = act("rows.filter", categories, {"conditions": [{"column": "V", "operator": op, "value": value}], **options}, categories_ctx)
        assert names(out) == names(expected), (op, value)
        assert out.schema == categories.schema and categories_ctx.messages == text_ctx.messages, (op, value)
    assert names(flt(act, categories, ("V", "=", "A"), case_sensitive=case_sensitive)) == (["f"] if case_sensitive else ["a", "e", "f"])
    assert names(flt(act, categories, ("V", "empty", ""))) == ["c", "g"]


SIZES = pl.DataFrame({"Name": list("abcde"), "V": pl.Series(["low", "high", None, "medium", "low"], dtype=pl.Enum(["low", "medium", "high"]))})


@pytest.mark.parametrize(
    ("operator", "value", "expected"),
    [
        (">", "low", ["b", "d"]),  # as texts, high < low < medium: only medium
        (">=", "medium", ["b", "d"]),
        ("<", "high", ["a", "d", "e"]),
        ("<=", "low", ["a", "e"]),
        (">", "HIGH", []),  # upper/lower case doesn't matter
        ("<", "Medium", ["a", "e"]),
    ],
)
def test_an_enum_is_compared_in_the_order_of_its_values(act, operator, value, expected):
    """An Enum's values have an order of their own, in which Sort sorts them: is greater or less
    than compares in it. Before, a value that is not one of them stopped with "InvalidOperationError:
    conversion from `str` to `enum` failed"."""
    assert names(flt(act, SIZES, ("V", operator, value))) == expected
    assert names(flt(act, SIZES, ("V", operator, value.lower()), case_sensitive=True)) == expected
    assert names(act("rows.sort", SIZES, {"by": [{"column": "V", "order": "asc"}]})) == ["a", "e", "d", "b", "c"]  # the same order


@pytest.mark.parametrize("operator", IN_ORDER)
def test_a_value_that_is_not_one_of_an_enums_values_stops_is_greater_or_less_than(act, operator):
    message = "is not a value of column 'V', which holds only these values, in this order: 'low', 'medium', 'high'"
    for value, case_sensitive in (("x", False), ("Low", True), ("low ", False), ("", False)):
        with pytest.raises(ActionError, match=f"^'{re.escape(value)}' {re.escape(message)}$"):
            flt(act, SIZES, ("V", operator, value), case_sensitive=case_sensitive)
    many = pl.DataFrame({"V": pl.Series(["v0"], dtype=pl.Enum([f"v{i}" for i in range(12)]))})
    with pytest.raises(ActionError, match=r"in this order: 'v0', 'v1', 'v2', 'v3', 'v4', 'v5', 'v6', 'v7', 'v8', 'v9' and 2 more$"):
        flt(act, many, ("V", operator, "x"))
    both = pl.DataFrame({"Name": list("abc"), "V": pl.Series(["a", "A", "b"], dtype=pl.Enum(["a", "b", "A"]))})
    with pytest.raises(ActionError) as raised:  # two values when upper/lower case doesn't matter
        flt(act, both, ("V", operator, "a"))
    assert str(raised.value) == (
        "'a' names 2 values of column 'V' when upper/lower case doesn't matter ('a' and 'A'): turn on 'Upper/lower case "
        "matters' to compare in their order"
    )
    assert names(flt(act, both, ("V", operator, "a"), case_sensitive=True)) == {">": ["b", "c"], ">=": ["a", "b", "c"], "<": [], "<=": ["a"]}[operator]
    assert names(flt(act, both, ("V", operator, "B"))) == {">": ["b"], ">=": ["b", "c"], "<": ["a"], "<=": ["a", "c"]}[operator]


def test_other_conditions_on_an_enum_compare_texts(act):
    """=, is one of, contains and the others compare the texts, with the setting for upper and lower
    case, as for a column of text; a value that is not one of the Enum's values is no error there."""
    assert names(flt(act, SIZES, ("V", "=", "LOW"))) == ["a", "e"]
    assert names(flt(act, SIZES, ("V", "in", "x;HIGH"))) == ["b"]
    assert names(flt(act, SIZES, ("V", "!=", "x"))) == ["a", "b", "c", "d", "e"]
    assert names(flt(act, SIZES, ("V", "starts", "M"))) == ["d"]


@pytest.mark.parametrize(
    ("cells", "unit", "value"),
    [
        ([nanoseconds_of(dt.datetime(2025, 1, 1), None)], "ms", "2025-01-01 00:00:00.0005"),  # became microseconds
        ([nanoseconds_of(dt.datetime(3000, 1, 1), None)], "ms", "2025-01-01 00:00:00.0000005"),  # stopped: beyond them
        ([nanoseconds_of(dt.datetime(2025, 1, 1), None) + 1], "ns", "1600-01-01"),  # stopped: the nanoseconds would go
        ([nanoseconds_of(dt.datetime(2025, 1, 1), None)], "ns", "2025-01-01 00:00:00.0000000005"),  # below a nanosecond
    ],
)
def test_filling_a_date_time_column_without_empty_cells_leaves_it_as_it_is(act, cells, unit, value):
    """A typed value that needs another unit changed the unit of such a column, or stopped the step,
    although no cell would get it."""
    df = pl.DataFrame({"At": stamps_in(cells, unit, None), "Start": pl.Series([8 * 3600 * 10**9]).cast(pl.Time)})
    filled = act("rows.fill", df, {"columns": ["At"], "method": "value", "value": value})
    assert filled.schema == df.schema and filled["At"].to_physical().to_list() == df["At"].to_physical().to_list()
    times = act("rows.fill", df, {"columns": ["Start"], "method": "value", "value": "08:00:00.0000000005"})  # stopped
    assert times.equals(df)


@pytest.mark.parametrize(
    ("cells", "unit", "value", "message"),
    [
        (  # its digits below a microsecond can't be after 2262
            [nanoseconds_of(dt.datetime(2025, 1, 1), None), None],
            "us",
            "9999-01-01 00:00:00.000000001",
            r"its digits below a microsecond need nanoseconds, which reach only from 1677 to 2262$",
        ),
        (  # the column of microseconds can't become nanoseconds
            [nanoseconds_of(dt.datetime(9999, 12, 31), None), None],
            "us",
            "2025-01-01 08:30:00.000000001",
            r"with it the column holds nanoseconds, which reach only from 1677 to 2262, but it has values beyond them \(e\.g\. 9999-12-31 00:00:00\)$",
        ),
        (  # nor milliseconds of a year far beyond 9999 microseconds
            [2**62 * 10**6, None],
            "ms",
            "2025-01-01 08:30:00.0005",
            r"with it the column holds microseconds, but it has values beyond them",
        ),
    ],
)
def test_filling_a_date_time_that_a_finer_unit_of_its_column_cant_take_says_so(act, cells, unit, value, message):
    df = pl.DataFrame({"At": stamps_in(cells, unit, None)})
    with pytest.raises(ActionError, match=rf"^'{re.escape(value)}' doesn't fit column 'At': " + message):
        act("rows.fill", df, {"columns": ["At"], "method": "value", "value": value})


@pytest.mark.parametrize("unit", ["ns", "us", "ms"])
def test_a_date_time_parameter_on_a_column_with_a_time_zone_is_a_moment_of_this_pcs_clock(act, unit):
    """As in formulas, where {Now} is this moment: it was the local time of the column's zone
    there, wrong by the difference to this PC's zone, without a word. A typed date-time stays
    the local time of the column's zone, and other columns get the text as before."""
    local = dt.datetime(2026, 7, 1, 10, 0)  # on this PC's clock
    utc = local.astimezone(dt.UTC).replace(tzinfo=None)
    stamps = pl.Series([utc - dt.timedelta(minutes=30), utc, utc + dt.timedelta(minutes=30), None], dtype=pl.Datetime(unit))
    df = pl.DataFrame({"Name": list("abcd"), "At": stamps.dt.replace_time_zone("UTC").dt.convert_time_zone(KIRITIMATI)})
    value = DateTimeText(" 2026-07-01 10:00:00 ", local)  # the setting " {Cut} "
    assert names(flt(act, df, ("At", "<", value))) == ["a"]
    assert names(act("rows.filter_formula", df, {"condition": "[At] < TIMESTAMP '2026-07-01 10:00:00'"})) == ["a"]
    assert names(flt(act, df, ("At", "=", value))) == ["b"]
    assert names(flt(act, df, ("At", ">=", value))) == ["b", "c"]
    assert names(flt(act, df, ("At", "in", value))) == ["b"]
    assert names(flt(act, df, ("At", "not_in", value))) == ["a", "c", "d"]
    assert names(flt(act, df, ("At", "<", "2026-07-01 10:00:00"))) == []  # typed: 10:00 in Kiritimati
    filled = act("rows.fill", df, {"columns": ["At"], "method": "value", "value": value})["At"]
    assert filled.dtype == pl.Datetime(unit, KIRITIMATI) and filled[3] == utc.replace(tzinfo=dt.UTC)
    others = pl.DataFrame({"At": [local, None], "Day": [local.date(), None], "Text": ["x", None]})
    filled = act("rows.fill", others, {"columns": ["At", "Text"], "method": "value", "value": value})
    assert filled.row(1) == (local, None, " 2026-07-01 10:00:00 ")
    with pytest.raises(ActionError, match=r"^'2026-07-01 10:00:00' has a time of day, but column 'Day' holds dates: use a parameter with a date"):
        act("rows.fill", others, {"columns": ["Day"], "method": "value", "value": value})  # before: its date, without a word


def test_a_date_time_parameter_beyond_nanoseconds_on_a_column_with_a_time_zone(act):
    """The range rule of typed values, and a moment that is in the year 10000 in the column's zone
    can't be a value of it."""
    end = DateTimeText("9999-12-31 23:59:59", dt.datetime(9999, 12, 31, 23, 59, 59))
    stamps = pl.Series([dt.datetime(2024, 1, 1), None], dtype=pl.Datetime("ns")).dt.replace_time_zone("UTC")
    df = pl.DataFrame({"Name": ["a", "b"], "At": stamps})
    assert names(flt(act, df, ("At", "<", end))) == ["a"]
    assert names(flt(act, df.with_columns(pl.col("At").dt.convert_time_zone(KIRITIMATI)), ("At", "<", end))) == ["a"]
    assert names(flt(act, df, ("At", "in", end))) == []
    later = DateTimeText("2999-12-31 00:00:00", dt.datetime(2999, 12, 31))
    filled = act("rows.fill", df, {"columns": ["At"], "method": "value", "value": later})["At"]
    assert filled.dtype == pl.Datetime("us", "UTC") and filled[1] == dt.datetime(2999, 12, 31).astimezone(dt.UTC)
    message = r"^'9999-12-31 23:59:59' doesn't fit column 'At': in its time zone \(Pacific/Kiritimati\) this moment is in"
    with pytest.raises(ActionError, match=message + r" the year 10000, and date-times reach from the year 1 to 9999$"):
        act("rows.fill", df.with_columns(pl.col("At").dt.convert_time_zone(KIRITIMATI)), {"columns": ["At"], "method": "value", "value": end})


@pytest.mark.parametrize("zone", ["Pacific/Kiritimati", "Pacific/Pago_Pago"])  # 25 hours apart: one has another date than this PC
def test_today_and_now_are_the_local_date_and_time_of_a_columns_time_zone(act, zone):
    now = dt.datetime.now(dt.UTC)
    start = dt.datetime.combine(now.astimezone(ZoneInfo(zone)).date(), dt.time(), tzinfo=ZoneInfo(zone)).astimezone(dt.UTC)
    hour, tick = dt.timedelta(hours=1), dt.timedelta(microseconds=1)
    moments = [start - tick, start, start + dt.timedelta(days=1) - tick, now - hour, now + hour]
    utc = pl.Series([t.replace(tzinfo=None) for t in moments], dtype=pl.Datetime("ns")).dt.replace_time_zone("UTC")
    df = pl.DataFrame({"Name": list("abcde"), "At": utc.dt.convert_time_zone(zone)})
    assert names(flt(act, df.head(3), ("At", "=", "today"))) == ["b"]
    assert names(flt(act, df.head(3), ("At", "<", "today"))) == ["a"]
    assert names(flt(act, df.tail(2), ("At", "<", "now"))) == ["d"]
    assert names(flt(act, df.tail(2), ("At", "in", "today; now"))) == []
    empty = df.with_columns(pl.lit(None, dtype=pl.Datetime("ns", zone)).alias("At"))
    filled = act("rows.fill", empty, {"columns": ["At"], "method": "value", "value": "now"})["At"]
    assert filled.dtype == pl.Datetime("ns", zone) and abs(filled[0] - dt.datetime.now(dt.UTC)) < hour


VANCOUVER = "America/Vancouver"  # from 2026-11-01 on -07:00 all year; Tafl's rules still have its clock changes
VANCOUVER_PERIOD = "from 2026-11-01 09:00:00 to 2027-03-14 10:00:00 in UTC"


def _period_stop(value: str, period: str = VANCOUVER_PERIOD, zone: str = VANCOUVER) -> str:
    """The whole message of a typed date-time in a period of ``zone``, as a pattern."""
    return (
        rf"^'{re.escape(value.strip())}' \(column 'Start'\) is in a period in which Tafl's rules of the time zone "
        rf"{zone} are older than its current rules and give other local times: {period}\. Before this step, change "
        r"the column with Change type / format to Date and time, which has no time zone and keeps the local times that "
        r"the grid shows \(then 'now', 'today' and date-time parameters are this PC's time\)$"
    )


@pytest.mark.parametrize(
    "value",
    [
        "2026-12-01 12:00",  # a local time there, which Tafl would make 20:00 in UTC (it is 19:00)
        "2026-12-01T20:00:00Z",  # a moment there, whose local time the grid would show as 12:00 (it is 13:00)
        DateTimeText(" 2026-12-01 12:00:00 ", dt.datetime(2026, 12, 1, 12)),  # a parameter: a moment of this PC's clock
        "2027-03-14 01:59:59.999999",  # the last microsecond of the period, by Tafl's rules
    ],
    ids=["local", "moment", "parameter", "last"],
)
def test_a_typed_date_time_in_a_period_of_older_rules_of_the_columns_time_zone_stops(act, value):
    """Fill empty values writes it into a column with a time zone. The advice works: without the
    time zone, the column keeps the local times that the grid shows, and a typed local time is one."""
    at = pl.Series([dt.datetime(2026, 7, 1, 19), None]).dt.replace_time_zone("UTC").dt.convert_time_zone(VANCOUVER)
    df = pl.DataFrame({"Name": ["a", "b"], "Start": at})
    with pytest.raises(ranges.OutsideRange, match=_period_stop(value)):
        act("rows.fill", df, {"columns": ["Start"], "method": "value", "value": value})
    naive = act("columns.change_type", df, {"columns": [{"column": "Start", "type": "datetime"}]})
    assert naive["Start"].to_list() == [dt.datetime(2026, 7, 1, 12), None]
    if not isinstance(value, DateTimeText) and not value.endswith("Z"):
        filled = act("rows.fill", naive, {"columns": ["Start"], "method": "value", "value": value})
        assert filled["Start"][1] == dt.datetime.fromisoformat(value)
        assert names(flt(act, filled, ("Start", "=", value))) == ["b"]


@pytest.mark.parametrize(
    "value",
    [
        "2026-12-01 12:00",  # a local time deep inside the period: by both rules a moment in it (20:00 or 19:00 in UTC)
        "2026-12-01T20:00:00Z",  # a moment
        DateTimeText(" 2026-12-01 12:00:00 ", dt.datetime(2026, 12, 1, 12)),  # a parameter: a moment of this PC's clock
        "now",
        "2026-11-01 03:00",  # two hours after the period's start, by Tafl's rules (11:00 in UTC; by the current ones 10:00)
        "2026-11-02 00:59:59",  # a second less than a day after it
        "2027-03-13 02:00",  # a day before its end
        "2027-03-13 23:59:59",  # two hours and a second before its end (07:59:59 in UTC by Tafl's rules)
        "2026-11-01T09:30:00Z",  # a moment near its start
        "parameter near the start",
        "now near the start",
    ],
    ids=["local", "moment", "parameter", "now", "two hours after its start", "a day after its start", "a day before its end",
         "two hours before its end", "moment near the start", "parameter near the start", "now near the start"],
)
def test_filter_rows_compares_a_date_time_in_such_a_period_exactly(act, value, monkeypatch):
    """No value of the column is in the period (every step stops at one), so a moment there, and a
    local time two hours or more inside it (by both rules a moment in it), compare the same with
    each value: the rows are right. Before, these stopped too (in 0.7.1 all of them, then those
    within a day of an end)."""
    start = dt.datetime(2026, 11, 1, 9, 30, tzinfo=dt.UTC)  # half an hour after the period's start
    if value == "parameter near the start":  # that moment, as this PC's clock shows it
        local = start.astimezone().replace(tzinfo=None)
        value = DateTimeText(local.isoformat(sep=" "), local)
    elif value == "now near the start":  # this PC's clock at that moment
        now = pl.Series([start.replace(tzinfo=None)]).dt.replace_time_zone("UTC")
        monkeypatch.setattr("tafl.plugins.rows._now", lambda dtype: now.dt.convert_time_zone(dtype.time_zone).dt.cast_time_unit(dtype.time_unit))
        value = "now"
    at = pl.Series([dt.datetime(2026, 7, 1, 19), dt.datetime(2098, 7, 1, 19), None]).dt.replace_time_zone("UTC")
    df = pl.DataFrame({"Name": ["a", "b", "c"], "Start": at.dt.convert_time_zone(VANCOUVER)})
    assert names(flt(act, df, ("Start", "<", value))) == ["a"]
    assert names(flt(act, df, ("Start", ">=", value))) == ["b"]
    assert names(flt(act, df, ("Start", "in", value))) == []


@pytest.mark.parametrize(
    ("value", "zone", "period"),
    [
        ("2026-11-01 02:30", VANCOUVER, VANCOUVER_PERIOD),  # 10:30 in UTC by Tafl's rules: an hour and a half after its start
        ("2026-11-01 02:59:59", VANCOUVER, VANCOUVER_PERIOD),  # a second less than two hours after it
        ("2027-03-14 00:00", VANCOUVER, VANCOUVER_PERIOD),  # two hours before its end (08:00 in UTC)
        ("2027-03-14 01:59:59.999999", VANCOUVER, VANCOUVER_PERIOD),  # its last microsecond
        ("2026-03-29 03:30", "Europe/Chisinau", "from 2026-03-29 00:00:00 to 2026-03-29 01:00:00 in UTC"),  # an hour long
    ],
    ids=["start", "within two hours of the start", "two hours before the end", "end", "Chisinau"],
)
def test_filter_rows_stops_at_a_local_time_within_two_hours_of_the_ends_of_such_a_period(act, value, zone, period):
    """Near the period's start or end Tafl doesn't compare a typed local time: by the current rules
    it can be a moment on the other side (both rules differ by up to an hour there), or none at all
    (the current rules skip Chisinau's 03:30). These Vancouver local times are moments in the
    period by both rules too, but the margin doesn't ask the current rules. ('today' is the start of
    the day by the current rules, a moment: see the next test.)"""
    at = pl.Series([dt.datetime(2026, 7, 1, 19), None]).dt.replace_time_zone("UTC")
    df = pl.DataFrame({"Name": ["a", "b"], "Start": at.dt.convert_time_zone(zone)})
    for operator in ("=", "<", "in"):
        with pytest.raises(ranges.OutsideRange, match=_period_stop(value, period, zone)):
            flt(act, df, ("Start", operator, value))


_START, _END = dt.datetime(2026, 11, 1, 9), dt.datetime(2027, 3, 14, 10)  # Vancouver's period, in UTC
_AROUND = [_START - dt.timedelta(hours=3), _START - dt.timedelta(hours=2), _START - dt.timedelta(seconds=1), _END,
           _END + dt.timedelta(minutes=30), _END + dt.timedelta(hours=23), dt.datetime(2026, 7, 1, 19)]  # outside the period


@pytest.mark.parametrize(
    "clock",
    [
        dt.datetime(2026, 11, 2, 7, 30),  # 00:30 by the current rules, 23:30 the day before by Tafl's: see below
        dt.datetime(2026, 11, 2, 20),  # the day after the start: today starts at 07:00 in UTC, in the period
        dt.datetime(2026, 12, 6, 7, 30),  # 00:30 / 23:30 deep in the period
        dt.datetime(2027, 3, 14, 19),  # on the end's day: today starts at 07:00 in UTC, in the period
        dt.datetime(2027, 3, 15, 7, 30),  # 00:30 after the end: both rules are the same again
        dt.datetime(2026, 10, 31, 7, 30),  # 00:30 the day before the start
    ],
    ids=["after midnight after the start", "the day after the start", "deep", "the end's day", "after the end", "before the start"],
)
def test_filter_rows_with_today_near_such_a_period_gives_the_right_rows(act, clock, monkeypatch):
    """'today' is the start of this PC's day in the column's time zone by its current rules
    (Python's tzdata), compared as one moment, also in a period: the right rows. In the hour after
    midnight Tafl's rules put this PC's clock on the day before: after 2026-11-02 00:00 by the
    current rules (07:00 in UTC) their today started at 07:00 in UTC on 2026-11-01, two hours
    before the period, and the values between gave other rows (in 0.7.1); then 'today' stopped
    within a day of an end, also where both gave the same rows."""
    now = pl.Series([clock]).dt.replace_time_zone("UTC")
    monkeypatch.setattr("tafl.plugins.rows._now", lambda dtype: now.dt.convert_time_zone(dtype.time_zone).dt.cast_time_unit(dtype.time_unit))
    df = pl.DataFrame({"Name": [str(k) for k in range(len(_AROUND))], "Start": pl.Series(_AROUND).dt.replace_time_zone("UTC").dt.convert_time_zone(VANCOUVER)})
    local = clock.replace(tzinfo=dt.UTC).astimezone(ZoneInfo(VANCOUVER))
    today = dt.datetime(local.year, local.month, local.day, tzinfo=ZoneInfo(VANCOUVER)).astimezone(dt.UTC).replace(tzinfo=None)
    compare = {"<": lambda v: v < today, ">=": lambda v: v >= today, "=": lambda v: v == today, ">": lambda v: v > today}
    for operator, right in compare.items():
        assert names(flt(act, df, ("Start", operator, "today"))) == [str(k) for k, v in enumerate(_AROUND) if right(v)]


def test_filter_rows_with_today_on_a_day_whose_midnight_tafls_rules_skip_gives_the_right_rows(act, monkeypatch):
    """America/Havana on 2027-03-14: at the end of a period Tafl's rules skip 00:00 to 00:59, so their
    today started at the end (05:00 in UTC, outside the period), the current rules' an hour earlier,
    in it: a value at 05:00 in UTC was today by Tafl's rules only (then Filter stopped all that day)."""
    zone = "America/Havana"
    now = pl.Series([dt.datetime(2027, 3, 14, 12)]).dt.replace_time_zone("UTC")
    monkeypatch.setattr("tafl.plugins.rows._now", lambda dtype: now.dt.convert_time_zone(dtype.time_zone).dt.cast_time_unit(dtype.time_unit))
    at = pl.Series([dt.datetime(2027, 3, 14, 5), dt.datetime(2027, 3, 15, 5)]).dt.replace_time_zone("UTC").dt.convert_time_zone(zone)
    df = pl.DataFrame({"Name": ["a", "b"], "Start": at})
    assert names(flt(act, df, ("Start", ">", "2027-03-14 12:00"))) == ["b"]  # the values are outside the period
    assert names(flt(act, df, ("Start", "=", "today"))) == []  # today starts at 04:00 in UTC by the current rules
    assert names(flt(act, df, ("Start", ">", "today"))) == ["a", "b"]
    assert names(flt(act, df, ("Start", "<", "today"))) == []


@pytest.mark.parametrize(
    ("zone", "clock", "right"),
    [
        (VANCOUVER, dt.datetime(2026, 11, 2, 7, 30), None),  # the start of the day by the current rules (07:00 in UTC) is in the period
        ("America/Havana", dt.datetime(2027, 3, 14, 12), None),  # 04:00 in UTC by the current rules: in the period
        (VANCOUVER, dt.datetime(2026, 10, 31, 7, 30), dt.datetime(2026, 10, 31, 7)),  # before the period
        (VANCOUVER, dt.datetime(2027, 3, 15, 7, 30), dt.datetime(2027, 3, 15, 7)),  # after it
    ],
    ids=["after the start", "Havana", "before", "after"],
)
def test_fill_with_today_writes_the_start_of_the_day_by_the_current_rules_or_stops(act, zone, clock, right, monkeypatch):
    """In a period it stops (a value there stops every step). Tafl's rules gave the first two
    2026-11-01 00:00 (a day early) and 2027-03-14 01:00, outside the period, without a message."""
    now = pl.Series([clock]).dt.replace_time_zone("UTC")
    monkeypatch.setattr("tafl.plugins.rows._now", lambda dtype: now.dt.convert_time_zone(dtype.time_zone).dt.cast_time_unit(dtype.time_unit))
    at = pl.Series([dt.datetime(2026, 7, 1, 19), None]).dt.replace_time_zone("UTC").dt.convert_time_zone(zone)
    df = pl.DataFrame({"Name": ["a", "b"], "Start": at})
    params = {"columns": ["Start"], "method": "value", "value": "today"}
    if right is None:
        with pytest.raises(ranges.OutsideRange, match=r"^'today' \(column 'Start'\) is in a period in which Tafl's rules of the time zone "):
            act("rows.fill", df, params)
    else:
        assert act("rows.fill", df, params)["Start"][1] == right.replace(tzinfo=dt.UTC)


@pytest.mark.parametrize(
    ("zone", "clock", "right"),
    [
        ("America/Havana", dt.datetime(2026, 3, 8, 17), dt.datetime(2026, 3, 8, 5)),  # skips 00:00 to 00:59: the day starts at 01:00
        ("America/Havana", dt.datetime(2027, 11, 7, 17), dt.datetime(2027, 11, 7, 4)),  # repeats them: the first 00:00
        ("Atlantic/Azores", dt.datetime(2026, 3, 29, 12), dt.datetime(2026, 3, 29, 1)),  # skips them
        ("Atlantic/Azores", dt.datetime(2026, 10, 25, 12), dt.datetime(2026, 10, 25, 0)),  # repeats them
    ],
    ids=["Havana skips", "Havana repeats", "Azores skips", "Azores repeats"],
)
def test_today_is_the_first_moment_of_a_day_whose_midnight_a_clock_change_skips_or_repeats(act, zone, clock, right, monkeypatch):
    """The first moment of the day: where a clock change skips midnight, the change (00:00 by the
    rules before it); where one repeats it, the first midnight. Tafl's rules gave the second one,
    an hour late. No period of these zones is near."""
    now = pl.Series([clock]).dt.replace_time_zone("UTC")
    monkeypatch.setattr("tafl.plugins.rows._now", lambda dtype: now.dt.convert_time_zone(dtype.time_zone).dt.cast_time_unit(dtype.time_unit))
    right = right.replace(tzinfo=dt.UTC)
    at = pl.Series([right - dt.timedelta(seconds=1), right, None]).dt.convert_time_zone(zone)
    df = pl.DataFrame({"Name": ["a", "b", "c"], "Start": at})
    filled = act("rows.fill", df, {"columns": ["Start"], "method": "value", "value": "today"})["Start"]
    assert filled.dt.convert_time_zone("UTC")[2] == right  # (Python's == of a repeated local time and UTC is never true)
    assert names(flt(act, df, ("Start", ">=", "today"))) == ["b"]


def test_today_takes_the_current_rules_from_the_tzdata_package_first(tmp_path, monkeypatch):
    """The periods come from the tzdata package, so its rules come first, also where Python's own
    search finds others (here files with the rules of UTC, put first on that search); a zone that
    the package doesn't have takes those of the search, and one that neither knows none (Tafl's
    rules then). Pacific/Chatham: no other test uses it (zoneinfo keeps the zones it read)."""
    import importlib.resources
    import zoneinfo

    from tafl.plugins import rows

    pytest.importorskip("tzdata")
    for name in ("Pacific/Chatham", "Tafl/Test"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_bytes(importlib.resources.files("tzdata.zoneinfo").joinpath("UTC").read_bytes())
    summer = dt.datetime(2026, 1, 15, 12, tzinfo=dt.UTC)  # 13:45 ahead in Chatham's summer
    zoneinfo.ZoneInfo.clear_cache(only_keys=["Pacific/Chatham", "Tafl/Test"])
    rows._current_rules.cache_clear()
    zoneinfo.reset_tzpath([str(tmp_path)])
    try:
        assert summer.astimezone(rows._current_rules("Pacific/Chatham")).utcoffset() == dt.timedelta(hours=13, minutes=45)
        assert summer.astimezone(rows._current_rules("Tafl/Test")).utcoffset() == dt.timedelta(0)  # Python's search
        assert rows._current_rules("Nowhere/Atlantis") is None and rows._current_rules("../Pacific/Chatham") is None
    finally:
        zoneinfo.reset_tzpath()
        zoneinfo.ZoneInfo.clear_cache(only_keys=["Pacific/Chatham", "Tafl/Test"])
        rows._current_rules.cache_clear()


_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def _current_rules():
    """Skips unless Python's rules of the time zones (the tzdata package) are those that the table
    of the periods was made with: they are the current rules of the oracles below."""
    tzdata = pytest.importorskip("tzdata")
    from tafl.api import _zone_periods

    if _zone_periods.TZDATA != tzdata.__version__:
        pytest.skip(f"tzdata {tzdata.__version__}, the table is of {_zone_periods.TZDATA}")


def _same_rows(ends: tuple[int, ...], a: int, b: int) -> bool:
    """Whether two moments (seconds) compare the same with every value outside the periods ``ends``:
    the same moment, or both in one period."""
    low, high = min(a, b), max(a, b)
    place = bisect.bisect_right(ends, low)
    return low == high or (place % 2 == 1 and bisect.bisect_right(ends, high) == place)


def test_a_typed_local_time_near_any_period_gives_the_right_rows_or_stops():
    """An oracle of the margin (ranges.typed_period_problem), for every zone with periods and every
    start and end: local times every 15 minutes from 3 hours outside to 3 hours inside, and those
    that both rules give these moments, read as Filter rows reads them (Tafl's rules) and by the
    current rules. Where Filter doesn't stop, the rows are those of the current rules. A local time
    that the current rules skip stops; one that they repeat is no single moment (a known limit),
    and the table ends in 2100. A few seconds."""
    _current_rules()
    from tafl.plugins.rows import _in_zones

    looked = 0
    for zone in ranges._ZONE_PERIODS:
        ends, rules = ranges._zone_ends(zone), ZoneInfo(zone)
        moments = sorted({end + quarter * 900 for end in ends for quarter in range(-12, 13)})
        moments = [m for m in moments if -62_135_596_800 + 2 * 86_400 < m < 4_102_444_800]  # from the year 1 to 2100
        local = {int((_EPOCH + dt.timedelta(seconds=m)).astimezone(rules).replace(tzinfo=dt.UTC).timestamp()) for m in moments}
        tafls = (pl.Series(moments, dtype=pl.Int64) * 1_000_000).cast(pl.Datetime("us", "UTC")).dt.convert_time_zone(zone)
        local.update(tafls.dt.replace_time_zone(None).dt.epoch("s").to_list())
        local = sorted(t for t in local if t < 4_102_444_800 - 86_400)
        for seconds, read in zip(local, _in_zones([t * 1_000_000 for t in local], zone), strict=True):
            naive = (_EPOCH + dt.timedelta(seconds=seconds)).replace(tzinfo=None)
            first, second = (int(naive.replace(tzinfo=rules, fold=fold).timestamp()) for fold in (0, 1))
            text = naive.isoformat(sep=" ")
            stops = isinstance(read, str) or ranges.typed_period_problem(text, zone, read, compared=True) is not None
            if first != second:  # the current rules skip it (fold 0 is the later moment then) or repeat it
                assert stops or first < second, f"{zone} {text}: the current rules skip it"
                continue
            looked += 1
            assert stops or _same_rows(ends, read // 1_000_000, first), f"{zone} {text}: {read // 1_000_000} for {first}"
    assert looked > 60_000


def test_today_near_any_period_is_the_start_of_the_day_by_the_current_rules(monkeypatch):
    """The oracle for 'today': for the periods from 2026 on (today is never earlier), clocks every
    half hour from 30 hours before to 30 hours after each start and end. The right start of the
    day: the first whole hour (in UTC) whose date by the current rules is the clock's; from 2026
    every clock change and midnight of these zones is on a whole hour (the second before it is on
    the day before). 'today' is that start: rows._day_start for every clock, and as Filter rows and
    Fill read it (rows._typed) for the first clock of each day where Tafl's own start of the day
    differs, and the first clock of each zone. Fill stops if and only if it is in a period; Filter
    compares it. A few seconds."""
    _current_rules()
    from tafl.plugins import rows

    looked = read = 0
    clock_now = [0]
    monkeypatch.setattr(rows, "_now", lambda dtype: pl.Series(clock_now, dtype=pl.Int64).cast(pl.Datetime("us", "UTC")).dt.convert_time_zone(dtype.time_zone))
    for zone in ranges._ZONE_PERIODS:
        ends, rules, dtype = ranges._zone_ends(zone), ZoneInfo(zone), pl.Datetime("us", zone)
        clocks = sorted({end + half * 1_800 for end in ends if 1_767_225_600 <= end < 4_102_444_800 for half in range(-60, 61)})
        local = (pl.Series(clocks, dtype=pl.Int64) * 1_000_000).cast(pl.Datetime("us", "UTC")).dt.convert_time_zone(zone)
        tafls = local.dt.truncate("1d").dt.epoch("s").to_list()  # Tafl's own start of the day (rows._literal until 0.7.2)
        starts: dict[dt.date, int] = {}
        days_read: set[dt.date] = set()
        for clock, tafl in zip(clocks, tafls, strict=True):
            day = (_EPOCH + dt.timedelta(seconds=clock)).astimezone(rules).date()
            if day not in starts:
                hour = clock - clock % 3_600
                while (_EPOCH + dt.timedelta(seconds=hour - 3_600)).astimezone(rules).date() == day:
                    hour -= 3_600
                assert (_EPOCH + dt.timedelta(seconds=hour)).astimezone(rules).date() == day
                assert (_EPOCH + dt.timedelta(seconds=hour - 1)).astimezone(rules).date() < day
                starts[day] = hour
            right, looked = starts[day], looked + 1
            assert rows._day_start(rows._current_rules(zone), clock * 1_000_000) == right * 1_000_000, f"{zone} at {clock}"
            inside = bisect.bisect_right(ends, right) % 2 == 1
            assert (ranges.typed_period_problem("today", zone, right * 1_000_000, "Start") is not None) == inside
            if (tafl == right or day in days_read) and clock != clocks[0]:
                continue
            days_read.add(day)
            read, clock_now[0] = read + 1, clock * 1_000_000
            assert rows._typed("today", dtype, "Start", None, compared=True).ns == right * 1_000_000_000, f"{zone} at {clock}"
            try:
                rows._typed("today", dtype, "Start", None)  # as Fill reads it
            except ranges.OutsideRange:
                assert inside, f"{zone} at {clock}"
            else:
                assert not inside, f"{zone} at {clock}"
    assert looked > 200_000 and read > 3_000


def test_a_typed_date_time_just_outside_such_a_period_is_taken(act):
    """The moment just before it and its end, and a local time after it. (Tafl's rules repeat
    01:00 to 01:59 on 2026-11-01 there: such a local time stops as one that a clock change repeats.)"""
    at = pl.Series([dt.datetime(2026, 7, 1, 19), None]).dt.replace_time_zone("UTC").dt.convert_time_zone(VANCOUVER)
    df = pl.DataFrame({"Name": ["a", "b"], "Start": at})
    for value, moment in (
        ("2026-11-01T08:59:59.999999Z", dt.datetime(2026, 11, 1, 8, 59, 59, 999999)),
        ("2027-03-14T10:00:00Z", dt.datetime(2027, 3, 14, 10)),
        ("2027-03-14 03:00", dt.datetime(2027, 3, 14, 10)),
    ):
        filled = act("rows.fill", df, {"columns": ["Start"], "method": "value", "value": value})
        assert filled["Start"].dt.convert_time_zone("UTC")[1] == moment.replace(tzinfo=dt.UTC)
        assert names(flt(act, df, ("Start", "<", value))) == ["a"]
    with pytest.raises(ActionError, match="happens twice in the time zone of column 'Start'"):
        act("rows.fill", df, {"columns": ["Start"], "method": "value", "value": "2026-11-01 01:30"})


@pytest.mark.parametrize("operator", ["=", "in", "not_in"])
@pytest.mark.parametrize("value", ["soon", "25:00", "24:00:00", "0800"])
def test_a_typed_value_that_is_no_time(act, operator, value):
    df = pl.DataFrame({"Start": [dt.time(8)]})
    with pytest.raises(ActionError, match=rf"^'{value}' is not a time \(column 'Start'\); use e\.g\. 08:30 or 08:30:15$"):
        flt(act, df, ("Start", operator, value))


@pytest.mark.parametrize("dtype", [pl.Int8, pl.Int64, pl.UInt32, pl.UInt64, pl.Int128])
def test_lists_with_values_that_are_no_whole_numbers(act, dtype):
    """A decimal number can't be in a whole-number column. Before, Polars stopped with "'is_in'
    cannot check for Int64 values in List(Float64) data"."""
    df = pl.DataFrame({"Name": ["a", "b", "c", "d"], "Qty": pl.Series([1, 2, 100, None], dtype=dtype)})
    assert names(flt(act, df, ("Qty", "in", "1,5; 2"))) == ["b"]
    assert names(flt(act, df, ("Qty", "in", "1,5"))) == []
    assert names(flt(act, df, ("Qty", "not_in", "1,5; 2"))) == ["a", "c", "d"]
    assert names(flt(act, df, ("Qty", "not_in", "1,5"))) == ["a", "b", "c", "d"]
    assert names(flt(act, df, ("Qty", "in", "2,0; 1e2"))) == ["b", "c"]  # whole numbers in another form
    assert names(flt(act, df, ("Qty", "in", "2; inf; nan; 1e30; 1e300"))) == ["b"]
    assert names(flt(act, df, ("Qty", "in", "1e300; 1e30; nan; inf; 2"))) == ["b"]


def test_lists_of_long_whole_numbers(act):
    df = pl.DataFrame({"Name": ["a", "b"], "Code": [1234567890123456789, 100_000_000_000_000_000]})
    assert names(flt(act, df, ("Code", "in", "1234567890123456789; 1,5"))) == ["a"]
    assert names(flt(act, df, ("Code", "in", "1e17"))) == ["b"]
    wide = pl.DataFrame({"Name": ["a", "b"], "Code": pl.Series([2, 2**70], dtype=pl.Int128)})
    assert names(flt(act, wide, ("Code", "in", f"2; {2**70}"))) == ["a", "b"]  # a list Polars can't build by itself


LONG = [12345678901234567890, 12345678901234567891, 18446744073709551615, 7, None]  # beyond an Int64


@pytest.mark.parametrize("dtype", [pl.UInt64, pl.Int128, pl.UInt128])
def test_whole_numbers_beyond_int64_keep_all_their_digits(act, dtype):
    """Before, they became decimal numbers: lists lost them without a word, and = found the row next to it too."""
    df = pl.DataFrame({"Name": list("abcde"), "V": pl.Series(LONG, dtype=dtype)})
    assert names(flt(act, df, ("V", "in", "12345678901234567890"))) == ["a"]
    assert names(flt(act, df, ("V", "not_in", "12345678901234567890"))) == ["b", "c", "d", "e"]
    assert names(flt(act, df, ("V", "in", "18446744073709551615; 7"))) == ["c", "d"]
    assert names(flt(act, df, ("V", "not_in", "18446744073709551615; 7"))) == ["a", "b", "e"]
    assert names(flt(act, df, ("V", "=", "12345678901234567890"))) == ["a"]
    assert names(flt(act, df, ("V", "!=", "12345678901234567890"))) == ["b", "c", "d", "e"]
    assert names(flt(act, df, ("V", ">", "12345678901234567890"))) == ["b", "c"]
    assert names(flt(act, df, ("V", "<=", "12345678901234567890"))) == ["a", "d"]
    filled = act("rows.fill", df, {"columns": ["V"], "method": "value", "value": "12345678901234567892"})
    assert filled.schema["V"] == dtype and filled["V"][4] == 12345678901234567892


def test_the_limits_of_wide_whole_numbers(act):
    wide = pl.DataFrame({"Name": ["low", "high", "b"], "V": pl.Series([-(2**127), 2**127 - 1, 7], dtype=pl.Int128)})
    assert names(flt(act, wide, ("V", "in", f"{-(2**127)}; {2**127 - 1}"))) == ["low", "high"]
    assert names(flt(act, wide, ("V", "=", str(2**127 - 1)))) == ["high"]
    assert names(flt(act, wide, ("V", "in", f"{2**127}; {-(2**127) - 1}"))) == []
    highest = pl.DataFrame({"Name": ["high", "b", "c"], "V": pl.Series([2**128 - 1, 2**127 + 5, None], dtype=pl.UInt128)})
    assert names(flt(act, highest, ("V", "in", str(2**128 - 1)))) == ["high"]
    assert names(flt(act, highest, ("V", "=", str(2**127 + 5)))) == ["b"]
    assert names(flt(act, highest, ("V", "<", str(2**128 - 1)))) == ["b"]
    assert act("rows.fill", highest, {"columns": ["V"], "method": "value", "value": str(2**127 + 6)})["V"][2] == 2**127 + 6


@pytest.mark.parametrize("value", ["-1", "-9223372036854775808", "7-"])
def test_a_number_below_0_is_below_all_values_of_an_unsigned_column(act, value):
    """Polars compares a UInt128 column with -1 as Int128 numbers: > and >= left out its values
    from 2^127 up."""
    df = pl.DataFrame({"Name": list("abcd"), "V": pl.Series([2**128 - 1, 2**127, 5, None], dtype=pl.UInt128)})
    for operator, expected in {">": "abc", ">=": "abc", "<": "", "<=": "", "=": "", "!=": "abcd"}.items():
        assert names(flt(act, df, ("V", operator, value))) == list(expected), operator


@pytest.mark.parametrize("dtype", [pl.Int8, pl.Int64, pl.UInt64, pl.Int128, pl.UInt128])
@pytest.mark.parametrize("value", ["1e39", "1e300", "-1e39", str(2**128), str(2**200)])
def test_whole_numbers_beyond_every_column(act, dtype, value):
    """Polars takes no such Python number: they stay decimal numbers, and are beyond all values."""
    df = pl.DataFrame({"Name": ["a", "b"], "V": pl.Series([1, None], dtype=dtype)})
    assert names(flt(act, df, ("V", "=", value))) == []
    assert names(flt(act, df, ("V", "!=", value))) == ["a", "b"]
    assert names(flt(act, df, ("V", "<", value))) == ([] if value.startswith("-") else ["a"])
    assert names(flt(act, df, ("V", ">", value))) == (["a"] if value.startswith("-") else [])
    assert names(flt(act, df, ("V", "in", value))) == []
    assert names(flt(act, df, ("V", "not_in", value))) == ["a", "b"]


def test_a_decimal_number_in_many_digits_is_no_whole_number(act):
    """A Float64 has no room for its decimal places: it can't be the value before or after it."""
    cells = [9007199254740993, 9007199254740994, 12345678901234567168, 12345678901234567890, 5]
    df = pl.DataFrame({"Name": list("abcde"), "V": pl.Series(cells, dtype=pl.UInt64)})
    assert names(flt(act, df, ("V", "in", "9007199254740993,5"))) == []
    assert names(flt(act, df, ("V", "in", "12345678901234567890.5"))) == []
    assert names(flt(act, df, ("V", "not_in", "12345678901234567890.5"))) == list("abcde")
    assert names(flt(act, df, ("V", "in", "5,0; 0." + "0" * 60 + "1"))) == ["e"]


def test_filling_a_whole_number_column(act):
    """What the column can hold keeps its type, other values widen it as they always did."""
    df = pl.DataFrame({"V": pl.Series([1, None], dtype=pl.Int8)})
    for value, dtype, cell in [("7", pl.Int8, 7), ("300", pl.Int16, 300), ("1,5", pl.Float64, 1.5), ("1e30", pl.Float64, 1e30), (str(2**64), pl.Float64, 2.0**64)]:
        filled = act("rows.fill", df, {"columns": ["V"], "method": "value", "value": value})
        assert filled.schema["V"] == dtype and filled["V"][1] == cell


@pytest.mark.parametrize("dtype", [pl.UInt64, pl.UInt128])
def test_filling_unsigned_whole_numbers_with_a_number_below_0_says_what_does_not_fit(act, dtype):
    """With a number below 0 the column gets a type with a sign, which doesn't hold its highest
    values. Before, Polars stopped with "conversion from `u64` to `i64` failed"."""
    top, high = (2**64 - 1, 2**63 - 1) if dtype == pl.UInt64 else (2**128 - 1, 2**127 - 1)
    df = pl.DataFrame({"V": pl.Series([top, None], dtype=dtype)})
    message = rf"^'-1' doesn't fit column 'V': with numbers below 0 the column holds whole numbers up to {high}, but"
    with pytest.raises(ActionError, match=message + rf" it has bigger ones \(e\.g\. {top}\)$"):
        act("rows.fill", df, {"columns": ["V"], "method": "value", "value": "-1"})
    fits = pl.DataFrame({"V": pl.Series([high, None], dtype=dtype)})  # as before: the type with a sign holds it
    assert act("rows.fill", fits, {"columns": ["V"], "method": "value", "value": "-1"})["V"].to_list() == [high, -1]


@pytest.mark.parametrize("dtype", [pl.Int64, pl.UInt64, pl.Int128, pl.UInt128])
@pytest.mark.parametrize("value", ["1,5", str(2**200)], ids=["decimal places", "beyond the type"])
def test_filling_whole_numbers_with_a_decimal_number_says_which_would_change(act, dtype, value):
    """The column becomes decimal numbers, which keep about 15 digits: its long whole numbers
    changed without a word (9223372036854775807 became 9223372036854775808)."""
    top = pl.select(dtype.max()).item()
    df = pl.DataFrame({"V": pl.Series([2**60, top, None], dtype=dtype)})
    message = rf"^'{value}' doesn't fit column 'V': with it the column holds decimal numbers, which keep about 15 digits,"
    with pytest.raises(ActionError, match=message + rf" but it has longer whole numbers \(e\.g\. {top} would become {int(float(top))}\)$"):
        act("rows.fill", df, {"columns": ["V"], "method": "value", "value": value})
    fits = pl.DataFrame({"V": pl.Series([2**60, None], dtype=dtype)})  # as before: a decimal number keeps it
    filled = act("rows.fill", fits, {"columns": ["V"], "method": "value", "value": value})
    assert filled.schema["V"] == pl.Float64 and filled["V"][0] == 2**60


@pytest.mark.parametrize(
    ("dtype", "value", "becomes"),
    [
        (pl.Int8, "12345678901234567891", 12345678901234567168),
        (pl.Int64, "-12.345.678.901.234.567.891", -12345678901234567168),
        (pl.Int64, "9007199254740993,5", 9007199254740994),
        (pl.UInt64, "123456789012345678901", 123456789012345683968),
        (pl.Int128, str(2**127 + 1), 2**127),
        (pl.UInt128, str(2**128 + 1), 2**128),
        (pl.Int64, str(2**200 + 1), 2**200),
    ],
)
def test_filling_whole_numbers_with_a_typed_number_that_decimal_numbers_round_says_so(act, dtype, value, becomes):
    """A typed number that the column's type can't hold makes it decimal numbers, which keep about
    15 digits: the number changed without a word (12345678901234567891 became 12345678901234567168)."""
    df = pl.DataFrame({"V": pl.Series([1, None], dtype=dtype)})
    message = rf"^'{re.escape(value)}' doesn't fit column 'V': with it the column holds decimal numbers, which keep about 15"
    with pytest.raises(ActionError, match=message + rf" digits, so it would become {becomes}$"):
        act("rows.fill", df, {"columns": ["V"], "method": "value", "value": value})
    kept = act("rows.fill", df, {"columns": ["V"], "method": "value", "value": str(becomes)})  # as before: it stays
    assert int(kept["V"][1]) == becomes


@pytest.mark.parametrize(
    ("value", "becomes"),
    [
        ("1234567890123456.78", "1234567890123456.8"),
        ("123456789,123456789", "123456789.12345679"),
        ("-0.1234567890123456789", "-0.12345678901234568"),
        ("0.0000123456789012345678", "0.000012345678901234568"),
    ],
)
def test_filling_whole_numbers_with_decimal_places_that_decimal_numbers_round_says_so(act, value, becomes):
    """Only the whole part was checked: 1234567890123456.78 became 1234567890123456.8 without a word."""
    df = pl.DataFrame({"V": pl.Series([1, None], dtype=pl.Int64)})
    message = rf"^'{re.escape(value)}' doesn't fit column 'V': with it the column holds decimal numbers, which keep about 15"
    with pytest.raises(ActionError, match=message + rf" digits, so it would become {re.escape(becomes)}$"):
        act("rows.fill", df, {"columns": ["V"], "method": "value", "value": value})


@pytest.mark.parametrize(
    ("value", "cell"),
    [
        ("0.1", 0.1),
        ("1,5", 1.5),
        ("2.50", 2.5),
        ("1.234,56", 1234.56),
        ("-0.5", -0.5),
        ("1,234,567.25", 1234567.25),
        ("1.234.567,25 €", 1234567.25),
        ("1e-5", 0.00001),
        ("1" + "0" * 37, 1e37),  # stopped: the cell shows the typed number
    ],
)
def test_filling_whole_numbers_with_a_number_that_decimal_numbers_keep(act, value, cell):
    df = pl.DataFrame({"V": pl.Series([1, None], dtype=pl.Int64)})
    filled = act("rows.fill", df, {"columns": ["V"], "method": "value", "value": value})
    assert filled.schema["V"] == pl.Float64 and filled["V"].to_list() == [1.0, cell]


def test_a_list_with_a_value_the_column_can_not_hold(act):
    df = pl.DataFrame({"Name": ["a", "b"], "Qty": pl.Series([1, 2], dtype=pl.Int8)})
    assert names(flt(act, df, ("Qty", "in", "1; 300; -1"))) == ["a"]
    assert names(flt(act, df.with_columns(pl.col("Qty").cast(pl.UInt8)), ("Qty", "in", "2; 300; -1"))) == ["b"]


def test_lists_of_decimal_numbers_keep_their_decimals(act):
    df = pl.DataFrame({"Name": ["a", "b"], "Net": [1.5, 2.0]})
    assert names(flt(act, df, ("Net", "in", "1,5"))) == ["a"]
    assert names(flt(act, df, ("Net", "not_in", "1,5; 7"))) == ["b"]


def test_sort_many_texts_like_excel(act):
    words = ["Zebra", "apfel", "Äpfel", "Apfel", "Özdemir", "Straße", "Strasse", "élan", "日本", None]
    df = pl.DataFrame({"Name": words * 5_000, "Nr": range(50_000)})  # many repeated values
    out = act("rows.sort", df, {"by": [{"column": "Name"}]})
    first = ["apfel", "Äpfel", "Apfel", "élan", "Özdemir", "Straße", "Strasse", "Zebra", "日本", None]
    assert out.unique("Name", maintain_order=True)["Name"].to_list() == first
    assert out["Nr"][:6].to_list() == [1, 2, 3, 11, 12, 13]  # equal values keep their order


@pytest.mark.parametrize("operator", ["=", "!=", ">", ">=", "<", "<=", "in", "not_in"])
def test_a_column_of_time_spans_says_that_a_typed_value_cant_be_used(act, operator):
    conditions = [{"column": "V", "operator": operator, "value": "1"}]
    with pytest.raises(ActionError, match="Column 'V' holds time spans: a typed value can't be used with it"):
        act("rows.filter", pl.DataFrame({"V": [dt.timedelta(hours=1)]}), {"conditions": conditions})


MOMENTS = [dt.datetime(2025, 12, 31, 8, 30), dt.datetime(2025, 12, 31, 9, 15, 0, 500_000), None]
TEXTS = pl.DataFrame(
    {
        "Name": ["a", "b", "c"],
        "When": MOMENTS,
        "Berlin": pl.Series(MOMENTS).dt.replace_time_zone("Europe/Berlin"),
        "Nanos": pl.Series(MOMENTS, dtype=pl.Datetime("ns")) + pl.Series([0, 1, 0], dtype=pl.Duration("ns")),
        "Start": [dt.time(8, 30), dt.time(8, 30, 0, 500_000), None],
        "Net": [17.0, 2.5, None],
        "Big": [1e16, -0.0, None],
        "Span": [dt.timedelta(days=1, hours=2, minutes=3), dt.timedelta(seconds=1.5), None],
        "Exact": pl.Series([D("5.00"), D("1.25"), None], dtype=pl.Decimal(10, 2)),
        "Day": [dt.date(2025, 12, 31), dt.date(2026, 1, 1), None],
        "Paid": [True, False, None],
    }
)


@pytest.mark.parametrize(
    ("column", "operator", "value", "expected"),
    [
        ("When", "ends", "08:30:00", "a"),  # Polars wrote 2025-12-31 08:30:00.000000
        ("When", "ends", "09:15:00.500", "b"),
        ("When", "contains", "000000", ""),
        ("Berlin", "ends", "08:30:00", "a"),  # the local time, without +01:00
        ("Berlin", "contains", "+01", ""),
        ("Nanos", "ends", ":00.500000001", "b"),
        ("Nanos", "ends", "08:30:00", "a"),
        ("Start", "ends", "08:30:00", "a"),  # Polars wrote 08:30:00 for 08:30:00.5 too
        ("Start", "contains", "00.5", "b"),
        ("Net", "ends", "17", "a"),  # not 17.0
        ("Net", "contains", ".0", ""),
        ("Big", "starts", "10000000000000000", "a"),  # not 1e16
        ("Big", "contains", "e", ""),
        ("Big", "not_contains", "-", "abc"),  # 0, not -0.0
        ("Span", "contains", "2h", "a"),  # it stopped: a typed value couldn't be used with time spans
        ("Span", "starts", "1D", "a"),
        ("Span", "ends", "500ms", "b"),
        ("Span", "not_contains", "d", "bc"),
        ("Exact", "ends", ".00", "a"),  # as before
        ("Day", "starts", "2025-12", "a"),
        ("Paid", "starts", "TR", "a"),
    ],
)
def test_contains_starts_and_ends_look_at_the_text_of_values_that_are_no_text(act, column, operator, value, expected):
    """As Split column and Pivot write them (``dtypes.text_expr``): Polars' own text has other
    digits, the offset of a time zone, and no fraction of a second for a time."""
    assert names(flt(act, TEXTS, (column, operator, value))) == list(expected)


class Thing:
    """A value of a plugin's own type."""

    def __str__(self):
        return "thing"


NESTED = pl.DataFrame(
    {
        "Name": ["a", "b", "c"],
        "Tags": [["x", "y"], [], None],
        "Sizes": pl.Series([[1, 2], [3, 4], None], dtype=pl.Array(pl.Int64, 2)),
        "Pair": [{"x": 1, "y": "a"}, {"x": 2, "y": None}, None],
        "Own": pl.Series([Thing(), Thing(), None], dtype=pl.Object),
    }
)


@pytest.mark.parametrize("operator", ["=", "!=", ">", ">=", "<", "<=", "contains", "not_contains", "starts", "ends", "in", "not_in"])
@pytest.mark.parametrize(
    ("column", "message"),
    [
        ("Tags", r"^Column 'Tags' holds lists, which Filter rows can't compare .*LIST_CONTAINS\(\[Tags\], 'a'\)$"),
        ("Sizes", r"^Column 'Sizes' holds lists, which Filter rows can't compare .*LIST_CONTAINS\(\[Sizes\], 1\)$"),
        ("Pair", r"^Column 'Pair' holds records, which Filter rows can't compare .*STRUCT_EXTRACT\(\[Pair\], 'x'\) = 1$"),
        ("Own", r"^Column 'Own' holds values of a plugin's own type, which Filter rows can't compare with a value$"),
    ],
)
def test_lists_and_records_say_that_filter_rows_cant_compare_them(act, operator, column, message):
    """Before, Polars stopped with "cannot cast List type", "'is_in' cannot check for Struct…" or
    "cannot cast 'Object' type", and a record was compared as text without a word."""
    with pytest.raises(ActionError, match=message):
        flt(act, NESTED, (column, operator, "a"))


def test_lists_and_records_can_be_empty_or_not(act):
    for column in ("Tags", "Sizes", "Pair", "Own"):
        assert names(flt(act, NESTED, (column, "empty", ""))) == ["c"], column
        assert names(flt(act, NESTED, (column, "not_empty", ""))) == ["a", "b"], column


def test_the_formula_of_the_message_for_lists_and_records_works(act):
    """What the message proposes, with the name of the column written for a formula."""
    df = NESTED.rename({"Tags": "Tags]", "Pair": "It's"}).with_columns(pl.Series("It's", [{"it's": 1}, {"it's": 2}, None]))
    with pytest.raises(ActionError, match=r"LIST_CONTAINS\(\[Tags\]\]\], 'a'\)") as raised:
        flt(act, df, ("Tags]", "contains", "x"))
    formula = re.search(r"LIST_CONTAINS\(.*\)", str(raised.value)).group().replace("'a'", "'x'")
    assert names(act("rows.filter_formula", df, {"condition": formula})) == ["a"]
    with pytest.raises(ActionError, match=r"STRUCT_EXTRACT\(\[It's\], 'it''s'\) = 1") as raised:
        flt(act, df, ("It's", "=", "1"))
    formula = re.search(r"STRUCT_EXTRACT\(.*", str(raised.value)).group()
    assert names(act("rows.filter_formula", df, {"condition": formula})) == ["a"]


MORNING = dt.datetime(2025, 12, 31, 8, 30)
ITEMS = {  # the first row holds the value of the example, if there is one; None: any list or record
    "Texts": pl.Series([["a", "b"], ["c"], None]),
    "Ids": pl.Series([[1, 2], [3], None]),
    "Rates": pl.Series([[1.5], [2.5], None]),
    "Amounts": pl.Series([[D("1.50")], [D("2.00")], None], dtype=pl.List(pl.Decimal(10, 2))),
    "Flags": pl.Series([[True], [False], None]),
    "Days": pl.Series([[dt.date(2025, 12, 31)], [dt.date(2026, 1, 1)], None]),
    "Millis": pl.Series([[MORNING], [MORNING.replace(hour=9)], None], dtype=pl.List(pl.Datetime("ms"))),
    "Stamps": pl.Series([[MORNING], [MORNING.replace(hour=9)], None], dtype=pl.List(pl.Datetime("us"))),
    "Nanos": pl.Series([[MORNING], [MORNING.replace(hour=9)], None], dtype=pl.List(pl.Datetime("ns"))),
    "Zoned": pl.Series([[MORNING], [MORNING], None], dtype=pl.List(pl.Datetime("ns", "Europe/Berlin"))),
    "Starts": pl.Series([[dt.time(8, 30)], [dt.time(9)], None]),
    "Spans": pl.Series([[dt.timedelta(hours=1)], [dt.timedelta(hours=2)], None]),
    "Nanospans": pl.Series([[dt.timedelta(hours=1)], [dt.timedelta(hours=2)], None], dtype=pl.List(pl.Duration("ns"))),
    "Bytes": pl.Series([[b"a"], [b"b"], None]),
    "Nested": pl.Series([[["a"]], [["b"]], None]),
    "Deeper": pl.Series([[[1]], [[2]], None]),
    "Pairs": pl.Series([[{"x": 1, "y": "a"}], [{"x": 2, "y": "b"}], None]),
    "Empties": pl.Series([[None], [None], None], dtype=pl.List(pl.Null)),
    "Sizes": pl.Series([[1, 2], [3, 4], None], dtype=pl.Array(pl.Int64, 2)),
    "Person": pl.Series([{"name": "a", "age": 30}, {"name": "Bo", "age": 40}, None]),
    "Seen": pl.Series([{"at": MORNING}, {"at": MORNING.replace(hour=9)}, None]),
    "Hour": pl.Series([{"t": dt.time(8, 30)}, {"t": dt.time(9)}, None]),
    "Inner": pl.Series([{"l": ["a"]}, {"l": ["b"]}, None]),
    "Quoted": pl.Series([{"it's": 1}, {"it's": 2}, None]),
    "Lasting": pl.Series([{"d": dt.timedelta(hours=1)}, {"d": dt.timedelta(hours=2)}, None]),
    "Blank": pl.Series([{"n": None}, {"n": None}, None], dtype=pl.Struct({"n": pl.Null})),
}


@pytest.mark.parametrize("column", list(ITEMS))
def test_the_formula_of_the_message_runs_for_lists_and_records_of_every_type(act, column):
    """It always proposed LIST_CONTAINS(…, 'a') and STRUCT_EXTRACT(…) = 1: "Could not convert string
    'a' to INT64" for lists of numbers, and the same for lists of lists and records of texts. The
    example's value now has the type of the items (or of the record's first field)."""
    df = pl.DataFrame({"Name": list("abc"), column: ITEMS[column]})
    with pytest.raises(ActionError, match=rf"^Column '{column}' holds (lists|records), which Filter rows") as raised:
        flt(act, df, (column, "contains", "a"))
    formula = re.search(r"e\.g\. (.*)$", str(raised.value)).group(1)
    kept = names(act("rows.filter_formula", df, {"condition": formula}))
    if column == "Zoned":  # the example's time is one of DuckDB's time zone: it runs
        assert kept in ([], ["a"], ["a", "b"]), formula
    elif column == "Empties":  # no value of the type: any list that has items
        assert formula == "LEN([Empties]) > 0" and kept == ["a", "b"]
    elif column == "Blank":  # a record whose first field is never filled
        assert formula == "STRUCT_EXTRACT([Blank], 'n') IS NOT NULL" and kept == []
    else:
        assert kept == ["a"], formula


@pytest.mark.parametrize(
    ("column", "held"), [("Tags", "lists"), ("Sizes", "lists"), ("Pair", "records"), ("Own", "values of a plugin's own type")]
)
def test_filling_lists_and_records_with_a_fixed_value_says_that_a_typed_value_cant_be_used(act, column, held):
    """Before, Polars stopped with "cannot cast List type" or "conversion from `struct[2]` to `str`
    failed", or made every record text ({1,"a"}) without a word."""
    message = rf"^Column '{column}' holds {held}: a typed value can't be used with it$"
    with pytest.raises(ActionError, match=message):
        act("rows.fill", NESTED, {"columns": [column], "method": "value", "value": "x"})
    full = pl.DataFrame({column: NESTED[column].head(1).append(NESTED[column].tail(1))})  # no empty field in a record
    with pytest.raises(ActionError, match=message):
        act("rows.fill", full, {"columns": [column], "method": "value", "value": "x"})


def test_filling_lists_and_records_down_and_up_works(act):
    for column in ("Tags", "Sizes", "Pair", "Own"):
        first, second, _ = NESTED[column].to_list()
        filled = act("rows.fill", NESTED, {"columns": [column], "method": "down"})
        assert filled.schema[column] == NESTED.schema[column] and filled[column].to_list() == [first, second, second]
        assert act("rows.fill", NESTED, {"columns": [column], "method": "up"})[column].to_list() == [first, second, None]


def test_filling_a_column_of_time_spans_says_that_a_typed_value_cant_be_used(act):
    df = pl.DataFrame({"V": [dt.timedelta(hours=1), None]})
    with pytest.raises(ActionError, match="Column 'V' holds time spans: a typed value can't be used with it"):
        act("rows.fill", df, {"columns": ["V"], "method": "value", "value": "1"})


BINARY = pl.DataFrame({"Name": list("abcde"), "V": [b"abc", b"\x00\xff", None, b"", b"0x41"]})


@pytest.mark.parametrize(
    "operator, value, expected",
    [
        ("=", "abc", ["a"]),
        ("=", "", ["d"]),
        ("=", "0x41", []),  # the byte 0x41, the text A: no value
        ("=", "0x30783431", ["e"]),  # the bytes of the text 0x41
        ("!=", "abc", ["b", "c", "d", "e"]),
        (">", "a", ["a"]),
        (">=", "abc", ["a"]),
        ("<", "a", ["b", "d", "e"]),
        ("<=", "", ["d"]),
        ("in", "abc; 0x41", ["a"]),
        ("not_in", "abc; 0x41", ["b", "c", "d", "e"]),
        ("!=", "\ud800", ["a", "b", "c", "d", "e"]),  # half a character: a project file can hold it
    ],
)
def test_binary_data_is_compared_with_the_bytes_of_a_typed_value(act, operator, value, expected):
    assert names(flt(act, BINARY, ("V", operator, value))) == expected


@pytest.mark.parametrize(
    "operator, value, expected",
    [
        ("=", "0x00FF", ["b"]),
        ("=", " 0x00ff ", ["b"]),
        ("=", "0X00Ff", ["b"]),
        ("=", "0x616263", ["a"]),  # the text abc, as Change type to Text writes it
        ("=", "0x", ["d"]),  # no bytes
        ("!=", "0x00FF", ["a", "c", "d", "e"]),
        (">", "0x00", ["a", "b", "e"]),
        ("<", "0x0100", ["b", "d"]),
        ("in", "0x00FF; abc", ["a", "b"]),
        ("not_in", "0x00FF;0x", ["a", "c", "e"]),
        ("=", "0xZZ", []),  # no hex digits: the bytes of its text
        ("=", "00FF", []),  # without 0x: the bytes of its text
    ],
)
def test_binary_data_is_compared_with_the_bytes_of_hex_digits_after_0x(act, operator, value, expected):
    """As Change type to Text and Join texts write binary values (0x00FF), and as contains finds
    them. Before, *equals* and *is one of* compared the bytes of the text "0x00FF" and found no
    row."""
    assert names(flt(act, BINARY, ("V", operator, value))) == expected


@pytest.mark.parametrize("value", ["0x0FF", "0x0", " 0xABC "])
def test_an_odd_number_of_hex_digits_stops_the_step(act, value):
    message = rf"^'{value.strip()}' is not a binary value \(column 'V'\): write two hex digits for each byte, e\.g\. 0x00FF$"
    with pytest.raises(ActionError, match=message):
        flt(act, BINARY, ("V", "=", value))
    with pytest.raises(ActionError, match=message):
        flt(act, BINARY, ("V", "in", f"abc; {value}"))
    with pytest.raises(ActionError, match=message):
        act("rows.fill", BINARY, {"columns": ["V"], "method": "value", "value": value})


def test_binary_data_can_be_filled_with_the_bytes_of_a_typed_value(act):
    filled = act("rows.fill", BINARY, {"columns": ["V"], "method": "value", "value": "x"})
    assert filled.schema["V"] == pl.Binary
    assert filled["V"].to_list() == [b"abc", b"\x00\xff", b"x", b"", b"0x41"]
    filled = act("rows.fill", BINARY, {"columns": ["V"], "method": "value", "value": "0x00FF"})  # hex digits: those bytes
    assert filled["V"].to_list() == [b"abc", b"\x00\xff", b"\x00\xff", b"", b"0x41"]


@pytest.mark.parametrize(
    "operator, value, expected",
    [
        ("contains", "ff", ["b"]),
        ("contains", "abc", []),  # b"abc" is 0x616263
        ("not_contains", "FF", ["a", "c", "d", "e"]),
        ("ends", "0FF", ["b"]),  # without 0x: in the hex digits
    ],
)
def test_binary_data_with_bytes_that_are_no_text_is_searched_in_its_hex_digits(act, operator, value, expected):
    """As Join texts writes such a column (0x00FF). Before, Polars stopped with "invalid utf8"."""
    assert names(flt(act, BINARY, ("V", operator, value))) == expected
    assert names(flt(act, BINARY, ("V", "contains", "ff"), case_sensitive=True)) == []
    text = pl.DataFrame({"Name": ["a", "b", "c"], "V": [b"abc", "ä".encode(), None]})  # bytes that are all text stay text
    assert names(flt(act, text, ("V", "contains", "Ä"))) == ["b"]


@pytest.mark.parametrize(
    "operator, value, expected",
    [
        ("contains", "0xFF", ["b"]),  # the hex digits 0x00FF hold no 0xFF: it found no row
        ("contains", "0xff", ["b"]),
        ("contains", "0x41", []),  # the byte 0x41 (A); the text 0x41 is the bytes 0x30783431
        ("contains", "0x3431", ["e"]),
        ("not_contains", "0xFF", ["a", "c", "d", "e"]),
        ("starts", "0X00", ["b"]),
        ("starts", "0x6162", ["a"]),
        ("ends", "0xff", ["b"]),  # it found no row
        ("ends", "0x", ["a", "b", "d", "e"]),  # no bytes: as an empty text, at the end of every value
        ("contains", " 0xFF ", ["b"]),  # spaces around it, as equals reads them
        ("not_contains", " 0x3431", ["a", "b", "c", "d"]),
    ],
)
def test_binary_data_is_searched_for_the_bytes_of_hex_digits_after_0x(act, operator, value, expected):
    """As equals reads 0x00FF: those bytes. Before, contains, starts with and ends with looked for
    the text 0xFF in the hex digits of each value, so 0xFF wasn't found in 0x00FF."""
    assert names(flt(act, BINARY, ("V", operator, value))) == expected
    assert names(flt(act, BINARY, ("V", operator, value), case_sensitive=True)) == expected  # bytes have no case
    text = pl.DataFrame({"Name": ["a", "b"], "V": [b"abc", b"xyz"]})  # also where all bytes are text
    assert names(flt(act, text, ("V", "contains", "0x6263"))) == ["a"]
    with pytest.raises(ActionError, match=r"^'0xF' is not a binary value \(column 'V'\): write two hex digits for each byte"):
        flt(act, BINARY, ("V", operator, "0xF"))


def test_the_text_of_a_decimal_number_column_is_written_once(act, monkeypatch):
    """For contains, starts with and ends with: inside a filter, Polars ran the Python that writes
    it once for each thread and condition, so that 500 columns took 3 s (0.6.3: 0.2 s), and a
    column of two conditions took twice the time. Float32 values keep their own digits (0.1)."""
    calls = []
    written = dtypes._float_texts
    monkeypatch.setattr(dtypes, "_float_texts", lambda s: calls.append(s.len()) or written(s))
    df = pl.DataFrame(
        {
            "Name": list("abcd"),
            "Net": [3.0, 2.5, 1e16, None],
            "Rate": [0.5, 1.0, 17.25, -0.0],
            "Small": pl.Series([0.1, 3.0, None, 2.0], dtype=pl.Float32),
        }
    )
    conditions = [("Net", "contains", "17"), ("Net", "ends", "5"), ("Rate", "starts", "17"), ("Small", "ends", "0.1")]
    assert names(flt(act, df, *conditions, match="any")) == ["a", "b", "c"]
    assert 1 <= len(calls) <= 3  # at most once for each of the 3 columns
    calls.clear()
    assert names(flt(act, df, ("Rate", "=", "0"), ("Rate", "contains", "-"), match="any")) == ["d"]  # -0.0 is 0
    assert len(calls) == 1


def test_is_one_of_finds_the_decimal_numbers_of_32_bits_that_equals_finds(act):
    """A plugin's column of decimal numbers of 32 bits holds 0.1 as another number than one of 64
    bits: is one of compares in the column's type, as equals does. Before, is one of 0,1 found no
    row there."""
    df = pl.DataFrame({"Name": list("abc"), "Small": pl.Series([0.1, 7.0, None], dtype=pl.Float32)})
    assert names(flt(act, df, ("Small", "=", "0,1"))) == ["a"]
    assert names(flt(act, df, ("Small", "in", "0,1; 7"))) == ["a", "b"]
    assert names(flt(act, df, ("Small", "not_in", "0,1"))) == ["b", "c"]


DECIMALS = pl.DataFrame(
    {
        "Name": list("abcdefg"),
        "Net": [17.0, 2.5, 1e16, None, float("nan"), -0.0, 170.5],
        "Rate": [0.5, None, 17.25, 3.0, 1.0, 2.0, float("inf")],
        "Small": pl.Series([0.1, 3.0, None, 2.0, 0.25, 1.0, 17.0], dtype=pl.Float32),
        "Code": ["x17", "y", None, "17z", "", "a", "b"],
    }
)
CHECKS = [
    [("Net", "contains", "17")],
    [("Net", "contains", "NAN")],  # NaN, any case
    [("Net", "not_contains", "7"), ("Rate", "ends", "5")],
    [("Net", "starts", "1"), ("Net", "ends", ".5"), ("Small", "contains", "0.1")],
    [("Rate", "contains", "17"), ("Code", "contains", "17"), ("Net", "=", "17")],
    [("Small", "ends", "0.1"), ("Small", "not_contains", "2")],
    [("Net", "contains", "")],  # all rows but the empty one
    [("Rate", "not_contains", "zzz"), ("Net", "contains", "17")],  # the first keeps all rows
    [("Net", "contains", "zzz"), ("Rate", "contains", "17")],  # the first keeps none
]


@pytest.mark.parametrize("checks", CHECKS)
@pytest.mark.parametrize("match", ["any", "all"])
@pytest.mark.parametrize("keep", ["keep", "remove"])
@pytest.mark.parametrize("case_sensitive", [False, True])
@pytest.mark.parametrize("way", ["as it is", "columns together", "a column in rounds"])
def test_decimal_texts_in_rounds_keep_the_rows_of_the_filter(act, monkeypatch, checks, match, keep, case_sensitive, way):
    """The texts of decimal numbers are written in rounds of a limited number of values (several
    short columns in one, a long one in several), in parts, tested at once, and stop when the rows
    are decided; with many long columns the filter writes them itself. Holding all texts at once
    took 10 times the memory of the data (1M rows x 60 columns: 5.8 GB), and small rounds of one
    column each took 8 s for 4,000 columns of 66 rows. Here the limits are made small, so that a
    table of 7 rows takes these ways too: the rows of the filter that writes the texts itself."""
    from tafl.plugins import rows

    options = {"match": match, "keep": keep, "case_sensitive": case_sensitive}
    with monkeypatch.context() as inside:
        inside.setattr(rows, "_MORSEL", 0)
        inside.setattr(rows.pl, "thread_pool_size", lambda: 1)  # any decimal column is many of them
        expected = names(flt(act, DECIMALS, *checks, **options))
    if way == "columns together":
        monkeypatch.setattr(rows, "_PART", 3)  # 7 values of each column in parts of 3
        monkeypatch.setattr(rows, "_ROUND", 1000)
    elif way == "a column in rounds":
        monkeypatch.setattr(rows, "_PART", 2)
        monkeypatch.setattr(rows, "_ROUND", 3)  # 7 values in rounds of 3, 3, then 1 with the next column's first 2
    assert names(flt(act, DECIMALS, *checks, **options)) == expected


def test_a_long_table_writes_the_text_of_a_column_once_and_in_parts(act, monkeypatch):
    from tafl.plugins import rows

    calls = []
    written = dtypes._float_texts
    monkeypatch.setattr(dtypes, "_float_texts", lambda s: calls.append(s.len()) or written(s))
    monkeypatch.setattr(rows, "_PART", 3)
    monkeypatch.setattr(rows, "_ROUND", 9)  # the 3 parts of a column at the same time
    out = flt(act, DECIMALS, ("Net", "contains", "17"), ("Net", "ends", "5"), match="any")
    assert names(out) == ["a", "b", "g"] and calls == [3, 3, 3]  # 3 parts of Net, not one for each condition
    calls.clear()
    assert names(flt(act, DECIMALS, ("Rate", "not_contains", "zzz"), ("Net", "contains", "17"), match="any")) == list("abcdefg")
    assert len(calls) == 3  # the rows are decided after Rate's round: the rest of Net isn't written


_LONG = """
import ctypes
import time
from ctypes import wintypes

import polars as pl

from tafl.api.testing import StubContext
from tafl.core.registry import Registry


class Counters(ctypes.Structure):  # PROCESS_MEMORY_COUNTERS
    _fields_ = [("size", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
        (name, ctypes.c_size_t) for name in ("peak_set", "set", "a", "b", "c", "d", "used", "peak")
    ]


def memory():
    counters = Counters(ctypes.sizeof(Counters))
    process = ctypes.WinDLL("kernel32").GetCurrentProcess
    process.restype = wintypes.HANDLE
    read = ctypes.WinDLL("psapi").GetProcessMemoryInfo
    read.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    read(process(), ctypes.byref(counters), counters.size)
    return counters


rows = pl.int_range(0, 1_000_000, eager=True)
df = pl.DataFrame({f"c{i}": (rows + i) / 7 for i in range(6)})  # 45 MB
registry = Registry()
registry.load_builtin()
params = {"conditions": [{"column": c, "operator": "contains", "value": "zzz"} for c in df.columns], "match": "any"}
before = memory().used
start = time.perf_counter()
out = registry.actions["rows.filter"](df, params, StubContext())
assert out.height == 0
print((memory().peak - before) >> 20, time.perf_counter() - start)
"""


@pytest.mark.skipif(sys.platform != "win32", reason="reads the peak of the process with a Windows call")
def test_contains_on_long_decimal_columns_stays_small_in_memory():
    """With the texts of all decimal values at once, contains on 6 columns of 1M decimal numbers
    took 640 MB more (0.6.3: 75 MB), and 1M x 60 columns 5.8 GB. They are now written in parts
    and tested at once: about 230 MB more, also for more columns. In a process of its own,
    because only there the peak says something."""
    done = subprocess.run([sys.executable, "-c", _LONG], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-800:]
    grown, seconds = (float(number) for number in done.stdout.split())
    assert grown < 400 and seconds < 5, (grown, seconds)


_WIDE = """
import datetime as dt
import time
from decimal import Decimal

import polars as pl

from tafl.api.testing import StubContext
from tafl.core import Registry

registry = Registry()
registry.load_builtin()
fill, keep = registry.actions["rows.fill"], registry.actions["rows.filter"]
texts = pl.DataFrame({f"t{i}": ["a", None, " "] for i in range(4001)})
numbers = pl.DataFrame({f"n{i}": [1.5, None, 2.0] for i in range(4001)})
day = dt.datetime(2025, 1, 1, 8, 30)
stamps = pl.DataFrame({f"d{i}": pl.Series([day, None, day + dt.timedelta(milliseconds=1)], dtype=pl.Datetime("ms")) for i in range(4001)})
later = dt.datetime(2025, 1, 1, 8, 30, 0, 500)
decimals = pl.DataFrame({f"f{i}": [17.0, 2.5, 1e16, None] for i in range(4001)})
longer = pl.DataFrame({f"f{i}": [17.0, 2.5, 1e16, None] * 16 + [17.0, 2.5] for i in range(4001)})  # 66 rows
exact = pl.DataFrame({f"e{i}": pl.Series([Decimal("1.50"), None, Decimal("2")], dtype=pl.Decimal(10, 2)) for i in range(4001)})
steps = [
    # the text of decimal numbers: 17, 2.5, 10000000000000000 (Python wrote it in each thread of Polars)
    # (at most 4,000 conditions in one step)
    ("filter decimal texts", keep, decimals, {"conditions": [{"column": c, "operator": "contains", "value": "17"}
     for c in decimals.columns[:4000]]}, [(17.0,)]),
    # 264,066 values: each column written in a round of its own took 8 s
    ("filter decimal texts of 66 rows", keep, longer, {"conditions": [{"column": c, "operator": "contains", "value": "17"}
     for c in longer.columns[:4000]]}, [(17.0,)] * 17),
    ("fill texts", fill, texts, {"columns": texts.columns, "method": "value", "value": "x"}, [("a",), ("x",), ("x",)]),
    ("fill numbers", fill, numbers, {"columns": numbers.columns, "method": "value", "value": "0"}, [(1.5,), (0.0,), (2.0,)]),
    ("fill down", fill, texts, {"columns": texts.columns, "method": "down"}, [("a",), ("a",), ("a",)]),
    ("filter", keep, numbers, {"conditions": [{"column": c, "operator": ">", "value": "1,5"} for c in numbers.columns[:4000]]}, [(2.0,)]),
    # milliseconds become microseconds for the typed value
    ("fill date-times", fill, stamps, {"columns": stamps.columns, "method": "value", "value": "2025-01-01 08:30:00.0005"},
     [(day,), (later,), (day + dt.timedelta(milliseconds=1),)]),
    ("filter date-times", keep, stamps, {"conditions": [{"column": c, "operator": ">", "value": "2025-01-01 08:30:00.0005"}
     for c in stamps.columns[:4000]]}, [(day + dt.timedelta(milliseconds=1),)]),
    # exact decimals keep their type: decimal(10, 2), not decimal(38, 2)
    ("fill exact decimals", fill, exact, {"columns": exact.columns, "method": "value", "value": "0"},
     [(Decimal("1.50"),), (Decimal("0.00"),), (Decimal("2.00"),)]),
]
for label, action, df, params, rows in steps:
    start = time.perf_counter()
    out = action(df, params, StubContext())
    seconds = time.perf_counter() - start
    assert out.width == 4001 and out.rows() == [row * 4001 for row in rows], (label, out.shape)
    assert seconds < 5, f"{label} took {seconds:.1f} s"  # 30 s and more when every column made the table's schema anew
    assert out.schema == df.schema or label == "fill date-times", label
"""


def test_fill_and_filter_many_columns_quickly():
    """Fill empty values with a fixed value took 10 s for 2,000 text columns and 40 s for 4,000
    (0.6.2: 7 and 29 s), 72 s for 4,000 date-time columns (0.6.2: 55 s), and Filter rows with a
    condition for each of 4,000 columns 10 s, 23 s with a date-time (0.6.2 too): every column made
    the schema of the whole table anew, and read the typed value again. In a process of its own,
    so that a stack overflow of so many columns shows as a failed test."""
    done = subprocess.run([sys.executable, "-c", _WIDE], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, f"exit code {done.returncode:#x}: {done.stderr[-800:]}"


DAYS = pl.DataFrame({"Name": ["new year", "second"], "D": [dt.date(2025, 1, 1), dt.date(2025, 1, 2)]})


@pytest.mark.parametrize(
    "value",
    [
        "2025-01-01 08:30",
        "01.01.2025 08:30:15",
        "2025-01-01 23:59:59.999999",
        "2025-01-01 00:00:00.000000001",
        "2025-01-01 00:30",  # in the first hour
        "2025-01-01 00:00:01",
    ],
)
@pytest.mark.parametrize("operator", ["=", "!=", ">", "<=", "in", "fill"])
def test_a_date_with_a_time_of_day_on_a_date_column_stops(act, value, operator):
    """No date of the column equals 2025-01-01 08:30. Before, the time was dropped without a
    message: equals found 2025-01-01, and is greater than left it out. Midnight is the date."""
    message = rf"^'{re.escape(value)}' has a time of day, but column 'D' holds dates: use the date alone, or make the column date-times first \(Change type / format\)$"
    with pytest.raises(ActionError, match=message):
        if operator == "fill":
            act("rows.fill", pl.DataFrame({"D": [None]}, schema={"D": pl.Date}), {"columns": ["D"], "method": "value", "value": value})
        else:
            flt(act, DAYS, ("D", operator, f"2025-01-02; {value}" if operator == "in" else value))


@pytest.mark.parametrize("value", ["2025-01-01", "01.01.2025", "2025-01-01 00:00", "2025-01-01 00:00:00.000000", "01.01.25 00:00:00"])
def test_a_date_at_midnight_is_the_date(act, value):
    assert names(flt(act, DAYS, ("D", "=", value))) == ["new year"]
    assert names(flt(act, DAYS, ("D", ">", value))) == ["second"]
    assert act("rows.fill", pl.DataFrame({"D": [None]}, schema={"D": pl.Date}), {"columns": ["D"], "method": "value", "value": value})["D"][0] == dt.date(2025, 1, 1)


def test_a_date_time_parameter_with_a_time_on_a_date_column_stops(act):
    """{Now} is a date and a time: on a date column the step says to use a date parameter. A
    date-time parameter at midnight is the date, as before."""
    now = DateTimeText("2025-01-01 10:00:00.000500", dt.datetime(2025, 1, 1, 10, 0, 0, 500))
    with pytest.raises(ActionError, match=r"^'2025-01-01 10:00:00.000500' has a time of day, but column 'D' holds dates: use a parameter with a date, such as =TODAY\(\), or"):
        flt(act, DAYS, ("D", ">=", now))
    midnight = DateTimeText("2025-01-01 00:00:00", dt.datetime(2025, 1, 1))
    assert names(flt(act, DAYS, ("D", "=", midnight))) == ["new year"]


@pytest.mark.parametrize("unit", ["ms", "us", "ns"])
@pytest.mark.parametrize("zone", ["UTC", "Europe/Berlin", "America/New_York"])
@pytest.mark.parametrize(
    ("value", "moment"),
    [
        ("2025-12-31T08:30:00Z", dt.datetime(2025, 12, 31, 8, 30)),
        ("2025-12-31 08:30z", dt.datetime(2025, 12, 31, 8, 30)),
        ("2025-12-31 09:30:00+01:00", dt.datetime(2025, 12, 31, 8, 30)),
        ("2025-12-31T14:00:00+0530", dt.datetime(2025, 12, 31, 8, 30)),
        ("31.12.2025 03:30 -05", dt.datetime(2025, 12, 31, 8, 30)),
        ("2026-10-25 02:30:00+02:00", dt.datetime(2026, 10, 25, 0, 30)),  # the first 02:30 in Berlin: no clock check
        ("2026-10-25 02:30:00+01:00", dt.datetime(2026, 10, 25, 1, 30)),
    ],
)
def test_a_typed_date_time_with_a_time_zone_is_its_moment(act, unit, zone, value, moment):
    """On a column with a time zone: Z or an offset makes it one moment, whatever the column's
    zone. Before, the step stopped: "is not a date-time"."""
    at = pl.Series([moment, moment + dt.timedelta(minutes=1), None]).dt.replace_time_zone("UTC")
    df = pl.DataFrame({"Name": ["it", "later", "empty"], "At": at.dt.convert_time_zone(zone).dt.cast_time_unit(unit)})
    assert names(flt(act, df, ("At", "=", value))) == ["it"]
    assert names(flt(act, df, ("At", ">", value))) == ["later"]
    assert names(flt(act, df, ("At", "in", f"{value}; 2000-01-01"))) == ["it"]
    filled = act("rows.fill", df, {"columns": ["At"], "method": "value", "value": value})
    assert filled.schema["At"] == df.schema["At"]  # compared in UTC: Python's == of two zones is false in a repeated hour
    assert filled["At"].dt.convert_time_zone("UTC")[2] == moment.replace(tzinfo=dt.UTC)


def test_a_typed_date_time_with_a_time_zone_keeps_its_nanoseconds(act):
    at = pl.Series(["2025-12-31 08:30:00.000000001", "2025-12-31 08:30:00"]).str.to_datetime(time_unit="ns").dt.replace_time_zone("UTC")
    df = pl.DataFrame({"Name": ["1 ns later", "it"], "At": at.dt.convert_time_zone("Asia/Kolkata")})
    assert names(flt(act, df, ("At", "=", "2025-12-31T14:00:00.000000001+05:30"))) == ["1 ns later"]
    assert names(flt(act, df, ("At", "=", "2025-12-31T08:30:00.0000000005Z"))) == []  # between two nanoseconds
    us = df.with_columns(pl.col("At").dt.cast_time_unit("us"))
    assert names(flt(act, us, ("At", "=", "2025-12-31T08:30:00.000000001Z"))) == []  # between two of its microseconds


@pytest.mark.parametrize("value", ["2025-12-31T08:30:00Z", "2025-12-31 08:30+01:00"])
def test_a_typed_date_time_with_a_time_zone_on_a_column_without_one_stops(act, value):
    """Such a column has no moments, only the date and time as the grid shows them."""
    zone = value[-6:] if value[-6] in "+-" else "Z"
    naive = pl.DataFrame({"Name": ["a"], "At": [dt.datetime(2025, 12, 31, 8, 30)]})
    message = rf"^'{re.escape(value)}' has a time zone \({re.escape(zone)}\), but column 'At' has none: use the date and time without it, as the grid shows them$"
    for operator in ("=", "<", "in"):
        with pytest.raises(ActionError, match=message):
            flt(act, naive, ("At", operator, value))
    with pytest.raises(ActionError, match=message):
        act("rows.fill", naive, {"columns": ["At"], "method": "value", "value": value})
    with pytest.raises(ActionError, match=rf"^'{re.escape(value)}' has a time zone \({re.escape(zone)}\), but column 'D' holds dates: use the date alone$"):
        flt(act, DAYS, ("D", "=", value))
    assert names(flt(act, naive, ("At", "=", value[:16].replace("T", " ")))) == ["a"]  # without it


def test_a_date_time_parameter_with_an_offset_is_this_pcs_local_time_on_a_column_without_a_zone(act):
    """A fixed value such as 2025-12-31 08:30+00:00 is worked out as this PC's local time (its
    value); its text has the offset. On a column without a zone the value counts, as in formulas.
    Before, the step stopped: "is not a date-time"."""
    local = dt.datetime(2025, 12, 31, 9, 30)  # 08:30 in UTC on a PC in Berlin
    value = DateTimeText("2025-12-31 08:30+00:00", local)
    naive = pl.DataFrame({"Name": ["a", "b"], "At": [local, dt.datetime(2025, 12, 31, 8, 30)]})
    assert names(flt(act, naive, ("At", "=", value))) == ["a"]
    assert act("rows.fill", pl.DataFrame({"At": pl.Series([None], dtype=pl.Datetime("us"))}), {"columns": ["At"], "method": "value", "value": value})["At"][0] == local


@pytest.mark.parametrize(("value", "zoned"), [("2025-12-31T08:30", False), ("2025-12-31T08:30Z", True), ("2025-12-31T09:30+01:00", True), ("2025-12-31T08:30 -00", True)])
def test_a_typed_date_time_with_t_and_without_seconds(act, value, zoned):
    """2025-12-31T08:30 is a date-time, also with Z or an offset. Before, it was "not a date-time";
    with seconds (T08:30:00) it was one."""
    at = pl.Series([dt.datetime(2025, 12, 31, 8, 30), dt.datetime(2025, 12, 31, 9, 30), None])
    if zoned:  # 08:30 in UTC, which the grid shows as 09:30 in Berlin
        at = at.dt.replace_time_zone("UTC").dt.convert_time_zone("Europe/Berlin")
    df = pl.DataFrame({"Name": ["it", "later", "empty"], "At": at})
    assert names(flt(act, df, ("At", "=", value))) == ["it"]
    assert names(flt(act, df, ("At", "in", f"{value}; 2000-01-01T00:00"))) == ["it"]
    assert act("rows.fill", df, {"columns": ["At"], "method": "value", "value": value})["At"][2] == df["At"][0]


def test_a_typed_date_with_t_and_without_seconds_on_a_date_column(act):
    assert names(flt(act, DAYS, ("D", "=", "2025-01-01T00:00"))) == ["new year"]
    with pytest.raises(ActionError, match=r"^'2025-01-01T08:30' has a time of day, but column 'D' holds dates"):
        flt(act, DAYS, ("D", "=", "2025-01-01T08:30"))
    ctx = StubContext()  # on a text column: the warning that it compares texts, not dates
    out = act("rows.filter", pl.DataFrame({"Name": ["a"], "Text": ["2025"]}), {"conditions": [{"column": "Text", "operator": ">", "value": "2025-01-01T08:30"}]}, ctx)
    assert out.height == 0 and ctx.warnings and "not as dates" in ctx.warnings[0]


@pytest.mark.parametrize(
    ("zone", "local", "start"),
    [("Europe/Berlin", dt.datetime(2026, 10, 25, 2, 45), dt.datetime(2026, 10, 25, 0, 0)), ("America/New_York", dt.datetime(2026, 11, 1, 1, 45), dt.datetime(2026, 11, 1, 5, 0))],
)
def test_two_date_time_parameters_of_one_local_time_are_two_moments_in_one_step(act, pc_zone, zone, local, start):
    """{From} (=NOW() - INTERVAL 1 HOUR) and {To} (=NOW()) in the second pass of the hour that the clock
    change repeats have the same local time: the first and the second of its two moments. Before, one
    step read both as the moment of the first it met: >= {From} and < {To} kept no row."""
    pc_zone(zone)
    first, second = (DateTimeText(local.isoformat(sep=" "), local.replace(fold=fold)) for fold in (0, 1))
    at = pl.Series([start + dt.timedelta(minutes=15 * k) for k in range(12)], dtype=pl.Datetime("us")).dt.replace_time_zone("UTC")
    df = pl.DataFrame({"Name": [str(k) for k in range(12)], "At": at.dt.convert_time_zone(zone)})
    assert names(flt(act, df, ("At", ">=", first), ("At", "<", second))) == ["3", "4", "5", "6"]
    assert names(flt(act, df, ("At", "=", second), ("At", "=", first), match="any")) == ["3", "7"]


def test_typed_values_beyond_tafls_ranges_stop_filter_rows_and_fill(act):
    """A typed 1e400 became infinite and 1e-400 0, without a word; 17 digits on a column of decimal
    numbers compared (or filled in) another number; a typed date of the year 0 stopped with Python's
    words. Each one stops the step now, with a plain message; at the limits they work."""
    df = pl.DataFrame({"x": [1.5, None, 1e308], "i": [1, None, 3], "d": [dt.date(1, 1, 1), None, dt.date(9999, 12, 31)]})

    def kept(column, operator, value):
        return act("rows.filter", df, {"conditions": [{"column": column, "operator": operator, "value": value}]})["x"].to_list()

    assert kept("x", "<", "1.7976931348623157e308") == [1.5, 1e308]
    assert kept("x", ">", "2.2250738585072014e-308") == [1.5, 1e308]
    assert kept("x", "in", "123456789012345;1,5") == [1.5]  # 15 digits
    assert kept("d", "=", "0001-01-01") == [1.5] and kept("d", ">=", "9999-12-31") == [1e308]
    assert kept("i", ">", "1e400") == [] and kept("i", "<", "1e400") == [1.5, 1e308]  # whole numbers compare the digits
    stops = {
        ("x", "<", "1e400"): "'1e400' is too big for a decimal number (column 'x'): decimal numbers reach up to 1.7976931348623157e+308",
        ("x", ">", "1e-400"): "'1e-400' is too close to 0 for a decimal number (column 'x'): a value other than 0 needs to be at least 2.2250738585072014e-308",
        ("x", "=", "12345678901234567"): "'12345678901234567' has more digits than a decimal number keeps (about 15), so in column 'x' it would be 12345678901234568",
        ("x", "in", "1,5;1e400"): "'1e400' is too big for a decimal number (column 'x')",
        ("d", "=", "0000-12-31"): "'0000-12-31' is outside the years 1 to 9999 that Tafl takes in (column 'd')",
    }
    for (column, operator, value), message in stops.items():
        with pytest.raises(ActionError) as stop:
            kept(column, operator, value)
        assert str(stop.value).startswith(message), str(stop.value)
    for column, value in (("i", "1e400"), ("x", "1e400"), ("x", "0,1234567890123456789")):  # inf was filled in
        with pytest.raises(ActionError, match="too big for a decimal number|more digits than a decimal number keeps"):
            act("rows.fill", df, {"columns": [column], "method": "value", "value": value})
    filled = act("rows.fill", df, {"columns": ["x"], "method": "value", "value": "-1,7976931348623157e308"})
    assert filled["x"].to_list() == [1.5, -1.7976931348623157e308, 1e308]
    with pytest.raises(ActionError, match="'0000-01-01' is outside the years 1 to 9999 that Tafl takes in"):
        act("rows.fill", df, {"columns": ["d"], "method": "value", "value": "0000-01-01"})
    zoned = pl.DataFrame({"t": pl.Series([None, 0], dtype=pl.Int64).cast(pl.Datetime("us", "Asia/Tokyo"))})
    with pytest.raises(ActionError, match="'0000-12-31 23:00' is outside the years 1 to 9999 that Tafl takes in"):
        act("rows.filter", zoned, {"conditions": [{"column": "t", "operator": ">", "value": "0000-12-31 23:00"}]})


def test_typed_numbers_of_up_to_1000_digits_compare_and_longer_ones_stop(act):
    """A typed 1e999999999 against a column of whole numbers or exact decimals was written out with
    a billion digits before it was compared (about 34 s and 1 GB). Up to 1,000 digits before the
    decimal separator and 1,000 after it a number compares exactly, also beyond every column;
    beyond them every typed number of the step stops it at once, also in a list and for a column
    of decimal numbers."""
    df = pl.DataFrame(
        {"i": [1, None, 3], "d": pl.Series([D("1.50"), None, D("-2.25")], dtype=pl.Decimal(10, 2)), "x": [1.5, None, 2.5]}
    )

    def kept(column, operator, value):
        return act("rows.filter", df, {"conditions": [{"column": column, "operator": operator, "value": value}]})["i"].to_list()

    tiny = "0," + "0" * 999 + "1"  # 1,000 decimal places
    assert kept("i", "<", "1e999") == [1, 3] and kept("i", ">", "-" + "9" * 1000) == [1, 3]
    assert kept("d", ">", "-1e999") == [1, 3] and kept("d", "<", tiny) == [3] and kept("d", "in", f"{tiny};1,5") == [1]
    long_values = (
        ("i", "1e1000"),
        ("i", "-1e999999999"),
        ("i", "0," + "0" * 1000 + "1"),
        ("d", "1" * 1001),
        ("d", "0," + "0" * 1000 + "1"),
        ("d", "1e999999999"),
        ("x", "1e1000"),
        ("x", "1,5" + "0" * 1000),
    )
    for column, value in long_values:
        shown = value if len(value) <= 60 else value[:59] + "…"
        message = (
            f"'{shown}' has more digits than Tafl takes in (column '{column}'): a typed number has at most 1,000 before the "
            "decimal separator and 1,000 after it"
        )
        for operator in ("<", "in"):
            with pytest.raises(ActionError) as stop:
                kept(column, operator, value)
            assert str(stop.value) == message
    with pytest.raises(ActionError) as stop:
        act("rows.fill", df, {"columns": ["d"], "method": "value", "value": "1e999999999"})
    assert str(stop.value).startswith("'1e999999999' has more digits than Tafl takes in (column 'd')")
    places = "1,5" + "0" * 1000  # 1,001 decimal places for a column of whole numbers
    with pytest.raises(ActionError) as stop:
        act("rows.fill", df, {"columns": ["i"], "method": "value", "value": places})
    assert str(stop.value).startswith(f"'{places[:59]}…' has more digits than Tafl takes in (column 'i')")


@pytest.mark.parametrize("unit", ["ms", "us", "ns"])
def test_a_typed_date_time_counts_by_its_moment_in_utc_too(act, unit):
    """In a column with a time zone a typed date-time is the local time there: 9999-12-31 23:59:59 in
    New York is 10000-01-01 04:59:59 in UTC, which Python can't hold (Fill raised its OverflowError,
    Filter rows compared a moment that no value can be). It stops the step, as one typed with its
    offset; the last moment that Tafl takes in works."""
    zoned = pl.Series([dt.datetime(2025, 1, 1), None], dtype=pl.Datetime(unit)).dt.replace_time_zone("America/New_York")
    df = pl.DataFrame({"At": zoned})
    for value, shown in (
        ("9999-12-31 23:59:59.999", "10000-01-01 04:59:59.999"),
        ("9999-12-31 19:00", "10000-01-01 00:00:00"),
        ("9999-12-31T23:59:59-05:00", "10000-01-01 04:59:59"),
    ):
        message = (
            f"'{value}' is {shown} in UTC (column 'At', time zone {'-05:00' if 'T' in value else 'America/New_York'}), "
            "outside the years 1 to 9999 that Tafl takes in"
        )
        for operator in ("<", "in"):
            with pytest.raises(ActionError) as stop:
                act("rows.filter", df, {"conditions": [{"column": "At", "operator": operator, "value": value}]})
            assert str(stop.value) == message
        with pytest.raises(ActionError) as stop:
            act("rows.fill", df, {"columns": ["At"], "method": "value", "value": value})
        assert str(stop.value) == message
    last = "9999-12-31 18:59:59.999"
    assert act("rows.filter", df, {"conditions": [{"column": "At", "operator": "<", "value": last}]}).height == 1
    filled = act("rows.fill", df, {"columns": ["At"], "method": "value", "value": last})["At"]
    assert filled.to_physical()[1] == 253_402_300_799_999 * 10 ** {"ms": 0, "us": 3, "ns": 3}[unit]  # in UTC (ns: microseconds)
    berlin = pl.DataFrame({"At": pl.Series([dt.datetime(2025, 1, 1)], dtype=pl.Datetime("us")).dt.replace_time_zone("Europe/Berlin")})
    with pytest.raises(ActionError, match=r"^'0001-01-01 00:00' is 0000-12-31 23:06:32 in UTC \(column 'At', time zone Europe/Berlin\)"):
        act("rows.filter", berlin, {"conditions": [{"column": "At", "operator": ">", "value": "0001-01-01 00:00"}]})


def test_filter_rows_takes_up_to_4000_conditions(act):
    """More stop before the work starts: split them into several steps."""
    df = pl.DataFrame({"x": [1, 2]})
    conditions = [{"column": "x", "operator": "!=", "value": str(n)} for n in range(3, 4004)]
    assert act("rows.filter", df, {"conditions": conditions[:4000]})["x"].to_list() == [1, 2]
    with pytest.raises(ActionError) as stop:
        act("rows.filter", df, {"conditions": conditions[:4001]})
    assert str(stop.value) == "Filter rows has 4,001 conditions, more than the 4,000 that one step takes: split it into several steps"


def test_a_16_digit_typed_number_that_a_decimal_number_changes_stops(act):
    """9007199254740993 has 16 digits, and a decimal number makes it 9007199254740992: on a column
    of decimal numbers it stops Filter rows and Fill, as a longer one does; 15 digits are kept."""
    df = pl.DataFrame({"x": [1.5, None]})
    message = (
        "'9007199254740993' has more digits than a decimal number keeps (about 15), so in column 'x' it would be "
        "9007199254740992"
    )
    for action, params in (
        ("rows.filter", {"conditions": [{"column": "x", "operator": "=", "value": "9007199254740993"}]}),
        ("rows.fill", {"columns": ["x"], "method": "value", "value": "9007199254740993"}),
    ):
        with pytest.raises(ActionError) as stop:
            act(action, df, params)
        assert str(stop.value) == message
    assert act("rows.fill", df, {"columns": ["x"], "method": "value", "value": "900719925474099"})["x"][1] == 900719925474099.0
