"""Rows: filter, sort, remove duplicates, fill empty values."""

from __future__ import annotations

import datetime as dt
import functools
import importlib.resources
import operator
import re
import threading
import zoneinfo
from collections.abc import Callable
from decimal import ROUND_FLOOR, Context, Decimal
from typing import Any, NamedTuple

import polars as pl

from tafl.api import ActionError, P, action, col, cols, dtypes, expressions, parameters, ranges

_OPERATORS = [
    ("=", "equals"),
    ("!=", "does not equal"),
    (">", "is greater than"),
    (">=", "is greater than or equal to"),
    ("<", "is less than"),
    ("<=", "is less than or equal to"),
    ("contains", "contains"),
    ("not_contains", "does not contain"),
    ("starts", "starts with"),
    ("ends", "ends with"),
    ("in", "is one of (separate with ;)"),
    ("not_in", "is none of (separate with ;)"),
    ("empty", "is empty"),
    ("not_empty", "is not empty"),
]
_LABELS = dict(_OPERATORS)
_TEXT_OPERATORS = ("contains", "not_contains", "starts", "ends")  # they look at a value's text
_PART = 1 << 16  # the most decimal numbers that one Python call writes as text (see _texts_in_parts)
_ROUND = 1 << 18  # the most decimal numbers whose texts are there at the same time (see _decimal_tests)
_MORSEL = 1 << 13  # rows of a column for each thread from which a filter writes decimal texts quickly itself
_KEEP = [("keep", "Keep matching rows"), ("remove", "Remove matching rows")]
_COMPARE = {
    "=": operator.eq,
    "!=": operator.ne,
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
}
_DECIMAL_DIGITS = 38  # an exact decimal (Decimal) holds 38 digits, decimal places included
_CONTEXT = Context(prec=2 * _DECIMAL_DIGITS)  # room for all of them (the default context keeps 28)
# The moments that date-times in nanoseconds hold, in nanoseconds since 1970 (UTC): from
# 1677-09-21 00:12:43.145224192 to 2262-04-11 23:47:16.854775807
_NANOSECONDS = (-(2**63), 2**63 - 1)
_PLACES = {"ms": 3, "us": 6, "ns": 9}  # the decimal places of a second that a unit of date-times holds, coarsest first
_UNIT_NAMES = {"us": "microseconds", "ns": "nanoseconds"}
_SHOWN = (-62_135_596_800, 253_402_300_800)  # seconds since 1970 (UTC) of the years 1 to 9999, which Tafl writes


class _Moment(NamedTuple):
    """A typed date-time or time, exactly: ``ns`` nanoseconds since 1970-01-01 00:00 (in UTC in a
    column with a time zone) or since midnight (a time). ``finer``: it has digits below a
    nanosecond that aren't 0, so it is between ``ns`` and the next nanosecond, where no value of a
    column can be. (Polars leaves out the digits that a unit doesn't hold when it reads a text.)"""

    ns: int
    finer: bool = False


@action(
    "rows.filter",
    "Filter rows",
    category="Rows",
    params=[
        P.List(
            "conditions",
            "Conditions",
            fields=[
                P.Column("column", "Column"),
                P.Choice("operator", "Operator", _OPERATORS),
                P.Text("value", "Value", visible_if={"operator": tuple(o for o, _ in _OPERATORS if "empty" not in o)}),
            ],
            min_items=1,
        ),
        P.Choice("match", "Rows must match", [("all", "all conditions (AND)"), ("any", "any condition (OR)")]),
        P.Choice("keep", "Then", _KEEP),
        P.Bool("case_sensitive", "Upper/lower case matters", default=False),
    ],
    summary=lambda p: ("Keep" if p.keep == "keep" else "Remove")
    + " rows where "
    + (" and " if p.match == "all" else " or ").join(
        f"{c.column} {_LABELS.get(c.operator, c.operator)}" + ("" if "empty" in c.operator else f" {c.value}")
        for c in p.conditions
    ),
)
def filter_rows(df, p, ctx):
    """Keeps (or removes) the rows that match the conditions.

    Values are compared with the column's type: numbers as numbers (1,5 or 1.5), dates as dates
    (31.12.2025, 2025-12-31 or "today"), times as times (08:30 or 08:30:15). Empty cells never
    equal a value, but they count as "does not equal" and "does not contain".
    """
    ranges.check_count(len(p.conditions), ranges.CONDITIONS, "conditions", "Filter rows")  # before the work
    schema = df.schema  # once: Polars makes it anew for every call, with all columns (seconds for thousands)
    typed: dict[tuple[Any, ...], Any] = {}  # each typed value read once for each type of column (see _typed)
    _read_numbers(_typed_numbers(p.conditions, schema), typed)  # all numbers in one query, before the conditions
    _read_dates(_typed_dates(p.conditions, schema), typed)  # all dates, date-times, times, true/false values too
    _read_kinds(_compared_texts(p.conditions, schema), typed)  # and what the values compared with texts would be
    # contains, starts and ends on decimal numbers: their text runs Python (see _decimal_tests)
    decimal = [
        index
        for index, c in enumerate(p.conditions)
        if c.operator in _TEXT_OPERATORS and c.column in schema and schema[c.column].is_float()
    ]
    threads = pl.thread_pool_size()
    many = len({p.conditions[index].column for index in decimal}) >= threads and df.height >= threads * _MORSEL
    if many or not df.height:  # many long columns: the filter writes them in parts for all its threads, quicker
        decimal = []  # than in turns (and a table without rows has nothing to write)
    warned: list[tuple[str, str]] = []  # (column, warning): 3 of them in full, the others in one line
    parts = {
        index: _condition(df, c, p.case_sensitive, schema, lambda text, c=c: warned.append((c.column, text)), typed)
        for index, c in enumerate(p.conditions)
        if index not in decimal
    }
    for _, text in warned[:3]:
        ctx.warn(text)
    if len(warned) > 3:
        more = len(warned) - 3
        named = ", ".join(f"'{column}'" for column, _ in warned[3:6]) + (", …" if more > 3 else "")
        ctx.warn(
            f"{more:,} more condition{'s compare' if more > 1 else ' compares'} texts character by character: {named}"
        )
    if decimal:  # many values: the rows of each condition, without keeping the texts (see _decimal_tests)
        tests, decided = _decimal_tests(df, schema, [p.conditions[index] for index in decimal], p.case_sensitive, p.match)
        if decided is not None:  # one condition keeps all rows (any of them), or one keeps none (all of them)
            return df if decided == (p.keep == "keep") else df.clear()
        parts.update((index, pl.lit(test)) for index, test in zip(decimal, tests, strict=True))
    mask_parts = [parts[index] for index in range(len(p.conditions))]
    mask = pl.all_horizontal(mask_parts) if p.match == "all" else pl.any_horizontal(mask_parts)
    mask = mask.fill_null(False)
    return df.filter(mask if p.keep == "keep" else ~mask)


@action(
    "rows.filter_formula",
    "Filter rows by formula",
    category="Rows",
    params=[
        P.Expression("condition", "Condition", condition=True, required=True, placeholder="[Amount] > 100 AND [Country] = 'DE'"),
        P.Choice("keep", "Then", _KEEP),
    ],
    summary=lambda p: ("Keep" if p.keep == "keep" else "Remove") + f" rows where {p.condition}",
)
def filter_formula(df, p, ctx):
    """Keeps (or removes) the rows for which a SQL-style condition is true, e.g.
    [Amount] > 100 AND [Country] IN ('DE', 'AT') or [Date] >= DATE '2025-01-01'."""
    return expressions.filter_rows(df, p.condition, keep=p.keep == "keep", warn=ctx.warn)


@action(
    "rows.sort",
    "Sort",
    category="Rows",
    params=[
        P.List(
            "by",
            "Sort by",
            fields=[
                P.Column("column", "Column"),
                P.Choice("order", "Order", [("asc", "Ascending (A→Z, 1→9)"), ("desc", "Descending (Z→A, 9→1)")]),
            ],
            min_items=1,
        ),
        P.Bool("empty_last", "Empty values last", default=True),
    ],
    summary=lambda p: "Sort by " + ", ".join(b.column + (" ↓" if b.order == "desc" else "") for b in p.by),
)
def sort(df, p, ctx):
    """Sorts the rows. Text is sorted like in Excel: upper and lower case count the same, letters
    with accents sort with their base letter (ä with a), ß like ss. So are categories from a
    plugin, as Filter rows compares them as text; categories that a plugin gives a fixed order are
    sorted in that order. Rows with equal values keep their order."""
    text = {name for name, dtype in df.schema.items() if dtype == pl.String or dtype == pl.Categorical}
    return df.sort(
        [dtypes.text_sort_key(df[b.column].cast(pl.String)) if b.column in text else col(b.column) for b in p.by],
        descending=[b.order == "desc" for b in p.by],
        nulls_last=p.empty_last,
        maintain_order=True,
    )


