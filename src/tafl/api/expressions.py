"""SQL-style formulas, evaluated with DuckDB.

Formulas use DuckDB's SQL expression syntax plus conveniences for SQL Server users:

* ``[Column Name]`` refers to a column (like T-SQL); standard ``"Column Name"`` works too.
* T-SQL helpers: ``IIF(cond, a, b)``, ``ISNULL(a, b)``, ``LEN(text)``, ``GETDATE()``,
  ``CHARINDEX(find, text)``.
* Text is joined with ``||`` or ``CONCAT(a, b, ...)`` (``+`` only adds numbers).
* Window functions work: ``SUM([Amount]) OVER (PARTITION BY [Customer])``.
* Comments: ``-- to the end of the line`` and ``/* ... */``.

Examples: ``[Price] * [Quantity]``, ``UPPER(TRIM([Name]))``,
``CASE WHEN [Amount] > 1000 THEN 'big' ELSE 'small' END``, ``[Date] + 30``.
"""

from __future__ import annotations

import atexit
import contextvars
import datetime as dt
import difflib
import itertools
import json
import re
import shutil
import string
import tempfile
import threading
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import duckdb
import polars as pl

from . import ranges
from .dtypes import float_loses_digits, normalize, text_expr
from .errors import ActionError
from .files import _new_scratch_folder

_MACROS = (
    "CREATE MACRO iif(c, a, b) AS CASE WHEN c THEN a ELSE b END",
    "CREATE MACRO len(s) AS length(rtrim(CAST(s AS VARCHAR)))",
    "CREATE MACRO getdate() AS current_localtimestamp()",
    "CREATE MACRO charindex(find, s) AS instr(s, find)",
    # ß becomes SS, as in Clean text (DuckDB writes the rare capital ẞ)
    "CREATE MACRO upper(s) AS replace(system.main.upper(s), 'ẞ', 'SS')",
    "CREATE MACRO ucase(s) AS replace(system.main.upper(s), 'ẞ', 'SS')",
)
# Reserved words in DuckDB that cannot be macros; rewritten when called as functions.
_REWRITES = {"isnull": "coalesce"}
# SQL Server and spreadsheet functions that DuckDB doesn't have, and what to write instead.
_TSQL_HINTS = {
    "stdev.s": "use STDDEV_SAMP([Value])",
    "stdev.p": "use STDDEV_POP([Value])",
    "stdevp": "use STDDEV_POP([Value])",
    "var.s": "use VAR_SAMP([Value])",
    "var.p": "use VAR_POP([Value])",
    "varp": "use VAR_POP([Value])",
    "dateadd": "add an interval instead: [Date] + INTERVAL 3 DAY (or MONTH, YEAR)",
    "eomonth": "use LAST_DAY([Date])",
    "convert": "use CAST([Value] AS VARCHAR) (or BIGINT, DOUBLE, DATE, ...)",
    "try_convert": "use TRY_CAST([Value] AS BIGINT) (or VARCHAR, DOUBLE, DATE, ...)",
    "isnumeric": "use TRY_CAST([Value] AS DOUBLE) IS NOT NULL",
    "isdate": "use TRY_CAST([Value] AS DATE) IS NOT NULL",
    "datename": "use DAYNAME([Date]) or MONTHNAME([Date])",
    "getutcdate": "use NOW() AT TIME ZONE 'UTC'",
    "replicate": "use REPEAT(text, count)",
    "newid": "use GEN_RANDOM_UUID()",
    "text": "for a date use STRFTIME([Date], '%d.%m.%Y'), for a number FORMAT('{:,.2f}', [Amount]::DOUBLE)",
    "proper": "for a capital first letter write UPPER(LEFT([Name], 1)) || LOWER(SUBSTRING([Name], 2))",
    "initcap": "for a capital first letter write UPPER(LEFT([Name], 1)) || LOWER(SUBSTRING([Name], 2))",
}
# Functions without arguments that are easily written without their parentheses.
_NO_ARGUMENTS = {"today", "now", "getdate", "random", "pi", "gen_random_uuid"}
# Functions whose first argument is a date part, and SQL Server's names for the parts.
_DATE_FUNCTIONS = {"datediff", "date_diff", "datepart", "date_part", "datetrunc", "date_trunc", "datename", "datesub", "date_sub"}
_DATE_PARTS = {
    "year": "year", "yy": "year", "yyyy": "year", "quarter": "quarter", "qq": "quarter", "q": "quarter",
    "month": "month", "mm": "month", "m": "month", "week": "week", "wk": "week", "ww": "week",
    "day": "day", "dd": "day", "d": "day", "dayofyear": "dayofyear", "dy": "dayofyear", "y": "dayofyear",
    "weekday": "dow", "dw": "dow", "hour": "hour", "hh": "hour", "minute": "minute", "mi": "minute",
    "n": "minute", "second": "second", "ss": "second", "s": "second", "millisecond": "millisecond",
    "ms": "millisecond",
}  # fmt: skip
_CLOSING = {"string": "'", "quoted": '"', "column": "]"}
_TEXT_PREFIXES = {"e": "e", "E": "e", "b": "b", "B": "b", "x": "b", "X": "b"}  # see Token.prefix
# The characters that DuckDB's own parser reads as spaces outside texts and names, before its
# scanner sees them. All other characters from U+0080 on are letters for DuckDB.
_WIDE_SPACES = "  -​  ⁠　﻿"
_LETTER = rf"(?:[A-Za-z_]|(?![{_WIDE_SPACES}])[^\x00-\x7f])"
_DIGITS = "[0-9]+(?:_[0-9]+)*+"
_OPERATORS = set("+-*/%<>=!|&^~@#`")
_SPACE = re.compile(rf"[ \t\n\r\f{_WIDE_SPACES}]+")
_WIDE_SPACE = re.compile(f"[{_WIDE_SPACES}]")
_WORD = re.compile(rf"{_LETTER}(?:{_LETTER}|[0-9$])*+")
_NUMBER = re.compile(rf"(?:{_DIGITS}\.(?!\.)(?:{_DIGITS})?|\.{_DIGITS}|{_DIGITS})(?:[eE][+-]?{_DIGITS})?")
_PLACEHOLDER = re.compile(rf"[$?]{_DIGITS}")  # $1 and ?1: one token, what follows stands on its own
_DOLLAR = re.compile(rf"\$(?:{_LETTER}(?:{_LETTER}|[0-9])*+)?\$")
_LINE_END = re.compile(r"[\r\n]")
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)

_VIEW = "__input"
_ROW = "__etl_row__"
_FRAME = "__frame"  # the data of a formula that is calculated on a table (see _needs_table)
# The rows of one part of a result, as DuckDB makes them. Each part keeps room for the rows asked
# for, so DuckDB's default of a million makes a column hold 8 MB per part, however few rows it has.
_PART_ROWS = 122_880
# Locked down (see _connection); a formula nested deeper than ranges.FORMULA_DEPTH levels stops before
# DuckDB works on it: Python 3.12 ended the program at about 870 levels (DuckDB's own default is 1,000)
_SAFE = {
    "enable_external_access": False,
    "autoinstall_known_extensions": False,
    "autoload_known_extensions": False,
    "max_expression_depth": ranges.FORMULA_DEPTH,
}
# DuckDB's settings and catalog: no use in a formula, and they show paths of this computer. The
# same for functions that run or plan a text as a query (what it calls can't be seen) and for
# those that would stay in force for the formulas of the next project.
_BLOCKED = {
    "current_setting", "getvariable", "which_secret",
    "query", "query_table", "json_execute_serialized_sql", "json_serialize_plan",
    "enable_logging", "disable_logging", "truncate_duckdb_logs", "enable_profiling", "disable_profiling", "checkpoint", "force_checkpoint",
    "setseed",
}  # fmt: skip
_BLOCKED_PREFIXES = ("duckdb_", "pragma_")
# Names that are only blocked where DuckDB reads them as a table (see _reads_blocked_table): a column
# may have them, and HISTOGRAM is also a normal function. pg_settings is DuckDB's settings as a view;
# the two others read the table that a text names, which a formula can build while it runs.
_BLOCKED_TABLES = {"pg_settings", "histogram", "histogram_values"}
_SANDBOX = (
    "a formula can only use the data of the step: no files, network, extensions or settings "
    "(use an import step for files)"
)
_HUGEINT_MAX = 2**127 - 1
_TOO_LONG = (
    "the result needs more than 38 digits, decimal places included, more than an exact number holds. "
    "For a decimal number (about 15 digits) write CAST(... AS DOUBLE)"
)
# DuckDB's messages for a whole-number result beyond its type, and the type's name and highest number
_WHOLE_OVERFLOW = re.compile(r"Overflow in (?:addition|subtraction|multiplication|division) of (U?INT(?:8|16|32|64))\b")
_WHOLE_TYPES = {
    "INT8": ("TINYINT", 2**7 - 1), "INT16": ("SMALLINT", 2**15 - 1), "INT32": ("INTEGER", 2**31 - 1), "INT64": ("BIGINT", 2**63 - 1),
    "UINT8": ("UTINYINT", 2**8 - 1), "UINT16": ("USMALLINT", 2**16 - 1), "UINT32": ("UINTEGER", 2**32 - 1), "UINT64": ("UBIGINT", 2**64 - 1),
}  # fmt: skip
_DIVISION = re.compile(r"Overflow in division of (-?\d+) /")
_ABS = re.compile(r"Overflow on abs\((-?\d+)\)")
_DEPTH = re.compile(r"Max expression depth limit of \d+ exceeded")
# DuckDB's messages for a time of day with nanoseconds (TIME_NS) against one without (TIME): a
# comparison, BETWEEN, COALESCE, GREATEST and LEAST, + INTERVAL, DATE + time
_TIME_MIX = re.compile(  # not TIME WITH TIME ZONE (TIMETZ), for which a CAST AS TIME doesn't help
    r"Cannot (?:(?:compare|mix) values of type|combine types of) "
    r"(?:TIME_NS and (?:type )?TIME\b(?! WITH)|TIME and (?:type )?TIME_NS\b)"
    r"|'\+\((?:TIME_NS, (?:INTERVAL|DATE)|(?:INTERVAL|DATE), TIME_NS)\)'|'-\(TIME_NS, INTERVAL\)'"  # no TIME - DATE
)
# DuckDB's message when a value doesn't fit into the exact decimal it brings two of them to
_DECIMAL_CAST = re.compile(r"(?:Casting value .*? to type|Could not cast value .*? to) DECIMAL\((\d+),\s*\d+\)")
# ... and when a result of exact decimals doesn't fit their type: 18 digits of DECIMAL(18, 4) amounts times 1.5
_DECIMAL_OVERFLOW = re.compile(r"Overflow in \w+ of DECIMAL\(\d+\)")
# DuckDB's messages when a function or an operator gets values of a type it doesn't take (see _text_hint)
_CALL = re.compile(
    r"No function matches the given name and argument types '([^\n]+)'\. You might need"
    r"|Could not choose a best candidate function for the function call \"([^\n]+)\"\. In order"
)
_COMPARE = re.compile(r"Cannot compare values of type ([^\n]+?) and type ([^\n]+?) - an explicit cast is required")
_MIX = re.compile(r"Cannot mix values of type ([^\n]+?) and ([^\n]+?) in ([^\n]+) - an explicit cast is required")
_COMBINE = re.compile(r"Cannot combine types of ([^\n]+?) and ([^\n]+?) - an explicit cast is required")  # GREATEST, LEAST
_NO_CAST = re.compile(r"Unimplemented type for cast \((.+?) -> (.+?)\)(?: when casting from source column (.+))?$")
# DuckDB's messages for a text that can't become the type that a formula needs there: [Name] = 1,
# CAST([Name] AS INTEGER), [n] + 'x', IIF(..., [Date], 'x')
_CONVERT = re.compile(r"Could not convert string (['\"])(.*?)\1 to ([A-Z]+)[0-9]*(?:\(\d+, ?\d+\))?(?: when casting from source column (.+))?$")
_FIELD = re.compile(
    r"(?:invalid (date|timestamp|time) field format|(date|timestamp|time) field value out of range): \"(.*?)\""
    r"(?:, expected format is \(.*\))?(?: when casting from source column (.+))?$"  # dates out of range have no format
)
# What such a text is not, for each target of these messages: in one and in several, and the type to TRY_CAST it to
_NEEDED = {
    "INT": ("a whole number", "whole numbers", "BIGINT"),
    "UINT": ("a whole number", "whole numbers", "BIGINT"),
    "DOUBLE": ("a number", "numbers", "DOUBLE"),
    "FLOAT": ("a number", "numbers", "DOUBLE"),
    "DECIMAL": ("a number", "numbers", "DOUBLE"),
    "BOOL": ("true or false", "true or false values", "BOOLEAN"),
    "INTERVAL": ("a time span", "time spans", "INTERVAL"),
    "date": ("a date", "dates", "DATE"),
    "timestamp": ("a date-time", "date-times", "TIMESTAMP"),
    "time": ("a time", "times", "TIME"),
}
_NO_TABLE = re.compile(r'Table with name "?([^"!]+?)"? does not exist!(?: Did you mean "([^"]+)"\?)?')
_TYPED_LITERALS = {"date", "timestamp", "timestamptz", "time", "timestamp_ns", "time_ns", "interval"}
_TEMPORAL = re.compile(r"(?:DATE|TIME|TIMESTAMP|INTERVAL)\b|TIME_NS|TIMESTAMP_")
_NUMERIC = re.compile(r"(?:U?(?:TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT)|FLOAT|DOUBLE|DECIMAL|BIGNUM)\b")
_ARITHMETIC = {"+", "-", "*", "/", "//", "%", "**", "^"}
_ALIASES = {"date_part": ("datepart", "extract"), "date_diff": ("datediff",), "date_trunc": ("datetrunc",), "date_sub": ("datesub",)}
_temp: Path | None = None
_temp_lock = threading.Lock()
_connections: dict[int, duckdb.DuckDBPyConnection] = {}  # one per thread, by its id
_connections_lock = threading.Lock()


@dataclass(frozen=True)
class Token:
    """A piece of a formula, ``formula[start:end]``.

    ``kind`` is one of: column (``[Name]``), quoted (``"Name"``), string (``'text'``,
    ``E'text'``, ``B'101'``, ``X'1F'`` or ``$$text$$``), comment, number, word (functions,
    keywords, names), operator, open, close, comma, space. ``closed`` is False for a text,
    column or comment that isn't closed. A text has the ``prefix`` "e" (with backslash escapes)
    or "b" (bits or hex: a doubled quote is the end of it and the start of another text);
    ``joined`` is True for a text that DuckDB joins to the one before it, whose prefix it has.
    """

    kind: str
    start: int
    end: int
    closed: bool = True
    prefix: str = ""
    joined: bool = False


# Within one evaluate, the tokens of each formula it splits (see tokenize)
_split: contextvars.ContextVar[dict[str, tuple[Token, ...]] | None] = contextvars.ContextVar("_split", default=None)
# Within _evaluate_zoned: a result with a time zone stays one, in UTC
_zoned: contextvars.ContextVar[bool] = contextvars.ContextVar("_zoned", default=False)


def tokenize(formula: str) -> list[Token]:
    """Split a formula into tokens, as DuckDB reads what ``translate`` makes of it (in which a
    comment is spaces). It never fails: what isn't closed runs to the end. Within one evaluate a
    formula is split once: its checks look at it about ten times, and the step of a filter of
    20,000 texts takes 0.13 seconds each time."""
    split = _split.get()
    if split is None:
        return _tokenize(formula)
    if (tokens := split.get(formula)) is None:
        tokens = split[formula] = tuple(_tokenize(formula))
    return list(tokens)


def _tokenize(formula: str) -> list[Token]:
    """``tokenize`` without keeping the tokens."""
    tokens: list[Token] = []
    i, n = 0, len(formula)
    while i < n:
        ch = formula[i]
        closed, prefix, joined = True, "", False
        dollar = _DOLLAR.match(formula, i) if ch == "$" else None
        if ch == "'" or (ch in _TEXT_PREFIXES and formula.startswith("'", i + 1)):
            before = _text_to_join(formula, tokens) if ch == "'" else None
            joined = before is not None
            prefix = before.prefix if before is not None else _TEXT_PREFIXES.get(ch, "")
            kind = "string"
            end, closed = _closing(formula, i + (ch != "'") + 1, _CLOSING[kind], escapes=prefix == "e", doubled=prefix != "b")
        elif ch in '"[':
            kind = {'"': "quoted", "[": "column"}[ch]
            end, closed = _closing(formula, i + 1, _CLOSING[kind])
        elif dollar:  # $$text$$ or $tag$text$tag$
            found = formula.find(dollar.group(), dollar.end())
            closed = found >= 0
            kind, end = "string", found + len(dollar.group()) if closed else n
        elif formula.startswith("--", i):
            line_end = _LINE_END.search(formula, i)
            kind, end = "comment", line_end.start() if line_end else n
        elif formula.startswith("/*", i):
            end, closed = _comment_end(formula, i)
            kind = "comment"
        elif space := _SPACE.match(formula, i):
            kind, end = "space", space.end()
        elif number := _NUMBER.match(formula, i):
            kind, end = "number", number.end()
        elif word := _WORD.match(formula, i):
            kind, end = "word", word.end()
        elif ch in "(),":
            kind, end = {"(": "open", ")": "close", ",": "comma"}[ch], i + 1
        elif ch in _OPERATORS:
            kind, end = "operator", i + 1
            while end < n and formula[end] in _OPERATORS and not formula.startswith(("--", "/*"), end):
                end += 1
        elif placeholder := _PLACEHOLDER.match(formula, i):
            kind, end = "operator", placeholder.end()
        else:
            kind, end = "operator", i + (2 if formula.startswith(("::", ":=", ".."), i) else 1)
        tokens.append(Token(kind, i, end, closed, prefix, joined))
        i = end
    return tokens


def _text_to_join(formula: str, tokens: list[Token]) -> Token | None:
    """The text that DuckDB joins a text after ``tokens`` to: the last token that isn't a space
    or a comment, when a line ends between them. Not after a $$text$$."""
    line_end = False
    for token in reversed(tokens):
        if token.kind not in ("space", "comment"):
            return token if line_end and token.kind == "string" and formula[token.start] != "$" else None
        line_end = line_end or _LINE_END.search(formula, token.start, token.end) is not None
    return None


def column_names(formula: str) -> list[str]:
    """The column names a formula refers to (``[Name]`` and ``"Name"``), in order, once each."""
    names: list[str] = []
    for token in tokenize(formula):
        if token.kind in ("column", "quoted") and token.closed:
            name = _name(formula, token)
            if name not in names:
                names.append(name)
    return names


