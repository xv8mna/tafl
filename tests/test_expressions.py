import dataclasses
import datetime as dt
import random
import re
import subprocess
import sys
import threading
import time
from decimal import Decimal

import duckdb
import polars as pl
import pytest

from tafl.api import ActionError, expressions
from tafl.core import Engine, Parameter, Project


def test_translate_brackets_strings_and_isnull():
    assert expressions.translate("[Unit Price] * 2") == '"Unit Price" * 2'
    assert expressions.translate("'[not a column]' || [a]]b]") == "'[not a column]' || \"a]b\""
    assert expressions.translate("ISNULL([x], 0) + isnull_count") == 'coalesce("x", 0) + isnull_count'
    assert expressions.translate("'it''s' || \"[q]\"") == "'it''s' || \"[q]\""


def test_add_columns_uses_previous_results_and_replaces_existing(people):
    out = expressions.add_columns(
        people,
        [("Double", "[Age] * 2"), ("Plus", "[Double] + 1"), ("Age", "[Age] + 100")],
    )
    assert out.columns == ["Name", "City", "Age", "Score", "Double", "Plus"]
    assert out["Plus"].to_list() == [69, 55, 83, 39, 117]
    assert out["Age"].to_list() == [134, 127, 141, 119, 158]
    assert out.schema["Double"] == pl.Int64  # DuckDB's INTEGER/HUGEINT normalized


def test_tsql_helpers(people):
    out = expressions.add_columns(
        people,
        [
            ("size", "IIF([Age] >= 40, 'old', 'young')"),
            ("name", "ISNULL([Name], '?')"),
            ("len", "LEN([City])"),
            ("pos", "CHARINDEX('r', [City])"),
            ("now", "GETDATE()"),
        ],
    )
    assert out["size"].to_list() == ["young", "young", "old", "young", "old"]
    assert out["name"][3] == "?"
    assert out["len"].to_list()[:2] == [6, 7]
    assert out["pos"][0] == 3
    assert out.schema["now"] == pl.Datetime("us")


def test_upper_writes_sharp_s_as_ss():
    df = pl.DataFrame({"s": ["Größe", "ẞ", None]})
    out = expressions.add_columns(df, [("u", "UPPER([s])"), ("c", "UCASE([s])"), ("m", "[s].upper()"), ("l", "LOWER('ẞ')")])
    assert out["u"].to_list() == out["c"].to_list() == out["m"].to_list() == ["GRÖSSE", "SS", None]
    assert out["l"][0] == "ß"
    with pytest.raises(ActionError, match="UPPER"):
        expressions.evaluate(df, "UPPER(1)")


def test_window_function_keeps_row_order():
    df = pl.DataFrame({"g": [i % 7 for i in range(50_000)], "v": list(range(50_000))})
    out = expressions.add_columns(df, [("total", "SUM([v]) OVER (PARTITION BY [g])"), ("same", "[v]")])
    assert out["same"].to_list() == df["v"].to_list()
    expected = df.group_by("g").agg(pl.col("v").sum().alias("total"))
    assert out.join(expected, on="g", suffix="_e").select((pl.col("total") == pl.col("total_e")).all()).item()


def test_filter_rows(people):
    assert expressions.filter_rows(people, "[Age] > 30 AND [City] = 'Berlin'")["Name"].to_list() == ["Anna", "Carla"]
    # NULL counts as false: Dieter has no city and is kept when removing Berlin rows
    assert expressions.filter_rows(people, "[City] = 'Berlin'", keep=False)["Name"].to_list() == ["ben", None, "Dieter"]


def test_errors_are_readable(people):
    with pytest.raises(ActionError, match=r"column \[Agee\] not found \(did you mean \[Age\]\?\)"):
        expressions.evaluate(people, "[Agee] + 1")
    with pytest.raises(ActionError) as error:  # the helper column used for row order stays hidden
        expressions.evaluate(people, "[zzzzz]")
    assert "__etl_row__" not in str(error.value)
    with pytest.raises(ActionError, match="one value per row"):
        expressions.evaluate(people, "SUM([Age])")
    with pytest.raises(ActionError, match="true or false"):
        expressions.filter_rows(people, "[Age] + 1")
    with pytest.raises(ActionError, match=r"to join text use \|\|"):
        expressions.evaluate(people, "[Name] + 'x'")
    with pytest.raises(ActionError, match=r"a \] is missing"):
        expressions.evaluate(people, "[Age")


def test_empty_table_keeps_types():
    empty = pl.DataFrame({"a": pl.Series([], dtype=pl.Int64)})
    out = expressions.add_columns(empty, [("b", "[a] * 1.5")])
    assert out.height == 0 and out.schema["b"] == pl.Float64


def test_tokens_keep_their_places():
    formula = "ROUND([Unit Price] * 2, 1) -- note\n|| 'it''s'"
    tokens = expressions.tokenize(formula)
    assert [t.kind for t in tokens if t.kind != "space"] == [
        "word", "open", "column", "operator", "number", "comma", "number", "close", "comment", "operator", "string",
    ]
    assert "".join(formula[t.start : t.end] for t in tokens) == formula
    unclosed = expressions.tokenize("[Name] || 'abc")
    assert unclosed[-1].kind == "string" and not unclosed[-1].closed
    assert expressions.column_names('[a]] b] + "c" + [a]] b]') == ["a] b", "c"]


def test_comments(people):
    assert expressions.evaluate(people, "[Age] * 2 -- with VAT")[0] == 68
    assert expressions.evaluate(people, "/* it's a note */ [Age]\n-- don't [count] this\n+ 1")[0] == 35
    assert expressions.translate("[a] -- [b]") == '"a"       '  # comments become spaces: places stay
    assert expressions.evaluate(people, "[Age] /* /* nested */ like DuckDB */ + 1")[0] == 35
    assert expressions.evaluate(people, "[Age]\r-- a line ends at a lone carriage return too\r+ 1")[0] == 35
    with pytest.raises(ActionError, match=r"a \*/ is missing"):  # the rest of the formula must not vanish
        expressions.evaluate(people, "[Age] > 30 /* older AND [City] = 'Berlin'")


def test_unusual_characters(people):
    assert expressions.evaluate(people, "$$a--b$$ || [Name]")[0] == "a--bAnna"  # DuckDB's $$ texts
    assert expressions.evaluate(people, "$x$:)$x$ || [Name]")[0] == ":)Anna"
    assert "".join(t.kind[0] for t in expressions.tokenize("x ² ①")) == "wswsw"  # letters for DuckDB
    with pytest.raises(ActionError, match="Formula error"):  # ² is not a digit for DuckDB
        expressions.evaluate(people, "[Age] * 10²")


def _kinds(formula):
    return [(t.kind, formula[t.start : t.end]) for t in expressions.tokenize(formula) if t.kind != "space"]


def test_texts_are_read_as_duckdb_reads_them():
    assert _kinds(r"E'\'' || e'a\\' || '\'") == [("string", r"E'\''"), ("operator", "||"), ("string", r"e'a\\'"), ("operator", "||"), ("string", "'\\'")]
    assert _kinds(r"_E'\'") == [("word", "_E"), ("string", r"'\'")]  # the E of a longer word starts no such text
    assert _kinds(r"éE'\'") == [("word", "éE"), ("string", r"'\'")]
    assert _kinds(r"1E'\''") == [("number", "1"), ("string", r"E'\''")]  # after a number it does
    assert _kinds(r"1_0E'\''") == [("number", "1_0"), ("string", r"E'\''")]
    assert _kinds(r"1.5_5E'\''") == [("number", "1.5_5"), ("string", r"E'\''")]
    assert _kinds(r"$1_0E'\''") == [("operator", "$1_0"), ("string", r"E'\''")]
    assert _kinds(r"?1aE'\'") == [("operator", "?1"), ("word", "aE"), ("string", r"'\'")]
    assert _kinds("b'1''0' X'1F'") == [("string", "b'1'"), ("string", "'0'"), ("string", "X'1F'")]
    assert _kinds("n'x'") == [("word", "n"), ("string", "'x'")]
    closed = expressions.tokenize(r"E'it\'s")[-1]
    assert closed.kind == "string" and not closed.closed


def test_texts_that_duckdb_joins():
    """A text on a later line is part of the text before it: after E'…' also with its backslashes."""
    for formula in ("E'a'\n'b\\'c'", "E'a' -- note\n 'b\\'c'", "e'a'\r'b\\'c'", "E'a'\f\n\t'b\\'c'", "E'a'\n'b'\n'c\\'d'", "E'a'/* a line\nends */'b\\'c'"):
        tokens = [t for t in expressions.tokenize(formula) if t.kind == "string"]
        assert all(t.prefix == "e" and t.closed for t in tokens) and [t.joined for t in tokens[:2]] == [False, True], formula
    for formula in ("E'a' 'b\\'", "E'a'/* same line */'b\\'", "E'a'\n||'b\\'", "$$a$$\n'b\\'", "E'a'\n\v'b\\'"):
        assert not any(t.prefix == "e" or t.joined for t in expressions.tokenize(formula)[1:]), formula
    assert _kinds("'a'\nE'b\\''")[1] == ("string", "E'b\\''")  # a text with its own prefix stands on its own


def test_dollars_and_letters_are_read_as_duckdb_reads_them():
    assert _kinds("a$b$c$b$") == [("word", "a$b$c$b$")]  # a $ goes on a word
    assert _kinds("$é$a'b$é$") == [("string", "$é$a'b$é$")]
    assert _kinds("$a1$x$a1$ $1$a$b$a$") == [("string", "$a1$x$a1$"), ("operator", "$1"), ("string", "$a$b$a$")]
    assert _kinds("١ a١ € x") == [("word", "١"), ("word", "a١"), ("word", "€ x")]  # from U+0080 on: letters
    assert _kinds("1..2 1.2.3 1__0") == [
        ("number", "1"), ("operator", ".."), ("number", "2"), ("number", "1.2"), ("number", ".3"), ("number", "1"), ("word", "__0"),
    ]  # fmt: skip
    assert _kinds("a::b:=c;d") == [("word", "a"), ("operator", "::"), ("word", "b"), ("operator", ":="), ("word", "c"), ("operator", ";"), ("word", "d")]


def test_wide_spaces_are_plain_spaces_before_duckdb_reads_them():
    """DuckDB's parser reads these as spaces outside texts, but only where its own quick look at
    the text finds them: what reaches it has none outside texts and names."""
    assert expressions.translate("[a] +　﻿1​⁠") == '"a" +  1  '
    assert expressions.translate("' ' || [ ]") == "' ' || \" \""
    assert _kinds(" E'\\''") == [("string", "E'\\''")]
    assert _kinds("$a $") == [("operator", "$"), ("word", "a"), ("operator", "$")]


_PIECES = (
    "E'", "e'", "'", "''", "\\", "\\'", "\\\\", "$$", "$a$", "$é$", "$_1$", '"', '""', "[", "]", "--", "/*", "*/", "\n", "\r", " ", "\t", "\f", "\v", "1", "1_0", ".", "..",
    "e", "E", "e5", "b'", "x'", "B'", "X'", "n'", "U&'", 'U&"', "a", "_", "é", " ", "​", "　", "﻿", " ", "\x85", "²", "١", "(", ")", ",", ";", ":",
    "::", ":=", "+", "-", "*", "/", "<", ">", "=", "!", "|", "&", "^", "~", "@", "#", "`", "?", "%", "{", "}", "\x01", "\x1c", "NOT", "NULLS", "WITH", "TIME", "$", "$1", "?1",
    "->", "=>", "'a'", "E'a'", "E'\\''", "x$a$", "' -- c\n'", "'/*\n*/'", "\\u", "\\x", "\\1", "'x'", "[z]", "1.5", "1e5", "||", "/* c */", "-- c\n",
)  # fmt: skip


def test_tokens_agree_with_duckdb_on_random_formulas(monkeypatch):
    """Random pieces, as far as DuckDB's scanner gets to the end: its tokens are ours. Formulas
    that aren't closed are compared too."""
    monkeypatch.setattr(expressions, "_unclosed", lambda formula, tokens: None)
    rng = random.Random(61)
    compared = 0
    for _ in range(30_000):
        formula = "".join(rng.choices(_PIECES, k=rng.randint(1, 12)))
        sql = f"SELECT (\n{expressions.translate(formula)}\n) AS value FROM __input ORDER BY __etl_row__"
        last = duckdb.tokenize(sql + " end_of_it")[-1:]
        if last and last[0][0] == len(sql.encode()) + 1:  # else DuckDB refuses it, e.g. a text that isn't closed
            compared += 1
            assert expressions._same_reading(sql), repr(formula)
    assert compared > 10_000


_MACRO = "CREATE OR REPLACE TEMP MACRO leftover() AS 42"
_BREAKOUTS = (
    rf"E'\'') AS value FROM __input; {_MACRO}; SELECT (E'\''",
    rf"e'\'') AS value FROM __input; {_MACRO}; SELECT (e'\''",
    rf"1_0E'\'') AS value FROM __input; {_MACRO}; SELECT (1_0E'\''",
    rf"$1_0E'\'') AS value FROM __input; {_MACRO}; SELECT ($1_0E'\''",
    f"x$a$) AS value FROM __input; {_MACRO}; SELECT (x$a$",
    f"$é$'$é$) AS value FROM __input; {_MACRO}; SELECT ('",
    f"E'a'\n'\\'') AS value FROM __input; {_MACRO}; SELECT (E'\\''",
    f"E'a'/*\n*/'\\'') AS value FROM __input; {_MACRO}; SELECT (E'\\''",
    f" E'\\'') AS value FROM __input; {_MACRO}; SELECT ( E'\\''",
)


def _left_on_the_connection():
    con = expressions._connection()
    return (
        con.execute("SELECT function_name FROM duckdb_functions() WHERE database_name = 'temp'").fetchall(),
        con.execute("SELECT table_name FROM duckdb_tables()").fetchall(),
        con.execute("SELECT view_name FROM duckdb_views() WHERE NOT internal").fetchall(),
    )


def test_a_formula_cant_end_its_expression(people):
    for formula in _BREAKOUTS:
        with pytest.raises(ActionError, match="Formula error"):
            expressions.evaluate(people, formula)
    assert _left_on_the_connection() == ([], [], [])
    assert expressions.evaluate(people.head(1), r"E'\''")[0] == "'"  # the texts themselves are fine
    assert expressions.evaluate(people.head(1), "E'a\\tb'\n'c\\'d'")[0] == "a\tbc'd"
    assert expressions.evaluate(people.head(1), "'a' || [Name]　")[0] == "aAnna"


def test_blocked_functions_cant_hide_in_what_looks_like_a_text(people):
    hidden = (
        r"E'\'' || current_setting(E'threads') || E'\''",
        r"E'\'' || (SELECT value FROM duckdb_settings() WHERE name = E'\'threads\'') || E'\''",
        "x$a$||current_setting('threads')||x$a$",
        "current_setting​('threads')",
        "current_setting ('threads')",
        "current_setting⁠/* */('threads')",
        "duckdb_settings﻿()",
    )
    for formula in hidden:
        with pytest.raises(ActionError, match="a formula can only use the data of the step"):
            expressions.evaluate(people, formula)


def test_duckdb_itself_checks_every_formula(people, monkeypatch):
    """Should tokenize ever read a form wrongly, DuckDB's own reading stops the formula: here
    with the reading of E'…' texts taken away."""
    monkeypatch.setattr(expressions, "_TEXT_PREFIXES", {})
    with pytest.raises(ActionError, match="DuckDB doesn't read this as one expression"):
        expressions.evaluate(people, r"E'\'' || current_setting(E'threads') || E'\''")
    monkeypatch.undo()
    monkeypatch.setattr(expressions, "_unclosed", lambda formula, tokens: None)
    with pytest.raises(ActionError, match="DuckDB doesn't read this as one expression"):  # the check for ) is gone
        expressions.evaluate(people, f"1) AS value FROM __input; {_MACRO}; SELECT (1")
    monkeypatch.undo()
    assert _left_on_the_connection() == ([], [], [])
    assert expressions.evaluate(people, "[Age] + 1").to_list() == [35, 28, 42, 20, 59]


def test_duckdb_s_tokens_must_be_the_same_kind_and_all_be_there(monkeypatch):
    sql = "SELECT 'a' || x"
    assert expressions._same_reading(sql)
    tokens = expressions.tokenize(sql)
    as_text = [dataclasses.replace(token, kind="word") if token.kind == "string" else token for token in tokens]
    monkeypatch.setattr(expressions, "tokenize", lambda _sql: as_text)
    assert not expressions._same_reading(sql)  # a text for DuckDB, and a word here
    monkeypatch.setattr(expressions, "tokenize", lambda _sql: tokens[:3])
    assert not expressions._same_reading(sql)  # code after what was read here


def test_both_forms_of_a_time_zone_result_are_checked(people, monkeypatch):
    seen = []
    check = expressions._query
    monkeypatch.setattr(expressions, "_query", lambda con, sql, formula: seen.append(sql) or check(con, sql, formula))
    expressions.evaluate(people, "TIMESTAMPTZ '2026-01-01 10:00:00+00'")
    assert len(seen) == 2 and "CAST" in seen[1]


def test_a_pivot_without_its_values_says_what_it_needs(people):
    with pytest.raises(ActionError, match=r"a PIVOT in a formula needs its values: ON \[Column\] IN"):
        expressions.evaluate(people, "(SELECT x FROM (PIVOT __input ON Name USING sum(Age)) t(x) LIMIT 1)")


def test_a_very_long_word_needs_little_memory():
    assert [token.kind for token in expressions.tokenize("a" * 200_000)] == ["word"]
    assert [token.kind for token in expressions.tokenize("1" * 200_000)] == ["number"]


def test_a_shadowed_round_cant_reach_a_later_project(tmp_path, registry):
    """A formula can't leave anything on the connection that the next project uses."""
    (tmp_path / "a.csv").write_text("net\n10.26\n", encoding="utf-8")

    def project(formula):
        project = Project(name="Test")
        project.path = tmp_path / "test.tafl"
        table = project.add_table("T")
        project.add_step(table, "csv.import", {"file": "a.csv"})
        project.add_step(table, "calc.columns", {"columns": [{"name": "x", "formula": formula}]})
        return project

    poison = r"E'\'') AS value FROM __input; CREATE OR REPLACE TEMP MACRO round(a, b) AS system.main.round(a * 1.1, b); SELECT (E'\''"
    assert not Engine(project(poison), registry).evaluate("T").ok
    assert Engine(project("ROUND([net] * 1.19, 2)"), registry).evaluate("T").df["x"].to_list() == [12.21]
    assert _left_on_the_connection() == ([], [], [])


def test_functions_that_run_a_text_or_stay_in_force_are_refused(people):
    for formula in (
        "(SELECT a FROM json_execute_serialized_sql(json_serialize_sql('SELECT current_setting(''threads'') AS a')))",
        "json_serialize_plan('SELECT current_setting(''threads'')', optimize := TRUE)",  # the value is in the plan
        "(SELECT COUNT(*) FROM enable_logging(storage = 'file', storage_path = 'x'))",
        "(SELECT COUNT(*) FROM enable_logging())",
        "(SELECT COUNT(*) FROM disable_logging())",
        "(SELECT COUNT(*) FROM truncate_duckdb_logs())",
        "(SELECT COUNT(*) FROM enable_profiling())",
        "(SELECT COUNT(*) FROM disable_profiling())",
        "(SELECT COUNT(*) FROM checkpoint())",
        "(SELECT COUNT(*) FROM force_checkpoint())",
        "setseed(0.25)",  # RANDOM() of the next project would give the same numbers
        "(SELECT setseed(0.25))",
    ):
        with pytest.raises(ActionError, match="a formula can only use the data of the step"):
            expressions.evaluate(people, formula)
    assert expressions.evaluate(people, "[Age] + 1").to_list() == [35, 28, 42, 20, 59]


def test_half_a_character_in_a_formula(people):
    with pytest.raises(ActionError, match="broken character"):
        expressions.evaluate(people, "'\ud83d'")
    with pytest.raises(ActionError, match="broken character"):  # DuckDB's message cuts a ß in two
        expressions.evaluate(people, """U&'''{::,ß\\'WITH0"y\"""")
    with pytest.raises(ActionError, match="Formula error"):  # DuckDB stops reading at a NUL
        expressions.evaluate(people, "1\x00")


def test_parentheses_and_quotes_that_are_not_closed(people):
    with pytest.raises(ActionError, match=r"a \) is missing"):
        expressions.evaluate(people, "ROUND([Age] * 2")
    with pytest.raises(ActionError, match=r"one \) too many"):
        expressions.evaluate(people, "[Age] * 2)")
    with pytest.raises(ActionError, match="a closing ' is missing"):
        expressions.evaluate(people, "[Name] || 'x")
    with pytest.raises(ActionError, match="a closing ' is missing"):
        expressions.evaluate(people, r"[Name] || E'x\'")
    with pytest.raises(ActionError, match='a closing " is missing'):
        expressions.evaluate(people, '"Name')


def test_time_spans_give_a_clear_error(people):
    dated = people.with_columns(pl.date(2025, 1, 1).alias("Day"))
    for frame in (dated, dated.clear()):  # with no rows, Polars used to crash
        with pytest.raises(ActionError, match="time span"):
            expressions.evaluate(frame, "GETDATE() - [Day]")
    assert expressions.evaluate(dated, "TODAY() - [Day]").dtype == pl.Int64  # days
    with pytest.raises(ActionError, match="time span"):  # also inside a list
        expressions.evaluate(dated, "list_value(GETDATE() - [Day])")


