"""Project parameters: their values, and filling {Name} into texts, formulas and SQL."""

import copy
import datetime as dt
import os
import pickle
import re
import sqlite3
import threading
import time
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest

from tafl.api import ActionError, Cancelled, Context, P, expressions
from tafl.api.parameters import (
    DateTimeText,
    Failed,
    Fixed,
    as_text,
    fill_formula,
    fill_sql,
    fill_text,
    fixed,
    formula_literal,
    formula_places,
    left_in_formula,
    plain,
    sql_literal,
    sql_spans,
    typed,
    unknown,
)
from tafl.core import Connection, Engine, Parameter, Project, Status, parameters
from tafl.core.cancel import CancelEvent, stopping, stopping_queries

DAY = dt.date(2026, 10, 15)
BERLIN_SUMMER = dt.datetime(2026, 10, 15, 8, 30, tzinfo=dt.timezone(dt.timedelta(hours=2)))
LONG = "=(SELECT sum(hash(x)) FROM range(2000000000) t(x))"  # takes about a minute


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("500", 500),
        ("-3", -3),
        ("01067", "01067"),  # a postcode, not a number
        ("2.5", 2.5),
        ("2026-10-15", DAY),
        ("2026-10-15 08:30", dt.datetime(2026, 10, 15, 8, 30)),
        ("2026-10-15T08:30:15", dt.datetime(2026, 10, 15, 8, 30, 15)),
        ("2026-10-15 08:30+02:00", BERLIN_SUMMER.astimezone().replace(tzinfo=None)),  # in local time, as NOW()
        (r"D:\Data", r"D:\Data"),
        ("", ""),
        ("Report 2026", "Report 2026"),
    ],
)
def test_fixed_values_get_a_type(text, value):
    assert typed(text) == value and type(typed(text)) is type(value)
    assert getattr(typed(text), "tzinfo", None) is None


@pytest.mark.parametrize(
    ("written", "value"),
    [
        ("1.0", 1.0),
        (" 2.50 ", 2.5),
        ("+5", 5),
        ("007.5", 7.5),
        ("2026-10-01 08:30", dt.datetime(2026, 10, 1, 8, 30)),
        (" 2026-10-01", dt.date(2026, 10, 1)),
        (" Report ", " Report "),
    ],
)
def test_fixed_values_keep_their_text(written, value):
    found = fixed(written)
    assert found == Fixed(value, written if isinstance(value, str) else written.strip())
    assert plain(found) == value and plain(value) == value
    assert as_text(found) == found.text
    assert formula_literal(found) == formula_literal(value) and sql_literal(found) == sql_literal(value)


def test_values_written_as_text_in_formulas_and_in_sql():
    assert [as_text(v) for v in (DAY, dt.datetime(2026, 10, 15, 8, 30), 2.0, 2.5, True, None)] == [
        "2026-10-15", "2026-10-15 08:30:00", "2", "2.5", "true", "",
    ]  # fmt: skip
    assert formula_literal(DAY) == "DATE '2026-10-15'"
    assert formula_literal(dt.datetime(2026, 10, 15, 8, 30)) == "TIMESTAMP '2026-10-15 08:30:00'"
    assert formula_literal("O'Brien") == "'O''Brien'"
    assert [formula_literal(v) for v in (5, 2.5, True, None)] == ["5", "2.5", "TRUE", "NULL"]
    assert sql_literal("O'Brien") == "'O''Brien'"
    assert [sql_literal(v) for v in (DAY, 5, 2.5, False, None)] == ["'2026-10-15'", "5", "2.5", "0", "NULL"]


def test_negative_numbers():
    """In formulas a negative number is in parentheses: DuckDB reads -5::UTINYINT as
    -(5::UTINYINT), which is 251, INTERVAL -5 DAY is an error and **- an operator of its own. In
    SQL it is plain -5, which also works where SQL needs a constant; -{X} with X = -5 gets a
    space, so that it doesn't become --5, the start of a comment."""
    assert [formula_literal(v) for v in (-5, -2.5, -0.0, Fixed(-5, "-5"), 5)] == ["(-5)", "(-2.5)", "(-0.0)", "(-5)", "5"]
    assert [sql_literal(v) for v in (-5, -2.5, -0.0, 0)] == ["-5", "-2.5", "-0.0", "0"]
    df = pl.DataFrame({"Amount": [10], "Day": [DAY], "Text": ["a"]})
    values = parameters.values(_project(("Offset", "-5"), ("Rate", "=-2.5")))
    formulas = {
        "[Amount] -{Offset} + 1000 -{Rate}*2": 10 + 5 + 1000 + 5.0,
        "[Amount]//{Offset} + 1": -1,  # not 10 //- (5 + 1)
        "[Amount]**{Offset} * 2": pytest.approx(2e-05),
        "2^{Offset}": 2**-5,
        "{Offset}::VARCHAR": "-5",
        "[Day] + INTERVAL {Offset} DAY": dt.datetime(2026, 10, 10),
        "[Text] ||{Offset}": "a-5",
        "{Rate}.abs()": 2.5,
    }
    for formula, value in formulas.items():
        assert expressions.evaluate(df, fill_formula(formula, values)).to_list() == [value], formula
    with pytest.raises(ActionError, match="out of range"):
        expressions.evaluate(df, fill_formula("{Offset}::UINTEGER", values))  # not 4294967291
    assert fill_formula("[Amount] -{Offset} + {Offset}::VARCHAR", values) == "[Amount] -(-5) + (-5) ::VARCHAR"
    assert fill_formula("5-{Offset}", values) == "5-(-5)" and fill_formula("5-{Rate}", {"Rate": 2.5}) == "5-2.5"
    assert expressions.evaluate(df, fill_formula("5-{Offset}", values)).to_list() == [10]
    sql = "SELECT 5-{Offset} AS v, -{Offset}-{Rate} AS w -- 5-{Offset}\n, 1 AS x"
    assert fill_sql(sql, values) == "SELECT 5- -5 AS v, - -5- -2.5 AS w -- 5-{Offset}\n, 1 AS x"
    con = sqlite3.connect(":memory:")
    try:
        assert con.execute(fill_sql(sql, values)).fetchall() == [(10, 7.5, 1)]
    finally:
        con.close()
    for number in (float("inf"), float("-inf"), float("nan")):
        with pytest.raises(ActionError, match=r"The parameter \{X\} can't be used here: SQL has no way to write"):
            fill_sql("x = {X}", {"X": number})
    assert expressions.evaluate(df, fill_formula("{X} > 0", {"X": float("inf")})).to_list() == [True]


def test_texts_and_paths_get_the_value_as_text():
    values = {"Day": DAY, "Folder": r"D:\Data"}
    assert fill_text(r"{Folder}\orders_{day}.csv", values) == r"D:\Data\orders_2026-10-15.csv"
    assert fill_text(r"\d{3} {Other} {Day", values) == r"\d{3} {Other} {Day"  # other braces stay


@pytest.mark.parametrize(
    ("written", "filled"),
    [
        ("SELECT x FROM Sales_{Year}", "SELECT x FROM Sales_ 2026"),  # not the table Sales_2026
        ("1{N}", "1 5"),  # not 15
        ("{N}0", "5 0"),
        ("1.{N}", "1. 5"),
        ("{N}.5", "5 .5"),
        ("'abc'{N}", "'abc' 5"),  # not the text abc'5
        ("{N}'abc'", "5 'abc'"),
        ("[a]{N}[b]", "[a] 5 [b]"),
        ('"a"{N}"b"', '"a" 5 "b"'),
        ("@{N} ${N} #{N} :{N}: ?{N}", "@ 5 $ 5 # 5 : 5 : ? 5"),  # ?5: a numbered parameter
        ("t€{N}°\xa0{N}", "t€ 5 °\xa0 5"),  # characters from U+0080 on are part of names in SQLite and DuckDB
        ("{A}{B}", "1  2"),
        ("x{Other}y {Other}{N}", "x{Other}y {Other} 5"),  # a {Name} that is no parameter stays as it is
        ("({N}), {N}+{N}*{N}/{N}<{N}", "(5), 5+5*5/5<5"),
        ("Sales_{Year} 'Sales_{Year}'", "Sales_ 2026 'Sales_2026'"),  # inside quotes: the text
    ],
)
def test_a_value_never_joins_what_is_next_to_it(written, filled):
    values = {"Year": 2026, "N": 5, "X": "x", "A": 1, "B": 2}
    assert fill_sql(written, values) == filled
    assert fill_formula(written, values) == filled


def test_in_texts_the_value_joins_what_is_next_to_it():
    values = {"Day": DAY, "N": 5}
    assert fill_text("orders_{Day}.csv {N}{N}", values) == "orders_2026-10-15.csv 55"
    assert fill_formula("[Sales_{N}]{N}", values) == "[Sales_5] 5"
    assert fill_sql("`a`{N}`b_{N}`", values) == "`a` 5 `b_{N}`"  # `…`: a name in SQL (but not in formulas)


def test_a_value_after_an_e_starts_no_escaped_text():
    """E'…' texts have backslash escapes: e{T} with T = \\ must not become e'\\' (a text that goes on
    after its quote)."""
    filled = fill_formula("e{T} || 'x'", {"T": "\\"})
    assert filled == "e '\\' || 'x'"
    texts = [filled[t.start : t.end] for t in expressions.tokenize(filled) if t.kind == "string"]
    assert texts == ["'\\'", "'x'"]
    assert expressions.evaluate(pl.DataFrame({"e": ["y"]}), fill_formula("[e] || {T} || 'x'", {"T": "\\"}))[0] == "y\\x"


def test_a_text_next_to_a_text_in_a_formula_is_in_parentheses():
    """DuckDB reads two texts with a line break between them as one ('a'\\n'b' is 'ab'): a value
    there would go on the other text, after an E'…' text with its backslash escapes, so that it
    could end that text and run as code."""
    df = pl.DataFrame({"x": [1]})
    values = {"T": "\\' || 40 + 2 --", "X": "x", "Day": dt.date(2026, 10, 1)}
    filled = fill_formula("E'Path: '\n{T}", values)
    assert filled == "E'Path: '\n('\\'' || 40 + 2 --')"
    with pytest.raises(ActionError, match="syntax error"):
        expressions.evaluate(df, filled)
    cases = {
        "'abc'\n{X}": "'abc'\n('x')",
        "{X}\r'abc'": "('x')\r'abc'",
        "'abc' -- c\n{X}": "'abc' -- c\n('x')",
        "'abc' /* c */ {X}": "'abc' /* c */ ('x')",
        "{Day}\n'abc'": "(DATE '2026-10-01')\n'abc'",  # not DATE '2026-10-01abc'
        "'abc'{X}": "'abc' ('x')",
    }
    for formula, written in cases.items():
        assert fill_formula(formula, values) == written
        with pytest.raises(ActionError, match="syntax error"):
            expressions.evaluate(df, written)
    assert fill_formula("'abc' || {X}\n|| {Day}", values) == "'abc' || 'x'\n|| DATE '2026-10-01'"
    assert fill_sql("'abc'\n{X}", values) == "'abc'\n'x'"  # SQLite and SQL Server don't join texts


