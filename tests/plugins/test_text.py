import datetime as dt
import re
import subprocess
import sys
import threading
from decimal import Decimal

import polars as pl
import pytest

import tafl.plugins.text as text_plugin
from tafl.api import ActionError, Cancelled, Context, dtypes, expressions
from tafl.api.parameters import DateTimeText
from tafl.api.testing import StubContext
from tafl.core import Engine, Parameter, Project
from tafl.core import parameters as core_parameters


def replace(act, df, columns, pairs, ctx=None, **options):
    params = {"columns": columns, "replacements": [{"find": f, "replace": r} for f, r in pairs], **options}
    return act("text.replace", df, params, ctx)


def unchanged(out: pl.DataFrame, df: pl.DataFrame) -> bool:
    """Whether the table is as it was, with its types (DataFrame.equals doesn't compare them)."""
    return out.schema == df.schema and out.equals(df)


def test_replace_whole_values(act):
    df = pl.DataFrame({"s": ["open", "OPEN", "done", None, " "]})
    out = replace(act, df, ["s"], [("open", "o"), ("", "missing"), ("done", "")], case_sensitive=False)
    assert out["s"].to_list() == ["o", "o", None, "missing", "missing"]


def test_replace_inside_text_and_regex(act):
    df = pl.DataFrame({"s": ["a-b-A", "Price: $5"]})
    assert replace(act, df, ["s"], [("a", "x")], match="contains")["s"].to_list() == ["x-b-A", "Price: $5"]
    assert replace(act, df, ["s"], [("a", "$")], match="contains", case_sensitive=False)["s"].to_list() == ["$-b-$", "Price: $5"]
    regex = replace(act, df, ["s"], [(r"(\w)-(\w)", "$2+$1")], match="regex")
    assert regex["s"].to_list() == ["b+a-A", "Price: $5"]
    with pytest.raises(ActionError, match="Invalid regular expression"):
        replace(act, df, ["s"], [("(", "x")], match="regex")


CODE = r"^([A-Z]+)([0-9]+)$"


@pytest.mark.parametrize(
    ("replace_with", "expected"),
    [
        ("$1_$2", "PA_1004"),  # before: 1004 (the library read $1_ as a group named "1_")
        ("$1a$2", "PAa1004"),
        ("$1-$2", "PA-1004"),  # as before
        ("${1}_${2}", "PA_1004"),
        ("${01}${+2}", "PA1004"),  # as the library reads them
        ("$0!", "PA1004!"),
        ("$$1", "$1"),  # $$ is a $ sign
        ("US$ $2", "US$ 1004"),  # a $ that names no group too
        ("${1", "${1"),
        ("$", "$"),
        (r"\1-\2", r"\1-\2"),  # a backslash is a normal character, as before
        (r"\0!", r"\0!"),
        (r"\\1", r"\\1"),
        (r"$1\\2", r"PA\\2"),
        (r"C:\data\$2", r"C:\data\1004"),
        (r"D:\Archiv\2026\$1", r"D:\Archiv\2026\PA"),
        (r"\\server\$1", r"\\server\PA"),
        ("\\", "\\"),
    ],
)
def test_replace_with_the_groups_of_a_regular_expression(act, replace_with, expected):
    df = pl.DataFrame({"c": ["PA1004", "x"]})
    out = replace(act, df, ["c"], [(CODE, replace_with)], match="regex")
    assert out["c"].to_list() == [expected, "x"]
    upper = replace(act, df, ["c"], [(CODE.lower(), replace_with)], match="regex", case_sensitive=False)
    assert upper["c"].to_list() == [expected, "x"]


@pytest.mark.parametrize(
    ("replace_with", "expected"),
    [
        ("US$", "US$1004"),
        ("$$", "$1004"),
        ("$0!", "PA!1004"),
        ("${0}", "PA1004"),
        ("[$0]", "[PA]1004"),
        ("$ 5", "$ 51004"),
    ],
)
def test_a_regular_expression_without_punctuation_writes_the_match_and_the_signs(act, replace_with, expected):
    """A regular expression without punctuation (PA) is a plain text for the library: up to Polars
    2.0 it then wrote the "Replace with" that Tafl gives it as it is, US$ as US$$ and $0! as ${0}!.
    It writes the match and the $ signs as for any other regular expression now."""
    df = pl.DataFrame({"c": ["PA1004", "x"]})
    out = replace(act, df, ["c"], [("PA", replace_with)], match="regex")
    assert out["c"].to_list() == [expected, "x"]
    upper = replace(act, df, ["c"], [("pa", replace_with)], match="regex", case_sensitive=False)
    assert upper["c"].to_list() == [expected, "x"]


def test_replace_with_named_groups(act):
    df = pl.DataFrame({"c": ["PA1004"]})
    named = r"^(?P<L>[A-Z]+)(?P<N>[0-9]+)$"
    for replace_with, expected in [("${L}_${N}", "PA_1004"), ("$L-$N", "PA-1004"), ("$2/$1", "1004/PA"), (r"\2_$1", r"\2_PA")]:
        assert replace(act, df, ["c"], [(named, replace_with)], match="regex")["c"].to_list() == [expected]
    with pytest.raises(ActionError) as raised:  # the name is the longest one: L_, as before
        replace(act, df, ["c"], [(named, "$L_$N")], match="regex")
    assert str(raised.value) == r"Replace with '$L_$N': the regular expression '" + named + "' has no group named 'L_'. For a $ sign, write $$"


@pytest.mark.parametrize(
    ("replace_with", "problem"),
    [
        ("$3", "has no group 3. For a $ sign, write $$"),
        ("${3}", "has no group 3"),
        ("Price: $amount", "has no group named 'amount'. For a $ sign, write $$"),
        ("${amount}", "has no group named 'amount'"),
    ],
)
def test_a_group_that_the_expression_doesnt_have_stops_replace(act, replace_with, problem):
    """The regex library wrote nothing for it: "Price: $amount" would lose the amount."""
    ctx = StubContext()
    with pytest.raises(ActionError) as raised:
        replace(act, pl.DataFrame({"c": ["PA1004"]}), ["c"], [("x", "y"), (CODE, replace_with)], ctx, match="regex")
    assert str(raised.value) == f"Replace with '{replace_with}': the regular expression '{CODE}' {problem}"
    assert ctx.warnings == []


@pytest.mark.parametrize(
    ("pairs", "warning", "written"),
    [
        ([(CODE, r"\1-\2")], r"Replace with '\1-\2': \1 is the text \1; group 1 is written $1", r"\1-\2"),
        ([(CODE, r"$1/\2"), (CODE, r"\1")], r"Replace with '$1/\2': \2 is the text \2; group 2 is written $2", r"PA/\2"),
        ([(CODE, r"D:\Archiv\2026\$1")], None, r"D:\Archiv\2026\PA"),  # no group 2026: a path
        ([(CODE, r"\0 and \3")], None, r"\0 and \3"),  # group 0 is the whole value, and there is no group 3
        ([(CODE, "$1-$2")], None, "PA-1004"),
    ],
)
def test_a_backslash_before_the_number_of_a_group_gives_a_warning(act, pairs, warning, written):
    """A backslash is a normal character in "Replace with", as before: \\1 is the text \\1. Where
    the expression has that group, the step says once how a group is written; the values stay."""
    ctx = StubContext()
    out = replace(act, pl.DataFrame({"c": ["PA1004"]}), ["c"], pairs, ctx, match="regex")
    assert ctx.warnings == ([warning] if warning else []) and out["c"].to_list() == [written]
    for match in ("whole", "contains"):  # they read no groups: no warning
        quiet = StubContext()
        replace(act, pl.DataFrame({"c": ["PA1004"]}), ["c"], [("PA1004", r"\1")], quiet, match=match)
        assert quiet.warnings == []


def test_only_a_regular_expression_has_groups(act):
    df = pl.DataFrame({"c": ["PA1004"]})
    for match, case_sensitive in (("whole", True), ("whole", False), ("contains", True), ("contains", False)):
        out = replace(act, df, ["c"], [("PA1004", r"$1_\1$$\\2")], match=match, case_sensitive=case_sensitive)
        assert out["c"].to_list() == [r"$1_\1$$\\2"]


def test_replace_in_number_columns(act):
    """A text that is no number makes a column of whole numbers text. Before, the warning said that it
    "isn't an integer"."""
    df = pl.DataFrame({"n": [0, 1, None]})
    assert replace(act, df, ["n"], [("0", "100"), ("", "-1")])["n"].to_list() == [100, 1, -1]
    ctx = StubContext()
    out = replace(act, df, ["n"], [("0", "zero")], ctx)
    assert out["n"].to_list() == ["zero", "1", None]
    assert ctx.warnings == ["'n' was converted to text because 'zero' isn't a number"]


KEEPS = "'v' was converted to text: Replace keeps the type only of numbers, dates, date-times and true/false values"


@pytest.mark.parametrize(
    ("values", "pairs", "warning"),
    [
        pytest.param([1.5, 2.0], [("1,5", "x")], "'v' was converted to text because 'x' isn't a number", id="number"),
        pytest.param([dt.date(2025, 1, 2)], [("02.01.2025", "soon")], "'v' was converted to text because 'soon' isn't a date", id="date"),
        pytest.param([dt.datetime(2025, 1, 2, 8)], [("x", "")], "'v' was converted to text because 'x' isn't a date-time", id="date-time"),
        pytest.param([True, None], [("ja", "maybe")], "'v' was converted to text because 'maybe' isn't true or false", id="true/false"),
        pytest.param([dt.time(8)], [("08:00:00", "09:00:00")], KEEPS, id="time"),
        pytest.param([dt.timedelta(hours=1)], [("1h", "2h")], KEEPS, id="time span"),
        pytest.param([b"a"], [("a", "b")], KEEPS, id="binary"),
        pytest.param(pl.Series([None, None], dtype=pl.Null), [("", "x")], KEEPS, id="empty"),
        pytest.param(pl.Series(["a"], dtype=pl.Categorical), [("a", "b")], None, id="categories"),
    ],
)
def test_replace_of_whole_values_says_why_a_column_became_text(act, values, pairs, warning):
    """In plain words, with the value that isn't one of the column's type. Before: "'v' was
    converted to text because a value isn't a Time", also when Find and Replace with were times:
    Replace keeps no time in its type. The type of categories is called text: no warning."""
    ctx = StubContext()
    out = replace(act, pl.DataFrame({"v": values}), ["v"], pairs, ctx)
    assert out.schema["v"] == pl.String and ctx.warnings == ([warning] if warning else [])


def test_clean_text(act):
    df = pl.DataFrame({"s": ["  müller  gmbh ", "a\nb", "   "], "zip": [1067, 80331, None]})
    out = act(
        "text.clean",
        df,
        {"columns": ["s"], "collapse_spaces": True, "line_breaks": True, "case": "title"},
    )
    assert out["s"].to_list() == ["Müller Gmbh", "A B", None]
    padded = act("text.clean", df, {"columns": ["zip"], "pad_length": 5})
    assert padded["zip"].to_list() == ["01067", "80331", None]


def test_clean_text_of_a_column_named_twice_cleans_it_once(act):
    """Only a project file written by hand or by a program can name a column twice: the result is
    that of the name once. Before, the step stopped with a technical message."""
    df = pl.DataFrame({"s": ["  müller  gmbh ", "a\nb", "   "], "zip": [1067, 80331, None]})
    params = {"collapse_spaces": True, "line_breaks": True, "case": "title", "pad_length": 12, "pad_char": "."}
    twice = act("text.clean", df, {"columns": ["s", "zip", "s"], **params})
    assert twice.equals(act("text.clean", df, {"columns": ["s", "zip"], **params}))
    assert twice["s"].to_list() == [".Müller Gmbh", ".........A B", "............"]


def test_invalid_regular_expressions_say_why(act):
    df = pl.DataFrame({"s": ["abc"]})
    with pytest.raises(ActionError, match=r"^Invalid regular expression '\(abc': unclosed group$"):
        replace(act, df, ["s"], [("a", "b"), ("(abc", "x")], match="regex")
    with pytest.raises(ActionError, match=r"'a\{2,1\}': invalid repetition count range"):
        replace(act, df, ["s"], [("a{2,1}", "x")], match="regex", case_sensitive=False)


def test_replace_typed_values(act):
    df = pl.DataFrame({"d": [dt.date(2025, 12, 31), None], "n": [1234567890123456789, 1234567890123456768]})
    out = replace(act, df, ["d"], [("31.12.25", "01.01.26")])
    assert out["d"].to_list() == [dt.date(2026, 1, 1), None]
    out = replace(act, df, ["n"], [("1234567890123456789", "1")])
    assert out["n"].to_list() == [1, 1234567890123456768]


def test_a_typed_number_is_read_as_in_filter_rows_and_fill(act):
    """Replace read 1.000 as 1, with the point as the decimal separator, while Filter rows and Fill
    read it as 1000; and 1,000.50 was no number, so the column became text. Now Replace reads typed
    numbers as they do: with both separators the last one is the decimal one; a point alone splits
    thousands when groups of three digits follow it (1.000), else it is the decimal point (1.5)."""
    df = pl.DataFrame(
        {
            "N": [1, 1000, None],
            "F": [1.0, 1000.5, 1.5],
            "E": pl.Series([Decimal("1"), Decimal("1000"), None], dtype=pl.Decimal(10, 2)),
        }
    )
    assert replace(act, df, ["N"], [("1.000", "7")])["N"].to_list() == [1, 7, None]
    assert replace(act, df, ["E"], [("1.000", "7")])["E"].to_list() == [Decimal("1"), Decimal("7"), None]
    ctx = StubContext()
    assert replace(act, df, ["F"], [("1,000.50", "2"), ("1.5", "3")], ctx)["F"].to_list() == [1.0, 2.0, 3.0]
    assert replace(act, df, ["F"], [("1.0000", "9")], ctx)["F"].to_list() == [9.0, 1000.5, 1.5]
    assert ctx.warnings == []
    kept = act("rows.filter", df, {"conditions": [{"column": "N", "operator": "=", "value": "1.000"}]})
    filled = act("rows.fill", df, {"columns": ["N"], "method": "value", "value": "1.000"})
    assert kept["N"].to_list() == [1000] and filled["N"].to_list() == [1, 1000, 1000]


@pytest.mark.parametrize(
    ("typed", "number"),
    [("-€1.000", -1000.0), ("-$1.000", -1000.0), ("€1.000", 1000.0), ("1.000 €", 1000.0), ("1.000-", -1000.0), ("-1.000 €", -1000.0)],
)
def test_a_typed_number_with_a_currency_sign_or_a_minus_at_the_end_is_read_the_same_everywhere(act, typed, number):
    """The separator was decided on the text as typed, so that Filter rows, Fill and Replace read
    these as ±1 (1.000 alone is 1000), while Change type (Comma) read them as ±1000; 0.6.4 said
    "'-€1.000' is not a number". All read them as ±1000 now."""
    df = pl.DataFrame({"Amount": [-1000.0, -1.0, 1.0, 1000.0, None]})
    kept = act("rows.filter", df, {"conditions": [{"column": "Amount", "operator": "=", "value": typed}]})
    assert kept["Amount"].to_list() == [number]
    assert act("rows.fill", df, {"columns": ["Amount"], "method": "value", "value": typed})["Amount"][4] == number
    replaced = replace(act, df, ["Amount"], [(typed, "99")])["Amount"].to_list()
    assert [a for a, b in zip(df["Amount"].to_list(), replaced) if b == 99] == [number]
    changed = act("columns.change_type", pl.DataFrame({"T": [typed]}), {"columns": [{"column": "T", "type": "number", "format": ""}]})
    assert changed["T"].to_list() == [number]