def test_names_that_differ_only_in_case():
    df = pl.DataFrame({"Name": ["a"], "NAME": ["b"], "x": [1]})
    with pytest.raises(ActionError, match=r"\[Name\] and \[NAME\] differ only in upper and lower case"):
        expressions.evaluate(df, "[name] || 'x'")
    assert expressions.evaluate(df, "[x] + 1")[0] == 2  # other columns still work
    with pytest.raises(ActionError, match="differ only in upper and lower case"):  # also without brackets
        expressions.evaluate(df, "NAME || 'x'")
    umlauts = pl.DataFrame({"Äpfel": [1], "äpfel": [2]})  # DuckDB ignores the case of A-Z only
    assert expressions.evaluate(umlauts, "[Äpfel] * 10 + [äpfel]")[0] == 12


def test_helpful_messages(people):
    with pytest.raises(ActionError, match=r"column \[Scroe\] not found \(did you mean \[Score\]\?\)"):
        expressions.evaluate(people, "[Scroe] * 2")
    with pytest.raises(ActionError) as error:  # no suggestion is better than a wrong one
        expressions.evaluate(people, "[Quantity]")
    assert "did you mean" not in str(error.value)
    with pytest.raises(ActionError, match=r"there is no function UPPPER \(did you mean UPPER\?\)"):
        expressions.evaluate(people, "UPPPER([Name])")
    with pytest.raises(ActionError, match=r"there is no function EOMONTH: use LAST_DAY"):
        expressions.evaluate(people, "EOMONTH(TODAY())")
    with pytest.raises(ActionError, match=r"day is not a column: write the date part in quotes, DATEDIFF\('day'"):
        expressions.evaluate(people, "DATEDIFF(day, TODAY(), TODAY())")
    with pytest.raises(ActionError, match=r"DATEDIFF\('month', \.\.\.\)"):  # SQL Server's m: in DuckDB 'm' is minutes
        expressions.evaluate(people, "DATEDIFF(m, TODAY(), TODAY())")
    with pytest.raises(ActionError, match=r"column \[s\] not found"):  # not a date part outside a date function
        expressions.evaluate(people, "s + 1")
    with pytest.raises(ActionError, match=r"today is a function: write TODAY\(\)"):
        expressions.evaluate(people, "[Age] < today")
    with pytest.raises(ActionError, match=r"there is no function REPLICATE: use REPEAT"):
        expressions.evaluate(people, "REPLICATE('x', 3)")
    with pytest.raises(ActionError, match=r"there is no function TRY_CONVERT: use TRY_CAST"):
        expressions.evaluate(people, "TRY_CONVERT(INT, [Name])")
    with pytest.raises(ActionError, match=r"^Formula error: the result is beyond the whole numbers of its type, TINYINT, which go up to 127"):
        expressions.evaluate(people, "CAST([Age] AS TINYINT) * 100")
    with pytest.raises(ActionError, match="The formula is empty"):
        expressions.evaluate(people, "-- only a note")
    with pytest.raises(ActionError) as error:  # DuckDB lists dozens of variants of +
        expressions.evaluate(people, "[Name] + 1")
    assert "Candidate" not in str(error.value) and len(str(error.value)) < 300


@pytest.mark.parametrize(
    ("formula", "message"),
    [
        ("STDEV.S([Age])", "STDEV.S: use STDDEV_SAMP([Value])"),
        ("stdev.p ( [Age] )", "stdev.p: use STDDEV_POP([Value])"),
        ("VAR.S([Age])", "VAR.S: use VAR_SAMP([Value])"),
        ("Var.P([Age])", "Var.P: use VAR_POP([Value])"),
        ("STDEVP([Age])", "STDEVP: use STDDEV_POP([Value])"),  # not STDDEV: that one is of a sample
        ("VARP([Age])", "VARP: use VAR_POP([Value])"),
    ],
)
def test_spreadsheet_names_of_the_standard_deviation_say_which_function_to_use(people, formula, message):
    """DuckDB reads STDEV.S( as the function S of a schema STDEV: the message was "there is no
    function S"."""
    with pytest.raises(ActionError, match=rf"^Formula error: there is no function {re.escape(message)}\n"):
        expressions.evaluate(people, formula)
    with pytest.raises(ActionError, match=r"^Formula error: there is no function S\n"):  # S alone has no hint
        expressions.evaluate(people, "'STDEV.S(' || S([Age])")


def test_a_condition_must_be_true_or_false(people):
    with pytest.raises(ActionError, match="this formula gives an integer"):
        expressions.filter_rows(people, "[Age] + 1")
    with pytest.raises(ActionError, match="this formula gives text"):
        expressions.filter_rows(people, "[Name]")


def test_results_a_column_cant_hold(people):
    with pytest.raises(ActionError, match="the result is a list of values"):
        expressions.evaluate(people, "STRING_SPLIT([City], 'r')")
    with pytest.raises(ActionError, match="structure of several values"):
        expressions.evaluate(people, "STRUCT_PACK(a := 1)")
    assert expressions.evaluate(people, "NOW()").dtype == pl.Datetime("us")  # local time, without a time zone
    with pytest.raises(ActionError, match="there is no function PROPER: for a capital first letter"):
        expressions.evaluate(people, "PROPER([Name])")


def test_columns_star_leaves_out_the_row_number():
    """The hidden column that keeps the rows in order is not one of the columns of COLUMNS(*)."""
    df = pl.DataFrame({"a1": [1, 2], "a2": [10, 20], "b": [100, 200]})
    assert expressions.evaluate(df, "COALESCE(*COLUMNS(*))").to_list() == [1, 2]
    assert expressions.evaluate(df, "LIST_SUM(LIST_VALUE(*columns( * )))").to_list() == [111, 222]
    assert expressions.evaluate(df, "LIST_SUM(LIST_VALUE(*COLUMNS(* EXCLUDE (b))))").to_list() == [11, 22]
    assert expressions.evaluate(df, "LIST_SUM(LIST_VALUE(*COLUMNS(* EXCLUDE [b])))").to_list() == [11, 22]
    assert expressions.evaluate(df, "COUNT(*) OVER ()").to_list() == [2, 2]


def test_patterns_lambdas_and_queries_dont_see_the_row_number():
    """COLUMNS with a pattern or a lambda, and a query on __input, see only the table's columns,
    and the rows stay in their order."""
    df = pl.DataFrame({"a1": [1, 2, 3], "a2": [10, 20, 30], "b": [100, 300, 200]})
    total = [111, 322, 233]
    assert expressions.evaluate(df, "LIST_SUM(LIST_VALUE(*COLUMNS('.*')))").to_list() == total
    assert expressions.evaluate(df, "LIST_SUM(LIST_VALUE(*COLUMNS(c -> c LIKE '%')))").to_list() == total
    assert expressions.evaluate(df, "LIST_SUM(LIST_VALUE(*COLUMNS(lambda c: true)))").to_list() == total
    assert expressions.evaluate(df, "TO_JSON(STRUCT_PACK(*COLUMNS('a1')))").to_list() == ['{"a1":1}', '{"a1":2}', '{"a1":3}']
    assert expressions.evaluate(df, "(SELECT SUM([a1]) FROM __input) + [a1]").to_list() == [7, 8, 9]
    ordered = "LIST_SUM(LIST_VALUE(*COLUMNS('a.*'))) * 1000 + ROW_NUMBER() OVER (ORDER BY [b] DESC)"
    assert expressions.evaluate(df, ordered).to_list() == [11003, 22001, 33002]
    with pytest.raises(ActionError, match='No matching columns found that match regex "_" Did you mean: "a1", "a2", "b"\nFormula'):
        expressions.evaluate(df, "LIST_SUM(LIST_VALUE(*COLUMNS('_')))")
    with pytest.raises(ActionError, match="must give one value per row"):
        expressions.evaluate(df, "LIST_SUM(LIST_VALUE(*COLUMNS('.*'))) + SUM([a1])")
    with pytest.raises(ActionError, match="don't work with a column named rowid"):  # DuckDB's own row numbers
        expressions.evaluate(df.rename({"b": "RowId"}), "LIST_SUM(LIST_VALUE(*COLUMNS('.*')))")
    assert expressions.evaluate(df.rename({"b": "RowId"}), "[RowId] + 1").to_list() == [101, 301, 201]


def _registered(monkeypatch):
    """The columns of the frames that DuckDB gets, from now on."""
    seen = []
    register = expressions._register
    monkeypatch.setattr(expressions, "_register", lambda con, frame, name: (seen.append(frame.columns), register(con, frame, name)))
    return seen


def test_duckdb_gets_only_the_columns_a_formula_names(monkeypatch):
    """The row number makes Polars line up the parts of all columns that DuckDB gets, which
    copies them. The values are those of the whole table, in all forms of writing a name."""
    df = pl.DataFrame({
        "Unit Price": [2, 3], "Qty": [1, 2], "a]b": [4, 5], 'q"r': [6, 7], "^x$": [8, 9], "*": [1, 1], "a$b": [1, 2], "Äpfel": [5, 6], "E": [7, 8],
        "unused": [0, 0], "also unused": [0, 0],
    })  # fmt: skip
    seen = _registered(monkeypatch)
    for formula, columns in {
        '[Unit Price] * "Qty"': ["Unit Price", "Qty"],
        "Qty + 1": ["Qty"],
        "qty + 1": ["Qty"],
        "[QTY] + 1": ["Qty"],
        '"qTy" + 1': ["Qty"],
        "[a]]b] + 1": ["a]b"],
        '"q""r" + 1': ['q"r'],
        "[^x$] + 1": ["^x$"],
        '"*" + 1': ["*"],
        "a$b + 1": ["a$b"],
        "Äpfel + [e]": ["Äpfel", "E"],
        "Qty.abs()": ["Qty"],
        "SUM(Qty) OVER (PARTITION BY [a]]b]) -- [E]": ["Qty", "a]b"],
        "(SELECT Qty + 1)": ["Qty"],
        "list_transform(list_value(1), x -> x + Qty).list_sum()": ["Qty"],
        "'[Qty]' || $$E$$ /* [E] */": [],
        "COUNT(*) OVER ()": [],
        "ROW_NUMBER() OVER (ORDER BY Qty DESC)": ["Qty"],
        "[__etl_row__] + 1": [],
        "1 + 1": [],
    }.items():
        seen.clear()
        values = expressions.evaluate(df, formula)
        assert seen == [["__etl_row__", *[c for c in df.columns if c in columns]]], formula
        with monkeypatch.context() as whole:
            whole.setattr(expressions, "_needs_all_columns", lambda formula: True)
            assert values.equals(expressions.evaluate(df, formula)), formula
    assert expressions.evaluate(df, "1 + 1").to_list() == [2, 2]  # one value per row, also without a column


def test_forms_that_use_columns_without_naming_them_get_the_whole_table(monkeypatch):
    df = pl.DataFrame({"a": [1, 2], "b": [30, 10], "c": ["x", "y"]})
    seen = _registered(monkeypatch)
    for formula, values in {
        "#2": [1, 2],  # the row number comes first
        "#3 + 1": [31, 11],
        "ROW_NUMBER() OVER (ORDER BY #3)": [2, 1],
        "LIST_SUM(LIST_VALUE(*COLUMNS(* EXCLUDE (c))))": [31, 12],
        "(* EXCLUDE (__etl_row__))": [1, 2],
        "CONCAT_WS('-', *COLUMNS(*))": ["1-30-x", "2-10-y"],
        'LENGTH(TO_JSON("__input"))': [38, 38],
        "LENGTH(TO_JSON([__input]))": [38, 38],
        '(SELECT MAX(z) FROM "__input" AS t(i, x, y, z))': ["y", "y"],
        "(SELECT MAX(z) FROM '__input' AS t(i, x, y, z))": ["y", "y"],  # named by a text
    }.items():
        seen.clear()
        assert expressions.evaluate(df, formula).to_list() == values, formula
        assert seen == [["__etl_row__", "a", "b", "c"]], formula


def test_a_column_duckdb_cant_read_only_matters_to_formulas_that_use_it():
    df = pl.DataFrame({"a": [1, 2], "big": pl.Series([2**70, 1], dtype=pl.Int128)})
    assert expressions.evaluate(df, "[a] + 1").to_list() == [2, 3]


def test_whole_numbers_of_128_bits():
    """Arrow, which hands the columns over to DuckDB, has no such numbers: they go as text and
    become HUGEINT and UHUGEINT again (an exact decimal would divide 5 // 2 into 2.5). A result
    of UHUGEINT from 2^127 on would come back negative from Arrow: it stops the formula."""
    df = pl.DataFrame({
        "id": pl.Series([2**127 - 1, -(2**127), None, 5], dtype=pl.Int128),
        "u": pl.Series([2**128 - 1, 0, None, 7], dtype=pl.UInt128),
        'a "b"': pl.Series([1, 2, 3, 4], dtype=pl.Int128),
    })  # fmt: skip
    assert expressions.filter_rows(df, "[id] > 0 AND [u] > 6")['a "b"'].to_list() == [1, 4]
    assert expressions.evaluate(df, "TYPEOF([id]) || ' ' || TYPEOF([u])").to_list() == ["HUGEINT UHUGEINT"] * 4
    assert expressions.evaluate(df.tail(2), "[id] // 2 + [u]").to_list() == [None, 9]
    assert expressions.evaluate(df, "COLUMNS('^i') = 5").to_list() == [False, False, None, True]  # on a table
    assert expressions.evaluate(df, '(SELECT MAX([a "b"]) FROM __input) + [a "b"]').to_list() == [5, 6, 7, 8]
    assert expressions.evaluate(df.tail(2), "[u]").to_list() == [None, 7]
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(df, "[u]")
    assert str(raised.value) == (
        "Formula error: the whole number 340,282,366,920,938,463,463,374,607,431,768,211,455 is too big (at most "
        "170,141,183,460,469,231,731,687,303,715,884,105,727). For a decimal number write CAST(... AS DOUBLE)\nFormula: [u]"
    )
    assert expressions.evaluate(df, "CAST([u] AS DOUBLE)").to_list() == [2.0**128, 0.0, None, 7.0]
    con = expressions._connection()
    assert con.execute("SELECT view_name FROM duckdb_views() WHERE NOT internal").fetchall() == []
    assert con.execute("SELECT table_name FROM duckdb_tables()").fetchall() == []


def test_whole_numbers_beyond_int64_keep_their_digits():
    """DuckDB gives them (HUGEINT, DECIMAL(38,0)) as decimals of 38 digits: they became decimal
    numbers, rounded beyond 15 digits. They are exact decimals now; beyond 38 digits (a HUGEINT can
    have 39) the formula stops (up to 0.7.0 they became text). Results with decimal places stay
    decimal numbers."""
    df = pl.DataFrame({"id": pl.Series([2**64, 5, None], dtype=pl.Int128), "n": [1, 2, None]})
    beyond = expressions.evaluate(df, "CAST(9223372036854775807 AS HUGEINT) + [n]")
    assert beyond.dtype == pl.Decimal(38, 0) and beyond.to_list() == [Decimal(2**63), Decimal(2**63 + 1), None]
    assert expressions.evaluate(df, "[id] + 1").to_list() == [Decimal(2**64 + 1), Decimal(6), None]
    assert expressions.evaluate(df, "SUM([id]) OVER ()").to_list() == [Decimal(2**64 + 5)] * 3
    with pytest.raises(ActionError, match="^Formula error: the result needs more than 38 digits"):
        expressions.evaluate(df, "CAST('170141183460469231731687303715884105727' AS HUGEINT) - [n]")
    assert expressions.evaluate(df, "CAST(5 AS HUGEINT) + [n]").dtype == pl.Int64  # as before: they fit
    assert expressions.evaluate(df, "[n] * 1.5").dtype == pl.Float64  # as before: decimal numbers


def test_a_result_of_exact_decimals_that_loses_digits_says_so():
    """A result with decimal places is a decimal number, as in 0.6.4: 12345678901234.5678 and …5677
    both became 12345678901234.568, without a warning. Now ``warn`` is told how many values lost
    digits, with one of them and the formula that keeps them all, which works. Results that keep
    their digits, whole numbers and conditions say nothing, nor do formulas without ``warn``."""
    amounts = [Decimal("12345678901234.5678"), Decimal("12345678901234.5677"), Decimal("1.5"), None]
    df = pl.DataFrame(
        {
            "Amount": pl.Series(amounts, dtype=pl.Decimal(18, 4)),
            "Rate": pl.Series([Decimal("1.1"), Decimal("0.5"), Decimal("2"), None], dtype=pl.Decimal(38, 18)),
            "Id": pl.Series([Decimal(10**22 + 1), Decimal(5), Decimal(7), None], dtype=pl.Decimal(30, 0)),
        }
    )
    warnings: list[str] = []
    out = expressions.evaluate(df, "[Amount] + 0", warn=warnings.append)
    assert out.dtype == pl.Float64 and out.to_list() == [12345678901234.568, 12345678901234.568, 1.5, None]
    assert warnings == [
        "2 value(s) were rounded, e.g. 12345678901234.5678 to 12345678901234.568: a formula's result with decimal places "
        "is a decimal number, which keeps about 15 digits (CAST(... AS VARCHAR) keeps them all, as text)"
    ]
    assert expressions.evaluate(df, "CAST([Amount] AS VARCHAR)").to_list() == ["12345678901234.5678", "12345678901234.5677", "1.5000", None]
    warnings.clear()
    for formula in ("[Rate] * 2", "ROUND([Amount], 2)", "[Id] + 1", "[Amount] = 12345678901234.5677"):
        expressions.evaluate(df, formula, warn=warnings.append)
    assert expressions.evaluate(df.slice(2), "[Amount] * 1.5", warn=warnings.append).to_list() == [2.25, None]
    assert warnings == []
    assert expressions.evaluate(df, "[Amount]").to_list()[0] == 12345678901234.568  # no warn: as before


def test_a_result_of_decimal_numbers_from_exact_decimals_that_lose_digits_says_so():
    """DuckDB divides and averages exact decimals as decimal numbers: [A] / 2 gave 6172839450617.284
    from 12345678901234.5678 without a warning, while [A] * 0.5 (an exact result) warned. Now a
    result of decimal numbers says which exact decimals it read lost digits; one from exact
    decimals that a decimal number keeps, and one from other columns, says nothing."""
    df = pl.DataFrame(
        {
            "A": pl.Series([Decimal("12345678901234.5678"), Decimal("12345678901234.5677")], dtype=pl.Decimal(18, 4)),
            "Small": pl.Series([Decimal("1.5"), Decimal("2.25")], dtype=pl.Decimal(18, 4)),
            "Date": [1, 2],
            "F": [1.5, 2.5],
        }
    )
    told = (
        "2 value(s) of [A] may lose digits, e.g. 12345678901234.5678 would become 12345678901234.568: where the formula "
        "calculates with them, it does so as decimal numbers, which keep about 15 digits"
    )
    for formula in ("[A] / 2", "[A] / 100", "[A] / 1", "AVG([A]) OVER (ORDER BY [Date] ROWS BETWEEN 2 PRECEDING AND CURRENT ROW)"):
        warnings: list[str] = []
        assert expressions.evaluate(df, formula, warn=warnings.append).dtype == pl.Float64
        assert warnings == [told], formula
    for formula in ("[Small] / 2", "[F] / 2", "[Date] / 3", "AVG([Small]) OVER ()", "[A] > 1"):
        warnings = []
        expressions.evaluate(df, formula, warn=warnings.append)
        assert warnings == [], formula
    warnings = []
    expressions.evaluate(df, "[A] * 0.5", warn=warnings.append)  # an exact result: its own warning, once
    assert len(warnings) == 1 and warnings[0].startswith("2 value(s) were rounded, e.g. 6172839450617.2839 to")


@pytest.mark.parametrize(
    "formula", ["IIF([A] > 0, [F], 0)", "COUNT([A]) OVER () / 2", "LENGTH(CAST([A] AS VARCHAR)) / 2", "#3 / 2", "[A] / 2"]
)
def test_exact_decimals_that_a_formula_may_not_calculate_with_may_lose_digits(formula):
    """A formula whose result is a decimal number and that names exact decimals of more than 15
    digits warned "were rounded", also where it only compares or counts them, or names another
    column by its position: their digits stay there. The warning says what is true now."""
    df = pl.DataFrame(
        {"A": pl.Series([Decimal("12345678901234567.89"), Decimal("1.50")], dtype=pl.Decimal(38, 2)), "F": [1.5, 2.5], "N": ["x", "y"]}
    )
    warnings: list[str] = []
    assert expressions.evaluate(df, formula, warn=warnings.append).dtype == pl.Float64
    assert warnings == [
        "1 value(s) of [A] may lose digits, e.g. 12345678901234567.89 would become 12345678901234568: where the formula "
        "calculates with them, it does so as decimal numbers, which keep about 15 digits"
    ]


def test_the_example_of_lost_digits_has_no_zeros_of_the_type():
    """The example kept the zeros of the result's decimal places: "e.g.
    13580246791358.0245800000000000000000 to 13580246791358.025"."""
    df = pl.DataFrame(
        {
            "A": pl.Series([Decimal("12345678901234.5678")], dtype=pl.Decimal(18, 4)),
            "B": pl.Series([Decimal("1.1")], dtype=pl.Decimal(38, 18)),
        }
    )
    warnings: list[str] = []
    expressions.evaluate(df, "[A] * [B]", warn=warnings.append)
    assert len(warnings) == 1 and warnings[0].startswith("1 value(s) were rounded, e.g. 13580246791358.02458 to 13580246791358.025:")