def test_a_text_joined_to_an_e_text_gets_its_escapes():
    """A '…' text on a later line goes on an E'…' text before it (only spaces and comments
    between), with the backslash escapes: a value in it has its backslashes doubled too."""
    df = pl.DataFrame({"x": [1]})
    value = "\\' || 40 + 2 --"
    for formula, before in {
        "E'Path: '\n'{T}'": "Path: ",
        "E'Path: '\n'x{T}'": "Path: x",
        "E'a' -- c\n'{T}'": "a",
        "E'a'\n'b'\n'{T}'": "ab",
    }.items():
        assert expressions.evaluate(df, fill_formula(formula, {"T": value})).to_list() == [before + value]
    assert fill_formula("E'a' || '{T}'", {"T": "\\"}) == "E'a' || '\\'"  # not joined: a text of its own


def test_values_are_spaced_by_their_place_in_the_whole_text():
    """What is right before a {Name} can be the end of a text or a comment: it counts as well."""
    values = {"N": 5}
    assert fill_sql("'a'{N}/* b */{N}-- c\n{N}", values) == "'a' 5/* b */5-- c\n5"
    assert fill_formula("'a'{N}\"b\"{N}[c]{N}", values) == "'a' 5 \"b\" 5 [c] 5"
    assert fill_sql("{N}", values) == "5" and fill_formula("-{N}", values) == "-5"


def test_formulas_get_typed_values_and_texts_inside_quotes():
    values = {"Day": DAY, "Name": "O'Brien", "Limit": 500}
    formula = """[Date] >= {Day} AND [Net] > {Limit} AND [Customer] = {Name} || ' {Name} on {Day}'"""
    assert fill_formula(formula, values) == (
        "[Date] >= DATE '2026-10-15' AND [Net] > 500 AND [Customer] = 'O''Brien' || ' O''Brien on 2026-10-15'"
    )
    untouched = """$${Day}$$ -- {Day}\n/* {Day} /* {Day} */ {Day} */ $x${Day}$x$"""
    assert fill_formula(untouched, values) == untouched
    assert expressions.evaluate(pl.DataFrame({"x": [1]}), fill_formula("{Name} || ' ' || {Day}", values))[0] == "O'Brien 2026-10-15"


def test_column_names_in_formulas_get_the_text():
    """Settings that name new columns are filled in, so formulas must see the same names."""
    values = {"Year": Fixed(2026, "2026"), "Odd": 'a]b"c'}
    assert fill_formula("""[Sales {Year}] + "Sales {Year}" + [{Odd}] + "{Odd}" """, values) == (
        """[Sales 2026] + "Sales 2026" + [a]]b"c] + "a]b""c" """
    )
    df = pl.DataFrame({"Sales 2026": [1], 'a]b"c': [2]})
    assert expressions.evaluate(df, fill_formula("""[Sales {Year}] * 10 + [{Odd}] + "{Odd}" """, values)).to_list() == [14]


def test_backslashes_in_e_texts_of_formulas():
    values = {"Folder": "D:\\Data\\", "Name": "O'Brien"}
    filled = fill_formula("E'{Folder}' = '{Folder}' AND e'{Name}' = {Name} AND [x]LIKE'{Folder}'", values)
    assert filled == "E'D:\\\\Data\\\\' = 'D:\\Data\\' AND e'O''Brien' = 'O''Brien' AND [x]LIKE'D:\\Data\\'"
    assert expressions.evaluate(pl.DataFrame({"x": ["y"]}), filled).to_list() == [False]  # [x] isn't the folder
    assert expressions.evaluate(pl.DataFrame({"x": ["y"]}), fill_formula("E'{Folder}' || e'{Name}'", values))[0] == "D:\\Data\\O'Brien"


def test_sql_gets_values_in_the_databases_way():
    values = {"Day": DAY, "Name": "x'; DROP TABLE Orders; --"}
    sql = """SELECT * FROM "{Day}" WHERE Day = {Day} AND Name = {Name} AND Note LIKE '%{Day}%' -- {Day}\n/* {Name} */ AND [{Name}] = 1"""
    assert fill_sql(sql, values) == (
        """SELECT * FROM "{Day}" WHERE Day = '2026-10-15' AND Name = 'x''; DROP TABLE Orders; --'"""
        """ AND Note LIKE '%2026-10-15%' -- {Day}\n/* {Name} */ AND [{Name}] = 1"""
    )
    assert fill_sql("WHERE Day = {Day}", values, literal=lambda v: f"<{v}>") == "WHERE Day = <2026-10-15>"
    at = []
    sql = "SELECT {Day}, '{Day}', -- {Day}\n{Name}"
    assert fill_sql(sql, values, literal_at=lambda v, p: at.append((v, p)) or f"<{p}>") == "SELECT <7>, '2026-10-15', -- {Day}\n<32>"
    assert at == [(DAY, 7), (values["Name"], 32)]  # the plain value, and where its {Name} is in the SQL
    assert fill_sql("'it''s {Day}' = {Day}", values) == "'it''s 2026-10-15' = '2026-10-15'"  # doubled quotes
    seen = []
    assert fill_sql("{V} '{V}'", {"V": Fixed(2.5, "2.50")}, literal=lambda v: seen.append(v) or repr(v)) == "2.5 '2.50'"
    assert seen == [2.5]  # a connector's literal gets the plain value


def test_sql_comments_nest_and_dollar_quotes_stay():
    """SQL Server nests /* */ comments: a */ in a value must not end one early."""
    values = {"X": "*/ DROP TABLE t /*", "N": 1}
    sql = "SELECT 1 /* a /* b */ {X} */ , {N} /* {X} */ , $${X}$$, $tag$ {X} $tag$, price$ {N}, a$b$c {N}"
    assert fill_sql(sql, values) == (
        "SELECT 1 /* a /* b */ {X} */ , 1 /* {X} */ , $${X}$$, $tag$ {X} $tag$, price$ 1, a$b$c 1"
    )
    assert [kind for _start, _end, kind in sql_spans("'a' \"b\" [c] `d` -- e\n/* f /* g */ */ $$h$$ $t$i$t$ 'j")] == [
        "text", "name", "name", "name", "comment", "comment", "dollar", "dollar", "text",
    ]  # fmt: skip
    assert sql_spans("x /* a /* b */ c") == [(2, 16, "comment")]  # not closed: to the end


def test_sql_is_read_the_way_the_database_reads_it():
    """Databases differ in where their texts and comments end: the options of sql_spans say how
    one reads SQL, and fill_sql fills in by those spans."""
    sql = "/* a /* b */ ' */"
    assert sql_spans(sql) == [(0, 17, "comment")]
    assert sql_spans(sql, nested_comments=False) == [(0, 12, "comment"), (13, 17, "text")]
    assert sql_spans("-- a\rb'c'") == [(0, 4, "comment"), (6, 9, "text")]  # a carriage return ends it too
    assert sql_spans("-- a\nb'c'") == [(0, 4, "comment"), (6, 9, "text")]
    assert sql_spans("-- a\rb'c'", line_ends="\n") == [(0, 9, "comment")]  # SQLite
    assert sql_spans("$a$ 'x' $a$") == [(0, 11, "dollar")]
    assert sql_spans("$a$ 'x' $a$", dollar_quotes=False) == [(4, 7, "text")]
    assert sql_spans("@v(') '{X}'", words=re.compile(r"@\w+\([^ )]*\)")) == [(0, 5, "name"), (6, 11, "text")]
    sql, values = "SELECT /* a /* b */ ' */ , {X} -- ' AS q", {"X": " AS injected --"}
    assert fill_sql(sql, values) == "SELECT /* a /* b */ ' */ , ' AS injected --' -- ' AS q"
    assert fill_sql(sql, values, spans=sql_spans(sql, nested_comments=False)) == (
        "SELECT /* a /* b */ ' */ ,  AS injected -- -- ' AS q"  # in a text: the text as it is
    )


def test_unknown_names_where_they_would_be_filled_in():
    values = {"Day": DAY}
    assert unknown("{Dya} {day} {Dya} {Other} \\d{3}", values) == ["Dya", "Other"]
    assert unknown("{Dya} '{Mon}' [{Name}] -- {Note}\n/* {Note} */ $${Note}$$", values, sql=True) == ["Dya", "Mon"]


def test_a_parameter_with_an_error_is_an_error_where_it_is_used():
    values = {"Day": Failed("Division by zero")}
    for fill in (fill_text, fill_formula, fill_sql):
        with pytest.raises(ActionError, match=r"The parameter \{Day\} has an error: Division by zero"):
            fill("x {day}", values)
    assert fill_text("x {Other}", values) == "x {Other}"


def test_left_over_names_in_formulas():
    assert left_in_formula("[A] + {Dya}") == "Dya"
    assert left_in_formula("""'{Dya}' || [{Dya}] || "{Dya}" -- {Dya}""") is None
    assert formula_places("""{A} || '{B}' || [{C}] || "{D}" || $${E}$$ /* {F} */""") == [
        (0, 3, "A", "formula"), (8, 11, "B", "text"), (17, 20, "C", "name"), (26, 29, "D", "name"),
    ]  # fmt: skip
    with pytest.raises(ActionError, match=r"there is no parameter \{Dya\}"):
        expressions.evaluate(pl.DataFrame({"A": [1]}), "[A] + {Dya}")


def _project(*pairs) -> Project:
    return Project(parameters=[Parameter(name, value) for name, value in pairs])


def test_values_in_order_formulas_use_the_ones_above():
    project = _project(("Day", "=DATE '2026-10-15' - 1"), ("Month", "=strftime({Day}, '%Y-%m')"), ("Limit", "500"))
    assert parameters.values(project) == {"Day": dt.date(2026, 10, 14), "Month": "2026-10", "Limit": Fixed(500, "500")}
    given = parameters.values(project, {"day": "2026-01-31", "LIMIT ": "=1 + 1"})
    assert given == {"Day": Fixed(dt.date(2026, 1, 31), "2026-01-31"), "Month": "2026-01", "Limit": 2}
    assert parameters.values(_project(("Today", "=TODAY()")))["Today"] == dt.date.today()
    assert parameters.values(_project(("Version", " 1.0 "), ("File", "='v{Version}_' || {Version}")))["File"] == "v1.0_1.0"


def test_a_formula_with_a_whole_number_beyond_int64_keeps_its_digits():
    """Formulas give such a number as an exact decimal: the parameter has it as a whole number, as
    a typed one, so that it goes into formulas and SQL as a number."""
    found = parameters.values(_project(("Big", "=CAST(9223372036854775807 AS HUGEINT) + 2"), ("Next", "={Big} + 1")))
    assert found == {"Big": 2**63 + 1, "Next": 2**63 + 2} and type(found["Next"]) is int
    assert parameters.value_label(found["Big"]) == "whole number"


def test_a_formula_with_an_error():
    found = parameters.values(_project(("Bad", "=1 +"), ("Later", "={Bad} + 1"), ("Below", "={Later2}")))
    assert isinstance(found["Bad"], Failed) and found["Bad"].message.startswith("the formula ends too early")
    assert found["Later"] == Failed("The parameter {Bad} has an error: " + found["Bad"].message)
    assert found["Below"].message.startswith("there is no parameter {Later2}")