def test_replace_exact_decimals(act):
    ids = [Decimal("12345678901234567890.1234"), Decimal("12345678901234567890.1235"), Decimal("1.1000")]
    df = pl.DataFrame({"n": pl.Series(ids, dtype=pl.Decimal(30, 4))})
    out = replace(act, df, ["n"], [("12345678901234567890,1234", "7,5"), ("1.1", "")])
    assert out["n"].to_list() == [Decimal("7.5"), ids[1], None] and out.schema["n"] == pl.Decimal(30, 4)
    ctx = StubContext()  # a value with more decimal places than the column has isn't cut: the column gets them, as Fill
    out = replace(act, df, ["n"], [("1,1", "1,12345")], ctx)  # empty values gives them (before, the column became text)
    assert out.schema["n"] == pl.Decimal(31, 5) and out["n"].to_list() == [ids[0], ids[1], Decimal("1.12345")]
    assert not ctx.warnings
    empty = pl.DataFrame({"n": pl.Series([None], dtype=pl.Decimal(30, 4))})
    assert act("rows.fill", empty, {"columns": ["n"], "method": "value", "value": "1,12345"}).schema["n"] == pl.Decimal(31, 5)


def test_upper_case_writes_sharp_s_as_ss_like_formulas(act):
    df = pl.DataFrame({"s": ["Größe", "ẞ"]})
    out = act("text.clean", df, {"columns": ["s"], "case": "upper"})
    assert out["s"].to_list() == ["GRÖSSE", "SS"]
    formula = act("calc.columns", df, {"columns": [{"name": "s", "formula": "UPPER([s])"}]})
    assert formula["s"].to_list() == out["s"].to_list()


AS_TEXT = [  # values of other types, and their text, the same on every PC (as Pivot and Split column write it)
    pytest.param(pl.Series([17.0, 2.5, 1e16, -0.0, None]), ["17", "2.5", "10000000000000000", "0", None], id="decimal numbers"),
    pytest.param(pl.Series([0.1, 2.0], dtype=pl.Float32), ["0.1", "2"], id="Float32"),
    pytest.param(
        pl.Series([dt.datetime(2025, 12, 31, 8, 30), dt.datetime(2025, 12, 31, 8, 30, 0, 500000)]),
        ["2025-12-31 08:30:00", "2025-12-31 08:30:00.500"],
        id="date-times",
    ),
    pytest.param(
        pl.Series([dt.datetime(2025, 7, 1, 9, 30)], dtype=pl.Datetime("ns")).dt.replace_time_zone("Europe/Berlin"),
        ["2025-07-01 09:30:00"],
        id="time zone",
    ),
    pytest.param(pl.Series([dt.time(8, 30, 0, 500000), dt.time(8, 30)]), ["08:30:00.500", "08:30:00"], id="times"),
    pytest.param(pl.Series([dt.timedelta(days=1, hours=2, minutes=3), dt.timedelta(seconds=1.5)]), ["1d 2h 3m", "1s 500ms"], id="time spans"),
    pytest.param(pl.Series([b"abc", b"\x00\xff", None]), ["0x616263", "0x00FF", None], id="bytes that are no text"),
    pytest.param(pl.Series([b"abc", "ä".encode()]), ["abc", "ä"], id="bytes that are text"),
    pytest.param(pl.Series([Decimal("2.50"), None], dtype=pl.Decimal(10, 2)), ["2.50", None], id="exact decimals"),
    pytest.param(pl.Series([dt.date(2025, 12, 31)]), ["2025-12-31"], id="dates"),
]


@pytest.mark.parametrize("name", ["v", "*", "^a.*$"])
@pytest.mark.parametrize(("values", "shown"), AS_TEXT)
def test_clean_text_and_replace_make_other_types_the_same_text_on_every_pc(act, values, shown, name):
    """The column becomes text, as before, now the same text on every PC, as Pivot and Split
    column write it: 17, not 17.0; 1e16 as 10000000000000000; 08:30:00.500 (Polars' text left out
    the fractions of a time); a date-time without .000000 and its zone's local time without
    +02:00. Time spans and bytes that are no text stopped the step with a technical error."""
    df = pl.DataFrame({name: values, "abc": [0] * values.len()})  # abc: the column that ^a.*$ would find
    cleaned = act("text.clean", df, {"columns": [name], "trim": "none", "empty_to_null": False})
    assert cleaned.schema[name] == pl.String and cleaned[name].to_list() == shown
    for match in ("contains", "regex"):
        out = replace(act, df, [name], [("§", "-")], match=match)  # finds nothing
        assert out.schema[name] == pl.String and out[name].to_list() == shown
    out = replace(act, df, [name], [(r"^", ">")], match="regex")
    assert out[name].to_list() == [None if text is None else ">" + text for text in shown]
    ctx = StubContext()
    out = replace(act, df, [name], [("x", "y")], ctx)  # "x" is no value of the column's type: the column becomes text
    assert out.schema[name] == pl.String and out[name].to_list() == shown and len(ctx.warnings) == 1
    assert out["abc"].to_list() == [0] * values.len()


def test_replace_of_a_whole_value_finds_a_time_with_its_fractions_of_a_second(act):
    df = pl.DataFrame({"t": [dt.time(8, 30, 0, 500000), dt.time(8, 30)]})
    out = replace(act, df, ["t"], [("08:30:00.500", "half past")])  # a time column becomes text, as before
    assert out["t"].to_list() == ["half past", "08:30:00"]  # before, both times were 08:30:00


@pytest.mark.parametrize(
    ("values", "label"),
    [
        pytest.param([[1, 2], None], "list", id="lists"),
        pytest.param(pl.Series([[1, 2]], dtype=pl.Array(pl.Int64, 2)), "list", id="arrays"),
        pytest.param([{"x": 1, "y": "a"}], "record", id="records"),
        pytest.param(pl.Series([object()], dtype=pl.Object), "object", id="objects"),
    ],
)
def test_clean_text_and_replace_of_lists_and_records_stop_the_step(act, values, label):
    """Before: "cannot cast List type", a record written without the names of its fields ({1,"a"}),
    or "Invalid regular expression: cannot cast 'Object' type"."""
    df = pl.DataFrame({"Tags": values})
    with pytest.raises(ActionError) as raised:
        act("text.clean", df, {"columns": ["Tags"]})
    assert str(raised.value) == f"“Tags” holds {label} values, which Clean text can't change"
    for match in ("whole", "contains", "regex"):
        ctx = StubContext()
        with pytest.raises(ActionError) as raised:
            replace(act, df, ["Tags"], [("1", "2")], ctx, match=match)
        assert str(raised.value) == f"“Tags” holds {label} values, which Replace can't change"
        assert ctx.warnings == []


_WIDE = """
import datetime as dt
import time
from decimal import Decimal
import polars as pl
from tafl.api.testing import StubContext
from tafl.core import Engine, Parameter, Project
from tafl.core import Registry

registry = Registry()
registry.load_builtin()
df = pl.DataFrame({f"N {i}": [i + 0.5, 2.0, None] for i in range(4001)})
params = {"columns": df.columns, "match": "contains", "replacements": [{"find": ".5", "replace": ",5"}]}
start = time.perf_counter()
out = registry.actions["text.replace"](df, params, StubContext())
assert out.row(0)[:2] == ("0,5", "1,5") and out.row(1)[:2] == ("2", "2") and out.row(2)[0] is None, out
assert set(out.schema.values()) == {pl.String}
cleaned = registry.actions["text.clean"](df, {"columns": df.columns, "pad_length": 4}, StubContext())
assert cleaned.row(0)[:2] == ("00.5", "01.5") and cleaned.row(1)[:2] == ("0002", "0002"), cleaned
whole = pl.DataFrame({f"W {i}": [1, 1000, None] for i in range(4001)})  # 1.000 is one thousand, as in Filter rows
params = {"columns": whole.columns, "match": "whole", "replacements": [{"find": "1.000", "replace": "7"}]}
begin = time.perf_counter()
out = registry.actions["text.replace"](whole, params, StubContext())
assert time.perf_counter() - begin < 5, time.perf_counter() - begin  # 22 s when each column read the values again
assert out.row(0) == (1,) * 4001 and out.row(1) == (7,) * 4001 and set(out.schema.values()) == {pl.Int64}, out
cents = pl.DataFrame({f"C {i}": pl.Series([Decimal("1.00"), Decimal("7.00"), None], dtype=pl.Decimal(10, 2)) for i in range(4001)})
params = {"columns": cents.columns, "match": "whole", "replacements": [{"find": "1", "replace": "abc"}]}  # made text: by number
out = registry.actions["text.replace"](cents, params, StubContext())
assert out.columns == cents.columns and out.row(0) == ("abc",) * 4001 and out.row(1) == ("7.00",) * 4001, out
days = pl.DataFrame({f"D {i}": pl.Series([dt.date(2026, 1, 1), dt.date(2026, 7, 1), None]) for i in range(4001)})
params = {"columns": days.columns, "match": "whole", "replacements": [{"find": "1.1.2026", "replace": "abc"}]}  # made text: by date
out = registry.actions["text.replace"](days, params, StubContext())
assert out.columns == days.columns and out.row(0) == ("abc",) * 4001 and out.row(1) == ("2026-07-01",) * 4001, out
print(f"{time.perf_counter() - start:.2f} s")
"""