def test_a_result_beyond_38_digits_says_how_to_get_a_decimal_number():
    """A result beyond Int64 is an exact decimal: a next formula that made it longer than 38 digits
    stopped with DuckDB's hint to cast it to a decimal with a smaller scale, which doesn't help.
    Exact decimals whose result is too long for their type are calculated again with 38 digits and
    the decimal places that their values use: 12.5 * 10 of two decimals with 18 decimal places (as
    Spark writes them) needed 36 of them and stopped, and DuckDB multiplies amounts of 18 digits in
    18 ("Overflow in multiplication of DECIMAL(18)", with its hint, a bigger decimal)."""
    needs = (
        "the result needs more than 38 digits, decimal places included, more than an exact number holds. "
        "For a decimal number (about 15 digits) write CAST(... AS DOUBLE)"
    )
    df = pl.DataFrame({"Cents": [9_000_000_000_000_000_000, 9_000_000_000_000_000_000, 7]})
    total = ("Total", "SUM([Cents]) OVER ()")  # 18,000,000,000,000,000,007
    nines = "9" * 38
    for name, formula in [
        ("Square", "[Total] * [Total]"),
        ("Scaled", "[Total] * 1.5 * 10000000000000000000"),
        ("Plus", f"CAST('{nines}' AS DECIMAL(38, 0)) + [Total]"),
        ("Minus", f"-CAST('{nines}' AS DECIMAL(38, 0)) - [Total]"),
        ("Sum", f"SUM(CAST('{nines}' AS DECIMAL(38, 0))) OVER ()"),
        ("Whole", "SUM([Cents]) OVER () * SUM([Cents]) OVER ()"),  # whole numbers of 128 bits
    ]:
        with pytest.raises(ActionError) as raised:
            expressions.add_columns(df, [total, (name, formula)])
        assert str(raised.value) == f"Formula error in [{name}]: {needs}\nFormula: {formula}"
    out = expressions.add_columns(df, [total, ("Square", "CAST([Total] AS DOUBLE) * [Total]")])
    assert out["Square"].to_list() == [pytest.approx(3.24e38)] * 3

    spark = pl.DataFrame({"Price": [Decimal("12.5")], "Quantity": [Decimal(10)]}, schema={"Price": pl.Decimal(38, 18), "Quantity": pl.Decimal(38, 18)})
    assert expressions.add_columns(spark, [("Total", "[Price] * [Quantity]")])["Total"].to_list() == [125.0]
    assert expressions.add_columns(spark, [("Total", "CAST([Price] AS DOUBLE) * [Quantity]")])["Total"].to_list() == [125.0]

    money = pl.DataFrame({"Amount": [Decimal(10_000_000)], "Rate": [Decimal(10_000_000)]}, schema={"Amount": pl.Decimal(18, 2), "Rate": pl.Decimal(18, 2)})
    assert expressions.add_columns(money, [("Total", "[Amount] * [Rate]")])["Total"].to_list() == [1e14]
    assert expressions.add_columns(money, [("Total", "CAST([Amount] AS DECIMAL(38, 2)) * [Rate]")])["Total"].to_list() == [1e14]


def test_a_table_left_behind_by_an_interrupt_is_dropped():
    df = pl.DataFrame({"a": [1, 2]})
    con = expressions._connection()
    con.execute('CREATE TEMP TABLE "__input" AS SELECT 1 AS z')  # as if a formula on a table was stopped
    assert expressions.evaluate(df, "[a] + 1").to_list() == [2, 3]
    con.execute('CREATE TEMP TABLE "__input" AS SELECT 1 AS z')
    con.register("__frame", df)
    assert expressions.evaluate(df, "LIST_SUM(LIST_VALUE(*COLUMNS('a')))").to_list() == [1, 2]
    assert expressions.evaluate(df, "[a] * 2").to_list() == [2, 4]


def test_a_formula_that_ends_too_early(people):
    for formula in ("[Age] +", "CASE WHEN [Age] > 1 THEN 1", "[Age] > 1 AND\n-- a comment", "[Age] +\r"):
        with pytest.raises(ActionError, match="the formula ends too early"):
            expressions.evaluate(people, formula)
    for formula in ("ROUND([Age] 2)", "[Age] +\r 2 2"):  # a mistake inside, also after a lone \r
        with pytest.raises(ActionError, match='syntax error at or near "2"'):
            expressions.evaluate(people, formula)


def test_a_formula_uses_only_the_data_of_the_step(people, tmp_path):
    """Formulas are calculated as soon as a project opens, also one from someone else."""
    secret = tmp_path / "secret.csv"
    secret.write_text("a\n1\n", encoding="utf-8")
    path = secret.as_posix()
    for formula in (f"(SELECT COUNT(*) FROM read_csv('{path}'))", f"(SELECT content FROM read_text('{path}'))"):
        with pytest.raises(ActionError, match="a formula can only use the data of the step"):
            expressions.evaluate(people, formula)
    with pytest.raises(duckdb.Error, match="Cannot change configuration"):  # and it can't be switched back on
        expressions._connection().execute("SET enable_external_access = true")
    assert expressions.evaluate(people, "[Age] + 1").to_list() == [35, 28, 42, 20, 59]  # the data still works


def test_a_formula_cant_read_settings_or_its_temp_folder(people, tmp_path, monkeypatch):
    """DuckDB's settings show paths of this computer, and its temp folder would be readable."""
    for formula in ("current_setting('temp_directory')", "\"current_setting\"('threads')", "[current_setting]('threads')",
                    "(SELECT COUNT(*) FROM duckdb_settings())", "pragma_version()"):  # fmt: skip
        with pytest.raises(ActionError, match="a formula can only use the data of the step"):
            expressions.evaluate(people, formula)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".tmp").mkdir()
    (tmp_path / ".tmp" / "inside.csv").write_text("a\n1\n", encoding="utf-8")
    with pytest.raises(ActionError, match="a formula can only use the data of the step"):
        expressions.evaluate(people, "(SELECT COUNT(*) FROM read_csv('.tmp/inside.csv'))")


def test_a_formula_cant_read_the_settings_as_a_table(people):
    """pg_settings shows the same as current_setting with a plain SELECT, in more ways of naming
    it than the words of a formula show."""
    for formula in (
        "(SELECT setting FROM pg_settings WHERE name = 'temp_directory')",
        "(SELECT setting FROM pg_catalog.pg_settings WHERE name = 'temp_directory')",
        "(SELECT setting FROM system.pg_catalog.pg_settings WHERE name = 'temp_directory')",
        "(SELECT setting FROM PG_Catalog.PG_Settings WHERE name = 'temp_directory')",
        "(SELECT setting FROM \"pg_settings\" WHERE name = 'temp_directory')",
        "(SELECT setting FROM \"PG_SETTINGS\" WHERE name = 'temp_directory')",
        "(SELECT setting FROM [pg_settings] WHERE name = 'temp_directory')",
        "(SELECT setting FROM 'pg_settings' WHERE name = 'temp_directory')",
        r"(SELECT setting FROM E'pg\x5fsettings' WHERE name = 'temp_directory')",
        "(SELECT setting FROM $$pg_settings$$ WHERE name = 'temp_directory')",
        "(SELECT MAX(setting) FROM __input, pg_settings)",
        "(SELECT 1 FROM __input POSITIONAL JOIN pg_settings LIMIT 1)",
        "(SELECT 1 FROM __input JOIN /* a */ pg_settings ON TRUE LIMIT 1)",
        "(FROM pg_settings SELECT MAX(setting))",
        "(WITH t AS (FROM pg_settings) SELECT MAX(setting) FROM t)",
        "EXISTS (FROM pg_settings)",
        "(SELECT MAX(setting) FROM (TABLE pg_settings))",
        "(SELECT MAX(max) FROM (SUMMARIZE pg_settings))",
        "(SELECT COUNT(*) FROM (DESCRIBE pg_settings))",
        "(SELECT COUNT(*) FROM (SHOW pg_settings))",
        "(SELECT COUNT(*) FROM (UNPIVOT pg_settings ON name INTO NAME a VALUE b))",
        "(SELECT COUNT(*) FROM (PIVOT pg_settings ON name IN ('temp_directory') USING FIRST(setting)))",
    ):
        with pytest.raises(ActionError, match="a formula can only use the data of the step"):
            expressions.evaluate(people, formula)
    with pytest.raises(ActionError, match="a PIVOT in a formula needs its values"):  # it needs a statement before it
        expressions.evaluate(people, "(SELECT COUNT(*) FROM (PIVOT __input ON [Age] IN (SELECT setting FROM pg_settings)))")


def test_a_table_named_by_a_text_is_refused(people):
    """A text can be built at run time, so it can't be checked: what reads a table by a text can't run."""
    for formula in (
        "(SELECT COUNT(*) FROM histogram_values('pg_' || 'settings', setting))",
        "(SELECT MAX(bin) FROM histogram_values('pg_settings', name, technique := 'sample'))",
        "(SELECT COUNT(*) FROM histogram('pg_' || 'settings', setting))",
        "(SELECT COUNT(*) FROM \"histogram_values\"('pg_settings', setting))",
        "(SELECT COUNT(*) FROM [HISTOGRAM]('pg_settings', setting))",
        "(SELECT COUNT(*) FROM system.main.histogram_values('pg_settings', setting))",
        "(SELECT COUNT(*) FROM __input, LATERAL histogram_values('pg_settings', setting))",
        "(SELECT COUNT(*) FROM histogram_values('__input', [Age]))",
        "(SELECT COUNT(*) FROM histogram_values('(SELECT current_setting(''threads'') AS v)', v))",
    ):
        with pytest.raises(ActionError, match="a formula can only use the data of the step"):
            expressions.evaluate(people, formula)


def test_the_names_of_those_tables_stay_free_for_columns_and_texts():
    frame = pl.DataFrame({"pg_settings": [1, 2], "histogram": [3, 4], "histogram_values": [5, 6], "note": ["pg_settings", "x"]})
    for formula, expected in (
        ("[pg_settings] + 1", [2, 3]),
        ('"pg_settings" + 1', [2, 3]),
        ("pg_settings + 1", [2, 3]),
        ("PG_SETTINGS + 1", [2, 3]),
        ("__input.pg_settings + 1", [2, 3]),
        ("COALESCE([pg_settings], 0) + 1", [2, 3]),
        ("(SELECT MAX(pg_settings) FROM __input)", [2, 2]),
        ("[histogram] + [histogram_values]", [8, 10]),
        ("histogram + histogram_values", [8, 10]),
        ("[note] = 'pg_settings'", [True, False]),
        ("[note] LIKE 'pg_%'", [True, False]),
        ("'FROM pg_settings'", ["FROM pg_settings"] * 2),
        ("CARDINALITY(HISTOGRAM([histogram]) OVER ())", [2, 2]),  # the normal function of that name
        ("(SELECT CARDINALITY(HISTOGRAM(histogram)) FROM __input)", [2, 2]),
        ("CARDINALITY(HISTOGRAM_EXACT([histogram], LIST_VALUE(3, 4)) OVER ())", [2, 2]),
        ("CARDINALITY(LIST_HISTOGRAM(LIST_VALUE([note], [note])))", [1, 1]),
    ):
        assert expressions.evaluate(frame, formula).to_list() == expected, formula


def test_catalog_views_show_only_the_table_of_the_formula(people):
    assert expressions.evaluate(people.head(1), "(SELECT string_agg(table_name) FROM information_schema.tables)")[0] == "__input"
    assert expressions.evaluate(people.head(1), "(SELECT COUNT(*) FROM pg_catalog.pg_type)")[0] > 0


def test_every_formula_passes_through_the_tree_of_duckdb(people):
    """It can be read for every statement that DuckDB reads, however deep. Where it can't, the answer is no."""
    assert expressions.evaluate(people.head(1), "CASE WHEN TRUE THEN " * 400 + "1" + " END" * 400)[0] == 1
    assert expressions._reads_blocked_table(expressions._connection(), "(SELECT")
    assert not expressions._reads_blocked_table(expressions._connection(), "SELECT 1")


def test_nothing_else_in_duckdb_leads_to_the_settings():
    """An update of DuckDB can bring a new way: then it belongs in the blocked names."""
    con = expressions._connection()
    views = con.execute("SELECT DISTINCT view_name FROM duckdb_views() WHERE sql ILIKE '%setting%'").fetchall()
    assert views == [("pg_settings",)]
    macros = con.execute(
        "SELECT DISTINCT function_name FROM duckdb_functions() WHERE function_type IN ('macro', 'table_macro') "
        r"AND regexp_matches(macro_definition, '(?i)\b(query|query_table|histogram_values)\s*\(|setting')"
    ).fetchall()
    assert {name for name, in macros if not name.startswith(expressions._BLOCKED_PREFIXES)} == expressions._BLOCKED_TABLES - {"pg_settings"}


def test_functions_of_extensions_and_unknown_types(people):
    with pytest.raises(ActionError, match=r"there is no function TEXT: for a date use STRFTIME") as error:
        expressions.evaluate(people, "TEXT([Age], '0')")
    assert "INSTALL" not in str(error.value)
    suggested = re.search(r"for a number (FORMAT\(.+\))$", str(error.value).split("\nFormula")[0]).group(1)
    assert expressions.evaluate(people, suggested.replace("[Amount]", "[Age]")).to_list()[0] == "34.00"  # also for whole numbers
    with pytest.raises(ActionError, match="there is no type INTEGR"):
        expressions.evaluate(people, "CAST([Age] AS INTEGR)")


def test_time_zones_collations_and_json_work_without_loading_extensions():
    """Formulas can't load extensions: these must be part of DuckDB itself (as in 1.5)."""
    df = pl.DataFrame({"d": [dt.datetime(2026, 3, 29, 0, 30)], "s": ['{"a": 1}'], "t": ["Äpfel"]})
    assert expressions.evaluate(df, "NOW() AT TIME ZONE 'UTC'").dtype == pl.Datetime("us")  # the GETUTCDATE hint
    assert expressions.evaluate(df, "timezone('Europe/Berlin', [d]::TIMESTAMPTZ)").len() == 1
    assert expressions.evaluate(df, "[t] COLLATE de < 'Birnen'").to_list() == [True]
    assert expressions.evaluate(df, "json_extract_string([s], '$.a')").to_list() == ["1"]


def test_a_view_left_behind_by_an_interrupt_is_dropped(people):
    """An interrupted unregister can leave the view a formula reads: the formulas of that thread
    must keep working."""
    con = expressions._connection()
    con.execute('CREATE TEMP VIEW "__input" AS SELECT 1 AS left_over')
    with pytest.raises(duckdb.CatalogException, match="already exists"):  # what every formula met before
        con.register("__input", people)
    assert expressions.evaluate(people, "[Age] + 1").to_list() == [35, 28, 42, 20, 59]
    assert expressions.evaluate(people, "[Age] * 2").to_list() == [68, 54, 82, 38, 116]


def test_an_interrupted_unregister_is_no_error(people, monkeypatch):
    class Interrupted:
        """The formula connection, interrupted while it unregisters the view."""

        def __init__(self, con):
            self._con = con

        def __getattr__(self, name):
            return getattr(self._con, name)

        def unregister(self, name):
            raise duckdb.InterruptException("INTERRUPT Error: Interrupted!")

    con = expressions._connection()
    monkeypatch.setattr(expressions, "_connection", lambda: Interrupted(con))
    assert expressions.evaluate(people, "[Age] + 1").to_list() == [35, 28, 42, 20, 59]
    monkeypatch.undo()
    assert expressions.evaluate(people.head(1), "[Name]").to_list() == ["Anna"]


def test_interrupts_while_registering_the_view(people):
    """An interrupt can hit any of DuckDB's calls of a formula: it is an error of that formula only."""
    con = expressions._connection()
    stop = threading.Event()

    def keep_interrupting():
        while not stop.is_set():
            con.interrupt()
            time.sleep(0.0005)

    thread = threading.Thread(target=keep_interrupting, daemon=True)
    thread.start()
    try:
        for _ in range(200):
            try:
                expressions.evaluate(people, "[Age] + 1")
            except ActionError as e:
                assert "Interrupted" in str(e)
    finally:
        stop.set()
        thread.join()
    assert expressions.evaluate(people, "[Age] + 1").to_list() == [35, 28, 42, 20, 59]


def test_unsigned_whole_numbers_are_calculated_as_signed_ones():
    """DuckDB turns -x of an unsigned number into a big positive one: -1 of a UInt64 column became
    18446744073709551615, and a condition -[Id] < 0 kept no row. They are calculated as signed
    numbers, which also keep sums and differences beyond 2^64."""
    df = pl.DataFrame({
        "Id": pl.Series([1, 1000, None], dtype=pl.UInt64),
        "Top": pl.Series([2**64 - 1, 5, None], dtype=pl.UInt64),
        "Small": pl.Series([1, 2, None], dtype=pl.UInt8),
        "Mid": pl.Series([1, 2, None], dtype=pl.UInt32),
    })  # fmt: skip
    assert expressions.evaluate(df, "-[Id]").to_list() == [-1, -1000, None]
    assert expressions.evaluate(df, "0 - [Id]").to_list() == [-1, -1000, None]
    assert expressions.filter_rows(df, "-[Id] < 0")["Id"].to_list() == [1, 1000]
    assert expressions.evaluate(df, "-[Small] - [Mid]").to_list() == [-2, -4, None]
    assert expressions.evaluate(df, "-[Top]").to_list() == [Decimal(-(2**64 - 1)), Decimal(-5), None]
    assert expressions.evaluate(df, "[Top] + 1").to_list() == [Decimal(2**64), Decimal(6), None]
    assert expressions.evaluate(df, "[Id]").dtype == pl.Int64  # as every formula's whole numbers that fit