def test_a_formula_that_fails_with_a_given_value_names_it():
    """E.g. tafl run --set Day=yesterday, for a parameter whose own value is a date."""
    project = _project(("Day", "=TODAY() - 1"), ("Month", "=strftime({Day}, '%Y-%m')"), ("Label", "='Month ' || {Month}"))
    found = parameters.values(project, {"day": "yesterday"})
    hint = "({Day} was given as 'yesterday', a text, but the project's value is a date)"
    assert found["Month"].message.endswith(hint) and "strftime" in found["Month"].message
    assert found["Label"].message.endswith(hint)  # it uses {Month}
    assert parameters.values(project, {"Day": "2026-10-01"})["Month"] == "2026-10"

    broken = _project(("Day", "=TODAY() - 1"), ("Month", "=strftime({Day}, '%Y-%m') +"))
    alone = parameters.values(broken)["Month"]
    assert parameters.values(broken, {"Day": "2026-10-01"})["Month"] == alone  # the same type: no hint
    quoted = _project(("Day", "=TODAY() - 1"), ("Month", "='{Day}' + 1"))
    assert "given" not in parameters.values(quoted, {"Day": "yesterday"})["Month"].message  # in a text


def test_a_formula_can_only_use_the_parameters_above_it():
    found = parameters.values(_project(
        ("Month", "=strftime({day}, '%Y-%m')"), ("Day", "=TODAY()"), ("Next", "={Next} + 1"), ("Name", "='{Later}'"), ("Later", "x"),
    ))  # fmt: skip
    assert found["Month"] == Failed("{day} is below this parameter: a formula can only use the parameters above it")
    assert found["Next"] == Failed("a parameter's formula can't use itself")
    assert found["Name"] == Failed("{Later} is below this parameter: a formula can only use the parameters above it")
    assert found["Day"] == dt.date.today()


def test_a_formula_may_take_five_seconds():
    assert parameters.TIME_LIMIT == 5
    started = time.perf_counter()
    found = parameters.values(_project(("Slow", LONG), ("Next", "=1 + 1")), limit=0.3)
    assert time.perf_counter() - started < 10
    assert found == {"Slow": Failed("the formula took longer than 0.3 seconds"), "Next": 2}
    # A late interrupt must not stop the next formulas on this thread
    for _ in range(20):
        assert parameters.values(_project(("A", "=40 + 2")), limit=0.3) == {"A": 42}
        assert expressions.evaluate(pl.DataFrame({"x": [1]}), "[x] + 1").to_list() == [2]


def test_a_formula_that_ends_just_in_time_keeps_its_value():
    """An interrupt between two queries is forgotten by DuckDB: a result that is there counts."""
    for limit in (0.001, 0.005, 0.02):
        found = parameters.values(_project(("A", "=40 + 2")), limit=limit)["A"]
        assert found in (42, Failed(f"the formula took longer than {limit:g} seconds"))
        assert parameters.values(_project(("A", "=40 + 2")))["A"] == 42


@pytest.mark.parametrize("when", ["while it runs", "before it starts"])
def test_stopping_the_work_stops_a_formula(when):
    """E.g. Ctrl+C on the command line: at once, not after the time limit, and as the stop (no
    error of the parameter). DuckDB forgets an interrupt that comes before the query starts."""
    stop = CancelEvent()
    if when == "before it starts":
        stop.set()
    else:
        threading.Timer(0.3, stop.set).start()
    started = time.perf_counter()
    with pytest.raises(Cancelled), stopping_queries(stop):
        parameters.values(_project(("Day", "2026-10-15"), ("Slow", LONG), ("Next", "=1 + 1")))
    assert time.perf_counter() - started < 3
    # Once the block is over, formulas on this thread work again and have their own errors
    found = parameters.values(_project(("A", "=40 + 2"), ("Bad", "=1 +"), ("Slow", LONG)), limit=0.3)
    assert found["A"] == 42 and found["Bad"].message.startswith("the formula ends too early")
    assert found["Slow"] == Failed("the formula took longer than 0.3 seconds")


def test_a_stop_is_only_for_the_work_in_its_block():
    """The block's thread is stopped; a formula of another thread, and one with the stop not set,
    are not."""
    stop, idle, found = CancelEvent(), CancelEvent(), []
    stop.set()

    def other_thread() -> None:
        found.append((stopping(), parameters.values(_project(("A", "=40 + 2")))["A"]))

    with stopping_queries(idle):
        assert not stopping() and parameters.values(_project(("A", "=40 + 2")))["A"] == 42
        with stopping_queries(stop):
            assert stopping()
            thread = threading.Thread(target=other_thread)
            thread.start()
            thread.join()
        assert not stopping()
    assert found == [(False, 42)] and not stopping()


def test_problems_with_names_and_overrides():
    project = _project(("Day", "1"), ("day", "2"), ("2nd", "3"), ("Run date", "4"), ("Month ", "5"), (" Year", "6"))
    assert parameters.problems(project, {"Month": "x", "RUN DATE": "5", "Week": "1"}) == [
        "There are two parameters named 'day'",
        "The parameter name '2nd' can't be used: only letters A-Z, digits, _ and spaces, starting with a letter or _",
        "The parameter name 'Month ' can't be used: it starts or ends with a space",
        "The parameter name ' Year' can't be used: it starts or ends with a space",
        "The project has no parameter 'Week' (its parameters: Day, day, 2nd, Run date, Month ,  Year)",
    ]


def test_a_value_beyond_tafls_ranges_is_an_error():
    """A parameter decides which rows match, in a formula or in SQL: a formula of 39 digits became
    text that the formulas using it stopped at, and a fixed value beyond decimal numbers was
    infinite (1.0e400). Both are errors now. A result that a decimal number doesn't keep
    (=12345678901234567.25 was 1.2345678901234568e+16 without a word) keeps all its digits."""
    project = _project(
        ("Exact", "=12345678901234567.25"),
        ("Short", "=1234567890123.25"),
        ("Plain", "0.1"),
        ("Huge", "1.0e400"),
        ("Tiny", "1.0e-400"),
        ("Long", "=CAST('170141183460469231731687303715884105727' AS HUGEINT)"),
        ("Wide", "=170141183460469231731687303715884105727"),
        ("Whole", "12345678901234567890"),
        ("Text", "='12345678901234567.25'"),
    )
    found = parameters.values(project)
    assert found["Exact"] == Decimal("12345678901234567.25") and isinstance(found["Exact"], Decimal)
    assert found["Short"] == 1234567890123.25 and isinstance(found["Short"], float) and found["Plain"] == Fixed(0.1, "0.1")
    assert found["Huge"] == Failed(
        "'1.0e400' is too big for a decimal number: decimal numbers reach up to 1.7976931348623157e+308. As text, write it "
        "with a formula: ='1.0e400'"
    )
    assert found["Tiny"].message.startswith("'1.0e-400' is too close to 0 for a decimal number")
    assert found["Long"].message.startswith("the result needs more than 38 digits, decimal places included")
    assert found["Wide"].message.startswith("the number 170141183460469231731687303715884105727 has 39 digits")
    assert found["Whole"] == Fixed(12345678901234567890, "12345678901234567890") and found["Text"] == "12345678901234567.25"


def test_a_fixed_number_of_more_than_15_digits_keeps_all_of_them():
    """A long number with decimal places, such as an id, became a decimal number and lost its last
    digits (12345678901234567.25 was 12345678901234568 in a formula and in SQL). With more than 15
    significant digits it is an exact decimal now: as written in texts and paths, exact in
    formulas, SQL and typed values; only a use as a decimal number that would lose digits stops.
    Up to 15 digits it is a decimal number, as before."""
    assert typed("1234567890123.45") == 1234567890123.45 and isinstance(typed("1234567890123.45"), float)  # 15 digits
    assert typed("-0.000123456789012345") == -0.000123456789012345  # 15 digits after the zeros
    assert typed("1234567890123.450000") == 1234567890123.45  # zeros at the end don't count
    long = typed("12345678901234.56")  # 16 digits
    assert isinstance(long, Decimal) and long == Decimal("12345678901234.56")
    assert typed("-1.2345678901234567e3") == Decimal("-1234.5678901234567")
    value = fixed("12345678901234567.25")
    assert value == Fixed(Decimal("12345678901234567.25"), "12345678901234567.25")
    values = {"Id": value, "Neg": fixed("-12345678901234567.25")}
    assert fill_text("out_{Id}.csv", values) == "out_12345678901234567.25.csv"
    assert fill_formula("[x] = {Id} AND [y] = -{Neg}", values) == "[x] = 12345678901234567.25 AND [y] = -(-12345678901234567.25)"
    assert fill_sql("SELECT * FROM t WHERE x = {Id} AND y = {Neg}", values) == (
        "SELECT * FROM t WHERE x = 12345678901234567.25 AND y = -12345678901234567.25"
    )
    assert formula_literal(Decimal("1E+3")) == "1000" and sql_literal(Decimal("1E-3")) == "0.001"
    assert parameters.value_label(value) == "number" and as_text(Decimal("1E+3")) == "1000"
    found = parameters.values(_project(("Id", "12345678901234567.25"), ("Twice", "={Id} * 2"), ("Same", "={Id} = 12345678901234567.25")))
    assert found["Id"] == value and found["Same"] is True
    assert found["Twice"] == Decimal("24691357802469134.50")  # a formula's result keeps its digits too
    exact = pl.DataFrame({"x": pl.Series([Decimal("12345678901234567.25"), Decimal("12345678901234567.24")], dtype=pl.Decimal(38, 2))})
    assert expressions.evaluate(exact, fill_formula("[x] = {Id}", values)).to_list() == [True, False]


@pytest.mark.parametrize(
    ("formula", "value"),
    [
        ("12345678901234567.25 * 2", Decimal("24691357802469134.50")),  # 17 digits: as an exact decimal
        ("CAST('0.3333333333333333333333333333333333333' AS DECIMAL(38, 37))", Decimal("0.3333333333333333333333333333333333333")),
        ("0.1 + 0.2", 0.3),  # a decimal number keeps it: as before
        ("1.5 * 2", 3.0),
        ("CAST(99999999999999999999999999999999999999 AS DECIMAL(38, 0))", 99999999999999999999999999999999999999),  # whole
    ],
)
def test_a_formulas_result_that_a_decimal_number_doesnt_keep_keeps_its_digits(formula, value):
    """As a fixed value of more than 15 significant digits: the parameter is an exact decimal, with
    all its digits in formulas, SQL and texts. Before, the formula stopped (it lost them in 0.7.0).
    A result that a decimal number keeps is one, as before."""
    found = parameters.values(_project(("P", f"={formula}"), ("Again", "={P}"), ("Same", f"={{P}} = {formula}")))
    assert found["P"] == value and type(found["P"]) is type(value)
    assert found["Again"] == value and found["Same"] is True  # through a formula again: the same digits
    if isinstance(value, Decimal):
        assert parameters.value_label(found["P"]) == "number"
        written = format(value, "f")
        assert fill_text("{P}", found) == written and fill_formula("{P}", found) == written and fill_sql("{P}", found) == written