@action(
    "rows.dedupe",
    "Remove duplicates",
    category="Rows",
    params=[
        P.Columns("columns", "Compare these columns (empty = all)"),
        P.Choice(
            "keep",
            "Of rows that are equal, keep",
            [("first", "the first"), ("last", "the last"), ("none", "none (remove all of them)")],
        ),
    ],
    summary=lambda p: "Remove duplicates" + (f" of {', '.join(p.columns)}" if p.columns else ""),
)
def dedupe(df, p, ctx):
    """Removes rows that are equal in the compared columns. The row order is kept."""
    return df.unique(subset=cols(p.columns) or None, keep=p.keep, maintain_order=True)


@action(
    "rows.fill",
    "Fill empty values",
    category="Rows",
    params=[
        P.Columns("columns", "Columns", required=True),
        P.Choice(
            "method",
            "Fill with",
            [("down", "the value above (fill down)"), ("up", "the value below (fill up)"), ("value", "a fixed value")],
        ),
        P.Text("value", "Value", visible_if={"method": "value"}),
    ],
    summary=lambda p: {"down": "Fill down", "up": "Fill up"}.get(p.method, f"Fill with '{p.value}'")
    + ": "
    + ", ".join(p.columns),
)
def fill(df, p, ctx):
    """Fills empty cells: with the value above (typical for Excel lists where a group name is
    only written once), the value below, or a fixed value. Empty text counts as empty."""
    schema = df.schema  # once: Polars makes it anew for every call, with all columns (seconds for thousands)
    typed: dict[tuple[Any, ...], Any] = {}  # the fixed value read once for each type of column (see _typed)
    if p.method == "value":  # for all types of number columns in one query (a date or time: once, see _parsed)
        _read_numbers([(p.value, schema[name]) for name in p.columns if name in schema and schema[name].is_numeric()], typed)
    updates = []
    for name in dict.fromkeys(p.columns):  # a column named twice (in a project file) is filled once
        dtype = schema[name]
        column = col(name)
        if dtype == pl.String:
            column = pl.when(column.str.strip_chars() == "").then(None).otherwise(column)
        if p.method == "value":
            if (held := _held_values(dtype)) is not None:  # lists, records: Polars made them text, or stopped
                raise ActionError(_no_typed_value(name, held))
            value = _typed(p.value, dtype, name, typed)  # a value that the column's type can't take stops the step
            if dtype.is_integer() and isinstance(value, float):  # it makes the column decimal numbers: 1e400 is none
                _number_in_range(p.value.strip(), value, dtype, name)
            if isinstance(dtype, pl.Enum) and value not in (held := dtype.categories.to_list()):  # Polars left the cells empty
                raise ActionError(f"'{p.value}' doesn't fit column '{name}': it holds only these values: {_listed(held)}")
            if dtype != pl.String and not df[name].null_count():  # nothing to fill: the column stays as it is, its
                continue  # type too (Polars makes it the type of the value: a whole number 1.5 a decimal number)
            if isinstance(value, _Moment):  # in the column's unit, or in a finer one that holds it
                target, value = _moment_fill(df[name], p.value, value, name)
                updates.append((column if target == dtype else column.cast(target)).fill_null(value).alias(name))
                continue
            if isinstance(dtype, pl.Decimal):  # the type that it gives the column (Polars would make it a decimal(38, …)),
                # if the value and the column's values fit it (as Replace): NaN (Polars would make the column decimal numbers),
                # too many digits
                if (problem := dtypes.decimal_problem(df[name], value, p.value, name)) is not None:
                    raise ActionError(problem)
                target = dtypes.decimal_type_with(dtype, value)
                if (exact := dtypes.decimal_on_scale(value, dtype.scale)) is not None:
                    value = exact  # zeros beyond the column's decimal places cut nothing: 0e-39 is 0, 1,5000 is 1.50
                widened = column if target == dtype else column.cast(target)
                updates.append(widened.fill_null(pl.lit(value, dtype=target)).alias(name))
                continue
            # the type that whole numbers get with the value must keep them all, and the value (as Replace)
            if dtype.is_integer() and (problem := dtypes.whole_number_problem(df[name], value, _plain(p.value, typed))):
                raise ActionError(f"'{p.value}' doesn't fit column '{name}': {problem}")
            updates.append(column.fill_null(_for_polars(value, dtype)).alias(name))
        else:
            updates.append(column.fill_null(strategy="forward" if p.method == "down" else "backward").alias(name))
    return df.with_columns(updates)


def _condition(
    df: pl.DataFrame,
    c: Any,
    case_sensitive: bool,
    schema: pl.Schema | None = None,
    warn: Callable[[str], None] | None = None,
    typed: dict[tuple[Any, ...], Any] | None = None,
) -> pl.Expr:
    column = col(c.column)
    dtype = (df.schema if schema is None else schema)[c.column]
    op = c.operator
    if isinstance(dtype, pl.Enum) and op in (">", ">=", "<", "<="):  # in the order of its values, as Sort sorts them
        return _COMPARE[op](column, pl.lit(_category(c.value, dtype, c.column, case_sensitive), dtype=dtype))
    if isinstance(dtype, pl.Categorical | pl.Enum):  # categories (from plugins) are text, as the grid shows them
        column, dtype = column.cast(pl.String), pl.String
    text_column = dtype == pl.String

    if op in ("empty", "not_empty"):
        empty = column.is_null()
        if text_column:
            empty = empty | (column.str.strip_chars() == "")
        return empty if op == "empty" else ~empty

    if _held_values(dtype) is not None:  # lists, records: only whether they are empty
        raise ActionError(_not_comparable(c.column, dtype))

    if op in _TEXT_OPERATORS:
        if dtype == pl.Binary and _HEX.fullmatch(c.value.strip()):  # 0x and hex digits: those bytes, as for equals
            return _bytes_test(column, op, _bytes(c.value, c.column))
        if dtype == pl.Binary and dtypes.bytes_are_text(df[c.column]):  # binary values that are all text: that text
            text = column.cast(pl.String)
        else:  # their text as Split column and Pivot write it: 17 (Polars: 17.0), 2025-12-31 08:30:00 in a zone's
            text = dtypes.text_expr(column, dtype)  # local time (Polars: ...08:30:00.000000+01:00), 1d 2h 3m; bytes 0xFF00
        return _text_test(text, op, c.value, case_sensitive)

    if text_column and not case_sensitive:
        column = column.str.to_lowercase()

    if op in ("in", "not_in"):
        items = _items(c.value)
        values = [i.lower() if text_column and not case_sensitive else _typed(i, dtype, c.column, typed, compared=True) for i in items]
        if isinstance(dtype, pl.Decimal):  # values the column can't hold aren't in it
            values = [v for v in (dtypes.decimal_on_scale(v, dtype.scale) for v in values) if v is not None]
        elif dtype.is_integer():  # the same for whole numbers: not 1,5, and 300 not for an Int8
            low, high = _limits(dtype)
            values = [v for v in values if isinstance(v, int) and low <= v <= high]
        # in the column's type: whole numbers, and decimal numbers of 32 bits, whose 0.1 is another number
        # than that of 64 bits (equals compares in the column's type too)
        listed = pl.Series(values, dtype=dtype).implode() if dtype.is_integer() or dtype == pl.Float32 else values
        if dtype in (pl.Time, pl.Datetime) and values:  # in the column's unit: those it can't hold aren't in it
            held = [number for number in (_held(v, dtype) for v in values) if number is not None]
            listed = pl.Series(held, dtype=pl.Int64).cast(dtype).implode()
        found = column.is_in(listed) if values else pl.lit(False)
        return found if op == "in" else (~found).fill_null(True)

    if text_column:
        if op in (">", ">=", "<", "<=") and warn is not None and (kind := _kind(c.value, typed)) is not None:
            shown = c.value.strip()
            how = "change the column's type before this step (Change type / format)"
            if kind == "time":  # Change type makes no times: a formula does
                name = "[" + c.column.replace("]", "]]") + "]"
                how = f"use Filter rows by formula, e.g. TRY_CAST({name} AS TIME) {op} TIME '{shown}'"
            warn(
                f"Column '{c.column}' holds text, so the condition {_LABELS[op]} '{shown}' compares the texts "
                f"character by character, not as {kind}s: to compare {kind}s, {how}"
            )
        value: Any = c.value if case_sensitive else c.value.lower()
    else:
        value = _typed(c.value, dtype, c.column, typed, compared=True)
        if dtype.is_integer() and not _holds(dtype, value):  # no whole number the column holds: with all its digits
            exact = _exact(c.value, typed)
            if exact is not None:
                compared = _whole_comparison(column, op, exact, dtype)
                return compared.fill_null(True) if op == "!=" else compared
    if isinstance(value, Decimal):
        compared = _decimal_comparison(column, op, value, dtype.scale)
    elif isinstance(value, _Moment):
        compared = _moment_comparison(column, op, value, dtype)
    else:
        compared = _COMPARE[op](column, _for_polars(value, dtype))
    return compared.fill_null(True) if op == "!=" else compared