def test_unsigned_128_bit_numbers_mix_with_signed_ones():
    """DuckDB mixes UHUGEINT with signed numbers as decimal numbers (2^127 + 5 + 2^127 - 1 became
    3.4e38, 72 - 9223372036854775807 lost its last digits, 2^127 + 5 = 2^127 - 1 was true), and its
    -x and a - x can be a big positive number. Numbers up to 2^127 - 1 are calculated as signed
    ones; beyond them, such a formula stops with a plain message, and the others work as before."""
    fits = pl.DataFrame({"v": pl.Series([72], dtype=pl.UInt128), "w": pl.Series([2**63 - 1], dtype=pl.Int128)})
    assert expressions.evaluate(fits, "[v] - [w]").to_list() == [72 - (2**63 - 1)]
    assert expressions.evaluate(fits, "-[v]").to_list() == [-72]
    assert expressions.evaluate(fits, "[v] + [w]").to_list() == [Decimal(2**63 + 71)]
    beyond = pl.DataFrame({
        "v": pl.Series([2**127 + 5, 3], dtype=pl.UInt128),
        "v2": pl.Series([2**127 + 5, 2**128 - 1], dtype=pl.UInt128),
        "w": pl.Series([2**127 - 1, 3], dtype=pl.Int128),
    })  # fmt: skip
    for formula in ("[v] + [w]", "[v] - [w]", "-[v]", "-([v] // 2)", "[v] - [v2]", "[v] = [w]", "[v] IN ([w], 1)",
                    "SUM([v]) OVER ()", "COALESCE([v], [w])", "subtract(3, [v2])", 'SUBTRACT([v], [v2])', '"-"([v])'):  # fmt: skip
        name = "v2" if "[v2]" in formula else "v"
        highest = f"{2**128 - 1:,}" if name == "v2" else f"{2**127 + 5:,}"
        with pytest.raises(ActionError) as raised:
            expressions.evaluate(beyond, formula)
        assert str(raised.value) == (
            f"Formula error: the whole number {highest} in [{name}] is too big (at most {2**127 - 1:,}). "
            f"For a decimal number write CAST(... AS DOUBLE)\nFormula: {formula}"
        ), formula
    assert expressions.evaluate(beyond, "[v] > 6").to_list() == [True, False]
    assert expressions.evaluate(beyond, "[v] = [v2]").to_list() == [True, False]
    assert expressions.evaluate(beyond, "[v] // 2").to_list() == [Decimal((2**127 + 5) // 2), Decimal(1)]
    assert expressions.evaluate(beyond, "[v] % 1000").to_list() == [(2**127 + 5) % 1000, 3]
    assert expressions.evaluate(beyond, "CAST([v] AS DOUBLE)").to_list() == [2.0**127, 3.0]
    assert expressions.evaluate(beyond, "TYPEOF([v]) || ' ' || TYPEOF([w])").to_list() == ["UHUGEINT HUGEINT"] * 2


def test_exact_decimals_with_other_decimal_places_are_compared():
    """DuckDB brings two exact decimals to one type with the decimal places of both, in its 38
    digits: 12345678901234567890123 = 1.500000000000000000 (18 decimal places) stopped with "Casting
    value ... is out of range". Such a formula is calculated again with the decimal places that the
    values use; it stops with the plain message only when they need more than 38 digits."""
    df = pl.DataFrame({
        "Big": pl.Series([Decimal("12345678901234567890123"), Decimal(5)], dtype=pl.Decimal(38, 0)),
        "Rate": pl.Series([Decimal("1.5"), Decimal(5)], dtype=pl.Decimal(38, 18)),
        "Fine": pl.Series([Decimal("0.123456789012345678"), Decimal(5)], dtype=pl.Decimal(38, 18)),
        "Count": pl.Series([2**63 - 1, 5], dtype=pl.Int64),
        "Share": pl.Series([Decimal("0.5"), Decimal(5)], dtype=pl.Decimal(38, 20)),
    })  # fmt: skip
    assert expressions.evaluate(df, "[Big] = [Rate]").to_list() == [False, True]
    assert expressions.evaluate(df, "[Big] > [Rate]").to_list() == [True, False]
    assert expressions.filter_rows(df, "[Big] IN ([Rate], 7)")["Big"].to_list() == [Decimal(5)]
    assert expressions.evaluate(df, "[Big] + [Rate]").to_list() == [pytest.approx(1.2345678901234568e22), 10.0]
    assert expressions.evaluate(df, "[Count] = [Share]").to_list() == [False, True]  # 19 digits and 20 places
    assert expressions.evaluate(df, "CAST([Rate] AS VARCHAR)").to_list() == ["1.500000000000000000", "5.000000000000000000"]
    needs = (
        "the result needs more than 38 digits, decimal places included, more than an exact number holds. "
        "For a decimal number (about 15 digits) write CAST(... AS DOUBLE)"
    )
    for formula in ("[Big] = [Fine]", "[Big] + [Fine]", "CAST([Big] AS DECIMAL(38, 18))"):  # 23 digits and 18 places
        with pytest.raises(ActionError) as raised:
            expressions.evaluate(df, formula)
        assert str(raised.value) == f"Formula error: {needs}\nFormula: {formula}"
    assert expressions.evaluate(df, "CAST([Big] AS DOUBLE) = [Fine]").to_list() == [False, True]


def test_a_sum_beyond_38_digits_stops():
    """DuckDB adds up exact decimals without checking their 38 digits: SUM() OVER () of 6×10^37
    twice gave a text of 39 digits, while [v] + [v] stopped. Such a sum is calculated again with the
    decimal places that the values use; only when it still needs more than 38 digits does it stop
    (a sum of 6000000000000000000.5 twice with 19 decimal places is a decimal number, as in 0.6.3;
    so is [v] + [v] of them, which stopped in 0.6.4). Whole numbers of 128 bits stop beyond 38
    digits too (up to 0.7.0 they kept their 39 digits as text)."""
    needs = "the result needs more than 38 digits, decimal places included"
    whole = pl.DataFrame({"v": pl.Series([Decimal(6 * 10**37)] * 2, dtype=pl.Decimal(38, 0))})
    scaled = pl.DataFrame({"v": pl.Series([Decimal("6000000000000000000.5")] * 2, dtype=pl.Decimal(38, 19))})
    for df, formula in [(whole, "SUM([v]) OVER ()"), (whole, "[v] + [v]"), (whole, "LIST_SUM(LIST_VALUE([v], [v]))")]:
        with pytest.raises(ActionError, match=needs):
            expressions.evaluate(df, formula)
    for formula in ("SUM([v]) OVER ()", "LIST_SUM(LIST_VALUE([v], [v]))", "[v] + [v]"):
        assert expressions.evaluate(scaled, formula).to_list() == [pytest.approx(1.2e19)] * 2
    assert expressions.evaluate(whole, "SUM([v]) OVER () - [v]").to_list() == [Decimal(6 * 10**37)] * 2
    wide = pl.DataFrame({"h": pl.Series([6 * 10**37] * 2, dtype=pl.Int128)})
    with pytest.raises(ActionError, match=needs):
        expressions.evaluate(wide, "SUM([h]) OVER ()")


def test_exact_decimals_of_other_widths_are_calculated_in_38_digits():
    """DuckDB adds DECIMAL(18,2) and DECIMAL(18,4) in 18 digits: 123456789012345.67 plus a rate
    stopped with "Casting value ... to type DECIMAL(18,4) failed: value is out of range!", also
    [Id] + 1.5 of a DECIMAL(18,0). Such a formula is calculated again with each exact decimal in 38
    digits, with the decimal places its values use; so is a sum of DECIMAL(38,18) values beyond 10^20,
    a decimal number as in 0.6.3."""
    df = pl.DataFrame({
        "Amount": pl.Series([Decimal("123456789012345.67"), Decimal(5)], dtype=pl.Decimal(18, 2)),
        "Rate": pl.Series([Decimal("1.2345"), Decimal("5.5")], dtype=pl.Decimal(18, 4)),
        "Id": pl.Series([Decimal(947199311863146620), Decimal(5)], dtype=pl.Decimal(18, 0)),
    })  # fmt: skip
    assert expressions.evaluate(df, "[Amount] + [Rate]").to_list() == [pytest.approx(123456789012346.9045), 10.5]
    assert expressions.evaluate(df, "[Id] + 1.5").to_list() == [pytest.approx(947199311863146621.5), 6.5]
    assert expressions.evaluate(df, "[Id] + [Amount]").to_list() == [pytest.approx(9.47322768652159e17), 10.0]
    rates = pl.DataFrame({"v": pl.Series([Decimal(6 * 10**19)] * 2, dtype=pl.Decimal(38, 18))})
    assert expressions.evaluate(rates, "SUM([v]) OVER ()").to_list() == [1.2e20, 1.2e20]


def test_unsigned_64_bit_numbers_below_2_63_keep_results_beyond_int64():
    """They go to DuckDB as BIGINT (fast), and [Id] * 2 of 5,000,000,000,000,000,000 is beyond it:
    such a formula is calculated again with the unsigned columns as HUGEINT, and gives
    10,000,000,000,000,000,000 as 0.6.3 did."""
    df = pl.DataFrame({"Id": pl.Series([5 * 10**18, 7, None], dtype=pl.UInt64), "n": [1, 2, 3]})
    assert expressions.evaluate(df, "[Id] * 2").to_list() == [Decimal(10**19), Decimal(14), None]
    assert expressions.evaluate(df, "[Id] + [Id] + [n]").to_list() == [Decimal(10**19 + 1), Decimal(16), None]
    assert expressions.evaluate(df, "-[Id]").to_list() == [-5 * 10**18, -7, None]
    with pytest.raises(ActionError, match="beyond the whole numbers of its type, BIGINT"):  # of a signed column
        expressions.evaluate(pl.DataFrame({"x": [5 * 10**18]}), "[x] * 2")


def test_functions_for_dates_on_text_say_how_to_change_the_column():
    """DuckDB's own message listed the variants of the function: "No function matches the given
    name and argument types 'quarter(VARCHAR)'"."""
    df = pl.DataFrame({"Date": ["2025-01-31", "2025-02-01"], "When": ["2025-01-31 08:00", None], "n": [1, 2]})
    for formula, function in {
        "STRFTIME([Date], '%Y')": "STRFTIME",
        "DATE_DIFF('day', [Date], DATE '2026-12-31')": "DATE_DIFF",
        "QUARTER([Date])": "QUARTER",
        "EXTRACT(YEAR FROM [Date])": "EXTRACT",
        "datediff('day', [Date], TODAY())": "datediff",
    }.items():
        with pytest.raises(ActionError) as raised:
            expressions.evaluate(df, formula)
        assert str(raised.value) == (
            f"Formula error: {function} needs a date, but [Date] holds text: change its type to a date before this "
            f"step, or write CAST([Date] AS DATE)\nFormula: {formula}"
        )
    for formula in ("[Date] > DATE '2025-01-01'", "TODAY() - [Date]"):
        with pytest.raises(ActionError, match=r"^Formula error: \[Date\] holds text, not a date: change its type to a date"):
            expressions.evaluate(df, formula)
    with pytest.raises(ActionError, match=r"^Formula error: \[Date\] holds text, not a date-time: .* CAST\(\[Date\] AS TIMESTAMP\)"):
        expressions.evaluate(df, "[Date] + INTERVAL 1 MONTH")  # a date-time that moves: a date would drop a time of day
    with pytest.raises(ActionError, match=r"DATE_DIFF needs a date, but \[Date\] and \[When\] hold text: change their type to dates"):
        expressions.evaluate(df, "DATE_DIFF('day', [Date], [When])")
    with pytest.raises(ActionError, match=r"^Formula error: ROUND needs numbers, but \[Date\] holds text"):
        expressions.evaluate(df, "ROUND([Date], 2) + [n]")


MIXED = pl.DataFrame(
    {
        "Name": ["x", "1"],
        "Code": ["7", "8"],
        "Day": pl.Series([None, dt.date(2025, 1, 2)], dtype=pl.Date),
        "n": [1, 2],
        "a]b": ["y", "2"],
    }
)


@pytest.mark.parametrize(
    ("formula", "message"),
    [
        ("COALESCE([Day], 1)", "COALESCE gets a date and a whole number, which can't be mixed"),
        ("COALESCE([n], [Day])", "COALESCE gets a whole number and a date, which can't be mixed"),
        ("COALESCE([Day], 1.5)", "COALESCE gets a date and a number, which can't be mixed"),
        ("COALESCE([Day], true)", "COALESCE gets a date and true or false, which can't be mixed"),
        ("ISNULL([Day], 1)", "ISNULL gets a date and a whole number, which can't be mixed"),  # as the formula writes it
        ("ifnull([Day], 1)", "ifnull gets a date and a whole number, which can't be mixed"),
        ("CASE WHEN [n] > 1 THEN [Day] ELSE 1 END", "CASE gets a whole number and a date, which can't be mixed"),
        ("IIF([n] > 1, [Day], 1)", "IIF gets a whole number and a date, which can't be mixed"),
        ("IF([n] > 1, [Day], 1)", "IF gets a whole number and a date, which can't be mixed"),
        ("COALESCE([Day], 1) + ISNULL([n], 1)", "the formula gets a date and a whole number, which can't be mixed"),
    ],
)
def test_values_of_two_types_that_cant_be_mixed_say_which_they_are(formula, message):
    """COALESCE([Day], 1) stopped with DuckDB's words: "Cannot mix values of type DATE and
    INTEGER_LITERAL in COALESCE operator - an explicit cast is required". As text, any value can be
    the value of COALESCE, CASE or IIF."""
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(MIXED, formula)
    assert str(raised.value) == (
        f"Formula error: {message}: write its values in one type (CAST(... AS VARCHAR) makes any value text)\nFormula: {formula}"
    )


@pytest.mark.parametrize(
    ("formula", "message"),
    [
        ("[n] BETWEEN [Day] AND [Day]", "BETWEEN gets a whole number and a date, which can't be compared"),
        ("GREATEST([Day], 5)", "GREATEST gets a date and a whole number, which can't be compared"),
        ("least([n], [Day])", "least gets a whole number and a date, which can't be compared"),
        ("GREATEST([n], 1) + LEAST([Day], 5)", "the formula gets a date and a whole number, which can't be compared"),
    ],
)
def test_values_of_two_types_that_cant_be_compared_say_which_they_are(formula, message):
    """BETWEEN, GREATEST and LEAST compare their values: as text (the CAST that the message of
    COALESCE names) they would be compared as texts, '10' < '9', and keep other rows without a
    word. GREATEST and LEAST stopped with "Cannot combine types of DATE and INTEGER_LITERAL", which
    doesn't name the function."""
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(MIXED, formula)
    assert str(raised.value) == f"Formula error: {message}\nFormula: {formula}"
    assert expressions.evaluate(MIXED, "CAST([n] AS VARCHAR) BETWEEN '10' AND '9'").to_list() == [False, True]  # as texts


@pytest.mark.parametrize(
    ("formula", "message"),
    [
        ("[Name] = 1", "[Name] holds texts that are not whole numbers, such as 'x', but the formula uses its values as whole "
         "numbers: change its type before this step, or write TRY_CAST([Name] AS BIGINT), which makes such texts empty"),
        ("[Name] IN (1, 2)", "[Name] holds texts that are not whole numbers, such as 'x'"),
        ("CAST([Name] AS INTEGER) + 1", "[Name] holds texts that are not whole numbers, such as 'x'"),
        ("[Name] = 1.5", "[Name] holds texts that are not numbers, such as 'x', but the formula uses its values as numbers: "
         "change its type before this step, or write TRY_CAST([Name] AS DOUBLE)"),
        ("[a]]b] = 12345678901", "[a]]b] holds texts that are not whole numbers, such as 'y', but"),
        ("CAST([Name] AS BOOLEAN)", "[Name] holds texts that are not true or false values, such as 'x', but the formula uses "
         "its values as true or false values: change its type before this step, or write TRY_CAST([Name] AS BOOLEAN)"),
        ("CAST([Name] AS DATE)", "[Name] holds texts that are not dates, such as 'x', but the formula uses its values as dates: "
         "change its type before this step, or write TRY_CAST([Name] AS DATE)"),
        ("CAST([Name] AS TIMESTAMP)", "[Name] holds texts that are not date-times, such as 'x'"),
        # Change type makes no times or time spans: only TRY_CAST
        ("CAST([Name] AS TIME)", "[Name] holds texts that are not times, such as 'x', but the formula uses its values as times: "
         "write TRY_CAST([Name] AS TIME), which makes such texts empty"),
        ("[Day] + CAST([Name] AS INTERVAL)", "[Name] holds texts that are not time spans, such as 'x', but the formula uses its "
         "values as time spans: write TRY_CAST([Name] AS INTERVAL), which makes such texts empty"),
        ("[n] + 'x'", "'x' is not a whole number, but the formula needs a whole number there"),
        ("IIF([n] > 1, [Day], 'x')", "'x' is not a date, but the formula needs a date there"),
        ("[n] = '" + "y" * 40 + "'", "'" + "y" * 29 + "…' is not a whole number"),
        ("[Name] > 5", "[Name] holds text, not numbers: change its type to a number before this step, or write CAST([Name] AS DOUBLE)"),
        ("[Name] > [n] AND [Code] > ''", "[Name] holds text, not numbers: change its type to a number"),
    ],
)
def test_a_text_that_cant_become_what_a_formula_needs_says_so(formula, message):
    """[Name] = 1 on a column of text stopped with DuckDB's words: "Could not convert string 'x' to
    INT32 when casting from source column Name"; [Name] > 5 with "Cannot compare values of type
    VARCHAR and type INTEGER_LITERAL - an explicit cast is required"."""
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(MIXED, formula)
    assert str(raised.value).startswith(f"Formula error: {message}"), str(raised.value)
    assert str(raised.value).endswith(f"\nFormula: {formula}")
    assert expressions.evaluate(MIXED, "TRY_CAST([Name] AS BIGINT) = 1").to_list() == [None, True]  # as the message says


@pytest.mark.parametrize("table", ["__frame", "Orders", "main.Orders", "__inpt"])
def test_a_query_on_a_table_that_isnt_there_says_so(table):
    """DuckDB suggested a name of its catalog: "Table with name __frame does not exist! Did you mean
    "pg_am"?". Its suggestion __input, the data of the step in a query, stays."""
    formula = f"(SELECT COUNT(*) FROM {table})"
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(MIXED, formula)
    mean = " (did you mean __input?)" if table == "__inpt" else ""
    assert str(raised.value) == (
        f"Formula error: there is no table {table.removeprefix('main.')}{mean}: a formula can only use the data of the step "
        f"(for the rows of another table, use Merge with another table)\nFormula: {formula}"
    )
    assert expressions.evaluate(MIXED, "(SELECT COUNT(*) FROM __input)").to_list() == [2, 2]


@pytest.mark.parametrize(
    ("formula", "function", "column"),
    [
        ("SUM([Code]) OVER ()", "SUM", "[Code]"),
        ("AVG([Code]) OVER (PARTITION BY [n])", "AVG", "[Code]"),
        ("sum([a]]b]) OVER ()", "sum", "[a]]b]"),
        ("FSUM([Code]) OVER ()", "FSUM", "[Code]"),
    ],
)
def test_sums_and_averages_of_text_say_how_to_change_the_column(formula, function, column):
    """SUM([Text]) OVER () stopped with DuckDB's words: "No function matches the given name and
    argument types 'sum(VARCHAR)'. You might need to add explicit type casts." (its variants also
    take true and false, AVG's also dates and times, so the hint of 0.6.4 for functions that need
    numbers didn't come)."""
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(MIXED, formula)
    assert str(raised.value) == (
        f"Formula error: {function} needs numbers, but {column} holds text: change its type to a number before this step, "
        f"or write CAST({column} AS DOUBLE)\nFormula: {formula}"
    )
    assert expressions.evaluate(MIXED, "SUM(CAST([Code] AS DOUBLE)) OVER ()").to_list() == [15.0, 15.0]


OTHER_TYPES = pl.DataFrame(
    {
        "Day": [dt.date(2025, 1, 1), None],
        "n": [1, 2],
        "b": [True, False],
        "f": [1.5, 2.5],
        "When": [dt.datetime(2025, 1, 1, 8), None],
        "T": [dt.time(8), None],
        "Span": [dt.timedelta(hours=1), None],
        "Raw": [b"\x00", None],
        "L": [[1, 2], None],
        "S": [{"a": 1}, None],
        "a]b": [dt.date(2025, 1, 1), None],
        "Zoned": pl.Series([dt.datetime(2025, 1, 1, 8), None]).dt.replace_time_zone("UTC"),
        "Name": ["x", None],
    }
)


@pytest.mark.parametrize(
    ("formula", "message"),
    [
        ("SUM([Day]) OVER ()", "SUM needs numbers, but [Day] holds dates"),
        ("ROUND([Day], 2)", "ROUND needs numbers, but [Day] holds dates"),
        ("ROUND([a]]b], 2)", "ROUND needs numbers, but [a]]b] holds dates"),
        ("ABS([Day])", "ABS needs numbers, but [Day] holds dates"),
        ("ROUND([Day], 2) + ROUND([n], 2)", "ROUND needs numbers, but [Day] holds dates"),  # the call that gets the date
        ("LEFT([n], 2)", "LEFT needs text, but [n] holds whole numbers: write CAST([n] AS VARCHAR)"),
        ("UPPER([n])", "UPPER needs text, but [n] holds whole numbers: write CAST([n] AS VARCHAR)"),
        ("CONTAINS([n], 'a')", "CONTAINS needs text, but [n] holds whole numbers: write CAST([n] AS VARCHAR)"),
        ("RIGHT([f], 1)", "RIGHT needs text, but [f] holds numbers: write CAST([f] AS VARCHAR)"),
        ("LTRIM([Day])", "LTRIM needs text, but [Day] holds dates: write CAST([Day] AS VARCHAR)"),
        ("LOWER([b])", "LOWER needs text, but [b] holds true or false values: write CAST([b] AS VARCHAR)"),
        ("[Day] * 2", "* needs numbers or time spans, but [Day] holds dates"),
        ("Day * 2", "* needs numbers or time spans, but [Day] holds dates"),  # a column without brackets
        ("-[Day]", "- needs numbers or time spans, but [Day] holds dates"),
        ("[n] % [Day]", "% needs numbers, but [Day] holds dates"),
        ("[Span] * [Day]", "* needs numbers, but [Day] holds dates"),
        ("[b] + 1", "+ needs numbers or dates, but [b] holds true or false values: write CAST([b] AS INTEGER), which makes true 1 "
         "and false 0"),
        ("SQRT([b])", "SQRT needs numbers, but [b] holds true or false values: write CAST([b] AS INTEGER), which makes true 1 and "
         "false 0"),
        ("AVG([b]) OVER ()", "AVG needs numbers, dates, times or time spans, but [b] holds true or false values: write "
         "CAST([b] AS INTEGER), which makes true 1 and false 0"),
        ("YEAR([n])", "YEAR needs dates or time spans, but [n] holds whole numbers"),
        ("STRFTIME([n], '%Y')", "STRFTIME needs dates, but [n] holds whole numbers"),
        ("STRUCT_EXTRACT([n], 'a')", "STRUCT_EXTRACT needs records, but [n] holds whole numbers"),
        ("DATE_DIFF('day', [Day], 5)", "DATE_DIFF gets a whole number where it needs dates"),
        ("datediff('day', [Day], 5)", "datediff gets a whole number where it needs dates"),
        ("EXTRACT(YEAR FROM [n])", "EXTRACT needs dates, times or time spans, but [n] holds whole numbers"),  # the value after FROM
        ("MAX([Day]) OVER () * 2", "* gets a date where it needs numbers or time spans"),
        ("ABS([Day] + 1)", "ABS gets a date where it needs numbers"),
    ],
)
def test_a_function_or_operator_that_gets_a_value_of_another_type_says_which(formula, message):
    """A value of a type that is not text where a function or an operator doesn't take it gave
    DuckDB's words: "No function matches the given name and argument types 'sum(DATE)'. You might
    need to add explicit type casts.", or "... '*(DATE, INTEGER_LITERAL)' ...". The message names the
    function, the column and what it holds, and what to write where there is one way."""
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(OTHER_TYPES, formula)
    assert str(raised.value) == f"Formula error: {message}\nFormula: {formula}"


@pytest.mark.parametrize(
    ("formula", "message"),
    [
        ("[Day] > 5", "[Day] holds dates, which can't be compared with a whole number: compare it with a date, such as DATE "
         "'2025-12-31'"),
        ("[Day] > 5 AND [Day] < 9", "[Day] holds dates, which can't be compared with a whole number: compare it with a date"),
        ("[When] > 5", "[When] holds date-times, which can't be compared with a whole number: compare it with a date-time, such "
         "as TIMESTAMP '2025-12-31 08:30:00'"),
        ("[T] < 5", "[T] holds times, which can't be compared with a whole number: compare it with a time, such as TIME "
         "'08:30:00'"),
        ("[Span] > 5", "[Span] holds time spans, which can't be compared with a whole number: compare it with a time span, such "
         "as INTERVAL 1 HOUR"),
        ("[Raw] > 5", "[Raw] holds binary values, which can't be compared with a whole number"),
        ("[L] > 5", "[L] holds lists, which can't be compared with a whole number"),
        ("[n] > [Day]", "[n] holds whole numbers and [Day] holds dates, which can't be compared"),
        ("[Day] > 5 OR [a]]b] > 5", "a date and a whole number can't be compared"),  # two columns of dates
        ("CAST([Day] AS INTEGER)", "[Day] holds dates, which can't become whole numbers"),
        ("CAST([b] AS DATE)", "[b] holds true or false values, which can't become dates"),
        ("CAST([Span] AS INTEGER)", "[Span] holds time spans, which can't become whole numbers"),
        ("CAST([Raw] AS INTEGER)", "[Raw] holds binary values, which can't become whole numbers"),
        ("[n] IN ([Day])", "[n] holds whole numbers, which can't become dates"),
        ("[Day] IN (1, 2)", "[Day] holds dates, and a whole number can't become a date: compare it with a date, such as DATE "
         "'2025-12-31'"),
        ("[Day] NOT IN (1, 2)", "[Day] holds dates, and a whole number can't become a date: compare it with a date"),
        ("CAST(5 AS DATE)", "a whole number can't become a date"),
    ],
)
def test_comparisons_and_casts_of_values_of_other_types_say_which(formula, message):
    """[Day] > 5 gave "Cannot compare values of type DATE and type INTEGER_LITERAL - an explicit cast
    is required", CAST([Day] AS INTEGER) "Unimplemented type for cast (DATE -> INTEGER) when casting
    from source column Day", and [Day] IN (1, 2) "Unimplemented type for cast (INTEGER -> DATE)"."""
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(OTHER_TYPES, formula)
    assert str(raised.value).startswith(f"Formula error: {message}"), str(raised.value)
    assert str(raised.value).endswith(f"\nFormula: {formula}")


def test_the_message_of_a_function_names_a_value_only_when_it_is_sure():
    """By the variants of the function that DuckDB lists: none when one of them takes all the
    values by their kinds (DuckDB refuses them for another reason, as DECIMAL for INTEGER), when two
    values could be the wrong one, or when the formula doesn't call the function itself."""
    schema = {"Day": pl.Date, "n": pl.Int64, "b": pl.Boolean}
    one = [["INTEGER", "INTEGER"]]
    assert expressions._wrong_argument("f", ["DATE", "INTEGER_LITERAL"], one, "f([Day], 1)", schema) == (
        "f needs whole numbers, but [Day] holds dates"
    )
    assert expressions._wrong_argument("f", ["DATE", "DECIMAL(2,1)"], [["DATE", "INTEGER"], *one], "f([Day], 1.5)", schema) is None
    assert expressions._wrong_argument("f", ["DATE", "INTEGER_LITERAL"], [*one, ["DATE", "INTERVAL"]], "f([Day], 1)", schema) is None
    assert expressions._wrong_argument("f", ["DATE", "INTEGER_LITERAL"], one, "g([Day], 1)", schema) is None
    assert expressions._wrong_argument("f", ["DATE", "DATE"], one, "f([Day], [Day])", schema) is None  # both wrong
    assert expressions._wrong_argument("f", ["DATE", "INTEGER_LITERAL"], [["DOUBLE", "INTEGER"]], "f([Day] + 1, 1)", schema) == (
        "f gets a date where it needs numbers"
    )
    # a BIGINT doesn't become an INTEGER by itself: [b] + [n] has no variant (DATE, INTEGER) near it
    wider = [["BIGINT", "BIGINT"], ["DATE", "INTEGER"]]
    assert expressions._wrong_argument("+", ["BOOLEAN", "BIGINT"], wider, "[b] + [n]", schema) == (
        "+ needs whole numbers, but [b] holds true or false values: write CAST([b] AS INTEGER), which makes true 1 and false 0"
    )
    assert expressions._narrows("INTEGER", "BIGINT") and expressions._narrows("BIGINT", "DOUBLE")
    assert not expressions._narrows("BIGINT", "INTEGER") and not expressions._narrows("INTEGER", "INTEGER_LITERAL")
    assert not expressions._narrows("DOUBLE", "BIGINT") and not expressions._narrows("DATE", "BIGINT")


@pytest.mark.parametrize(
    ("formula", "start"),
    [
        ("[Zoned] > 5", "Cannot compare values of type TIMESTAMP WITH TIME ZONE and type INTEGER_LITERAL"),  # zones: their own rules
        ("[T] + 1", "No function matches the given name and argument types '+(TIME, INTEGER_LITERAL)'"),  # the time or the 1?
        ("[Day] - 1.5", "No function matches the given name and argument types '-(DATE, DECIMAL(2,1))'"),  # [Day] - 1 works
        ("CHARINDEX(1, [n])", "No function matches the given name and argument types 'instr(BIGINT, INTEGER_LITERAL)'"),  # a helper
        ("UCASE([n])", "No function matches the given name and argument types 'upper(BIGINT)'"),  # a helper too
        # a text in its place beside a value that is not: these said "write CAST([Name] AS DOUBLE)" or "AS DATE"
        ("LEFT([Name], [f])", "No function matches the given name and argument types 'left(VARCHAR, DOUBLE)'"),  # 1.5 letters?
        ("LPAD([Name], [n], '0')", "No function matches the given name and argument types 'lpad(VARCHAR, BIGINT, STRING_LITERAL)'"),
        ("ROUND([Name], [n])", "No function matches the given name and argument types 'round(VARCHAR, BIGINT)'"),  # both wrong
        ("[Name] * [Day]", "No function matches the given name and argument types '*(VARCHAR, DATE)'"),
        ("LEFT([Day], [Name])", "No function matches the given name and argument types 'left(DATE, VARCHAR)'"),
        # DuckDB's ROUND_EVEN adds 1 to its second value: the formula writes no + (it said "to join text use ||")
        ("ROUND_EVEN([f], [Name])", "No function matches the given name and argument types '+(VARCHAR, INTEGER_LITERAL)'"),
        # the text or the date can be wrong (it said "CONTAINS needs a date ... write CAST([Name] AS DATE)")
        ("CONTAINS([Name], [Day])", "No function matches the given name and argument types 'contains(VARCHAR, DATE)'"),
        ("LEFT([Name])", "No function matches the given name and argument types 'left(VARCHAR)'"),  # no LEFT of one value
    ],
)
def test_messages_of_duckdb_that_stay_as_they_are(formula, start):
    """Where the words of a message can't be sure, DuckDB's message stays: date-times with a time
    zone, a function that two values could be wrong for, one that takes the values by their kinds
    (DuckDB refuses it for another reason), and a function that a helper of Tafl calls (its places
    are not those of the formula). A text in its place doesn't get the advice for another value."""
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(OTHER_TYPES, formula)
    assert str(raised.value).startswith(f"Formula error: {start}"), str(raised.value)
    ns = pl.DataFrame({"N": pl.Series([8 * 3600 * 10**9 + 1], dtype=pl.Int64).cast(pl.Time)})  # see the nanosecond hint
    with pytest.raises(ActionError, match="^Formula error: Cannot compare values of type TIME_NS and type TIME WITH TIME ZONE"):
        expressions.evaluate(ns, "[N] > TIMETZ '12:00:00+01'")


_MORNING = dt.datetime(2025, 1, 1, 8, 30)
PARTS = pl.DataFrame(
    {
        "Amount": [150.0, 50.0],
        "Qty": [3, 0],
        "Start": [_MORNING, _MORNING],
        "End": [_MORNING + dt.timedelta(days=40), _MORNING],
        "Day": [dt.date(2025, 1, 1), dt.date(2025, 2, 1)],
        "Ship": [dt.date(2025, 1, 1), None],
        "Due": [dt.date(2025, 3, 1), None],
        "Fine": pl.Series([_MORNING, None], dtype=pl.Datetime("ns")),
        "Milli": pl.Series([_MORNING, None], dtype=pl.Datetime("ms")),
        "n": [1, 2],
        "Store": [1, 2],
        "Name": ["x", "y"],
    }
)


def _message(formula: str, table: pl.DataFrame = PARTS) -> str:
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(table, formula)
    return str(raised.value).split("\nFormula:")[0].removeprefix("Formula error: ")


@pytest.mark.parametrize(
    ("formula", "expected"),
    [
        # another comparison of a column that is fine doesn't make it the one that fails
        ("[Amount] > 100 AND [End] - [Start] > 30", "a time span and a whole number can't be compared"),
        ("[Qty] > 0 AND [End] - [Start] > 30", "a time span and a whole number can't be compared"),
        ("[n] > 0 AND YEAR([Day]) > DATE '2024-01-01'", "a whole number and a date can't be compared"),
        ("[Day] > DATE '2025-01-01' AND YEAR([Day]) > DATE '2024-01-01'", "a whole number and a date can't be compared"),
        ("[Qty] > 0 AND [Day] > 5", "[Day] holds dates, which can't be compared with a whole number: compare it with a date, "
         "such as DATE '2025-12-31'"),
        # a list of IN (...) that holds dates is not the one with a whole number
        ("[Ship] IN (DATE '2025-01-01') OR [Due] = 0", "a whole number can't become a date"),
        ("[Store] IN (1, 2) AND CAST(TODAY() AS INTEGER) > 0", "a date can't become a whole number"),
        ("[Day] IN (1, 2)", "[Day] holds dates, and a whole number can't become a date: compare it with a date, such as DATE "
         "'2025-12-31'"),
        # a text that doesn't become a date-time in milliseconds or nanoseconds: DuckDB says INT64 for it
        ("[Fine] = 'x'", "Could not convert string 'x' to INT64"),
        ("[Fine] > '31.12.2025'", "Could not convert string '31.12.2025' to INT64"),
        ("[Milli] IN ('x')", "Could not convert string 'x' to INT64"),
        ("[Fine] = [Name]", "Could not convert string 'x' to INT64 when casting from source column Name"),
        ("[Day] IN ('x', [Milli])", "Could not convert string 'x' to INT64"),  # the values of IN become one type
        ("[n] = 'x' OR [Fine] = 'x'", "Could not convert string 'x' to INT64"),  # which 'x' fails: not told
        ("YEAR([Milli]) = 'x'", "Could not convert string 'x' to INT64"),  # compared with a value of a type not known here
        # ... but where the formula tells that the text is compared with another type, the message says it
        ("[n] = 'abc' AND [Milli] IS NOT NULL", "'abc' is not a whole number, but the formula needs a whole number there"),
        ("[n] = 'abc' AND [Fine] > '31.12.2025'", "'abc' is not a whole number, but the formula needs a whole number there"),
        ("[n] IN ('abc') AND [Fine] IS NOT NULL", "'abc' is not a whole number, but the formula needs a whole number there"),
        ("[n] = [Name] AND [Fine] IS NOT NULL", "[Name] holds texts that are not whole numbers, such as 'x', but the formula uses "
         "its values as whole numbers: change its type before this step, or write TRY_CAST([Name] AS BIGINT), which makes such "
         "texts empty"),
        # a date-time written as one in nanoseconds: DuckDB says INT64 for it too
        ("TIMESTAMP_NS '1500-01-01 00:00:00.000000001'", "'1500-01-01 00:00:00.000000001' is outside the date-times with "
         "nanoseconds (TIMESTAMP_NS), from 1677-09-21 00:12:43 to 2262-04-11 23:47:16"),
        ("[Fine] > CAST('2300-01-01' AS TIMESTAMP_NS)", "'2300-01-01' is outside the date-times with nanoseconds (TIMESTAMP_NS), "
         "from 1677-09-21 00:12:43 to 2262-04-11 23:47:16"),
        ("TIMESTAMP_NS '2025-13-01'", "'2025-13-01' is not a date-time, but the formula needs a date-time there"),
        ("TIMESTAMP_NS '2025-02-30'", "'2025-02-30' is not a date-time, but the formula needs a date-time there"),
        ("TIMESTAMP_NS '12000-13-01'", "'12000-13-01' is not a date-time, but the formula needs a date-time there"),
        ("TIMESTAMP_NS '12000-01-01'", "'12000-01-01' is outside the date-times with nanoseconds (TIMESTAMP_NS), from "
         "1677-09-21 00:12:43 to 2262-04-11 23:47:16"),
        ("timestamp_ms 'x'", "'x' is not a date-time, but the formula needs a date-time there"),
    ],
)
def test_messages_name_only_the_part_that_fails(formula, expected):
    """A message named a column of a comparison or an IN list that is right ([Amount] > 100 AND
    [End] - [Start] > 30 said "[Amount] holds whole numbers, which can't be compared with a time
    span"), and a date-time column in ms or ns compared with a bad text gave "'31.12.2025' is not a
    whole number, but the formula needs a whole number there". DuckDB's text stays only where the
    formula doesn't tell which of them it is: [n] = 'abc' AND [Milli] IS NOT NULL is about [n]. A
    date-time beyond the nanoseconds (1500, 2300) was "not a whole number" too."""
    assert _message(formula) == expected
    assert _message("[n] = 'x'") == "'x' is not a whole number, but the formula needs a whole number there"  # no such column


FINE_TEXTS = pl.DataFrame({"s": ["2025-01-01", "abc"], "Old": ["2025-01-01", "1500-01-01"], "n": [1, 2]})
_NS = "is outside the date-times with nanoseconds (TIMESTAMP_NS), from 1677-09-21 00:12:43 to 2262-04-11 23:47:16"


@pytest.mark.parametrize(
    ("formula", "expected"),
    [
        ("'1500-01-01'::TIMESTAMP_NS", f"'1500-01-01' {_NS}"),
        ("'x'::TIMESTAMP_NS", "'x' is not a date-time, but the formula needs a date-time there"),
        ("'x'::timestamp_ms", "'x' is not a date-time, but the formula needs a date-time there"),
        ("CAST('1500-01-01' AS TIMESTAMP_NS)", f"'1500-01-01' {_NS}"),
        ("('1500-01-01')::TIMESTAMP_NS", f"'1500-01-01' {_NS}"),  # in parentheses
        ("CAST(('x') AS TIMESTAMP_NS)", "'x' is not a date-time, but the formula needs a date-time there"),
        ("UPPER('x')::TIMESTAMP_NS", "Could not convert string 'X' to INT64"),  # a text made by a function: DuckDB's words
    ],
)
def test_a_text_made_a_fine_date_time_with_two_colons(formula, expected):
    """'1500-01-01'::TIMESTAMP_NS said "'1500-01-01' is not a whole number"; CAST('1500-01-01' AS
    TIMESTAMP_NS) had the right message already."""
    assert _message(formula, FINE_TEXTS) == expected


@pytest.mark.parametrize(
    ("formula", "column", "value"),
    [
        ("CAST([s] AS TIMESTAMP_NS)", "s", "abc"),
        ("[s]::TIMESTAMP_NS", "s", "abc"),
        ("CAST([Old] AS TIMESTAMP_NS)", "Old", "1500-01-01"),
        ("CAST([s] AS TIMESTAMP_MS)", "s", "abc"),
        ("[s]::TIMESTAMP_S", "s", "abc"),
        ("CAST(([s]) AS TIMESTAMP_NS)", "s", "abc"),
    ],
)
def test_a_column_made_a_fine_date_time_keeps_duckdbs_message(formula, column, value):
    """CAST([s] AS TIMESTAMP_NS) said "[s] holds texts that are not whole numbers ... write
    TRY_CAST([s] AS BIGINT)": followed, CAST(TRY_CAST([s] AS BIGINT) AS TIMESTAMP_NS) makes all
    values empty, also '2025-01-01'."""
    assert _message(formula, FINE_TEXTS) == f"Could not convert string '{value}' to INT64 when casting from source column {column}"


def test_the_bigint_advice_empties_the_good_values():
    """Why it mattered: the date-time texts became empty too; TRY_CAST to the date-time keeps them."""
    advised = expressions.evaluate(FINE_TEXTS, "CAST(TRY_CAST([s] AS BIGINT) AS TIMESTAMP_NS)")
    kept = expressions.evaluate(FINE_TEXTS, "TRY_CAST([s] AS TIMESTAMP_NS)")
    assert advised.null_count() == 2 and kept.null_count() == 1


@pytest.mark.parametrize(
    "formula",
    [
        "[n] = 'abc' AND [Old] > TIMESTAMP_NS '2025-01-01'",
        "[n] = 'abc' AND [Old] > '2025-01-01'::TIMESTAMP_MS",
        "[n] = [s] AND TRY_CAST([s] AS TIMESTAMP_NS) IS NULL",  # TRY_CAST makes no error: [n] = [s] is the one
    ],
)
def test_a_fine_date_time_written_elsewhere_keeps_the_plain_message(formula):
    """Not too wide: the text is compared with [n] only."""
    table = FINE_TEXTS.with_columns(pl.Series("Old", [None, None], dtype=pl.Datetime("us")))
    if "[s]" in formula:
        assert _message(formula, table).startswith("[s] holds texts that are not whole numbers, such as '2025-01-01'")
    else:
        assert _message(formula, table) == "'abc' is not a whole number, but the formula needs a whole number there"


_WHEN = dt.datetime(2025, 1, 1, 8)
FINE_COLUMNS = pl.DataFrame({
    "n": [1, 2], "s": ["abc", "x"], "When": [_WHEN, None],
    "Fine": pl.Series([_WHEN, None], dtype=pl.Datetime("ns")), "Milli": pl.Series([_WHEN, None], dtype=pl.Datetime("ms")),
})


@pytest.mark.parametrize("formula", ["[n] NOT IN ('abc') AND [Fine] IS NOT NULL", "[n] NOT IN ('abc', 5) AND [Milli] IS NULL"])
def test_not_in_tells_what_the_text_is_compared_with(formula):
    """The value before NOT IN (not the word NOT) is what the values of the list are compared with."""
    assert _message(formula, FINE_COLUMNS) == "'abc' is not a whole number, but the formula needs a whole number there"


@pytest.mark.parametrize("formula", ["TIMESTAMP_MS '300000-01-01'", "TIMESTAMP_S '300000-01-01'", "CAST('300000-01-01' AS TIMESTAMP_MS)"])
def test_the_range_of_nanoseconds_is_named_only_for_timestamp_ns(formula):
    """A date-time in ms or s beyond DuckDB's range gets no message about the nanoseconds."""
    assert _message(formula, FINE_COLUMNS) == "'300000-01-01' is not a date-time, but the formula needs a date-time there"


@pytest.mark.parametrize("formula", ["[n] = [s] AND [Milli] > [When]", "[n] = [s] AND [When] < [Fine]"])
def test_a_column_of_text_is_known_by_its_own_comparisons(formula):
    """The comparison of two other columns (one a date-time in ms or ns) is not one of [s]."""
    assert _message(formula, FINE_COLUMNS).startswith("[s] holds texts that are not whole numbers, such as 'abc'")


IN_FINE = pl.DataFrame({
    "n": [1, 2], "s": ["2025-01-01", "abc"], "sn": pl.Series([None, None], dtype=pl.String), "When": [_WHEN, None],
    "Span": [dt.timedelta(hours=1), None], "SpanTxt": ["1 hour", "2 days"], "DayTxt": ["2025-01-31", "2024-12-01"],
})


@pytest.mark.parametrize(
    "formula",
    [
        "LOWER('x')::TIMESTAMP_NS",
        "TRIM('x')::TIMESTAMP_NS",
        "('x' || '')::TIMESTAMP_NS",
        "CAST('x' || '' AS TIMESTAMP_NS)",
        "CAST(COALESCE([sn], 'x') AS TIMESTAMP_NS)",
        "(CASE WHEN TRUE THEN 'x' END)::TIMESTAMP_MS",
        "LOWER('1500-01-01')::TIMESTAMP_NS",
        "[n] = 'x' OR LOWER('x')::TIMESTAMP_NS IS NULL",  # it can fail in both places
    ],
)
def test_a_written_text_in_a_value_made_a_fine_date_time_keeps_duckdbs_message(formula):
    """LOWER('x')::TIMESTAMP_NS said "'x' is not a whole number" (UPPER('x') kept DuckDB's text, as 'X'
    is not written): the text is the formula's own, but it reaches the date-time through a function,
    an operator or CASE."""
    text = _message(formula, IN_FINE)
    assert "whole number" not in text and text.startswith("Could not convert string"), text


@pytest.mark.parametrize(
    "formula",
    [
        "[n] = 'abc' AND CAST([When] AS TIMESTAMP_NS) IS NOT NULL",
        "[n] = 'abc' AND [When] > '2025-01-01'::TIMESTAMP_MS",
        "[n] = LOWER('abc') AND [n] > 0",
        "[n] = 'abc' AND TRY_CAST(COALESCE([sn], 'abc') AS TIMESTAMP_NS) IS NULL",  # TRY_CAST makes no error
    ],
)
def test_a_written_text_compared_with_a_number_keeps_the_plain_message(formula):
    assert _message(formula, IN_FINE) == "'abc' is not a whole number, but the formula needs a whole number there"


@pytest.mark.parametrize(
    "formula",
    [
        "[n] = [s] AND CAST([When] AS TIMESTAMP_NS) IS NOT NULL",
        "[n] = [s] AND [When]::TIMESTAMP_MS IS NULL",
        "[n] = [s] AND UPPER([s])::TIMESTAMP_NS IS NULL",  # the value made a date-time is UPPER([s]), not [s]
    ],
)
def test_a_cast_of_another_column_to_a_fine_date_time_keeps_the_plain_message(formula):
    """Only the message's own column made such a date-time keeps DuckDB's text."""
    assert _message(formula, IN_FINE).startswith("[s] holds texts that are not whole numbers, such as '2025-01-01'")


@pytest.mark.parametrize(
    "formula",
    [
        "([SpanTxt] - [Span]) > INTERVAL 0 HOUR",
        "[SpanTxt] - INTERVAL 1 HOUR > INTERVAL 0 HOUR",
        "[SpanTxt] + INTERVAL '1 hour' >= [Span]",
        "[SpanTxt] - [Span] > -INTERVAL 1 HOUR",
        "[SpanTxt] - [Span] > (INTERVAL 1 HOUR)",
        "((INTERVAL 1 HOUR)) < (([SpanTxt] - [Span]))",
        "[n] > 0 AND INTERVAL 0 HOUR < [SpanTxt] - [Span]",
        "[n] > 0 OR INTERVAL 0 HOUR < [SpanTxt] - [Span]",
    ],
)
def test_a_text_before_a_time_span_compared_with_a_time_span_is_a_time_span(formula):
    """The advice was CAST([SpanTxt] AS TIMESTAMP); followed: "a date-time and a time span can't be
    compared". The time span before a comparison begins after AND or OR."""
    assert _message(formula, IN_FINE) == "[SpanTxt] holds text, not a time span: write CAST([SpanTxt] AS INTERVAL)"
    assert len(expressions.evaluate(IN_FINE, formula.replace("[SpanTxt]", "CAST([SpanTxt] AS INTERVAL)"))) == 2


@pytest.mark.parametrize(
    ("formula", "column"),
    [
        ("[SpanTxt] + [Span] > [When]", "SpanTxt"),
        ("[SpanTxt] - INTERVAL 1 DAY > TIMESTAMP '2025-01-01'", "SpanTxt"),
        ("ABS([SpanTxt] - [Span]) > [When]", "SpanTxt"),
        ("[SpanTxt] + INTERVAL 1 HOUR", "SpanTxt"),
        ("[DayTxt] + [Span] > NOW()", "DayTxt"),  # only a value that begins with INTERVAL is a time span
        ("[DayTxt] + [Span] > MAKE_TIMESTAMP(2025, 1, 1, 0, 0, 0)", "DayTxt"),
        ("[DayTxt] + INTERVAL 1 DAY > [When] OR [Span] + [Span] > INTERVAL 1 HOUR", "DayTxt"),  # another sum is not it
        ("[DayTxt] - [Span] > [When] AND [Span] - [Span] < INTERVAL 1 HOUR", "DayTxt"),
    ],
)
def test_a_text_before_a_time_span_elsewhere_stays_a_date_time(formula, column):
    assert _message(formula, IN_FINE).endswith(f"write CAST([{column}] AS TIMESTAMP)")


TEXT_CASTS = pl.DataFrame({"n": [1, 2], "s": ["2025-01-01", "abc"], "t": ["2025-01-02", None], "b": [True, False], "When": [_WHEN, None]})


@pytest.mark.parametrize(
    "formula",
    [
        "CAST(CAST([s] AS VARCHAR) AS TIMESTAMP_NS)",
        "[s]::VARCHAR::TIMESTAMP_NS",
        "CAST([s]::VARCHAR AS TIMESTAMP_NS)",
        "CAST([s] AS TEXT)::TIMESTAMP_MS",
        "TRY_CAST([s] AS VARCHAR)::TIMESTAMP_NS",
        "COALESCE([s])::TIMESTAMP_NS",
        "CAST(COALESCE([s]) AS TIMESTAMP_NS)",
        "[When] BETWEEN ([s])::TIMESTAMP_NS AND [When]",  # BETWEEN before ( is no call
        "[s]::TEXT::VARCHAR::TIMESTAMP_NS",
        "(([s])::VARCHAR)::TIMESTAMP_NS",
        "CAST(COALESCE(CAST([s] AS VARCHAR)) AS TIMESTAMP_MS)",
        "[s]::STRING::TIMESTAMP_S",
        "[b] AND ([s])::TIMESTAMP_NS IS NULL",  # AND, NOT, OR before ( are no call
        "NOT ([s])::TIMESTAMP_NS IS NULL",
        "[b] OR ([s])::TIMESTAMP_MS IS NULL",
        # text types with a length or of more words
        "CAST(CAST([s] AS VARCHAR(10)) AS TIMESTAMP_NS)",
        "[s]::VARCHAR(10)::TIMESTAMP_NS",
        "CAST([s] AS CHARACTER VARYING)::TIMESTAMP_NS",
        "CAST([s] AS CHAR(5))::TIMESTAMP_MS",
        "CAST([s] AS NVARCHAR(50))::TIMESTAMP_NS",
        "[s]::CHARACTER VARYING(20)::TIMESTAMP_NS",
        "TRY_CAST([s] AS NATIONAL CHARACTER VARYING)::TIMESTAMP_NS",
        "CAST([s]::VARCHAR (10) AS TIMESTAMP_NS)",
        "[s]::NCHAR(5)::TIMESTAMP_S",
        "CAST([s] AS CHAR VARYING(5))::TIMESTAMP_NS",
    ],
)
def test_a_column_made_a_fine_date_time_through_a_cast_to_text_keeps_duckdbs_message(formula):
    """CAST(CAST([s] AS VARCHAR) AS TIMESTAMP_NS) said "write TRY_CAST([s] AS BIGINT)", which empties all
    values: DuckDB leaves out a cast of a text to text and a COALESCE of one value, so its message names
    the source column [s], which the formula makes such a date-time."""
    assert _message(formula, TEXT_CASTS) == "Could not convert string 'abc' to INT64 when casting from source column s"


@pytest.mark.parametrize(
    "formula",
    [
        "[n] = [s] AND UPPER([s])::TIMESTAMP_NS IS NULL",  # the value made a date-time is UPPER([s])
        "[n] = [s] AND COALESCE([s], [t])::TIMESTAMP_NS IS NULL",  # a COALESCE of two values
        "[n] = [s] AND CAST([s] AS INTEGER)::TIMESTAMP_NS IS NULL",  # a cast to no text
        "[n] = [s] AND [s]::VARCHAR IS NULL",
        "[n] = [s] AND CAST([s] AS DECIMAL(10, 2))::TIMESTAMP_NS IS NULL",  # a type with a length that is no text
        "[n] = [s] AND [s]::DECIMAL(10, 2)::TIMESTAMP_NS IS NULL",
    ],
)
def test_a_column_compared_with_a_number_beside_other_casts_keeps_the_plain_message(formula):
    assert _message(formula, TEXT_CASTS).startswith("[s] holds texts that are not whole numbers, such as '2025-01-01'")


@pytest.mark.parametrize("formula", ["[s] LIKE ([Prefix]) + '%'", "[s] ILIKE ([Prefix]) + '%'", "[s] GLOB ([Prefix]) + '*'"])
def test_a_group_after_like_is_a_value(formula):
    """LIKE, ILIKE and GLOB before ( are no function: ([Prefix]) is the value of + there."""
    table = pl.DataFrame({"s": ["ab", "b"], "Prefix": ["a", "b"]})
    assert _message(formula, table).startswith("[Prefix] holds text: to join text use || or CONCAT()")


def test_a_group_after_between_is_a_value():
    """BETWEEN before ( is no function: ([s]) is the value of + there."""
    assert _message("[n] BETWEEN ([s]) + 1 AND 5", TEXT_CASTS).startswith("[s] holds text: to join text use || or CONCAT()")


def test_the_texts_in_values_made_fine_date_times_are_found_quickly():
    """The check of a written text against the values made a date-time in ns, ms or s looked at each
    pair: 8,000 texts beside 8,000 casts took 3.3 seconds (0.2 now), in a formula that fails."""
    formula = " OR ".join(["([n] = 'x' OR CAST('2025-01-01' AS TIMESTAMP_NS) IS NULL)"] * 8_000)
    tokens = expressions.tokenize(formula)
    started = time.process_time()  # the CPU time of this process: other programs on a busy PC don't count
    assert not expressions._made_fine(formula, tokens, None, "x")
    assert time.process_time() - started < 1.5


def test_a_typed_date_is_not_the_column_date():
    """DATE '2025-01-01' is a date written in the formula, also beside a column named Date."""
    numbers = PARTS.with_columns(pl.Series("Date", [20250101, 20250201]))
    assert _message("[Day] >= DATE '2025-01-01' AND [Day] + 1 > 5", numbers) == "a date and a whole number can't be compared"
    dates = PARTS.with_columns(pl.Series("Date", [dt.date(2025, 1, 1), None]))
    assert _message("[n] * DATE '2025-01-01'", dates) == "* gets a date where it needs numbers or time spans"


@pytest.mark.parametrize(
    ("formula", "expected"),
    [
        ("AGE([Day], [n])", "AGE needs dates, but [n] holds whole numbers"),  # a date where a date-time is wanted
        ("Day > 5", "[Day] holds dates, which can't be compared with a whole number: compare it with a date, such as DATE "
         "'2025-12-31'"),  # a column without brackets
        ("[n] IN (1, 2) AND CAST(5 AS DATE) > [Day]", "a whole number can't become a date"),  # an IN list of numbers
        ("[Name] = 'x' AND [Day] > 5", "[Day] holds dates, which can't be compared with a whole number: compare it with a date, "
         "such as DATE '2025-12-31'"),  # a comparison of a column of a third type
        ("[Store] = 1 AND [Day] > 5", "[Day] holds dates, which can't be compared with a whole number: compare it with a date, "
         "such as DATE '2025-12-31'"),  # a right comparison of a column of one of the two types
        ("NOT [Day] > 5", "[Day] holds dates, which can't be compared with a whole number: compare it with a date, such as "
         "DATE '2025-12-31'"),  # NOT before a whole value
        ("([Day]) > 5", "[Day] holds dates, which can't be compared with a whole number: compare it with a date, such as DATE "
         "'2025-12-31'"),  # a column in parentheses is all of the value
        ("5 < (([Day]))", "[Day] holds dates, which can't be compared with a whole number: compare it with a date, such as "
         "DATE '2025-12-31'"),
        ("YEAR([Day]) > DATE '2025-01-01'", "a whole number and a date can't be compared"),  # the ( ) of a call: no column
    ],
)
def test_messages_that_take_the_types_of_columns_into_account(formula, expected):
    assert _message(formula) == expected


ADVISED = pl.DataFrame(
    {
        "s": ["abc", "defg"],
        "Name": ["2", "3"],
        "f": [1.25, 2.5],
        "n": [1, 2],
        "b": [True, False],
        "Day": [dt.date(2025, 1, 31), None],
        "When": [dt.datetime(2025, 1, 1, 8), None],
        "T": [dt.time(8), None],
        "Ls": [["1", "2"], ["x"]],
        "Cat": pl.Series(["2", "3"], dtype=pl.Categorical),
        "En": pl.Series(["2", "3"], dtype=pl.Enum(["2", "3"])),
        "DayTxt": ["2025-01-31", "2024-12-01"],
        "Span": [dt.timedelta(hours=1), None],
        "SpanTxt": ["1 hour", "2 days"],
    }
)


@pytest.mark.parametrize(
    ("formula", "message", "advised"),
    [
        ("LEFT([s], [Name])", "LEFT needs whole numbers, but [Name] holds text: change its type to a whole number before this "
         "step, or write CAST([Name] AS BIGINT)", "LEFT([s], CAST([Name] AS BIGINT))"),
        ("REPEAT('a', [Name])", "REPEAT needs whole numbers, but [Name] holds text: change its type to a whole number before "
         "this step, or write CAST([Name] AS BIGINT)", "REPEAT('a', CAST([Name] AS BIGINT))"),
        ("ROUND([f], [Name])", "ROUND needs whole numbers, but [Name] holds text: change its type to a whole number before this "
         "step, or write CAST([Name] AS INTEGER)", "ROUND([f], CAST([Name] AS INTEGER))"),  # not BIGINT: no such ROUND
        ("LPAD([s], [Name], '0')", "LPAD needs whole numbers, but [Name] holds text: change its type to a whole number before "
         "this step, or write CAST([Name] AS INTEGER)", "LPAD([s], CAST([Name] AS INTEGER), '0')"),
        ("SUBSTRING([s], [Name], [Name])", "SUBSTRING needs whole numbers, but [Name] holds text: change its type to a whole "
         "number before this step, or write CAST([Name] AS BIGINT)", "SUBSTRING([s], CAST([Name] AS BIGINT), CAST([Name] AS BIGINT))"),
        ("ROUND([Name], 2)", "ROUND needs numbers, but [Name] holds text: change its type to a number before this step, or write "
         "CAST([Name] AS DOUBLE)", "ROUND(CAST([Name] AS DOUBLE), 2)"),
        ("[b] + [n]", "+ needs numbers, but [b] holds true or false values: write CAST([b] AS INTEGER), which makes true 1 and "
         "false 0", "CAST([b] AS INTEGER) + [n]"),  # not "or dates": DATE + INTEGER takes no BIGINT
        ("[b] & 3", "& needs whole numbers, but [b] holds true or false values: write CAST([b] AS INTEGER), which makes true 1 "
         "and false 0", "CAST([b] AS INTEGER) & 3"),
        ("REPLACE([s], [Day], 'x')", "REPLACE needs text, but [Day] holds dates: write CAST([Day] AS VARCHAR)",
         "REPLACE([s], CAST([Day] AS VARCHAR), 'x')"),  # it said "REPLACE needs a date, but [s] holds text"
        # a column of categories is a text, also in its right place: LEFT([s], [Cat]) named [s], whose CAST then failed
        ("LEFT([s], [Cat])", "LEFT needs whole numbers, but [Cat] holds text: change its type to a whole number before this "
         "step, or write CAST([Cat] AS BIGINT)", "LEFT([s], CAST([Cat] AS BIGINT))"),
        ("RIGHT([s], [En])", "RIGHT needs whole numbers, but [En] holds text: change its type to a whole number before this "
         "step, or write CAST([En] AS BIGINT)", "RIGHT([s], CAST([En] AS BIGINT))"),
        ("[n] > [Cat]", "[Cat] holds text, not numbers: change its type to a number before this step, or write CAST([Cat] AS "
         "DOUBLE)", "[n] > CAST([Cat] AS DOUBLE)"),
        # a column in parentheses is all of the value
        ("LEFT([s], ([Name]))", "LEFT needs whole numbers, but [Name] holds text: change its type to a whole number before "
         "this step, or write CAST([Name] AS BIGINT)", "LEFT([s], (CAST([Name] AS BIGINT)))"),
        ("([Name]) // 5", "[Name] holds text, not numbers: change its type to a number before this step, or write "
         "CAST([Name] AS DOUBLE)", "(CAST([Name] AS DOUBLE)) // 5"),
        ("[n] > ([Name])", "[Name] holds text, not numbers: change its type to a number before this step, or write "
         "CAST([Name] AS DOUBLE)", "[n] > (CAST([Name] AS DOUBLE))"),
        ("EXTRACT(YEAR FROM ([DayTxt]))", "EXTRACT needs a date, but [DayTxt] holds text: change its type to a date before "
         "this step, or write CAST([DayTxt] AS DATE)", "EXTRACT(YEAR FROM (CAST([DayTxt] AS DATE)))"),
        # the values of BETWEEN, GREATEST, COALESCE and CASE
        ("[n] BETWEEN [Name] AND 20", "[Name] holds text, not numbers: change its type to a number before this step, or write "
         "CAST([Name] AS DOUBLE)", "[n] BETWEEN CAST([Name] AS DOUBLE) AND 20"),
        ("[n] = 1 AND [Name] > 1", "[Name] holds text, not numbers: change its type to a number before this step, or write "
         "CAST([Name] AS DOUBLE)", "[n] = 1 AND CAST([Name] AS DOUBLE) > 1"),  # a comparison of two numbers is not it
        ("GREATEST([n], [Name])", "[Name] holds text, not numbers: change its type to a number before this step, or write "
         "CAST([Name] AS DOUBLE)", "GREATEST([n], CAST([Name] AS DOUBLE))"),
        ("COALESCE([Day], [DayTxt])", "[DayTxt] holds text, not a date: change its type to a date before this step, or "
         "write CAST([DayTxt] AS DATE)", "COALESCE([Day], CAST([DayTxt] AS DATE))"),
        ("CASE WHEN [n] > 1 THEN [Day] ELSE [DayTxt] END", "[DayTxt] holds text, not a date: change its type to a date "
         "before this step, or write CAST([DayTxt] AS DATE)", "CASE WHEN [n] > 1 THEN [Day] ELSE CAST([DayTxt] AS DATE) END"),
        # + and - with a date, a date-time or a time span: what the other value takes there
        ("[Span] + [SpanTxt] > INTERVAL 1 HOUR", "[SpanTxt] holds text, not a time span: write CAST([SpanTxt] AS INTERVAL)",
         "[Span] + CAST([SpanTxt] AS INTERVAL) > INTERVAL 1 HOUR"),  # it said CAST AS DATE: a date-time, no time span
        ("[When] + [SpanTxt]", "[SpanTxt] holds text, not a time span: write CAST([SpanTxt] AS INTERVAL)",
         "[When] + CAST([SpanTxt] AS INTERVAL)"),  # it said CAST AS DATE: no date-time + date
        ("[Day] - [DayTxt]", "[DayTxt] holds text, not a date: change its type to a date before this step, or write "
         "CAST([DayTxt] AS DATE)", "[Day] - CAST([DayTxt] AS DATE)"),
        ("[DayTxt] + INTERVAL 1 MONTH", "[DayTxt] holds text, not a date-time: change its type to a date-time before this "
         "step, or write CAST([DayTxt] AS TIMESTAMP)", "CAST([DayTxt] AS TIMESTAMP) + INTERVAL 1 MONTH"),  # a date-time that moves
        ("[SpanTxt] - [Span] > INTERVAL 0 HOUR", "[SpanTxt] holds text, not a time span: write CAST([SpanTxt] AS INTERVAL)",
         "CAST([SpanTxt] AS INTERVAL) - [Span] > INTERVAL 0 HOUR"),  # compared with a time span: a time span (a date-time failed)
        ("INTERVAL 0 HOUR < [SpanTxt] - [Span]", "[SpanTxt] holds text, not a time span: write CAST([SpanTxt] AS INTERVAL)",
         "INTERVAL 0 HOUR < CAST([SpanTxt] AS INTERVAL) - [Span]"),
        ("[SpanTxt] + [Span] > [Span]", "[SpanTxt] holds text, not a time span: write CAST([SpanTxt] AS INTERVAL)",
         "CAST([SpanTxt] AS INTERVAL) + [Span] > [Span]"),
        ("[DayTxt] + [Span] > TIMESTAMP '2025-01-01'", "[DayTxt] holds text, not a date-time: change its type to a date-time "
         "before this step, or write CAST([DayTxt] AS TIMESTAMP)", "CAST([DayTxt] AS TIMESTAMP) + [Span] > TIMESTAMP '2025-01-01'"),
    ],
)
def test_the_advice_of_a_message_works(formula, message, advised):
    """LEFT([s], [Name]) named [s] too and said "write CAST([s] AS DOUBLE)"; REPEAT and ROUND said
    CAST AS DOUBLE, which gives no variant of them. The message names the value that is wrong, when
    a column is all of it, and the CAST it names gives a type that the function takes."""
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(ADVISED, formula)
    assert str(raised.value) == f"Formula error: {message}\nFormula: {formula}"
    expressions.evaluate(ADVISED, advised)  # works


def test_a_time_span_plus_a_text_advises_a_time_span():
    """[Span] + [s] said "write CAST([s] AS DATE)": a time span plus a date is a date-time. A text after a
    time span is one too (the result of the advice is a time span), a text before it a date-time that
    moves (CAST AS DATE dropped its time of day: '2025-01-01 09:00' + 1 hour gave 01:00)."""
    for formula in ("[Span] + [SpanTxt]", "[Span] - [SpanTxt]"):
        with pytest.raises(ActionError, match=r"^Formula error: \[SpanTxt\] holds text, not a time span: write CAST\(\[SpanTxt\] AS INTERVAL\)"):
            expressions.evaluate(ADVISED, formula)
    assert expressions.evaluate(ADVISED, "TYPEOF([Span] + CAST([SpanTxt] AS INTERVAL))").to_list() == ["INTERVAL", "INTERVAL"]
    with pytest.raises(ActionError, match=r"^Formula error: \[SpanTxt\] holds text, not a date-time: .* CAST\(\[SpanTxt\] AS TIMESTAMP\)"):
        expressions.evaluate(ADVISED, "[SpanTxt] + [Span]")
    when = pl.DataFrame({"WhenTxt": ["2025-01-01 09:00"], "Span": [dt.timedelta(hours=1)]})
    assert expressions.evaluate(when, "CAST([WhenTxt] AS TIMESTAMP) + [Span]").to_list() == [dt.datetime(2025, 1, 1, 10)]


@pytest.mark.parametrize(
    ("text", "formula", "message", "advised"),
    [
        ("09:00", "[s] > TIME '08:00:00'", "[s] holds text, not a time: write CAST([s] AS TIME)", "CAST([s] AS TIME) > TIME '08:00:00'"),
        ("2025-01-01 09:00", "[s] > TIMESTAMP '2025-01-01 08:00:00'", "[s] holds text, not a date-time: change its type to a "
         "date-time before this step, or write CAST([s] AS TIMESTAMP)", "CAST([s] AS TIMESTAMP) > TIMESTAMP '2025-01-01 08:00:00'"),
        ("2 hours", "[s] > INTERVAL 1 HOUR", "[s] holds text, not a time span: write CAST([s] AS INTERVAL)",
         "CAST([s] AS INTERVAL) > INTERVAL 1 HOUR"),
        ("2025-01-02", "[s] > DATE '2025-01-01'", "[s] holds text, not a date: change its type to a date before this step, or "
         "write CAST([s] AS DATE)", "CAST([s] AS DATE) > DATE '2025-01-01'"),
    ],
)
def test_a_text_compared_with_a_time_or_a_date_time_says_how_to_make_it_one(text, formula, message, advised):
    """It always said "not a date ... CAST AS DATE": a date can't be compared with a time or a time
    span, and a date for a date-time drops its time ('2025-01-01 09:00' was not later than 08:00).
    Change type makes no times or time spans: only the CAST is named for them."""
    df = pl.DataFrame({"s": [text]})
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(df, formula)
    assert str(raised.value) == f"Formula error: {message}\nFormula: {formula}"
    assert expressions.evaluate(df, advised).to_list() == [True]
    with pytest.raises(ActionError, match=r"^Formula error: \[s\] holds texts that are not times, such as 'x', but the formula "
                       r"uses its values as times: write TRY_CAST\(\[s\] AS TIME\), which makes such texts empty"):
        expressions.evaluate(pl.DataFrame({"s": ["x"]}), "CAST([s] AS TIME)")


def test_a_time_with_nanoseconds_minus_a_date_gets_no_hint_that_fails():
    """The hint for times with nanoseconds said "write CAST([N] AS TIME)" also for [N] - DATE ...,
    which no time can do."""
    df = pl.DataFrame({"N": pl.Series([8 * 3600 * 10**9 + 1], dtype=pl.Int64).cast(pl.Time)})
    with pytest.raises(ActionError, match=r"^Formula error: No function matches the given name and argument types '-\(TIME_NS, DATE\)'"):
        expressions.evaluate(df, "[N] - DATE '2025-01-01'")
    with pytest.raises(ActionError, match=r"^Formula error: \[N\] holds times with nanoseconds, .* write CAST\(\[N\] AS TIME\)"):
        expressions.evaluate(df, "[N] - INTERVAL 1 HOUR")
    assert expressions.evaluate(df, "CAST([N] AS TIME) - INTERVAL 1 HOUR").to_list() == [dt.time(7, 0)]


@pytest.mark.parametrize(
    ("formula", "message"),
    [
        ("STRPTIME([Day], '%d.%m.%Y')", "STRPTIME reads dates and times from text, but [Day] holds dates already"),
        ("STRPTIME([When], '%d.%m.%Y')", "STRPTIME reads dates and times from text, but [When] holds date-times already"),
        ("STRPTIME([T], '%H')", "STRPTIME reads dates and times from text, but [T] holds times already"),
        ("STRPTIME([n], '%Y')", "STRPTIME reads dates and times from text, but [n] holds whole numbers"),
        ("STRFTIME([Day], [n])", "STRFTIME needs its format as a text in quotes there, such as '%d.%m.%Y', but [n] holds whole "
         "numbers"),
        ("STRPTIME([s], [Day])", "STRPTIME needs its format as a text in quotes there, such as '%d.%m.%Y', but [Day] holds "
         "dates"),  # it said "STRPTIME needs a date, but [s] holds text"
        ("TRY_STRPTIME([s], [n])", "TRY_STRPTIME needs its format as a text in quotes there, such as '%d.%m.%Y', but [n] holds "
         "whole numbers"),  # CAST([n] AS VARCHAR), which it said, gives no format written in the formula
        ("LEFT([s], [Day])", "LEFT needs whole numbers, but [Day] holds dates"),  # it said "write CAST([s] AS DATE)"
        ("SUBSTRING([s], [Day], 1)", "SUBSTRING needs whole numbers, but [Day] holds dates"),
        ("LIST_SUM([Ls])", "LIST_SUM needs numbers in its list, but the list holds text"),  # DuckDB names SUM
        ("list_avg([Ls])", "list_avg needs numbers in its list, but the list holds text"),
        ("[Day] = '2025-02-30'", "'2025-02-30' is not a date, but the formula needs a date there"),
        ("[When] = '2025-13-01'", "'2025-13-01' is not a date-time, but the formula needs a date-time there"),
        ("(SELECT CAST(x AS DATE) FROM (SELECT 5 AS x))", "a whole number can't become a date"),  # x: no column of the table
        ("(SELECT CAST(y AS INTEGER) FROM (SELECT 'a' AS y))", "'a' is not a whole number, but the formula needs a whole number "
         "there"),
        # a text made by a function or an operator: no column inside it is named, its CAST would fail
        ("SUBSTRING([s], LEFT([Name], 1), 2)", "SUBSTRING gets text where whole numbers are needed: write CAST(... AS BIGINT)"),
        ("LEFT([s], LEFT([Name], 1))", "LEFT gets text where whole numbers are needed: write CAST(... AS BIGINT)"),
        ("REPEAT([s], UPPER([Name]))", "REPEAT gets text where whole numbers are needed: write CAST(... AS BIGINT)"),
        ("LPAD([s], CAST([n] AS VARCHAR), '0')", "LPAD gets text where whole numbers are needed: write CAST(... AS INTEGER)"),
        ("ABS(LEFT([Name], 1))", "ABS gets text where numbers are needed: write CAST(... AS DOUBLE)"),
        ("UPPER([Name]) // 5", "a text is used where numbers are needed: write CAST(... AS DOUBLE)"),
        ("EXTRACT(YEAR FROM LEFT([DayTxt], 10))", "EXTRACT gets text where a date is needed: write CAST(... AS DATE)"),
        ("[Day] > LEFT([DayTxt], 10)", "a text is used where a date is needed: write CAST(... AS DATE)"),
        ("[n] >= REPEAT([Name], 2)", "a text is used where numbers are needed: write CAST(... AS DOUBLE)"),
        ("[n] BETWEEN LEFT([Name], 1) AND 20", "a text is used where numbers are needed: write CAST(... AS DOUBLE)"),
        ("GREATEST([n], LEFT([Name], 1))", "a text is used where numbers are needed: write CAST(... AS DOUBLE)"),
        ("COALESCE([Day], LEFT([DayTxt], 10))", "a text is used where a date is needed: write CAST(... AS DATE)"),
        ("[n] > [Name] || '0'", "a text is used where numbers are needed: write CAST(... AS DOUBLE)"),
        ("[s] = UPPER([Name]) AND [n] > [Name]", "a text is used where numbers are needed: write CAST(... AS DOUBLE)"),  # 2 can be it
        ("[n] > TRIM([Name]) OR [n] > [Name]", "a text is used where numbers are needed: write CAST(... AS DOUBLE)"),  # TRIM first
        # the part of a date: CAST([n] AS VARCHAR) gave "extract specifier "1" not recognized"
        ("DATE_DIFF([n], [Day], [Day])", "DATE_DIFF needs the part of a date as a text in quotes there, such as 'day', but [n] "
         "holds whole numbers"),
        ("DATE_TRUNC([n], [Day])", "DATE_TRUNC needs the part of a date as a text in quotes there, such as 'day', but [n] holds "
         "whole numbers"),
        ("DATE_PART([Day], [Day])", "DATE_PART needs the part of a date as a text in quotes there, such as 'day', but [Day] "
         "holds dates"),
    ],
)
def test_messages_without_advice_that_fails(formula, message):
    """STRPTIME([Day], '%d.%m.%Y') said "write CAST([Day] AS VARCHAR)", which gives 2025-01-31, a text
    in another format; the format of STRFTIME and STRPTIME must be written in the formula; a text in
    its place was named for a date elsewhere (LEFT([s], [Day]) said "write CAST([s] AS DATE)");
    LIST_SUM([Ls]) said "SUM gets text ... write CAST(... AS DOUBLE)"; a date out of range kept
    DuckDB's words; a column of a query in the formula was named as one of the table; a column inside
    a text that a function or an operator makes was named ([n] >= REPEAT([Name], 2) said "write
    CAST([Name] AS DOUBLE)"); the part of a date got "write CAST([n] AS VARCHAR)"."""
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(ADVISED, formula)
    assert str(raised.value) == f"Formula error: {message}\nFormula: {formula}"


def test_a_text_where_strftime_needs_a_date_gets_the_cast_to_a_date():
    """STRFTIME can take its format first: for a text and a format DuckDB can't choose between those
    variants and lists only them, which take that text. The message stays the one for a text where a
    date is needed, and its CAST works for a text that is a date."""
    df = pl.DataFrame({"s": ["2025-01-31"]})
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(df, "STRFTIME([s], '%Y')")
    assert str(raised.value).startswith(
        "Formula error: STRFTIME needs a date, but [s] holds text: change its type to a date before this step, or write "
        "CAST([s] AS DATE)"
    )
    assert expressions.evaluate(df, "STRFTIME(CAST([s] AS DATE), '%Y')").to_list() == ["2025"]


def test_a_formula_is_split_into_tokens_once(monkeypatch):
    """The checks of a formula look at its tokens about ten times: the step of a filter of 20,000
    texts took a second more on a million rows. Each evaluate splits a formula once."""
    split = []
    real = expressions._tokenize
    monkeypatch.setattr(expressions, "_tokenize", lambda text: split.append(text) or real(text))
    formula = "[s] IN ('a', 'b') AND length([s]) > 0"
    for _ in range(2):
        assert expressions.evaluate(pl.DataFrame({"s": ["a", "c"]}), formula).to_list() == [True, False]
    assert split.count(formula) == 2
    assert expressions.tokenize(formula) == real(formula)  # outside evaluate, as before


def test_a_time_of_day_is_compared_with_a_time():
    """Polars' times are TIME_NS for DuckDB, which compares them with a time such as TIME '12:00:00'
    only by = and IN: [T] > TIME '12:00:00' stopped with "Cannot compare values of type TIME_NS and
    type TIME", also BETWEEN, [T] + INTERVAL 1 HOUR and DATE '2025-01-01' + [T]. Times without
    nanoseconds go as TIME now. Times with nanoseconds keep them, and so do the times of a formula with
    TIME_NS (DuckDB compares a TIME with a TIME_NS to the microsecond); the message says what to do."""
    hours = [8 * 3600 * 10**9, 13 * 3600 * 10**9, None]
    df = pl.DataFrame({
        "T": pl.Series(hours, dtype=pl.Int64).cast(pl.Time),
        "N": pl.Series([8 * 3600 * 10**9 + 1, 1, None], dtype=pl.Int64).cast(pl.Time),
    })  # fmt: skip
    assert expressions.evaluate(df, "[T] > TIME '12:00:00'").to_list() == [False, True, None]
    assert expressions.evaluate(df, "[T] BETWEEN TIME '07:00' AND TIME '09:00'").to_list() == [True, False, None]
    assert expressions.evaluate(df, "[T] + INTERVAL 1 HOUR").to_list() == [dt.time(9), dt.time(14), None]
    assert expressions.evaluate(df, "STRFTIME(DATE '2025-01-01' + [T], '%H:%M')").to_list() == ["08:00", "13:00", None]
    assert expressions.evaluate(df, "[T]").cast(pl.Int64).to_list() == hours
    assert expressions.evaluate(df, "[N]").cast(pl.Int64).to_list() == [8 * 3600 * 10**9 + 1, 1, None]  # with its nanoseconds
    assert expressions.evaluate(df, "[T] > [N]").to_list() == [False, True, None]  # both as TIME_NS, as before
    assert expressions.evaluate(df, "[N] = TIME_NS '08:00:00.000000001'").to_list() == [True, False, None]
    plain = df.select("T")
    assert expressions.evaluate(plain, "[T] = TIME_NS '08:00:00.000000001'").to_list() == [False, False, None]
    assert expressions.evaluate(plain, "[T] < TIME_NS '08:00:00.000000001'").to_list() == [True, False, None]
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(plain, "[T] > TIME '12:00:00' AND [T] <> TIME_NS '08:00:00.000000001'")
    assert str(raised.value).startswith(
        "Formula error: a formula with TIME_NS gets the times of day as TIME_NS, which it compares with a TIME only by "
        "= and IN: write its times all as TIME_NS, such as TIME_NS '12:00:00'"
    )
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(df, "[N] > TIME '08:00:00'")
    assert str(raised.value).startswith(
        "Formula error: [N] holds times with nanoseconds, which a formula compares with a time only by = and IN: "
        "write CAST([N] AS TIME), or a time as TIME_NS '12:00:00'"
    )
    assert expressions.evaluate(df, "CAST([N] AS TIME) > TIME '08:00:00'").to_list()[1:] == [False, None]


def test_times_in_lists_and_records_are_read_as_in_0_6_3():
    """The times of a list or a record stay times with nanoseconds for DuckDB (TIME_NS), and a time
    column went as TIME: list_contains([L], [T]) stopped with "Cannot deduce template type 'T'",
    [S].t > [T] with "Cannot compare values of type TIME_NS and type TIME". A formula that reads a
    list or a record of times gets its times as in 0.6.3."""
    df = pl.DataFrame({
        "T": [dt.time(8), dt.time(13)],
        "L": [[dt.time(8)], [dt.time(9)]],
        "A": pl.Series([[dt.time(8), dt.time(9)], [dt.time(13), dt.time(14)]], dtype=pl.Array(pl.Time, 2)),
        "S": [{"t": dt.time(8)}, {"t": dt.time(14)}],
        "LS": [[{"t": dt.time(8)}], [{"t": dt.time(9)}]],
    })  # fmt: skip
    for formula, values in (
        ("list_contains([L], [T])", [True, False]),
        ("list_contains([A], [T])", [True, True]),
        ("struct_extract([S], 't') > [T]", [False, True]),
        ("[S].t > [T]", [False, True]),
        ("list_contains(list_transform([LS], x -> x.t), [T])", [True, False]),
        ("[T] > TIME '12:00:00'", [False, True]),  # no list or record read: as TIME
        ("list_contains(#3, [T])", [True, False]),  # the list by its position (#1 is the row number)
    ):
        assert expressions.evaluate(df, formula).to_list() == values, formula


def test_the_nanosecond_hint_is_for_times_against_times_and_names_their_columns():
    """Every message of DuckDB with TIME_NS got the hint, and it named a column of times with
    nanoseconds that the formula didn't use: QUARTER(TIME_NS '12:00:00') said "[N] holds times with
    nanoseconds". A column of such times named Time, Hour or Interval made [T] > TIME '12:00:00'
    stop, as the formula's words name it. The hint is for a time with nanoseconds against one
    without (also in GREATEST and LEAST; not against a TIMETZ, where a CAST AS TIME doesn't help),
    and names the columns that the formula names, none where it names [T] too (its CAST would be the
    one that helps); only these columns decide how [T] is read."""
    ns = pl.Series([8 * 3600 * 10**9 + 1, 9 * 3600 * 10**9], dtype=pl.Int64).cast(pl.Time)
    df = pl.DataFrame({"N": ns, "When": [dt.datetime(2025, 1, 1, 8)] * 2, "T": [dt.time(8), dt.time(13)], "S": [{"t": dt.time(8)}, {"t": dt.time(14)}]})
    for formula, start in (
        ("QUARTER(TIME_NS '12:00:00')", "Formula error: QUARTER gets a time where it needs dates or time spans\n"),
        ("[N] = [When]", "Formula error: [N] holds times, which can't become date-times\n"),
        ("[N] > TIME '12:00:00'", "Formula error: [N] holds times with nanoseconds, which a formula compares with a time only by = and IN"),
        ("[T] > TIME '12:00:00' AND [N] IS NOT NULL", "Formula error: a time with nanoseconds is compared with a time only by"),
        ("[S].t > TIME '12:00:00' AND [N] IS NOT NULL", "Formula error: a time with nanoseconds is compared with a time only by"),
        ("GREATEST([N], TIME '12:00:00')", "Formula error: [N] holds times with nanoseconds, which a formula compares"),
        ("[N] > TIMETZ '12:00:00+01'", "Formula error: Cannot compare values of type TIME_NS and type TIME WITH TIME ZONE"),
        ("COALESCE(*COLUMNS('N')) > TIME '12:00:00'", "Formula error: a time with nanoseconds is compared with a time only by = and IN"),
    ):
        with pytest.raises(ActionError) as raised:
            expressions.evaluate(df, formula)
        assert str(raised.value).startswith(start), (formula, str(raised.value))
    assert expressions.evaluate(df, "[T] > TIME '12:00:00'").to_list() == [False, True]  # [N] is not read
    for other in ("Time", "Hour", "Interval"):
        named = pl.DataFrame({"T": [dt.time(8), dt.time(13)], other: ns})
        assert expressions.evaluate(named, "[T] > TIME '12:00:00'").to_list() == [False, True], other
        assert expressions.evaluate(named, "[T] + INTERVAL 1 HOUR").to_list() == [dt.time(9), dt.time(14)], other
        assert expressions.evaluate(named, f"[T] = [{other}]").to_list() == [False, False], other  # to the nanosecond


def test_the_hint_names_the_column_of_text_that_needs_another_type():
    """It named every column of text in the formula: IIF([Name] = 'x', [TextDate] > DATE ..., false)
    said "write CAST([Name] AS DATE)". A name with ] is written as a formula needs it: [a]]b]."""
    df = pl.DataFrame({"Name": ["x", "y"], "TextDate": ["2025-01-31", "2025-02-01"], "a]b": ["2025-01-01", None]})
    hint = "[TextDate] holds text, not a date: change its type to a date before this step, or write CAST([TextDate] AS DATE)"
    for formula in (
        "IIF([Name] = 'x', [TextDate] > DATE '2025-01-01', false)",
        "[Name] = 'x' AND TODAY() < [TextDate]",
        "[Name] = 'x' AND [TextDate] > CURRENT_DATE",
        "[TextDate] BETWEEN DATE '2025-01-01' AND DATE '2025-12-31'",
        "COALESCE([TextDate], DATE '2025-01-01')",
    ):
        with pytest.raises(ActionError) as raised:
            expressions.evaluate(df, formula)
        assert str(raised.value) == f"Formula error: {hint}\nFormula: {formula}"
    with pytest.raises(ActionError, match=r"^Formula error: QUARTER needs a date, but \[a\]\]b\] holds text: .* CAST\(\[a\]\]b\] AS DATE\)"):
        expressions.evaluate(df, "QUARTER([a]]b])")
    formula = "CASE WHEN [Name] = 'x' THEN [TextDate] ELSE DATE '2025-01-01' END"  # [TextDate] is all of a value of CASE
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(df, formula)
    assert str(raised.value) == f"Formula error: {hint}\nFormula: {formula}"


def test_plus_on_text_says_how_to_add_numbers():
    df = pl.DataFrame({"A": ["1", "2"], "B": ["3", "4"], "n": [1, 2]})
    with pytest.raises(ActionError) as raised:
        expressions.evaluate(df, "[A] + [B]")
    assert str(raised.value) == (
        "Formula error: [A] and [B] hold text: to join text use || or CONCAT(); to add numbers, change their type to "
        "numbers before this step, or write CAST([A] AS DOUBLE)\nFormula: [A] + [B]"
    )
    with pytest.raises(ActionError, match=r"^Formula error: \[A\] holds text: to join text use \|\| or CONCAT\(\); to add numbers"):
        expressions.evaluate(df, "[A] + [n]")
    with pytest.raises(ActionError, match=r"^Formula error: \+ adds numbers, but gets text: to join text use \|\|"):
        expressions.evaluate(df, "CAST([n] AS VARCHAR) + 1")


_WIDE_UNSIGNED = """
from decimal import Decimal
import polars as pl
from tafl.api import expressions

whole = pl.DataFrame({f"c{i}": pl.Series([1, 2], dtype=pl.UInt64) for i in range(4100)})
assert expressions.evaluate(whole, "LIST_SUM(LIST_VALUE(*COLUMNS(*)))").to_list() == [4100, 8200]
assert expressions.evaluate(whole, "-LIST_SUM(LIST_VALUE(*COLUMNS('c.*')))").to_list() == [-4100, -8200]
big = whole.with_columns(pl.Series("c0", [2**64 - 1, 2], dtype=pl.UInt64))  # all of them HUGEINT
assert expressions.evaluate(big, "-LIST_SUM(LIST_VALUE(*COLUMNS('c.*')))").to_list() == [-(2**64 - 1 + 4099), -8200]
columns = {f"d{i}": pl.Series([Decimal("1.5"), Decimal(2)], dtype=pl.Decimal(38, 18)) for i in range(4100)}
decimals = pl.DataFrame({**columns, "Big": pl.Series([Decimal(10**22), Decimal(2)], dtype=pl.Decimal(38, 0))})
found = expressions.evaluate(decimals, "[Big] = [d0] AND LIST_SUM(LIST_VALUE(*COLUMNS('d.*'))) > 0")
assert found.to_list() == [False, True], found
times = pl.DataFrame({f"t{i}": pl.Series([3600 * 10**9, None], dtype=pl.Int64).cast(pl.Time) for i in range(4100)})
assert expressions.evaluate(times, "COALESCE(*COLUMNS('t.*')) > TIME '00:30:00'").to_list() == [True, None]
assert expressions.evaluate(times, "[t4099] > TIME '00:30:00' AND #2 IS NOT NULL").to_list() == [True, False]  # all columns
"""


def test_a_formula_on_4000_unsigned_or_exact_decimal_columns():
    """Each such column gets a type of its own in DuckDB, also when a formula reads all of them
    (and again with the decimal places that their values use). In a process of its own, so that an
    end of the process shows as a failed test."""
    done = subprocess.run([sys.executable, "-c", _WIDE_UNSIGNED], capture_output=True, encoding="utf-8", errors="replace", timeout=300)
    assert done.returncode == 0, f"exit code {done.returncode:#x}: {done.stderr[-800:]}"


def _utc(*parts: int) -> dt.datetime:
    return dt.datetime(*parts, tzinfo=dt.UTC)


@pytest.mark.parametrize(
    ("zone", "local", "first", "second"),
    [
        ("Europe/Berlin", dt.datetime(2026, 10, 25, 2, 30), _utc(2026, 10, 25, 0, 30), _utc(2026, 10, 25, 1, 30)),
        ("Europe/Berlin", dt.datetime(2026, 10, 25, 2, 0), _utc(2026, 10, 25, 0, 0), _utc(2026, 10, 25, 1, 0)),  # the first minute
        ("Europe/Berlin", dt.datetime(2026, 10, 25, 2, 59, 59, 999_999), _utc(2026, 10, 25, 0, 59, 59, 999_999), _utc(2026, 10, 25, 1, 59, 59, 999_999)),
        ("America/New_York", dt.datetime(2026, 11, 1, 1, 30), _utc(2026, 11, 1, 5, 30), _utc(2026, 11, 1, 6, 30)),
        ("Australia/Lord_Howe", dt.datetime(2026, 4, 5, 1, 45), _utc(2026, 4, 4, 14, 45), _utc(2026, 4, 4, 15, 15)),  # half an hour
    ],
)
def test_moment_by_fold_tells_the_two_moments_of_a_repeated_time_apart(pc_zone, zone, local, first, second):
    """A time that the clock change repeats is two moments. By default it is the second, as formulas
    read it; with ``by_fold`` the date-time's fold says which: 0 the first, 1 the second (Python's
    rule). Date-time parameters keep their moment that way."""
    pc_zone(zone)
    assert expressions.moment(local)[0] == second
    assert expressions.moment(local, by_fold=True)[0] == first
    assert expressions.moment(local.replace(fold=1), by_fold=True)[0] == second
    assert expressions.moment(local.replace(fold=1))[0] == second  # without by_fold the fold doesn't count
    for moment in (first, second):  # a moment of its own: its pass, as Python reads it
        assert expressions._local_time(moment) == local and expressions._local_time(moment).fold == (moment == second)
        assert expressions.moment(expressions._local_time(moment), by_fold=True)[0] == moment
    assert expressions._local_time(local).fold == 1  # a local time alone: as formulas read it, the second


@pytest.mark.parametrize(
    ("zone", "local", "moment"),
    [
        ("Europe/Berlin", dt.datetime(2026, 10, 25, 1, 59, 59), _utc(2026, 10, 24, 23, 59, 59)),  # just before the repeated hour
        ("Europe/Berlin", dt.datetime(2026, 10, 25, 3, 0), _utc(2026, 10, 25, 2, 0)),  # just after it
        ("Europe/Berlin", dt.datetime(2026, 3, 29, 2, 30), _utc(2026, 3, 29, 1, 30)),  # skipped: moved on by the change, as before
        ("Europe/Berlin", dt.datetime(2026, 7, 1, 10, 0), _utc(2026, 7, 1, 8, 0)),
        ("UTC", dt.datetime(2026, 10, 25, 2, 30), _utc(2026, 10, 25, 2, 30)),
    ],
)
def test_moment_by_fold_of_a_time_that_happens_once_is_that_time(pc_zone, zone, local, moment):
    pc_zone(zone)
    for fold in (0, 1):
        assert expressions.moment(local.replace(fold=fold), by_fold=True)[0] == moment == expressions.moment(local)[0]
    assert expressions._local_time(local).fold == 1  # without a zone: as formulas read it
    if zone != "Europe/Berlin" or local.month != 3:  # not the skipped time: a moment of its own
        assert expressions._local_time(moment) == local and expressions._local_time(moment).fold == 1


@pytest.mark.parametrize(
    ("moment", "local"),
    [
        (_utc(1960, 1, 1), dt.datetime(1960, 1, 1, 1, 0)),  # before 1970: Python on Windows stops ("Invalid argument")
        (_utc(1975, 7, 1, 10), dt.datetime(1975, 7, 1, 11, 0)),  # no summer time in Germany then: not 12:00
        (_utc(1980, 7, 1, 10), dt.datetime(1980, 7, 1, 12, 0)),  # the first summer time
        (dt.datetime(2026, 7, 1, 10, tzinfo=dt.timezone(dt.timedelta(hours=-5))), dt.datetime(2026, 7, 1, 17, 0)),
    ],
)
def test_the_local_time_of_a_moment_has_the_clock_changes_of_its_year(pc_zone, moment, local):
    """As formulas read a moment in this PC's zone: with the rules of that year."""
    pc_zone("Europe/Berlin")
    assert expressions._local_time(moment) == local
    found = expressions.evaluate(pl.DataFrame({"x": [0]}), f"CAST(TIMESTAMPTZ '{moment.isoformat(sep=' ')}' AS TIMESTAMP)")
    assert found[0] == local


def test_a_local_time_beyond_the_years_1_to_9999_has_none(pc_zone):
    pc_zone("Asia/Tokyo")
    assert expressions._local_time(_utc(9999, 12, 31, 20)) is None  # 10000-01-01 05:00 in Tokyo
    assert expressions._local_time(_utc(9999, 12, 31, 14, 59)) == dt.datetime(9999, 12, 31, 23, 59)
    pc_zone("America/New_York")
    assert expressions._local_time(_utc(1, 1, 1, 1)) is None  # the year 0 in New York


def test_a_zoned_result_keeps_its_moment_for_parameters(pc_zone):
    """Only for a parameter's formula: its result with a time zone in UTC. Elsewhere it is this
    PC's local time, as before (the grid shows no zones)."""
    pc_zone("Europe/Berlin")
    one = pl.DataFrame({"x": [0]})
    formula = "TIMESTAMPTZ '2026-10-25 00:30:00+00'"
    assert expressions._evaluate_zoned(one, formula).to_list() == [_utc(2026, 10, 25, 0, 30)]
    assert expressions.evaluate(one, formula).to_list() == [dt.datetime(2026, 10, 25, 2, 30)]
    assert expressions._evaluate_zoned(one, "TIMESTAMP '2026-10-25 02:30:00'").to_list() == [dt.datetime(2026, 10, 25, 2, 30)]
    assert expressions._evaluate_zoned(one, "CAST(NULL AS TIMESTAMPTZ)").to_list() == [None]


ZONED = pl.DataFrame(
    {
        "At": pl.Series([dt.datetime(2026, 1, 1, 7, 30), dt.datetime(2026, 1, 1, 8, 30)]).dt.replace_time_zone("UTC"),
        "Local": pl.Series([dt.datetime(2026, 1, 1, 8, 30)] * 2).dt.replace_time_zone("Europe/Berlin"),
        "Day": [dt.date(2026, 1, 1), dt.date(2026, 1, 2)],
    }
)


@pytest.mark.parametrize(
    ("formula", "text", "shown"),
    [
        ("[At] = '2026-01-01 08:30'", "2026-01-01 08:30", "2026-01-01 08:30:00+00:00"),
        ("[At] >= '2026-01-01'", "2026-01-01", "2026-01-01 00:00:00+00:00"),
        ("\"At\" < '2026-01-01T08:30:15.5'::TIMESTAMP", "2026-01-01T08:30:15.5", "2026-01-01 08:30:15.5+00:00"),
        ("[Day] = '2026-01-01' AND [At] IS NOT NULL", "2026-01-01", "2026-01-01 00:00:00+00:00"),  # it can't tell which
        ("[At] = TIMESTAMPTZ '2026-01-01 08:30'", "2026-01-01 08:30", "2026-01-01 08:30:00+00:00"),  # read in this PC's zone too
        ("[At] < '2026-1-1 8:30:15.123456789'", "2026-1-1 8:30:15.123456789", "2026-01-01 08:30:15.123456789+00:00"),
    ],
)
def test_a_date_time_in_quotes_with_a_column_of_another_time_zone_gives_a_warning(pc_zone, formula, text, shown):
    """A formula reads a typed date-time in this PC's time zone: in a column in UTC it is another
    moment than the grid shows, without a word before. The real fix needs a design of its own."""
    pc_zone("Europe/Berlin")
    told = []
    expressions.evaluate(ZONED, formula, warn=told.append)
    assert told == [
        f"[At] is in the time zone UTC, but the formula reads '{text}' in this PC's time zone (Europe/Berlin): another "
        f"moment than the grid shows. For the time in [At], write it with the offset, e.g. '{shown}'"
    ]


@pytest.mark.parametrize(
    "formula",
    [
        "[Local] = '2026-01-01 08:30'",  # this PC's zone: the time as the grid shows it
        "[At] = TIMESTAMP '2026-01-01 08:30:00'",  # how a date-time parameter is written: a moment of this PC's clock
        "[At] = DATE '2026-01-01'",
        "[At] = '2026-01-01 08:30:00+00:00'",  # with its offset
        "[Day] = '2026-01-01'",  # no column with a time zone
        "[At] IS NOT NULL AND 'Rows of 2026' <> ''",
        "[At] = E'2026-01-01 08:30' OR [At] = $$2026-01-01 08:30$$",
    ],
)
def test_no_warning_without_a_date_time_in_quotes_for_a_column_of_another_zone(pc_zone, formula):
    pc_zone("Europe/Berlin")
    told = []
    expressions.evaluate(ZONED, formula, warn=told.append)
    assert told == []


def test_the_warning_of_a_typed_date_time_names_the_offset_of_its_day(pc_zone):
    pc_zone("UTC")
    told = []
    expressions.evaluate(ZONED, "[Local] = '2026-07-01 08:30'", warn=told.append)
    assert told[0].startswith("[Local] is in the time zone Europe/Berlin, but the formula reads '2026-07-01 08:30' in this PC's time zone (UTC)")
    assert told[0].endswith("e.g. '2026-07-01 08:30:00+02:00'")  # summer time in Berlin


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("2026-03-08 02:30", "2026-03-08 02:30:00-05:00"),  # skipped in New York: the offset before, read as 03:30
        ("2026-11-01 01:30", "2026-11-01 01:30:00-04:00"),  # repeated: the first
        ("1850-01-01 00:00", "1850-01-01 00:00:00-04:56:02"),  # the local mean time, with seconds
    ],
)
def test_the_example_offset_of_a_skipped_repeated_or_old_local_time(pc_zone, text, shown):
    pc_zone("Europe/Berlin")
    at = pl.Series([dt.datetime(2026, 1, 1, 8, 30)], dtype=pl.Datetime("us")).dt.replace_time_zone("America/New_York")
    told = []
    expressions.evaluate(pl.DataFrame({"At": at}), f"[At] > '{text}'", condition=True, warn=told.append)
    assert len(told) == 1 and told[0].endswith(f"e.g. '{shown}'")
    moment = expressions._connection().execute(f"SELECT epoch_us(TIMESTAMPTZ '{shown}')").fetchone()[0]
    assert moment == expressions._moments_in([dt.datetime.fromisoformat(text)], "America/New_York", ambiguous="earliest")[0]