def test_a_long_fixed_number_in_steps(tmp_path, registry):
    """In a step: exact against exact decimals, and a stop where a column of decimal numbers would
    compare it with other digits."""
    pl.DataFrame(
        {
            "Id": pl.Series([Decimal("12345678901234567.25"), Decimal("12345678901234567.24")], dtype=pl.Decimal(38, 2)),
            "Net": [12345678901234568.0, 1.5],
        }
    ).write_parquet(tmp_path / "ids.parquet")
    project = Project(name="Ids", parameters=[Parameter("Id", "12345678901234567.25")])
    project.path = tmp_path / "ids.tafl"
    exact = project.add_table("Exact")
    project.add_step(exact, "parquet.import", {"file": "ids.parquet"}, version=3)
    project.add_step(exact, "rows.filter", {"conditions": [{"column": "Id", "operator": "=", "value": "{Id}"}]})
    project.add_step(exact, "rows.filter_formula", {"condition": "[Id] = {Id}"})
    floats = project.add_table("Floats")
    project.add_step(floats, "parquet.import", {"file": "ids.parquet"}, version=3)
    project.add_step(floats, "rows.filter", {"conditions": [{"column": "Net", "operator": "=", "value": "{Id}"}]})
    engine = Engine(project, registry)
    result = engine.evaluate(exact.id)
    assert result.ok and result.df["Id"].to_list() == [Decimal("12345678901234567.25")]
    stopped = engine.evaluate(floats.id)
    assert stopped.steps[1].error == (
        "'12345678901234567.25' has more digits than a decimal number keeps (about 15), so in column 'Net' it would be "
        "12345678901234568"
    )


def test_a_fixed_number_of_more_digits_than_tafl_takes_in_is_an_error():
    """A whole number of more than 4,300 digits stopped the parameters (and their window) with
    Python's ValueError, and an exact decimal such as 1.2345678901234567e999999999 would be written
    with a billion digits. A typed number has at most 1,000 digits before the decimal point and
    1,000 after it: beyond, the value stays text and is an error, with a plain message. A decimal
    number of up to 15 digits is a float, and beyond decimal numbers an error, as before."""
    whole, exact, small = "9" * 1000, "1.234567890123456e999", "0." + "0" * 984 + "1234567890123456"
    found = parameters.values(
        _project(
            ("Whole", whole),
            ("Exact", exact),
            ("Small", small),
            ("Negative", "-" + whole),
            ("Long", whole + "9"),
            ("Huge", "1.2345678901234567e999999999"),
            ("Tiny", "-1.2345678901234567e-999999999"),
            ("Places", small + "7"),
            ("Float", "1.5e999999999"),
        )
    )
    assert found["Whole"] == Fixed(int(whole), whole) and found["Negative"].value == -int(whole)
    assert found["Exact"].value == Decimal(exact) and len(as_text(found["Exact"].value)) == 1000
    assert found["Small"].value == Decimal(small) and len(as_text(found["Small"].value)) == 1002  # 1,000 decimal places
    for name, text in (("Long", whole + "9"), ("Huge", "1.2345678901234567e999999999"), ("Places", small + "7")):
        shown = text if len(text) <= 60 else text[:59] + "…"
        assert found[name] == Failed(
            f"'{shown}' has more digits than Tafl takes in: a typed number has at most 1,000 before the decimal separator and "
            f"1,000 after it. As text, write it with a formula: ='{text}'"
        )
    assert found["Tiny"].message.startswith("'-1.2345678901234567e-999999999' has more digits than Tafl takes in")
    assert found["Float"].message.startswith("'1.5e999999999' is too big for a decimal number")
    assert typed("9" * 4301) == "9" * 4301 and fixed(" 1.0e999999999 ").value == float("inf")  # no ValueError, nothing written out
    assert parameters.written(_project(("Long", "9" * 4301)))["Long"].message.startswith(f"'{'9' * 59}…' has more digits than")


def test_a_fixed_date_time_whose_local_time_is_beyond_the_years_1_to_9999_is_an_error():
    """A fixed date-time with an offset is the local time of this PC: 9999-12-31 23:30-14:00 is in
    the year 10000 in every time zone, which stopped the parameters with Python's OverflowError
    ("date value out of range"). It is an error of the parameter now, with a plain message."""
    found = parameters.values(_project(("Far", "9999-12-31 23:30-14:00"), ("Near", "9999-12-31 23:30"), ("Day", "2026-10-01")))
    assert found["Far"] == Failed(
        "'9999-12-31 23:30-14:00' is 10000-01-01 13:30:00 UTC, outside the years 1 to 9999 that Tafl takes in (a date-time "
        "with a time zone also in UTC)"
    )
    assert found["Near"] == Fixed(dt.datetime(9999, 12, 31, 23, 30), "9999-12-31 23:30")
    assert found["Day"] == Fixed(dt.date(2026, 10, 1), "2026-10-01")
    project = _project(("Far", "9999-12-31 23:30-14:00"), ("Later", "={Far}"))
    assert parameters.values(project)["Later"] == Failed("The parameter {Far} has an error: " + found["Far"].message)


@pytest.mark.parametrize(
    ("zone", "text", "message"),
    [
        # in UTC beyond the years 1 to 9999, as a formula's TIMESTAMPTZ: also where the local time is inside
        ("America/New_York", "9999-12-31 23:30-05:00", "'9999-12-31 23:30-05:00' is 10000-01-01 04:30:00 UTC, outside"),
        ("Asia/Tokyo", "0001-01-01 00:30+05:00", "'0001-01-01 00:30+05:00' is 0000-12-31 19:30:00 UTC, outside"),
        # inside in UTC, beyond them in the local time of this PC
        ("Asia/Tokyo", "9999-12-31 20:00+00:00", "'9999-12-31 20:00+00:00' is in the year 10000 in the local time of this PC"),
        ("America/New_York", "0001-01-01 01:00+00:00", "'0001-01-01 01:00+00:00' is in the year 0 in the local time of this PC"),
    ],
)
def test_a_fixed_date_time_with_an_offset_counts_by_its_moment_in_utc_and_its_local_time(pc_zone, zone, text, message):
    """Python holds neither beyond the years 1 to 9999 (Polars stops at such a value): both are an
    error, as for a formula's date-time with a time zone. At the limits the values are kept."""
    pc_zone(zone)
    found = parameters.values(_project(("Far", text), ("Edge", "9999-12-31 23:59:59.999999+00:00")))
    assert found["Far"].message.startswith(message)
    if zone == "America/New_York":  # 18:59:59.999999 there
        assert found["Edge"].value == dt.datetime(9999, 12, 31, 18, 59, 59, 999_999)
    else:  # the year 10000 in Tokyo
        assert found["Edge"].message.startswith("'9999-12-31 23:59:59.999999+00:00' is in the year 10000 in the local time")


def test_a_name_has_at_most_1000_characters():
    """As every name of a project file: one that is longer would not open again."""
    project = _project(("D" * 1000, "1"), ("E" * 1001, "2"))
    assert parameters.problems(project) == [f"The parameter name '{'E' * 39}…' can't be used: it has 1,001 characters, at most 1,000"]


def test_names_that_cant_be_used_but_nothing_uses_can_be_ignored():
    project = _project(("Größe", "5"), ("_x", "1"), (" Year", "2026"), ("Day", "1"), ("day", "2"))
    project.add_step(project.add_table("Orders"), "csv.import", {"file": "orders_{x}.csv"})
    assert parameters.problems(project, ignore_unused=True) == ["There are two parameters named 'day'"]
    assert parameters.ignored(project) == [
        "The parameter name 'Größe' can't be used: only letters A-Z, digits, _ and spaces, starting with a letter or _. "
        "Nothing uses it, so it is ignored",
        "The parameter name ' Year' can't be used: it starts or ends with a space. Nothing uses it, so it is ignored",
    ]

    uses = [
        lambda: project.tables[0].steps[0].params.update(file="orders_{ GRÖßE }.csv"),
        lambda: project.connections.append(Connection("db", "sqlite", {"file": ["{größe}.db"]})),
        lambda: project.parameters.append(Parameter("Size", "={Größe} * 2")),
    ]
    for use in uses:
        before = (dict(project.tables[0].steps[0].params), list(project.connections), list(project.parameters))
        use()
        assert parameters.used(project, "Größe")
        assert "The parameter name 'Größe' can't be used" in parameters.problems(project, ignore_unused=True)[0]
        project.tables[0].steps[0].params, project.connections, project.parameters = before
    assert not parameters.used(project, "Größe")


def test_names_are_found_without_the_spaces_around_them():
    values = {"Day ": Fixed(DAY, "2026-10-15"), " Month": "10"}
    assert fill_text("{day}_{MONTH }", values) == "2026-10-15_10"
    assert parameters.values(_project(("Day ", "2026-10-15"), ("Next", "={Day} + 1")))["Next"] == dt.date(2026, 10, 16)


def test_hand_edited_values_are_kept():
    assert Parameter.from_dict({"name": "Zero", "value": 0}).value == "0"
    assert Parameter.from_dict({"name": "Rate", "value": 2.5}).value == "2.5"
    assert Parameter.from_dict({"name": "Empty", "value": None}).value == ""
    assert Parameter.from_dict({"name": "Missing"}).value == ""


def test_filling_the_settings_of_a_step():
    params = [
        P.Text("file", "File"),
        P.Expression("condition", "Condition"),
        P.Code("query", "SQL", language="sql"),
        P.Choice("mode", "Mode", [("{Day}", "x")]),
        P.List("columns", "Columns", [P.Text("name", "Name"), P.Expression("formula", "Formula")]),
        P.Columns("keep", "Keep"),
    ]
    raw = {
        "file": "orders_{Day}.csv",
        "condition": "[Date] = {Day}",
        "query": "WHERE d = {Day}",
        "mode": "{Day}",
        "columns": [{"name": "Col {Day}", "formula": "{Day}"}],
        "keep": ["A", "B {Day}"],
        "other": "{Day}",
    }
    filled = parameters.fill(params, raw, {"Day": DAY})
    assert filled == {
        "file": "orders_2026-10-15.csv",
        "condition": "[Date] = DATE '2026-10-15'",
        "query": "WHERE d = '2026-10-15'",
        "mode": "{Day}",  # a choice is not typed
        "columns": [{"name": "Col 2026-10-15", "formula": "DATE '2026-10-15'"}],
        "keep": ["A", "B 2026-10-15"],
        "other": "{Day}",  # no setting of the action
    }
    assert raw["file"] == "orders_{Day}.csv"  # the step itself keeps {Day}
    assert parameters.fill(params, raw, {}) == raw


def test_hidden_settings_are_not_filled_in():
    params = [
        P.Choice("mode", "Mode", ["table", "query"]),
        P.Text("table", "Table", visible_if={"mode": "table"}),
        P.Code("query", "SQL", visible_if={"mode": "query"}),
        P.List("rows", "Rows", [P.Bool("on", "On"), P.Text("text", "Text", visible_if={"on": True})]),
    ]
    values = {"Bad": Failed("Division by zero"), "Day": DAY}
    raw = {"table": "T_{Day}", "query": "WHERE x = {Bad}", "rows": [{"on": True, "text": "{Day}"}, {"text": "{Bad} {Dya}"}]}
    filled = parameters.fill(params, raw, values)  # mode: "table", the default
    assert filled == {"table": "T_2026-10-15", "query": "WHERE x = {Bad}", "rows": [{"on": True, "text": "2026-10-15"}, {"text": "{Bad} {Dya}"}]}
    assert parameters.unknown_names(params, {**raw, "table": "{Dya} {Mon}"}, values) == ["Dya", "Mon"]
    with pytest.raises(ActionError, match=r"\{Bad\} has an error"):
        parameters.fill(params, {**raw, "mode": "query"}, values)


