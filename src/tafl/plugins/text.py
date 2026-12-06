"""Text: replace values, clean up text, split columns."""

from __future__ import annotations

import datetime as dt
import functools
import re
from decimal import Context, Decimal
from typing import NamedTuple

import polars as pl

from tafl.api import ActionError, P, action, col, dtypes, expressions, parameters, ranges, selector


@action(
    "text.replace",
    "Replace",
    category="Text",
    params=[
        P.Columns("columns", "In columns", required=True),
        P.Choice(
            "match",
            "Find",
            [("whole", "Whole cell value"), ("contains", "Text inside the value"), ("regex", "Regular expression")],
        ),
        P.List(
            "replacements",
            "Replace",
            fields=[P.Text("find", "Find"), P.Text("replace", "Replace with")],
            min_items=1,
        ),
        P.Bool("case_sensitive", "Upper/lower case matters", default=True),
    ],
    summary=lambda p: f"Replace in {', '.join(p.columns)}: "
    + ", ".join(f"'{r.find}' → '{r.replace}'" for r in p.replacements),
)
def replace(df, p, ctx):
    """Replaces values.

    Whole cell value: cells equal to "Find" get the new value; an empty "Find" matches empty
    cells, an empty "Replace with" makes cells empty. Text inside: every occurrence is
    replaced. Regular expression: "Replace with" can use $1, $2, ... for groups ($1_$2 is group 1,
    _ and group 2), ${name} for a named group and $$ for a $ sign; a backslash is a normal
    character (\\1 is the text \\1, with a warning that group 1 is written $1).
    """
    columns = list(dict.fromkeys(p.columns))  # a column named twice (in a project file) is changed once
    pairs = [(r.find, r.replace) for r in p.replacements]
    if p.match != "whole" and any(find == "" for find, _ in pairs):
        raise ActionError("'Find' can't be empty here")
    if p.match == "regex":
        for find, _ in _each(pairs, ctx):
            _check_regex(find)
        written = [(find, _replacement(find, new)) for find, new in _each(pairs, ctx)]
        if warning := next(filter(None, (_backslash_group(find, new) for find, new in _each(pairs, ctx))), None):
            ctx.warn(warning)  # once for the step
        pairs = written
    schema = dict(df.schema)  # made once: for a wide table that takes a while (a date-time column can get a finer unit)
    typed = {}  # Whole cell value: the values of the pairs in the type of a column, None when one doesn't fit
    read = {}  # the numbers of the pairs, read once for all types of columns (see _numbers)
    widened = {}  # Whole cell value: the wider type of a column of numbers for its new values (see _widened)
    # Whole cell value: columns of numbers, dates, date-times, true/false values or times made text, with the Finds that
    # are values of their type (see _number_finds, _value_finds)
    numbers = {}
    if p.match == "whole":
        kinds = {}  # read once for each type of column: 4,000 number columns took 22 s
        finds = {}  # the same for the Finds of each type of such a column made text
        clocks = {}  # of a type of date-time column with a time zone: the moments of its typed local times
        moments = {}  # the same for each column of such a type (see _local_lit)
        units = {}  # of a type of date-time column: another unit that its new values need, with the first of them
        changed = {}  # the columns that get it: name -> (their type, the unit, the first value that needs it)
        for name in columns:
            if (dtype := schema[name]) != pl.String:
                if dtype not in kinds:
                    try:
                        kinds[dtype] = _typed_pairs(_each(pairs, ctx), dtype, read)
                    except ranges.OutsideRange as e:  # a value beyond Tafl's ranges
                        raise ranges.OutsideRange(f"Column '{name}': {e}") from None
                    if kinds[dtype] is not None and isinstance(dtype, pl.Datetime) and dtype.time_zone:
                        clocks[dtype] = _check_clock(name, dtype.time_zone, pairs, kinds[dtype])
                    if kinds[dtype] is not None and isinstance(dtype, pl.Datetime):
                        units[dtype] = _new_unit(name, dtype, pairs, kinds[dtype])
                typed[name] = kinds[dtype]
                if dtype in clocks:
                    moments[name] = clocks[dtype]
                if units.get(dtype) is not None:  # as Fill empty values: the column holds all new values, with all digits
                    changed[name] = (dtype, *units[dtype])
                if typed[name] is not None and (dtype.is_integer() or isinstance(dtype, pl.Decimal)):
                    if wider := _widened(df[name], name, pairs, typed[name], read):  # as Fill empty values gives it
                        widened[name] = wider
                if typed[name] is None and (dtype.is_numeric() or dtype in _VALUE_TYPES):
                    if dtype not in finds:
                        try:
                            if dtype.is_numeric():
                                finds[dtype] = _number_finds(pairs, dtype, read)
                            else:
                                finds[dtype] = _value_finds(_each(pairs, ctx), dtype)
                        except ranges.OutsideRange as e:
                            raise ranges.OutsideRange(f"Column '{name}': {e}") from None
                        if finds[dtype] is not None and isinstance(dtype, pl.Datetime):
                            # checked as when the column keeps its type: their local times in its time zone; in a
                            # column without one, a Find with a time zone stops the step (see _new_unit)
                            local = [(None if value is _AS_TEXT else value, None) for value in finds[dtype]]
                            if dtype.time_zone:
                                clocks[dtype] = _check_clock(name, dtype.time_zone, [(find, "") for find, _ in pairs], local)
                            else:
                                _new_unit(name, dtype, [(find, "") for find, _ in pairs], local)
                    if dtype in clocks:
                        moments[name] = clocks[dtype]
                    if finds[dtype] is not None:
                        numbers[name] = finds[dtype]
        df = _new_units(df, schema, changed, typed, moments)
        taken = set(df.columns)
        for name, found in numbers.items():  # a copy of their values, which the Finds that are values of their type find
            numbers[name] = (_free_name(f"{name} (number)", taken), found)
            taken.add(numbers[name][0])
        if numbers:
            df = df.with_columns(col(name).alias(copy) for name, (copy, _) in numbers.items())
    df = _with_texts(df, [name for name in columns if typed.get(name) is None], schema, "Replace")
    if p.match == "whole":
        misfits = {}  # the first value that doesn't fit, for each type of column (see _made_text)
        for name in columns:
            if schema[name] != pl.String and typed[name] is None and (warning := _made_text(name, schema[name], _each(pairs, ctx), misfits, read)):
                ctx.warn(warning)
        df = _replace_whole_values(df, columns, schema, typed, pairs, p.case_sensitive, ctx, widened, moments, numbers)
        return df.drop(selector(copy for copy, _ in numbers.values())) if numbers else df
    for start in range(0, len(pairs), _ROWS_AT_ONCE):  # each group on the result of the rows before it
        ctx.check_cancelled()  # a Stop doesn't wait for the end: many rows can take a minute
        updates = []
        for name in columns:
            text = col(name)
            for find, new in pairs[start : start + _ROWS_AT_ONCE]:
                if p.match == "contains" and p.case_sensitive:
                    text = text.str.replace_all(find, new, literal=True)
                else:
                    pattern = find if p.match == "regex" else re.escape(find)
                    replacement = new if p.match == "regex" else new.replace("$", "$$")
                    flags = "" if p.case_sensitive else "(?i)"
                    text = text.str.replace_all(flags + pattern, replacement)
            updates.append(text.alias(name))
        df = _changed(df, updates)
    return df


# The rows of Replace that one expression of Polars holds: it nests a call for each row, and a few
# hundred of them overflow the stack of the calculation, which ends the program. Longer lists go in
# groups of rows. The time and memory of an expression grow faster than its rows: 300 columns
# with 100 rows took 3.6 s and 1.4 GB in one group, 0.8 s and less than 100 MB in groups of 10.
_ROWS_AT_ONCE = 10


def _each(pairs, ctx):
    """The rows of Replace, with a check for Stop before each: reading them before the first group,
    as values of a column's type (about 8 ms a row for numbers) or as regular expressions, can take
    half a minute for thousands of rows, and a Stop doesn't wait for it."""
    for pair in pairs:
        ctx.check_cancelled()
        yield pair


def _changed(df: pl.DataFrame, updates: list[pl.Expr]) -> pl.DataFrame:
    try:
        return df.with_columns(updates)
    except pl.exceptions.ComputeError as e:
        raise ActionError(f"Invalid regular expression: {_regex_problem(e)}") from None


def _check_regex(pattern: str) -> None:
    try:
        pl.select(pl.lit("").str.contains(pattern))
    except pl.exceptions.ComputeError as e:
        raise ActionError(f"Invalid regular expression '{pattern}': {_regex_problem(e)}") from None


def _regex_problem(error: Exception) -> str:
    """The reason in an error of the regex library, e.g. "unclosed group"."""
    found = re.search(r"^error: (.+)$", str(error), re.MULTILINE)
    return found.group(1).strip() if found else str(error).splitlines()[0]


# In "Replace with": $$, ${…}, $ and a number, $ and a name
_REFERENCE = re.compile(r"\$\$|\$\{([^}]*)\}|\$([0-9]+)|\$([A-Za-z_][0-9A-Za-z_]*)")


def _groups(pattern: str) -> list[pl.Field]:
    """The groups of the regular expression ``pattern``: named 1, 2, ... or by their own names."""
    return pl.select(pl.lit("").str.extract_groups(pattern).alias("groups")).schema["groups"].fields