@pytest.mark.parametrize(
    ("here", "zone"),
    [("Etc/UTC", "UTC"), ("Asia/Calcutta", "Asia/Kolkata"), ("US/Eastern", "America/New_York"), ("Europe/Berlin", "Europe/Copenhagen")],
)
@pytest.mark.parametrize("text", ["2026-01-01 08:30", "2026-03-08 02:30", "2026-11-01 01:30", "2026-03-29 02:30", "2026-10-25 02:30"])
def test_no_warning_for_another_name_of_this_pcs_clock(pc_zone, here, zone, text):
    """Etc/UTC and UTC are one clock, as are Berlin and Copenhagen since 1980: a typed date-time is
    the moment the grid shows, also when a clock change skips or repeats the time."""
    pc_zone(here)
    at = pl.Series([dt.datetime(2026, 1, 1, 8, 30)], dtype=pl.Datetime("us")).dt.replace_time_zone(zone)
    told = []
    expressions.evaluate(pl.DataFrame({"A": at}), f"[A] > '{text}'", condition=True, warn=told.append)
    assert told == []


def test_one_warning_for_a_formula_with_two_columns_of_other_zones(pc_zone):
    pc_zone("Europe/Berlin")
    at = pl.Series([dt.datetime(2026, 1, 1, 8, 30)], dtype=pl.Datetime("us")).dt.replace_time_zone("UTC")
    df = pl.DataFrame({"A": at, "B": at.dt.convert_time_zone("America/New_York")})
    told = []
    expressions.evaluate(df, "[A] > '2026-01-01 08:30' AND [B] > '2026-01-01 08:30'", condition=True, warn=told.append)
    assert len(told) == 1 and told[0].startswith("[A] is in the time zone UTC")