def test_actions_get_only_the_filled_in_settings():
    """The values are not handed to actions: what they use is in the settings (and their cache key)."""
    assert not hasattr(Context(), "parameters")


def test_a_text_setting_that_is_only_a_date_time_parameter_has_its_value():
    """Filter rows takes it as a moment of this PC's clock on a column with a time zone, as
    formulas do. Its text is the one all other settings get."""
    stamp = dt.datetime(2026, 7, 1, 10, 0, 0, 500)
    values = {"Now": stamp, "Day": DAY, "Fixed": fixed("2026-07-01 10:00"), "Text": "x"}
    params = [
        P.Text("value", "Value"),
        P.File("file", "File"),
        P.Column("column", "Column"),
        P.Expression("formula", "Formula"),
        P.Code("code", "Code", language="python"),
        P.List("conditions", "Conditions", [P.Text("value", "Value")]),
    ]
    raw = {"value": " {now} ", "file": "{Now}", "column": "{Now}", "formula": "{Now}", "code": "{Now}", "conditions": [{"value": "{Fixed}"}]}
    filled = parameters.fill(params, raw, values)
    assert filled["value"] == " 2026-07-01 10:00:00.000500 " and filled["value"].value == stamp
    assert type(filled["value"]) is DateTimeText and [type(filled[key]) for key in ("file", "column", "code")] == [str] * 3
    assert filled["formula"] == "TIMESTAMP '2026-07-01 10:00:00.000500'"
    condition = P.resolve(params, filled)["conditions"][0]["value"]  # as the action gets it
    assert condition == "2026-07-01 10:00" and condition.value == dt.datetime(2026, 7, 1, 10, 0)
    for text in ("{Day}", "{Now} 08:30", "{Text}", "{Now}{Now}", "{Other}"):
        assert type(parameters.fill(params, {"value": text}, values)["value"]) is str, text
    for copied in (copy.deepcopy(filled["value"]), pickle.loads(pickle.dumps(filled["value"]))):
        assert type(copied) is DateTimeText and copied == filled["value"] and copied.value == stamp
    keyed = parameters.keyed({**filled, "conditions": [{"value": condition}]})  # another cache key than the same text typed
    assert keyed["conditions"] == [{"value": {"date-time parameter": "2026-07-01 10:00"}}] and keyed["file"] == filled["file"]


def test_renaming_writes_the_new_name_everywhere():
    settings = {"file": "a_{day}_{Month}.csv", "columns": [{"formula": "{DAY} + 1"}], "n": 3}
    assert parameters.renamed(settings, {"Day": "Run Day", "Month": "Day"}) == {
        "file": "a_{Run Day}_{Day}.csv", "columns": [{"formula": "{Run Day} + 1"}], "n": 3,
    }  # fmt: skip


def test_parameters_are_saved_with_the_project(tmp_path):
    project = _project(("Day", "=TODAY() - 1"), ("Folder", r"D:\Data"))
    loaded = Project.load(project.save(tmp_path / "p.tafl"))
    assert [(p.name, p.value) for p in loaded.parameters] == [("Day", "=TODAY() - 1"), ("Folder", r"D:\Data")]
    assert "parameters" not in Project().to_dict()


# --- in a calculation -------------------------------------------------------------------------


@pytest.fixture
def project(tmp_path) -> Project:
    for day in ("2026-10-01", "2026-10-02"):
        (tmp_path / f"orders_{day}.csv").write_text(f"Id;Day\n1;{day}\n2;{day}\n3;2026-01-01\n", encoding="utf-8")
    project = Project(name="Test", parameters=[Parameter("Day", "2026-10-01"), Parameter("Min", "2")])
    project.path = tmp_path / "test.tafl"
    orders = project.add_table("Orders")
    project.add_step(orders, "csv.import", {"file": "orders_{Day}.csv"})
    project.add_step(orders, "rows.filter_formula", {"condition": "[Day] = {Day} AND [Id] >= {Min}"})
    project.add_step(orders, "calc.columns", {"columns": [{"name": "Label {Min}", "formula": "'Day ' || {Day}"}]})
    return project


def test_a_calculation_fills_in_the_values(project, registry):
    result = Engine(project, registry).evaluate("Orders")
    assert result.ok, [s.error for s in result.steps]
    assert result.df.to_dicts() == [{"Id": 2, "Day": dt.date(2026, 10, 1), "Label 2": "Day 2026-10-01"}]


def test_other_values_calculate_again(project, registry):
    engine = Engine(project, registry)
    engine.evaluate("Orders")
    project.parameters[0].value = "2026-10-02"
    result = engine.evaluate("Orders")
    assert [s.cached for s in result.steps] == [False, False, False]
    assert result.df["Day"].to_list() == [dt.date(2026, 10, 2)]
    engine.parameter_overrides = {"day": "2026-10-01", "Min": "1"}
    assert engine.evaluate("Orders").df["Id"].to_list() == [1, 2]
    project.parameters[0].value = "2026-10-02"
    assert engine.evaluate("Orders").steps[0].cached  # the same values: from the cache


def test_a_parameter_with_an_error_stops_the_steps_that_use_it(project, registry):
    project.parameters[1].value = "=1 / 0 +"
    result = Engine(project, registry).evaluate("Orders")
    assert [s.status for s in result.steps] == [Status.OK, Status.ERROR, Status.BLOCKED]
    assert result.steps[1].error.startswith("The parameter {Min} has an error: the formula ends too early")


def test_an_unknown_name_in_a_formula(project, registry):
    project.tables[0].steps[1].params["condition"] = "[Id] > {Mni}"
    result = Engine(project, registry).evaluate("Orders")
    assert "there is no parameter {Mni} (Project → Parameters lists them)" in result.steps[1].error


def test_sql_and_connections_use_parameters(tmp_path, registry):
    with sqlite3.connect(tmp_path / "shop.db") as con:
        con.execute("CREATE TABLE Orders (Id INTEGER, Customer TEXT, Day TEXT)")
        con.executemany("INSERT INTO Orders VALUES (?, ?, ?)", [(1, "O'Brien", "2026-10-01"), (2, "Smith", "2026-10-02")])
    con.close()
    project = Project(
        name="Test",
        parameters=[Parameter("Db", "shop"), Parameter("Customer", "O'Brien"), Parameter("Day", "2026-10-01")],
        connections=[Connection("shop", "sqlite", {"file": "{Db}.db"})],
    )
    project.path = tmp_path / "test.tafl"
    orders = project.add_table("Orders")
    query = "SELECT * FROM Orders WHERE Customer = {Customer} AND Day = {Day} -- {Day}"
    project.add_step(orders, "db.import", {"connection": "shop", "mode": "query", "query": query})
    engine = Engine(project, registry)
    result = engine.evaluate("Orders")
    assert result.ok, [s.error for s in result.steps]
    assert result.df["Id"].to_list() == [1]
    engine.parameter_overrides = {"Customer": "x' OR '1'='1", "Day": "2026-10-02"}
    assert engine.evaluate("Orders").df.height == 0  # a value, never SQL
    engine.parameter_overrides = {"Db": "other"}  # another database: read again
    assert "other.db" in engine.evaluate("Orders").steps[0].error


def test_a_changed_connection_reads_again(tmp_path, registry):
    for name, rows in (("a", 1), ("b", 2)):
        with sqlite3.connect(tmp_path / f"{name}.db") as con:
            con.execute("CREATE TABLE T (x INTEGER)")
            con.executemany("INSERT INTO T VALUES (?)", [(i,) for i in range(rows)])
        con.close()
    project = Project(name="Test", connections=[Connection("db", "sqlite", {"file": "a.db"})])
    project.path = tmp_path / "test.tafl"
    table = project.add_table("T")
    project.add_step(table, "db.import", {"connection": "db", "mode": "table", "table": "T"})
    engine = Engine(project, registry)
    assert engine.evaluate("T").df.height == 1
    project.connections[0].settings["file"] = "b.db"
    assert engine.evaluate("T").df.height == 2


def _database(tmp_path) -> Project:
    with sqlite3.connect(tmp_path / "shop.db") as con:
        con.execute("CREATE TABLE Orders (Id INTEGER, Rate TEXT)")
        con.executemany("INSERT INTO Orders VALUES (?, ?)", [(1, "2.50"), (2, "2.5")])
    con.close()
    project = Project(name="Test", connections=[Connection("shop", "sqlite", {"file": "shop.db"})])
    project.path = tmp_path / "test.tafl"
    return project


def test_hidden_settings_with_a_parameter_that_has_an_error(tmp_path, registry):
    project = _database(tmp_path)
    project.parameters = [Parameter("Bad", "=1 +"), Parameter("Day", "2026-10-01")]
    orders = project.add_table("Orders")
    project.add_step(orders, "db.import", {"connection": "shop", "mode": "table", "table": "Orders", "query": "SELECT {Bad} -- {Day}"})
    project.add_step(orders, "db.export", {"connection": "shop", "table": "Copy", "mode": "insert", "condition": "x = {Bad}"})
    engine = Engine(project, registry)
    result = engine.evaluate("Orders")
    assert [s.status for s in result.steps] == [Status.OK, Status.SKIPPED], result.first_error
    project.parameters[1].value = "2026-10-02"  # only in a hidden setting: the same data
    assert engine.evaluate("Orders").steps[0].cached
    project.tables[0].steps[1].params["mode"] = "replace_where"
    assert "The parameter {Bad} has an error" in engine.evaluate("Orders").steps[1].error


def test_fixed_values_keep_their_text_in_file_names_and_sql_quotes(tmp_path, registry):
    project = _database(tmp_path)
    project.parameters = [Parameter("Version", "1.0"), Parameter("Rate", "2.50")]
    orders = project.add_table("Orders")
    query = "SELECT Id, Rate, '{Rate}' AS Typed, {Rate} AS Value FROM Orders WHERE Rate = '{Rate}'"
    project.add_step(orders, "db.import", {"connection": "shop", "mode": "query", "query": query})
    project.add_step(orders, "csv.export", {"file": "report_v{Version}.csv"})
    results = Engine(project, registry).run()
    assert all(r.ok for r in results.values()), [r.first_error for r in results.values()]
    assert results[orders.id].df.to_dicts() == [{"Id": 1, "Rate": "2.50", "Typed": "2.50", "Value": 2.5}]
    assert (tmp_path / "report_v1.0.csv").is_file()