def test_replace_and_clean_text_of_a_wide_table_of_numbers():
    """4,000 decimal-number columns become text (17, not 17.0), each with its own expression, and
    4,000 columns of exact decimals and of dates that a new value makes text, whose Find finds the
    cells by their numbers and dates: in a process of its own, so that a stack overflow shows as a
    failed test."""
    done = subprocess.run([sys.executable, "-c", _WIDE], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, f"exit code {done.returncode:#x}: {done.stderr[-500:]}"


_MANY_ROWS = r"""
import polars as pl
from PySide6.QtCore import QCoreApplication, QRunnable, QThreadPool

from tafl.core import Registry

registry = Registry()
registry.load_builtin()
replace = registry.actions["text.replace"]
# Row 3,999 finds what row 1 made: the rows apply one after the other, across the groups
inside = [{"find": f"<k{i}>", "replace": f"[{i}]"} for i in range(3999)] + [{"find": "[1]", "replace": "one"}]
pattern = [{"find": f"<k({i})>", "replace": "[$1]"} for i in range(3999)] + [{"find": r"\[1\]", "replace": "one"}]
whole = [{"find": f"k{i}", "replace": f"v{i}"} for i in range(4000)] + [{"find": "k1", "replace": "later"}]
texts = pl.DataFrame({"T": ["<k1>", "a <k3998> b", "<K2><k0>", None]})
values = pl.DataFrame({"T": ["k1", "K2", "x", "k3999", None]})
cases = [
    ("contains", True, inside, texts, ["one", "a [3998] b", "<K2>[0]", None]),
    ("contains", False, inside, texts, ["one", "a [3998] b", "[2][0]", None]),
    ("regex", True, pattern, texts, ["one", "a [3998] b", "<K2>[0]", None]),
    ("regex", False, pattern, texts, ["one", "a [3998] b", "[2][0]", None]),
    ("whole", True, whole, values, ["v1", "K2", "x", "v3999", None]),  # the first row that finds a value counts
    ("whole", False, whole, values, ["v1", "v2", "x", "v3999", None]),
]
found = []


class Job(QRunnable):  # as the window calculates a step: in a thread of a pool, with its smaller stack
    def run(self):
        for match, case_sensitive, rows, df, expected in cases:
            print(match, case_sensitive, flush=True)
            params = {"columns": ["T"], "match": match, "case_sensitive": case_sensitive, "replacements": rows}
            found.append((replace(df, params)["T"].to_list(), expected))


app = QCoreApplication([])
pool = QThreadPool()
pool.start(Job())
pool.waitForDone()
assert len(found) == len(cases) and all(got == expected for got, expected in found), found
print("ok")
"""


def test_replace_with_thousands_of_rows_in_each_mode():
    """4,000 rows of Replace in a thread of a pool, as the window calculates a step: before, one
    expression for all rows overflowed the stack from about 450 rows (Text inside, Regular
    expression) or 1,200 (Whole cell value), and the program ended. In a process of its own."""
    done = subprocess.run([sys.executable, "-c", _MANY_ROWS], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0 and done.stdout.endswith("ok\n"), f"exit code {done.returncode:#x}: {done.stdout[-300:]} {done.stderr[-500:]}"


_ONE_EXPRESSION = r"""
import json
import random

import polars as pl

import tafl.plugins.text as text_plugin
from tafl.api import ActionError
from tafl.api.testing import StubContext
from tafl.core import Engine, Parameter, Project
from tafl.core import Registry

registry = Registry()
registry.load_builtin()
replace = registry.actions["text.replace"]
rng = random.Random(17)
ALPHABET = "aAbB$1 -é"
REGEX = [
    (r"(a)(b)", ["$2$1", "${1}x", "$$", "[$1]"]),
    (r"(?P<x>a)b", ["${x}", "$x-", "$$x"]),
    (r"a+", ["A", "$$", "", "aa"]),
    (r"[ab]$", ["!", "$$1"]),
    (r"(a|b)(\$)", ["$2$1", "${2}"]),
    (r"é", ["e", "ée"]),
]
# Well below the sizes at which one expression overflowed the stack on Windows: 450 rows (Text
# inside, Regular expression) with Python 3.12 and 3.14; 1,200 (Whole cell value) with 3.14, 750
# with 3.12
SIZES = {
    "contains": [99, 100, 101, 201, 250],
    "regex": [99, 100, 101, 201, 250],
    "whole": [99, 100, 101, 201, 500],
    "numbers": [101],  # each row is read as numbers: slow
}


def word(low=0, high=6):
    return "".join(rng.choice(ALPHABET) for _ in range(rng.randint(low, high)))


def case(mode, case_sensitive, size):
    if mode == "numbers":
        df = pl.DataFrame({"I": [rng.choice([None, *range(25), 1000]) for _ in range(40)], "F": [rng.choice([None, 0.5, 2.5, 1.0, 1000.0]) for _ in range(40)]})
        texts = ["", " ", "1", "2", "7", "1.000", "2,5", "0,5", "24", "abc"]
        rows = [{"find": rng.choice(texts), "replace": rng.choice(["", "9", "5", "1.000", "x"])} for _ in range(size)]
        return df, {"columns": ["I", "F"], "match": "whole", "replacements": rows}
    df = pl.DataFrame({name: [None if rng.random() < 0.1 else word(0, 8) for _ in range(40)] for name in ("s", "t")}, schema={"s": pl.String, "t": pl.String})
    values = [value for value in df["s"] if value is not None]
    rows = []
    for _ in range(size):  # what replaces is never longer than what it finds: no text grows row by row
        if mode == "regex" and rng.random() < 0.6:
            find, replacements = rng.choice(REGEX)
            rows.append({"find": find, "replace": rng.choice(replacements)})
        elif mode == "whole":  # the same value found by rows of different groups: the first one counts
            find = rng.choice(values) if rng.random() < 0.5 else ("" if rng.random() < 0.1 else word(0, 4))
            rows.append({"find": find, "replace": "" if rng.random() < 0.15 else word()})
        else:
            find = word(1, 3)
            rows.append({"find": find, "replace": word(0, len(find)).replace("$", "$$" if mode == "regex" else "$")})
    if mode != "whole":  # row 1 makes text that the last row finds; "Replace with" has a $ sign
        rows[0], rows[-1] = {"find": "aB", "replace": "b$"}, {"find": "b$" if mode == "contains" else r"b\$", "replace": "1"}
    return df, {"columns": ["s", "t"], "match": mode, "case_sensitive": case_sensitive, "replacements": rows}


def run(df, params):
    ctx = StubContext()
    try:
        out = replace(df, params, ctx)
        return {"schema": str(out.schema), "rows": out.rows(), "warnings": ctx.warnings}
    except ActionError as e:
        return {"error": str(e)}


checked, grouping = 0, text_plugin._ROWS_AT_ONCE
assert grouping < 99, grouping  # every case has several groups
for mode, sizes in SIZES.items():
    for case_sensitive in (True,) if mode == "numbers" else (True, False):
        for size in sizes:
            df, params = case(mode, case_sensitive, size)
            grouped = run(df, params)
            text_plugin._ROWS_AT_ONCE = 10**9  # all rows in one expression, as before
            expected = run(df, params)
            text_plugin._ROWS_AT_ONCE = grouping
            assert grouped == expected, json.dumps([mode, case_sensitive, size, grouped, expected], default=str)[:2000]
            assert "error" not in grouped, grouped
            checked += 1
print(f"ok {checked}")
"""


def test_replace_in_groups_of_rows_gives_what_one_expression_gave():
    """An oracle: random rows (seeded) in each mode, also case-insensitive, give the same values,
    types, warnings and errors in groups of rows as with all rows in one expression, as Replace
    worked before. The cases stay below the sizes at which one expression overflowed the stack.
    In a process of its own."""
    done = subprocess.run([sys.executable, "-c", _ONE_EXPRESSION], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0 and done.stdout.startswith("ok "), f"exit code {done.returncode:#x}: {done.stdout[-300:]} {done.stderr[-2000:]}"


def test_replace_of_whole_values_in_groups_keeps_the_columns_named_like_its_own(act):
    """The rows of later groups hold their result in a column of their own, whose name the table
    doesn't have: the columns "A (replaced)" and "A (replaced) 2" stay as they are."""
    df = pl.DataFrame({"A": ["k1", "k11", "x"], "A (replaced)": ["r1", "r2", "r3"], "A (replaced) 2": ["s1", "s2", "s3"], "B": [1, 2, 3]})
    out = replace(act, df, ["A"], [(f"k{i}", f"v{i}") for i in range(12)], match="whole")  # 12 rows: two groups
    assert out.columns == df.columns and out["A"].to_list() == ["v1", "v11", "x"]
    assert out.drop("A").equals(df.drop("A"))


@pytest.mark.parametrize(("match", "count"), [("contains", 100), ("regex", 100), ("whole", 100), ("whole", 15)])
def test_a_stop_takes_effect_at_the_next_group_of_rows(act, monkeypatch, match, count):
    """Many rows of Replace can take a minute (100,000 rows of a regular expression): a Stop
    doesn't wait for the end of the step, but stops before the next group of rows."""
    cancel, groups = threading.Event(), []
    changed = text_plugin._changed

    def first_group_and_stop(df, updates):
        groups.append(len(updates))
        cancel.set()  # Stop while the first group is calculated
        return changed(df, updates)

    monkeypatch.setattr(text_plugin, "_changed", first_group_and_stop)
    rows = [{"find": f"k{i}", "replace": "x"} for i in range(count)]  # 15: two groups
    with pytest.raises(Cancelled):
        act("text.replace", pl.DataFrame({"T": ["k1"]}), {"columns": ["T"], "match": match, "replacements": rows}, Context(cancel=cancel))
    assert groups == [1]  # the next group didn't start


NUMBERS = [(str(i), str(i + 1)) for i in range(50)]


@pytest.mark.parametrize(
    ("reading", "values", "match", "pairs"),
    [
        ("_typed_pairs", [1, 2], "whole", NUMBERS),  # numbers: about 8 ms a row
        ("_typed_pairs", [dt.datetime(2026, 1, 1)], "whole", [(f"2026-01-01 08:{i:02}", "2027-01-01") for i in range(50)]),
        ("_made_text", [1, 2], "whole", [*NUMBERS[:-1], ("x", "1")]),  # which row made the column text
        ("_check_regex", ["k1"], "regex", [(f"^k{i}$", "v") for i in range(50)]),
        ("_replacement", ["k1"], "regex", [(f"^k{i}$", "v") for i in range(50)]),
        ("_backslash_group", ["k1"], "regex", [(f"^k{i}$", "v") for i in range(50)]),
    ],
)
def test_a_stop_takes_effect_while_replace_reads_its_rows(act, monkeypatch, reading, values, match, pairs):
    """Before its first group, Replace reads all rows: as values of the column's type, or as
    regular expressions. Thousands of them take half a minute (3,000 rows of numbers took 21 s):
    a Stop during this doesn't wait for the rest of the rows."""
    cancel, calls = threading.Event(), []
    read = getattr(text_plugin, reading)

    def stop_while_reading(*args):
        calls.append("called")
        cancel.set()  # Stop while the rows are read
        result = read(*args)
        calls.append("returned")
        return result

    monkeypatch.setattr(text_plugin, reading, stop_while_reading)
    rows = [{"find": find, "replace": new} for find, new in pairs]
    with pytest.raises(Cancelled):
        act("text.replace", pl.DataFrame({"T": values}), {"columns": ["T"], "match": match, "replacements": rows}, Context(cancel=cancel))
    once_for_all_rows = reading in ("_typed_pairs", "_made_text")  # else once for each row
    assert calls == (["called"] if once_for_all_rows else ["called", "returned"])  # the next row wasn't read


def test_a_stop_takes_effect_while_replace_reads_the_rows_for_a_second_type_of_column(act, monkeypatch):
    """Columns of two types in "In columns" read the rows once for each type, here for a date
    column, then for a number column: a Stop while the rows are read for the second type doesn't
    wait for the rest of them either."""
    cancel, calls = threading.Event(), []
    read = text_plugin._typed_pairs

    def stop_in_the_second_reading(pairs, dtype, *more):
        calls.append(f"read for {dtype}")
        if sum(call.startswith("read") for call in calls) == 2:
            cancel.set()  # Stop while the rows are read for the second type
        result = read(pairs, dtype, *more)
        calls.append("returned")
        return result

    monkeypatch.setattr(text_plugin, "_typed_pairs", stop_in_the_second_reading)
    rows = [{"find": find, "replace": new} for find, new in NUMBERS]
    df = pl.DataFrame({"D": [dt.date(2026, 1, 1)], "N": [1]})
    with pytest.raises(Cancelled):
        act("text.replace", df, {"columns": ["D", "N"], "match": "whole", "replacements": rows}, Context(cancel=cancel))
    assert calls == ["read for Date", "returned", "read for Int64"]  # the second reading stopped at its next row


ZONED = pl.Series([dt.datetime(2026, 1, 1, 7, 30), dt.datetime(2026, 7, 1, 7, 30), None]).dt.replace_time_zone("UTC")


@pytest.mark.parametrize("unit", ["ms", "us", "ns"])
@pytest.mark.parametrize(
    ("zone", "shown", "other"),
    [
        ("Europe/Berlin", ["2026-01-01 08:30", "01.07.2026 09:30"], "2026-01-01 07:30"),  # other: the time in UTC
        ("UTC", ["2026-01-01 07:30", "01.07.2026 07:30"], "2026-01-01 08:30"),  # other: the time in Berlin
        ("America/New_York", ["2026-01-01 02:30", "2026-07-01 03:30"], "2026-01-01 07:30"),
    ],
)
def test_replace_of_a_whole_date_time_in_a_column_with_a_time_zone_finds_the_time_as_shown(act, zone, shown, other, unit):
    """A date-time in Find and Replace with is the local time of the column's time zone, as the grid
    shows its values, as in Filter rows. Before, Find stopped the step with a technical message."""
    df = pl.DataFrame({"D": ZONED.dt.convert_time_zone(zone).dt.cast_time_unit(unit), "N": [1, 2, 3]})
    out = replace(act, df, ["D"], [(shown[0], "2026-02-01 10:00"), (shown[1], "31.12.2026"), ("", "2026-12-24 18:00")], match="whole")
    assert out.schema == df.schema  # the same type, time zone and unit
    local = out["D"].dt.replace_time_zone(None).to_list()
    assert local == [dt.datetime(2026, 2, 1, 10), dt.datetime(2026, 12, 31), dt.datetime(2026, 12, 24, 18)]
    assert replace(act, df, ["D"], [(other, "2026-02-01 10:00")], match="whole").equals(df)  # another time: no change
    assert replace(act, df, ["D"], [("2300-01-01 10:00", "2026-02-01")], match="whole").equals(df)  # beyond nanoseconds: none
    assert replace(act, df, ["D"], [(shown[0], "")], match="whole")["D"].to_list() == [None, *df["D"].to_list()[1:]]


@pytest.mark.parametrize(
    ("pairs", "problem"),
    [
        ([("2026-03-29 02:30", "2027-01-01")], "Find: '2026-03-29 02:30' doesn't happen in the time zone of column 'D' (Europe/Berlin): a clock change skips it"),
        ([("2026-10-25 02:30", "2027-01-01")], "Find: '2026-10-25 02:30' happens twice in the time zone of column 'D' (Europe/Berlin): a clock change repeats it"),
        ([("", "29.03.2026 02:30")], "Replace with: '29.03.2026 02:30' doesn't happen in the time zone of column 'D' (Europe/Berlin): a clock change skips it"),
        ([("", " 2026-10-25 02:59:59 ")], "Replace with: '2026-10-25 02:59:59' happens twice in the time zone of column 'D' (Europe/Berlin): a clock change repeats it"),
        ([("2026-01-01 08:30", "2026-01-02")] * 12 + [("2026-01-02", "2026-03-29 02:00")], "Replace with: '2026-03-29 02:00' doesn't happen"),
    ],
)
def test_replace_of_a_whole_date_time_at_a_clock_change_stops_with_a_message(act, pairs, problem):
    """A time that a clock change skips (spring) or repeats (autumn) in the column's time zone is
    not one moment: the step stops with a message, as in Filter rows. Before, a Find stopped with a
    technical message, a new value that the clock skips too, and one that it repeats became the
    first of the two times without a message. In a column in UTC, the same times are just times. A
    Find stops so also when a new value makes the column text, also as the text of a cell (before,
    it was compared with the texts there)."""
    df = pl.DataFrame({"D": ZONED.dt.convert_time_zone("Europe/Berlin"), "U": ZONED})
    with pytest.raises(ActionError) as error:
        replace(act, df, ["U", "D"], pairs, match="whole")
    assert str(error.value).startswith(problem)
    times = {"2026-03-29 02:30", "2026-10-25 02:30", "2026-03-29 02:00", "2026-10-25 02:59:59"}
    assert replace(act, df, ["U"], [(t, "2026-10-25 02:30") for t in times], match="whole")["U"].equals(ZONED)  # no such time in U
    assert replace(act, df, ["D"], [("2026-03-29 03:00", "2026-10-25 03:00")], match="whole").equals(df)  # after the clock changes
    # a Replace with that is no date-time makes the column text, and a Find that is a date-time is still one
    with pytest.raises(ActionError, match="^Find: '2026-03-29 02:30' doesn't happen in the time zone of column 'D'"):
        replace(act, df, ["D"], [("2026-03-29 02:30", "x")], match="whole")
    repeated = pl.DataFrame({"D": pl.Series([dt.datetime(2026, 10, 25, 0, 30)]).dt.replace_time_zone("UTC").dt.convert_time_zone("Europe/Berlin")})
    with pytest.raises(ActionError, match="^Find: '2026-10-25 02:30:00' happens twice in the time zone of column 'D'"):
        replace(act, repeated, ["D"], [("2026-10-25 02:30:00", "x")], match="whole")  # the text of its cell (the first 02:30)
    ctx = StubContext()
    assert replace(act, df, ["D"], [("2026-03-29 03:00", "x")], ctx, match="whole")["D"].dtype == pl.String
    assert ctx.warnings == ["'D' was converted to text because 'x' isn't a date-time"]


@pytest.mark.parametrize("find", ["300", "-1", "2"])
def test_replace_of_a_whole_number_compares_as_before_in_a_narrow_column(act, find):
    """A Find that the column's type can't hold (300 or -1 for small whole numbers, 0 to 255) is in
    no cell: the step doesn't stop, as before."""
    df = pl.DataFrame({"n": pl.Series([1, 2, 200], dtype=pl.UInt8)})
    out = replace(act, df, ["n"], [(find, "5")], match="whole")
    assert out.schema == df.schema and out["n"].to_list() == ([1, 5, 200] if find == "2" else [1, 2, 200])


@pytest.mark.parametrize(
    ("dtype", "inside", "beyond"),
    [
        (pl.UInt8, ["255", "0"], ["256", "-1", "1e3"]),
        (pl.Int8, ["127", "-128"], ["128", "-129"]),
        (pl.Int32, [str(2**31 - 1)], [str(2**31), str(-(2**40))]),
        (pl.Int64, [str(2**63 - 1), "-" + str(2**63), "1e18"], [str(2**63), "1e19"]),
        (pl.UInt64, [str(2**64 - 1), "1e19"], [str(2**64), "-1"]),
        (pl.Int128, [str(2**127 - 1), "-" + str(2**127), str(2**64)], [str(2**127), "1" + "0" * 40]),
    ],
)
def test_replace_with_a_whole_number_beyond_the_column_s_type_widens_it_as_fill_does(act, dtype, inside, beyond):
    """Up to the limit of the column's type a new whole number keeps the type; just beyond it the
    column gets the type that Fill empty values gives it for the same value (300 makes a column of 0
    to 255 one of 0 to 65,535, -1 one with a sign, a number beyond 2^63 one of decimal numbers), with
    the same value in the cell. Before, Polars' words stopped the step (300 in a column of 0 to 255),
    or a number beyond 2^63 made the column text, "because ... isn't an integer"."""
    df = pl.DataFrame({"n": pl.Series([1, 2, None], dtype=dtype)})
    for value in inside:
        ctx = StubContext()
        out = replace(act, df, ["n"], [("2", value)], ctx, match="whole")
        assert out.schema == df.schema and out["n"].to_list() == [1, int(Decimal(value)), None] and not ctx.warnings
    for value in beyond:
        ctx = StubContext()
        out = replace(act, df, ["n"], [("2", value)], ctx, match="whole")
        filled = act("rows.fill", df, {"columns": ["n"], "method": "value", "value": value})
        assert out.schema["n"] == filled.schema["n"] != dtype and not ctx.warnings
        assert out["n"].to_list() == [1, filled["n"][2], None]
        assert unchanged(replace(act, df, ["n"], [(value, "7")], match="whole"), df)  # as a Find: in no cell
    other = replace(act, df, ["n"], [("2", beyond[0]), ("x", "y")], match="whole")  # text anyway: then its text
    assert other["n"].to_list() == ["1", beyond[0], None]


def test_replace_widens_a_whole_number_column_only_for_values_it_writes(act):
    """A column that keeps its values keeps its type, as Fill empty values leaves a column without
    empty cells: a Find in no cell, or a row after one with the same Find. Several new values: the
    type that holds them all, here with a sign and up to 300."""
    df = pl.DataFrame({"n": pl.Series([1, 2, None], dtype=pl.UInt8)})
    assert unchanged(replace(act, df, ["n"], [("5", "300")], match="whole"), df)
    kept = replace(act, df, ["n"], [("2", "5"), ("2", "300")], match="whole")
    assert kept.schema == df.schema and kept["n"].to_list() == [1, 5, None]
    both = replace(act, df, ["n"], [("1", "300"), ("2", "-1"), ("", "7")], match="whole")
    assert both.schema["n"] == pl.Int16 and both["n"].to_list() == [300, -1, 7]


@pytest.mark.parametrize(
    ("values", "pairs", "message"),
    [
        (
            pl.Series([2**64 - 1, 2, None], dtype=pl.UInt64),
            [("2", "-1")],
            "'-1' doesn't fit column 'n': with numbers below 0 the column holds whole numbers up to 9223372036854775807, "
            "but it has bigger ones (e.g. 18446744073709551615)",
        ),
        (
            pl.Series([2**63 - 1, 2, None], dtype=pl.Int64),
            [("2", str(2**63))],
            f"'{2**63}' doesn't fit column 'n': with it the column holds decimal numbers, which keep about 15 digits, "
            "but it has longer whole numbers (e.g. 9223372036854775807 would become 9223372036854775808)",
        ),
        (
            pl.Series([1, 2, None], dtype=pl.Int64),
            [("2", str(2**63 + 1))],
            f"'{2**63 + 1}' doesn't fit column 'n': with it the column holds decimal numbers, which keep about 15 digits, "
            "so it would become 9223372036854775808",
        ),
    ],
)
def test_replace_with_a_whole_number_that_no_wider_type_keeps_stops_as_fill_does(act, values, pairs, message):
    """The wider type must keep every value of the column and the new value, else the step stops with
    the message of Fill empty values."""
    df = pl.DataFrame({"n": values})
    with pytest.raises(ActionError, match=f"^{re.escape('Replace with: ' + message)}$"):
        replace(act, df, ["n"], pairs, match="whole")
    with pytest.raises(ActionError, match=f"^{re.escape(message)}$"):
        act("rows.fill", df, {"columns": ["n"], "method": "value", "value": pairs[0][1]})


def test_replace_with_values_that_the_wider_type_doesnt_keep_stops(act):
    """A number below 0 makes a column of unsigned 64-bit numbers one with a sign (as Fill empty
    values): a new value of the column's type beyond it doesn't fit then; nor does a long whole
    number when another new value makes the column decimal numbers."""
    df = pl.DataFrame({"n": pl.Series([5, 2, None], dtype=pl.UInt64)})
    message = f"Replace with: '{2**64 - 1}' doesn't fit column 'n': with '-1' the column holds whole numbers from -{2**63} to {2**63 - 1}"
    with pytest.raises(ActionError, match=f"^{re.escape(message)}$"):
        replace(act, df, ["n"], [("2", "-1"), ("5", str(2**64 - 1))], match="whole")
    message = (
        f"Replace with: '{2**60 + 1}' doesn't fit column 'n': with '{2**64}' the column holds decimal numbers, which keep "
        f"about 15 digits, so it would become {2**60}"
    )
    with pytest.raises(ActionError, match=f"^{re.escape(message)}$"):
        replace(act, df, ["n"], [("2", str(2**64)), ("5", str(2**60 + 1))], match="whole")
    unused = replace(act, df, ["n"], [("2", "-1"), ("7", str(2**64 - 1))], match="whole")  # 7 is in no cell
    assert unused.schema["n"] == pl.Int64 and unused["n"].to_list() == [5, -1, None]


@pytest.mark.parametrize(
    ("values", "new"),
    [
        (pl.Series([1, 2], dtype=pl.Int64), "1,5"),
        (pl.Series([1, 2], dtype=pl.UInt8), "300"),
        (pl.Series([Decimal("1.25"), Decimal("2")], dtype=pl.Decimal(10, 2)), "0,005"),
    ],
)
def test_an_empty_find_leaves_the_type_of_a_column_without_empty_cells(act, values, new):
    """An empty Find changes no cell there, so the column keeps its type, as Fill empty values
    leaves such a column."""
    df = pl.DataFrame({"n": values})
    assert unchanged(replace(act, df, ["n"], [("", new)], match="whole"), df)
    assert unchanged(act("rows.fill", df, {"columns": ["n"], "method": "value", "value": new}), df)


def test_a_stop_names_the_new_value_that_made_the_column_decimal_numbers(act):
    """300 alone would make a column of 0 to 255 one of 0 to 65,535, but 1,5 makes it decimal numbers,
    which don't keep the third new value: the message names 1,5 as the cause."""
    df = pl.DataFrame({"n": pl.Series([1, 2, None], dtype=pl.UInt8)})
    message = (
        "Replace with: '9007199254740993' doesn't fit column 'n': with '1,5' the column holds decimal numbers, which "
        "keep about 15 digits, so it would become 9007199254740992"
    )
    with pytest.raises(ActionError, match=f"^{re.escape(message)}$"):
        replace(act, df, ["n"], [("1", "300"), ("2", "1,5"), ("", "9007199254740993")], match="whole")


@pytest.mark.parametrize("dtype", [pl.Int64, pl.Float64, pl.Float32, pl.Decimal(10, 2)])
def test_find_reads_a_typed_number_without_the_spaces_around_it_as_fill_and_filter_do(act, dtype):
    """Characters that count as spaces around a typed number, such as the separators \\x1c to \\x1f,
    are no part of it, as in Fill empty values and Filter rows: 1.000 is 1000 there. Before,
    Replace read \\x1c1.000 as 1."""
    df = pl.DataFrame({"n": pl.Series([1, 1000], dtype=dtype)})
    find = "\x1c1.000\x1f"
    out = replace(act, df, ["n"], [(find, "5")], match="whole")
    assert out.schema == df.schema and out["n"].cast(pl.Float64).to_list() == [1.0, 5.0]
    kept = act("rows.filter", df, {"conditions": [{"column": "n", "operator": "=", "value": find}]})
    assert kept["n"].cast(pl.Float64).to_list() == [1000.0]


_CENTS = pl.Series([None, Decimal("1.00"), Decimal("7.00")], dtype=pl.Decimal(38, 2))


@pytest.mark.parametrize(
    ("values", "pairs", "expected"),
    [
        pytest.param(_CENTS, [("1", "abc")], [None, "abc", "7.00"], id="exact decimals"),
        pytest.param(_CENTS, [("1", "x"), ("7", "8")], [None, "x", "8"], id="exact decimals, two rows"),
        pytest.param(_CENTS, [("1", "1_000")], [None, "1_000", "7.00"], id="exact decimals, 1_000"),
        pytest.param(_CENTS, [("1,005", "x"), ("7,00", "y")], [None, "1.00", "y"], id="exact decimals, a Find in no cell"),
        pytest.param(pl.Series([None, 1.5, 7.0]), [("1,5", "abc")], [None, "abc", "7"], id="decimal numbers"),
        pytest.param(pl.Series([-0.0, 2.5]), [("0", "zero")], ["zero", "2.5"], id="decimal numbers, -0"),
        pytest.param(pl.Series([0.1, 2.0], dtype=pl.Float32), [("0,1", "a"), ("2", "b"), ("x", "c")], ["a", "b"], id="32 bits"),
        pytest.param(pl.Series([None, 1, 7]), [("1", "abc"), ("1,5", "y")], [None, "abc", "7"], id="whole numbers"),
        pytest.param(pl.Series([1, 255], dtype=pl.UInt8), [("300", "x"), ("1", "y")], ["y", "255"], id="0 to 255"),
        pytest.param(pl.Series([1, 1000]), [("1.000", "a"), ("x", "b"), ("", "c")], ["1", "a"], id="thousands"),
    ],
)
def test_a_number_in_find_finds_its_cells_also_when_the_column_becomes_text(act, values, pairs, expected):
    """A Find that is a number finds the cells by their numbers, as Filter rows does, also when a
    new value that is no number makes the column text: 1 finds 1.00 in exact decimals of 2 decimal
    places, 1,5 finds 1.5 in decimal numbers. Before, it was compared with their texts there, and
    found none of them (in 0.7.1, 1_000 was a number in exact decimals: 1 became 1000.00). A Find
    that is no number is compared with the texts, as before."""
    df = pl.DataFrame({"V": values})
    ctx = StubContext()
    out = replace(act, df, ["V"], pairs, ctx, match="whole")
    assert out.columns == ["V"] and out["V"].to_list() == expected
    misfit = next(text for pair in pairs for text in pair if text.strip() and not _is_number(act, df, text))
    assert ctx.warnings == [f"'V' was converted to text because '{misfit}' isn't a number"]
    for find, new in pairs:  # each row that a Find changed is one that Filter rows finds with it
        if new in expected and _is_number(act, df, find):
            kept = act("rows.filter", df.with_row_index(), {"conditions": [{"column": "V", "operator": "=", "value": find}]})
            assert kept["index"].to_list() == [row for row, value in enumerate(expected) if value == new]


def _is_number(act, df: pl.DataFrame, text: str) -> bool:
    """Whether Filter rows reads the text as a number for the column V."""
    try:
        act("rows.filter", df, {"conditions": [{"column": "V", "operator": "=", "value": text}]})
    except ActionError:
        return False
    return True


def test_a_number_in_find_that_a_column_of_decimal_numbers_doesnt_keep_stops_also_when_it_becomes_text(act):
    """As when the column keeps its type: 9007199254740993 would find the cell 9007199254740992."""
    df = pl.DataFrame({"V": [9007199254740992.0, 1.0]})
    with pytest.raises(ActionError, match="^Column 'V': '9007199254740993' has more digits than a decimal number keeps"):
        replace(act, df, ["V"], [("1", "x"), ("9007199254740993", "y")], match="whole")


def test_replace_reads_whole_numbers_beyond_2_63_by_the_column_s_type(act):
    """As Filter rows: the highest value of a column of unsigned 64-bit numbers is found and kept in
    its type. Before, the column became text, "because '18446744073709551615' isn't an integer"."""
    top = 2**64 - 1
    df = pl.DataFrame({"u": pl.Series([1, top, None], dtype=pl.UInt64)})
    ctx = StubContext()
    out = replace(act, df, ["u"], [(str(top), "7"), ("1", str(top))], ctx, match="whole")
    assert out.schema == df.schema and out["u"].to_list() == [top, 7, None] and not ctx.warnings
    kept = act("rows.filter", df, {"conditions": [{"column": "u", "operator": "=", "value": str(top)}]})
    assert kept["u"].to_list() == [top]
    ctx = StubContext()  # a Find with decimal places finds no cell, as in Filter rows (before, the column became text)
    out = replace(act, df, ["u"], [(str(top), "7"), ("1,5", "2")], ctx, match="whole")
    assert out.schema == df.schema and out["u"].to_list() == [1, 7, None] and not ctx.warnings
    ctx = StubContext()  # a text that is no number still makes the column text, and names itself
    assert replace(act, df, ["u"], [(str(top), "7"), ("x", "2")], ctx, match="whole")["u"].dtype == pl.String
    assert ctx.warnings == ["'u' was converted to text because 'x' isn't a number"]


@pytest.mark.parametrize("dtype", [pl.Int64, pl.UInt64, pl.Int128, pl.UInt8])
@pytest.mark.parametrize("text", ["1.00000000000000001", "4,9999999999999999", "9223372036854775806,5", "1e-400"])
def test_replace_reads_decimal_places_that_a_decimal_number_loses_as_no_whole_number(act, dtype, text):
    """In a column of whole numbers Filter rows finds no cell equal to such a number, and Fill empty
    values stops: Replace rounded it (the cell got 1, 5, 9223372036854775807 or 0, without a word),
    then made the column text. It is no whole number, as 1,5 isn't: a Find of it finds no cell, and
    a Replace with stops with the message of Fill empty values (the column would become decimal
    numbers, which don't keep it)."""
    df = pl.DataFrame({"V": pl.Series([0, 5, 7], dtype=dtype), "E": pl.Series([None, None, None], dtype=dtype)})
    ctx = StubContext()
    assert unchanged(replace(act, df, ["V"], [(text, "1")], ctx, match="whole"), df) and not ctx.warnings
    assert act("rows.filter", df, {"conditions": [{"column": "V", "operator": "=", "value": text}]}).is_empty()
    if text == "1e-400":
        fill = f"'{text}' is too close to 0 for a decimal number (column 'E'): a value other than 0 needs to be at least 2.2250738585072014e-308"
        message = f"Column 'V': '{text}' is too close to 0 for a decimal number: a value other than 0 needs to be at least 2.2250738585072014e-308"
    else:
        becomes = {"1.00000000000000001": "1", "4,9999999999999999": "5", "9223372036854775806,5": "9223372036854775808"}[text]
        fill = f"'{text}' doesn't fit column 'E': with it the column holds decimal numbers, which keep about 15 digits, so it would become {becomes}"
        message = "Replace with: " + fill.replace("'E'", "'V'")
    with pytest.raises(ActionError, match=f"^{re.escape(message)}$"):
        replace(act, df, ["V"], [("5", text)], match="whole")
    with pytest.raises(ActionError, match=f"^{re.escape(fill)}$"):
        act("rows.fill", df, {"columns": ["E"], "method": "value", "value": text})


def fill(act, df, column, value):
    return act("rows.fill", df, {"columns": [column], "method": "value", "value": value})


@pytest.mark.parametrize("dtype", [pl.Int8, pl.UInt8, pl.Int64, pl.UInt64, pl.Int128, pl.UInt128])
@pytest.mark.parametrize("value", ["1,5", "1.5", "-0,005", "1,50", "15e-1", "NaN", "inf", "-infinity", "1e300"])
def test_replace_with_a_number_with_decimal_places_in_whole_numbers_does_what_fill_does(act, dtype, value):
    """The column becomes decimal numbers, as Fill empty values makes it, with the same values (before,
    it became text, with a warning; 1e300, a whole number beyond 2^63, made decimal numbers already).
    A Find of such a number finds no cell, as in Filter rows: the column keeps its type."""
    df = pl.DataFrame({"n": pl.Series([1, 2, None], dtype=dtype)})
    ctx = StubContext()
    out = replace(act, df, ["n"], [("", value)], ctx)
    assert out.equals(fill(act, df, "n", value)) and out.schema["n"] == pl.Float64 and not ctx.warnings
    ctx = StubContext()
    assert unchanged(replace(act, df, ["n"], [(value, "7")], ctx), df) and not ctx.warnings
    assert act("rows.filter", df, {"conditions": [{"column": "n", "operator": "=", "value": value}]}).is_empty()


def test_replace_makes_whole_numbers_decimal_numbers_only_for_values_that_it_writes(act):
    """As Fill empty values leaves a column without empty cells: a Find in no cell, or a row after one
    with the same Find, keeps the type. A number with decimal places and one beyond the column's
    type: decimal numbers."""
    df = pl.DataFrame({"n": pl.Series([1, 2, None], dtype=pl.Int8)})
    assert unchanged(replace(act, df, ["n"], [("5", "1,5")]), df)
    kept = replace(act, df, ["n"], [("2", "5"), ("2", "1,5")])
    assert kept.schema == df.schema and kept["n"].to_list() == [1, 5, None]
    both = replace(act, df, ["n"], [("1", "300"), ("2", "1,5"), ("", "7")])
    assert both.schema["n"] == pl.Float64 and both["n"].to_list() == [300.0, 1.5, 7.0]


@pytest.mark.parametrize(
    ("values", "pairs", "message"),
    [
        (  # a value of the column that decimal numbers don't keep (as Fill)
            pl.Series([2**53 + 1, 2, None], dtype=pl.Int64),
            [("2", "1,5")],
            "'1,5' doesn't fit column 'n': with it the column holds decimal numbers, which keep about 15 digits, but it "
            "has longer whole numbers (e.g. 9007199254740993 would become 9007199254740992)",
        ),
        (  # the typed number itself (as Fill)
            pl.Series([1, 2, None], dtype=pl.Int64),
            [("2", "1234567890123456,78")],
            "'1234567890123456,78' doesn't fit column 'n': with it the column holds decimal numbers, which keep about 15 "
            "digits, so it would become 1234567890123456.8",
        ),
        (  # another new value: of the column's type, and beyond it
            pl.Series([1, 2, None], dtype=pl.Int64),
            [("", "1,5"), ("2", str(2**53 + 1))],
            f"'{2**53 + 1}' doesn't fit column 'n': with '1,5' the column holds decimal numbers, which keep about 15 digits, "
            "so it would become 9007199254740992",
        ),
        (
            pl.Series([1, 2, None], dtype=pl.Int32),
            [("1", "300"), ("", "1,5"), ("2", str(2**53 + 1))],
            f"'{2**53 + 1}' doesn't fit column 'n': with '1,5' the column holds decimal numbers, which keep about 15 digits, "
            "so it would become 9007199254740992",
        ),
        (  # the column's values for a number below 0 first (they fit), then for one with decimal places
            pl.Series([2**53 + 1, 5, None], dtype=pl.UInt64),
            [("", "-1"), ("5", "1,5")],
            "'1,5' doesn't fit column 'n': with it the column holds decimal numbers, which keep about 15 digits, but it "
            "has longer whole numbers (e.g. 9007199254740993 would become 9007199254740992)",
        ),
    ],
    ids=["column", "typed", "other", "other beyond", "column after below 0"],
)
def test_replace_with_a_number_with_decimal_places_that_decimal_numbers_dont_keep_stops(act, values, pairs, message):
    """With the message of Fill empty values, where Fill has one; before, the column became text."""
    df = pl.DataFrame({"n": values})
    with pytest.raises(ActionError, match=f"^{re.escape('Replace with: ' + message)}$"):
        replace(act, df, ["n"], pairs)
    if len(pairs) == 1:
        with pytest.raises(ActionError, match=f"^{re.escape(message)}$"):
            fill(act, df, "n", pairs[0][1])


@pytest.mark.parametrize(("value", "words"), [("1e400", "too big for"), ("-1e309", "too big for"), ("1e-400", "too close to 0 for")])
def test_replace_with_a_number_beyond_decimal_numbers_in_whole_numbers_stops_as_fill_does(act, value, words):
    """As Fill empty values, also where no cell gets it (Fill stops in a column without empty cells
    too); a Find of it finds no cell, as in Filter rows. Before, the column became text, "because
    '1e400' isn't an integer"."""
    df = pl.DataFrame({"n": pl.Series([1, 2, None], dtype=pl.Int64)})
    for pairs in ([("", value)], [("5", value)]):
        with pytest.raises(ActionError, match=f"^Column 'n': '{re.escape(value)}' is {words} a decimal number: "):
            replace(act, df, ["n"], pairs)
    with pytest.raises(ActionError, match=f"^'{re.escape(value)}' is {words} a decimal number \\(column 'n'\\): "):
        fill(act, df.drop_nulls(), "n", value)
    assert unchanged(replace(act, df, ["n"], [(value, "7")]), df)


@pytest.mark.parametrize(
    ("dtype", "value", "wider"),
    [
        (pl.Decimal(10, 2), "0,005", pl.Decimal(11, 3)),
        (pl.Decimal(10, 2), "1e20", pl.Decimal(23, 2)),
        (pl.Decimal(10, 0), "1,50", pl.Decimal(12, 2)),  # as it is written, as Fill
        (pl.Decimal(10, 0), "7,00", pl.Decimal(10, 0)),  # zeros beyond the column's decimal places count as none
        (pl.Decimal(38, 2), "0,001", pl.Decimal(38, 3)),
        (pl.Decimal(38, 36), "0," + "0" * 37 + "1", pl.Decimal(38, 38)),  # 38 decimal places: the limit
    ],
)
def test_replace_with_more_digits_than_exact_decimals_have_does_what_fill_does(act, dtype, value, wider):
    """The column gets the decimal places and the digits before the decimal point that the value needs,
    as Fill empty values gives them (before, it became text, with a warning; 7,00 kept the type
    already); a Find of it finds no cell, as in Filter rows."""
    df = pl.DataFrame({"n": pl.Series([Decimal(0), None], dtype=dtype)})
    ctx = StubContext()
    out = replace(act, df, ["n"], [("", value)], ctx)
    assert out.equals(fill(act, df, "n", value)) and out.schema["n"] == wider and not ctx.warnings
    assert out["n"].to_list() == [0, Decimal(value.replace(",", "."))]
    ctx = StubContext()
    assert unchanged(replace(act, df, ["n"], [(value, "7")], ctx), df) and not ctx.warnings


@pytest.mark.parametrize(
    ("dtype", "value", "message"),
    [
        (pl.Decimal(38, 36), "0," + "0" * 38 + "1", "'{v}' has too many digits for column 'n': an exact decimal holds 38, decimal places included"),
        (pl.Decimal(10, 2), "1e38", "'{v}' has too many digits for column 'n': an exact decimal holds 38, decimal places included"),
        (pl.Decimal(10, 2), "NaN", "'{v}' doesn't fit column 'n': an exact decimal holds no NaN or infinity (a decimal number does)"),
        (pl.Decimal(10, 2), "-inf", "'{v}' doesn't fit column 'n': an exact decimal holds no NaN or infinity (a decimal number does)"),
    ],
    ids=["39 places", "39 digits", "NaN", "infinity"],
)
def test_replace_with_a_number_that_no_exact_decimal_holds_stops_as_fill_does(act, dtype, value, message):
    """Just beyond 38 digits, NaN and infinity: the message of Fill empty values (before, the column
    became text, with a warning). Only a row that writes the value: one whose Find is in no cell
    leaves the column as it is."""
    df = pl.DataFrame({"n": pl.Series([Decimal(0), None], dtype=dtype)})
    message = message.format(v=value)
    with pytest.raises(ActionError, match=f"^{re.escape('Replace with: ' + message)}$"):
        replace(act, df, ["n"], [("", value)])
    with pytest.raises(ActionError, match=f"^{re.escape(message)}$"):
        fill(act, df, "n", value)
    assert unchanged(replace(act, df, ["n"], [("5", value)]), df)


def test_replace_with_values_of_exact_decimals_that_need_more_digits_together_stops(act):
    """Each new value fits alone, but with the decimal places of one the other has too many digits
    before the decimal point (Fill has one value only). With the values of the column: the message of
    Fill empty values."""
    df = pl.DataFrame({"n": pl.Series([Decimal(1), Decimal(2), Decimal("3.25"), None], dtype=pl.Decimal(10, 2))})
    both = replace(act, df, ["n"], [("1", "0,005"), ("2", "1e20")])
    assert both.schema["n"] == pl.Decimal(24, 3) and both["n"].to_list() == [Decimal("0.005"), 10**20, Decimal("3.25"), None]
    df = df.cast({"n": pl.Decimal(38, 2)})
    message = "Replace with: '1e30' doesn't fit column 'n': with '0,0000000001' the column holds exact decimals of 38 digits, 10 of them decimal places"
    with pytest.raises(ActionError, match=f"^{re.escape(message)}$"):
        replace(act, df, ["n"], [("1", "0,0000000001"), ("2", "1e30")])
    long = pl.DataFrame({"n": pl.Series([Decimal(10**34), None], dtype=pl.Decimal(38, 2))})
    message = "'0,00001' has too many decimal places for the values of column 'n' (e.g. 10000000000000000000000000000000000.00): an exact decimal holds 38 digits, decimal places included"
    with pytest.raises(ActionError, match=f"^{re.escape('Replace with: ' + message)}$"):
        replace(act, long, ["n"], [("", "0,00001")])
    with pytest.raises(ActionError, match=f"^{re.escape(message)}$"):
        fill(act, long, "n", "0,00001")


def replaced_rows(out: pl.DataFrame) -> list[int]:
    """The numbers N of the rows whose D Replace made 2000-01-01."""
    return [n for n, d in zip(out["N"], out["D"], strict=True) if d is not None and d.year == 2000]


@pytest.mark.parametrize(
    "local",  # on this PC's clock: winter, summer with microseconds, and the times of Berlin's clock changes
    [
        dt.datetime(2026, 1, 1, 8, 30),
        dt.datetime(2026, 7, 1, 10, 0, 0, 123_457),
        dt.datetime(2026, 10, 25, 2, 30),  # on a PC in Berlin: the first of the two moments (fold 0)
        dt.datetime(2026, 10, 25, 2, 30, fold=1),  # the second
        dt.datetime(2026, 3, 29, 2, 30),
    ],
)
@pytest.mark.parametrize("unit", ["us", "ns"])
@pytest.mark.parametrize("zone", ["UTC", "Europe/Berlin", "America/New_York"])
def test_replace_of_a_whole_date_time_with_a_date_time_parameter_alone_is_its_moment(act, zone, unit, local):
    """A date-time parameter alone in Find or Replace with, such as {Now}, is the moment that it
    holds (a time of this PC's clock; of a time that a clock change repeats, the one its fold
    names), as Filter rows and Fill empty values read it, without a check of the clock change: it
    is one moment. The same digits typed are the local time of the column's zone, as the grid
    shows it. Before, a Find stopped with a technical message, and Replace with wrote the digits
    as the local time of the column's zone: in a column whose zone isn't this PC's, another moment."""
    value = DateTimeText(local.isoformat(sep=" "), local)  # the setting "{Now}", filled in
    moment = expressions.moment(local, by_fold=True).dt.convert_time_zone(zone).dt.cast_time_unit(unit)
    as_shown = pl.Series([local]).dt.replace_time_zone(zone, ambiguous="earliest", non_existent="null").dt.cast_time_unit(unit)
    other = pl.Series([dt.datetime(2020, 1, 1)]).dt.replace_time_zone(zone).dt.cast_time_unit(unit)
    df = pl.DataFrame({"D": pl.concat([moment, as_shown, other, pl.Series([None], dtype=moment.dtype)]), "N": [1, 2, 3, 4]})
    kept = act("rows.filter", df, {"conditions": [{"column": "D", "operator": "=", "value": value}]})["N"].to_list()
    assert replaced_rows(replace(act, df, ["D"], [(value, "2000-01-01")], match="whole")) == kept and 1 in kept
    filled = act("rows.fill", df, {"columns": ["D"], "method": "value", "value": value})
    assert replace(act, df, ["D"], [("", value)], match="whole").equals(filled)
    typed = [(str(value), "2000-01-01")]
    if zone == "Europe/Berlin" and local.month in (3, 10):
        with pytest.raises(ActionError, match="a clock change"):
            replace(act, df, ["D"], typed, match="whole")
    else:
        shown = [n for n, d in zip(df["N"], df["D"], strict=True) if d is not None and d == as_shown[0]]
        assert replaced_rows(replace(act, df, ["D"], typed, match="whole")) == shown and 2 in shown


@pytest.mark.parametrize("value", ["=TIMESTAMP '2026-01-01 08:30:00'", "2026-01-01 08:30"])
def test_a_date_time_parameter_of_a_project_in_replace_is_the_moment_that_filter_rows_finds(registry, tmp_path, value):
    """Through the engine: {Cut} alone in a row of Replace is filled in as a date-time parameter
    (a formula or a fixed value), as in Filter rows and Fill empty values."""
    moment = expressions.moment(dt.datetime(2026, 1, 1, 8, 30))  # 08:30 of this PC's clock, in UTC
    digits = pl.Series([dt.datetime(2026, 1, 1, 8, 30)]).dt.replace_time_zone("UTC")  # 08:30 in UTC
    utc = pl.concat([moment, digits, pl.Series([None], dtype=moment.dtype)])
    pl.DataFrame({"D": utc, "N": [1, 2, 3]}).write_parquet(tmp_path / "times.parquet")
    project = Project(name="Cut", parameters=[Parameter("Cut", value)])
    project.path = tmp_path / "cut.tafl"
    steps = {
        "Filter": ("rows.filter", {"conditions": [{"column": "D", "operator": "=", "value": "{Cut}"}]}),
        "Find": ("text.replace", {"columns": ["D"], "match": "whole", "replacements": [{"find": "{Cut}", "replace": "2000-01-01"}]}),
        "Fill": ("rows.fill", {"columns": ["D"], "method": "value", "value": "{Cut}"}),
        "New": ("text.replace", {"columns": ["D"], "match": "whole", "replacements": [{"find": "", "replace": "{Cut}"}]}),
    }
    for name, (action_id, params) in steps.items():
        table = project.add_table(name)
        project.add_step(table, "parquet.import", {"file": "times.parquet"})
        project.add_step(table, action_id, params)
    engine = Engine(project, registry)
    results = {name: engine.evaluate(name).df for name in steps}
    kept = results["Filter"]["N"].to_list()  # the moment, and 08:30 in UTC too on a PC in UTC
    assert replaced_rows(results["Find"]) == kept and 1 in kept
    assert results["New"].equals(results["Fill"]) and results["New"]["D"][2] == moment[0]


def test_replace_with_a_date_time_parameter_in_a_column_without_a_time_zone_reads_its_digits(act):
    """Without a time zone, a date-time parameter alone is its date and time, as before and as in
    Filter rows."""
    local = dt.datetime(2026, 7, 1, 10, 0, 0, 123_457)
    value = DateTimeText(local.isoformat(sep=" "), local)
    df = pl.DataFrame({"D": [local, dt.datetime(2020, 1, 1), None], "N": [1, 2, 3]})
    assert replaced_rows(replace(act, df, ["D"], [(value, "2000-01-01")], match="whole")) == [1]
    assert act("rows.filter", df, {"conditions": [{"column": "D", "operator": "=", "value": value}]})["N"].to_list() == [1]
    assert replace(act, df, ["D"], [("", value)], match="whole")["D"].to_list() == [local, dt.datetime(2020, 1, 1), local]


def test_replace_with_a_fixed_parameter_with_an_offset_in_a_column_without_a_time_zone(registry, pc_zone):
    """{At} = 2026-07-01 10:00+00:00 is 12:00 of this PC's clock in Berlin, its value: in a column
    without a time zone that local time, as in Filter rows (not the digits written, and no stop)."""
    pc_zone("Europe/Berlin")
    found = core_parameters.values(Project(parameters=[Parameter("At", "2026-07-01 10:00+00:00")]))
    action = registry.actions["text.replace"]
    raw = {"columns": ["T"], "match": "whole", "replacements": [{"find": "", "replace": "{At}"}]}
    df = pl.DataFrame({"T": pl.Series([None, dt.datetime(2020, 1, 1)], dtype=pl.Datetime("us"))})
    out = action(df, core_parameters.fill(action.params, raw, found), StubContext())
    assert out["T"].to_list() == [dt.datetime(2026, 7, 1, 12, 0), dt.datetime(2020, 1, 1)]


@pytest.mark.parametrize(
    ("match", "pairs"),
    [("whole", [("a", "ab")]), ("contains", [("a", "ab")]), ("regex", [("^(a)", "${1}b")])],  # twice would give "abb"
)
def test_replace_changes_a_column_named_twice_once(act, match, pairs):
    """A column twice in "In columns" (only a project file written by hand or by a program can
    have it) is changed once. Before, the step stopped with a message about a regular expression."""
    df = pl.DataFrame({"A": ["a", "b"], "B": ["a", "b"]})
    out = replace(act, df, ["A", "B", "A"], pairs, match=match)
    assert out.columns == ["A", "B"] and out["A"].to_list() == out["B"].to_list() == ["ab", "b"]
    ctx = StubContext()
    out = replace(act, pl.DataFrame({"N": [1, 2]}), ["N", "N"], [("1", "x")], ctx, match="whole")
    assert out["N"].to_list() == ["x", "2"] and len(ctx.warnings) == 1  # 'N' was converted to text …, once


@pytest.mark.parametrize("find", ["2025-01-01 08:30", "01.01.2025 08:30:15", "2025-01-01 00:00:00.000000001", "2025-01-01 00:30", "2025-01-01 00:00:01"])
def test_replace_of_a_whole_date_with_a_time_of_day_makes_the_column_text(act, find):
    """2025-01-01 08:30 is no date: the column becomes text, as for any other value that isn't
    one, and no date equals it. Before, the time was dropped: it found 2025-01-01. Midnight is the
    date."""
    df = pl.DataFrame({"D": [dt.date(2025, 1, 1), dt.date(2025, 1, 2)]})
    ctx = StubContext()
    out = replace(act, df, ["D"], [(find, "2030-01-01")], ctx, match="whole")
    assert out["D"].to_list() == ["2025-01-01", "2025-01-02"] and ctx.warnings == [f"'D' was converted to text because '{find}' isn't a date"]
    with_time = replace(act, df, ["D"], [("2025-01-02", "2030-01-01 08:30")], StubContext(), match="whole")
    assert with_time["D"].to_list() == ["2025-01-01", "2030-01-01 08:30"]
    assert replace(act, df, ["D"], [("2025-01-01 00:00:00.000", "2030-01-01 00:00")], match="whole")["D"].to_list() == [dt.date(2030, 1, 1), dt.date(2025, 1, 2)]


@pytest.mark.parametrize("unit", ["ms", "us", "ns"])
@pytest.mark.parametrize("zone", ["UTC", "Europe/Berlin", "Asia/Kolkata"])
def test_replace_of_a_whole_date_time_with_a_time_zone_is_its_moment(act, unit, zone):
    """In a column with a time zone, a typed date-time with Z or an offset is that moment, in Find
    and in Replace with, whatever the column's zone (without the check of the clock change: it is one
    moment). Before, the column became text: "isn't a date-time"."""
    at = pl.Series([dt.datetime(2025, 12, 31, 8, 30), dt.datetime(2025, 12, 31, 9, 30), None]).dt.replace_time_zone("UTC")
    df = pl.DataFrame({"D": at.dt.convert_time_zone(zone).dt.cast_time_unit(unit), "N": [1, 2, 3]})
    out = replace(act, df, ["D"], [("2025-12-31T08:30:00Z", "2026-10-25 02:30+02:00"), ("2025-12-31 10:30+01:00", "2000-01-01T00:00:00-05:00"), ("", "2027-01-01T00:00:00+0530")], match="whole")
    assert out.schema == df.schema
    moments = [dt.datetime(2026, 10, 25, 0, 30), dt.datetime(2000, 1, 1, 5, 0), dt.datetime(2026, 12, 31, 18, 30)]
    assert out["D"].dt.convert_time_zone("UTC").to_list() == [m.replace(tzinfo=dt.UTC) for m in moments]  # the first 02:30 in Berlin


def _period_message(label: str, typed: str, column: bool = True, zone: str = "America/Vancouver", period: str = "from 2026-11-01 09:00:00 to 2027-03-14 10:00:00 in UTC") -> str:
    where = " (column 'D')" if column else ""  # a moment is read once for all columns of its type: the step names the column
    return (
        f"{label or 'Column ' + repr('D') + ': '}'{typed}'{where} is in a period in which Tafl's rules of the time zone {zone} are older than its "
        f"current rules and give other local times: {period}. Before this step, change the column with Change type / format to "
        "Date and time, which has no time zone and keeps the local times that the grid shows (then 'now', 'today' and "
        "date-time parameters are this PC's time)"
    )


@pytest.mark.parametrize(
    ("find", "new", "label", "typed"),
    [
        ("", "2026-12-01 12:00", "Replace with: ", "2026-12-01 12:00"),  # a local time there: 20:00 in UTC by Tafl's rules
        ("", "2026-12-01T20:00:00Z", "", "2026-12-01T20:00:00Z"),  # a moment there, whose local time would be wrong
        ("", DateTimeText(" 2026-12-01 12:00:00 ", dt.datetime(2026, 12, 1, 12)), "", "2026-12-01 12:00:00"),  # a parameter
    ],
    ids=["local", "moment", "parameter"],
)
def test_replace_with_a_date_time_in_a_period_of_older_rules_of_the_columns_time_zone_stops(act, find, new, label, typed):
    """America/Vancouver keeps -07:00 from 2026-11-01 on; Tafl's rules still have its clock changes.
    The advice works: without the time zone, the column keeps the local times that the grid shows."""
    at = pl.Series([dt.datetime(2026, 7, 1, 19), None]).dt.replace_time_zone("UTC").dt.convert_time_zone("America/Vancouver")
    df = pl.DataFrame({"D": at})
    with pytest.raises(ActionError) as stop:
        replace(act, df, ["D"], [(find, new)], match="whole")
    assert str(stop.value) == _period_message(label, typed, column=bool(label))
    naive = act("columns.change_type", df, {"columns": [{"column": "D", "type": "datetime"}]})
    if label:
        out = replace(act, naive, ["D"], [(find, new)], match="whole")
        assert out["D"].to_list() == [dt.datetime(2026, 7, 1, 12), dt.datetime(2026, 12, 1, 12)]
    just_outside = replace(act, df, ["D"], [("", "2026-11-01T08:59:59.999999Z")], match="whole")
    assert just_outside["D"].dt.convert_time_zone("UTC")[1] == dt.datetime(2026, 11, 1, 8, 59, 59, 999999, tzinfo=dt.UTC)


@pytest.mark.parametrize(
    "find",
    [
        "2026-12-01 12:00",  # a local time deep inside the period: by both rules a moment in it (20:00 or 19:00 in UTC)
        "2026-12-01T20:00:00Z",  # a moment
        DateTimeText(" 2026-12-01 12:00:00 ", dt.datetime(2026, 12, 1, 12)),  # a parameter: a moment of this PC's clock
        "2026-11-01T09:30:00+00:00",  # a moment near the start
        "2027-03-13 02:00",  # a local time a day before the end (10:00 in UTC by Tafl's rules, 09:00 by the current ones)
    ],
    ids=["local", "moment", "parameter", "moment near the start", "a day before the end"],
)
def test_find_compares_a_date_time_in_such_a_period_exactly(act, find):
    """Find only compares: no value of the column is in the period (every step stops at one), so
    such a date-time finds no cell, by Tafl's rules as by the current ones."""
    at = pl.Series([dt.datetime(2026, 7, 1, 19), None]).dt.replace_time_zone("UTC").dt.convert_time_zone("America/Vancouver")
    df = pl.DataFrame({"D": at, "E": at})
    out = replace(act, df, ["D", "E"], [(find, "2026-07-01 13:00")], match="whole")
    assert out.equals(df) and out.schema == df.schema


@pytest.mark.parametrize(
    ("find", "zone", "period"),
    [
        ("2026-11-01 02:30", "America/Vancouver", "from 2026-11-01 09:00:00 to 2027-03-14 10:00:00 in UTC"),  # 10:30 in UTC
        ("2027-03-14 01:00", "America/Vancouver", "from 2026-11-01 09:00:00 to 2027-03-14 10:00:00 in UTC"),  # an hour before its end
        ("2026-03-29 03:30", "Europe/Chisinau", "from 2026-03-29 00:00:00 to 2026-03-29 01:00:00 in UTC"),  # an hour long
    ],
    ids=["start", "end", "Chisinau"],
)
def test_find_stops_at_a_local_time_within_two_hours_of_the_ends_of_such_a_period(act, find, zone, period):
    """As in Filter rows: near the start or the end the current rules can read it as a moment on
    the other side, or as none (the current rules skip Chisinau's 03:30). These Vancouver local
    times are moments in the period by both rules too, but the margin doesn't ask the current rules."""
    df = pl.DataFrame({"D": pl.Series([dt.datetime(2026, 7, 1, 19), None]).dt.replace_time_zone("UTC").dt.convert_time_zone(zone)})
    with pytest.raises(ActionError) as stop:
        replace(act, df, ["D"], [(find, "2026-07-01 13:00")], match="whole")
    assert str(stop.value) == _period_message("Find: ", find, zone=zone, period=period)


@pytest.mark.parametrize(("find", "new"), [("2025-12-31T08:30:00Z", "2026-01-01"), ("2025-12-31", "2026-01-01 08:30+01:00")])
def test_replace_of_a_whole_date_time_with_a_time_zone_in_a_column_without_one_stops(act, find, new):
    df = pl.DataFrame({"D": [dt.datetime(2025, 12, 31, 8, 30)]})
    label, text = ("Find", find) if find.endswith("Z") else ("Replace with", new)
    zone = "Z" if find.endswith("Z") else "+01:00"
    with pytest.raises(ActionError) as error:
        replace(act, df, ["D"], [(find, new)], match="whole")
    assert str(error.value) == f"{label}: '{text}' has a time zone ({zone}), but column 'D' has none: use the date and time without it, as the grid shows them"


@pytest.mark.parametrize(
    ("unit", "find", "new", "target", "nanos"),
    [
        ("ms", "2025-01-01 08:30:00.0005", "2030-01-01 00:00:00.0005", "us", 500_000),
        ("ms", "2025-01-01 08:30:00.000000001", "2030-01-01 00:00:00.000001", "us", 1_000),
        ("ms", "2025-01-01 08:30:00.000000001", "2030-01-01 00:00:00.000000001", "ns", 1),
        ("us", "2025-01-01 08:30:00.000000001", "2030-01-01 00:00:00.0000005", "ns", 500),
    ],
)
@pytest.mark.parametrize("zone", [None, "UTC", "Europe/Berlin"])
def test_replace_with_more_digits_than_the_column_holds_makes_its_unit_finer(act, unit, find, new, target, nanos, zone):
    """A Find with digits below the column's unit is between two of its values: it finds no cell, as
    in Filter rows. A Replace with with such digits makes the column's unit finer, as Fill empty
    values does: the other values stay as they are. Before, both were cut to the unit without a
    message: Find found 08:30:00, and the new value lost its digits."""
    df = pl.DataFrame({"D": pl.Series([dt.datetime(2025, 1, 1, 8, 30), dt.datetime(2025, 1, 1, 9)]).dt.replace_time_zone(zone).dt.cast_time_unit(unit)})
    assert replace(act, df, ["D"], [(find, "2030-01-01")], match="whole").equals(df)
    assert act("rows.filter", df, {"conditions": [{"column": "D", "operator": "=", "value": find}]}).is_empty()
    out = replace(act, df, ["D"], [("2025-01-01 09:00", new), (find, "2031-01-01")], match="whole")
    assert out.schema["D"] == pl.Datetime(target, zone)
    assert out["D"].dt.replace_time_zone(None).to_list()[0] == dt.datetime(2025, 1, 1, 8, 30)  # as it was, also for Find
    assert out["D"].dt.year().to_list() == [2025, 2030] and out["D"].dt.nanosecond().to_list() == [0, nanos]
    filled = act("rows.fill", df.with_columns(pl.lit(None, dtype=df.schema["D"]).alias("D")), {"columns": ["D"], "method": "value", "value": new})
    assert filled.schema["D"] == out.schema["D"]  # as Fill empty values


@pytest.mark.parametrize("unit", ["ms", "us", "ns"])
def test_replace_with_digits_that_no_unit_holds_stops(act, unit):
    """Digits below a nanosecond, and digits below a microsecond in a year that nanoseconds don't
    reach (1677 to 2262), can't be in any column: the step stops, as Fill empty values does."""
    values = [dt.datetime(2025, 1, 1, 9)] + ([] if unit == "ns" else [dt.datetime(2300, 1, 1)])  # no 2300 in nanoseconds
    df = pl.DataFrame({"D": pl.Series(values, dtype=pl.Datetime(unit))})
    for new, why in (
        ("2030-01-01 00:00:00.0000000005", "date-times hold no digits below a nanosecond"),
        ("2300-01-01 00:00:00.000000001", "its digits below a microsecond need nanoseconds, which reach only from 1677 to 2262"),
    ):
        with pytest.raises(ActionError) as error:
            replace(act, df, ["D"], [("2025-01-01 09:00", new)], match="whole")
        assert str(error.value) == f"Replace with: '{new}' doesn't fit column 'D': {why}"
    assert replace(act, df, ["D"], [("2300-01-01 00:00:00.000000001", "2030-01-01")], match="whole").equals(df)  # finds no cell


def test_replace_with_nanoseconds_in_a_column_with_values_beyond_them_stops(act):
    """With 08:30:00.0000005 the column would hold nanoseconds, which can't hold its 2300. A column
    of milliseconds with a value in the year 318,857 can't become microseconds either: Polars can't
    write such a year, so the message has no example."""
    df = pl.DataFrame({"D": [dt.datetime(2025, 1, 1, 9), dt.datetime(2300, 1, 1)]})
    with pytest.raises(ActionError) as error:
        replace(act, df, ["D"], [("2025-01-01 09:00", "2030-01-01 08:30:00.0000005")], match="whole")
    assert str(error.value) == (
        "Replace with: '2030-01-01 08:30:00.0000005' doesn't fit column 'D': with it the column holds nanoseconds, "
        "which reach only from 1677 to 2262, but it has values beyond them (e.g. 2300-01-01 00:00:00)"
    )
    far = pl.DataFrame({"D": pl.Series([10**12, 10**16, None], dtype=pl.Int64).cast(pl.Datetime("ms"))})  # an empty cell to fill
    with pytest.raises(ActionError) as error:
        replace(act, far, ["D"], [("", "2030-01-01 08:30:00.0005")], match="whole")
    assert str(error.value) == (
        "Replace with: '2030-01-01 08:30:00.0005' doesn't fit column 'D': with it the column holds microseconds, "
        "but it has values beyond them"
    )


@pytest.mark.parametrize("zone", [None, "UTC", "Europe/Berlin"])
def test_replace_of_a_whole_date_time_in_nanoseconds_keeps_its_digits(act, zone):
    """A column of nanoseconds holds 08:30:00.000000001: Find finds it, and Replace with writes it.
    Before, both were read in microseconds: Find found 08:30:00, and Replace with wrote 08:30:00."""
    texts = ["2025-01-01 08:30:00.000000001", "2025-01-01 08:30:00", None]
    df = pl.DataFrame({"D": pl.Series(texts).str.to_datetime(time_unit="ns").dt.replace_time_zone(zone), "N": [1, 2, 3]})
    out = replace(act, df, ["D"], [(texts[0], "2030-01-01"), ("", "2030-01-01 00:00:00.000000007")], match="whole")
    assert out.schema == df.schema
    assert out["D"].dt.replace_time_zone(None).to_list()[:2] == [dt.datetime(2030, 1, 1), dt.datetime(2025, 1, 1, 8, 30)]
    assert out["D"].dt.nanosecond().to_list() == [0, 0, 7]


def test_replace_of_a_whole_date_time_with_a_date_time_parameter_in_a_millisecond_column(act):
    """{Now} has microseconds: in a column of milliseconds it finds no cell, and as a new value it
    makes the column microseconds (as a typed value with those digits). At a whole millisecond the
    column stays milliseconds."""
    stamp = dt.datetime(2026, 7, 1, 10, 0, 0, 123_456)
    df = pl.DataFrame({"D": pl.Series([stamp, dt.datetime(2026, 1, 1)], dtype=pl.Datetime("ms")).dt.replace_time_zone("UTC")})
    now = DateTimeText(stamp.isoformat(sep=" "), stamp)
    assert replace(act, df, ["D"], [(now, "2030-01-01")], match="whole").equals(df)
    out = replace(act, df, ["D"], [("2026-01-01", now)], match="whole")
    assert out.schema["D"] == pl.Datetime("us", "UTC") and out["D"][1] == expressions.moment(stamp)[0]
    whole = DateTimeText("2026-07-01 10:00:00.123000", stamp.replace(microsecond=123_000))
    out = replace(act, df, ["D"], [("2026-01-01", whole)], match="whole")
    assert out.schema["D"] == pl.Datetime("ms", "UTC") and out["D"][1] == expressions.moment(whole.value)[0]


def test_replace_of_a_whole_date_time_with_t_and_without_seconds(act):
    """As in Filter rows: 2025-12-31T08:30 is a date-time, also with Z or an offset. Before, the
    column became text ("isn't a date-time")."""
    naive = pl.DataFrame({"D": [dt.datetime(2025, 12, 31, 8, 30), dt.datetime(2025, 12, 31, 9, 30)]})
    out = replace(act, naive, ["D"], [("2025-12-31T08:30", "2030-01-01T10:15")], match="whole")
    assert out["D"].to_list() == [dt.datetime(2030, 1, 1, 10, 15), dt.datetime(2025, 12, 31, 9, 30)]
    zoned = naive.with_columns(pl.col("D").dt.replace_time_zone("UTC").dt.convert_time_zone("Europe/Berlin"))
    out = replace(act, zoned, ["D"], [("2025-12-31T09:30Z", "2030-01-01T10:15+01:00")], match="whole")
    assert out["D"].dt.convert_time_zone("UTC").to_list() == [dt.datetime(2025, 12, 31, 8, 30, tzinfo=dt.UTC), dt.datetime(2030, 1, 1, 9, 15, tzinfo=dt.UTC)]
    days = pl.DataFrame({"D": [dt.date(2025, 12, 31)]})
    assert replace(act, days, ["D"], [("2025-12-31T00:00", "2026-01-01T00:00")], match="whole")["D"].to_list() == [dt.date(2026, 1, 1)]


@pytest.mark.parametrize("zone", [None, "UTC", "Europe/Berlin"])
@pytest.mark.parametrize("new", ["9999-12-31 00:00", "1500-01-01 08:30:00.123456", "2262-04-12 12:00", "9999-12-31T00:00:00Z", "{Far}"])
@pytest.mark.parametrize("find", ["", "2026-01-01"])
def test_replace_with_a_date_time_beyond_nanoseconds_makes_the_column_microseconds(act, zone, new, find):
    """By the range rule of Tafl, as Fill empty values does: nanoseconds reach only from 1677 to
    2262, so a new value beyond them makes a column of them microseconds, when none of its values has
    digits below a microsecond. Before, the cell became empty without a message (a value typed with
    a time zone) or the step stopped with a technical error."""
    if zone is None and new.endswith("Z"):
        return  # a time zone in a column without one stops the step (see above)
    at = pl.Series([dt.datetime(2026, 1, 1), None], dtype=pl.Datetime("ns")).dt.replace_time_zone(zone)
    df = pl.DataFrame({"D": at})
    far = dt.datetime(9999, 12, 31, 8, 30)
    value = DateTimeText(far.isoformat(sep=" "), far) if new == "{Far}" else new  # a date-time parameter alone
    out = replace(act, df, ["D"], [(find, value)], match="whole")
    assert out.schema["D"] == pl.Datetime("us", zone)  # as Fill makes it
    filled = act("rows.fill", df, {"columns": ["D"], "method": "value", "value": value})
    assert filled.schema["D"] == out.schema["D"]
    row = 0 if find else 1
    if new.endswith("Z"):
        expected = dt.datetime(9999, 12, 31, tzinfo=dt.UTC)
    elif new == "{Far}" and zone is not None:
        expected = expressions.moment(far)[0]
    else:
        local = far if new == "{Far}" else dtypes.parse_datetimes(pl.Series([new]))[0]
        expected = pl.Series([local]).dt.replace_time_zone(zone)[0]
    assert out["D"][row] == expected and out["D"].null_count() == (1 if find else 0)
    assert out["D"].dt.replace_time_zone(None)[1 - row] == (dt.datetime(2026, 1, 1) if find == "" else None)


def test_replace_with_a_date_time_beyond_nanoseconds_stops_when_nanoseconds_would_be_lost(act):
    """Microseconds would cut a value of the column, and a value beyond nanoseconds can't be beside
    one that needs them: the step stops, as Fill empty values does."""
    df = pl.DataFrame({"D": pl.Series(["2026-01-01 00:00:00.000000001", None]).str.to_datetime(time_unit="ns")})
    with pytest.raises(ActionError) as error:
        replace(act, df, ["D"], [("", "9999-12-31 00:00")], match="whole")
    assert str(error.value) == (
        "Replace with: '9999-12-31 00:00' doesn't fit column 'D': nanoseconds reach only from 1677 to 2262, so with it "
        "the column holds microseconds, but it has values with nanoseconds (e.g. 2026-01-01 00:00:00.000000001 would "
        "become 2026-01-01 00:00:00)"
    )
    plain = pl.DataFrame({"D": pl.Series([dt.datetime(2026, 1, 1), None], dtype=pl.Datetime("ns"))})
    with pytest.raises(ActionError) as error:
        replace(act, plain, ["D"], [("", "9999-12-31 00:00"), ("2026-01-01", "2026-01-02 00:00:00.000000001")], match="whole")
    assert str(error.value) == (
        "Replace with: '9999-12-31 00:00' doesn't fit column 'D': nanoseconds reach only from 1677 to 2262, and "
        "'2026-01-02 00:00:00.000000001' needs them"
    )


@pytest.mark.parametrize(("zone", "new", "unit"), [("Europe/Berlin", "2262-04-12 00:30", "ns"), ("Pacific/Kiritimati", "2262-04-12 12:00", "ns"), ("UTC", "2262-04-12 00:30", "us"), ("America/New_York", "1677-09-20 19:00", "us"), ("America/New_York", "1677-09-20 20:00", "ns")])
def test_replace_near_the_ends_of_nanoseconds_reads_the_moment_in_the_columns_zone(act, zone, new, unit):
    """Nanoseconds end at 2262-04-11 23:47:16 in UTC: 2262-04-12 00:30 in Berlin (23:30 in UTC: the grid's
    rules have no summer time that far ahead) is inside them, so the column keeps nanoseconds; in UTC it is
    beyond them."""
    df = pl.DataFrame({"D": pl.Series([dt.datetime(2026, 1, 1), None], dtype=pl.Datetime("ns")).dt.replace_time_zone(zone)})
    out = replace(act, df, ["D"], [("", new)], match="whole")
    assert out.schema["D"] == pl.Datetime(unit, zone)
    moment = dtypes.parse_datetimes(pl.Series([new])).dt.replace_time_zone(zone).dt.epoch("us")[0]  # Polars' local time
    assert out["D"].dt.epoch("us")[1] == moment  # (the local time itself in nanoseconds would be beyond them)


@pytest.mark.parametrize("zone", [None, "UTC", "Europe/Berlin"])
def test_replace_in_nanoseconds_finds_only_the_cells_that_equal_the_value(act, zone):
    """A Find without digits below a microsecond is compared in the column's unit. Before, Polars
    compared a column of nanoseconds with it in microseconds: Find 2025-12-31 08:30 also found
    08:30:00.000000001, Find 2025-12-31 found 00:00:00.000000001, and so did a date-time parameter."""
    texts = ["2025-12-31 08:30:00", "2025-12-31 08:30:00.000000001", "2025-12-31 00:00:00.000000001", "2025-12-31 00:00:00"]
    df = pl.DataFrame({"At": pl.Series(texts).str.to_datetime(time_unit="ns").dt.replace_time_zone(zone)})
    out = replace(act, df, ["At"], [("2025-12-31 08:30", "2000-01-01"), ("2025-12-31", "2001-01-01")], match="whole")
    assert out["At"].dt.year().to_list() == [2000, 2025, 2025, 2001]
    local = dt.datetime(2025, 12, 31, 8, 30)
    now = DateTimeText(local.isoformat(sep=" "), local)  # a date-time parameter alone
    if zone is not None:
        df = pl.DataFrame({"At": pl.concat([expressions.moment(local), expressions.moment(local)]).cast(pl.Datetime("ns", "UTC")).dt.convert_time_zone(zone)})
        df = df.with_columns(pl.col("At") + pl.Series([0, 1], dtype=pl.Duration("ns")))
    out = replace(act, df, ["At"], [(now, "2000-01-01")], match="whole")
    assert out["At"].dt.year().to_list()[:2] == [2000, 2025]
    far = replace(act, df, ["At"], [("2300-01-01", "2000-01-01")], match="whole")  # beyond nanoseconds: finds no cell
    assert far.equals(df)


def typed_local_time(nanos: int, zone: str | None) -> str:
    """The moment ``nanos`` (nanoseconds since 1970 in UTC) as the grid shows it in ``zone`` (by
    Polars' time zones: they have no summer time in 2262), typed with all its digits."""
    micros, below = divmod(nanos, 1000)
    moment = pl.Series([micros], dtype=pl.Int64).cast(pl.Datetime("us", "UTC"))
    local = moment.dt.convert_time_zone(zone or "UTC").dt.replace_time_zone(None)[0]
    return local.strftime("%Y-%m-%d %H:%M:%S.%f") + f"{below:03d}"


@pytest.mark.parametrize("zone", [None, "UTC", "Europe/Berlin", "America/New_York"])
def test_replace_with_date_times_at_the_ends_of_nanoseconds(act, zone):
    """Nanoseconds reach from 1677-09-21 00:12:43.145224192 to 2262-04-11 23:47:16.854775807 in UTC
    (in Berlin's local time of then 01:06:11, in New York's 1677-09-20 19:16:41): a typed value in
    their first and last microsecond is found and written exactly. Before, the microseconds of a
    value in the first one, which are before the first nanosecond, stopped the step with Polars'
    words ("conversion from datetime[μs] to datetime[ns] failed")."""
    ends = [-(2**63), -(2**63) + 1, -(2**63) + 807, 2**63 - 808, 2**63 - 2, 2**63 - 1]  # 807: the last of the first microsecond
    cells = pl.Series(ends, dtype=pl.Int64).cast(pl.Datetime("ns", "UTC"))
    cells = cells.dt.replace_time_zone(None) if zone is None else cells.dt.convert_time_zone(zone)
    df = pl.DataFrame({"T": cells.extend_constant(None, 1)})
    for k, nanos in enumerate(ends):
        texts = [typed_local_time(nanos, zone)]
        if zone is not None:  # with a time zone typed with it, its own moment
            texts.append(typed_local_time(nanos + 7_200_000_000_000, None) + "+02:00")
        for text in texts:
            written = replace(act, df, ["T"], [("", text)], match="whole")  # into the empty cell
            assert written.schema == df.schema and written["T"].to_physical().to_list() == [*ends, nanos], text
            found = replace(act, df, ["T"], [(text, "2000-01-01")], match="whole")
            assert [stamp.year if stamp else None for stamp in found["T"]] == [2000 if n == k else None if n == len(ends) else stamp.year for n, stamp in enumerate(df["T"])], text
    for nanos in (-(2**63) - 1, 2**63):  # just beyond them: a Find finds no cell, a new value stops the step
        text = typed_local_time(nanos, zone)
        assert replace(act, df, ["T"], [(text, "2000-01-01")], match="whole").equals(df), text
        with pytest.raises(ActionError, match="its digits below a microsecond need nanoseconds, which reach only from 1677 to 2262"):
            replace(act, df, ["T"], [("", text)], match="whole")


def test_replace_changes_the_unit_only_of_columns_where_it_replaces_a_cell(act):
    """As Fill empty values: a column where no cell gets the new value keeps its unit, and its digits
    don't stop the step. Before, every chosen column of that type became microseconds (C), and B,
    with a digit below a microsecond but no empty cell, stopped the step."""
    base = pl.Series([dt.datetime(2026, 1, 1)] * 3, dtype=pl.Datetime("us")).cast(pl.Datetime("ns")).dt.replace_time_zone("UTC")
    df = pl.DataFrame({"A": base.clone().scatter([1], None), "B": base + pl.Series([1, 0, 0], dtype=pl.Duration("ns")), "C": base})
    out = replace(act, df, ["A", "B", "C"], [("", "9999-12-31T00:00:00Z")], match="whole")
    assert out.schema["A"] == pl.Datetime("us", "UTC") and out["A"][1].year == 9999
    assert out.schema["B"] == out.schema["C"] == pl.Datetime("ns", "UTC") and out["B"].equals(df["B"]) and out["C"].equals(df["C"])
    with pytest.raises(ActionError, match="nanoseconds reach only from 1677 to 2262, so with it the column holds microseconds"):
        replace(act, df, ["B"], [("2026-01-01 00:00:00.000000001", "9999-12-31T00:00:00Z")], match="whole")


def test_replace_keeps_the_unit_where_an_earlier_row_finds_the_cells(act):
    """A cell gets the value of the first row that finds it: when that row's value fits the column,
    the column keeps its unit, though a later row has a value with finer digits."""
    df = pl.DataFrame({"D": pl.Series([dt.datetime(2026, 1, 1), None], dtype=pl.Datetime("ms"))})
    out = replace(act, df, ["D"], [("", "2030-01-01 00:00"), ("", "2031-01-01 00:00:00.0005")], match="whole")
    assert out.schema["D"] == pl.Datetime("ms") and out["D"][1] == dt.datetime(2030, 1, 1)
    out = replace(act, df, ["D"], [("2026-01-01", "2026-06-01"), ("", "2031-01-01 00:00:00.0005")], match="whole")
    assert out.schema["D"] == pl.Datetime("us") and out["D"].to_list() == [dt.datetime(2026, 6, 1), dt.datetime(2031, 1, 1, 0, 0, 0, 500)]
    untouched = pl.DataFrame({"D": pl.Series([dt.datetime(2026, 1, 1)], dtype=pl.Datetime("ms"))})
    assert replace(act, untouched, ["D"], [("", "2031-01-01 00:00:00.0005")], match="whole").schema["D"] == pl.Datetime("ms")


@pytest.mark.parametrize("new", ["9999-12-31T00:00:00Z", "9999-12-31T00:00:00+00:00", "1500-01-01T00:00:00Z"])
@pytest.mark.parametrize("find", ["", "2026-01-01"])
def test_replace_with_a_moment_beyond_nanoseconds_never_empties_a_cell(act, find, new):
    """In a column of nanoseconds a moment they don't reach is held in microseconds: the cell it
    replaces has it, and no other cell becomes empty."""
    at = pl.Series([dt.datetime(2026, 1, 1), None], dtype=pl.Datetime("ns")).dt.replace_time_zone("UTC")
    out = replace(act, pl.DataFrame({"D": at}), ["D"], [(find, new)], match="whole")
    replaced = 0 if find else 1  # the row that gets the new value
    assert out["D"].null_count() == (1 if find else 0)
    assert out["D"].dt.year()[replaced] == int(new[:4])


def test_replace_values_beyond_tafls_ranges(act):
    """A typed 1e400 or a number with more digits than a column of decimal numbers keeps stops
    Replace, and so does a date of the year 0. A new date-time after 2262 in a column of
    nanoseconds stopped with "conversion from datetime[us] to datetime[ns] failed": the column
    becomes microseconds, as in Fill empty values, unless a value has nanoseconds."""
    numbers = pl.DataFrame({"x": [1.5, 2.5]})

    def replace(df, find, new, column="x"):
        return act("text.replace", df, {"columns": [column], "match": "whole", "replacements": [{"find": find, "replace": new}]})

    assert replace(numbers, "1,5", "1.7976931348623157e308")["x"].to_list() == [1.7976931348623157e308, 2.5]
    for find, new, message in (
        ("1,5", "1e400", "Column 'x': '1e400' is too big for a decimal number: decimal numbers reach up to"),
        ("1e-400", "3", "Column 'x': '1e-400' is too close to 0 for a decimal number"),
        ("1,5", "12345678901234567", "Column 'x': '12345678901234567' has more digits than a decimal number keeps (about 15), so it would be 12345678901234568"),
    ):
        with pytest.raises(ActionError) as stop:
            replace(numbers, find, new)
        assert str(stop.value).startswith(message), str(stop.value)
    days = pl.DataFrame({"d": [dt.date(2025, 1, 1)]})
    with pytest.raises(ActionError, match="^Column 'd': '0000-01-01' is outside the years 1 to 9999 that Tafl takes in$"):
        replace(days, "2025-01-01", "0000-01-01", "d")
    nanos = pl.DataFrame({"t": pl.Series([0, 1_000], dtype=pl.Int64).cast(pl.Datetime("ns"))})
    out = replace(nanos, "1970-01-01 00:00:00", "2300-01-01 08:00", "t")
    assert out.schema["t"] == pl.Datetime("us") and out["t"].to_list() == [dt.datetime(2300, 1, 1, 8), dt.datetime(1970, 1, 1, 0, 0, 0, 1)]
    inside = replace(nanos, "1970-01-01 00:00:00", "2262-04-10 08:00", "t")
    assert inside.schema["t"] == pl.Datetime("ns")
    finer = pl.DataFrame({"t": pl.Series([0, 1], dtype=pl.Int64).cast(pl.Datetime("ns"))})
    with pytest.raises(ActionError) as stop:
        replace(finer, "1970-01-01 00:00:00", "2300-01-01", "t")
    assert str(stop.value).startswith(
        "Replace with: '2300-01-01' doesn't fit column 't': nanoseconds reach only from 1677 to 2262, so with it the column "
        "holds microseconds, but it has values with nanoseconds (e.g. 1970-01-01 00:00:00.000000001"
    )


@pytest.mark.parametrize("unit", ["ms", "us"])
def test_replace_with_a_date_time_whose_moment_is_beyond_the_years_1_to_9999_stops(act, unit):
    """In a column with a time zone west of UTC, 9999-12-31 23:59:59.999999 is in the year 10000 in
    UTC: Replace stopped with Python's OverflowError. It stops with a plain message now, also typed
    with an offset, and as a Find; the last moment that Tafl takes in works."""
    zoned = pl.Series([dt.datetime(2025, 1, 1)], dtype=pl.Datetime(unit)).dt.replace_time_zone("America/New_York")
    df = pl.DataFrame({"t": zoned})

    def replace(find, new):
        return act("text.replace", df, {"columns": ["t"], "match": "whole", "replacements": [{"find": find, "replace": new}]})

    with pytest.raises(ActionError) as stop:
        replace("2025-01-01 00:00", "9999-12-31 23:59:59.999")
    assert str(stop.value) == (
        "Replace with: '9999-12-31 23:59:59.999' is 10000-01-01 04:59:59.999 in UTC (column 't', time zone America/New_York), "
        "outside the years 1 to 9999 that Tafl takes in"
    )
    with pytest.raises(ActionError, match=r"^Find: '9999-12-31 20:00' is 10000-01-01 01:00:00 in UTC \(column 't'"):
        replace("9999-12-31 20:00", "2025-01-02 00:00")
    with pytest.raises(ActionError, match=r"^Column 't': '9999-12-31T23:59:59-05:00' is 10000-01-01 04:59:59 in UTC \(time zone -05:00\)"):
        replace("2025-01-01 00:00", "9999-12-31T23:59:59-05:00")
    out = replace("2025-01-01 00:00", "9999-12-31 18:59:59.999")
    assert out["t"].dt.convert_time_zone("UTC").dt.replace_time_zone(None).to_physical()[0] == 253_402_300_799_999 * (1000 if unit == "us" else 1)


@pytest.mark.parametrize("dtype", [pl.Decimal(10, 2), pl.Int64, pl.Float64])
def test_replace_with_a_number_of_more_digits_than_tafl_takes_in_stops(act, dtype):
    """1e999999999 as the new value of an exact decimal wrote a billion digits first. Every typed
    number of the step stops at the limit, in a column of any type of numbers; the message shows it
    as it was typed."""
    df = pl.DataFrame({"x": pl.Series([1], dtype=dtype)})
    for find, new, shown in (("1", "0,5e999999999", "0,5e999999999"), ("-1e-999999999", "2", "-1e-999999999")):
        with pytest.raises(ActionError) as stop:
            act("text.replace", df, {"columns": ["x"], "match": "whole", "replacements": [{"find": find, "replace": new}]})
        assert str(stop.value).startswith(f"Column 'x': '{shown}' has more digits than Tafl takes in: a typed number"), str(stop.value)


_DAYS = pl.Series([dt.date(2026, 1, 1), dt.date(2026, 7, 1), None])
_STAMPS = pl.Series([dt.datetime(2026, 1, 1, 8, 30), dt.datetime(2026, 7, 1), None], dtype=pl.Datetime("us"))


@pytest.mark.parametrize(
    ("values", "pairs", "expected"),
    [
        pytest.param(_DAYS, [("1.1.2026", "abc")], ["abc", "2026-07-01", None], id="dates"),
        pytest.param(_DAYS, [("x", "a"), ("01.07.2026", "b"), ("2026-01-01", "c")], ["c", "b", None], id="dates, three rows"),
        pytest.param(_DAYS, [("1.1.2026 08:00", "a"), ("", "-")], ["2026-01-01", "2026-07-01", "-"], id="dates, a time of day"),
        pytest.param(_STAMPS, [("1.1.2026 08:30", "abc")], ["abc", "2026-07-01 00:00:00", None], id="date-times"),
        pytest.param(_STAMPS.dt.cast_time_unit("ns"), [("1.7.2026", "abc")], ["2026-01-01 08:30:00", "abc", None], id="nanoseconds"),
        pytest.param(_STAMPS.dt.replace_time_zone("Europe/Berlin"), [("2026-01-01T07:30:00Z", "a"), ("1.7.2026", "b")], ["a", "b", None],
                     id="a time zone"),
        pytest.param(pl.Series([True, False, None]), [("TRUE", "abc"), ("0", "def")], ["abc", "def", None], id="true/false"),
        pytest.param(pl.Series([dt.time(8, 30), dt.time(9, 0, 0, 500000), None]), [("8:30", "a"), ("09:00:00.5", "b")], ["a", "b", None],
                     id="times"),
        pytest.param(pl.Series([dt.time(8, 30, 0, 123456), None]), [("08:30:00.123456789", "a")], ["08:30:00.123456", None],
                     id="times, nanoseconds"),
    ],
)
def test_a_typed_find_finds_its_cells_also_when_the_column_becomes_text(act, values, pairs, expected):
    """As for numbers, a Find that is a date, date-time, time or true/false value finds its cells by
    their values when a new value makes the column text (a column of times always), as Filter rows
    finds them. Before, it was compared with the texts of the cells: 1.1.2026 found no cell."""
    df = pl.DataFrame({"V": values})
    out = replace(act, df, ["V"], pairs, match="whole")
    assert out.columns == ["V"] and out["V"].to_list() == expected
    for find, new in pairs:
        if find.strip() and new in expected:
            kept = act("rows.filter", df.with_row_index(), {"conditions": [{"column": "V", "operator": "=", "value": find}]})
            assert kept["index"].to_list() == [row for row, value in enumerate(expected) if value == new]


def test_a_typed_find_at_a_clock_change_stops_also_when_the_column_becomes_text(act):
    """As when the column keeps its type (see
    test_replace_of_a_whole_date_time_at_a_clock_change_stops_with_a_message)."""
    df = pl.DataFrame({"V": _STAMPS.dt.replace_time_zone("Europe/Berlin")})
    with pytest.raises(ActionError, match="doesn't happen in the time zone of column 'V'"):
        replace(act, df, ["V"], [("29.3.2026 02:30", "abc")], match="whole")


@pytest.mark.parametrize("unit", ["ms", "us", "ns"])
@pytest.mark.parametrize(
    ("find", "zone"),
    [("2026-01-01T08:30:00Z", "Z"), ("2026-01-01 09:30 +01:00", "+01:00"), ("2026-01-01 08:30 +0100", "+0100"), ("2026-01-01T00:30-08:00", "-08:00")],
)
@pytest.mark.parametrize(
    "pairs",
    [[("{find}", "2.2.2026 10:00")], [("{find}", "abc")], [("x", "a"), ("{find}", "b")], [("{find}", "")]],
    ids=["kept", "made text", "after a text", "made empty"],
)
def test_a_find_with_a_time_zone_stops_in_a_column_without_one_also_when_it_becomes_text(act, unit, find, zone, pairs):
    """As when the column keeps its type, and as in Filter rows: such a Find is a moment, which the
    column holds none of. Made text, the step failed with a Python error (TypeError) before."""
    df = pl.DataFrame({"V": _STAMPS.dt.cast_time_unit(unit)})
    with pytest.raises(ActionError) as stop:
        replace(act, df, ["V"], [(f.format(find=find), new) for f, new in pairs], match="whole")
    assert str(stop.value) == (
        f"Find: '{find}' has a time zone ({zone}), but column 'V' has none: use the date and time without it, as the grid shows them"
    )


@pytest.mark.parametrize(
    ("unit", "find", "zone"),
    [
        ("ns", "2026-01-01T09:30:00.000000001+01:00", "+01:00"),
        ("ns", "2026-01-01T08:30:00.000000001Z", "Z"),
        ("us", "2026-01-01T08:30:00.0000001Z", "Z"),
    ],
)
@pytest.mark.parametrize("new", ["2.2.2026 10:00", "abc"], ids=["kept", "made text"])
def test_a_find_with_a_time_zone_and_digits_below_the_columns_unit_stops_too(act, unit, find, zone, new):
    """Made text, the first two found the cell 08:30:00.000000001 (their moment compared with the
    local times), the third no cell, without a message."""
    cells = pl.Series(["2026-01-01 08:30:00.000000001", None]).str.to_datetime(time_unit="ns").dt.cast_time_unit(unit)
    with pytest.raises(ActionError) as stop:
        replace(act, pl.DataFrame({"V": cells}), ["V"], [(find, new)], match="whole")
    assert str(stop.value).startswith(f"Find: '{find}' has a time zone ({zone}), but column 'V' has none: ")


def test_a_typed_find_beyond_the_years_stops_also_when_the_column_becomes_text(act):
    """As when the column keeps its type, and as in Filter rows: the year 0 is a date that Tafl
    doesn't take in. 10000-01-01 is no date (as in Filter rows): that Find is a text."""
    df = pl.DataFrame({"V": _DAYS})
    with pytest.raises(ActionError, match="^Column 'V': '0000-01-01' is outside the years 1 to 9999 that Tafl takes in$"):
        replace(act, df, ["V"], [("x", "abc"), ("0000-01-01", "y")], match="whole")
    out = replace(act, df, ["V"], [("x", "abc"), ("10000-01-01", "y")], match="whole")
    assert out["V"].to_list() == ["2026-01-01", "2026-07-01", None]


@pytest.mark.parametrize(
    "values",
    [
        pl.Series([5, None]),
        pl.Series([dt.date(2026, 1, 1), None]),
        pl.Series([True, None]),
        pl.Series([dt.time(8, 30), None]),
        pl.Series([dt.timedelta(hours=2), None]),
    ],
    ids=["whole numbers", "dates", "true/false", "times", "time spans"],
)
def test_a_find_of_spaces_finds_the_empty_cells_also_when_the_column_becomes_text(act, values):
    """In a column that was not text, a Find of only spaces is the empty Find, as when the column
    keeps its type. Before, it found no cell when a new value made the column text."""
    out = replace(act, pl.DataFrame({"V": values}), ["V"], [(" \t ", "abc")], match="whole")
    assert out["V"].dtype == pl.String and out["V"][0] != "abc" and out["V"][1] == "abc"


@pytest.mark.parametrize(("find", "row"), [(" ", 2), ("  ", 3), ("\t", 4), ("\u00a0", 5), ("\u001f", 6)])
def test_a_find_of_spaces_in_a_column_of_binary_values_finds_only_those_spaces(act, find, row):
    """Binary values are their text (as in Filter rows) and never keep their type here: as in a
    column of texts. A Find of spaces finds only the cell of those spaces (in a column of another
    type it is the empty Find), and U+001F finds its own cell (Python's strip would take it as a
    space). For binary values, the same as in 0.7.1."""
    cells = [None, "", " ", "  ", "\t", "\u00a0", "\u001f", "a"]
    df = pl.DataFrame({"B": pl.Series([None if c is None else c.encode() for c in cells], dtype=pl.Binary)})
    out = replace(act, df, ["B"], [(find, "x")], match="whole")
    assert out["B"].to_list() == ["x" if k == row else c for k, c in enumerate(cells)]


def test_a_find_of_spaces_in_a_column_of_texts_finds_only_those_spaces(act):
    """Also in a column of categories, whose type is text too."""
    texts = ["  ", None, "", " "]
    df = pl.DataFrame({"T": texts, "C": pl.Series(texts, dtype=pl.Categorical)})
    out = replace(act, df, ["T", "C"], [("  ", "x")], match="whole")
    assert out["T"].to_list() == ["x", None, "", " "] and out["C"].to_list() == ["x", None, "", " "]