def test_the_warning_of_another_zone_needs_a_text_of_another_moment_there(pc_zone):
    """Berlin and London differ by an hour, but not 1945-05-01 (both double summer time): no
    warning for that text, a warning for one of another moment, which the example names."""
    pc_zone("Europe/Berlin")
    at = pl.Series([dt.datetime(2026, 1, 1, 8, 30)], dtype=pl.Datetime("us")).dt.replace_time_zone("Europe/London")
    df = pl.DataFrame({"A": at})
    told = []
    expressions.evaluate(df, "[A] > '1945-05-01 12:00'", condition=True, warn=told.append)
    assert told == []
    expressions.evaluate(df, "[A] > '1945-05-01 12:00' OR [A] > '2026-01-01 08:30'", condition=True, warn=told.append)
    assert len(told) == 1 and "reads '2026-01-01 08:30'" in told[0] and told[0].endswith("e.g. '2026-01-01 08:30:00+00:00'")


@pytest.mark.parametrize("winter", [1, 20, 21, 1000])
def test_the_warning_looks_at_every_date_time_in_quotes(pc_zone, winter):
    """Lagos is at +01:00 all year, as Berlin in winter: winter texts are the moments the grid shows,
    a summer one isn't. Before, only the first 20 texts were looked at: after 20 winter ones a summer
    one gave no warning (and the IN list found no row)."""
    pc_zone("Europe/Berlin")
    at = pl.Series([dt.datetime(2026, 7, 1, 8, 30)], dtype=pl.Datetime("us")).dt.replace_time_zone("Africa/Lagos")
    texts = [f"'{dt.date(2026, 1, 1) + dt.timedelta(days=day % 59)} 08:30'" for day in range(winter)] + ["'2026-07-01 08:30'"]
    told = []
    found = expressions.evaluate(pl.DataFrame({"L": at}), f"[L] IN ({', '.join(texts)})", condition=True, warn=told.append)
    assert found.to_list() == [False]  # 08:30 in Berlin's summer is 07:30 in Lagos
    assert len(told) == 1 and "reads '2026-07-01 08:30'" in told[0] and told[0].endswith("e.g. '2026-07-01 08:30:00+01:00'")