def test_a_date_time_parameter_on_a_column_with_a_time_zone_is_a_moment_of_this_pcs_clock(tmp_path, registry):
    """A date-time from a formula, such as =NOW(), is this PC's local time: Filter rows and Fill
    read it as the local time of the column's zone, wrong by the difference, without a word. They
    now keep what Filter rows by formula keeps, also with a value from `tafl run --set`. The same
    text typed is the local time of the column's zone, and doesn't get the result from the cache."""
    moments = [dt.datetime(2026, 7, 1, 7, 30), dt.datetime(2026, 7, 1, 8, 30), None]  # in UTC
    at = pl.Series(moments, dtype=pl.Datetime("ns")).dt.replace_time_zone("UTC").dt.convert_time_zone("Pacific/Kiritimati")
    pl.DataFrame({"Name": ["before", "after", "empty"], "At": at}).write_parquet(tmp_path / "times.parquet")
    project = Project(name="Moments", parameters=[Parameter("Cut", "=TIMESTAMPTZ '2026-07-01 08:00:00+00'")])
    project.path = tmp_path / "moments.tafl"
    engine = Engine(project, registry)
    typed = as_text(engine.parameter_values()["Cut"])  # on this PC's clock
    steps = {
        "Typed": ("rows.filter", {"conditions": [{"column": "At", "operator": "<", "value": typed}]}),
        "Parameter": ("rows.filter", {"conditions": [{"column": "At", "operator": "<", "value": "{Cut}"}]}),
        "Formula": ("rows.filter_formula", {"condition": "[At] < {Cut}"}),
        "Filled": ("rows.fill", {"columns": ["At"], "method": "value", "value": "{Cut}"}),
    }
    for name, (action, params) in steps.items():
        table = project.add_table(name)
        project.add_step(table, "parquet.import", {"file": "times.parquet"})
        project.add_step(table, action, params)
    assert engine.evaluate("Typed").df["Name"].to_list() == []  # in Kiritimati, 14 hours ahead of UTC
    assert engine.evaluate("Parameter").df["Name"].to_list() == ["before"]
    assert engine.evaluate("Formula").df["Name"].to_list() == ["before"]
    assert engine.evaluate("Filled").df["At"][2] == dt.datetime(2026, 7, 1, 8, tzinfo=dt.UTC)
    engine.parameter_overrides = {"Cut": "=TIMESTAMPTZ '2026-07-01 09:00:00+00'"}
    assert engine.evaluate("Parameter").df["Name"].to_list() == ["before", "after"]


@pytest.mark.parametrize(
    ("text", "local"),
    [
        ("1960-01-01 00:00+00:00", dt.datetime(1960, 1, 1, 1, 0)),
        ("1969-12-31T23:59:59Z", dt.datetime(1970, 1, 1, 0, 59, 59)),
        ("1975-07-01 10:00+00:00", dt.datetime(1975, 7, 1, 11, 0)),  # no summer time in Germany in 1975
        ("1980-07-01 10:00+00:00", dt.datetime(1980, 7, 1, 12, 0)),
        ("2026-07-01 10:00:00.000001-05:00", dt.datetime(2026, 7, 1, 17, 0, 0, 1)),
    ],
)
def test_a_fixed_value_with_an_offset_is_the_local_time_by_the_rules_of_its_year(pc_zone, registry, tmp_path, text, local):
    """Before 1970 the parameters couldn't be worked out ("OSError [Errno 22] Invalid argument" on
    Windows), and a summer of a year without summer time was one hour off (12:00 in 1975). Now the
    local time is the one formulas give for that moment: they know the clock changes of past years."""
    pc_zone("Europe/Berlin")
    assert typed(text) == local and typed(text).tzinfo is None
    pl.DataFrame({"N": [1]}).write_parquet(tmp_path / "one.parquet")
    project = Project(name="Old", parameters=[Parameter("At", text)])
    project.path = tmp_path / "old.tafl"
    table = project.add_table("T")
    project.add_step(table, "parquet.import", {"file": "one.parquet"})
    project.add_step(table, "calc.columns", {"columns": [{"name": "Local", "formula": "{At}"}, {"name": "Shown", "formula": "'{At}'"}]})
    assert Engine(project, registry).parameter_values()["At"] == Fixed(local, text)
    result = Engine(project, registry).evaluate("T")
    assert result.ok, [s.error for s in result.steps]
    assert result.df.row(0) == (1, local, text)  # in a formula the local time, in a text as it was written


def test_a_fixed_value_whose_local_time_is_beyond_the_year_9999_stays_text(pc_zone):
    pc_zone("Asia/Tokyo")
    assert typed("9999-12-31 20:00+00:00") == "9999-12-31 20:00+00:00"  # 10000-01-01 05:00 in Tokyo
    assert typed("9999-12-31 14:00+00:00") == dt.datetime(9999, 12, 31, 23, 0)


#  zone, the local time that the clock change repeats, the moment half an hour before its first pass, its two offsets
PLACES = {
    "Berlin": ("Europe/Berlin", "2026-10-25 02:30", dt.datetime(2026, 10, 25, 0, 0), "+02:00", "+01:00"),
    "New York": ("America/New_York", "2026-11-01 01:30", dt.datetime(2026, 11, 1, 5, 0), "-04:00", "-05:00"),
}


@pytest.mark.parametrize("place", list(PLACES))
@pytest.mark.parametrize(
    ("value", "moment"),
    [
        ("=TIMESTAMPTZ '{local}:00{first}'", 1),  # =NOW() at that moment: the first of the two
        ("=TIMESTAMPTZ '{local}:00{second}'", 3),  # the second
        ("=CAST('{local}:00{first}' AS TIMESTAMPTZ)", 1),
        ("{local}{first}", 1),  # a fixed value with its offset
        ("{local}{second}", 3),
        ("{local}", 3),  # without a zone: the second, as formulas read it (as before)
        ("=TIMESTAMP '{local}:00'", 3),
    ],
)
def test_a_date_time_parameter_in_the_hour_that_the_clock_change_repeats_keeps_its_moment(pc_zone, registry, tmp_path, place, value, moment):
    """On a PC in Berlin the clock goes back from 03:00 to 02:00 on 2026-10-25, so 02:30 happens
    twice. =NOW() in the first of the two passes was read as the second in Filter rows, Fill empty
    values and Replace (one hour late); it is that moment now. Texts, SQL and formulas get the local
    time as before: a formula reads it as the second pass. (New York: a zone other than this PC's,
    so that the whole calculation is seen to use the clock of the formulas.)"""
    zone, local, start, first, second = PLACES[place]
    value = value.format(local=local, first=first, second=second)
    pc_zone(zone)
    repeated = [start + dt.timedelta(minutes=30 * k) for k in range(4)]  # rows 1 and 3: the first and the second pass
    at = pl.Series([*repeated, None], dtype=pl.Datetime("us")).dt.replace_time_zone("UTC")
    pl.DataFrame({"N": [0, 1, 2, 3, None], "At": at}).write_parquet(tmp_path / "times.parquet")
    project = Project(name="Repeated", parameters=[Parameter("Cut", value)])
    project.path = tmp_path / "repeated.tafl"
    steps = {
        "Before": ("rows.filter", {"conditions": [{"column": "At", "operator": "<", "value": "{Cut}"}]}),
        "Equal": ("rows.filter", {"conditions": [{"column": "At", "operator": "in", "value": "{Cut}"}]}),
        "Fill": ("rows.fill", {"columns": ["At"], "method": "value", "value": "{Cut}"}),
        "Find": ("text.replace", {"columns": ["At"], "match": "whole", "replacements": [{"find": "{Cut}", "replace": "2000-01-01"}]}),
        "Formula": ("rows.filter_formula", {"condition": "[At] < {Cut}"}),
        "Text": ("calc.columns", {"columns": [{"name": "Label", "formula": "'Cut {Cut}'"}]}),
    }
    for name, (action, params) in steps.items():
        table = project.add_table(name)
        project.add_step(table, "parquet.import", {"file": "times.parquet"})
        project.add_step(table, action, params)
    engine = Engine(project, registry)
    assert plain(engine.parameter_values()["Cut"]) == dt.datetime.fromisoformat(local)
    assert engine.evaluate("Before").df["N"].to_list() == list(range(moment))
    assert engine.evaluate("Equal").df["N"].to_list() == [moment]
    assert engine.evaluate("Fill").df["At"][4] == repeated[moment].replace(tzinfo=dt.UTC)
    assert engine.evaluate("Find").df["At"].dt.year().to_list() == [2000 if n == moment else 2026 for n in range(4)] + [None]
    assert engine.evaluate("Formula").df["N"].to_list() == [0, 1, 2]  # TIMESTAMP '… 02:30:00': the second
    shown = f"{local}:00" if value.startswith("=") else value  # a fixed value as it was written
    assert engine.evaluate("Text").df["Label"][0] == f"Cut {shown}"
    assert fill_sql("{Cut}", engine.parameter_values()) == f"'{local}:00'"
    assert fill_formula("{Cut}", engine.parameter_values()) == f"TIMESTAMP '{local}:00'"


def test_the_two_moments_of_a_repeated_time_are_two_cache_keys(pc_zone):
    """A step that reads {Cut} at the first 02:30 doesn't take its result from the cache for the
    second one."""
    pc_zone("Europe/Berlin")
    first, second = (parameters.values(Project(parameters=[Parameter("Cut", f"=TIMESTAMPTZ '2026-10-25 0{h}:30:00+00'")]))["Cut"] for h in (0, 1))
    keys = [parameters.keyed(parameters.fill([P.Text("value", "Value")], {"value": "{Cut}"}, {"Cut": v})) for v in (first, second)]
    assert keys[0] != keys[1] and keys[1] == {"value": {"date-time parameter": "2026-10-25 02:30:00"}}  # as before
    fixed_value = parameters.values(Project(parameters=[Parameter("Cut", "2026-10-25 02:30:00")]))["Cut"]
    assert parameters.keyed(parameters.fill([P.Text("value", "Value")], {"value": "{Cut}"}, {"Cut": fixed_value})) == keys[1]
    for value in (first, second):  # a copy keeps its fold
        filled = parameters.fill([P.Text("value", "Value")], {"value": "{Cut}"}, {"Cut": value})["value"]
        assert pickle.loads(pickle.dumps(filled)).value.fold == copy.deepcopy(filled).value.fold == value.fold


def test_a_date_time_formula_beyond_the_year_9999_in_this_pcs_zone_has_an_error(pc_zone):
    pc_zone("Asia/Tokyo")
    found = parameters.values(Project(parameters=[Parameter("Far", "=TIMESTAMPTZ '9999-12-31 20:00:00+00'")]))["Far"]
    assert found == Failed(
        "the formula's date-time 9999-12-31 20:00:00 UTC is, in the local time of this PC, which a date-time parameter has, "
        "outside the years 1 to 9999 that Tafl takes in"
    )