def translate(formula: str, *, row_number: bool = True) -> str:
    """Turn a user formula into DuckDB SQL: ``[Col]`` -> ``"Col"``, ``ISNULL(`` -> ``coalesce(``.

    Texts and identifiers in double quotes are left untouched; comments become spaces. Raises
    ActionError for a text, ``[column]``, comment or parenthesis that isn't closed. With
    ``row_number``, ``COLUMNS(*)`` leaves out the row number that keeps the rows in order.
    """
    tokens = tokenize(formula)
    problem = _unclosed(formula, tokens)
    if problem:
        raise ActionError(f"Formula error: {problem}\nFormula: {formula}")
    around = _hide_row_number(formula, tokens) if row_number else {}
    out: list[str] = []
    for index, token in enumerate(tokens):
        text = formula[token.start : token.end]
        before, after = around.get(index, ("", ""))
        out.append(before)
        if token.kind == "column":
            out.append('"' + _name(formula, token).replace('"', '""') + '"')
        elif token.kind == "comment":
            out.append(re.sub(r"[^\r\n]", " ", text))
        elif token.kind == "space":  # DuckDB's own reading of these depends on the text before them
            out.append(_WIDE_SPACE.sub(" ", text))
        elif token.kind == "word" and _is_call(tokens, index):
            out.append(_REWRITES.get(text.lower(), text))
        else:
            out.append(text)
        out.append(after)
    return "".join(out)


def _hide_row_number(formula: str, tokens: list[Token]) -> dict[int, tuple[str, str]]:
    """``COLUMNS(*)`` must not see the row number that keeps the rows in order: what to add
    before and after tokens so that it becomes ``COLUMNS(* EXCLUDE (__etl_row__))``."""
    around: dict[int, tuple[str, str]] = {}
    for index, token in enumerate(tokens):
        if token.kind != "word" or _fold(formula[token.start : token.end]) != "columns" or not _is_call(tokens, index):
            continue
        star = _next_index(tokens, _next_index(tokens, index))
        if star is None or formula[tokens[star].start : tokens[star].end] != "*":
            continue
        exclude = _next_index(tokens, star)
        if exclude is None or tokens[exclude].kind != "word" or _fold(formula[tokens[exclude].start : tokens[exclude].end]) != "exclude":
            around[star] = ("", f" EXCLUDE ({_ROW})")
            continue
        names = _next_index(tokens, exclude)
        if names is None:
            continue
        if tokens[names].kind == "open":  # EXCLUDE (a, b)
            around[names] = ("", f"{_ROW}, ")
        else:  # EXCLUDE a
            around[names] = (f"({_ROW}, ", ")")
    return around


def _needs_table(formula: str) -> bool:
    """COLUMNS with a pattern or a lambda, and a query on __input, would see the row number that
    keeps the rows in order (only COLUMNS(*) can leave it out): such a formula is calculated on
    a table, whose own row numbers (rowid) they don't see."""
    tokens = tokenize(formula)
    for index, token in enumerate(tokens):
        if token.kind != "word":
            continue
        word = _fold(formula[token.start : token.end])
        if word == _VIEW:
            return True
        if word == "columns" and _is_call(tokens, index):
            argument = _next_index(tokens, _next_index(tokens, index))
            if argument is None or formula[tokens[argument].start : tokens[argument].end] != "*":
                return True
    return False


def _needs_all_columns(formula: str) -> bool:
    """COLUMNS(*), a * among the arguments of a function, a #1 for the first column or a subquery
    on __input (also one named by a text) use columns that aren't named in the formula: they would
    give other values on fewer columns."""
    if _VIEW in _fold(formula):
        return True
    tokens = tokenize(formula)
    for index, token in enumerate(tokens):
        text = formula[token.start : token.end]
        if token.kind == "word" and _fold(text) in ("columns", _VIEW):
            return True
        if token.kind in ("column", "quoted") and token.closed and _fold(_name(formula, token)) == _VIEW:
            return True
        if token.kind == "operator" and "#" in text:
            return True
        if token.kind == "operator" and text.startswith("*"):
            before = _previous(tokens, index)
            if before is None or tokens[before].kind == "comma":
                return True
            if tokens[before].kind == "open":
                function = _previous(tokens, before)
                if function is None or _fold(formula[tokens[function].start : tokens[function].end]) != "count":
                    return True
    return False


def _with_row_number(df: pl.DataFrame, formula: str) -> pl.DataFrame:
    """The row number that keeps the rows in order, with the columns that ``formula`` uses: the
    row number makes Polars line up the parts of all columns that DuckDB gets, which copies them."""
    numbered = df.with_row_index(_ROW)
    if _needs_all_columns(formula):
        return numbered
    named = {_fold(name) for name in column_names(formula)}
    named.update(_fold(formula[t.start : t.end]) for t in tokenize(formula) if t.kind == "word")
    return pl.DataFrame([numbered.get_column(name) for name in numbered.columns if name == _ROW or _fold(name) in named])


def evaluate(
    df: pl.DataFrame,
    formula: str,
    *,
    condition: bool = False,
    warn: Callable[[str], None] | None = None,
    exact: bool = False,
) -> pl.Series:
    """Evaluate a formula for every row; returns one value per row, in row order. With
    ``condition``, the result must be true or false. A result of exact decimals with decimal
    places becomes decimal numbers, which keep about 15 digits: ``warn`` is told when values lose
    digits that way, and when the formula has a date-time in quotes and reads a column with
    another time zone than this PC's (it reads the date-time in this PC's zone); with ``exact`` (for
    a value that decides which rows match, as a parameter's) a result that a decimal number doesn't
    keep stays exact decimals (Decimal), with all its digits. A
    formula or a result beyond Tafl's ranges stops too (``tafl.api.ranges``): a formula of more than
    a million characters or nested too deeply, a number written with more than 38 digits, whole
    numbers of more than 38 digits, dates beyond the years 1 to 9999."""
    scope = _split.set({})
    try:
        return _evaluate(df, formula, condition=condition, warn=warn, exact=exact)
    finally:
        _split.reset(scope)


def _evaluate_zoned(df: pl.DataFrame, formula: str, exact: bool = False) -> pl.Series:
    """``evaluate``, in which a result with a time zone (NOW()) stays one, in UTC: the moments,
    which a date-time parameter keeps (see ``_local_time``). Through ``evaluate`` itself, as any
    formula; ``exact`` as there."""
    scope = _zoned.set(True)
    try:
        return evaluate(df, formula, exact=exact)
    finally:
        _zoned.reset(scope)


def _evaluate(
    df: pl.DataFrame, formula: str, *, condition: bool, warn: Callable[[str], None] | None = None, exact: bool = False
) -> pl.Series:
    """``evaluate``, in which each formula is split into tokens once."""
    if len(formula) > ranges.FORMULA_CHARACTERS:  # before any work: a formula is read several times
        raise ranges.OutsideRange(
            f"Formula error: the formula has {len(formula):,} characters, more than the {ranges.FORMULA_CHARACTERS:,} that "
            f"Tafl takes in: {ranges.SPLIT}, or into several formulas"
        )
    if not formula or all(t.kind in ("space", "comment") for t in tokenize(formula)):
        raise ActionError("The formula is empty")
    from .parameters import left_in_formula

    if (name := left_in_formula(formula)) is not None:
        raise ActionError(f"Formula error: there is no parameter {{{name}}} (Project → Parameters lists them)\nFormula: {formula}")
    table = _needs_table(formula)
    if table and any(_fold(column) == "rowid" for column in df.columns):
        raise ActionError(
            "Formula error: COLUMNS with a pattern or a lambda, and a query on __input, don't work with a "
            "column named rowid (DuckDB keeps that name for its own row numbers): rename the column first"
            f"\nFormula: {formula}"
        )
    body = translate(formula, row_number=not table)
    _check_calls(formula)
    _check_names(formula, df.columns)
    _check_numbers(formula)
    con = _connection()
    exact_times = "time_ns" in {_fold(formula[t.start : t.end]) for t in tokenize(formula) if t.kind == "word"}
    parsed: list[dict] = []

    def reads(name: str) -> bool:
        """Whether the formula reads the column ``name``, by DuckDB's parse tree (made once, when
        asked): TIME in TIME '12:00:00' is no column named Time."""
        if not parsed:
            sql = f"SELECT (\n{body}\n) AS value FROM {_VIEW}"
            parsed.append(json.loads(con.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()[0]))
        return bool(parsed[0]["error"]) or _names(parsed[0], name)

    frame, kinds, beyond, unsigned = _readable(
        df if table else _with_row_number(df, formula), exact_times=exact_times, reads=reads
    )
    tried: set[str] = set()
    while True:
        try:
            values = _calculate(con, frame, kinds, beyond, body, formula, table=table, condition=condition, zoned=_zoned.get())
            break
        except (duckdb.Error, _TooLong) as e:
            wider = _wider(e, frame, kinds, unsigned, tried)
            if wider is None:
                if isinstance(e, _TooLong):
                    raise ActionError(f"Formula error: {_TOO_LONG}\nFormula: {formula}") from None
                raise ActionError(
                    _clean_error(e, formula, df.columns, _texts(df), _nanosecond_times(df, formula), df.schema)
                ) from None
            kinds = wider
    if values.len() != df.height:
        raise ActionError(
            "The formula must give one value per row. For totals use the Aggregate action, "
            "or a window function such as SUM([Amount]) OVER ()."
        )
    scaled = isinstance(values.dtype, pl.Decimal) and values.dtype.scale
    keep = bool(exact and scaled and float_loses_digits(values).any())  # all its digits (a decimal number keeps about 15)
    if warn is not None and scaled and not keep:
        _warn_rounded(values, warn)
    elif warn is not None and values.dtype.is_float():  # DuckDB divides and averages exact decimals as decimal numbers
        for name, dtype in df.schema.items():
            if isinstance(dtype, pl.Decimal) and reads(name):
                _warn_read_rounded(df[name], name, warn)
    if warn is not None:  # the frame has the columns that the formula names (all for COLUMNS(*) and such)
        _warn_zones(frame, formula, reads, warn)
    result = normalize(values, exact=keep)
    if result.dtype == pl.String and values.dtype != pl.String:  # whole numbers of more than 38 digits (Tafl's range)
        raise ranges.OutsideRange(f"Formula error: {_TOO_LONG}\nFormula: {formula}")
    if _zoned.get() and result.dtype in (pl.Date, pl.Datetime):  # a parameter's: its own check says it as a parameter's
        return result  # value, by its moment in UTC (see core.parameters._outside_years)
    try:
        return ranges.check_values(result, infinity=True)  # the years 1 to 9999, nanoseconds within their days
    except ranges.OutsideRange as e:
        raise ranges.OutsideRange(f"Formula error: {e}\nFormula: {formula}") from None


def _check_numbers(formula: str) -> None:
    """A number written in a formula with more than 38 digits, decimal places included (without
    an exponent), stops it: DuckDB would make it a decimal number of about 15 digits, and
    compare it so (...003.02 would equal ...002.02)."""
    for token in tokenize(formula):
        if token.kind != "number" or token.end - token.start <= ranges.DECIMAL_DIGITS:  # a shorter one has fewer digits
            continue
        text = formula[token.start : token.end]
        if "e" not in text.lower() and (digits := ranges.literal_digits(text)) > ranges.DECIMAL_DIGITS:
            shown = text if len(text) <= 60 else text[:59] + "…"
            raise ranges.OutsideRange(
                f"Formula error: the number {shown} has {digits:,} digits, more than the 38 of an exact number that Tafl takes "
                f"in. For a decimal number write it with at most 15 digits and an exponent, e.g. 1.2E36\nFormula: {formula}"
            )


# A date or a date-time as DuckDB reads one from a text, without a time zone (2026-01-01, 2026-01-01 08:30:00.5)
_ISO_TEXT = re.compile(r"([0-9]{4})-([0-9]{1,2})-([0-9]{1,2})(?:[ T]([0-9]{1,2}):([0-9]{2})(?::([0-9]{2})(\.[0-9]+)?)?)?")


def _warn_zones(frame: pl.DataFrame, formula: str, reads: Callable[[str], bool], warn: Callable[[str], None]) -> None:
    """A date or date-time typed in quotes ('2026-01-01 08:30') is read in this PC's time zone, not
    in that of a column with another zone, which the grid shows in its own: then it is another
    moment than the user sees there. ``warn`` is told once, when the formula reads such a column.
    A text after DATE or TIMESTAMP doesn't count: a date-time parameter is written that way, and it
    is a moment of this PC's clock (TIMESTAMPTZ '…' counts). Another name of this PC's zone (Etc/UTC
    and UTC) is no other clock: only a text that is another moment in the column's zone counts.
    ``frame`` has the columns that the formula names: the types of a table of 4,000 columns take
    milliseconds, and whether the formula reads one more, for each formula of a step. (A real fix
    needs a design of its own.)"""
    tokens = tokenize(formula)
    texts = []
    for index, token in enumerate(tokens):
        if token.kind != "string" or token.prefix or formula.startswith("$", token.start):
            continue
        before = _previous(tokens, index)
        if before is not None and _fold(formula[tokens[before].start : tokens[before].end]) in _PARAMETER_WORDS:
            continue
        text = formula[token.start + 1 : token.end - 1].replace("''", "'").strip()
        match = _ISO_TEXT.fullmatch(text)
        local = None if match is None else _typed_time(match)
        if local is not None:
            texts.append((text, local, match[7] or ""))
    if not texts:
        return
    zones = [(name, dtype.time_zone) for name, dtype in zip(frame.columns, frame.dtypes, strict=True) if dtype == pl.Datetime and dtype.time_zone]
    if not zones:
        return
    con = _connection()
    here = con.execute("SELECT current_setting('TimeZone')").fetchone()[0]
    locals_ = [local for _, local, _ in texts]
    moments: list[int | None] | None = None
    for name, zone in zones:
        if zone == here or not reads(name):
            continue
        moments = moments if moments is not None else _moments_here(con, locals_)
        for (text, local, fraction), moment, there in zip(texts, moments, _moments_in(locals_, zone), strict=True):
            if moment is not None and moment != there:
                warn(
                    f"[{name}] is in the time zone {zone}, but the formula reads '{text}' in this PC's time zone "
                    f"({here}): another moment than the grid shows. For the time in [{name}], write it with the "
                    f"offset, e.g. '{_with_offset(local, fraction, zone)}'"
                )
                return


# Words before a text that a date-time parameter is written with in a formula: such a text is a moment of this PC's clock
_PARAMETER_WORDS = {"date", "timestamp"}

# Before a time that a clock change skips, the offset before the change
_BEFORE_CHANGE = dt.timedelta(hours=3)


def _typed_time(match: re.Match[str]) -> dt.datetime | None:
    """The date-time of a text that ``_ISO_TEXT`` matched, in whole seconds (None for 2026-02-30)."""
    year, month, day, hour, minute, second, _ = match.groups()
    try:
        return dt.datetime(int(year), int(month), int(day), int(hour or 0), int(minute or 0), int(second or 0))
    except ValueError:
        return None


# The moments of local times as formulas read them, in this PC's time zone
_HERE = "SELECT t, epoch_us(TRY_CAST(t AS TIMESTAMPTZ)) FROM (SELECT unnest(string_split(?, ',')) AS t)"


def _moments_here(con: duckdb.DuckDBPyConnection, locals_: list[dt.datetime]) -> list[int | None]:
    """Local times as a formula reads them, moments of this PC's clock: microseconds since 1970, all
    in one query (the texts as one text, see ``_LOCAL``)."""
    texts = [local.isoformat(sep=" ") for local in locals_]
    try:
        read = dict(con.execute(_HERE, [",".join(dict.fromkeys(texts))]).fetchall())
    except duckdb.Error:  # e.g. stopped: no warning
        return [None] * len(texts)
    return [read.get(text) for text in texts]


def _moments_in(locals_: list[dt.datetime], zone: str, ambiguous: str = "latest") -> list[int | None]:
    """Local times of ``zone`` as a formula would read them on a PC in that zone: of a time that a
    clock change repeats the second (``ambiguous``), a skipped time with the offset before the
    change. Microseconds since 1970; None for a time that Polars can't take."""
    earlier = [local - _BEFORE_CHANGE if local - dt.datetime.min >= _BEFORE_CHANGE else local for local in locals_]
    try:
        times = pl.Series([*locals_, *earlier], dtype=pl.Datetime("us"))
        moments = times.dt.replace_time_zone(zone, ambiguous=ambiguous, non_existent="null").dt.epoch("us").to_list()
    except Exception:  # a zone or a time that Polars can't take
        return [None] * len(locals_)
    shift = _BEFORE_CHANGE // dt.timedelta(microseconds=1)
    count = len(locals_)
    return [first if first is not None else (None if before is None else before + shift) for first, before in zip(moments[:count], moments[count:], strict=True)]