def _replacement(pattern: str, text: str) -> str:
    """The "Replace with" of the regular expression ``pattern`` as the regex library reads it, in
    which only ${…} names a group and $$ is a $ sign. A group is $1, ${1}, $name or ${name}, and a
    number ends where the digits end: $1_$2 is group 1, _ and group 2 (the library would read $1_
    as a group named "1_", which no group can be). A backslash is a normal character, as in the
    library. A group that the expression doesn't have stops the step: the library would write
    nothing for it."""
    groups = _groups(pattern)
    names = {group.name for group in groups if not group.name.isdigit()}  # the others are named 1, 2, ...
    out, end = [], 0
    for found in _REFERENCE.finditer(text):
        out.append(text[end : found.start()].replace("$", "$$"))  # a $ that names no group is a $ sign
        end = found.end()
        braced, number, name = found.groups()
        if found.group() == "$$":  # a $ sign
            out.append("$$")
            continue
        if braced is not None:  # the library reads ${01} and ${+1} as group 1
            number, name = (braced, None) if re.fullmatch(r"\+?[0-9]+", braced) else (None, braced)
        problem = ""
        if number is not None and int(number) > len(groups):
            problem = f"no group {int(number)}"
        elif number is None and name not in names:
            problem = f"no group named '{name}'"
        if problem:
            hint = "" if braced is not None else ". For a $ sign, write $$"
            raise ActionError(f"Replace with '{text}': the regular expression '{pattern}' has {problem}{hint}")
        out.append(f"${{{int(number) if number is not None else name}}}")
    out.append(text[end:].replace("$", "$$"))
    return "".join(out)


def _backslash_group(pattern: str, text: str) -> str | None:
    """A warning when "Replace with" has \\N and the regular expression ``pattern`` has a group N:
    the backslash is a normal character, so \\1 is the text \\1, and group 1 is written $1. None
    otherwise, also for \\2026 without a group 2026 (a path)."""
    count = len(_groups(pattern))
    for found in re.finditer(r"\\([0-9]+)", text):
        if 1 <= int(found.group(1)) <= count:
            number = int(found.group(1))
            return f"Replace with '{text}': {found.group()} is the text {found.group()}; group {number} is written ${number}"
    return None


def _with_texts(df: pl.DataFrame, names: list[str], schema: pl.Schema, step: str) -> pl.DataFrame:
    """``df`` with those of the columns ``names`` that are not text as text, the same on every PC,
    as Pivot and Split column write values (see ``dtypes.text_expr``): 17 for 17.0,
    2025-12-31 08:30:00, 08:30:00.500, 1d 2h 3m. Binary values are their text, or hex digits
    (0xFF00) when some of them are no text, as Join texts writes them. Lists, records and a
    plugin's own values stop the ``step`` with a message. Made once, before the step changes the
    text: an expression would make the text of decimal numbers again for each use of it."""
    texts = []
    for name in dict.fromkeys(names):
        dtype = schema[name]
        if dtype == pl.String:
            continue
        if dtype.is_nested() or dtype == pl.Object:
            raise ActionError(f"“{name}” holds {dtypes.type_label(dtype)} values, which {step} can't change")
        if dtype == pl.Binary and dtypes.bytes_are_text(df[name].alias("value")):  # a fixed name: see tafl.api.names
            texts.append(col(name).cast(pl.String).alias(name))
        else:
            texts.append(dtypes.text_expr(col(name), dtype).alias(name))
    return df.with_columns(texts) if texts else df


# a column of whole numbers takes every number that a type holds (1,5 makes it decimal numbers, 1e400 stops the step): a
# text that makes it text is no number
_A_VALUE = {"integer": "a number", "number": "a number", "date": "a date", "date-time": "a date-time", "true/false": "true or false"}


def _made_text(name: str, dtype: pl.DataType, pairs, misfits: dict | None = None, read: dict | None = None) -> str | None:
    """The warning when Replace of whole values makes the column ``name`` (of type ``dtype``)
    text: a Find or Replace with isn't a value of its type, or the type is one that the step
    doesn't keep. None for categories: their type is called text already. ``misfits``: the first
    value that doesn't fit, kept for each type of column (thousands of columns can have one);
    ``read``: see ``_numbers``."""
    label = dtypes.type_label(dtype)
    if label == "text":
        return None
    if label not in _A_VALUE:  # a time, a time span, binary values, an empty column, ...
        return f"'{name}' was converted to text: Replace keeps the type only of numbers, dates, date-times and true/false values"
    misfits = {} if misfits is None else misfits
    if dtype not in misfits:
        misfits[dtype] = _misfit([text for pair in pairs for text in pair if text.strip()], dtype, read)
    text = misfits[dtype]
    if text is None:
        return f"'{name}' was converted to text"
    return f"'{name}' was converted to text because '{text}' isn't {_A_VALUE[label]}"


def _misfit(texts: list[str], dtype: pl.DataType, read: dict | None = None) -> str | None:
    """The first of the ``texts`` (not empty) that isn't a value of the type ``dtype``; numbers are
    read all at once (``read``: see ``_numbers``)."""
    if dtype.is_numeric():
        numbers = _numbers(texts, dtype, read)
        return next((text for text in texts if numbers[text] is None), None)
    readings = _readings([(text, "") for text in texts], dtype)
    return next((text for text in texts if _typed_pairs([(text, "")], dtype, readings=readings) is None), None)


def _replace_whole_values(
    df: pl.DataFrame,
    columns: list[str],
    schema: pl.Schema,
    typed: dict,
    pairs,
    case_sensitive: bool,
    ctx,
    widened: dict,
    moments: dict | None = None,
    numbers: dict | None = None,
) -> pl.DataFrame:
    """Whole cell values: a cell gets the value of the first row whose Find it is. In groups of
    rows (see ``_ROWS_AT_ONCE``), from the last group to the first: each group compares the column
    as it was, and a cell that none of its rows finds gets the result of the groups after it,
    which a column of its own holds in between. ``widened``: the wider types of columns of whole
    numbers or exact decimals for their new values (see ``_widened``); ``moments``: the moments of the typed local
    times of columns with a time zone (see ``_local_lit``); ``numbers``: the columns of numbers made
    text whose Finds that are numbers find the cells by their numbers, each with the name of a
    copy of its numbers and those Finds (see ``_number_finds``)."""
    moments = {} if moments is None else moments
    numbers = {} if numbers is None else numbers

    def group(name: str, start: int, otherwise: pl.Expr) -> pl.Expr:
        rows = range(start, min(start + _ROWS_AT_ONCE, len(pairs)))
        return _replace_whole(
            name,
            schema[name],
            typed.get(name),
            pairs,
            case_sensitive,
            rows,
            otherwise,
            widened.get(name),
            moments.get(name),
            numbers.get(name),
        )

    starts = list(range(0, len(pairs), _ROWS_AT_ONCE)) or [0]
    names = list(dict.fromkeys(columns))
    held, taken = {}, set(df.columns)
    for name in names:
        held[name] = _free_name(f"{name} (replaced)", taken)
        taken.add(held[name])
    otherwise = {name: col(name).cast(widened[name]) if name in widened else col(name) for name in names}
    for start in reversed(starts[1:]):
        ctx.check_cancelled()  # a Stop doesn't wait for the end of all groups
        df = _changed(df, [group(name, start, otherwise[name]).alias(held[name]) for name in names])
        otherwise = {name: col(held[name]) for name in names}
    ctx.check_cancelled()
    df = _changed(df, [group(name, 0, otherwise[name]).alias(name) for name in columns])
    return df.drop(selector(held.values())) if len(starts) > 1 else df


class _Moment(NamedTuple):
    """A date-time parameter alone (such as {Now}) in Find or Replace with, in a column with a time
    zone: the moment that it holds, in microseconds since 1970-01-01 00:00 in UTC, as Filter rows
    and Fill empty values read it (a time of this PC's clock, see ``expressions.moment``)."""

    micros: int


class _Typed(NamedTuple):
    """A typed date-time in Find or Replace with that Python's date-time doesn't hold whole:
    ``local`` to the microsecond, ``nanos`` its digits below that (0 to 999), ``finer`` whether it
    has digits below a nanosecond, and ``offset`` the minutes of a time zone typed with it
    (2025-12-31T08:30:00Z, +02:00; ``zone`` as typed), or None. Others are Python's date-times."""

    local: dt.datetime
    nanos: int = 0
    finer: bool = False
    offset: int | None = None
    zone: str = ""


# A typed date-time with a time zone at its end: Z, or an offset such as +02:00, -0530 or +01 (as in Filter rows)
_OFFSET = re.compile(r"(.*[0-9]:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?)\s*([zZ]|([+-])([01][0-9]|2[0-3])(?::?([0-5][0-9]))?)")
_FRACTION = re.compile(r":[0-9]{2}\.([0-9]+)$")
# A typed date-time with a T and without seconds (2025-12-31T08:30, also before Z or an offset), as in Filter rows
_T_MINUTES = re.compile(r"^([0-9]{4}-[0-9]{1,2}-[0-9]{1,2})T([0-9]{1,2}:[0-9]{2})(?=\s*(?:[zZ]|[+-][0-9]|$))")


def _spaced(text: str) -> str:
    """A typed date-time as the patterns of typed values read it: 2025-12-31T08:30 is
    2025-12-31 08:30 (with seconds they read the T)."""
    return _T_MINUTES.sub(r"\1 \2", text)