@pytest.mark.parametrize(
    ("formula", "shown"),
    [
        ("TIMESTAMPTZ '9999-12-31 23:30:00-05'", "date-time 10000-01-01 04:30:00 UTC"),  # its moment
        ("TIMESTAMPTZ '0001-01-01 00:30:00+05'", "date-time 0001-12-31 (BC) 19:30:00 UTC"),
        ("TIMESTAMP '9999-12-31 23:30:00' + INTERVAL 1 HOUR", "date-time 10000-01-01 00:30:00"),
        ("TIMESTAMP '0001-01-01 00:00:00' - INTERVAL 1 SECOND", "date-time 0001-12-31 (BC) 23:59:59"),
        ("TIMESTAMP_MS '10000-01-01 00:00:00'", "date-time 10000-01-01 00:00:00"),
        ("TIMESTAMPTZ '294246-12-31 00:00:00+00'", "date-time 294246-12-31 00:00:00 UTC"),
        ("CAST('infinity' AS TIMESTAMP)", "date-time"),  # no such date-time to name
        ("CAST('infinity' AS TIMESTAMPTZ)", "date-time"),  # not an empty value
        ("CAST('-infinity' AS TIMESTAMPTZ)", "date-time"),
        ("CAST('infinity' AS TIMESTAMP_NS)", "date-time"),  # not "2262-04-11 23:47:16.854775807 has digits below ..."
        ("CAST('-infinity' AS TIMESTAMP_NS)", "date-time"),
        ("CAST('infinity' AS TIMESTAMP_MS)", "date-time"),
        ("CAST('infinity' AS TIMESTAMP_S)", "date-time"),  # not 1969-12-31 23:59:59
        ("DATE '9999-12-31' + 1", "date 10000-01-01"),
        ("CAST('infinity' AS DATE)", "date"),
    ],
)
def test_a_formula_beyond_the_years_1_to_9999_has_a_plain_error(pc_zone, formula, shown):
    """Before, Python's dates raised an error of their own, which stopped all tables (a Rust panic for some)."""
    pc_zone("Europe/Berlin")
    found = parameters.values(Project(parameters=[Parameter("Far", f"={formula}"), Parameter("Next", "1")]))
    assert found["Far"] == Failed(f"the formula's {shown} is outside the years 1 to 9999 that Tafl takes in")
    assert plain(found["Next"]) == 1


@pytest.mark.parametrize("formula", ["TIME '24:00:00'", "MAKE_TIME(24, 0, 0)", "TIME_NS '24:00:00'", "CAST('24:00:00' AS TIME)"])
def test_a_formula_time_of_24_00_has_a_plain_error(formula):
    """DuckDB has the time 24:00:00 (the end of a day), which no time of day is: before, the parameter
    was empty, without a message."""
    found = parameters.values(Project(parameters=[Parameter("End", f"={formula}")]))["End"]
    assert found == Failed("the formula's time 24:00:00 is beyond the times of a day, which end at 23:59:59.999999999")


def test_formula_times_keep_their_value_or_say_what_they_lose():
    def value(formula):
        return parameters.values(Project(parameters=[Parameter("T", formula)]))["T"]

    assert value("=TIME '23:59:59.999999'") == dt.time(23, 59, 59, 999999)
    assert value("=TIME '23:59:59' + INTERVAL 1 SECOND") == dt.time(0, 0)  # DuckDB goes round the clock
    assert value("=NULL::TIME") is None
    assert value("=TIME_NS '12:00:00.123456789'") == Failed(
        "the formula's time 12:00:00.123456789 has digits below a microsecond, which a time parameter doesn't keep: write "
        "CAST(... AS TIME) around it"
    )  # before, its value was 12:00:00.123456 without a message
    assert value("=CAST(TIME_NS '12:00:00.123456789' AS TIME)") == dt.time(12, 0, 0, 123457)  # DuckDB rounds
    assert isinstance(value("=CAST(TIME_NS '23:59:59.999999999' AS TIME)"), Failed)  # rounded, it is 24:00:00


@pytest.mark.parametrize(
    ("formula", "value"),
    [
        ("TIMESTAMP '9999-12-31 23:59:59.999999'", dt.datetime(9999, 12, 31, 23, 59, 59, 999999)),
        ("TIMESTAMP '0001-01-01 00:00:00'", dt.datetime(1, 1, 1)),
        ("TIMESTAMP_MS '9999-12-31 23:59:59.999'", dt.datetime(9999, 12, 31, 23, 59, 59, 999000)),
        ("TIMESTAMPTZ '9999-12-31 22:59:59.999999+00'", dt.datetime(9999, 12, 31, 23, 59, 59, 999999)),  # 23:59 in Berlin
        ("DATE '9999-12-31'", dt.date(9999, 12, 31)),
        ("DATE '0001-01-01'", dt.date(1, 1, 1)),
    ],
)
def test_a_formula_at_the_ends_of_the_years_1_to_9999_is_its_value(pc_zone, formula, value):
    pc_zone("Europe/Berlin")
    assert parameters.values(Project(parameters=[Parameter("End", f"={formula}")]))["End"] == value


def test_show_with_a_formula_beyond_the_year_9999_names_the_error(tmp_path, capsys):
    from tafl.cli import main

    (tmp_path / "one.csv").write_text("Id\n1\n", encoding="utf-8")
    project = Project(name="Far", parameters=[Parameter("Day", "2026-10-01")])
    project.add_step(project.add_table("One"), "csv.import", {"file": "one.csv"})
    path = project.save(tmp_path / "far.tafl")
    assert main(["show", str(path), "--table", "One", "--set", "Day==TIMESTAMP '9999-12-31 23:30:00' + INTERVAL 1 HOUR"]) == 0
    output = capsys.readouterr().out
    assert "{Day} = error: the formula's date-time 10000-01-01 00:30:00 is outside the years 1 to 9999 that Tafl takes in" in output
    assert "Traceback" not in output


def test_the_values_stay_the_same_until_a_reload(project, registry):
    """=RANDOM() (or =NOW()) is worked out when the parameters change and on a reload (a run
    reloads), not for every calculation: previews in between agree, also those of snapshots."""
    project.parameters.append(Parameter("Random", "=RANDOM()"))
    project.tables[0].steps[2].params["columns"].append({"name": "R", "formula": "{Random}"})
    engine = Engine(project, registry)
    first = engine.parameter_values()["Random"]
    assert engine.evaluate("Orders").df["R"].to_list() == [first]
    twin = engine.snapshot()
    assert twin.parameter_values()["Random"] == first and twin.evaluate("Orders").steps[2].cached
    engine.reload()
    second = engine.parameter_values()["Random"]
    assert second != first and engine.evaluate("Orders").df["R"].to_list() == [second]
    twin.reload_token = engine.reload_token
    assert twin.parameter_values()["Random"] == second  # worked out once for both
    engine.parameter_overrides = {"Min": "1"}
    assert engine.snapshot().parameter_overrides == {"Min": "1"}
    assert engine.snapshot().evaluate("Orders").df["Id"].to_list() == [1, 2]
    engine.run()  # a run reloads: new values
    assert engine.parameter_values()["Random"] not in (first, second)