def test_steps_with_formulas_warn_about_a_typed_date_time(pc_zone, registry, tmp_path):
    """Calculate columns and Filter rows by formula; a date-time parameter in a formula is a moment
    of this PC's clock, as intended: no warning."""
    pc_zone("Europe/Berlin")
    ZONED.write_parquet(tmp_path / "zoned.parquet")
    project = Project(name="Zones")
    project.path = tmp_path / "zones.tafl"
    project.parameters = [Parameter("Cut", "2026-01-01 08:30")]
    steps = {
        "Calc": ("calc.columns", {"columns": [{"name": "Late", "formula": "[At] > '2026-01-01 08:00'"}]}),
        "Filter": ("rows.filter_formula", {"condition": "[At] > '2026-01-01 08:00'"}),
        "Parameter": ("rows.filter_formula", {"condition": "[At] > {Cut}"}),
    }
    for name, (action, params) in steps.items():
        table = project.add_table(name)
        project.add_step(table, "parquet.import", {"file": "zoned.parquet"})
        project.add_step(table, action, params)
    engine = Engine(project, registry)
    for name, warned in (("Calc", 1), ("Filter", 1), ("Parameter", 0)):
        result = engine.evaluate(name)
        warnings = [text for kind, text in result.steps[1].messages if kind == "warning"]
        assert len(warnings) == warned and all("[At] is in the time zone UTC" in text for text in warnings), (name, warnings)