def _date_time(text: str, stamps: dict | None = None):
    """A typed date-time, with all its digits and a time zone typed with it (see ``_Typed``), or
    None when it is none. ``stamps``: the local times of the step's texts (see ``_readings``)."""
    zoned = _OFFSET.fullmatch(text)
    local_text = text if zoned is None else zoned[1].strip()
    local = _stamp(_spaced(local_text), stamps)
    if local is None or local is _OUTSIDE:
        return local
    fraction = _FRACTION.search(local_text)
    below = fraction[1][6:] if fraction else ""  # the digits below a microsecond
    nanos, finer = int(below[:3].ljust(3, "0") or 0), below[3:].strip("0") != ""
    if zoned is None:
        return _Typed(local, nanos, finer) if nanos or finer else local
    minutes = 0 if zoned[3] is None else (int(zoned[4]) * 60 + int(zoned[5] or 0)) * (-1 if zoned[3] == "-" else 1)
    return _Typed(local, nanos, finer, minutes, zoned[2])


def _time_of_day(text: str, stamps: dict | None = None) -> bool:
    """Whether a typed date has a time of day other than midnight (2025-01-01 08:30), also only
    below a microsecond: it is no date (as in Filter rows). ``stamps``: see ``_date_time``."""
    stamp = _stamp(text, stamps)
    fraction = _FRACTION.search(text)
    if stamp is None or stamp is _OUTSIDE:  # not one, or beyond the years 1 to 9999: the date tells
        return False
    return stamp.time() != dt.time() or (fraction is not None and fraction[1].strip("0") != "")


def _stamp(text: str, stamps: dict | None) -> dt.datetime | None:
    """A typed local time as ``dtypes.parse_datetimes`` reads it: from ``stamps`` when the step read
    it with its other texts."""
    if stamps is not None and text in stamps:
        return stamps[text]
    return _held(dtypes.parse_datetimes(pl.Series([text])))[0]


def _readings(pairs, dtype: pl.DataType) -> tuple[dict, dict, dict]:
    """What ``_typed_pairs`` reads of the texts of ``pairs`` for a column of dates, date-times or
    true/false values (``dtype``), each kind in one query for all of them (4,000 rows of dates took
    15 s one at a time): the dates (``dtypes.parse_dates``), the local times (``parse_datetimes``, of
    date-times and of a time of day typed with a date) and the true/false values, by the text that
    is read."""
    texts = [text.strip() for pair in pairs for text in pair if text.strip()]
    days, stamps, booleans = {}, {}, {}
    if dtype == pl.Date:
        read = list(dict.fromkeys(_spaced(text) for text in texts))
        days = dict(zip(read, _held(dtypes.parse_dates(pl.Series(read, dtype=pl.String))), strict=True))
        read = [day for day in read if ":" in day]
    elif dtype == pl.Datetime:
        read = list(dict.fromkeys(_spaced(found[1].strip() if (found := _OFFSET.fullmatch(text)) else text) for text in texts))
    else:
        read = list(dict.fromkeys(texts))
        booleans = dict(zip(read, dtypes.parse_booleans(pl.Series(read, dtype=pl.String)).to_list(), strict=True))
        read = []
    stamps = dict(zip(read, _held(dtypes.parse_datetimes(pl.Series(read, dtype=pl.String))), strict=True))
    return days, stamps, booleans


def _held(values: pl.Series) -> list:
    """Typed dates or local times (as read from text) as Python's dates and date-times, and
    ``_OUTSIDE`` for one beyond the years 1 to 9999, which Python has none of."""
    outside = ranges.dates_outside(values)
    if not outside.any():
        return values.to_list()
    held = pl.select(pl.when(pl.lit(outside)).then(None).otherwise(pl.lit(values))).to_series().to_list()
    return [_OUTSIDE if out else value for out, value in zip(outside, held, strict=True)]


_OUTSIDE = object()  # a typed date or date-time beyond the years 1 to 9999 (see _held): it stops the step


def _between(value, dtype: pl.Datetime) -> bool:
    """Whether no value of a date-time column can equal a typed date-time: it has digits below the
    column's unit, so it is between two of its values (08:30:00.0005 for milliseconds), or digits
    below a microsecond whose moment nanoseconds don't reach."""
    if isinstance(value, _Moment):
        return dtype.time_unit == "ms" and value.micros % 1000 != 0
    if isinstance(value, _Typed):
        if value.finer or (dtype.time_unit != "ns" and value.nanos != 0):
            return True
        if value.nanos:
            return _beyond_nanoseconds(value, dtype.time_zone)
        return dtype.time_unit == "ms" and value.local.microsecond % 1000 != 0
    return dtype.time_unit == "ms" and value.microsecond % 1000 != 0