def _with_offset(local: dt.datetime, fraction: str, zone: str) -> str:
    """A typed date or date-time as the local time of ``zone``, with all its digits and the offset:
    2026-01-01 08:30:00.5+00:00. Of a repeated time the first, a skipped time with the offset before
    the change (read so, it is the time after the change)."""
    shown = f"{local.isoformat(sep=' ')}{fraction}"
    moment = _moments_in([local], zone, ambiguous="earliest")[0]
    if moment is None:
        return f"{shown}+00:00"
    seconds = ((local - _EPOCH) // dt.timedelta(microseconds=1) - moment) // 1_000_000
    sign, seconds = "-" if seconds < 0 else "+", abs(seconds)
    offset = f"{sign}{seconds // 3600:02d}:{seconds // 60 % 60:02d}" + (f":{seconds % 60:02d}" if seconds % 60 else "")
    return shown + offset


def _warn_rounded(values: pl.Series, warn: Callable[[str], None]) -> None:
    """Exact decimals with decimal places that a formula gives become decimal numbers (see
    ``normalize``), which keep about 15 digits: ``warn`` is told how many values lost digits, with
    one of them, and how to keep them all."""
    lost = float_loses_digits(values)
    if count := lost.sum():
        exact = values.filter(lost).head(1)
        rounded = pl.select(text_expr(pl.lit(exact.cast(pl.Float64)), pl.Float64)).item()
        warn(
            f"{count:,} value(s) were rounded, e.g. {_exact_text(exact[0])} to {rounded}: a formula's result with decimal "
            "places is a decimal number, which keeps about 15 digits (CAST(... AS VARCHAR) keeps them all, as text)"
        )


def _warn_read_rounded(values: pl.Series, name: str, warn: Callable[[str], None]) -> None:
    """A formula whose result is a decimal number calculates with the exact decimals of the column
    ``name`` (``values``) as decimal numbers, which keep about 15 digits (DuckDB divides them so:
    [Amount] / 2, AVG([Amount]) OVER ...): ``warn`` is told how many of them may lose digits, with
    one. May: the formula can also only compare or count them (IIF([Amount] > 0, [Rate], 0)), which
    keeps their digits."""
    lost = float_loses_digits(values)
    if count := lost.sum():
        exact = values.filter(lost).head(1)
        rounded = pl.select(text_expr(pl.lit(exact.cast(pl.Float64)), pl.Float64)).item()
        warn(
            f"{count:,} value(s) of [{name}] may lose digits, e.g. {_exact_text(exact[0])} would become {rounded}: where "
            "the formula calculates with them, it does so as decimal numbers, which keep about 15 digits"
        )


def _exact_text(value: Decimal) -> str:
    """An exact decimal with its digits, without the zeros at the end that only its type has
    (13580246791358.02458, not 13580246791358.0245800000000000000000)."""
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _calculate(
    con: duckdb.DuckDBPyConnection,
    frame: pl.DataFrame,
    kinds: dict[str, str],
    beyond: dict[str, int],
    body: str,
    formula: str,
    *,
    table: bool,
    condition: bool,
    zoned: bool = False,
) -> pl.Series:
    """The values of the formula (``body`` as translated) on ``frame``, its columns in the types of
    ``kinds``; with ``zoned``, a result with a time zone in UTC (see ``_evaluate_zoned``). DuckDB's
    errors, and _TooLong, are passed on: the caller may try again (see _wider)."""
    order = "rowid" if table else _ROW
    moments = False  # a result with a time zone that stays one: its moments as numbers (see below)
    day_times = False  # times: nanoseconds after midnight (see below)
    seconds = False  # date-times in seconds: through microseconds (see below)
    columns = _selected(frame.columns, kinds)
    view = not table and columns != "*"  # a view that gives columns their own types back
    # On lines of its own: an error on the line after the formula means it ends too early
    sql = f"SELECT (\n{body}\n) AS value FROM {_VIEW} ORDER BY {order}"
    try:
        if table or view:
            _register(con, frame, _FRAME)
            if beyond:
                _check_unsigned(con, sql, formula, frame.columns, kinds, beyond, table=table)
            _make_input(con, columns, table=table)
        else:
            _register(con, frame, _VIEW)
        relation = _query(con, sql, formula)
        result_type = str(relation.types[0])
        if result_type.startswith("TIMESTAMP WITH TIME ZONE") and zoned:  # the moments, as UTC's time (infinity stays one)
            relation = _query(con, f"SELECT timezone('UTC', (\n{body}\n)) AS value FROM {_VIEW} ORDER BY {order}", formula)
            moments = True
        elif zoned and result_type in ("TIMESTAMP_S", "TIMESTAMP_MS"):  # in microseconds: Polars makes seconds
            # milliseconds, which turns infinity into 1969-12-31 23:59:59 (a cast keeps it infinity)
            relation = _query(con, f"SELECT CAST((\n{body}\n) AS TIMESTAMP) AS value FROM {_VIEW} ORDER BY {order}", formula)
            result_type = "TIMESTAMP"
        elif result_type == "TIMESTAMP_S":  # the same for any formula: in milliseconds after all, as Polars made them
            relation = _query(con, f"SELECT CAST((\n{body}\n) AS TIMESTAMP) AS value FROM {_VIEW} ORDER BY {order}", formula)
            result_type, seconds = "TIMESTAMP", True
        elif result_type in ("TIME", "TIME_NS"):  # as numbers: DuckDB's 24:00:00 is no time of Polars' (empty, without a word)
            relation = _query(con, f"SELECT epoch_ns((\n{body}\n)) AS value FROM {_VIEW} ORDER BY {order}", formula)
            day_times = True
        elif result_type == "TIME WITH TIME ZONE":  # the same: its time of day, as Polars made it (without the offset)
            relation = _query(con, f"SELECT epoch_ns(CAST((\n{body}\n) AS TIME)) AS value FROM {_VIEW} ORDER BY {order}", formula)
            day_times = True
        elif result_type.startswith("TIMESTAMP WITH TIME ZONE"):  # local time: the grid shows no zones
            relation = _query(con, f"SELECT CAST((\n{body}\n) AS TIMESTAMP) AS value FROM {_VIEW} ORDER BY {order}", formula)
            result_type = "TIMESTAMP"
        elif result_type == "UHUGEINT":  # Arrow would take it for a signed number: from 2^127 on, a negative one
            relation = _query(con, f"SELECT CAST((\n{body}\n) AS HUGEINT) AS value FROM {_VIEW} ORDER BY {order}", formula)
            result_type = "HUGEINT"
        problem = _unusable_result(result_type)
        if problem:
            raise ActionError(f"Formula error: {problem}\nFormula: {formula}")
        if condition and result_type != "BOOLEAN":
            raise ActionError(_not_a_condition(_type_word(result_type)))
        try:
            result = relation.pl(_PART_ROWS)
        except duckdb.Error:
            raise
        except Exception as e:  # e.g. a result type Polars can't take
            raise ActionError(f"Formula error: {_first_line(e)}\nFormula: {formula}") from None
        except BaseException as e:  # a crash inside Polars (Rust) is not an Exception
            if not is_panic(e):
                raise
            raise ActionError(f"Formula error: {_first_line(e)}\nFormula: {formula}") from None
    finally:
        for name in (_VIEW, _FRAME):
            try:
                con.unregister(name)
            except duckdb.Error:  # interrupted (the view may be left: the next formula drops it)
                pass
        if table or view:
            _clear(con, _VIEW)
    values = result.to_series(0)
    if moments:
        return values.to_physical().cast(pl.Datetime("us", "UTC"))
    if day_times:
        if (values >= _DAY_NS).any():
            raise ActionError(
                "Formula error: the formula's time 24:00:00 is beyond the times of a day, which end at 23:59:59.999999999"
                f"\nFormula: {formula}"
            )
        return values.cast(pl.Time)
    if seconds and not (values.to_physical().abs() == 2**63 - 1).any():  # DuckDB's infinity stays one: it stops later
        return values.dt.cast_time_unit("ms")
    if result_type.startswith("DECIMAL(") and _beyond_its_digits(values, result_type):
        raise _TooLong
    return values


class _TooLong(Exception):
    """A result of exact decimals with more digits than its type (DuckDB's SUM doesn't check them)."""


def _wider(
    error: Exception, frame: pl.DataFrame, kinds: dict[str, str], unsigned: Sequence[str], tried: set[str]
) -> dict[str, str] | None:
    """The types to try a formula again with after ``error``, once each; None when there are none.
    Exact decimals that DuckDB brings to one type, whose result is too long for their type (DuckDB
    multiplies DECIMAL(18, 4) amounts in 18 digits), or that its SUM makes too long: each column as
    DECIMAL(38, the decimal places its values use), as long as they fit (the text of such a decimal
    loses its last zeros, 1.50 becomes 1.5: only then). Unsigned 64-bit numbers below 2^63, which go
    as BIGINT: as HUGEINT after an overflow, as an unsigned number held them."""
    text = str(error)
    if (isinstance(error, _TooLong) or _DECIMAL_CAST.search(text) or _DECIMAL_OVERFLOW.search(text)) and "decimals" not in tried:
        tried.add("decimals")
        return _decimal_kinds(frame, kinds)
    if unsigned and "unsigned" not in tried and re.search(r"Overflow in \w+ of INT64", str(error)):
        tried.add("unsigned")
        return {**kinds, **dict.fromkeys(unsigned, "HUGEINT")}
    return None


def _texts(df: pl.DataFrame) -> list[str]:
    """The columns of text, also of categories (DuckDB gets them as text): _clean_error names them
    in a hint."""
    return [name for name, dtype in df.schema.items() if _polars_family(dtype) == "text"]


def _holds_times(dtype: pl.DataType) -> bool:
    """Whether a type of lists, arrays or records holds times of day (TIME_NS for DuckDB)."""
    if dtype == pl.Time:
        return True
    if isinstance(dtype, (pl.List, pl.Array)):
        return _holds_times(dtype.inner)
    if isinstance(dtype, pl.Struct):
        return any(_holds_times(field.dtype) for field in dtype.fields)
    return False


def _has_nanoseconds(times: pl.Series) -> bool:
    """Whether a time of day has digits below a microsecond."""
    return bool(((times.dt.nanosecond() % 1000) != 0).any())


def _nanosecond_times(df: pl.DataFrame, formula: str) -> list[str]:
    """The columns of times of day with nanoseconds that the formula names ([N] or "N"), which
    _clean_error names in a hint; none where it names a time column without nanoseconds too, or a
    list or record of times, or a column by its position (#4): these made the times TIME_NS (see
    _readable), so the time that stops can be another one, and a CAST of [N] doesn't help
    ([T] > TIME '12:00:00' AND [N] IS NOT NULL, [S].t > TIME '12:00:00' AND [N] IS NOT NULL)."""
    tokens = tokenize(formula)
    if any(formula[t.start : t.end].endswith("#") and k + 1 < len(tokens) and tokens[k + 1].kind == "number" for k, t in enumerate(tokens)):
        return []
    named = {_fold(name) for name in column_names(formula)}
    if any(dtype.is_nested() and _holds_times(dtype) and _fold(name) in named for name, dtype in df.schema.items()):
        return []
    times = [name for name, dtype in df.schema.items() if dtype == pl.Time and _fold(name) in named]
    nanos = [name for name in times if _has_nanoseconds(df[name].alias("value"))]
    return nanos if len(nanos) == len(times) else []


def _make_input(con: duckdb.DuckDBPyConnection, columns: str, *, table: bool, empty: bool = False) -> None:
    """The view (or the table) that a formula reads: ``columns`` of the frame, without rows if ``empty``."""
    _clear(con, _VIEW)
    rows = " LIMIT 0" if empty else ""
    con.execute(f'CREATE TEMP {"TABLE" if table else "VIEW"} "{_VIEW}" AS SELECT {columns} FROM "{_FRAME}"{rows}')


def _check_unsigned(
    con: duckdb.DuckDBPyConnection,
    sql: str,
    formula: str,
    names: Sequence[str],
    kinds: dict[str, str],
    beyond: dict[str, int],
    *,
    table: bool,
) -> None:
    """A column of unsigned 128-bit numbers beyond 2^127 - 1 stays UHUGEINT, which DuckDB mixes with
    signed numbers as decimal numbers (also to compare them: 2^127 + 5 = 2^127 - 1), and whose -x
    and a - x can be a big positive number: such a formula stops. Other calculations with them work
    as before: a result beyond 2^127 - 1 stops (see evaluate)."""
    tree = json.loads(con.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()[0])
    for name, highest in beyond.items():
        too_big = (
            f"Formula error: the whole number {highest:,} in [{name}] is too big (at most {_HUGEINT_MAX:,}). "
            f"For a decimal number write CAST(... AS DOUBLE)\nFormula: {formula}"
        )
        if tree["error"] or _negates(tree, name) or _compared_with_others(tree, name, beyond):
            raise ActionError(too_big)
        try:
            _make_input(con, _selected(names, {**kinds, name: "HUGEINT"}), table=table, empty=True)
            signed = str(_query(con, sql, formula).types[0])
        except duckdb.Error:  # it doesn't work with signed numbers: what it does with these is DuckDB's to say
            continue
        _make_input(con, _selected(names, kinds), table=table, empty=True)
        unsigned = str(_query(con, sql, formula).types[0])
        if unsigned != signed and (unsigned in ("DOUBLE", "FLOAT") or unsigned.startswith("DECIMAL")):
            raise ActionError(too_big)


def _negates(tree: object, name: str) -> bool:
    """Whether DuckDB's parse tree of a formula has a -x whose x uses the column ``name`` (or all
    columns, as COLUMNS(*) does), or an a - x: DuckDB checks the subtraction of unsigned 128-bit
    numbers only for a small x (3 - (2^128 - 1) gives 4). Also written subtract(a, x) or "-"(x)."""
    nodes = [tree]
    while nodes:  # not by recursion: a formula can nest deeper than Python goes
        node = nodes.pop()
        if isinstance(node, list):
            nodes += node
        elif isinstance(node, dict):
            children = node.get("children")
            minus = node.get("class") == "FUNCTION" and _fold(str(node.get("function_name"))) in ("-", "subtract")
            if minus and isinstance(children, list) and children and _uses(children[-1], name):
                return True
            nodes += node.values()
    return False


def _compared_with_others(tree: object, name: str, alike: Collection[str]) -> bool:
    """Whether DuckDB's parse tree compares the column ``name`` with a column that isn't one of
    ``alike`` (=, <, BETWEEN, IN, ...)."""
    nodes = [tree]
    while nodes:
        node = nodes.pop()
        if isinstance(node, list):
            nodes += node
        elif isinstance(node, dict):
            sides: list[object] = []
            if node.get("class") == "COMPARISON":
                sides = [node.get("left"), node.get("right")]
            elif node.get("class") == "BETWEEN":
                sides = [node.get("input"), node.get("lower"), node.get("upper")]
            elif node.get("class") == "OPERATOR" and str(node.get("type")) in ("COMPARE_IN", "COMPARE_NOT_IN"):
                sides = list(node.get("children") or [])
            elif node.get("class") == "SUBQUERY" and node.get("child"):  # [v] IN (SELECT ...), [v] = ANY (...)
                sides = [node.get("child"), node.get("subquery")]
            for index, side in enumerate(sides):
                if _uses(side, name) and any(_uses(other, None, alike) for other in sides[:index] + sides[index + 1 :]):
                    return True
            nodes += node.values()
    return False


def _names(tree: object, name: str) -> bool:
    """Whether DuckDB's parse tree names the column ``name`` in any part of a reference: [S].t is
    the field t of the record column S (all columns, as COLUMNS(*) does, and a column by its
    position, as #4, count too)."""
    folded = _fold(name)
    nodes = [tree]
    while nodes:  # not by recursion: a formula can nest deeper than Python goes
        node = nodes.pop()
        if isinstance(node, list):
            nodes += node
        elif isinstance(node, dict):
            names = node.get("column_names")
            if node.get("class") == "COLUMN_REF" and isinstance(names, list) and any(_fold(str(part)) == folded for part in names):
                return True
            if node.get("class") in ("STAR", "POSITIONAL_REFERENCE"):
                return True
            nodes += node.values()
    return False


def _uses(tree: object, name: str | None, alike: Collection[str] = ()) -> bool:
    """Whether a part of DuckDB's parse tree uses the column ``name``, or with ``name`` None, a
    column that isn't one of ``alike`` (all columns, as COLUMNS(*) does, count as both)."""
    folded = {_fold(other) for other in alike}
    nodes = [tree]
    while nodes:
        node = nodes.pop()
        if isinstance(node, list):
            nodes += node
        elif isinstance(node, dict):
            names = node.get("column_names")
            if node.get("class") == "COLUMN_REF" and isinstance(names, list) and names:
                column = _fold(str(names[-1]))
                if (column == _fold(name)) if name is not None else (column not in folded):
                    return True
            if node.get("class") == "STAR":
                return True
            nodes += node.values()
    return False


def _beyond_its_digits(values: pl.Series, result_type: str) -> bool:
    """Whether an exact decimal has more digits than its type: DuckDB's SUM adds them up as 128-bit
    numbers without checking, so 6×10^37 twice gives 39 digits."""
    if not isinstance(values.dtype, pl.Decimal):
        return False
    digits = int(re.match(r"DECIMAL\((\d+)", result_type).group(1))
    units = values.alias("value").to_physical()  # Polars' Series methods would read a name like ^a.*$ as a pattern
    high, low = (pl.Series([limit], dtype=pl.Int128) for limit in (10**digits, -(10**digits)))
    return bool(((units >= high) | (units <= low)).any())


def add_columns(
    df: pl.DataFrame, columns: Sequence[tuple[str, str]], warn: Callable[[str], None] | None = None
) -> pl.DataFrame:
    """Add columns calculated from formulas; a column that exists is replaced in place.
    Later formulas can use the columns calculated before them. ``warn`` is told which columns
    lost digits (see ``evaluate``)."""
    for name, formula in columns:
        if not name.strip():
            raise ActionError("A new column needs a name")
        told = None if warn is None else (lambda text, name=name: warn(f"[{name}]: {text}"))
        try:
            values = evaluate(df, formula, warn=told)
        except ActionError as e:  # say which of several formulas is wrong
            text = str(e)
            if text.startswith("Formula error: "):
                text = f"Formula error in [{name}]: " + text.removeprefix("Formula error: ")
            else:
                text = f"[{name}]: {text}"
            raise ActionError(text) from None
        df = df.with_columns(values.alias(name))
    return df


def filter_rows(
    df: pl.DataFrame, condition: str, keep: bool = True, warn: Callable[[str], None] | None = None
) -> pl.DataFrame:
    """Keep (or remove) the rows where ``condition`` is true. Empty results count as false.
    ``warn`` is told about a typed date-time that is read in another time zone than a column's (see
    ``evaluate``)."""
    mask = evaluate(df, condition, condition=True, warn=warn)
    if mask.dtype != pl.Boolean:
        raise ActionError(_not_a_condition(f"values of type {mask.dtype}"))
    mask = mask.fill_null(False)
    return df.filter(mask if keep else ~mask)


def moment(local: dt.datetime, *, by_fold: bool = False) -> pl.Series:
    """A date-time of this PC's clock (NOW() and date-time parameters give such values) as the
    moment it is, read as formulas read it: a Series of one date-time in UTC. Of a time that a
    clock change repeats it is the later one; a time that the change skips is moved on by it.

    With ``by_fold``, a time that a clock change repeats is the pass that its ``fold`` names, as
    Python's date-times have it: 0 the first, 1 the second. A date-time parameter keeps its moment
    that way (``=NOW()`` in the first pass of that hour)."""
    if by_fold and local.tzinfo is None and local.fold == 0:
        later, earlier = _passes(local)
        micros = later if earlier is None else earlier
    else:
        try:
            micros = _connection().execute("SELECT epoch_us(CAST(? AS TIMESTAMPTZ))", [local]).fetchone()[0]
        except duckdb.Error as e:  # e.g. stopped
            raise ActionError(_first_line(e)) from None
    return pl.Series([micros], dtype=pl.Int64).cast(pl.Datetime("us", "UTC"))


def _local_time(value: dt.datetime) -> dt.datetime | None:
    """A date-time as this PC's local time, by the zone rules that formulas use (they know the
    clock changes of past years too): a date-time without a zone whose ``fold`` tells the two
    moments of a time that a clock change repeats apart (see ``moment``). A date-time with a time
    zone (or an offset) is that moment: its fold is 0 when it is the first of the two, else 1. One
    without a zone is read as formulas read it, as the second: its fold is 1 (Python's rule: for a
    time that happens once it changes nothing). None when the local time is before the year 1 or
    after 9999, which Python's date-times don't reach."""
    return _local_times([value])[0]


def _local_times(values: Sequence[dt.datetime]) -> list[dt.datetime | None]:
    """``_local_time`` of several date-times, with one query for all those with a time zone: one
    query each took about 1.3 ms, 5 seconds for 4,000 parameters with an offset. The moments go
    as one text: as a list, each one took DuckDB's Python import machinery about 0.1 ms."""
    moments = sorted({_micros(value) for value in values if value.tzinfo is not None})
    read: dict[int, tuple[int, int]] = {}
    if moments:
        try:
            read = {at: (local, back) for at, local, back in _connection().execute(_LOCAL, [",".join(map(str, moments))]).fetchall()}
        except duckdb.Error as e:  # e.g. stopped
            raise ActionError(_first_line(e)) from None
    found: list[dt.datetime | None] = []
    for value in values:
        if value.tzinfo is None:
            found.append(value.replace(fold=1))
            continue
        at = _micros(value)
        local, back = read[at]
        try:
            shown = _EPOCH + dt.timedelta(microseconds=local)
        except OverflowError:
            found.append(None)
            continue
        found.append(shown.replace(fold=int(at == back)))  # its local time read back is a later moment: the first of two
    return found


def _micros(value: dt.datetime) -> int:
    """A date-time with a time zone as microseconds since 1970 in UTC, exactly."""
    return (value - _EPOCH_UTC) // dt.timedelta(microseconds=1)


# Of moments in microseconds since 1970 (UTC): each one, its local time, and the moment that formulas read
# from that local time ("at" is a word of DuckDB's)
_LOCAL = """
SELECT u, epoch_us(CAST(m AS TIMESTAMP)), epoch_us(CAST(CAST(m AS TIMESTAMP) AS TIMESTAMPTZ))
FROM (SELECT u, make_timestamptz(u) AS m FROM (SELECT CAST(unnest(string_split(?, ',')) AS BIGINT) AS u))
"""
_EPOCH = dt.datetime(1970, 1, 1)
_DAY_NS = 86_400 * 10**9  # nanoseconds of a day: a time of day is less
_EPOCH_UTC = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
# The two moments of a local time (see _passes): DuckDB's reading, and the one before it whose local
# time is the same, a clock change earlier (the offset 6 hours before minus the one at that moment)
_PASSES = """
WITH reading AS (SELECT CAST(CAST(? AS TIMESTAMP) AS TIMESTAMPTZ) AS later),
change AS (
    SELECT later, (epoch_us(CAST(later - INTERVAL 6 HOUR AS TIMESTAMP)) - epoch_us(later - INTERVAL 6 HOUR))
        - (epoch_us(CAST(later AS TIMESTAMP)) - epoch_us(later)) AS back
    FROM reading
)
SELECT epoch_us(later), back, epoch_us(CAST(later - to_microseconds(back) AS TIMESTAMP)) FROM change
"""


def _passes(local: dt.datetime) -> tuple[int, int | None]:
    """The moments of a local time of this PC's clock, in microseconds since 1970 (UTC): the one
    that formulas read (the later of a time that a clock change repeats, see ``moment``), and the
    first pass of such a time, else None."""
    try:
        later, back, shown = _connection().execute(_PASSES, [local.replace(tzinfo=None, fold=0)]).fetchone()
    except duckdb.Error as e:  # e.g. stopped
        raise ActionError(_first_line(e)) from None
    repeated = back > 0 and shown == (local.replace(tzinfo=None, fold=0) - _EPOCH) // dt.timedelta(microseconds=1)
    return later, later - back if repeated else None


def is_panic(error: BaseException) -> bool:
    """A crash inside Polars (Rust): such errors derive from BaseException, not Exception."""
    return type(error).__name__ == "PanicException"


def _connection() -> duckdb.DuckDBPyConnection:
    """This thread's connection. It is kept by the thread's id, not in threading.local: a thread
    of a Qt thread pool gets new thread-local data for every job, which would make a new
    connection (and temp folder) for every formula check."""
    ident = threading.get_ident()
    con = _connections.get(ident)
    if con is None:
        # A formula is calculated as soon as its project opens, also a project from someone else:
        # it may use the table, but no files, network, extensions or settings.
        con = duckdb.connect(":memory:", config={**_SAFE, "temp_directory": _temp_folder()})
        for macro in _MACROS:
            con.execute(macro)
        con.execute("SET lock_configuration = true")
        with _connections_lock:
            _connections[ident] = con
    return con


def _query(con: duckdb.DuckDBPyConnection, sql: str, formula: str) -> duckdb.DuckDBPyRelation:
    """``sql``, which holds ``formula``, once DuckDB itself has confirmed how it is read: one
    SELECT, with its texts and names where ``tokenize`` found them, that doesn't read a blocked
    table. The checks on the formula rest on that reading. Only the statement that was checked
    runs."""
    try:
        sql.encode()
        statements = con.extract_statements(sql)
    except UnicodeError:  # half of a character, in a project file or in DuckDB's message on U&'…'
        raise ActionError("Formula error: the formula holds a broken character") from None
    if len(statements) > 1 and "pivot" in _fold(formula):  # without its values, DuckDB makes two statements of it
        raise ActionError(f"Formula error: a PIVOT in a formula needs its values: ON [Column] IN (...)\nFormula: {formula}")
    if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT or not _same_reading(sql):
        raise ActionError(f"Formula error: DuckDB doesn't read this as one expression, so it isn't calculated\nFormula: {formula}")
    if _reads_blocked_table(con, sql):
        raise ActionError(f"Formula error: {_SANDBOX}\nFormula: {formula}")
    return con.sql(statements[0])


def _reads_blocked_table(con: duckdb.DuckDBPyConnection, sql: str) -> bool:
    """Whether ``sql`` reads one of _BLOCKED_TABLES, by DuckDB's own parse tree: a table can follow
    many more words than FROM and JOIN, and its name can be a text such as E'pg\\x5fsettings'.
    Without a tree the answer is yes."""
    tree = json.loads(con.execute("SELECT json_serialize_sql(?)", [sql]).fetchone()[0])
    if tree["error"]:
        return True
    nodes = [tree]
    while nodes:  # not by recursion: a formula can nest deeper than Python goes
        node = nodes.pop()
        if isinstance(node, list):
            nodes += node
        elif isinstance(node, dict):
            nodes += node.values()
            name = ""
            if node.get("type") == "BASE_TABLE":
                name = node["table_name"]
            elif node.get("type") == "TABLE_FUNCTION":
                name = node["function"].get("function_name", "")
            if _fold(name) in _BLOCKED_TABLES:
                return True
    return False


def _same_reading(sql: str) -> bool:
    """Whether DuckDB's own tokens are those of ``tokenize``. It may only split an operator (+-
    is two operators for it), and a joined text is part of the text before it. It counts in
    bytes."""
    places = list(itertools.accumulate((len(ch.encode()) for ch in sql), initial=0))
    theirs = duckdb.tokenize(sql)
    index = 0
    for token in tokenize(sql):
        if token.kind in ("space", "comment") or token.joined:
            continue
        if index == len(theirs) or theirs[index][0] != places[token.start]:
            return False
        if (theirs[index][1] == duckdb.token_type.string_const) != (token.kind == "string"):
            return False
        index += 1
        while token.kind == "operator" and index < len(theirs) and theirs[index][0] < places[token.end]:
            index += 1
    return index == len(theirs)


def _readable(
    frame: pl.DataFrame, *, exact_times: bool = False, reads: Callable[[str], bool] = lambda name: True
) -> tuple[pl.DataFrame, dict[str, str], dict[str, int], list[str]]:
    """``frame`` in types that Arrow, which hands it over to DuckDB, has; the types that formulas
    calculate with for the columns that need another one than DuckDB gives them (see _selected);
    the unsigned 128-bit columns with numbers beyond 2^127 - 1, with their highest number; and the
    unsigned 64-bit columns that go as BIGINT (see _wider).

    128-bit whole numbers go as text and become HUGEINT and UHUGEINT again. Unsigned whole numbers
    are calculated as signed ones: DuckDB turns -x of an unsigned number into a big positive one,
    and mixes UHUGEINT with signed numbers as a decimal number. They become Int64 (no cast in
    DuckDB: fast with thousands of columns); unsigned 64-bit ones all become HUGEINT if one of them
    doesn't fit (a list of thousands of BIGINT and HUGEINT columns takes DuckDB gigabytes). Only an
    unsigned 128-bit column with a number beyond HUGEINT stays UHUGEINT (see _check_unsigned).

    Times of day without nanoseconds go as TIME (see below), unless the formula reads a time of day
    with nanoseconds or a list or record of times, which stay TIME_NS (``reads``: TIME and TIME_NS
    can't be compared, list_contains([L], [T]) stops, = compares them to the microsecond) or has
    TIME_NS (``exact_times``: DuckDB compares a TIME with a TIME_NS to the microsecond, 08:00:00 =
    TIME_NS '08:00:00.000000001')."""
    kinds: dict[str, str] = {}
    beyond: dict[str, int] = {}
    changed: list[pl.Series] = []
    unsigned = [name for name, dtype in frame.schema.items() if dtype == pl.UInt64 and name != _ROW]
    wide = any((frame[name].alias("value") > 2**63 - 1).any() for name in unsigned)
    with_nanoseconds = {name for name, dtype in frame.schema.items() if dtype == pl.Time and _has_nanoseconds(frame[name].alias("value"))}
    nested = {name for name, dtype in frame.schema.items() if dtype.is_nested() and _holds_times(dtype)}
    as_time = not exact_times and not any(reads(name) for name in with_nanoseconds | nested)
    for name, dtype in frame.schema.items():
        column = frame[name].alias("value")  # Polars' Series methods would read a name like ^a.*$ as a pattern
        if dtype == pl.UInt128:
            if (column > _HUGEINT_MAX).any():
                beyond[name] = column.max()
            kinds[name] = "UHUGEINT" if name in beyond else "HUGEINT"
            changed.append(column.cast(pl.String).alias(name))
        elif dtype == pl.Int128:
            kinds[name] = "HUGEINT"
            changed.append(column.cast(pl.String).alias(name))
        elif dtype in (pl.UInt8, pl.UInt16, pl.UInt32, pl.UInt64) and name != _ROW:  # the row number only keeps the order
            if dtype == pl.UInt64 and wide:
                kinds[name] = "HUGEINT"
            else:
                changed.append(column.cast(pl.Int64).alias(name))
        elif dtype == pl.Time and as_time and name not in with_nanoseconds:
            # Polars' times are TIME_NS for DuckDB, which compares them with a TIME only with = and
            # IN, and adds no INTERVAL to them; TIME holds them when they have no nanoseconds
            kinds[name] = "TIME"
    as_bigint = [] if wide else unsigned
    return (frame.with_columns(changed) if changed else frame), kinds, beyond, as_bigint


def _selected(columns: Sequence[str], kinds: dict[str, str]) -> str:
    """What to select from the frame that DuckDB gets: its ``columns``, those of ``kinds`` in these
    types. Each column is named: DuckDB takes long for a * REPLACE (...) of thousands of them."""
    if not kinds:
        return "*"
    quoted = ['"' + name.replace('"', '""') + '"' for name in columns]
    return ", ".join(f"CAST({q} AS {kinds[name]}) AS {q}" if name in kinds else q for name, q in zip(columns, quoted, strict=True))


def _decimal_kinds(frame: pl.DataFrame, kinds: dict[str, str]) -> dict[str, str] | None:
    """``kinds`` with each column of exact decimals as DECIMAL(38, the decimal places its values use,
    at least one of those it has), or None when none of them changes. DuckDB brings two exact
    decimals to one type with the decimal places of both and the digits of their types:
    12345678901234567890123 and a number with 18 decimal places don't fit into its 38 digits,
    1.500000000000000000 needs only one of them; DECIMAL(18,2) and DECIMAL(18,4) need more than 18."""
    wider = dict(kinds)
    for name, dtype in frame.schema.items():
        if isinstance(dtype, pl.Decimal):
            places = _decimal_places(frame[name].alias("value")) if dtype.scale else 0
            if (dtype.precision, dtype.scale) != (38, places):
                wider[name] = f"DECIMAL(38, {places})"
    return wider if wider != kinds else None


def _decimal_places(values: pl.Series) -> int:
    """The decimal places that exact decimals use, at least one: 1.50 and 2.25 use 2, 1.500 one."""
    scale = values.dtype.scale
    units = values.to_physical()  # whole numbers of the last decimal place

    def enough(places: int) -> bool:
        return bool((units % pl.Series([10 ** (scale - places)], dtype=pl.Int128) == 0).all())

    low, high = 1, scale
    while low < high:  # if some decimal places are enough, so are more
        middle = (low + high) // 2
        if enough(middle):
            high = middle
        else:
            low = middle + 1
    return low


def _register(con: duckdb.DuckDBPyConnection, frame: pl.DataFrame, name: str) -> None:
    """Make ``frame`` the view ``name``. An interrupted formula can leave a view or table of that
    name behind (and unregister then doesn't remove it): it is dropped, so that formulas on this
    thread keep working."""
    try:
        con.register(name, frame)
    except duckdb.CatalogException:
        _clear(con, name)
        con.register(name, frame)


def _clear(con: duckdb.DuckDBPyConnection, name: str) -> None:
    """Drop the view or the table ``name``, if there is one."""
    for kind in ("VIEW", "TABLE"):
        try:
            con.execute(f'DROP {kind} IF EXISTS "{name}"')
        except duckdb.CatalogException:  # the name is the other kind
            pass


def _temp_folder() -> str:
    """A folder of its own for each connection, for data that doesn't fit in memory. DuckDB lets
    a formula read its temp folder, which would otherwise be ".tmp" in the working directory."""
    global _temp
    with _temp_lock:
        if _temp is None:
            _temp = _new_scratch_folder()  # deleted at the end, or by the next process if this one is ended
            atexit.register(shutil.rmtree, _temp, ignore_errors=True)
        return tempfile.mkdtemp(dir=_temp)


def _check_calls(formula: str) -> None:
    """Refuse calls of DuckDB's settings and catalog functions, also written as "name"(...)."""
    tokens = tokenize(formula)
    for index, token in enumerate(tokens):
        if token.kind == "word":
            name = _fold(formula[token.start : token.end])
        elif token.kind in ("quoted", "column") and token.closed:
            name = _fold(_name(formula, token))
        else:
            continue
        if _is_call(tokens, index) and (name in _BLOCKED or name.startswith(_BLOCKED_PREFIXES)):
            raise ActionError(f"Formula error: {_SANDBOX}\nFormula: {formula}")


def _closing(text: str, start: int, close: str, *, escapes: bool = False, doubled: bool = True) -> tuple[int, bool]:
    """Where a text, name or column that starts before ``start`` ends. A doubled closing
    character (with ``doubled``) stands for the character itself; with ``escapes``, so does a
    character after a backslash."""
    i = start
    while i < len(text):
        if escapes and text[i] == "\\":
            i += 2
            continue
        if text[i] == close:
            if doubled and i + 1 < len(text) and text[i + 1] == close:
                i += 2
                continue
            return i + 1, True
        i += 1
    return len(text), False


def _comment_end(text: str, start: int) -> tuple[int, bool]:
    """The end of a /* comment */ starting at ``start``; comments can be nested, as in DuckDB."""
    depth, i = 0, start
    while i < len(text):
        if text.startswith("/*", i):
            depth, i = depth + 1, i + 2
        elif text.startswith("*/", i):
            depth, i = depth - 1, i + 2
            if depth == 0:
                return i, True
        else:
            i += 1
    return len(text), False


def _name(formula: str, token: Token) -> str:
    inner = formula[token.start + 1 : token.end - 1]
    return inner.replace("]]", "]") if token.kind == "column" else inner.replace('""', '"')


def _next(tokens: list[Token], index: int) -> Token | None:
    """The next token after ``index`` that isn't a space or comment."""
    following = _next_index(tokens, index)
    return tokens[following] if following is not None else None


def _next_index(tokens: list[Token], index: int | None) -> int | None:
    """The index of the next token after ``index`` that isn't a space or comment."""
    if index is None:
        return None
    for j in range(index + 1, len(tokens)):
        if tokens[j].kind not in ("space", "comment"):
            return j
    return None


def _previous(tokens: list[Token], index: int) -> int | None:
    for j in range(index - 1, -1, -1):
        if tokens[j].kind not in ("space", "comment"):
            return j
    return None


def _is_call(tokens: list[Token], index: int) -> bool:
    following = _next(tokens, index)
    return following is not None and following.kind == "open"


def _unclosed(formula: str, tokens: list[Token]) -> str | None:
    """What isn't closed: a text, a column name, a comment or a parenthesis."""
    for token in tokens:
        if token.closed:
            continue
        if token.kind == "column":
            return "a ] is missing (columns are written as [Name])"
        if token.kind == "comment":
            return "a */ is missing (comments are written as /* ... */)"
        if token.kind in ("string", "quoted"):
            dollar = _DOLLAR.match(formula, token.start)
            return f"a closing {dollar.group() if dollar else _CLOSING[token.kind]} is missing"
    depth = 0
    for token in tokens:
        depth += {"open": 1, "close": -1}.get(token.kind, 0)
        if depth < 0:
            return "there is one ) too many"
    return "a ) is missing" if depth > 0 else None


def _fold(name: str) -> str:
    """Names the way DuckDB compares them: it ignores the case of A-Z only (Ä and ä differ)."""
    return name.translate(_ASCII_LOWER)


def _check_names(formula: str, columns: Sequence[str]) -> None:
    """DuckDB ignores upper and lower case in names: columns that differ only in that can't be
    told apart (it would silently use the first one)."""
    same: dict[str, list[str]] = {}
    for column in columns:
        same.setdefault(_fold(column), []).append(column)
    if all(len(group) == 1 for group in same.values()):
        return
    tokens = tokenize(formula)
    names = column_names(formula)
    names += [formula[t.start : t.end] for i, t in enumerate(tokens) if t.kind == "word" and not _is_call(tokens, i)]
    for name in names:
        group = same.get(_fold(name), [])
        if len(group) > 1:
            listed = " and ".join(f"[{c}]" for c in group)
            raise ActionError(
                f"Formula error: the columns {listed} differ only in upper and lower case, so a formula "
                f"can't tell them apart. Rename one of them first.\nFormula: {formula}"
            )


def _unusable_result(result_type: str) -> str | None:
    """Results a column of a table can't hold (they would break the grid and exports)."""
    if "INTERVAL" in result_type:  # Polars can't take DuckDB's time spans
        return (
            "the result is a time span. For the days between two dates or date-times use "
            "DATE_DIFF('day', [From], [To]) (or 'hour', 'minute', ...); to move a date, add an interval: "
            "[Date] + INTERVAL 3 DAY."
        )
    if re.search(r"\[\d*\]$", result_type):
        return (
            "the result is a list of values. Take one of them with LIST_EXTRACT(list, 1), "
            "or join them with ARRAY_TO_STRING(list, ', ')."
        )
    if result_type.startswith(("STRUCT", "MAP", "UNION")):
        return "the result is a structure of several values. Take one of them, e.g. STRUCT_EXTRACT(value, 'name')."
    return None


def _not_a_condition(gives: str) -> str:
    return f"The condition must be true or false for every row, e.g. [Amount] > 100 (this formula gives {gives})"


def _type_word(duckdb_type: str) -> str:
    """A DuckDB type in the words the grid uses."""
    kind = duckdb_type.upper()
    if kind.startswith("VARCHAR"):
        return "text"
    if kind in ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT", "UHUGEINT"):
        return "an integer"
    if kind in ("FLOAT", "DOUBLE") or kind.startswith("DECIMAL"):
        return "a number"
    if kind == "DATE":
        return "a date"
    if kind.startswith("TIMESTAMP"):
        return "a date-time"
    if kind.startswith("TIME"):
        return "a time"
    return kind.lower()


def _first_line(error: BaseException) -> str:
    return (str(error).strip().splitlines() or [type(error).__name__])[0]


def _clean_error(
    error: Exception,
    formula: str,
    columns: Sequence[str] = (),
    texts: Sequence[str] = (),
    nanos: Sequence[str] = (),
    schema: Mapping[str, pl.DataType] | None = None,
) -> str:
    """DuckDB's message in plain words. ``texts``: the columns of text, for the hint when a function
    gets text where it needs a date or a number; ``nanos``: the times of day with nanoseconds;
    ``schema``: the types of the columns, for the hint when it gets a value of another type."""
    text = raw = str(error)
    # An aggregate such as SUM([x]) without OVER (...); a formula has no GROUP BY of its own, unless
    # in a query on __input
    if "must appear in the GROUP BY clause" in text and not re.search(r"\bgroup\s+by\b", formula, re.IGNORECASE):
        return (
            "Formula error: the formula must give one value per row. For totals use the Aggregate "
            f"action, or a window function such as SUM([Amount]) OVER ().\nFormula: {formula}"
        )
    line = re.search(r"\nLINE (\d+):", text)
    closing = len(re.findall(r"\r\n|\r|\n", f"SELECT (\n{formula}\n")) + 1  # the line of the ) after the formula
    if "syntax error" in text and line and int(line.group(1)) >= closing:
        return (
            "Formula error: the formula ends too early: something is missing at its end "
            f"(e.g. a value after + or AND, or END after CASE)\nFormula: {formula}"
        )
    if isinstance(error, duckdb.PermissionException):
        return f"Formula error: {_SANDBOX}\nFormula: {formula}"
    text = re.split(r"\n\s*\nLINE \d+:|\nLINE \d+:", text)[0]
    text = text.split("Candidate functions:")[0]  # DuckDB lists dozens of variants of the function
    text = text.replace(f'"{_VIEW}".', "").replace(f"{_VIEW}.", "")
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^[A-Za-z ]+? Error: ", "", text)
    missing = re.search(r'Referenced column "(.+?)" not found in FROM clause!', text)
    if missing:  # the most common mistake: say it plainly, without DuckDB's internals
        return f"Formula error: {_missing_column(missing.group(1), formula, columns)}\nFormula: {formula}"
    if table := _NO_TABLE.search(text):  # DuckDB suggests a name of its catalog: Did you mean "pg_am"?
        mean = f" (did you mean {_VIEW}?)" if table.group(2) == _VIEW else ""
        return (
            f"Formula error: there is no table {table.group(1)}{mean}: a formula can only use the data of the step "
            f"(for the rows of another table, use Merge with another table)\nFormula: {formula}"
        )
    if re.search(r"Function with name \*/ does not exist", text):
        return f"Formula error: there is a */ without a /* before it\nFormula: {formula}"
    function = re.search(r'(?:\w+ )?Function with name "?(\w+)"? does not exist!(?: Did you mean "(\w+)"\?)?', text)
    if function:
        return f"Formula error: {_missing_function(function.group(1), function.group(2), formula)}\nFormula: {formula}"
    extension = re.search(r'(?:\w+ )?Function with name "?(\w+)"? is not in the catalog', text)
    if extension:  # it exists in an extension of DuckDB, which formulas can't load
        return f"Formula error: {_missing_function(extension.group(1), None, formula)}\nFormula: {formula}"
    kind = re.search(r'Type with name "?([\w.]+)"? (?:does not exist|is not in the catalog)', text)
    if kind:
        return f"Formula error: there is no type {kind.group(1)} (e.g. VARCHAR, BIGINT, DOUBLE, DATE, TIMESTAMP)\nFormula: {formula}"
    too_big = re.search(r"Type UINT128 with value (\d+) can't be cast because the value is out of range for the destination type INT128", text)
    if too_big:  # a result of UHUGEINT goes as HUGEINT (see evaluate)
        return (
            f"Formula error: the whole number {int(too_big.group(1)):,} is too big (at most {2**127 - 1:,}). For a decimal "
            f"number write CAST(... AS DOUBLE)\nFormula: {formula}"
        )
    if _DEPTH.search(text):  # deeper than ranges.FORMULA_DEPTH
        return (
            f"Formula error: the formula is nested too deeply: Tafl takes in {ranges.FORMULA_DEPTH} levels, such as about "
            f"{ranges.FORMULA_DEPTH} additions in a row or functions inside each other. {ranges.SPLIT[0].upper()}"
            f"{ranges.SPLIT[1:]}, or into several formulas\nFormula: {formula}"
        )
    if whole := _whole_overflow(text):  # a whole-number result beyond its type
        return f"Formula error: {whole}\nFormula: {formula}"
    # e.g. a result beyond Int64 (an exact decimal) times itself: DuckDB's hint, a cast to a decimal
    # with a smaller scale, doesn't help a whole number. The decimal places count: 12.5 * 10 of two
    # DECIMAL(38,18) needs 36 of them. Not for DECIMAL(18): there DuckDB's hint, a bigger decimal, helps
    if re.search(r"Overflow in (\w+ of (DECIMAL\(38\)|INT128)|HUGEINT \w+)", text):
        return f"Formula error: {_TOO_LONG}\nFormula: {formula}"
    cast = _DECIMAL_CAST.search(text)
    if cast and cast.group(1) == "38":  # two exact decimals whose values need more than 38 digits together
        return f"Formula error: {_TOO_LONG}\nFormula: {formula}"
    hint = _nanosecond_hint(formula, nanos) if _TIME_MIX.search(text) else _text_hint(text, raw, formula, texts, schema or {})
    hint = hint or _fine_literal(text, formula)
    if not hint and not _whole_for_fine_date_times(text, formula, schema or {}):
        hint = _not_convertible(text, schema or {}) or _other_types(text, raw, formula, schema or {})
    if hint:
        return f"Formula error: {hint}\nFormula: {formula}"
    return f"Formula error: {text}\nFormula: {formula}"


def _whole_for_fine_date_times(text: str, formula: str, schema: Mapping[str, pl.DataType]) -> bool:
    """Whether DuckDB's message is about a text that can't become a whole number (INT64), and the
    formula names a date-time column in milliseconds or nanoseconds: DuckDB writes INT64 for a text
    that doesn't become such a date-time too ([Ordered] > '31.12.2025'), so the message can't say
    which it is, and DuckDB's text stays. Not when the formula tells it: each comparison or IN list of
    that text (the one of the message, or its source column) has a value of another type or a column
    of other date-times on its other side: [n] = 'abc' AND [Ordered] IS NOT NULL. DuckDB's text stays
    too when the formula makes the message's column such a date-time: CAST([s] AS TIMESTAMP_NS)."""
    found = _CONVERT.search(text)
    if found is None or found.group(3) not in ("INT", "UINT"):
        return False
    named = {_fold(name) for name in column_names(formula)}
    tokens = tokenize(formula)
    named |= {_fold(formula[t.start : t.end]) for i, t in enumerate(tokens) if t.kind == "word" and not _is_call(tokens, i)}
    if _made_fine(formula, tokens, found.group(4), found.group(2)):
        return True
    fine = {_fold(name) for name, dtype in schema.items() if dtype == pl.Datetime and dtype.time_unit in ("ms", "ns")}
    if not fine & named:
        return False
    partners = _partners(formula, tokens, found.group(2), found.group(4), {_fold(name): name for name in schema})
    return not partners or any(partner is None or (partner[0] == "column" and _fold(partner[1]) in fine) for partner in partners)


def _made_fine(formula: str, tokens: list[Token], column: str | None, value: str) -> bool:
    """Whether the formula makes the text of DuckDB's message a date-time in nanoseconds, milliseconds
    or seconds, which stops with DuckDB's INT64 message too (see _fine_operands): the message's column,
    when it is all of such a value, also through what DuckDB leaves out of it (CAST([s] AS TIMESTAMP_NS),
    ([s])::TIMESTAMP_S, CAST([s] AS VARCHAR)::TIMESTAMP_NS, COALESCE([s])::TIMESTAMP_NS; see
    _without_text_casts); a text that the formula writes, when it is part of one (LOWER('x')::TIMESTAMP_NS,
    CAST(COALESCE([s], 'x') AS TIMESTAMP_NS)), not when it is only compared with a number ([n] = 'abc');
    or, for a text that the formula doesn't write (a function makes it: UPPER('x')::TIMESTAMP_NS), any such
    value."""
    operands = _fine_operands(formula, tokens)
    if column is not None:
        by_name = {_fold(column): column}
        return any(_whole_value(formula, tokens, _without_text_casts(formula, tokens, places), by_name) == ("column", column) for places in operands)
    written = [i for i, t in enumerate(tokens) if t.kind == "string" and formula[t.start + 1 : t.end - 1].replace("''", "'") == value]
    if written:
        inside = {index for places in operands for index in places}  # once: 4,000 texts beside 4,000 casts
        return any(index in inside for index in written)
    return bool(operands)


# DuckDB's names of text (VARCHAR and the names it takes for it, also with a length: VARCHAR(10), and as
# CHARACTER VARYING, NATIONAL CHARACTER VARYING)
_TEXT_TYPES = {"varchar", "text", "string", "char", "bpchar", "character", "nvarchar", "nchar"}


def _without_text_casts(formula: str, tokens: list[Token], places: list[int]) -> list[int]:
    """The places of a value's tokens without what DuckDB leaves out of a column of text, so that its
    message names the column: casts to text (CAST([s] AS VARCHAR), TRY_CAST([s] AS TEXT), [s]::VARCHAR,
    also VARCHAR(10) and CHARACTER VARYING), a COALESCE of one value, and parentheses around all of it."""
    while True:
        places = _unwrapped(tokens, places)
        length = _text_type_length(formula, tokens, places)
        if length and len(places) > length + 1 and formula[tokens[places[-length - 1]].start : tokens[places[-length - 1]].end] == "::":
            places = places[: -length - 1]  # [s]::VARCHAR, [s]::VARCHAR(10)
            continue
        if len(places) >= 3 and tokens[places[0]].kind == "word" and tokens[places[-1]].kind == "close" and _is_call(tokens, places[0]):
            values = _call_values(tokens, places[0])
            if _matching_open(tokens, places[-1]) != places[1] or len(values) != 1:
                return places
            name, inner = _fold(formula[tokens[places[0]].start : tokens[places[0]].end]), values[0]
            length = _text_type_length(formula, tokens, inner)
            if name in ("cast", "try_cast") and length and len(inner) > length + 1 and _fold(
                formula[tokens[inner[-length - 1]].start : tokens[inner[-length - 1]].end]
            ) == "as":
                places = inner[: -length - 1]  # CAST([s] AS VARCHAR), CAST([s] AS CHARACTER VARYING)
                continue
            if name == "coalesce":
                places = inner  # COALESCE([s])
                continue
        return places


def _text_type_length(formula: str, tokens: list[Token], places: list[int]) -> int:
    """How many of the last tokens at ``places`` name a text type of DuckDB (VARCHAR, VARCHAR(10), CHAR(5),
    CHARACTER VARYING, NATIONAL CHARACTER VARYING); 0 when they name none."""
    end, length = len(places), 0
    if end >= 4 and [tokens[i].kind for i in places[-3:]] == ["open", "number", "close"]:
        end, length = end - 3, 3  # (10)
    words = [_fold(formula[tokens[i].start : tokens[i].end]) if tokens[i].kind == "word" else "" for i in places[max(0, end - 3) : end]]
    if words[-2:] in (["character", "varying"], ["char", "varying"]):
        return length + (3 if words[-3:-2] == ["national"] else 2)
    return length + 1 if words and words[-1] in _TEXT_TYPES else 0


def _cast_suffix(formula: str, tokens: list[Token], last: int) -> int | None:
    """The :: of the cast with :: that ends with the token at ``last`` (::VARCHAR, ::VARCHAR(10),
    ::CHARACTER VARYING, ::DECIMAL(10, 2)), or None."""
    end: int | None = last
    if tokens[last].kind == "close":  # the length of VARCHAR(10)
        opening = _matching_open(tokens, last)
        end = None if opening is None else _previous(tokens, opening)
    words = 0
    while end is not None and tokens[end].kind == "word":
        end, words = _previous(tokens, end), words + 1
    return end if words and end is not None and formula[tokens[end].start : tokens[end].end] == "::" else None


def _fine_operands(formula: str, tokens: list[Token]) -> list[list[int]]:
    """The places of the tokens of each value that the formula makes a date-time in nanoseconds,
    milliseconds or seconds: the value of CAST(... AS TIMESTAMP_NS) (TRY_CAST makes no error) and the
    one before ::TIMESTAMP_MS, a call or a group in parentheses with it, also with casts by :: before it
    (LOWER('x')::TIMESTAMP_NS, ('x' || '')::TIMESTAMP_S, [s]::VARCHAR::TIMESTAMP_NS). A CASE before ::
    without parentheses is not seen."""
    found: list[list[int]] = []
    for index, token in enumerate(tokens):
        word = _fold(formula[token.start : token.end])
        target = _next_index(tokens, index)
        if word not in ("as", "::") or target is None or _fold(formula[tokens[target].start : tokens[target].end]) not in _FINE_TYPES:
            continue
        if word == "as":
            opening = _enclosing_open(tokens, index)
            call = None if opening is None else _previous(tokens, opening)
            if call is None or _fold(formula[tokens[call].start : tokens[call].end]) != "cast":
                continue  # TRY_CAST(... AS TIMESTAMP_NS) makes no error
            first, last = _next_index(tokens, opening), _previous(tokens, index)
        else:
            last = _previous(tokens, index)
            first = None if last is None else _value_start(formula, tokens, last)
        if first is not None and last is not None and first <= last:
            found.append([i for i in range(first, last + 1) if tokens[i].kind not in ("space", "comment")])
    return found


def _value_start(formula: str, tokens: list[Token], last: int) -> int | None:
    """The first token of the value that ends with the token at ``last``: a token, a call or a group in
    parentheses, with the casts by :: after it ([s]::VARCHAR, [s]::VARCHAR(10), LOWER('x'), ('x' || ''))."""
    while (colons := _cast_suffix(formula, tokens, last)) is not None:
        before = _previous(tokens, colons)  # [s]::VARCHAR(10): the value before ::VARCHAR(10)
        if before is None:
            return None
        last = before
    if tokens[last].kind != "close":
        return last
    first = _matching_open(tokens, last)
    call = None if first is None else _previous(tokens, first)
    if call is not None and tokens[call].kind == "word" and _is_call(tokens, call) and _fold(formula[tokens[call].start : tokens[call].end]) not in _NO_CALLS:
        return call  # LOWER('x')::TIMESTAMP_NS
    return first


def _enclosing_open(tokens: list[Token], index: int) -> int | None:
    """The ( whose ( ) hold the token at ``index``, or None."""
    depth = 0
    for before in range(index - 1, -1, -1):
        depth += {"close": 1, "open": -1}.get(tokens[before].kind, 0)
        if depth < 0:
            return before
    return None


def _partners(formula: str, tokens: list[Token], value: str, column: str | None, by_name: dict[str, str]) -> list[tuple[str, str] | None]:
    """What the text ``value`` of DuckDB's message (the values of ``column`` when it names one) is
    compared with in each comparison and each IN list of the formula where it is all of a value, as
    _whole_value says it: the other side, or the value before IN and the other values of the list."""

    def is_it(near: int | None, side: tuple[str, str] | None) -> bool:
        if side is None or near is None:
            return False
        if column is not None:
            return side[0] == "column" and _fold(side[1]) == _fold(column)
        token = tokens[near]
        return side == ("value", "text") and token.kind == "string" and formula[token.start + 1 : token.end - 1].replace("''", "'") == value

    found: list[tuple[str, str] | None] = []
    for index, token in enumerate(tokens):
        if token.kind == "operator" and formula[token.start : token.end] in _COMPARISONS:
            before, after = _side(formula, tokens, index, -1, by_name), _side(formula, tokens, index, 1, by_name)
            found += [after] if is_it(_previous(tokens, index), before) else []
            found += [before] if is_it(_next_index(tokens, index), after) else []
        elif token.kind == "word" and _fold(formula[token.start : token.end]) == "in" and getattr(_next(tokens, index), "kind", None) == "open":
            before = _previous(tokens, index)
            if before is not None and tokens[before].kind == "word" and _fold(formula[tokens[before].start : tokens[before].end]) == "not":
                before_side = _side(formula, tokens, before, -1, by_name)
            else:
                before_side = _side(formula, tokens, index, -1, by_name)
            listed = [(places, _whole_value(formula, tokens, places, by_name)) for places in _call_values(tokens, index)]
            for places, value_side in listed:  # DuckDB makes all of them one type: [Day] IN ('', [Ms]) is one of [Ms]
                if len(places) == 1 and is_it(places[0], value_side):
                    found += [before_side, *(other for others, other in listed if others is not places)]
    return found


# Date-times that DuckDB reads as whole numbers of seconds, milliseconds or nanoseconds: a text that
# doesn't become one stops with "Could not convert string ... to INT64"
_FINE_TYPES = ("timestamp_ns", "timestamp_ms", "timestamp_s")
_DATE_TIME_TEXT = re.compile(r"(-?\d+)-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?)?")


def _fine_literal(text: str, formula: str) -> str | None:
    """For DuckDB's INT64 message about a text that the formula writes as a date-time in nanoseconds,
    milliseconds or seconds (TIMESTAMP_NS '1500-01-01', CAST('...' AS TIMESTAMP_NS), '...'::TIMESTAMP_NS,
    also with the text in parentheses): that it is no such date-time, and for a date-time beyond the
    range of nanoseconds that range. None when the text is written another way too."""
    found = _CONVERT.search(text)
    if found is None or found.group(3) not in ("INT", "UINT") or found.group(4) is not None:
        return None
    value = found.group(2)
    tokens = tokenize(formula)
    kinds = set()
    for index, token in enumerate(tokens):
        if token.kind != "string" or formula[token.start + 1 : token.end - 1].replace("''", "'") != value:
            continue
        last = index
        while (after := _next_index(tokens, last)) is not None and tokens[after].kind == "close":  # ('x')::TIMESTAMP_NS
            opening = _group_before(formula, tokens, after)
            if opening is None or opening >= index:
                break
            last = after
        after = _next_index(tokens, last)
        target = _next_index(tokens, after) if after is not None and _fold(formula[tokens[after].start : tokens[after].end]) in ("as", "::") else None
        before = _previous(tokens, index)  # TIMESTAMP_NS 'x'
        words = [_fold(formula[tokens[i].start : tokens[i].end]) for i in (before, target) if i is not None and tokens[i].kind == "word"]
        kind = next((word for word in words if word in _FINE_TYPES), None)
        if kind is None:
            return None  # the text is a value of another kind there too
        kinds.add(kind)
    if len(kinds) != 1:
        return None
    shown = value if len(value) <= 30 else value[:29] + "…"
    if kinds == {"timestamp_ns"} and _is_date_time(value):
        return f"'{shown}' is outside the date-times with nanoseconds (TIMESTAMP_NS), from 1677-09-21 00:12:43 to 2262-04-11 23:47:16"
    return f"'{shown}' is not a date-time, but the formula needs a date-time there"


def _is_date_time(text: str) -> bool:
    """Whether a text is a date, or a date and a time of day, as DuckDB reads them: 1500-01-01 08:30:00."""
    found = _DATE_TIME_TEXT.fullmatch(text.strip())
    if found is None:
        return False
    year, month, day, hour, minute, second = (int(part or 0) for part in found.groups())
    if not (1 <= month <= 12 and 1 <= day <= 31 and hour < 24 and minute < 60 and second < 60):
        return False
    if 1 <= year <= 9999:  # Python's calendar: 2025-02-30 is no date
        try:
            dt.date(year, month, day)
        except ValueError:
            return False
    return True


def _whole_overflow(text: str) -> str | None:
    """DuckDB's message for a whole-number result beyond its type in plain words: which type,
    up to which number, and what holds a bigger one. None for other messages."""
    found = _WHOLE_OVERFLOW.search(text)
    if found:
        name, highest = _WHOLE_TYPES[found.group(1)]
    elif (division := _DIVISION.search(text) or _ABS.search(text)) is not None:  # the lowest number by -1, or its abs
        name, highest = ("HUGEINT", 2**127 - 1) if abs(int(division.group(1))) > 2**63 else ("BIGINT", 2**63 - 1)
    elif "Overflow in negation of numeric value" in text:  # -x of the lowest number of its type
        return (
            "a whole number can't be made positive: it is the lowest of its type (BIGINT reaches from "
            f"{-(2**63):,} to {2**63 - 1:,}). For a bigger type write CAST(... AS HUGEINT), for a decimal number "
            "CAST(... AS DOUBLE)"
        )
    else:
        return None
    if name == "HUGEINT":
        return _TOO_LONG
    bigger = "HUGEINT" if name in ("BIGINT", "UBIGINT") else "BIGINT"
    return (
        f"the result is beyond the whole numbers of its type, {name}, which go up to {highest:,}. For bigger whole numbers "
        f"write CAST(... AS {bigger}), for a decimal number (about 15 digits) CAST(... AS DOUBLE)"
    )


def _text_hint(text: str, raw: str, formula: str, texts: Sequence[str], schema: Mapping[str, pl.DataType]) -> str | None:
    """For a function or an operator that gets text where it needs a date or a number: which
    columns hold text, and what to do; for values of two other types that DuckDB doesn't mix, which
    they are. A column is named only when it is all of a value that fails (not [Num] in
    LEFT([Num], 1) > [n]); else the message says what to write for the value. None where it is not
    known which value fails, or when the variants nearest to the values want a value changed that is
    not a text (see _wrong_argument). ``raw``: DuckDB's whole message, with the variants of the
    function it lists; ``texts``: the columns of text; ``schema``: the types of the columns."""
    compare = _COMPARE.search(text) or _MIX.search(text) or _COMBINE.search(text)
    if compare:  # [Date] > DATE '2025-01-01', [Date] BETWEEN DATE ... AND ..., COALESCE([Date], DATE ...)
        kinds = [compare.group(1), compare.group(2)]
        where = "compare" if compare.re is _COMPARE else compare.group(3).split()[0].upper() if compare.re is _MIX else ""
        other = next((kind for kind in kinds if kind != "VARCHAR"), "").strip().upper()
        if "VARCHAR" in kinds and _TEMPORAL.match(other):  # with the type of the other value
            what, cast = _AS_TEMPORAL.get(other, ("a time" if other.startswith("TIME") else "a date-time", None))
            return _needs(what, None, _compared_texts(formula, schema, where, _family(other)), cast=cast)
        if "VARCHAR" in kinds and _NUMERIC.match(other.removesuffix("_LITERAL")):  # [Name] > 5
            return _needs("numbers", None, _compared_texts(formula, schema, where, "number"))
        if compare.re is _COMPARE:  # values of two other types: see _other_types
            return None
        return _mixed(kinds, compare.group(3) if compare.re is _MIX else "", formula)
    call = _CALL.search(text)
    if not call:
        return None
    signature = call.group(1) or call.group(2)
    name, _, arguments = signature.partition("(")
    kinds = _types(arguments.removesuffix(")"))
    if "VARCHAR" not in kinds:
        return None
    listed = raw.partition("Candidate functions:")[2]
    variants = [_types(found) for found in re.findall(r"^\s+\S+?\((.*)\) -> ", listed, re.M)]
    operator = name in _ARITHMETIC
    if operator and not _operator_written(formula, name):  # DuckDB's ROUND_EVEN([f], [Name]) adds 1 to [Name] itself
        return None
    function = None if operator else _written_name(formula, name)
    if not operator and function is None:  # a function that the formula doesn't call by this name
        return _in_a_list(formula, name, variants)
    wanted: list[str] = []  # the types that the variants nearest to the values want where they fail
    if call.group(2):  # DuckDB can't choose between the variants it lists, which all take these values: the texts
        places = [place for place, kind in enumerate(kinds) if kind == "VARCHAR"]  # (STRFTIME([s], '%Y'))
    else:
        near = _nearest(kinds, variants)
        if near is None or any(_family(kinds[place]) != "text" for place in near[0]):
            return None  # it isn't known which value fails, or a value that is no text does (REPLACE([s], [Day], 'x'))
        places = sorted(place for place in near[0] if kinds[place] == "VARCHAR")
        wanted = [variant[place] for variant in near[1] for place in sorted(near[0])]
    columns = _text_at(formula, name, places, len(kinds), operator, texts)
    other = kinds[1 - places[0]].strip().upper() if name in ("+", "-") and len(kinds) == 2 and len(places) == 1 else None
    if wanted:
        first = bool(places) and places[0] == 0
        spans = first and other == "INTERVAL" and len(columns) == 1 and _compared_with_span(formula, name, columns[0], schema)
        temporal = _temporal_need(wanted, other, first, spans)
    elif variants and all(any(_TEMPORAL.match(kind) for kind in variant) for variant in variants):
        temporal = ("a date", "DATE")
    else:
        temporal = None
    if temporal is not None:
        return _needs(temporal[0], function, columns, cast=temporal[1])
    if other is not None and _TEMPORAL.match(other):  # [Day] + [s]: none of a date, a time or a time span
        return None
    if name == "+":
        return _needs("numbers to add", None, columns)
    if operator or (variants and all(any(_NUMERIC.match(kind) for kind in variant) for variant in variants)) or _for_numbers(variants):
        numbers = [kind for kind in wanted if _NUMERIC.match(kind)]
        whole = bool(numbers) and all(_WHOLE.match(kind) for kind in numbers)
        if whole:  # LEFT([s], [Name]): CAST AS DOUBLE gives no variant of LEFT; one of the type it takes does
            cast = numbers[0] if len(set(numbers)) == 1 else "BIGINT" if "BIGINT" in numbers else None
        else:
            cast = "DOUBLE" if not numbers or "DOUBLE" in numbers else numbers[0] if len(set(numbers)) == 1 else None
        return _needs("whole numbers" if whole else "numbers", function, columns, cast=cast)
    return None


def _temporal_need(wanted: list[str], other: str | None, first: bool, spans: bool = False) -> tuple[str, str] | None:
    """What a text must be where the variants nearest to the values want the types ``wanted``, when
    that is a date, a date-time, a time or a time span, and the type of the CAST that makes it one.
    ``other``: the type of the other value of + or -, and ``first``: whether the text is the value
    before it. A text before a time span is a date-time that moves ([Date] + INTERVAL 1 MONTH; a date
    would drop the time of day of a text with one), or a time span when the result is compared with
    one (``spans``: [SpanTxt] - [Span] > INTERVAL 0 HOUR); else, where the variants take the kind of the
    other value, the text gets its type ([Day] - [s]: a date, [Span] + [s]: a time span), else a time
    span where they take one ([When] + [s]). Without such a value: a date where the variants take
    dates (YEAR, DATE_DIFF), else times or time spans alone."""
    types = {kind.strip().upper() for kind in wanted}
    if other is not None and _TEMPORAL.match(other):
        if first and _family(other) == "span" and any(_family(kind) in ("date", "date-time") for kind in types):
            return _AS_TEMPORAL["INTERVAL" if spans and "INTERVAL" in types else "TIMESTAMP"]
        if any(_family(kind) == _family(other) for kind in types) and other in _AS_TEMPORAL:
            return _AS_TEMPORAL[other]
        return _AS_TEMPORAL["INTERVAL"] if "INTERVAL" in types else None
    if not types or not all(_TEMPORAL.match(kind) for kind in types):
        return None
    families = {_family(kind) for kind in types}
    if families & {"date", "date-time"}:
        return ("a date", "DATE")
    if families == {"span"}:
        return _AS_TEMPORAL["INTERVAL"]
    return ("a time", "TIME") if families == {"time"} else None


def _compared_with_span(formula: str, name: str, column: str, schema: Mapping[str, pl.DataType]) -> bool:
    """Whether the formula compares [column] + or - (``name``) a value with a time span: a time span
    written in it (INTERVAL 0 HOUR, INTERVAL '1 hour', also with a minus or in parentheses) or a
    column of time spans, on either side, also with the sum in parentheses: [SpanTxt] - [Span] >
    INTERVAL 0 HOUR, ([SpanTxt] - INTERVAL 1 HOUR) > [Span]. A value of more parts than [column] and
    the other one, BETWEEN, IN and functions that give time spans are not looked at."""
    tokens = tokenize(formula)
    by_name = {_fold(each): each for each in schema}
    for index, token in enumerate(tokens):
        if token.kind != "operator" or formula[token.start : token.end] != name:
            continue
        left, right = _operand(formula, tokens, index, before=True), _operand(formula, tokens, index, before=False)
        if not left or not right or _whole_value(formula, tokens, left, by_name) != ("column", column):
            continue
        start, end = left[0], _interval_end(formula, tokens, right[-1])  # [SpanTxt] - INTERVAL 1 HOUR > ...
        while True:  # ([SpanTxt] - [Span]) > INTERVAL 0 HOUR
            before, after = _previous(tokens, start), _next_index(tokens, end)
            if before is None or after is None or tokens[after].kind != "close" or _group_before(formula, tokens, after) != before:
                break
            start, end = before, after
        for near, step in ((_next_index(tokens, end), 1), (_previous(tokens, start), -1)):
            if near is not None and tokens[near].kind == "operator" and formula[tokens[near].start : tokens[near].end] in _COMPARISONS:
                if _span_side(formula, tokens, near, step, by_name, schema):
                    return True
    return False


def _interval_end(formula: str, tokens: list[Token], index: int) -> int:
    """The last token of the time span INTERVAL 1 HOUR or INTERVAL '1 hour' whose word INTERVAL is at
    ``index``; else ``index``."""
    if tokens[index].kind != "word" or _fold(formula[tokens[index].start : tokens[index].end]) != "interval":
        return index
    amount = _next_index(tokens, index)
    if amount is None or tokens[amount].kind not in ("number", "string"):
        return index
    unit = _next_index(tokens, amount)
    if unit is not None and tokens[unit].kind == "word" and not _is_call(tokens, unit):
        return unit  # HOUR (a word such as AND after INTERVAL '1 hour' too: no comparison follows it)
    return amount


def _span_side(formula: str, tokens: list[Token], comparison: int, step: int, by_name: dict[str, str], schema: Mapping[str, pl.DataType]) -> bool:
    """Whether the value after (``step`` 1) or before (-1) the comparison at ``comparison`` is a time
    span: a column of time spans, or a value that begins with the word INTERVAL (INTERVAL 1 HOUR), also
    after ( or a minus: (INTERVAL 1 HOUR), -INTERVAL 1 HOUR."""
    side = _side(formula, tokens, comparison, step, by_name)
    if side is not None:
        return side[0] == "column" and _polars_family(schema[side[1]]) == "span"
    if step > 0:
        start = _next_index(tokens, comparison)
    else:  # back to what comes before the value: (, a comma, AND, OR, NOT, WHEN, ...
        start, depth = None, 0
        for before in range(comparison - 1, -1, -1):
            kind = tokens[before].kind
            depth += {"close": 1, "open": -1}.get(kind, 0)
            text = _fold(formula[tokens[before].start : tokens[before].end])
            if depth < 0 or (depth == 0 and (kind == "comma" or (kind == "word" and text in _BESIDE))):
                break
            if kind not in ("space", "comment"):
                start = before
    while start is not None and (tokens[start].kind == "open" or (tokens[start].kind == "operator" and formula[tokens[start].start : tokens[start].end] in ("-", "+"))):
        start = _next_index(tokens, start)
    return start is not None and tokens[start].kind == "word" and _fold(formula[tokens[start].start : tokens[start].end]) == "interval"


def _operator_written(formula: str, operator: str) -> bool:
    """Whether the formula writes this operator of DuckDB's message: a function of DuckDB can use one
    itself (ROUND_EVEN([f], [Name]) adds 1 to [Name])."""
    return any(t.kind == "operator" and formula[t.start : t.end] == operator for t in tokenize(formula))


_WHOLE = re.compile(r"U?(?:TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT)$")  # the types of whole numbers in DuckDB's lists
# A text compared with a value of these types: what it must be, and the CAST that makes it one (a
# date for a date-time would lose its time, and a date can't be compared with a time)
_AS_TEMPORAL = {
    "DATE": ("a date", "DATE"),
    "TIMESTAMP": ("a date-time", "TIMESTAMP"),
    "TIMESTAMP_S": ("a date-time", "TIMESTAMP"),
    "TIMESTAMP_MS": ("a date-time", "TIMESTAMP"),
    "TIMESTAMP_NS": ("a date-time", "TIMESTAMP"),
    "TIMESTAMP WITH TIME ZONE": ("a date-time", "TIMESTAMPTZ"),
    "TIME": ("a time", "TIME"),
    "TIME_NS": ("a time", "TIME_NS"),
    "INTERVAL": ("a time span", "INTERVAL"),
}


def _written_name(formula: str, function: str) -> str | None:
    """A function of DuckDB's message as the formula writes it (EXTRACT for date_part), or None when
    the formula doesn't call it by that name: a helper of Tafl or of DuckDB calls it (LIST_SUM
    calls SUM), and its places are not those of the formula."""
    names = {_fold(function), *_ALIASES.get(_fold(function), ())}
    tokens = tokenize(formula)
    for index, token in enumerate(tokens):
        if token.kind == "word" and _fold(formula[token.start : token.end]) in names and _is_call(tokens, index):
            return formula[token.start : token.end]
    return None


def _in_a_list(formula: str, function: str, variants: list[list[str]]) -> str | None:
    """For SUM, AVG or another function that gets text where it needs numbers, which a formula
    calls through a function of lists (LIST_SUM([Codes]) calls SUM): that function, as the formula
    writes it, and that its list holds text. None when the formula doesn't write such a function."""
    if not (variants and all(any(_NUMERIC.match(kind) for kind in variant) for variant in variants)) and not _for_numbers(variants):
        return None
    lists = {f"list_{_fold(function)}", f"array_{_fold(function)}"}
    tokens = tokenize(formula)
    written = {formula[t.start : t.end] for i, t in enumerate(tokens) if t.kind == "word" and _fold(formula[t.start : t.end]) in lists and _is_call(tokens, i)}
    if len(written) != 1:
        return None
    return f"{written.pop()} needs numbers in its list, but the list holds text"


def _nearest(given: list[str], variants: list[list[str]]) -> tuple[frozenset[int], list[list[str]]] | None:
    """The places of the values ``given`` that the variants of a function nearest to them don't take
    (by their kinds of values, see _takes, or a number of a wider type, see _narrows), and those
    variants (their types for these values): the variants with the fewest such places, when they all
    have the same ones. None otherwise."""
    misses: list[tuple[frozenset[int], list[str]]] = []
    for variant in variants:
        wanted = _in_places(variant, len(given))
        if wanted is not None:
            pairs = enumerate(zip(given, wanted, strict=True))
            misses.append((frozenset(p for p, (have, want) in pairs if not _takes(want, have) or _narrows(want, have)), wanted))
    if not misses:
        return None
    fewest = min(len(places) for places, _ in misses)
    nearest = [(places, wanted) for places, wanted in misses if len(places) == fewest]
    if not fewest or len({places for places, _ in nearest}) != 1:
        return None
    return nearest[0][0], [wanted for _, wanted in nearest]


def _text_at(formula: str, name: str, places: list[int], count: int, operator: bool, texts: Sequence[str]) -> list[str]:
    """The columns of text that are all of the value at these ``places`` of the function or operator
    ``name`` (of ``count`` values) where the formula writes it, also in parentheses: [Name] in
    LEFT([s], [Name]) and LEFT([s], ([Name])), not in LEFT([s], LEFT([Name], 1))."""
    by_name = {_fold(text): text for text in texts}
    tokens = tokenize(formula)
    found: list[str] = []
    for place in places:
        for indexes in _written_arguments(formula, name, place, count, operator) or []:
            value = _whole_value(formula, tokens, indexes, by_name)
            if value is not None and value[0] == "column" and value[1] not in found:
                found.append(value[1])
    return found


def _for_numbers(variants: list[list[str]]) -> bool:
    """Whether a function's variants take numbers, and besides them only true or false, dates,
    times and time spans: SUM (also of true and false) and AVG (also of date-times and times)."""
    kinds = [kind for variant in variants for kind in variant]
    return any(_NUMERIC.match(kind) for kind in kinds) and all(
        _NUMERIC.match(kind) or _TEMPORAL.match(kind) or kind == "BOOLEAN" for kind in kinds
    )


# What DuckDB's messages name a clause that a formula can write in other words: COALESCE for ISNULL
# and IFNULL, CASE for IIF and IF; GREATEST and LEAST, whose message names no clause, compare
_WRITTEN_AS = {"COALESCE": ("coalesce", "isnull", "ifnull"), "CASE": ("case", "iif", "if"), "": ("greatest", "least")}


def _mixed(kinds: list[str], where: str, formula: str) -> str | None:
    """For values of two types that COALESCE or CASE get and DuckDB doesn't mix, as in
    COALESCE([Date], 0): which types they are, and that CAST(... AS VARCHAR) makes any value text.
    For BETWEEN, GREATEST and LEAST (``where`` is empty), which compare their values, only which
    types they are: as text the values would be compared as texts, which keeps other rows. The
    clause is named as the formula writes it (ISNULL, IFNULL, IIF, IF), when it writes one of its
    names only. None for types without words of their own, or with the same words (a time with
    nanoseconds and one without, see _TIME_MIX)."""
    words = [(_words(kind) or (None,))[0] for kind in kinds]
    if None in words or words[0] == words[1]:
        return None
    clause = where.split()[0].upper() if where.split() else ""
    tokens = tokenize(formula)
    written: dict[str, str] = {}  # the clause's names that the formula writes, as it writes them
    for index, token in enumerate(tokens):
        text = formula[token.start : token.end]
        if token.kind == "word" and _fold(text) in _WRITTEN_AS.get(clause, ()) and (_fold(text) == "case" or _is_call(tokens, index)):
            written.setdefault(_fold(text), text)
    subject = next(iter(written.values())) if len(written) == 1 else "BETWEEN" if clause == "BETWEEN" else "the formula"
    if clause in ("COALESCE", "CASE"):  # the value of one of the values: as text, all are text
        return (
            f"{subject} gets {words[0]} and {words[1]}, which can't be mixed: write its values in one type "
            "(CAST(... AS VARCHAR) makes any value text)"
        )
    compares = clause == "BETWEEN" or (clause == "" and written)  # GREATEST and LEAST compare their values
    return f"{subject} gets {words[0]} and {words[1]}, which can't be {'compared' if compares else 'mixed'}"


def _family(duckdb_type: str) -> str | None:
    """What values a type of DuckDB's messages holds: "number", "text", "date", "date-time", "time",
    "span" (a time span), "truth" (true or false), "binary", "list" or "record"; "any" for a type
    that a function's variant takes any type for (ANY, T); None for others (BIT, UUID, ...). A number
    in a formula is an INTEGER_LITERAL there, a text in quotes a STRING_LITERAL."""
    kind = duckdb_type.strip().upper().removesuffix("_LITERAL")
    if kind.endswith("]"):
        return "list"
    if kind.startswith(("STRUCT", "MAP", "UNION")):
        return "record"
    if kind == "ANY" or re.fullmatch(r"[A-Z]", kind):
        return "any"
    if kind in ("VARCHAR", "STRING"):
        return "text"
    families = {"BOOLEAN": "truth", "DATE": "date", "INTERVAL": "span", "BLOB": "binary"}
    if kind in families:
        return families[kind]
    if kind.startswith("TIMESTAMP"):
        return "date-time"
    if kind.startswith("TIME"):
        return "time"
    return "number" if _NUMERIC.match(kind) or re.fullmatch(r"U?INT\d+", kind) else None


def _words(duckdb_type: str) -> tuple[str, str] | None:
    """A type of DuckDB's messages in words, for one value and for several: ("a date", "dates"),
    ("a whole number", "whole numbers"); None for a type without such words."""
    kind = duckdb_type.strip().upper().removesuffix("_LITERAL")
    family = _family(kind)
    if family in ("date-time", "time") and kind.endswith("WITH TIME ZONE"):
        one = "a date-time" if family == "date-time" else "a time"
        return f"{one} with a time zone", f"{one.removeprefix('a ')}s with a time zone"
    if family == "number":
        whole = re.match(r"U?(?:TINYINT|SMALLINT|INTEGER|BIGINT|HUGEINT)\b|U?INT\d+$", kind)
        return ("a whole number", "whole numbers") if whole else ("a number", "numbers")
    return {
        "text": ("text", "text"),
        "date": ("a date", "dates"),
        "date-time": ("a date-time", "date-times"),
        "time": ("a time", "times"),
        "span": ("a time span", "time spans"),
        "truth": ("true or false", "true or false values"),
        "binary": ("a binary value", "binary values"),
        "list": ("a list", "lists"),
        "record": ("a record", "records"),
    }.get(family or "")


def _not_convertible(text: str, schema: Mapping[str, pl.DataType]) -> str | None:
    """For a text that can't become the type that a formula needs there (DuckDB: "Could not convert
    string 'x' to INT32 when casting from source column Name", "invalid date field format"): the
    column that holds it and what to do, or the text. None for other messages. A source column
    that is no column of the table (``schema``), but one of a query in the formula, is not named."""
    if converted := _CONVERT.search(text):
        _, value, target, column = converted.groups()
    elif field := _FIELD.search(text):
        target, value, column = field.group(1) or field.group(2), field.group(3), field.group(4)
    else:
        return None
    if target not in _NEEDED:
        return None
    one, several, cast = _NEEDED[target]
    shown = value if len(value) <= 30 else value[:29] + "…"
    if column is None or _fold(column) not in {_fold(name) for name in schema}:
        return f"'{shown}' is not {one}, but the formula needs {one} there"
    name = "[" + column.replace("]", "]]") + "]"
    change = "" if target in ("time", "INTERVAL") else "change its type before this step, or "  # Change type makes no times
    return (
        f"{name} holds texts that are not {several}, such as '{shown}', but the formula uses its values as {several}: "
        f"{change}write TRY_CAST({name} AS {cast}), which makes such texts empty"
    )


def _other_types(text: str, raw: str, formula: str, schema: Mapping[str, pl.DataType]) -> str | None:
    """For values of a type that is not text, where a function, an operator, a comparison or a cast
    can't take them (text: see _text_hint and _not_convertible): which function or operator, the
    column and what it holds, and what to write where there is one way. None where the words of the
    message can't be sure: then DuckDB's text stays. ``schema``: the types of the table's columns."""
    if found := _NO_CAST.search(text):  # CAST([Day] AS INTEGER), [Day] IN (1, 2)
        source, target, column = found.groups()
        have, become = _words(source), _words(target)
        if have is None or become is None:
            return None
        if column is not None and _fold(column) in {_fold(name) for name in schema}:  # not a column of a query in it
            return f"{_written(column)} holds {have[1]}, which can't become {become[1]}"
        hint = f"{have[0]} can't become {become[0]}"
        if (listed := _in_list(formula, schema, _family(target), _family(source))) is not None:  # the values of IN (...) become its type
            example = _EXAMPLES.get(target.strip().upper())
            return f"{listed} holds {become[1]}, and {hint}" + (f": compare it with {example}" if example else "")
        return hint
    if found := _COMPARE.search(text):  # [Day] > 5
        return _not_comparable([found.group(1), found.group(2)], formula, schema)
    if found := _CALL.search(text):  # SUM([Day]), ROUND([Day], 2), [Day] * 2
        signature = found.group(1) or found.group(2)
        name, _, arguments = signature.partition("(")
        listed = raw.partition("Candidate functions:")[2]
        variants = [_types(variant) for variant in re.findall(r"^\s+\S+?\((.*)\) -> ", listed, re.M)]
        return _wrong_argument(name, _types(arguments.removesuffix(")")), variants, formula, schema)
    return None


_IN_WORDS = {  # what a function takes, in words, in this order (see _wanted)
    "number": "numbers", "text": "text", "date": "dates", "date-time": "dates", "time": "times", "span": "time spans",
    "truth": "true or false values", "binary": "binary values", "list": "lists", "record": "records",
}  # fmt: skip


def _wrong_argument(
    name: str, given: list[str], variants: list[list[str]], formula: str, schema: Mapping[str, pl.DataType]
) -> str | None:
    """For a function or an operator (``name`` as DuckDB writes it) that takes none of the types
    ``given``, by its ``variants``: the one value that no variant takes, when every variant that
    takes all the others wants that one in its place, and it is no text. None when a variant takes
    them all by their kinds of values (DuckDB refuses it for another reason), when two values could
    be wrong, or when the formula doesn't write the function or operator itself (a helper of Tafl
    calls it for it, as CHARINDEX calls INSTR). A whole number of a wider type, or a number with
    decimal places, doesn't count for a variant that wants a narrower whole number (DuckDB doesn't
    make a BIGINT an INTEGER by itself): [b] + [n] needs numbers, not dates (DATE + INTEGER)."""
    near: dict[int, list[str]] = {}  # the place of the one wrong value -> the types the variants want there
    for variant in variants:
        wanted = _in_places(variant, len(given))
        if wanted is None:
            continue
        pairs = list(zip(given, wanted, strict=True))
        if all(_takes(want, have) for have, want in pairs):
            return None
        wrong = [place for place, (have, want) in enumerate(pairs) if not _takes(want, have) or _narrows(want, have)]
        if len(wrong) == 1:
            near.setdefault(wrong[0], []).append(wanted[wrong[0]])
    if len(near) != 1:
        return None
    ((place, types),) = near.items()
    families = {_family(kind) for kind in types}
    have = _words(given[place])
    if have is None or _family(given[place]) == "text":
        return None
    operator = not re.fullmatch(r"\w+", name)
    found = _written_arguments(formula, name, place, len(given), operator)
    if found is None:
        return None
    column = _column_of(found, formula, schema, _family(given[place]))
    wanted = _wanted(families, types)
    if not wanted:
        return None
    subject = name if operator else (_written_name(formula, name) or name.upper())
    held = f"{column} holds {have[1]}" if column is not None else f"gets {have[0]}"
    if _fold(name) in ("strptime", "try_strptime") and place == 0:  # a text in its own format; a date as text has another
        already = " already" if _family(given[place]) in ("date", "date-time", "time") and column is not None else ""
        return f"{subject} reads dates and times from text, but {held}{already}"
    if _fold(name) in ("strftime", "strptime", "try_strptime") and "text" in families:  # a format: a text written in the formula
        return f"{subject} needs its format as a text in quotes there, such as '%d.%m.%Y', but {held}"
    if _fold(name) in ("date_diff", "date_trunc", "date_part", "date_sub") and place == 0 and "text" in families:  # 'day'
        return f"{subject} needs the part of a date as a text in quotes there, such as 'day', but {held}"
    if column is not None:
        hint = f"{subject} needs {wanted}, but {column} holds {have[1]}"
    else:
        hint = f"{subject} gets {have[0]} where it needs {wanted}"
    value = column or "..."
    if _family(given[place]) == "truth" and "number" in families:
        return f"{hint}: write CAST({value} AS INTEGER), which makes true 1 and false 0"
    if "text" in families and _family(given[place]) not in ("list", "record"):
        return f"{hint}: write CAST({value} AS VARCHAR)"
    return hint


# How wide the whole numbers of a type are, for _narrows (an unsigned type between two signed ones)
_WIDTH = {
    "TINYINT": 1, "UTINYINT": 1.5, "SMALLINT": 2, "USMALLINT": 2.5, "INTEGER": 3, "UINTEGER": 3.5, "BIGINT": 4,
    "UBIGINT": 4.5, "HUGEINT": 5, "UHUGEINT": 5.5,
}  # fmt: skip


def _narrows(wanted: str, given: str) -> bool:
    """Whether a number of the type ``given`` doesn't become one of the whole-number type ``wanted``
    by itself in DuckDB: a whole number of a wider type (BIGINT for INTEGER), or a number with
    decimal places. A number written in the formula (INTEGER_LITERAL) becomes any of them."""
    want, have = wanted.strip().upper(), given.strip().upper()
    if want not in _WIDTH or have.endswith("_LITERAL") or _family(have) != "number":
        return False
    return have not in _WIDTH or _WIDTH[have] > _WIDTH[want]


def _in_places(variant: list[str], count: int) -> list[str] | None:
    """The types that a variant of a function wants for ``count`` values, or None when it takes
    another number of them. A last type written [T...] stands for any number of values."""
    if variant and variant[-1].startswith("[") and variant[-1].endswith("...]"):
        fixed, more = variant[:-1], variant[-1][1:-4]
        return [*fixed, *[more] * (count - len(fixed))] if count >= len(fixed) else None
    return variant if len(variant) == count else None


def _takes(wanted: str, given: str) -> bool:
    """Whether a function takes a value of the type ``given`` where it wants ``wanted``, by their
    kinds of values: a number for a number, a date also where it wants a date-time."""
    want, have = _family(wanted), _family(given)
    return want == "any" or (have is not None and (have == want or (have, want) == ("date", "date-time")))


def _wanted(families: set[str | None], types: Sequence[str] = ()) -> str:
    """What a function takes in a place, in words: "numbers", "numbers or time spans", "whole
    numbers" when all its ``types`` of numbers there are whole numbers (& takes no 1.5). True or false
    values don't count beside numbers (SUM takes them), nor lists and records beside other values."""
    kinds = {kind for kind in families if kind in _IN_WORDS}
    if "number" in kinds:
        kinds.discard("truth")
    if kinds - {"list", "record"}:
        kinds -= {"list", "record"}
    numbers = [kind.strip().upper() for kind in types if _family(kind) == "number"]
    whole = bool(numbers) and all(_WHOLE.match(kind) for kind in numbers)
    words = list(dict.fromkeys(("whole numbers" if whole else "numbers") if kind == "number" else _IN_WORDS[kind] for kind in _IN_WORDS if kind in kinds))
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " or " + words[-1]


def _written_arguments(formula: str, name: str, place: int, count: int, operator: bool) -> list[list[int]] | None:
    """The tokens of the value at ``place`` (of ``count`` values) of each call of the function
    ``name`` (also by another name: DATEDIFF for date_diff), or of each use of the operator, as the
    formula writes them; None when it writes neither. The value of an operator is the token next to
    it, or a group in parentheses there (([Left]) // 5); a column that is a part of a wider value would
    fail at that value's own operator or function first. EXTRACT(YEAR FROM [Day]) has the values of
    date_part('year', [Day]); another call with another number of values gives no tokens."""
    tokens = tokenize(formula)
    names = {_fold(name), *_ALIASES.get(_fold(name), ())}
    found: list[list[int]] = []
    written = False
    for index, token in enumerate(tokens):
        text = formula[token.start : token.end]
        if operator and token.kind == "operator" and text == name:
            written = True
            found.append(_operand(formula, tokens, index, before=count == 2 and place == 0))
        elif not operator and token.kind == "word" and _fold(text) in names and _is_call(tokens, index):
            written = True
            values = _call_values(tokens, index)
            if _fold(text) == "extract" and len(values) == 1:
                values = _extract_values(formula, tokens, values[0])
            found.append(values[place] if len(values) == count else [])
    return found if written else None


def _operand(formula: str, tokens: list[Token], index: int, *, before: bool) -> list[int]:
    """The places of the tokens of the value right before (``before``) or after the operator at
    ``index``: one token, or a group in parentheses; none for the ) of a call (UPPER([s]) // 5)."""
    near = _previous(tokens, index) if before else _next_index(tokens, index)
    if near is None:
        return []
    first = last = near
    if before and tokens[near].kind == "close":
        opening = _group_before(formula, tokens, near)
        if opening is None:
            return []
        first = opening
    elif not before and tokens[near].kind == "open":
        closing = _matching_close(tokens, near)
        if closing is None:
            return []
        last = closing
    return [i for i in range(first, last + 1) if tokens[i].kind not in ("space", "comment")]


def _extract_values(formula: str, tokens: list[Token], places: list[int]) -> list[list[int]]:
    """The two values of EXTRACT(part FROM value), the tokens at ``places``: before and after FROM."""
    depth = 0
    for at, index in enumerate(places):
        token = tokens[index]
        depth += {"open": 1, "close": -1}.get(token.kind, 0)
        if depth == 0 and token.kind == "word" and _fold(formula[token.start : token.end]) == "from":
            return [places[:at], places[at + 1 :]]
    return [places]


def _call_values(tokens: list[Token], index: int) -> list[list[int]]:
    """The values of the call at ``index`` (the function's name): for each one, the places of its
    tokens that are no spaces or comments."""
    values: list[list[int]] = [[]]
    depth = 0
    for inner in range(_next_index(tokens, index) or index, len(tokens)):
        kind = tokens[inner].kind
        depth += {"open": 1, "close": -1}.get(kind, 0)
        if depth == 0:
            break
        if kind == "comma" and depth == 1:
            values.append([])
        elif kind not in ("space", "comment") and not (kind == "open" and depth == 1):
            values[-1].append(inner)
    return values


def _column_of(found: list[list[int]], formula: str, schema: Mapping[str, pl.DataType], family: str | None) -> str | None:
    """The column, as a formula writes it ([Day]), that is all of one of these values (also in
    parentheses) and holds values of ``family``, if there is one such column; None for an expression,
    a value written in the formula, or several such columns."""
    tokens = tokenize(formula)
    by_name = {_fold(name): name for name in schema}
    columns = set()
    for places in found:
        value = _whole_value(formula, tokens, places, by_name)
        if value is not None and value[0] == "column" and _polars_family(schema[value[1]]) == family:
            columns.add(value[1])
    return _written(columns.pop()) if len(columns) == 1 else None


def _not_comparable(kinds: list[str], formula: str, schema: Mapping[str, pl.DataType]) -> str | None:
    """For a comparison of values of two types that DuckDB doesn't compare, none of them text (see
    _text_hint): which column holds which, and with what to compare it where there is one way. None
    for times with nanoseconds or with a time zone, whose rules a short message can't give (see
    _nanosecond_hint), and for types without words. A column is named only when exactly one
    comparison of the formula can be the one: its sides have these two types, or one of them and a
    value whose type isn't known here (YEAR([Day]) > [When] names [When]); a column that is only part
    of a value ([Start] in [End] - [Start] > 30) is no side of its own."""
    if any("TIME_NS" in kind or "WITH TIME ZONE" in kind for kind in kinds):
        return None
    words = [_words(kind) for kind in kinds]
    families = [_family(kind) for kind in kinds]
    if None in words or "text" in families or families[0] == families[1]:
        return None
    tokens = tokenize(formula)
    by_name = {_fold(name): name for name in schema}
    pairs: set[tuple[str, str | None] | None] = set()  # None: a comparison that can be the one, without a column
    for index, token in enumerate(tokens):
        if token.kind != "operator" or formula[token.start : token.end] not in _COMPARISONS:
            continue
        sides = [_side(formula, tokens, index, -1, by_name), _side(formula, tokens, index, 1, by_name)]
        held = [None if side is None else (_polars_family(schema[side[1]]) if side[0] == "column" else side[1]) for side in sides]
        known = [family for family in held if family is not None]
        if len(known) == 2 and sorted(known) != sorted(families):
            continue  # a comparison of other types: not this one
        if len(known) == 1 and known[0] not in families:
            continue
        columns = [side[1] for side, family in zip(sides, held, strict=True) if side is not None and side[0] == "column" and family in families]
        if len(known) == 2 and len(columns) == 2:
            pairs.add((columns[0], columns[1]))
        elif columns:
            pairs.add((columns[0], None))
        else:
            pairs.add(None)
    if len(pairs) != 1 or None in pairs:
        return f"{words[0][0]} and {words[1][0]} can't be compared"
    ((one, other),) = pairs
    mine = families.index(_polars_family(schema[one]))
    held_words, others = words[mine][1], words[1 - mine]
    if other is not None:
        return f"{_written(one)} holds {held_words} and {_written(other)} holds {others[1]}, which can't be compared"
    hint = f"{_written(one)} holds {held_words}, which can't be compared with {others[0]}"
    example = _EXAMPLES.get(kinds[mine].strip().upper())
    return f"{hint}: compare it with {example}" if example else hint


_COMPARISONS = ("=", "==", "<>", "!=", "<", ">", "<=", ">=")
_BESIDE = {"and", "or", "not", "when", "then", "else", "end", "case"}  # words beside a whole value of a comparison
# Words before ( that make no call: [b] AND ([s])::TIMESTAMP_NS, [When] BETWEEN ([s])::TIMESTAMP_NS AND ...
_NO_CALLS = _BESIDE | {"between", "like", "ilike", "glob", "similar"}
_TYPED_FAMILIES = {"date": "date", "timestamp": "date-time", "timestamptz": "date-time", "time": "time"}


def _side(formula: str, tokens: list[Token], operator: int, step: int, by_name: dict[str, str]) -> tuple[str, str] | None:
    """The whole value before (``step`` -1) or after (+1) the comparison at ``operator``, as
    _whole_value says it (also in parentheses: ([Day]) > 5); None for an expression or anything else."""
    near = _previous(tokens, operator) if step < 0 else _next_index(tokens, operator)
    if near is None:
        return None
    first = last = near
    token = tokens[near]
    if token.kind == "string":  # DATE '2025-01-01' before the comparison: its word is part of the value
        word = _previous(tokens, near)
        if step < 0 and word is not None and tokens[word].kind == "word" and _fold(formula[tokens[word].start : tokens[word].end]) in _TYPED_FAMILIES:
            first = word
    elif token.kind == "word" and step > 0:
        following = _next_index(tokens, near)
        if following is not None and tokens[following].kind == "string":  # DATE '2025-01-01' after it
            last = following
    elif token.kind == "close" and step < 0:  # ([Day]) > 5, not the ) of YEAR([Day])
        opening = _group_before(formula, tokens, near)
        if opening is None:
            return None
        first = opening
    elif token.kind == "open" and step > 0:  # 5 < ([Day])
        closing = _matching_close(tokens, near)
        if closing is None:
            return None
        last = closing
    outside = _previous(tokens, first) if step < 0 else _next_index(tokens, last)
    if outside is not None:
        kind = tokens[outside].kind
        text = _fold(formula[tokens[outside].start : tokens[outside].end])
        if not (kind in ("open", "close", "comma") and (kind != "close" or step > 0) and (kind != "open" or step < 0)) and not (
            kind == "word" and text in _BESIDE
        ):
            return None  # the value is an expression: [End] - [Start] > 30, [Day] > [n] + 1
    return _whole_value(formula, tokens, [i for i in range(first, last + 1) if tokens[i].kind not in ("space", "comment")], by_name)


# A value of a type as a formula writes it, for the types whose values a message can show so
_EXAMPLES = {
    "DATE": "a date, such as DATE '2025-12-31'",
    "TIMESTAMP": "a date-time, such as TIMESTAMP '2025-12-31 08:30:00'",
    "TIME": "a time, such as TIME '08:30:00'",
    "INTERVAL": "a time span, such as INTERVAL 1 HOUR",
}


def _in_list(formula: str, schema: Mapping[str, pl.DataType], family: str | None, source: str | None = None) -> str | None:
    """The column, as a formula writes it, before IN (...) or NOT IN (...) that holds values of
    ``family``, if the formula has one such column whose list has a value of the type ``source``
    (DuckDB's family of the values that can't become ``family``): DuckDB makes the values of the list
    values of its type ([Day] IN (1, 2) makes 1 and 2 dates). [Ship] IN (DATE '2025-01-01') is not it."""
    tokens = tokenize(formula)
    by_name = {_fold(name): name for name in schema}
    found = set()
    for index, token in enumerate(tokens):
        following = _next(tokens, index)
        if token.kind != "word" or _fold(formula[token.start : token.end]) != "in" or following is None or following.kind != "open":
            continue
        before = _previous(tokens, index)
        if before is not None and tokens[before].kind == "word" and _fold(formula[tokens[before].start : tokens[before].end]) == "not":
            before = _previous(tokens, before)
        side = None if before is None else tokens[before]
        if side is not None and side.kind in ("column", "quoted") and side.closed:
            name = by_name.get(_fold(_name(formula, side)))
        elif side is not None and side.kind == "word" and not _is_call(tokens, before):
            name = by_name.get(_fold(formula[side.start : side.end]))
        else:
            continue
        if name is None or _polars_family(schema[name]) != family:
            continue
        listed = _call_values(tokens, index)  # the values of IN (...), as those of a call
        if any(_value_family(formula, tokens, places, schema, by_name) == source for places in listed):
            found.add(name)
    return _written(found.pop()) if len(found) == 1 else None


def _value_family(formula: str, tokens: list[Token], places: list[int], schema: Mapping[str, pl.DataType], by_name: dict[str, str]) -> str | None:
    """The family of a value of IN (...) written as these tokens: a number, a text, TRUE or FALSE, a typed
    value (DATE '2025-01-01') or a column (see _whole_value); None for anything else."""
    value = _whole_value(formula, tokens, places, by_name)
    if value is None:
        return None
    return _polars_family(schema[value[1]]) if value[0] == "column" else value[1]


def _polars_family(dtype: pl.DataType) -> str | None:
    """What values a column holds, as _family says it for DuckDB's types."""
    if dtype == pl.String or isinstance(dtype, pl.Categorical | pl.Enum):
        return "text"
    if dtype == pl.Boolean:
        return "truth"
    if dtype.is_numeric():
        return "number"
    families = {pl.Date: "date", pl.Datetime: "date-time", pl.Time: "time", pl.Duration: "span", pl.Binary: "binary"}
    for kind, family in families.items():
        if dtype == kind:
            return family
    if isinstance(dtype, pl.List | pl.Array):
        return "list"
    return "record" if isinstance(dtype, pl.Struct) else None


def _written(column: str) -> str:
    """A column as a formula writes it: [Day], [a]]b]."""
    return "[" + column.replace("]", "]]") + "]"


def _nanosecond_hint(formula: str, nanos: Sequence[str]) -> str:
    """For a time of day with nanoseconds (TIME_NS for DuckDB) against one without (TIME): a formula
    compares them only with = and IN, and adds no INTERVAL to TIME_NS. ``nanos``: the columns of
    times with nanoseconds that the formula names."""
    if nanos:
        first = "[" + nanos[0].replace("]", "]]") + "]"
        subject = " and ".join("[" + name.replace("]", "]]") + "]" for name in nanos[:2])
        holds = "hold" if len(nanos) > 1 else "holds"
        return (
            f"{subject} {holds} times with nanoseconds, which a formula compares with a time only by = and IN: write "
            f"CAST({first} AS TIME), or a time as TIME_NS '12:00:00'"
        )
    if "time_ns" in {_fold(formula[t.start : t.end]) for t in tokenize(formula) if t.kind == "word"}:  # see _readable
        return (
            "a formula with TIME_NS gets the times of day as TIME_NS, which it compares with a TIME only by = and IN: "
            "write its times all as TIME_NS, such as TIME_NS '12:00:00'"
        )
    return (
        "a time with nanoseconds is compared with a time only by = and IN: write CAST(... AS TIME), or the time as "
        "TIME_NS '12:00:00'"
    )


def _needs(what: str, function: str | None, columns: Sequence[str], cast: str | None = "DOUBLE") -> str:
    """The hint of _text_hint: ``function`` (as typed) needs ``what``, but ``columns`` hold text.
    ``cast``: the type that a CAST makes the text, which the function takes (dates: DATE); None
    when no single CAST does it."""
    target = cast
    if not columns:
        if what == "numbers to add":
            return "+ adds numbers, but gets text: to join text use || or CONCAT(); for numbers write CAST(... AS DOUBLE)"
        subject = f"{function} gets text" if function else "a text is used"
        needed = f"{subject} where {what} {'is' if what.startswith('a ') else 'are'} needed"
        return f"{needed}: write CAST(... AS {target})" if target else needed
    names = ["[" + name.replace("]", "]]") + "]" for name in columns]  # as a formula writes them
    subject = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    one = len(names) == 1
    holds, its = ("holds", "its") if one else ("hold", "their")
    kinds = {
        "a date": ("a date", "dates"),
        "a date-time": ("a date-time", "date-times"),
        "a time": ("a time", "times"),
        "a time span": ("a time span", "time spans"),
        "whole numbers": ("a whole number", "whole numbers"),
    }
    kind = kinds.get(what, ("a number", "numbers"))[0 if one else 1]
    ways = [] if what in ("a time", "a time span") else [f"change {its} type to {kind} before this step"]  # Change type makes no times
    ways += [f"write CAST({names[0]} AS {target})"] if target else []
    change = ", or ".join(ways)
    if what == "numbers to add":
        return f"{subject} {holds} text: to join text use || or CONCAT(); to add numbers, {change}"
    if function:
        return f"{function} needs {what}, but {subject} {holds} text" + (f": {change}" if change else "")
    return f"{subject} {holds} text, not {what}" + (f": {change}" if change else "")


def _compared_texts(formula: str, schema: Mapping[str, pl.DataType], where: str, family: str | None) -> list[str]:
    """The columns of text that the formula compares with a value of ``family`` (DuckDB's other
    type), or mixes with one: in the sides of a comparison (``where`` "compare"), or in the values of
    BETWEEN, of COALESCE (also as ISNULL and IFNULL), of CASE (also as IIF and IF) or of GREATEST and
    LEAST (``where`` empty). A column is named only when it is all of such a value, and when no other
    comparison or clause can be the one that fails; else none, and the message says what to write
    for the value: in [n] >= REPEAT([Num], 2) and [n] > [Num] || '0' the text is no column."""
    tokens = tokenize(formula)
    by_name = {_fold(name): name for name in schema}
    named: set[tuple[str, ...]] = set()
    for values in _compared_values(formula, tokens, where, by_name):
        held = [None if value is None else _polars_family(schema[value[1]]) if value[0] == "column" else value[1] for value in values]
        if None not in held and not ("text" in held and any(_comparable(kind, family) for kind in held)):
            continue  # values of known types, not a text with one of the other type: not this one
        texts = [value[1] for value, kind in zip(values, held, strict=True) if kind == "text" and value is not None and value[0] == "column"]
        if not texts:
            return []  # it can be the one, and no column is its text: LEFT([Num], 1) < [n]
        named.add(tuple(dict.fromkeys(texts)))
    return list(named.pop()) if len(named) == 1 else []


def _comparable(kind: str | None, family: str | None) -> bool:
    """Whether a value of the family ``kind`` counts as one of ``family`` in a comparison (a date
    also as one of date-times)."""
    return kind is not None and (kind == family or {kind, family} == {"date", "date-time"})


def _compared_values(formula: str, tokens: list[Token], where: str, by_name: dict[str, str]) -> list[list[tuple[str, str] | None]]:
    """The values of each comparison of the formula (``where`` "compare"), or of each clause of
    DuckDB's message (BETWEEN, COALESCE, CASE; empty for GREATEST and LEAST), each as _whole_value
    says it."""
    calls = () if where == "compare" else _WRITTEN_AS.get(where, ())
    groups: list[list[tuple[str, str] | None]] = []
    for index, token in enumerate(tokens):
        text = _fold(formula[token.start : token.end])
        if where == "compare" and token.kind == "operator" and text in _COMPARISONS:
            groups.append([_side(formula, tokens, index, -1, by_name), _side(formula, tokens, index, 1, by_name)])
        elif token.kind != "word":
            continue
        elif where == "BETWEEN" and text == "between":
            groups.append(_between_values(formula, tokens, index, by_name))
        elif where == "CASE" and text == "case":
            groups.append([_whole_value(formula, tokens, places, by_name) for places in _case_values(formula, tokens, index)])
        elif text in calls and _is_call(tokens, index):
            values = _call_values(tokens, index)
            if text in ("iif", "if"):  # IIF(condition, value, value)
                values = values[1:]
            groups.append([_whole_value(formula, tokens, places, by_name) for places in values])
    return groups


def _between_values(formula: str, tokens: list[Token], index: int, by_name: dict[str, str]) -> list[tuple[str, str] | None]:
    """The three values of the BETWEEN at ``index``, each as _whole_value says it: the one before it
    (also before NOT BETWEEN) and its two bounds."""
    before = _previous(tokens, index)
    is_not = before is not None and tokens[before].kind == "word" and _fold(formula[tokens[before].start : tokens[before].end]) == "not"
    first = _side(formula, tokens, before if is_not and before is not None else index, -1, by_name)
    bounds: list[list[int]] = [[]]
    depth = 0
    for inner in range(index + 1, len(tokens)):
        token = tokens[inner]
        if token.kind in ("space", "comment"):
            continue
        word = _fold(formula[token.start : token.end]) if token.kind == "word" else ""
        depth += {"open": 1, "close": -1}.get(token.kind, 0)
        if depth < 0 or (depth == 0 and (token.kind == "comma" or word in ("or", "then", "else", "end", "when"))):
            break
        if depth == 0 and word == "and":
            if len(bounds) == 2:
                break
            bounds.append([])
            continue
        bounds[-1].append(inner)
    return [first, *(_whole_value(formula, tokens, places, by_name) for places in bounds)]


def _case_values(formula: str, tokens: list[Token], index: int) -> list[list[int]]:
    """The tokens of each value that the CASE at ``index`` gives: after THEN and after ELSE."""
    values: list[list[int]] = []
    current: list[int] | None = None
    depth = nested = 0
    for inner in range(index + 1, len(tokens)):
        token = tokens[inner]
        if token.kind in ("space", "comment"):
            continue
        word = _fold(formula[token.start : token.end]) if token.kind == "word" else ""
        depth += {"open": 1, "close": -1}.get(token.kind, 0)
        if depth < 0:
            break
        if depth == 0 and word == "case":
            nested += 1
        elif depth == 0 and word == "end" and nested:
            nested -= 1
        elif depth == 0 and word in ("when", "then", "else", "end"):
            if current is not None:
                values.append(current)
            current = [] if word in ("then", "else") else None
            if word == "end":
                break
            continue
        if current is not None:
            current.append(inner)
    return values


def _whole_value(formula: str, tokens: list[Token], places: list[int], by_name: dict[str, str]) -> tuple[str, str] | None:
    """The value written as the tokens at ``places``, also in parentheses (([Day]) is [Day]):
    ("column", its name in ``by_name``), or ("value", its family) for a number, a text, TRUE or FALSE
    and a typed value such as DATE '2025-01-01'; None for an expression or anything else."""
    places = _unwrapped(tokens, places)
    if len(places) == 2 and tokens[places[0]].kind == "word" and tokens[places[1]].kind == "string":  # DATE '2025-01-01'
        family = _TYPED_FAMILIES.get(_fold(formula[tokens[places[0]].start : tokens[places[0]].end]))
        return None if family is None else ("value", family)
    if len(places) != 1:
        return None
    token = tokens[places[0]]
    text = _fold(formula[token.start : token.end])
    if token.kind in ("column", "quoted") and token.closed:
        name = by_name.get(_fold(_name(formula, token)))
        return None if name is None else ("column", name)
    if token.kind == "number":
        return ("value", "number")
    if token.kind == "string":
        return ("value", "text")
    if token.kind == "word" and not _is_call(tokens, places[0]) and getattr(_next(tokens, places[0]), "kind", None) != "string":
        if text in ("true", "false"):
            return ("value", "truth")
        name = by_name.get(text)  # not DATE of DATE '2025-01-01'
        return None if name is None else ("column", name)
    return None


def _unwrapped(tokens: list[Token], places: list[int]) -> list[int]:
    """The places of a value's tokens without the parentheses around all of it: ([Name]) is [Name]."""
    while len(places) > 2 and tokens[places[0]].kind == "open" and tokens[places[-1]].kind == "close":
        if _matching_open(tokens, places[-1]) != places[0]:
            break  # ([a]) + ([b]): two values
        places = places[1:-1]
    return places


def _matching_open(tokens: list[Token], index: int) -> int | None:
    """The ( of the ) at ``index``."""
    depth = 0
    for before in range(index, -1, -1):
        depth += {"close": 1, "open": -1}.get(tokens[before].kind, 0)
        if depth == 0:
            return before
    return None


def _matching_close(tokens: list[Token], index: int) -> int | None:
    """The ) of the ( at ``index``."""
    depth = 0
    for after in range(index, len(tokens)):
        depth += {"open": 1, "close": -1}.get(tokens[after].kind, 0)
        if depth == 0:
            return after
    return None


def _group_before(formula: str, tokens: list[Token], index: int) -> int | None:
    """The ( of the group in parentheses that ends with the ) at ``index``; None for the ) of a call
    (YEAR([Day])) and for a ) without its (."""
    opening = _matching_open(tokens, index)
    word = None if opening is None else _previous(tokens, opening)
    if opening is None or (word is not None and tokens[word].kind == "word" and _fold(formula[tokens[word].start : tokens[word].end]) not in _NO_CALLS):
        return None
    return opening


def _types(arguments: str) -> list[str]:
    """The types of a list of them as DuckDB writes it: VARCHAR, DECIMAL(18,3), TIMESTAMP WITH TIME ZONE."""
    parts, depth, start = [], 0, 0
    for index, char in enumerate(arguments):
        if char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(arguments[start:index].strip())
            start = index + 1
    if arguments[start:].strip():
        parts.append(arguments[start:].strip())
    return parts


def _missing_column(name: str, formula: str, columns: Sequence[str]) -> str:
    if name not in column_names(formula):  # written without brackets: maybe not meant as a column
        tokens = tokenize(formula)
        for index, token in enumerate(tokens):
            if token.kind != "word" or _fold(formula[token.start : token.end]) != _fold(name):
                continue
            part = _DATE_PARTS.get(name.lower())
            call = _date_function(formula, tokens, index)
            if part and call:
                return f"{name} is not a column: write the date part in quotes, {call}('{part}', ...)"
            if name.lower() in _NO_ARGUMENTS:
                return f"{name} is a function: write {name.upper()}()"
    folded = {_fold(c): c for c in columns}
    cutoff = 0.75 if len(name) <= 5 else 0.6  # short names are similar to too many others
    close = difflib.get_close_matches(_fold(name), list(folded), n=1, cutoff=cutoff)
    return f"column [{name}] not found" + (f" (did you mean [{folded[close[0]]}]?)" if close else "")


def _date_function(formula: str, tokens: list[Token], index: int) -> str | None:
    """The date function (as typed) if the word at ``index`` is its first argument."""
    before = _previous(tokens, index)
    if before is None or tokens[before].kind != "open":
        return None
    function = _previous(tokens, before)
    if function is None or tokens[function].kind != "word":
        return None
    typed = formula[tokens[function].start : tokens[function].end]
    return typed if typed.lower() in _DATE_FUNCTIONS else None


def _missing_function(name: str, suggestion: str | None, formula: str) -> str:
    if (qualified := _qualified_call(name, formula)) and qualified.lower() in _TSQL_HINTS:
        return f"there is no function {qualified}: {_TSQL_HINTS[qualified.lower()]}"
    typed = next(
        (formula[t.start : t.end] for t in tokenize(formula) if t.kind == "word" and formula[t.start : t.end].lower() == name.lower()),
        name.upper(),
    )
    if name.lower() in _TSQL_HINTS:
        return f"there is no function {typed}: {_TSQL_HINTS[name.lower()]}"
    needed = 0.8 if len(name) <= 5 else 0.7  # a wrong suggestion is worse than none
    if suggestion and difflib.SequenceMatcher(None, name.lower(), suggestion.lower()).ratio() >= needed:
        return f"there is no function {typed} (did you mean {suggestion.upper()}?)"
    return f"there is no function {typed}"


def _qualified_call(name: str, formula: str) -> str | None:
    """A call of the function ``name`` after a name and a point, as typed: STDEV.S for S in
    STDEV.S([x]), where DuckDB looks for the function S of a schema STDEV. None without one."""
    tokens = [t for t in tokenize(formula) if t.kind not in ("space", "comment")]
    texts = [formula[t.start : t.end] for t in tokens]
    for index in range(2, len(tokens) - 1):
        if (
            tokens[index].kind == "word"
            and texts[index].lower() == name.lower()
            and texts[index - 1] == "."
            and tokens[index - 2].kind == "word"
            and tokens[index + 1].kind == "open"
        ):
            return f"{texts[index - 2]}.{texts[index]}"
    return None