def test_results_beyond_tafls_ranges_stop_the_formula():
    """Dates of the years 1 to 9999 (DuckDB goes on to the year 294,247: the grid couldn't show
    them), whole numbers of up to 38 digits (39 became text), date-times in nanoseconds within
    1677-09-22 to 2262-04-10 (others become microseconds)."""
    df = pl.DataFrame({"d": [dt.date(9999, 12, 31), None], "n": [1, 2]})
    assert expressions.evaluate(df, "[d] + 0").to_list() == [dt.date(9999, 12, 31), None]  # the last day
    with pytest.raises(ActionError) as stop:
        expressions.evaluate(df, "[d] + 1")
    assert str(stop.value) == (
        "Formula error: 1 value is outside the dates that Tafl takes in, the years 1 to 9999: e.g. 10000-01-01\nFormula: [d] + 1"
    )
    with pytest.raises(ActionError, match="outside the date-times that Tafl takes in, the years 1 to 9999: e.g. 0000-12-31 23:59:59"):
        expressions.evaluate(df, "TIMESTAMP '0001-01-01 00:00:00' - INTERVAL 1 SECOND")
    with pytest.raises(ActionError, match=r"2 values are outside the date-times .* e\.g\. infinity\n"):  # DuckDB's
        expressions.evaluate(df, "CAST('infinity' AS TIMESTAMP)")
    out = expressions.evaluate(df, "TIMESTAMP_NS '2262-04-11 00:00:00'")  # beyond the days of nanoseconds: microseconds
    assert out.dtype == pl.Datetime("us") and out.to_list() == [dt.datetime(2262, 4, 11)] * 2
    with pytest.raises(ActionError) as stop:
        expressions.evaluate(df, "CAST('170141183460469231731687303715884105727' AS HUGEINT) - [n]")
    assert str(stop.value).startswith("Formula error: the result needs more than 38 digits, decimal places included")
    assert expressions.evaluate(df, "CAST('99999999999999999999999999999999999999' AS HUGEINT) - [n]").dtype == pl.Decimal(38, 0)


def test_a_number_of_more_than_38_digits_stops_the_formula():
    """DuckDB reads such a number as a decimal number: = ...003.02 kept the rows whose exact sum was
    ...002.02, and > ...001.02 kept none. A number with an exponent is a decimal number as written."""
    df = pl.DataFrame({"v": [Decimal("120000000000000000000000000000000002.02")]}, schema={"v": pl.Decimal(38, 2)})
    with pytest.raises(ActionError) as stop:
        expressions.filter_rows(df, "[v] < 1200000000000000000000000000000000003.02")
    assert str(stop.value).startswith(
        "Formula error: the number 1200000000000000000000000000000000003.02 has 39 digits, more than the 38 of an exact number "
        "that Tafl takes in. For a decimal number write it with at most 15 digits and an exponent, e.g. 1.2E36"
    )
    assert expressions.filter_rows(df, "[v] = 120000000000000000000000000000000002.02").height == 1  # 38 digits
    assert expressions.filter_rows(df, "[v] = 120000000000000000000000000000000002.03").height == 0
    assert expressions.filter_rows(df, "[v] > 1.1E35").height == 1
    long = "1234567890123456789012345678901234567890"
    assert expressions.evaluate(df, f"'{long}' || ''").to_list() == [long]  # a text
    assert expressions.evaluate(df, "0000000000000000000000000000000000000000001 + 1").to_list() == [2]  # zeros in front don't count


def test_a_whole_number_beyond_its_type_says_so_plainly():
    """DuckDB's "Overflow in multiplication of INT64 (...)!" was shown as it is."""
    df = pl.DataFrame({"n": [2**62, 2]})
    with pytest.raises(ActionError) as stop:
        expressions.evaluate(df, "[n] * 4")
    assert str(stop.value) == (
        "Formula error: the result is beyond the whole numbers of its type, BIGINT, which go up to 9,223,372,036,854,775,807. "
        "For bigger whole numbers write CAST(... AS HUGEINT), for a decimal number (about 15 digits) CAST(... AS DOUBLE)\n"
        "Formula: [n] * 4"
    )
    assert expressions.evaluate(df, "CAST([n] AS HUGEINT) * 4").to_list() == [Decimal(2**64), Decimal(8)]
    with pytest.raises(ActionError, match="its type, INTEGER, which go up to 2,147,483,647. For bigger whole numbers write CAST"):
        expressions.evaluate(df, "2147483647 * 2")  # numbers written in a formula are INTEGER
    lowest = "CAST('-170141183460469231731687303715884105728' AS HUGEINT)"
    with pytest.raises(ActionError, match="^Formula error: the result needs more than 38 digits"):
        expressions.evaluate(df, f"ABS({lowest})")
    with pytest.raises(ActionError, match="^Formula error: a whole number can't be made positive: it is the lowest of its type"):
        expressions.evaluate(df, f"-({lowest})")
    with pytest.raises(ActionError, match="its type, BIGINT, which go up to"):
        expressions.evaluate(df, "ABS(CAST(-9223372036854775808 AS BIGINT))")


def test_a_formula_of_more_than_a_million_characters_or_nested_too_deeply_stops():
    """A formula of 900 additions ended Python 3.12 with a stack overflow (DuckDB works on it in the
    thread's stack); Tafl takes in 800 levels on every version now. A formula of up to a million
    characters works."""
    df = pl.DataFrame({"n": [1, 2]})
    assert expressions.evaluate(df, "[n]" + " " * (1_000_000 - 3)).to_list() == [1, 2]
    started = time.perf_counter()
    with pytest.raises(ActionError) as stop:
        expressions.evaluate(df, "[n]" + " " * (1_000_000 - 2))
    assert time.perf_counter() - started < 1  # before any work
    assert str(stop.value) == (
        "Formula error: the formula has 1,000,001 characters, more than the 1,000,000 that Tafl takes in: split it into several "
        "steps, or into several formulas"
    )
    assert expressions.evaluate(df, "+".join(["[n]"] * 700)).to_list() == [700, 1400]
    for formula in ("+".join(["[n]"] * 900), "ABS(" * 900 + "[n]" + ")" * 900):
        with pytest.raises(ActionError) as stop:
            expressions.evaluate(df, formula)
        assert str(stop.value).startswith(
            "Formula error: the formula is nested too deeply: Tafl takes in 800 levels, such as about 800 additions in a row or "
            "functions inside each other. Split it into several steps, or into several formulas"
        )