def _category(text: str, dtype: pl.Enum, column: str, case_sensitive: bool) -> str:
    """The value of an Enum column (a plugin's fixed list of values) that a typed value names, for
    is greater or less than: an Enum compares its values in their order, as Sort sorts them, not
    as texts. Upper/lower case matters as the step says. A value that names none of them stops
    the step, and so does one that names two of them when upper/lower case doesn't matter."""
    values = dtype.categories.to_list()
    named = [value for value in values if (value == text if case_sensitive else value.lower() == text.lower())]
    if len(named) == 1:
        return named[0]
    if named:
        shown = ", ".join(f"'{value}'" for value in named[:-1]) + f" and '{named[-1]}'"
        raise ActionError(
            f"'{text}' names {len(named):,} values of column '{column}' when upper/lower case doesn't matter ({shown}): "
            "turn on 'Upper/lower case matters' to compare in their order"
        )
    raise ActionError(f"'{text}' is not a value of column '{column}', which holds only these values, in this order: {_listed(values)}")


def _listed(values: list[str]) -> str:
    """Values for a message, at most 10 of them: 'S', 'M', 'L' and 2 more."""
    return ", ".join(f"'{value}'" for value in values[:10]) + (f" and {len(values) - 10:,} more" if len(values) > 10 else "")


def _bytes_test(values: pl.Expr, op: str, needle: bytes) -> pl.Expr:
    """contains, does not contain (also an empty cell), starts with or ends with, on binary values
    and bytes: 0xFF is found in 0x00FF, which its hex digits as text aren't (0x00FF holds no 0xFF)."""
    if op == "starts":
        return values.bin.starts_with(needle)
    if op == "ends":
        return values.bin.ends_with(needle)
    found = values.bin.contains(needle)
    return found if op == "contains" else (~found).fill_null(True)


def _text_test(text: pl.Expr, op: str, needle: str, case_sensitive: bool, decimal: bool = False) -> pl.Expr:
    """contains, does not contain (also an empty cell), starts with or ends with, on texts. The text
    of a decimal number has no capital letter but in NaN: then a lowercase copy of all texts isn't
    needed."""
    if not case_sensitive:
        needle = needle.lower()
        text = pl.when(text == "NaN").then(pl.lit("nan")).otherwise(text) if decimal else text.str.to_lowercase()
    if op == "starts":
        return text.str.starts_with(needle)
    if op == "ends":
        return text.str.ends_with(needle)
    found = text.str.contains(needle, literal=True)
    return found if op == "contains" else (~found).fill_null(True)


def _decimal_tests(
    df: pl.DataFrame, schema: pl.Schema, conditions: list[Any], case_sensitive: bool, match: str
) -> tuple[list[pl.Series], bool | None]:
    """contains, starts and ends on decimal-number columns: the rows that each condition keeps.
    Their text runs Python: inside a filter once for each condition and each thread of Polars,
    which took seconds for a few hundred columns. Here the values are written in rounds of at most
    ``_ROUND`` values (many short columns together, a long one in several rounds), each round in
    parts that Polars writes at the same time (``_texts_in_parts``); each test runs once for all
    the columns of a round that have it, and the round's texts are let go: with the texts of all
    values at once a filter took 10 times the memory of its data. A column's text is written once
    for all its conditions. The columns are worked out in the order of the conditions (each type
    apart: Float32 values have their own digits), and stop once the rows are decided: then the
    second value is True (one of any conditions keeps all rows) or False (one of all conditions
    keeps none), else None."""
    by_column: dict[str, list[int]] = {}
    for n, c in enumerate(conditions):
        by_column.setdefault(c.column, []).append(n)
    found: dict[int, list[pl.Series]] = {n: [] for n in range(len(conditions))}
    tests: dict[int, pl.Series] = {}
    together: pl.Series | None = None
    for kind in dict.fromkeys(schema[name] for name in by_column):
        for segments in _rounds([name for name in by_column if schema[name] == kind], df.height):
            # a fixed name: Polars' Series methods would read a name like ^a.*$ as a pattern
            texts = _texts_in_parts(pl.concat([df[name].alias("value").slice(start, size) for name, start, size in segments]), kind)
            layout, groups, offset = [], {}, 0  # each test, with the places of the texts it tests
            for name, _, size in segments:
                layout.append((offset, size))
                for n in by_column[name]:
                    groups.setdefault((conditions[n].operator, conditions[n].value), []).append((n, offset, size))
                offset += size
            for (op, needle), members in groups.items():
                tested = texts if [(o, s) for _, o, s in members] == layout else pl.concat([texts.slice(o, s) for _, o, s in members])
                result, at = pl.select(_text_test(pl.lit(tested), op, needle, case_sensitive, decimal=True)).to_series(), 0
                for n, _, size in members:
                    found[n].append(result.slice(at, size))
                    at += size
            del texts
            for name, start, size in segments:
                if start + size < df.height:
                    continue
                for n in by_column[name]:  # the last values of its column
                    tests[n] = test = pl.concat(found.pop(n)).alias("test")
                    together = test if together is None else (together | test if match == "any" else together & test)
                    if not together.null_count() and (together.all() if match == "any" else not together.any()):
                        return list(tests.values()), match == "any"
    return [tests[n] for n in range(len(conditions))], None


def _rounds(names: list[str], height: int) -> list[list[tuple[str, int, int]]]:
    """The columns ``names`` of ``height`` values in rounds of at most ``_ROUND`` values: lists of
    (column, first row, rows), many short columns in one round, a long one in several."""
    rounds: list[list[tuple[str, int, int]]] = [[]]
    room = _ROUND
    for name in names:
        start = 0
        while start < height:
            size = min(height - start, room)
            rounds[-1].append((name, start, size))
            start, room = start + size, room - size
            if not room:
                rounds.append([])
                room = _ROUND
    return [segments for segments in rounds if segments]