def _new_unit(name: str, dtype: pl.Datetime, pairs, typed) -> tuple[str, str] | None:
    """Whole cell values in the date-time column ``name`` (one of the columns of type ``dtype``):
    the unit that the Replace with values need when it isn't the column's, as Fill empty values
    makes it, with the text of the first that decides it; None when the column's unit holds them
    all. A finer one for digits below the column's unit (08:30:00.0005 needs microseconds in a
    column of milliseconds); microseconds instead of nanoseconds for a value that nanoseconds don't
    reach (they reach only from 1677 to 2262, by the range rule of Tafl). A Find with such digits
    finds no cell instead: it is between two of the column's values, as in Filter rows.

    These stop the step: a typed date-time with a time zone in a column without one (it is a
    moment, which such a column has none of), a new value with digits below a nanosecond, one with
    digits below a microsecond whose moment nanoseconds don't reach, and a value beyond nanoseconds
    beside one that needs them."""
    unit, first, far, fine = dtype.time_unit, None, None, None  # far: beyond nanoseconds; fine: needs them
    for index, value in enumerate(value for pair in typed for value in pair):
        label, text = ("Find", "Replace with")[index % 2], pairs[index // 2][index % 2].strip()
        if isinstance(value, _Typed) and value.offset is not None and dtype.time_zone is None:
            raise ActionError(
                f"{label}: '{text}' has a time zone ({value.zone}), but column '{name}' has none: use the date and "
                "time without it, as the grid shows them"
            )
        if not index % 2 or value is None:
            continue
        if isinstance(value, _Typed) and value.finer:
            raise ActionError(f"Replace with: '{text}' doesn't fit column '{name}': date-times hold no digits below a nanosecond")
        needed, beyond = _unit_of(value), _beyond_nanoseconds(value, dtype.time_zone)
        if needed == "ns" and beyond:
            raise ActionError(
                f"Replace with: '{text}' doesn't fit column '{name}': its digits below a microsecond need nanoseconds, "
                "which reach only from 1677 to 2262"
            )
        far = text if beyond and far is None else far
        fine = text if needed == "ns" and fine is None else fine
        if _UNITS.index(needed) > _UNITS.index(unit):
            unit, first = needed, text
    if unit == "ns" and far is not None:  # nanoseconds don't reach it: microseconds, as Fill empty values makes them
        if fine is not None:
            raise ActionError(
                f"Replace with: '{far}' doesn't fit column '{name}': nanoseconds reach only from 1677 to 2262, and "
                f"'{fine}' needs them"
            )
        unit, first = "us", far
    return None if unit == dtype.time_unit else (unit, first)


_UNITS = ("ms", "us", "ns")  # the units of date-times, the coarsest first
_UNIT_NAMES = {"us": "microseconds", "ns": "nanoseconds"}
_SHOWN = (-62_135_596_800, 253_402_300_800)  # seconds since 1970 (UTC) of the years 1 to 9999, which Tafl writes


def _unit_of(value) -> str:
    """The coarsest unit of date-times that holds a typed date-time (see ``_Typed``)."""
    if isinstance(value, _Moment):
        return "ms" if value.micros % 1000 == 0 else "us"
    if isinstance(value, _Typed) and value.nanos:
        return "ns"
    stamp = value.local if isinstance(value, _Typed) else value
    return "ms" if stamp.microsecond % 1000 == 0 else "us"


_EPOCH = dt.datetime(1970, 1, 1)
_MICROSECOND = dt.timedelta(microseconds=1)
_NANOSECONDS = (-(2**63), 2**63 - 1)  # the moments that nanoseconds hold, since 1970 (UTC): 1677 to 2262
_DAY = 86_400_000_000  # microseconds: more than a time zone's offset from UTC


def _beyond_nanoseconds(value, zone: str | None) -> bool:
    """Whether nanoseconds (1677 to 2262) can't hold the moment of a typed date-time (a date-time,
    a ``_Moment`` or a ``_Typed``): its local time in ``zone``, or its own moment. Worked out from
    its numbers; only a local time within a day of either end needs the zone's offset."""
    if isinstance(value, _Moment):
        micros, nanos = value.micros, 0
    else:
        local = value.local if isinstance(value, _Typed) else value
        micros, nanos = (local - _EPOCH) // _MICROSECOND, value.nanos if isinstance(value, _Typed) else 0
        if isinstance(value, _Typed) and value.offset is not None:
            micros -= value.offset * 60_000_000
        elif zone is not None and any(abs(micros - end // 1000) <= _DAY for end in _NANOSECONDS):
            micros = pl.select(pl.lit(local, dtype=pl.Datetime("us", zone)).dt.epoch("us")).item()
    return not _NANOSECONDS[0] <= micros * 1000 + nanos <= _NANOSECONDS[1]


def _new_units(
    df: pl.DataFrame, schema: dict, changed: dict[str, tuple[pl.Datetime, str, str]], typed: dict, moments: dict
) -> pl.DataFrame:
    """``df`` with the date-time columns of ``changed`` (name -> (its type, the unit that its new
    values need, the first of them, see ``_new_unit``)) in that unit, as Fill empty values makes it:
    the other values stay as they are; ``schema`` gets their new types. Only a column where a row
    replaces a cell with such a value gets it (``typed``: the rows in each column's type; ``moments``:
    see ``_local_lit``), as Fill changes only a column with an empty cell. When a value of one of
    them can't be in that unit, the step stops: no value changes without a word. A finer unit can be
    too short for it (nanoseconds reach only from 1677 to 2262); microseconds instead of nanoseconds
    would cut its digits below a microsecond. All columns at once: one at a time took 4 seconds for
    4,000."""
    if not changed:
        return df
    targets = {name: pl.Datetime(unit, dtype.time_zone) for name, (dtype, unit, _text) in changed.items()}
    checks = [
        (col(name).dt.nanosecond() % 1000 != 0).any()  # microseconds instead of nanoseconds: digits below them
        if unit == "us" and dtype.time_unit == "ns"
        else (col(name).is_not_null() & col(name).cast(targets[name], strict=False).is_null()).any()  # a finer unit: too short
        for name, (dtype, unit, _text) in changed.items()
    ]
    groups: dict[pl.DataType, list[str]] = {}  # the columns of each type: they have the same rows (typed, moments)
    for name, (dtype, _unit, _text) in changed.items():
        groups.setdefault(dtype, []).append(name)
    gets = [
        expr
        for dtype, names in groups.items()
        if (expr := _gets_other_unit(names, dtype, typed[names[0]], _other_unit(dtype, typed[names[0]]), moments.get(names[0])))
        is not None
    ]
    lost = df.select(check.alias(f"c{k}") for k, check in enumerate(checks)).row(0)  # one query for all columns
    replaced = df.select(gets).row(0, named=True) if gets else {}  # and one for all, named after the columns
    for (name, (dtype, unit, text)), out in zip(changed.items(), lost, strict=True):
        if not replaced.get(name):  # no cell gets such a value: the column stays as it is
            del targets[name]
        elif out and dtype.time_unit == "ns":
            raise ActionError(_cut_unit(df.get_column(name), name, text))
        elif out:
            raise ActionError(_beyond_unit(df.get_column(name), name, dtype, unit, text, targets[name]))
    schema.update(targets)
    return df.with_columns(col(name).cast(target) for name, target in targets.items())


def _cut_unit(values: pl.Series, name: str, text: str) -> str:
    """The message of Replace when a column of nanoseconds (``values``) would become microseconds
    for the new value ``text``, which nanoseconds don't reach, and one of its values would lose its
    digits below a microsecond (as Fill empty values says it)."""
    values = values.alias("value")  # a fixed name: Polars' Series methods would read ^a.*$ as a pattern
    cut = values.filter(values.dt.nanosecond() % 1000 != 0).head(1)
    shown = [pl.select(dtypes.text_expr(pl.lit(s), s.dtype)).item() for s in (cut, cut.cast(pl.Datetime("us", cut.dtype.time_zone)))]
    return (
        f"Replace with: '{text}' doesn't fit column '{name}': nanoseconds reach only from 1677 to 2262, so with it the "
        f"column holds microseconds, but it has values with nanoseconds (e.g. {shown[0]} would become {shown[1]})"
    )


def _beyond_unit(values: pl.Series, name: str, dtype: pl.Datetime, unit: str, text: str, target: pl.Datetime) -> str:
    """The message of Replace when the date-time column ``name`` (``values``) can't take the finer
    ``unit`` that the new value ``text`` needs: one of its values is beyond it."""
    values = values.alias("value")  # a fixed name: Polars' Series methods would read ^a.*$ as a pattern
    beyond = values.filter(values.is_not_null() & values.cast(target, strict=False).is_null())
    per_second = 10 ** (3 * _UNITS.index(dtype.time_unit) + 3)  # Polars can't write the text of a year far beyond 9999: it panics
    shown = beyond.filter(beyond.to_physical().is_between(_SHOWN[0] * per_second, _SHOWN[1] * per_second))
    example = f" (e.g. {pl.select(dtypes.text_expr(pl.lit(shown.head(1)), dtype)).item()})" if shown.len() else ""
    reach = ", which reach only from 1677 to 2262" if unit == "ns" else ""
    return (
        f"Replace with: '{text}' doesn't fit column '{name}': with it the column holds {_UNIT_NAMES[unit]}{reach}, "
        f"but it has values beyond them{example}"
    )


def _local(value):
    """A typed date-time as the local time that ``_check_clock`` reads: None for a moment (a
    date-time parameter, or one with a time zone) and for an empty value."""
    if isinstance(value, _Moment) or (isinstance(value, _Typed) and value.offset is not None):
        return None
    return value.local if isinstance(value, _Typed) else value


def _exact(value: _Typed, dtype: pl.Datetime, moments: dict | None = None) -> pl.Expr:
    """A typed date-time with digits below a microsecond or a time zone (``_Typed``) in the type of
    its column, exactly: a moment for a time zone typed with it, else the local time of the column's
    zone, as the grid shows it. ``moments``: see ``_local_lit``. Digits below a microsecond (only in
    a column of nanoseconds) make it from its number: in the first microsecond of nanoseconds
    (1677-09-21 00:12:43.145224192 to .145224999 in UTC) its microseconds alone are before them, and
    Polars stopped the step when it put them into nanoseconds."""
    nanos = _micros(value, dtype.time_zone, moments) * 1000 + value.nanos if value.nanos else None
    if nanos is not None and _NANOSECONDS[0] <= nanos <= _NANOSECONDS[1]:  # beyond them: see _between, _new_unit
        return pl.lit(nanos, dtype=pl.Datetime("ns", dtype.time_zone))
    if value.offset is not None:  # its own moment (only in a column with a time zone, see _new_unit)
        utc = _local_lit(value.local, pl.Datetime("us")).dt.replace_time_zone("UTC").dt.offset_by(f"{-value.offset}m")
        stamp = utc.dt.convert_time_zone(dtype.time_zone)
    else:
        stamp = _local_lit(value.local, pl.Datetime("us", dtype.time_zone), moments)
    if value.nanos:  # only in a column of nanoseconds (see _between)
        return stamp.cast(pl.Datetime("ns", dtype.time_zone)) + pl.duration(nanoseconds=value.nanos)
    return stamp.cast(dtype)


def _micros(value: _Typed, zone: str | None, moments: dict | None = None) -> int:
    """The moment of a typed date-time (``_Typed``) in microseconds since 1970 in UTC: its own, with
    the time zone typed with it; else its local time in ``zone`` (from ``moments``, see
    ``_local_lit``), or itself in a column without a time zone."""
    micros = (value.local - _EPOCH) // _MICROSECOND
    if value.offset is not None:
        return micros - value.offset * 60_000_000
    if zone is None:
        return micros
    moment = (moments or {}).get(value.local)
    return moment if moment is not None else pl.select(pl.lit(value.local, dtype=pl.Datetime("us", zone)).dt.epoch("us")).item()


def _local_lit(local: dt.datetime, dtype: pl.Datetime, moments: dict | None = None) -> pl.Expr:
    """``pl.lit(local, dtype=dtype)``: a typed local date-time in the type ``dtype`` (microseconds
    or milliseconds), made from its number. Polars made a series and, in a time zone, a query for
    each: a tenth of a millisecond, half a millisecond in a time zone, and Replace makes one for
    each Find and Replace with (4,000 rows took 2 s). In a time zone, the moment comes from
    ``moments`` (the local times of the step in that zone, see ``_check_clock``: one query for all
    rows). Polars' own way when there is none, and for nanoseconds (they go through microseconds)."""
    if not isinstance(local, dt.datetime) or local.tzinfo is not None or dtype.time_unit == "ns":
        return pl.lit(local, dtype=dtype)
    micros = (local - _EPOCH) // _MICROSECOND if dtype.time_zone is None else (moments or {}).get(local)
    if micros is None:
        return pl.lit(local, dtype=dtype)
    if dtype.time_unit == "ms":  # rounded down, as Polars does (the offsets of time zones are whole seconds)
        return pl.lit(micros // 1000, dtype=dtype)
    return pl.lit(micros, dtype=dtype)


def _check_clock(name: str, zone: str, pairs, typed) -> dict[dt.datetime, int]:
    """Whole cell values in the column ``name`` with the time zone ``zone``: a date-time typed in
    Find or Replace with (``typed``, the ``pairs`` in the column's type) is the local time of that
    zone, as the grid shows its values. A time that a clock change skips or repeats there is not one
    moment: it stops the step, as in Filter rows. A date-time parameter, or one typed with a time
    zone, is one moment: it isn't checked. All rows at once: a step can have thousands of them.
    The moments of the local times (microseconds since 1970 in UTC), for ``_local_lit``."""
    typed_texts = [_local(value) for pair in typed for value in pair]
    values = pl.Series(typed_texts, dtype=pl.Datetime("us"))
    moments = values.dt.replace_time_zone(zone, ambiguous="null", non_existent="null")
    unclear = (moments.is_null() & values.is_not_null()).arg_true()
    if unclear.is_empty():
        physical = moments.to_physical().to_list()
        for index, moment in enumerate(physical):  # in UTC too: Python holds no moment beyond the years 1 to 9999
            text = pairs[index // 2][index % 2]
            if moment is None:
                continue
            problem = ranges.typed_moment_problem(text, zone, moment, name) or ranges.typed_period_problem(
                text, zone, moment, name, compared=index % 2 == 0  # Find only compares
            )
            if problem is not None:
                raise ranges.OutsideRange(f"{('Find', 'Replace with')[index % 2]}: {problem}")
        return {local: moment for local, moment in zip(typed_texts, physical, strict=True) if local is not None}
    index = unclear[0]
    label, text = ("Find", "Replace with")[index % 2], pairs[index // 2][index % 2].strip()
    where = f"in the time zone of column '{name}' ({zone})"
    if values[index : index + 1].dt.replace_time_zone(zone, ambiguous="earliest", non_existent="null").null_count():
        raise ActionError(f"{label}: '{text}' doesn't happen {where}: a clock change skips it")
    raise ActionError(f"{label}: '{text}' happens twice {where}: a clock change repeats it")


def _free_name(name: str, taken: set[str]) -> str:
    """``name``, or with a number after it when the table has a column of that name."""
    candidate, number = name, 1
    while candidate in taken:
        number += 1
        candidate = f"{name} {number}"
    return candidate


def _replace_whole(
    name: str,
    dtype: pl.DataType,
    typed,
    pairs,
    case_sensitive: bool,
    rows: range,
    otherwise: pl.Expr,
    wider=None,
    moments: dict | None = None,
    numbers: tuple[str, list] | None = None,
) -> pl.Expr:
    """The ``rows`` of ``pairs`` for the column ``name``; a cell that none of them finds gets
    ``otherwise``. ``typed``: the values of the ``pairs`` in the column's type ``dtype``, or None
    when the column is text (it was made text, if need be). ``wider``: the type of the new values of
    a column of whole numbers or exact decimals that gets a wider one (see ``_widened``); the cells are compared in
    their own type. ``moments``: the moments of the typed local times in the column's time zone
    (see ``_local_lit``). ``numbers``: for a column of numbers, dates, date-times, true/false values or
    times made text, the name of a copy of its values and the Finds that are values of its type (see
    ``_number_finds``, ``_value_finds``): those find the cells there. In a column that was not text, a
    Find of spaces only is the empty one, as when the column keeps its type; not in one of binary
    values, which are their text (as in Filter rows) and never keep their type."""
    column = col(name)
    number_type = dtype
    if typed is None:
        dtype = pl.String
    branches = None
    for index in rows:
        find, new = pairs[index]
        if dtype == pl.String:
            if numbers is not None and numbers[1][index] is not _AS_TEXT:  # by its value, as in the column's own type
                condition = _found(col(numbers[0]), number_type, numbers[1][index], moments).fill_null(False)
            elif find == "" or (find.strip() == "" and dtypes.type_label(number_type) not in ("text", "binary")):
                condition = column.is_null() | (column.str.strip_chars() == "")
            elif case_sensitive:
                condition = column == find
            else:
                condition = column.str.to_lowercase() == find.lower()
            value = pl.lit(new if new != "" else None, dtype=pl.String)
        else:
            find_value, new_value = typed[index]
            out = dtype if wider is None else wider
            if isinstance(new_value, _Beyond):  # a new value that the column's type can't hold: in the wider type
                new_value = new_value.filled
            condition = _found(column, dtype, find_value, moments)
            if isinstance(new_value, _Moment):
                value = pl.lit(new_value.micros, dtype=pl.Datetime("us", dtype.time_zone)).cast(dtype)
            elif isinstance(new_value, _Typed):
                value = _exact(new_value, dtype, moments)
            elif isinstance(dtype, pl.Datetime) and dtype.time_unit == "ns":  # in microseconds first: Polars makes a
                # nanosecond one through UTC, which fails near 2262 in Berlin
                value = _local_lit(new_value, pl.Datetime("us", dtype.time_zone), moments).cast(dtype)
            elif out.is_integer() and new_value is not None and not _within(new_value, out):  # its Find is in no cell
                condition, value = pl.lit(False), pl.lit(None, dtype=out)  # (see _widened)
            elif isinstance(out, pl.Decimal) and new_value is not None:  # with the decimal places of the (wider) type
                exact = _at_scale(new_value, out) if isinstance(new_value, Decimal) else None
                if exact is None:  # its Find is in no cell (see _widened)
                    condition, value = pl.lit(False), pl.lit(None, dtype=out)
                else:
                    value = pl.lit(exact, dtype=out)
            elif isinstance(new_value, dt.datetime) and isinstance(out, pl.Datetime):
                value = _local_lit(new_value, out, moments)
            else:
                value = pl.lit(new_value, dtype=out)
        branches = pl.when(condition).then(value) if branches is None else branches.when(condition).then(value)
    return branches.otherwise(otherwise)


_NOWHERE = pl.lit(False)  # a Find that finds no cell
_AS_TEXT = object()  # see _number_finds


def _number_finds(pairs, dtype: pl.DataType, read: dict) -> list | None:
    """For a column of numbers of the type ``dtype`` that Replace makes text (a value of ``pairs``
    is no number of it): each row's Find as a number of that type, as ``_typed_pairs`` reads it, so
    that it finds the cells by their numbers, as when the column keeps its type: 1 finds 1.00 in a
    column of exact decimals of 2 decimal places, 1,5 finds 1.5 in one of decimal numbers (their
    texts differ). ``_AS_TEXT`` for an empty Find and for one that is no number: those are compared
    with the texts of the cells, as before. A number beyond Tafl's ranges stops the step, as when
    the column keeps its type. None when no Find is a number. ``read``: see ``_numbers``."""
    texts = [find for find, _ in pairs]
    numbers = _numbers(texts, dtype, read)
    found = []
    for text in texts:
        value = numbers.get(text)
        if value is None:
            found.append(_AS_TEXT)
            continue
        _number_in_range(text, value, dtype, read[text][2])
        found.append(value)
    return found if any(value is not _AS_TEXT for value in found) else None


_VALUE_TYPES = (pl.Date, pl.Datetime, pl.Boolean, pl.Time)  # their Finds find the cells by value also when they become text


def _value_finds(pairs, dtype: pl.DataType) -> list | None:
    """``_number_finds`` for a column of dates, date-times, true/false values or times that Replace
    makes text (always a column of times): each row's Find as a value of that type, as
    ``_typed_pairs`` reads it, a time as Filter rows reads it (a literal from its nanoseconds), so that
    1.1.2026 finds 2026-01-01, TRUE finds true and 8:30 finds 08:30:00; ``_AS_TEXT`` for an empty Find
    and for one that is no value of the type. A date beyond the years 1 to 9999 stops the step, as when
    the column keeps its type. None when no Find is a value of the type."""
    finds = [(find, "") for find, _ in pairs]
    if dtype == pl.Time:
        texts = [find.strip() for find, _ in finds]
        nanos = dtypes.parse_times(pl.Series(texts, dtype=pl.String)).to_physical().to_list()
        found = [
            _AS_TEXT if text == "" or value is None else pl.lit(value, dtype=pl.Int64).cast(pl.Time)
            for text, value in zip(texts, nanos, strict=True)
        ]
    else:
        readings = _readings(finds, dtype)
        found = []
        for pair in finds:
            value = None if pair[0].strip() == "" else _typed_value(pair[0], 0, dtype, {}, {}, readings)
            found.append(_AS_TEXT if value is None else value)
    return found if any(value is not _AS_TEXT for value in found) else None


def _found(column: pl.Expr, dtype: pl.DataType, find_value, moments: dict | None = None) -> pl.Expr:
    """The cells of ``column`` (of the type ``dtype``, not text) that the Find value ``find_value``
    (in that type, see ``_typed_pairs``) finds; ``_NOWHERE`` for none. ``moments``: see ``_local_lit``."""
    if find_value is None:
        return column.is_null()
    if isinstance(dtype, pl.Datetime) and _between(find_value, dtype):  # no value of the column equals it
        return _NOWHERE
    if isinstance(find_value, _Beyond):  # a number that the column's type can't hold (300 for 0 to 255, 1,5): in no cell
        return _NOWHERE
    if dtype.is_integer():  # with all its digits, also beyond 2^63
        return column == pl.lit(find_value, dtype=dtype)
    if isinstance(find_value, _Moment):  # a date-time parameter: the moment it holds, in the column's unit (as below)
        return column == pl.lit(find_value.micros, dtype=pl.Datetime("us", dtype.time_zone)).cast(dtype, strict=False)
    if isinstance(find_value, _Typed):  # digits below a microsecond, or a time zone typed with it
        return column == _exact(find_value, dtype, moments)
    if isinstance(dtype, pl.Datetime):  # the local time of the zone, as the grid shows it
        literal = _local_lit(find_value, pl.Datetime("us", dtype.time_zone), moments)
        # in nanoseconds: Polars compares them with microseconds in microseconds (08:30 would find
        # 08:30:00.000000001); beyond them (before 1677 or after 2262) it is empty, and finds no cell
        return column == (literal.cast(dtype, strict=False) if dtype.time_unit == "ns" else literal)
    return column == find_value


def _other_unit(dtype: pl.Datetime, typed) -> list[bool]:
    """For each row (``typed``: in the type ``dtype``), whether its Replace with value needs another
    unit than the column's: finer digits, or a moment beyond nanoseconds."""
    return [
        new_value is not None
        and (
            _UNITS.index(_unit_of(new_value)) > _UNITS.index(dtype.time_unit)
            or (dtype.time_unit == "ns" and _beyond_nanoseconds(new_value, dtype.time_zone))
        )
        for _find_value, new_value in typed
    ]


def _gets_other_unit(names: list[str], dtype: pl.Datetime, typed, needs: list[bool], moments: dict | None = None) -> pl.Expr | None:
    """Whether a cell of each date-time column of ``names`` (all of type ``dtype``) gets a new value
    that its unit can't hold (``needs``, see ``_other_unit``): the first row whose Find finds the
    cell has such a Replace with value. A column where no row replaces a cell with one keeps its
    unit, as Fill empty values keeps that of a column without an empty cell. One expression for all
    of them, a value named after each (one for each column took 4,000 columns 0.2 s); None when no
    Find can find a cell. ``moments``: see ``_local_lit``."""
    column, earlier, gets = selector(names).as_expr(), None, None
    last = max(index for index, need in enumerate(needs) if need)  # rows after it don't matter
    for (find_value, _new_value), need in zip(typed[: last + 1], needs, strict=False):
        found = _found(column, dtype, find_value, moments)
        if found is _NOWHERE:
            continue
        found = found.fill_null(False)  # an empty cell equals no value
        if need:
            part = found if earlier is None else found & ~earlier
            gets = part if gets is None else gets | part
        earlier = found if earlier is None else earlier | found
    return None if gets is None else gets.any()


def _typed_pairs(pairs, dtype: pl.DataType, read: dict | None = None, readings: tuple | None = None):
    """Find/replace values converted to the column type, or None if one doesn't fit. In a column
    with a time zone, a date-time parameter alone is the moment that it holds (a ``_Moment``); in a
    column of whole numbers or exact decimals, a number that its type can't hold is a ``_Beyond``. ``read``:
    see ``_numbers``; ``readings``: see ``_readings``, when the step read the texts already. A
    value beyond Tafl's ranges stops the step (``tafl.api.ranges``): a number beyond decimal
    numbers, one whose digits a column of decimal numbers doesn't keep, a date beyond the years
    1 to 9999."""
    if not (dtype.is_numeric() or dtype in (pl.Date, pl.Datetime, pl.Boolean)):
        return None
    pairs = list(pairs)
    read = {} if read is None else read  # also for _number_in_range: the number of each text as it was read
    numbers = _numbers([text for pair in pairs for text in pair], dtype, read) if dtype.is_numeric() else {}
    days, stamps, booleans = ({}, {}, {}) if dtype.is_numeric() else readings or _readings(pairs, dtype)  # all at once too
    result = []
    for find, new in pairs:
        converted = []
        for position, text in enumerate((find, new)):
            if text.strip() == "":
                converted.append(None)
                continue
            value = _typed_value(text, position, dtype, numbers, read, (days, stamps, booleans))
            if value is None:
                return None
            converted.append(value)
        result.append(tuple(converted))
    return result


def _typed_value(text: str, position: int, dtype: pl.DataType, numbers: dict, read: dict, readings: tuple):
    """The value of one text of ``_typed_pairs`` in the type ``dtype`` (``position``: 0 for a Find, 1
    for a Replace with), or None when it is none; ``numbers``, ``read`` and ``readings``: what
    ``_typed_pairs`` read of all texts. ``_value_finds`` reads each Find alone with it."""
    days, stamps, booleans = readings
    if dtype.is_numeric():  # read above, all at once
        value = numbers[text]
        _number_in_range(text, value, dtype, read[text][2])
        if position and dtype.is_integer() and isinstance(value, _Beyond) and isinstance(value.filled, float):
            # a Replace with that makes whole numbers decimal numbers, as Fill empty values: 1e400 is none
            if (problem := ranges.typed_float_problem(text.strip(), value.filled, None, plain=read[text][2])) is not None:
                raise ranges.OutsideRange(problem)
    elif dtype == pl.Date:  # 2025-01-01 08:30 is no date: the column becomes text, as for any other value
        day = _spaced(text.strip())
        value = None if ":" in day and _time_of_day(day, stamps) else days[day]
    elif dtype == pl.Datetime and dtype.time_zone and isinstance(text, parameters.DateTimeText):
        value = _Moment(expressions.moment(text.value, by_fold=True).to_physical()[0])  # one moment, as in Filter rows
    elif dtype == pl.Datetime:
        value = _date_time(text.strip(), stamps)
        if isinstance(value, _Typed) and value.offset is not None and isinstance(text, parameters.DateTimeText):
            value = text.value  # a fixed value with an offset: this PC's local time, as in formulas
    else:
        value = booleans[text.strip()]
    if value is _OUTSIDE:  # Python has no date of it either
        raise ranges.OutsideRange(f"'{text.strip()}' is outside the years 1 to 9999 that Tafl takes in")
    if isinstance(value, _Typed) and value.offset is not None:  # its moment: in UTC too (see _check_clock)
        moment = (value.local - _EPOCH) // _MICROSECOND - value.offset * 60_000_000
        problem = ranges.typed_moment_problem(text, value.zone, moment) or (
            ranges.typed_period_problem(text, dtype.time_zone, moment) if position else None  # Find: compared exactly
        )
        if problem is not None:
            raise ranges.OutsideRange(problem)
    if position and isinstance(value, _Moment) and (problem := ranges.typed_period_problem(text, dtype.time_zone, value.micros)):
        raise ranges.OutsideRange(problem)  # a date-time parameter's moment, written (local times: see _check_clock)
    return value


class _Beyond(NamedTuple):
    """A number typed in Find or Replace with that the type of a column of whole numbers or exact
    decimals can't hold as it is: in whole numbers one beyond the type's range (300 for 0 to 255),
    one with decimal places (1,5), NaN and infinity; in exact decimals one with more decimal places
    or more digits before the decimal point than the type has (0,005 for 2 decimal places), NaN and
    infinity. No cell has it; as a new value it gives the column the type that Fill empty values
    gives it with that value, or stops the step as Fill does (see ``_widened``)."""

    number: int | Decimal | None  # its whole number or exact decimal; None for decimal places in whole numbers, NaN, infinity
    decimal: float  # its decimal number

    @property
    def filled(self) -> int | float | Decimal:
        """The value as Fill empty values writes it: an exact decimal as it is; a whole number up to
        2^63; else the decimal number (a column of whole numbers becomes decimal numbers, if they keep
        every value; a column of exact decimals takes no NaN or infinity)."""
        if isinstance(self.number, Decimal) or (self.number is not None and -(2**63) <= self.number < 2**63):
            return self.number
        return self.decimal


def _numbers(texts: list[str], dtype: pl.DataType, read: dict | None = None) -> dict[str, object]:
    """The numbers typed in Find and Replace with (``texts``) in the type ``dtype`` of a column of
    numbers, read all at once (one at a time, 4,000 rows took 32 s), as in Filter rows and Fill
    empty values: 1.000 is 1000, 1.5 one and a half. A ``_Beyond`` for a number that a column of
    whole numbers or exact decimals can't hold as it is; None for a text that is no number (the
    column becomes text); empty texts are left out. ``read``: the texts read so far in the step
    (``dtypes.parse_typed_numbers``), for the columns of other types."""
    read = {} if read is None else read
    texts = [text for text in dict.fromkeys(texts) if text.strip()]
    if missing := [text for text in texts if text not in read]:  # without spaces around them (\x1c too), as Fill and Filter
        parsed = dtypes.parse_typed_numbers([text.strip() for text in missing])
        read.update(zip(missing, zip(parsed["number"], parsed["integer"], parsed["plain"], strict=True), strict=True))
    found: dict[str, object] = {}
    for text in texts:
        number, whole, plain = read[text]
        if ranges.too_many_digits(plain):  # before its digits are written: 1e999999999 wrote a billion
            raise ranges.OutsideRange(ranges.typed_too_long(text))
        if number is None:  # no number
            found[text] = None
        elif isinstance(dtype, pl.Decimal):  # exact decimals: all digits count
            value = dtypes.exact_decimal(plain)  # None for NaN and infinity
            exact = None if value is None else _at_scale(value, dtype)
            found[text] = _Beyond(value, number) if exact is None else exact
        elif dtype.is_integer():
            found[text] = _whole(number, whole, plain, dtype)
        else:
            found[text] = number
    return found


def _whole(number: float, whole: int | None, plain: str | None, dtype: pl.DataType) -> int | _Beyond:
    """A number typed for a column of whole numbers: its whole number with all its digits (``whole``
    as ``dtypes.parse_integers`` reads it; beyond 2^63 or with an exponent, from the exact digits of
    ``plain``, as Filter rows reads it), or a ``_Beyond`` when the column's type can't hold it: a
    whole number beyond its range, or a number with decimal places in its digits, also when its
    decimal number ``number`` lost them (1.00000000000000001, 4,9999999999999999), and NaN and
    infinity. Such a number is no whole number, as 1,5 isn't: Filter rows finds no cell equal to it,
    and Fill empty values makes the column decimal numbers with it."""
    exact = dtypes.exact_decimal(plain)
    if exact is None or exact != exact.to_integral_value():
        return _Beyond(None, number)
    whole = int(exact) if whole is None else whole
    return whole if _within(whole, dtype) else _Beyond(whole, number)


def _within(value: int | float, dtype: pl.DataType) -> bool:
    """Whether a column of whole numbers of the type ``dtype`` can hold the whole number ``value``."""
    low, high = _limits(dtype)
    return isinstance(value, int) and low <= value <= high


@functools.lru_cache(maxsize=32)
def _limits(dtype: pl.DataType) -> tuple[int, int]:
    """The lowest and the highest value of a whole-number column."""
    return pl.select(low=dtype.min(), high=dtype.max()).row(0)


@functools.lru_cache(maxsize=256, typed=True)  # typed: 1 and 1.0 give other types
def _filled_type(dtype: pl.DataType, value: int | float) -> pl.DataType:
    """The type that Fill empty values gives a column of whole numbers of the type ``dtype`` with
    ``value``: Polars' type of both. Once for each (thousands of columns of one type took a while)."""
    return pl.Series([None], dtype=dtype).fill_null(value).dtype


def _widened(values: pl.Series, name: str, pairs, typed, read: dict) -> pl.DataType | None:
    """The type that the column ``name`` of whole numbers or exact decimals ``values`` gets for new
    values that its type can't hold (``_Beyond`` in ``typed``), as Fill empty values gives it: 300
    makes a column of 0 to 255 one of 0 to 65,535, -1 one with a sign, 1,5 or a number beyond 2^63
    one of decimal numbers; 0,005 makes a column of exact decimals of 2 decimal places one of 3
    (see ``_wider_decimals``). Only rows that change a cell count: a column that keeps its values
    keeps its type, as Fill empty values leaves a column without empty cells. A value of the column
    or a new value that the wider type doesn't keep stops the step, with the message of Fill empty
    values. None when the type stays. Before, 1,5 for whole numbers or 0,005 for 2 decimal places
    made the column text (300 for 0 to 255 made the type wider already; in 0.7.0 it stopped the
    step with Polars' words)."""
    if not any(isinstance(new, _Beyond) for _, new in typed):
        return None
    values = values.alias("value")  # a fixed name: a Series method reads a name like ^a.*$ as a pattern
    dtype = values.dtype
    first: dict = {}  # each Find: the row whose value a cell with it gets (the first one)
    for index, (find, _) in enumerate(typed):
        first.setdefault(find, index)
    finds = [find for find in first if find is not None and not isinstance(find, _Beyond)]
    present = set()  # the Finds that are in the column (a set of all its values: 1M exact decimals took 1.7 s)
    if finds:
        present = set(values.filter(values.is_in(pl.Series(finds, dtype=dtype).implode())).unique().to_list())

    def changes(index: int) -> bool:
        """Whether the row gives a cell its value: its Find is in the column, and no row before has it."""
        find = typed[index][0]
        if first[find] != index or isinstance(find, _Beyond):
            return False
        return values.null_count() > 0 if find is None else find in present

    beyond = [index for index, (_, new) in enumerate(typed) if isinstance(new, _Beyond) and changes(index)]
    if not beyond:
        return None
    if isinstance(dtype, pl.Decimal):
        return _wider_decimals(values, name, pairs, typed, beyond, changes)
    filled = [typed[index][1].filled for index in beyond]
    whole = [value for value in filled if isinstance(value, int)]
    wider = dtype
    for value in ([min(whole), max(whole)] if whole else []) + [value for value in filled if isinstance(value, float)][:1]:
        wider = _filled_type(wider, value)
    looked = set()  # the kinds of new values for which the column's values were looked at: the same for all of a kind
    for index in beyond:  # the column's values and each new value, as Fill empty values checks them
        text, value = pairs[index][1], typed[index][1].filled
        kind = "decimal" if isinstance(value, float) else "below 0" if value < 0 else "whole"
        column = values.clear() if kind in looked else values  # once: 1M values for each of 4,000 rows took seconds
        looked.add(kind)
        if problem := dtypes.whole_number_problem(column, value, read[text][2]):
            raise ActionError(f"Replace with: '{text.strip()}' doesn't fit column '{name}': {problem}")
    makes_decimal = [index for index in beyond if isinstance(typed[index][1].filled, float)]
    cause = pairs[(makes_decimal if wider.is_float() else beyond)[0]][1].strip()
    for index, (_, new) in enumerate(typed):  # the new whole numbers, in the wider type (also those beyond the column's
        value = new.filled if isinstance(new, _Beyond) else new  # type: 9007199254740993 for an Int32 with 1,5 too)
        if not isinstance(value, int) or not changes(index):
            continue
        if wider.is_integer() and not _within(value, wider):
            low, high = _limits(wider)
            reason = f"with '{cause}' the column holds whole numbers from {low} to {high}"
        elif wider.is_float() and int(float(value)) != value:
            reason = f"with '{cause}' the column holds decimal numbers, which keep about 15 digits, so it would become {int(float(value))}"
        else:
            continue
        raise ActionError(f"Replace with: '{pairs[index][1].strip()}' doesn't fit column '{name}': {reason}")
    return wider


def _wider_decimals(values: pl.Series, name: str, pairs, typed, beyond: list[int], changes) -> pl.Decimal:
    """``_widened`` for a column of exact decimals ``values``: the type with the decimal places and
    the digits before the decimal point that the new values of the rows ``beyond`` need, as Fill
    empty values gives it with each (``dtypes.decimal_type_with``). One that doesn't fit, as NaN or
    one of more than 38 digits, or with whose decimal places a value of the column doesn't fit,
    stops the step with the message of Fill empty values (``dtypes.decimal_problem``); so does a new
    value that the type doesn't hold with the decimal places of another one (``changes``: whether
    a row gives a cell its value)."""
    dtype = target = values.dtype
    extremes = pl.Series([values.min(), values.max()], dtype=dtype)  # all that decimal_problem looks at, once (1M values
    for index in beyond:  # for each of 4,000 rows took seconds)
        text, value = pairs[index][1].strip(), typed[index][1].filled
        if problem := dtypes.decimal_problem(extremes, value, text, name):
            raise ActionError(f"Replace with: {problem}")
        target = dtypes.decimal_type_with(target, value)
    places = {index: dtypes.decimal_type_with(dtype, typed[index][1].filled).scale for index in beyond}
    cause = next(pairs[index][1].strip() for index in beyond if places[index] == target.scale)  # the most decimal places
    for index, (_, new) in enumerate(typed):  # all new values in it: 0,005 leaves 35 digits before the point in 38
        value = new.filled if isinstance(new, _Beyond) else new
        if value is not None and changes(index) and _at_scale(value, target) is None:
            reason = f"with '{cause}' the column holds exact decimals of {target.precision} digits, {target.scale} of them decimal places"
            raise ActionError(f"Replace with: '{pairs[index][1].strip()}' doesn't fit column '{name}': {reason}")
    return target


def _number_in_range(text: str, number: float | None, dtype: pl.DataType, plain: str | None = None) -> None:
    """A number typed for a column, read as the decimal number ``number``: beyond decimal numbers
    it stops the step (1e400 would be infinite; a column of whole numbers takes only whole
    numbers); for a column of decimal numbers also when they don't keep its digits: Find
    would find other cells, Replace with write another value. (``_typed_pairs``' caller names the
    column.) A plugin's column of decimal numbers of 32 bits: by their own range and digits.
    ``plain``: the number as the step read it (see ``_numbers``), else None."""
    if number is None or not dtype.is_float():  # a whole-number column takes only whole numbers (else it becomes text)
        return
    problem = ranges.typed_float_problem(text.strip(), number, None, plain=plain, dtype=dtype)  # as read (_numbers)
    if problem is None:
        problem = ranges.typed_digits_problem(text, number, None, plain=plain, dtype=dtype)
    if problem is not None:
        raise ranges.OutsideRange(problem)


_EXACT = Context(prec=2 * ranges.DECIMAL_DIGITS)  # room for all digits of a column's value (the default keeps 28)


def _at_scale(value: Decimal, dtype: pl.Decimal) -> Decimal | None:
    """A typed exact decimal as a value of the column type ``dtype``, with the column's decimal
    places; None when the column can't hold it without cutting digits. Zeros beyond its decimal
    places cut nothing: 0e-39 is 0, 1,5000 is 1.50 in a column of 2. With them, a value can have
    more than 38 digits, which Polars can't make: it stopped with its own words, or with a panic."""
    whole = (dtype.precision or ranges.DECIMAL_DIGITS) - dtype.scale  # the digits before the decimal point
    if not value.is_finite() or value.copy_abs() >= Decimal(1).scaleb(whole):
        return None
    exact = value.quantize(Decimal(1).scaleb(-dtype.scale), context=_EXACT)
    return exact if exact == value else None


@action(
    "text.clean",
    "Clean text",
    category="Text",
    params=[
        P.Columns("columns", "Columns (empty = all text columns)"),
        P.Choice("trim", "Remove spaces", [("both", "at start and end"), ("start", "at the start"), ("end", "at the end"), ("none", "nowhere")]),
        P.Bool("collapse_spaces", "Replace repeated spaces with one", default=False),
        P.Bool("line_breaks", "Replace line breaks with a space", default=False),
        P.Choice("case", "Upper/lower case", [("keep", "keep"), ("upper", "UPPER CASE"), ("lower", "lower case"), ("title", "Title Case")]),
        P.Int("pad_length", "Pad to length (0 = off)", min=0, help="Adds characters at the start, e.g. 1234 → 01234"),
        P.Text("pad_char", "Padding character", default="0"),
        P.Bool("empty_to_null", "Make empty text an empty value", default=True),
    ],
    summary=lambda p: "Clean text" + (f": {', '.join(p.columns)}" if p.columns else ""),
)
def clean(df, p, ctx):
    """Tidies up text: removes surrounding or repeated spaces and line breaks, changes upper/lower
    case, pads values to a fixed length (e.g. postal codes 1234 → 01234). Selected columns that
    are not text are turned into text, the same on every PC: 17 (not 17.0), 2025-12-31 08:30:00."""
    schema = df.schema  # made once: for a wide table that takes a while
    names = list(dict.fromkeys(p.columns)) or [name for name, dtype in schema.items() if dtype == pl.String]  # a name twice: once
    df = _with_texts(df, names, schema, "Clean text")
    updates = []
    for name in names:
        text = col(name)
        if p.line_breaks:
            text = text.str.replace_all(r"\r\n|\r|\n", " ")
        if p.collapse_spaces:
            text = text.str.replace_all(r"[ \t ]{2,}", " ")
        text = {
            "both": text.str.strip_chars(),
            "start": text.str.strip_chars_start(),
            "end": text.str.strip_chars_end(),
            "none": text,
        }[p.trim]
        text = {
            "upper": text.str.to_uppercase().str.replace_all("ẞ", "SS", literal=True),  # as UPPER() in formulas
            "lower": text.str.to_lowercase(),
            "title": text.str.to_titlecase(),
            "keep": text,
        }[p.case]
        if p.pad_length > 0:
            if len(p.pad_char) != 1:
                raise ActionError("The padding character must be exactly one character")
            text = text.str.pad_start(p.pad_length, p.pad_char)
        if p.empty_to_null:
            text = pl.when(text == "").then(None).otherwise(text)
        updates.append(text.alias(name))
    return df.with_columns(updates)


_SEPARATORS = [
    (",", "Comma ,"),
    (";", "Semicolon ;"),
    ("space", "Space"),
    ("tab", "Tab"),
    ("line", "Line break"),
    ("other", "Other text"),
]
_SEPARATOR_SHOWN = {",": "','", ";": "';'", "space": "spaces", "tab": "tabs", "line": "line breaks"}


def _split_summary(p) -> str:
    """E.g. "Split Name at ',' into Last name, First name"; a setting that is not filled in yet
    shows as ? (the engine gives "?" for it), without quotes and without "? 1, ? 2"."""
    if p.separator == "other":
        separator = "?" if p.other == "?" else f"'{p.other}'"
    else:
        separator = _SEPARATOR_SHOWN[p.separator]
    if p.into == "rows":
        target = "rows"
    elif p.column == "?" and any(not row["name"].strip() for row in p.parts):
        target = f"{len(p.parts)} columns"
    else:
        target = ", ".join(_part_names(p))
    return f"Split {p.column} at {separator} into {target}"


@action(
    "text.split",
    "Split column",
    category="Text",
    params=[
        P.Column("column", "Column"),
        P.Choice("into", "Into", [("columns", "Columns: one new column per part"), ("rows", "Rows: one row per part")]),
        P.Choice("separator", "Separator", _SEPARATORS),
        P.Text(
            "other",
            "Separator text",
            required=True,
            visible_if={"separator": "other"},
            help="Any text, e.g. / or - (as it is, not a pattern).",
        ),
        P.Bool("trim", "Remove spaces around the parts", default=True),
        P.List(
            "parts",
            "New columns (one per part)",
            fields=[P.Text("name", "Name", placeholder="automatic")],
            default=({"name": ""}, {"name": ""}),
            min_items=2,
            visible_if={"into": "columns"},
            help="The last one gets the rest of the text. Without a name: Name 1, Name 2, … after the column.",
        ),
        P.Bool("keep", "Keep the original column", default=False, visible_if={"into": "columns"}),
    ],
    summary=_split_summary,
)
def split(df, p, ctx):
    """Splits the text of a column at a separator, into columns or into rows.

    Into columns: "Müller, Hans" becomes Müller and Hans in two new columns, which take the place of
    the column. There are as many parts as new columns: the last one gets the rest of the text
    ("Müller, Hans, Dr." gives Müller and Hans, Dr.), and missing parts stay empty. Into rows: "A;B;C"
    becomes three rows, with the other columns repeated; empty parts are left out, and a row without
    any part stays, with an empty value.

    The parts are text; a part with nothing but spaces is empty. With Space, several spaces in a row
    are one separator. A column that is not text is turned into text first: 2.5 and 2 (not 2.0),
    exact decimals with their decimal places (2.00), 2026-02-27, 2026-02-27 08:30:00 (fractions of a
    second only when there are some).
    """
    text = _as_text(p.column, df.schema[p.column])
    if df.schema[p.column] != pl.String:  # turned into text once, not for each use below
        text = pl.lit(df.select(text).to_series())
    if p.separator == "space":  # runs of spaces are one separator, and spaces at start and end make no parts
        prepared, separator = text.str.replace_all(" {2,}", " ").str.strip_chars(" "), " "
    elif p.separator == "line":  # Windows, Unix and old Mac line breaks
        prepared, separator = text.str.replace_all(r"\r\n?", "\n"), "\n"
    elif p.separator == "other":
        if p.other == "":
            raise ActionError("Separator text: required")
        prepared, separator = text, p.other
    else:
        prepared, separator = text, {"tab": "\t"}.get(p.separator, p.separator)
    if p.into == "rows":
        part = pl.element()
        if p.trim:
            part = part.str.strip_chars()
            kept = part.filter(part != "")
        else:
            kept = part.filter(part.str.strip_chars() != "")
        parts = prepared.str.split(separator).list.eval(kept)
        return df.with_columns(parts.alias(p.column)).explode(col(p.column), empty_as_null=True, keep_nulls=True)
    names = _part_names(p)
    _check_part_names(names, [c for c in df.columns if p.keep or c != p.column], [not row["name"].strip() for row in p.parts])
    # each part in a column of its own, split once (an expression would split again for each use)
    pieces = df.select(prepared.str.splitn(separator, len(names)).alias("pieces")).unnest("pieces")
    rest = pieces.columns[-1]  # what is left after the other parts
    more = _part(col(rest), p.trim).str.contains(separator, literal=True).fill_null(False)  # as the column shows it
    more = pieces.select(more).to_series()
    count = more.sum()
    if count:
        example = " ".join(re.split(r"\r\n|\r|\n|\t", df.select(text.filter(more).first()).item()))
        example = example if len(example) <= 30 else example[:30] + "…"
        values = "1 value has" if count == 1 else f"{count:,} values have"
        ctx.log(f"{values} more parts than there are new columns: the last column has the rest, e.g. “{example}”")
    if p.separator in ("space", "line"):  # the rest as it is, with its own runs of spaces and line breaks
        as_it_is = _rest_as_it_is(text, pieces[rest], p.separator, len(names) - 1)
        pieces = pieces.with_columns(df.select(as_it_is.alias(rest)).to_series())
    new = pieces.select(_part(col(field), p.trim).alias(name) for field, name in zip(pieces.columns, names))
    columns = []
    for name in df.columns:
        if name != p.column or p.keep:
            columns.append(df[name])
        if name == p.column:
            columns += new.get_columns()
    return pl.DataFrame(columns)


def _as_text(column: str, dtype: pl.DataType) -> pl.Expr:
    """The values of a column as text, for splitting: as Pivot names its columns (2, not 2.0;
    2026-01-01 08:30:00)."""
    if dtype.is_nested() or dtype in (pl.Binary, pl.Object, pl.Duration):
        raise ActionError(f"“{column}” holds {dtypes.type_label(dtype)} values, which can't be split")
    return dtypes.text_expr(col(column), dtype)


def _part_names(p) -> list[str]:
    """The names of the new columns: as given, or Name 1, Name 2, … after the column."""
    return [row["name"].strip() or f"{p.column} {number}" for number, row in enumerate(p.parts, start=1)]


def _check_part_names(names: list[str], existing: list[str], automatic: list[bool]) -> None:
    """``automatic``: for each row, whether its name is the automatic one (the row has none)."""
    if len(names) < 2:
        raise ActionError("New columns (one per part): add at least 2 rows")
    for number, (name, made) in enumerate(zip(names, automatic, strict=True), start=1):  # names that Tafl takes in
        if (problem := ranges.name_problem(name)) is not None:
            if not made:
                raise ranges.OutsideRange(f"New columns, row {number}: the name “{ranges.shown_name(name)}” can't be used: {problem}")
            raise ranges.OutsideRange(  # a column name of 999 characters and " 1": say how to go on
                f"New columns, row {number}: the automatic name “{ranges.shown_name(name)}” can't be used: {problem}. "
                "Type a shorter name for this row in “New columns”"
            )
    for number, name in enumerate(names, start=1):
        first = names.index(name) + 1
        if first != number:
            raise ActionError(f"Two new columns are named “{name}” (rows {first} and {number}). Give each one its own name.")
    taken = set(existing)
    for number, name in enumerate(names, start=1):
        if name in taken:
            raise ActionError(
                f"New columns, row {number}: the table has a column named “{name}” already. "
                "Give the new column another name."
            )


def _part(part: pl.Expr, trim: bool) -> pl.Expr:
    """One part of a split value: empty (null) when it has nothing but spaces."""
    if trim:
        return part.str.strip_chars().replace("", None)
    return pl.when(part.str.strip_chars() != "").then(part)


def _rest_as_it_is(text: pl.Expr, rest: pl.Series, separator: str, before: int) -> pl.Expr:
    """At Space and Line break: the text after the first ``before`` parts and the separator after
    each, as it is. ``rest`` is the same rest of the prepared text (spaces in a row as one, \\n for
    each line break): null when there are fewer parts."""
    if separator == "line":  # the length of the rest, from a text of the same length with \n for each line break
        same_length = text.str.replace_all("\r\n", " \n", literal=True).str.replace_all("\r", "\n", literal=True)
        after = same_length.str.splitn("\n", before + 1).struct.field(f"field_{before}")
        return text.str.slice(text.str.len_chars() - after.str.len_chars())
    after = text
    while before:  # each part and the spaces after it, for at most 1,000 parts at a time (a longer pattern is too big)
        step = min(before, 1000)
        after, before = after.str.replace(rf"^ *(?:[^ ]+ +){{{step}}}", ""), before - step
    return pl.when(rest.is_not_null()).then(after)