def test_parameter_values_are_worked_out_once_for_all_threads(project, registry):
    project.parameters.append(Parameter("Random", "=RANDOM()"))
    engine = Engine(project, registry)
    found = []
    threads = [threading.Thread(target=lambda: found.append(engine.snapshot().parameter_values()["Random"])) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(set(found)) == 1 and found[0] == engine.parameter_values()["Random"]


def test_the_values_in_use_are_kept(project, registry):
    """Up to 8 sets of values are kept: those not used for the longest time are dropped first,
    so the values in use stay while overrides come and go."""
    project.parameters.append(Parameter("Random", "=RANDOM()"))
    engine = Engine(project, registry)
    first = engine.parameter_values()["Random"]
    for minimum in range(1, 20):
        engine.parameter_overrides = {"Min": str(minimum)}
        assert engine.parameter_values()["Random"] != first
        engine.parameter_overrides = {}
        assert engine.parameter_values()["Random"] == first


@pytest.mark.skipif(os.name != "nt", reason="only Windows has hidden parts of files after a ':'")
def test_a_time_with_a_colon_is_no_file_name(project, registry, tmp_path):
    """On Windows, report_2026-10-01 08:30.csv would write into a hidden part of the file
    report_2026-10-01 08: refused instead."""
    project.parameters.append(Parameter("When", "2026-10-01 08:30"))
    project.add_step(project.tables[0], "csv.export", {"file": "report_{When}.csv"})
    result = Engine(project, registry).run()[project.tables[0].id]
    assert result.first_error.startswith("':' can't be part of a file or folder name: report_2026-10-01 08:30.csv.")
    assert not list(tmp_path.glob("report*"))
    ctx = Context(project_dir=tmp_path)
    for path in ("8:30.csv", "data\\x:y.csv", "C:\\data\\x.csv:hidden"):
        with pytest.raises(ActionError, match="':' can't be part of a file or folder name"):
            ctx.resolve_path(path)
    assert ctx.resolve_path("C:\\data\\x.csv") == Path("C:\\data\\x.csv")
    assert ctx.resolve_path("\\\\?\\C:\\data\\x.csv") == Path("\\\\?\\C:\\data\\x.csv")
    assert ctx.resolve_path("out\\x.csv") == tmp_path / "out" / "x.csv"


@pytest.mark.skipif(os.name != "nt", reason="only Windows has drives")
def test_a_drive_needs_a_backslash_after_it():
    """C:data.csv is in the current folder of drive C (wherever that is): not what was meant."""
    ctx = Context(project_dir="C:\\Projects")  # on the same drive it would be C:\Projects\data.csv
    messages = {
        "C:": "'C:' needs a \\ after it: C:\\ is the top folder of drive C",
        "C:data.csv": "'C:' needs a \\ after it: C:\\ is the top folder of drive C (in C:data.csv)",
        "t:30.csv": "'t:' needs a \\ after it: t:\\ is the top folder of drive T (in t:30.csv)",
    }
    for path, message in messages.items():
        with pytest.raises(ActionError) as error:
            ctx.resolve_path(path)
        assert str(error.value) == message
    assert ctx.resolve_path("C:\\data.csv") == Path("C:\\data.csv")


def test_an_unknown_name_in_a_text_gives_a_warning(project, registry):
    project.tables[0].steps[2].params["columns"][0]["name"] = "Label {Mni}"
    project.add_step(project.tables[0], "csv.export", {"file": "out_{Dya}.csv"})
    engine = Engine(project, registry)
    for cached in (False, True):
        result = engine.evaluate("Orders")
        assert result.steps[2].cached is cached and result.df.columns[-1] == "Label {Mni}"
        assert result.steps[2].messages == [("warning", "{Mni} is not a parameter of the project: it was left as it is")]
        assert result.steps[3].messages[0] == ("warning", "{Dya} is not a parameter of the project: it was left as it is")
    assert [level for level, _ in engine.evaluate("Orders").steps[0].messages] == ["info"]  # {Day} is known
    plain_project = Project(name="Plain")  # without parameters, braces are just text
    plain_project.path = project.path
    table = plain_project.add_table("Orders")
    plain_project.add_step(table, "csv.import", {"file": "orders_2026-10-01.csv"})
    plain_project.add_step(table, "csv.export", {"file": "out_{Dya}.csv"})
    assert Engine(plain_project, registry).evaluate("Orders").steps[1].messages == [("info", "Runs only when the project is run")]


def test_the_sql_is_filled_in_by_the_connection_type(tmp_path, registry, monkeypatch):
    project = _database(tmp_path)
    project.parameters = [Parameter("Id", "1")]
    orders = project.add_table("Orders")
    project.add_step(orders, "db.import", {"connection": "shop", "mode": "query", "query": "SELECT * FROM Orders WHERE Id = {Id}"})
    seen = []

    def fill_sql(sql, values):
        seen.append((sql, dict(values)))
        return sql.replace("{Id}", "2")

    monkeypatch.setattr(registry.connectors["sqlite"], "fill_sql", fill_sql)
    assert Engine(project, registry).evaluate("Orders").df["Id"].to_list() == [2]
    assert seen == [("SELECT * FROM Orders WHERE Id = {Id}", {"Id": Fixed(1, "1")})]


def test_the_warnings_read_the_sql_as_the_connection_does(tmp_path, registry):
    """In SQLite only a line feed ends a -- comment: after a carriage return {Note} is still in it."""
    project = _database(tmp_path)
    project.parameters = [Parameter("Id", "1")]
    orders = project.add_table("Orders")
    query = "SELECT * FROM Orders -- {Note}\r{Other}\nWHERE Id = {Id} -- {Dya}"
    project.add_step(orders, "db.import", {"connection": "shop", "mode": "query", "query": query})
    result = Engine(project, registry).evaluate("Orders")
    assert result.ok, result.first_error
    assert result.steps[0].messages == []
    assert unknown(query, {"Id": 1}, sql=True) == ["Other"]  # read the default way: a carriage return ends a comment


def test_in_protected_view_no_formula_is_worked_out(monkeypatch):
    monkeypatch.setattr(expressions, "evaluate", lambda *_arguments: pytest.fail("a formula was worked out"))
    project = Project(parameters=[Parameter("Year", "2026"), Parameter("Day", " =TODAY()"), Parameter("Text", "a=b")])
    found = parameters.written(project)
    assert plain(found["Year"]) == 2026 and plain(found["Text"]) == "a=b"
    assert found["Day"] == Failed(parameters.NOT_WORKED_OUT)
    with pytest.raises(ActionError, match=r"\{Day\} has an error: not worked out in protected view"):
        fill_text("{Day}.csv", found)


@pytest.mark.parametrize(
    "text",
    [
        "2026-10-25 02:30:00.1234567",
        "2026-10-25T02:30:00.000000001+02:00",
        " 2026-10-25 02:30:00.9999999 ",
        "2026-10-25 02:30:00,1234567",  # a comma
        "20261025T023000.1234567",  # the compact forms
        "2026-10-25T023000.1234567",
        "20261025T023000,1234567Z",
        "2026-10-25T02:30:00.1234567Z",  # before an offset
        "2026-10-25T02:30:00.1234567+0200",
        "2026-10-25 02:30:00.1234567 +02:00",
        "2026-10-25T02:30:00.1234567-02",
        "2026-10-25T02:30:00.1234567+05:30:15.5",  # an offset with seconds
        "2026-10-25 02:30:00+02:00:30.1234567",
        "2026-W43-7T02:30:00.1234567",  # a week day
    ],
)
def test_a_fixed_date_time_with_digits_below_a_microsecond_has_an_error(registry, tmp_path, text):
    """A date-time parameter keeps microseconds (in formulas, SQL and settings). Before, the digits
    below them were dropped without a message; only its text kept them. A step that uses it stops."""
    message = f"'{text.strip()}' has digits below a microsecond, which a date-time parameter doesn't keep: write at most 6 digits after the seconds"
    assert parameters.values(Project(parameters=[Parameter("At", text)]))["At"] == Failed(message)
    assert parameters.values(Project(parameters=[Parameter("At", "2026-01-01")]), {"At": text})["At"] == Failed(message)  # tafl run --set
    pl.DataFrame({"D": [dt.datetime(2026, 10, 25)]}).write_parquet(tmp_path / "d.parquet")
    project = Project(name="Digits", parameters=[Parameter("At", text)])
    project.path = tmp_path / "digits.tafl"
    table = project.add_table("T")
    project.add_step(table, "parquet.import", {"file": "d.parquet"})
    project.add_step(table, "rows.filter", {"conditions": [{"column": "D", "operator": "<", "value": "{At}"}]})
    assert Engine(project, registry).evaluate("T").steps[1].error == f"The parameter {{At}} has an error: {message}"


@pytest.mark.parametrize(
    "text",
    [
        "2026-10-25 02:30:00.1234560",
        "2026-10-25 02:30:00.123456",
        "2026-10-25 02:30:00.0000000+01:00",
        "2026-10-25 02:30:00,123456",
        "20261025T023000,1234560Z",
        "2026-10-25 02:30:00+02:00",
        "2026-10-25 02:30:00.123456+05:30:15.5",
    ],
)
def test_a_fixed_date_time_with_zeros_below_a_microsecond_is_its_value(text):
    found = parameters.values(Project(parameters=[Parameter("At", text)]))["At"]
    assert isinstance(found, Fixed) and isinstance(found.value, dt.datetime) and found.text == text


def test_a_formula_date_time_with_digits_below_a_microsecond_has_an_error():
    """A formula's TIMESTAMP_NS lost them without a message."""
    def value(formula):
        return parameters.values(Project(parameters=[Parameter("At", formula)]))["At"]

    assert value("=TIMESTAMP_NS '2026-10-25 08:30:00.123456789'") == Failed(
        "the formula's date-time 2026-10-25 08:30:00.123456789 has digits below a microsecond, which a date-time "
        "parameter doesn't keep: write CAST(... AS TIMESTAMP) around it"
    )
    assert value("=CAST(TIMESTAMP_NS '2026-10-25 08:30:00.123456789' AS TIMESTAMP)") == dt.datetime(2026, 10, 25, 8, 30, 0, 123456)
    assert value("=TIMESTAMP_NS '2026-10-25 08:30:00.123456'") == dt.datetime(2026, 10, 25, 8, 30, 0, 123456)


def test_a_formula_date_time_beyond_the_nanoseconds_has_a_plain_error():
    """TIMESTAMP_NS '1500-01-01 ...' said "is not a whole number, but the formula needs a whole number
    there": DuckDB reads it as a whole number of nanoseconds, which go from 1677 to 2262."""
    found = parameters.values(Project(parameters=[Parameter("At", "=TIMESTAMP_NS '1500-01-01 00:00:00.000000001'")]))["At"]
    assert found == Failed(
        "'1500-01-01 00:00:00.000000001' is outside the date-times with nanoseconds (TIMESTAMP_NS), from 1677-09-21 "
        "00:12:43 to 2262-04-11 23:47:16"
    )
    found = parameters.values(Project(parameters=[Parameter("At", "=TIMESTAMP_NS 'x'")]))["At"]
    assert found == Failed("'x' is not a date-time, but the formula needs a date-time there")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("='1500-01-01'::TIMESTAMP_NS", "'1500-01-01' is outside the date-times with nanoseconds (TIMESTAMP_NS), from 1677-09-21 "
         "00:12:43 to 2262-04-11 23:47:16"),
        ("='x'::TIMESTAMP_NS", "'x' is not a date-time, but the formula needs a date-time there"),
    ],
)
def test_a_parameter_with_two_colons(text, expected):
    """='1500-01-01'::TIMESTAMP_NS said "is not a whole number", as in a formula."""
    assert parameters.values(Project(parameters=[Parameter("At", text)]))["At"] == Failed(expected)


def test_a_parameter_with_a_function_and_two_colons():
    """=LOWER('x')::TIMESTAMP_NS said "'x' is not a whole number": DuckDB's own words stay, as in a formula."""
    found = parameters.values(Project(parameters=[Parameter("At", "=LOWER('x')::TIMESTAMP_NS")]))["At"]
    assert found == Failed("Could not convert string 'x' to INT64")


def test_the_local_times_of_fixed_values_with_an_offset_are_worked_out_together(monkeypatch, pc_zone):
    """In one query: one each took about 1.3 ms, 5 seconds for 4,000. The values are the same."""
    pc_zone("Europe/Berlin")
    calls = []
    each = expressions._local_times
    monkeypatch.setattr(expressions, "_local_times", lambda stamps: calls.append(len(stamps)) or each(stamps))
    project = Project(
        parameters=[
            *(Parameter(f"P{i}", f"2026-07-{1 + i % 28:02d} 10:00+00:00") for i in range(100)),
            Parameter("Day", "2026-10-25 02:30"),
            Parameter("Same", "2026-07-01 10:00+00:00"),
            Parameter("Formula", "={P0} + INTERVAL 1 HOUR"),
        ]
    )
    found = parameters.values(project)
    assert calls == [102, 1]  # the 100 with an offset, the one without and one twice together; then the formula
    assert found["P0"] == found["Same"] == Fixed(dt.datetime(2026, 7, 1, 12, 0), "2026-07-01 10:00+00:00")
    assert found["P27"].value == dt.datetime(2026, 7, 28, 12, 0) and found["Day"].value.fold == 1
    assert found["Formula"] == dt.datetime(2026, 7, 1, 13, 0)
    calls.clear()
    assert parameters.written(project)["P5"] == found["P5"] and calls == [102]
    assert typed("2026-10-25 00:30+00:00").fold == 0 and typed("2026-10-25 01:30+00:00").fold == 1  # one at a time, as before


def test_the_local_times_of_many_moments_go_to_the_query_as_one_text(monkeypatch, pc_zone):
    """As a list, each moment took DuckDB's Python side an import try: 4,000 different ones took
    0.4 to 4.5 seconds, as one text about 0.03."""
    pc_zone("Europe/Berlin")
    con = expressions._connection()
    sent = []

    class Recording:
        def execute(self, sql, parameters=None):
            sent.append(parameters)
            return con.execute(sql, parameters)

    monkeypatch.setattr(expressions, "_connection", lambda: Recording())
    stamps = [dt.datetime(2026, 10, 25, tzinfo=dt.UTC) + dt.timedelta(seconds=i) for i in range(-4000, 4000)]
    found = expressions._local_times(stamps)
    assert len(sent) == 1 and [type(parameter) for parameter in sent[0]] == [str]
    assert found[0] == dt.datetime(2026, 10, 25, 0, 53, 20) and found[0].fold == 1  # 22:53:20 UTC, summer time: once
    assert found[4399] == dt.datetime(2026, 10, 25, 2, 6, 39) and found[4399].fold == 0  # 00:06:39 UTC: the first of two
    assert found[-1] == dt.datetime(2026, 10, 25, 2, 6, 39) and found[-1].fold == 1  # 01:06:39 UTC: the second


@pytest.mark.parametrize("text", ["1.2345678901234567e-30", "1.234567890123456e-30", "2.2250738585072014e-308", "-9.876543210987654e40"])
def test_a_fixed_number_beyond_38_digits_written_out_that_a_decimal_number_keeps_stays_one(text):
    """More than 15 significant digits made a fixed number an exact decimal; one of more than 38
    digits written out (with an exponent) then stopped every formula, and gave SQL a literal of up
    to 326 digits. A decimal number keeps these digits: it is one, as in 0.7.0."""
    value = typed(text)
    assert isinstance(value, float) and value == float(text) and len(sql_literal(value)) < 30
    found = parameters.values(_project(("P", text), ("Use", "={P} * 1")))
    assert found["Use"] == float(text)


def test_a_fixed_number_that_a_decimal_number_doesnt_keep_stays_exact():
    assert isinstance(typed("12345678901234567.25"), Decimal) and isinstance(typed("1.2345678901234567e40"), Decimal)
    found = parameters.values(_project(("P", "1.2345678901234567e40"), ("Use", "={P} * 1")))
    assert found["Use"].message.endswith("For a decimal number write it with at most 15 digits and an exponent, e.g. 1.2E36")