def _texts_in_parts(values: pl.Series, kind: pl.DataType) -> pl.Series:
    """``dtypes.text_expr`` of decimal numbers, in parts of at most ``_PART`` values that Polars
    writes at the same time, one Python call each (each value's text depends on itself only)."""
    count = max(1, -(-values.len() // _PART))
    size = -(-values.len() // count)
    padded = values.extend_constant(None, count * size - values.len())  # parts of one length, for one select
    parts = [dtypes.text_expr(pl.lit(padded.slice(k * size, size)), kind).alias(f"part{k}") for k in range(count)]
    return pl.concat([part.alias("text") for part in pl.select(parts).get_columns()]).head(values.len())


def _for_polars(value: Any, dtype: pl.DataType) -> Any:
    """A typed value as Polars takes it: a Python number only below 2^127, so a higher one (only
    ``_whole`` gives those, for a UInt128 column) needs the column's type."""
    return pl.lit(value, dtype=dtype) if isinstance(value, int) and value >= 2**127 else value


def _moment_comparison(column: pl.Expr, op: str, moment: _Moment, dtype: pl.DataType) -> pl.Expr:
    """A date-time or time column compared with a typed one, exactly: one with digits below the
    column's unit (08:30:00.0005 for milliseconds) is between two of its values. One beyond
    nanoseconds (before 1677 or after 2262) is beyond all values of a column of them: it goes to
    Polars in microseconds, which then compares it as a Python date-time, without converting the
    column. (A Python date-time can't be in the year 10000, which 31.12.9999 23:59 in New York is
    in UTC, and its summer times in 2300 aren't Polars'.)"""
    if dtype == pl.Datetime and dtype.time_unit == "ns" and not _NANOSECONDS[0] <= moment.ns <= _NANOSECONDS[1]:
        micros = moment.ns // 1000  # just after the last nanosecond that is the last one's microsecond: the next one
        micros = micros if moment.ns < 0 else max(micros, _NANOSECONDS[1] // 1000 + 1)
        return _COMPARE[op](column, pl.lit(micros, dtype=pl.Datetime("us", dtype.time_zone)))
    number, rest = divmod(moment.ns, _size(dtype))
    if rest or moment.finer:  # between two values of the column
        if op in ("=", "!="):
            return pl.when(column.is_not_null()).then(pl.lit(op == "!="))
        op = ">" if op in (">", ">=") else "<="
    return _COMPARE[op](column, pl.lit(number, dtype=dtype))


def _held(moment: _Moment, dtype: pl.DataType) -> int | None:
    """A typed date-time or time as a number of the unit of a column (see ``_size``), when it can
    be one of its values; else None: 08:30:00.0005 for milliseconds, 9999-12-31 for nanoseconds."""
    number, rest = divmod(moment.ns, _size(dtype))
    beyond = dtype == pl.Datetime and dtype.time_unit == "ns" and not _NANOSECONDS[0] <= number <= _NANOSECONDS[1]
    return None if rest or moment.finer or beyond else number


def _size(dtype: pl.DataType) -> int:
    """The nanoseconds in the unit of a date-time or time column (times are in nanoseconds)."""
    return 10 ** (9 - _PLACES[dtype.time_unit if dtype == pl.Datetime else "ns"])


def _decimal_comparison(column: pl.Expr, op: str, value: Decimal, scale: int) -> pl.Expr:
    """An exact decimal column with ``scale`` decimal places compared with a typed value, with
    all its digits, also when the value has more digits than the column can hold."""
    limit = Decimal(1).scaleb(_DECIMAL_DIGITS - scale)  # the column's values are smaller
    floor = value
    if value.copy_abs() < limit:
        floor = value.quantize(Decimal(1).scaleb(-scale), rounding=ROUND_FLOOR, context=_CONTEXT)
    if floor.copy_abs() >= limit:  # beyond all values of the column
        below = value > 0  # all of them are below it
        answer = {"=": False, "!=": True, ">": not below, ">=": not below, "<": below, "<=": below}[op]
        return pl.when(column.is_not_null()).then(pl.lit(answer))
    if floor != value:  # more decimal places than the column has: between two of its values
        if op in ("=", "!="):
            return pl.when(column.is_not_null()).then(pl.lit(op == "!="))
        op = ">" if op in (">", ">=") else "<="
    return _COMPARE[op](column, pl.lit(floor, dtype=pl.Decimal(_DECIMAL_DIGITS, scale)))


def _whole_comparison(column: pl.Expr, op: str, value: Decimal, dtype: pl.DataType) -> pl.Expr:
    """A whole-number column compared with a typed value that it can't hold (decimal places, or
    beyond its range), exactly: through the whole number below the value, in the column's type."""
    floor = int(value.to_integral_value(rounding=ROUND_FLOOR))
    if floor != value:  # between two whole numbers
        if op in ("=", "!="):
            return pl.when(column.is_not_null()).then(pl.lit(op == "!="))
        op = ">" if op in (">", ">=") else "<="
    low, high = _limits(dtype)
    if not low <= floor <= high:  # beyond all values of the column
        below = floor > high  # all of them are below it
        answer = {"=": False, "!=": True, ">": not below, ">=": not below, "<": below, "<=": below}[op]
        return pl.when(column.is_not_null()).then(pl.lit(answer))
    return _COMPARE[op](column, pl.lit(floor, dtype=dtype))


def _typed(
    text: str, dtype: pl.DataType, column: str, typed: dict[tuple[Any, ...], Any] | None, *, compared: bool = False
) -> Any:
    """``_literal``, kept in ``typed`` for the next column of the same type: reading a value takes
    Polars a millisecond or more, and a step can have thousands of columns (``_read_numbers``
    reads the numbers of a step before, all at once). ``compared``: the value is only compared
    with the column's (Filter rows), so in a period of the column's time zone (see
    ``ranges.typed_period_problem``) a moment is exact (now, today, a date-time parameter, a
    date-time with a time zone), and a local time stops only within two hours of the period's
    start or end. A written value (Fill empty values) stops in such a period, a moment too."""
    if typed is None:
        value = _literal(text, dtype, column)
    else:
        key = _key(text, dtype)
        if key not in typed:
            typed[key] = _literal(text, dtype, column, typed)
        if typed[key] is _NOT_A_NUMBER:  # read with the others: it stops the step where it is used first
            raise ActionError(_not_a_number(text, column))
        value = typed[key]
    if value is _TOO_LONG:  # the same: a number of more digits than Tafl takes in, read before they were written
        raise ranges.OutsideRange(ranges.typed_too_long(text, column))
    if isinstance(value, _Moment) and dtype == pl.Datetime and dtype.time_zone is not None:  # also today, now, parameters
        if not (compared and _one_moment(text)):  # a moment compares exactly (see ranges.typed_period_problem)
            if (problem := ranges.typed_period_problem(text, dtype.time_zone, value.ns // 1000, column, compared=compared)) is not None:
                raise ranges.OutsideRange(problem)
    if dtype.is_float():  # the decimal number is the value (a whole-number column compares the digits: see _condition)
        plain = None if typed is None else typed.get(("plain", text.strip()))  # as _read_numbers read it
        _number_in_range(text.strip(), value, dtype, column, plain)
    return value


def _one_moment(text: str) -> bool:
    """Whether a typed date-time is one moment, whatever the rules of a time zone: now, today (by the
    zone's current rules, see ``_today``), a date-time parameter, or one with a time zone
    (2026-12-01T20:00:00Z, see ``_offset``)."""
    value = text.strip()
    return isinstance(text, parameters.DateTimeText) or value.lower() in _WORDS or _offset(value) is not None


def _key(text: str, dtype: pl.DataType) -> tuple[Any, ...]:
    """The key of a typed value in ``typed`` (see ``_typed``): a date-time parameter (DateTimeText) is
    a moment: not the same as its text, and the first of two moments with one local time (its fold,
    in the hour that a clock change repeats) not the same as the second."""
    fold = text.value.fold if isinstance(text, parameters.DateTimeText) else None
    return (type(text), text, fold, dtype)


_NOT_A_NUMBER = object()  # in ``typed``: a text that ``_read_numbers`` couldn't read as a number
_TOO_LONG = object()  # in ``typed``: a number of more digits than Tafl takes in (see _number)


def _not_a_number(text: str, column: str) -> str:
    return f"'{text}' is not a number (column '{column}')"


def _typed_numbers(conditions: list[Any], schema: pl.Schema) -> list[tuple[str, pl.DataType]]:
    """The values of the ``conditions`` that ``_condition`` reads as numbers of their columns, with
    the columns' types (for ``_read_numbers``)."""
    found = []
    for c in conditions:
        dtype = schema.get(c.column)
        if dtype is None or not dtype.is_numeric() or c.operator in ("empty", "not_empty", *_TEXT_OPERATORS):
            continue
        found += [(item, dtype) for item in _items(c.value)] if c.operator in ("in", "not_in") else [(c.value, dtype)]
    return found


_DATES = (pl.Date, pl.Datetime, pl.Time, pl.Boolean)  # the types whose typed values _read_dates reads


def _typed_dates(conditions: list[Any], schema: pl.Schema) -> list[tuple[str, pl.DataType]]:
    """The values of the ``conditions`` that ``_condition`` reads as dates, date-times, times or
    true/false values of their columns, with the columns' types (for ``_read_dates``)."""
    found = []
    for c in conditions:
        dtype = schema.get(c.column)
        if dtype not in _DATES or c.operator in ("empty", "not_empty", *_TEXT_OPERATORS):
            continue
        found += [(item, dtype) for item in _items(c.value)] if c.operator in ("in", "not_in") else [(c.value, dtype)]
    return found


def _items(value: str) -> list[str]:
    """The values of is one of and is none of: separated with ; or line breaks."""
    items = [item.strip() for item in re.split(r"[;\n]", value) if item.strip()]
    if isinstance(value, parameters.DateTimeText):  # a date-time parameter alone: its value goes with it (see _literal)
        items = [parameters.DateTimeText(items[0], value.value)]
    return items


def _read_numbers(wanted: list[tuple[str, pl.DataType]], typed: dict[tuple[Any, ...], Any]) -> None:
    """``_typed`` of values typed for number columns (text and the column's type), all read in one
    query (``dtypes.parse_typed_numbers``) and kept in ``typed``: 4,000 of them took 12 s one at a
    time. A text that is no number is kept as such; it stops the step where it is used first, as
    when it was read there. The text of each number is kept too (see ``_exact``)."""
    texts = list(dict.fromkeys(text.strip() for text, _ in wanted))
    if not texts:
        return
    read = dtypes.parse_typed_numbers(texts)
    numbers = dict(zip(texts, read["number"], strict=True))
    plain = dict(zip(texts, read["plain"], strict=True))
    for value in texts:
        typed[("plain", value)] = plain[value]
    for text, dtype in wanted:
        typed[_key(text, dtype)] = _number(numbers[text.strip()], plain[text.strip()], dtype)


def _read_dates(wanted: list[tuple[str, pl.DataType]], typed: dict[tuple[Any, ...], Any]) -> None:
    """What ``_literal`` reads of values typed for date, date-time, time and true/false columns (texts
    and the columns' types): each kind in one query for all values of a step, kept in ``typed`` (see
    ``_parsed``), and the local times of the date-times in the time zones of their columns too:
    4,000 typed dates took 7 s one at a time. ``_literal`` then reads them from there; a date-time
    parameter alone, and today and now, it reads itself (they are moments of this PC's clock)."""
    texts: dict[str, set[str]] = {kind: set() for kind in _ONE}
    zones: dict[str, set[str]] = {}  # time zone -> the date-times typed for columns with it
    for text, dtype in wanted:
        value = text.strip()
        if dtype not in _DATES or isinstance(text, parameters.DateTimeText) or value.lower() in _WORDS:
            continue
        if dtype == pl.Boolean or dtype == pl.Time:
            texts["bool" if dtype == pl.Boolean else "time"].add(value)
        elif (zoned := _offset(value)) is not None:
            texts["stamp"].add(_spaced(zoned[0]))
        elif dtype == pl.Date:
            texts["date"].add(_spaced(value))
            texts["stamp"].update([_spaced(value)] if ":" in value else [])  # for a time of day
        else:
            texts["stamp"].add(_spaced(value))
            if dtype.time_zone is not None:
                zones.setdefault(dtype.time_zone, set()).add(_spaced(value))
    for kind, values in texts.items():
        values = [value for value in values if (kind, value) not in typed]
        if values:
            typed.update(zip([(kind, value) for value in values], _ONE[kind](values), strict=True))
    for zone, values in zones.items():
        stamps = [stamp for value in values if (stamp := typed[("stamp", value)]) is not None and ("zone", stamp, zone) not in typed]
        if stamps:
            typed.update(zip([("zone", stamp, zone) for stamp in stamps], _in_zones(stamps, zone), strict=True))


_TODAY = ("today", "heute")  # the start of this PC's day (see _today)
_WORDS = (*_TODAY, "now", "jetzt")  # moments of this PC's clock: read alone (see _literal)


def _dates(values: list[str]) -> list[Any]:
    """Typed dates as Python dates (as ``dtypes.parse_dates`` reads them), or None; ``_OUTSIDE`` for a
    date beyond the years 1 to 9999 (the year 0), which Python has no date of: ``_literal`` stops at it."""
    dates = dtypes.parse_dates(pl.Series(values, dtype=pl.String))
    outside = ranges.dates_outside(dates)
    if not outside.any():
        return dates.to_list()
    held = pl.select(pl.when(pl.lit(outside)).then(None).otherwise(pl.lit(dates))).to_series().to_list()
    return [_OUTSIDE if out else date for out, date in zip(outside, held, strict=True)]


_OUTSIDE = object()  # in ``typed``: a typed date beyond the years 1 to 9999 (see _dates)


def _stamps(values: list[str]) -> list[int | None]:
    """Typed date-times in microseconds since 1970 (as ``dtypes.parse_datetimes`` reads them), or None."""
    return dtypes.parse_datetimes(pl.Series(values, dtype=pl.String)).to_physical().to_list()


def _times(values: list[str]) -> list[int | None]:
    """Typed times in nanoseconds since midnight (as ``dtypes.parse_times`` reads them), or None."""
    return dtypes.parse_times(pl.Series(values, dtype=pl.String)).to_physical().to_list()


def _booleans(values: list[str]) -> list[bool | None]:
    return dtypes.parse_booleans(pl.Series(values, dtype=pl.String)).to_list()


_ONE = {"date": _dates, "stamp": _stamps, "time": _times, "bool": _booleans}  # the readings of _read_dates


def _parsed(kind: str, value: str, typed: dict[tuple[Any, ...], Any] | None) -> Any:
    """A typed text read as one ``kind`` of value (see ``_ONE``): from ``typed`` when ``_read_dates``
    read it with the other values of the step, else on its own (and kept there)."""
    if typed is not None and (kind, value) in typed:
        return typed[(kind, value)]
    found = _ONE[kind]([value])[0]
    if typed is not None:
        typed[(kind, value)] = found
    return found


def _in_zones(stamps: list[int], zone: str) -> list[int | str]:
    """Local times (in microseconds) as moments of the time zone ``zone`` (microseconds since 1970 in
    UTC); "skips" for a time that a clock change skips there, "repeats" for one that it repeats."""
    local = pl.Series(stamps, dtype=pl.Int64).cast(pl.Datetime("us"))
    moments = local.dt.replace_time_zone(zone, ambiguous="null", non_existent="null").to_physical().to_list()
    unclear = [k for k, moment in enumerate(moments) if moment is None]
    if unclear:
        earliest = local.gather(unclear).dt.replace_time_zone(zone, ambiguous="earliest", non_existent="null").to_list()
        for k, moment in zip(unclear, earliest, strict=True):
            moments[k] = "skips" if moment is None else "repeats"
    return moments


def _number(number: float | None, plain: str | None, dtype: pl.DataType) -> Any:
    """A number typed for a column of numbers (see ``_literal``), from its decimal number ``number``
    and the text ``plain`` that it was read from (``dtypes.parse_typed_numbers``), as the column's
    type compares it: an exact decimal for exact decimals, a whole number with all its digits for
    whole numbers; ``_NOT_A_NUMBER`` for a text that is no number, ``_TOO_LONG`` for one of more
    digits than Tafl takes in (1,000 before the decimal separator and 1,000 after it), told before
    its digits are written: 1e999999999 wrote a billion of them."""
    if number is None:
        return _NOT_A_NUMBER
    if ranges.too_many_digits(plain):
        return _TOO_LONG
    if isinstance(dtype, pl.Decimal):  # exact decimals: all digits
        exact = dtypes.exact_decimal(plain)
        return number if exact is None else exact
    if dtype.is_integer() and number.is_integer():  # all digits, also beyond 15
        whole = _whole(dtypes.exact_decimal(plain), dtype)
        return number if whole is None else whole
    return number


def _exact(text: str, typed: dict[tuple[Any, ...], Any] | None) -> Decimal | None:
    """A typed number (without the spaces around it) as an exact decimal with all its digits, as
    ``dtypes.parse_decimal`` reads it; None when it is no number."""
    return dtypes.exact_decimal(_plain(text, typed))


def _plain(text: str, typed: dict[tuple[Any, ...], Any] | None) -> str | None:
    """The number of a typed text as it is read (see ``dtypes.parse_typed_numbers``), from ``typed``
    when ``_read_numbers`` read it, and kept there."""
    value = text.strip()
    if typed is not None and ("plain", value) in typed:
        return typed[("plain", value)]
    plain = dtypes.parse_typed_numbers([value])["plain"][0]
    if typed is not None:
        typed[("plain", value)] = plain
    return plain


def _literal(text: str, dtype: pl.DataType, column: str, typed: dict[tuple[Any, ...], Any] | None = None) -> Any:
    """A value typed by the user, converted to the column's type. A time or a date-time is a
    ``_Moment``, with all its digits: Python's have no nanoseconds (08:30:00.000000001), and a unit
    of Polars holds only some of them; nanoseconds reach only from 1677 to 2262.

    A typed date-time is the local time of the column's zone, as the grid shows its values; one with
    a time zone (``2025-12-31T08:30:00Z``, ``+02:00``) is that moment. A date-time parameter alone (a
    ``DateTimeText``) is a moment of this PC's clock, as in formulas (``{Now}`` is this moment there
    too). ``today`` and ``now`` are in the column's unit. A date with a time of day other than
    midnight stops the step: a date column has no time to compare it with. ``typed``: the readings
    of the step's values, all at once (see ``_read_dates``)."""
    value = text.strip()
    if dtype == pl.String:
        return text
    if dtype.is_numeric():  # as _read_numbers reads many
        read = dtypes.parse_typed_numbers([value])
        number = _number(read["number"][0], read["plain"][0], dtype)
        if number is _NOT_A_NUMBER:
            raise ActionError(_not_a_number(text, column))
        return number
    if dtype == pl.Date or dtype == pl.Datetime:
        if value.lower() in _TODAY:
            return dt.date.today() if dtype == pl.Date else _moment(_today(dtype))  # the start of the local day
        if value.lower() in ("now", "jetzt") and dtype == pl.Datetime:
            return _moment(_now(dtype))
        if dtype == pl.Datetime and dtype.time_zone is not None and isinstance(text, parameters.DateTimeText):
            return _moment(expressions.moment(text.value, by_fold=True))  # also in a repeated hour
        zoned = _offset(value)
        if zoned is not None and isinstance(text, parameters.DateTimeText):  # a fixed value with an offset: its
            value, zoned = parameters.as_text(text.value), None  # value is this PC's local time, as in formulas
        if zoned is not None:
            return _with_offset(text, *zoned, dtype, column, typed)
        shown, value = value, _spaced(value)  # 2025-12-31T08:30 as 2025-12-31 08:30, which the patterns read
        if dtype == pl.Date:
            parsed = _parsed("date", value, typed)
            if parsed is _OUTSIDE:  # the year 0 (Python has no date of it)
                raise ranges.OutsideRange(ranges.typed_date_problem(text, column))
            if parsed is None:
                raise ActionError(f"'{text}' is not a date (column '{column}'); use e.g. 31.12.2025 or 2025-12-31")
            if ":" in value and _time_of_day(value, typed):  # 2025-01-01 08:30: no date of the column equals it
                how = "a parameter with a date, such as =TODAY()" if isinstance(text, parameters.DateTimeText) else "the date alone"
                raise ActionError(
                    f"'{shown}' has a time of day, but column '{column}' holds dates: use {how}, or make the column "
                    "date-times first (Change type / format)"
                )
            return parsed
        parsed = _parsed("stamp", value, typed)  # in microseconds since 1970, also beyond the years 1 to 9999
        if parsed is None:
            raise ActionError(
                f"'{text}' is not a date-time (column '{column}'); use e.g. 31.12.2025 08:30 or 2025-12-31 08:30"
            )
        if ranges.date_outside(parsed, pl.Datetime("us")):  # as the grid shows the local time of the column's zone
            raise ranges.OutsideRange(ranges.typed_date_problem(text, column))
        # the moment of the local time, and the digits below its microseconds: the local time itself can be
        # beyond nanoseconds (2262-04-12 01:00 in Lord Howe is 2262-04-11 14:00 in UTC), where Polars would
        # make it a time of 1677
        if dtype.time_zone is not None:
            parsed = _in_zone(parsed, text, column, dtype.time_zone, typed)
            if (problem := ranges.typed_moment_problem(text, dtype.time_zone, parsed, column)) is not None:
                raise ranges.OutsideRange(problem)  # in UTC too: Python holds no moment beyond the years 1 to 9999
        return _moment_of(parsed, _PLACES["us"], value)
    if dtype == pl.Time:
        parsed = _parsed("time", value, typed)
        if parsed is None:
            raise ActionError(f"'{text}' is not a time (column '{column}'); use e.g. 08:30 or 08:30:15")
        return _moment_of(parsed, _PLACES["ns"], value)
    if dtype == pl.Boolean:
        parsed = _parsed("bool", value, typed)
        if parsed is None:
            raise ActionError(f"'{text}' is not true/false (column '{column}')")
        return parsed
    if dtype == pl.Duration:
        raise ActionError(_no_typed_value(column))
    if dtype == pl.Binary:
        return _bytes(text, column)
    return text


_HEX = re.compile(r"0[xX]([0-9A-Fa-f]*)")


def _bytes(text: str, column: str) -> bytes:
    """A value typed for a binary column: 0x and hex digits (0x00FF) are those bytes, as Change
    type and Join texts write binary values (0x alone has none); any other text is the bytes of
    its text. An odd number of hex digits is no binary value: it stops the step."""
    written = _HEX.fullmatch(text.strip())
    if written is None:
        return pl.select(pl.lit(text).cast(pl.Binary)).item()
    if len(written.group(1)) % 2:
        raise ActionError(
            f"'{text.strip()}' is not a binary value (column '{column}'): write two hex digits for each byte, e.g. 0x00FF"
        )
    return bytes.fromhex(written.group(1))


def _number_in_range(text: str, number: float, dtype: pl.DataType, column: str, plain: str | None = None) -> None:
    """A number typed for a column, read as the decimal number ``number``: beyond decimal numbers
    it stops the step (1e400 would be infinite); for a column of decimal numbers also when they
    don't keep its digits, which would compare with other rows or fill in another value; a plugin's
    column of decimal numbers of 32 bits by their own range and digits. ``plain``: the number as
    the step read it (see ``_read_numbers``), else None."""
    kind = pl.Float32 if dtype == pl.Float32 else pl.Float64  # a whole-number column that it makes decimal numbers: 64 bits
    problem = ranges.typed_float_problem(text, number, column, plain=plain, dtype=kind)
    if problem is None and dtype.is_float():
        problem = ranges.typed_digits_problem(text, number, column, plain=plain, dtype=kind)
    if problem is not None:
        raise ranges.OutsideRange(problem)


def _now(dtype: pl.DataType) -> pl.Series:
    """This moment as a value of a date-time column (see ``_literal``): the local time of the
    column's time zone, or of this PC for a column without one."""
    if dtype.time_zone is None:
        return pl.Series([dt.datetime.now()], dtype=pl.Datetime(dtype.time_unit))
    return pl.Series([dt.datetime.now(dt.UTC)]).dt.convert_time_zone(dtype.time_zone).dt.cast_time_unit(dtype.time_unit)


def _today(dtype: pl.DataType) -> pl.Series:
    """The start of this PC's day as a value of a date-time column (see ``_literal``): of its local
    day for a column without a time zone; for one with a time zone, of the day in that zone by the
    zone's current rules (``_current_rules``, see ``_day_start``), also where Tafl's rules of the
    zone are older (see ``ranges.typed_period_problem``): Filter rows compares it as one moment,
    and Fill empty values writes it, or stops when it is in such a period. A zone that Python
    doesn't know: the start of the day by Tafl's rules."""
    now = _now(dtype)
    rules = None if dtype.time_zone is None else _current_rules(dtype.time_zone)
    if rules is None:
        return now.dt.truncate("1d")
    start = pl.Series([_day_start(rules, now.dt.epoch("us")[0])], dtype=pl.Int64).cast(pl.Datetime("us", "UTC"))
    return start.dt.convert_time_zone(dtype.time_zone).dt.cast_time_unit(dtype.time_unit)


def _day_start(rules: dt.tzinfo, moment: int) -> int:
    """The first moment of the day of ``moment`` by the rules of a time zone (both in microseconds
    since 1970 in UTC): its midnight, the first one where a clock change repeats it (fold 0), and
    where one skips it the moment of the change (fold 0 too: from 1970 to 2099 every such change of
    the time zone database starts at midnight)."""
    local = (_EPOCH_UTC + dt.timedelta(microseconds=moment)).astimezone(rules)
    start = dt.datetime(local.year, local.month, local.day, tzinfo=rules)
    return (start - _EPOCH_UTC) // dt.timedelta(microseconds=1)


@functools.cache
def _current_rules(zone: str) -> dt.tzinfo | None:
    """The current rules of the time zone ``zone``: those of the tzdata package where it is
    installed, as the periods of ``ranges.check_zone_periods`` come from it (on Windows Python
    reads only it anyway), else those that Python finds itself (zoneinfo: the system's first);
    None for a zone that neither knows."""
    if _ZONE_NAME.fullmatch(zone):  # a name of the time zone database, never a path
        *folders, name = zone.split("/")
        try:
            with importlib.resources.files(".".join(["tzdata", "zoneinfo", *folders])).joinpath(name).open("rb") as file:
                return zoneinfo.ZoneInfo.from_file(file, key=zone)
        except (ImportError, OSError, ValueError):  # no tzdata package, or no such zone in it
            pass
    try:
        return zoneinfo.ZoneInfo(zone)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        return None


_EPOCH_UTC = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
_ZONE_NAME = re.compile(r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*")  # America/Port-au-Prince, Etc/GMT+5, EST5EDT


def _in_zone(parsed: int, text: str, column: str, zone: str, typed: dict[tuple[Any, ...], Any] | None = None) -> int:
    """A typed date-time (in microseconds) as the local time of a column's time zone, as the grid
    shows its values: the moment, in microseconds since 1970 in UTC. A time that a clock change
    skips or repeats there is not one moment: it stops the step. From ``typed`` when
    ``_read_dates`` read it with the other values of the step."""
    key = ("zone", parsed, zone)
    moment = typed[key] if typed is not None and key in typed else _in_zones([parsed], zone)[0]
    if typed is not None:
        typed[key] = moment
    if moment == "skips":
        raise ActionError(f"'{text}' doesn't happen in the time zone of column '{column}' ({zone}): a clock change skips it")
    if moment == "repeats":
        raise ActionError(f"'{text}' happens twice in the time zone of column '{column}' ({zone}): a clock change repeats it")
    return moment


# A typed date-time with a time zone at its end: Z, or an offset such as +02:00, -0530 or +01
_OFFSET = re.compile(r"(.*[0-9]:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?)\s*([zZ]|([+-])([01][0-9]|2[0-3])(?::?([0-5][0-9]))?)")
# A typed date-time with a T and without seconds (2025-12-31T08:30, also before Z or an offset)
_T_MINUTES = re.compile(r"^([0-9]{4}-[0-9]{1,2}-[0-9]{1,2})T([0-9]{1,2}:[0-9]{2})(?=\s*(?:[zZ]|[+-][0-9]|$))")


def _spaced(value: str) -> str:
    """A typed date-time as the patterns of typed values read it: 2025-12-31T08:30 is
    2025-12-31 08:30 (with seconds they read the T)."""
    return _T_MINUTES.sub(r"\1 \2", value)


def _offset(value: str) -> tuple[str, int, str] | None:
    """A typed date-time with a time zone (``2025-12-31T08:30:00Z``, ``2025-12-31 09:30+01:00``):
    the date-time without it, the offset in minutes and the zone as typed; None without one."""
    found = _OFFSET.fullmatch(value)
    if found is None:
        return None
    minutes = 0 if found[3] is None else (int(found[4]) * 60 + int(found[5] or 0)) * (-1 if found[3] == "-" else 1)
    return found[1].strip(), minutes, found[2]


def _with_offset(
    text: str, local: str, minutes: int, zone: str, dtype: pl.DataType, column: str, typed: dict[tuple[Any, ...], Any] | None = None
) -> _Moment:
    """A typed date-time with a time zone (see ``_offset``): the moment it is, on a column with a
    time zone. A column of dates, or of date-times without a zone, has no moments to compare it
    with: the step stops."""
    if dtype == pl.Date:
        raise ActionError(f"'{text.strip()}' has a time zone ({zone}), but column '{column}' holds dates: use the date alone")
    if dtype.time_zone is None:
        raise ActionError(
            f"'{text.strip()}' has a time zone ({zone}), but column '{column}' has none: use the date and time "
            "without it, as the grid shows them"
        )
    parsed = _parsed("stamp", _spaced(local), typed)  # the local time at that offset
    if parsed is None:
        raise ActionError(f"'{text}' is not a date-time (column '{column}'); use e.g. 31.12.2025 08:30 or 2025-12-31T08:30:00Z")
    if ranges.date_outside(parsed, pl.Datetime("us")):
        raise ranges.OutsideRange(ranges.typed_date_problem(text, column))
    moment = parsed - minutes * 60_000_000
    if (problem := ranges.typed_moment_problem(text, zone, moment, column)) is not None:
        raise ranges.OutsideRange(problem)
    return _moment_of(moment, _PLACES["us"], local)


def _time_of_day(value: str, typed: dict[tuple[Any, ...], Any] | None = None) -> bool:
    """Whether a typed date has a time of day other than midnight: 2025-01-01 08:30, and one with
    digits below a microsecond only (2025-01-01 00:00:00.000000001)."""
    stamp = _parsed("stamp", value, typed)
    fraction = re.search(r":[0-9]{2}\.([0-9]+)$", value)
    return stamp is not None and (stamp % _DAY != 0 or (fraction is not None and fraction[1].strip("0") != ""))


_DAY = 86_400_000_000  # microseconds


def _moment(value: pl.Series, text: str = "") -> _Moment:
    """A date-time or a time (a Series of one) as a ``_Moment``, with the digits of the fraction
    of a second in ``text`` that its unit doesn't hold: Polars leaves them out when it reads it."""
    return _moment_of(value.to_physical()[0], _PLACES[value.dtype.time_unit if value.dtype == pl.Datetime else "ns"], text)


def _moment_of(number: int, places: int, text: str = "") -> _Moment:
    """``_moment`` of a date-time or a time as a number of its unit, which holds ``places`` decimal
    places of a second (6 for microseconds, 9 for nanoseconds and times)."""
    fraction = re.search(r":[0-9]{2}\.([0-9]+)$", text)
    below = fraction.group(1)[places:] if fraction else ""  # the digits after those of the unit
    nanoseconds = int(below[: 9 - places].ljust(9 - places, "0") or 0)
    return _Moment(number * 10 ** (9 - places) + nanoseconds, below[9 - places :].strip("0") != "")


def _moment_fill(values: pl.Series, text: str, moment: _Moment, name: str) -> tuple[pl.DataType, pl.Expr]:
    """The type of a date-time or time column ``values`` filled with a typed value, and the value
    in it. A unit that can't hold the value gets finer (milliseconds, microseconds, nanoseconds)
    when every value of the column fits; a value beyond nanoseconds (before 1677 or after 2262)
    makes a column of them microseconds, as in 0.6.2, when none of its values has digits below a
    microsecond. Else the step stops: no value changes without a word."""
    dtype = values.dtype
    if moment.finer:
        kind = "times" if dtype == pl.Time else "date-times"
        raise ActionError(f"'{text}' doesn't fit column '{name}': {kind} hold no digits below a nanosecond")
    if dtype == pl.Time:
        return dtype, pl.lit(moment.ns, dtype=dtype)
    units = list(_PLACES)
    needed = next(unit for unit in units if moment.ns % 10 ** (9 - _PLACES[unit]) == 0)  # the coarsest that holds it
    unit = max(dtype.time_unit, needed, key=units.index)
    if unit == "ns" and not _NANOSECONDS[0] <= moment.ns <= _NANOSECONDS[1]:  # beyond nanoseconds
        if needed == "ns":
            raise ActionError(
                f"'{text}' doesn't fit column '{name}': its digits below a microsecond need nanoseconds, which reach "
                "only from 1677 to 2262"
            )
        unit = "us"
    target = pl.Datetime(unit, dtype.time_zone)
    if units.index(unit) < units.index(dtype.time_unit) and (cut := _cut_with(values, target)) is not None:
        raise ActionError(
            f"'{text}' doesn't fit column '{name}': nanoseconds reach only from 1677 to 2262, so with it the "
            f"column holds microseconds, but it has values with nanoseconds (e.g. {cut[0]} would become {cut[1]})"
        )
    if units.index(unit) > units.index(dtype.time_unit) and (beyond := _beyond(values, target)).len():
        reach = ", which reach only from 1677 to 2262" if unit == "ns" else ""
        per_second = 10 ** _PLACES[dtype.time_unit]  # Polars can't write the text of a year far beyond 9999: it panics
        shown = beyond.filter(beyond.to_physical().is_between(_SHOWN[0] * per_second, _SHOWN[1] * per_second))
        example = f" (e.g. {pl.select(dtypes.text_expr(pl.lit(shown.head(1)), dtype)).item()})" if shown.len() else ""
        raise ActionError(
            f"'{text}' doesn't fit column '{name}': with it the column holds {_UNIT_NAMES[unit]}{reach}, but it has "
            f"values beyond them{example}"
        )
    if dtype.time_zone is not None and not 1 <= (year := _local_year(moment.ns, dtype.time_zone)) <= 9999:
        raise ActionError(
            f"'{text}' doesn't fit column '{name}': in its time zone ({dtype.time_zone}) this moment "
            f"is in the year {year}, and date-times reach from the year 1 to 9999"
        )
    return target, pl.lit(moment.ns // 10 ** (9 - _PLACES[unit]), dtype=target)


def _cut_with(values: pl.Series, unit: pl.DataType) -> tuple[str, str] | None:
    """A date-time of ``values`` (in nanoseconds) with digits below a microsecond, which it loses
    in ``unit`` (microseconds): as text, and as it would become; or None."""
    # a fixed name: Polars' Series methods would read a name like ^a.*$ as a pattern
    cut = values.filter(values.alias("value").to_physical() % 1000 != 0)
    if not cut.len():
        return None
    example = cut.head(1)
    return tuple(pl.select(dtypes.text_expr(pl.lit(s), s.dtype)).item() for s in (example, example.cast(unit)))


def _beyond(values: pl.Series, unit: pl.DataType) -> pl.Series:
    """The date-times of ``values`` that ``unit``, a finer one, can't hold (9999-12-31 in nanoseconds)."""
    values = values.alias("value")  # a fixed name, as in _cut_with
    return values.filter(values.is_not_null() & values.cast(unit, strict=False).is_null())


@functools.lru_cache(maxsize=64)
def _local_year(moment: int, zone: str) -> int:
    """The year of a moment (in nanoseconds) in the local time of a time zone: 9999-12-31 23:00 of
    this PC's clock can be in the year 10000 there."""
    return pl.select(pl.lit(moment // 1000, dtype=pl.Datetime("us", zone)).dt.year()).item()


def _no_typed_value(column: str, held: str = "time spans") -> str:
    return f"Column '{column}' holds {held}: a typed value can't be used with it"


def _held_values(dtype: pl.DataType) -> str | None:
    """What a column holds whose values are no single values, so that no typed value compares with
    them: lists, records, values of a plugin's own type. None for other columns."""
    if isinstance(dtype, pl.List | pl.Array):
        return "lists"
    if isinstance(dtype, pl.Struct):
        return "records"
    return "values of a plugin's own type" if isinstance(dtype, pl.Object) else None


def _not_comparable(column: str, dtype: pl.DataType) -> str:
    """The message of Filter rows for a column of ``_held_values``: what it holds, and the formula
    that does it."""
    held, name = _held_values(dtype), "[" + column.replace("]", "]]") + "]"
    message = f"Column '{column}' holds {held}, which Filter rows can't compare with a value"
    if held == "lists":  # a value of the type of the items, or a formula for any list
        value = _formula_value(dtype.inner)
        return f"{message}: use Filter rows by formula, e.g. " + (
            f"LIST_CONTAINS({name}, {value})" if value is not None else f"LEN({name}) > 0"
        )
    if held == "records" and dtype.fields:
        field = dtype.fields[0]
        value = _formula_value(field.dtype)
        test = f"= {value}" if value is not None else "IS NOT NULL"
        return f"{message}: use Filter rows by formula, e.g. STRUCT_EXTRACT({name}, {_formula_text(field.name)}) {test}"
    return message


def _formula_value(dtype: pl.DataType) -> str | None:
    """A value of type ``dtype`` as a formula writes it, for the example of a message; None for a
    type that has no such value (empty values, a plugin's own values)."""
    if dtype == pl.String or dtype == pl.Categorical or isinstance(dtype, pl.Enum):
        return "'a'"
    if dtype == pl.Boolean:
        return "true"
    if dtype.is_integer():
        return "1"
    if dtype.is_float() or isinstance(dtype, pl.Decimal):
        return "1.5"
    if dtype == pl.Date:
        return "DATE '2025-12-31'"
    if dtype == pl.Datetime:  # in the unit of the column: DuckDB doesn't find microseconds among nanoseconds
        kind = {"ms": "TIMESTAMP_MS", "us": "TIMESTAMP", "ns": "TIMESTAMP_NS"}[dtype.time_unit]
        return f"CAST('2025-12-31 08:30:00' AS {'TIMESTAMPTZ' if dtype.time_zone else kind})"
    if dtype == pl.Time:  # Polars' times are nanoseconds, which DuckDB keeps apart from its times
        return "CAST('08:30:00' AS TIME_NS)"
    if dtype == pl.Duration:
        return "INTERVAL 1 HOUR"
    if dtype == pl.Binary:
        return "'a'::BLOB"
    if isinstance(dtype, pl.List | pl.Array):  # not [...]: a formula reads that as a column's name
        inner = _formula_value(dtype.inner)
        return None if inner is None else f"LIST_VALUE({inner})"
    if isinstance(dtype, pl.Struct) and dtype.fields:
        values = [_formula_value(field.dtype) for field in dtype.fields]
        if None in values:
            return None
        return "{" + ", ".join(f"{_formula_text(f.name)}: {v}" for f, v in zip(dtype.fields, values)) + "}"
    return None


def _formula_text(text: str) -> str:
    """A text in a formula: in single quotes, with each single quote doubled."""
    return "'" + text.replace("'", "''") + "'"


def _whole(number: Decimal | None, dtype: pl.DataType) -> int | None:
    """A typed whole number (as an exact decimal) with all its digits. None when it has decimal
    places, or when neither an Int64 nor the column can hold it: it is then beyond all values of
    the column."""
    if number is None or number != number.to_integral_value():
        return None
    if -(2**63) <= number < 2**63:
        return int(number)
    low, high = _limits(dtype)
    return int(number) if low <= number <= high else None


@functools.lru_cache(maxsize=32)  # a query: once for each type, not for each of thousands of conditions
def _limits(dtype: pl.DataType) -> tuple[int, int]:
    """The lowest and the highest value of a whole-number column."""
    return pl.select(low=dtype.min(), high=dtype.max()).row(0)


def _holds(dtype: pl.DataType, value: Any) -> bool:
    """Whether a whole-number column can hold a typed value. Polars compares a UInt128 column with
    -1 as Int128 numbers, in which its values from 2^127 up are empty."""
    low, high = _limits(dtype)
    return isinstance(value, int) and low <= value <= high


_ORDERING = (">", ">=", "<", "<=")


def _compared_texts(conditions: list[Any], schema: pl.Schema) -> list[str]:
    """The values that ``_condition`` compares with text columns by their order (>, >=, <, <=), also
    with columns of categories, which it compares as text: it says when one would be a date, a time
    or a number in a column of them (see ``_kind``)."""
    return [c.value for c in conditions if c.operator in _ORDERING and _as_text(schema.get(c.column))]


def _as_text(dtype: pl.DataType | None) -> bool:
    """Whether ``_condition`` compares a column of the type ``dtype`` by its order as text: text, and
    categories (from plugins), but not categories in a fixed order (Enum), which keep their order."""
    return dtype == pl.String or isinstance(dtype, pl.Categorical)


def _read_kinds(texts: list[str], typed: dict[tuple[Any, ...], Any]) -> None:
    """``_kind`` of the ``texts``, all read at once and kept in ``typed``: 4,000 of them took 16 s
    one at a time. Those read before, in this or another calculation, come from ``_KINDS``: the
    window calculates a step again after each change, and a reading takes 3 queries (6 ms)."""
    texts = [text for text in dict.fromkeys(texts) if ("kind", text) not in typed]
    with _KINDS_LOCK:
        for text in texts:
            if text in _KINDS:
                typed[("kind", text)] = _KINDS[text] = _KINDS.pop(text)  # it goes to the end: the latest last
    texts = [text for text in texts if ("kind", text) not in typed]
    if not texts:
        return
    values = [text.strip() for text in texts]
    dates = dtypes.parse_dates(pl.Series([_spaced(value) for value in values], dtype=pl.String))  # 2025-12-31T08:30 too
    times = dtypes.parse_times(pl.Series(values, dtype=pl.String))
    numbers = dtypes.parse_typed_numbers(values)["number"]
    for text, value, date, time, number in zip(texts, values, dates, times, numbers, strict=True):
        kind = "date" if date is not None else "time" if time is not None else None
        if kind is None and re.search("[0-9]", value) and number is not None:  # nan, inf, infinity have no digit
            kind = "number"
        typed[("kind", text)] = kind
    with _KINDS_LOCK:
        _KINDS.update((text, typed[("kind", text)]) for text in texts)
        if len(_KINDS) > _KINDS_KEPT:  # the oldest go
            latest = list(_KINDS.items())[-_KINDS_KEPT:]
            _KINDS.clear()
            _KINDS.update(latest)


_KINDS: dict[str, str | None] = {}  # what typed values would be (see _kind), the latest last; two threads calculate
_KINDS_LOCK = threading.Lock()
_KINDS_KEPT = 4096


def _kind(text: str, typed: dict[tuple[Any, ...], Any] | None) -> str | None:
    """What a typed value would be in a column of dates, times or numbers: "date" (31.03.2026, also
    with a time), "time" (08:30, 8:30:15) or "number" (-16, 1.234,5); None for other text, also for
    the words that Polars reads as numbers (nan, inf, infinity): a number has a digit. From
    ``typed`` when ``_read_kinds`` read it with the other values of the step."""
    typed = {} if typed is None else typed
    _read_kinds([text], typed)
    return typed[("kind", text)]
