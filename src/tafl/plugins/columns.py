"""Columns: rename, keep/remove/reorder, change type and format."""

from __future__ import annotations

import re

import polars as pl

from tafl.api import ActionError, P, action, cols, dtypes, ranges, selector

_TYPES = [
    ("text", "Text"),
    ("integer", "Whole number"),
    ("number", "Decimal number"),
    ("date", "Date"),
    ("datetime", "Date and time"),
    ("boolean", "True / false"),
]
_TYPE_LABELS = dict(_TYPES)


@action(
    "columns.rename",
    "Rename columns",
    category="Columns",
    params=[
        P.List(
            "columns",
            "Rename",
            fields=[P.Column("column", "Column"), P.Text("new_name", "New name", required=True)],
            min_items=1,
        ),
    ],
    summary=lambda p: "Rename " + ", ".join(f"{c.column} → {c.new_name}" for c in p.columns),
    checks=lambda p, vc: _renamed_twice(p.columns),
)
def rename(df, p, ctx):
    """Gives columns new names. A column in two rows with different new names stops the step."""
    if problems := _renamed_twice(p.columns):  # the engine reports them before the step runs
        raise ActionError("\n".join(problems))
    for number, c in enumerate(p.columns, start=1):  # names that Tafl takes in
        if (problem := ranges.name_problem(c.new_name.strip())) is not None:
            raise ranges.OutsideRange(f"Row {number}: the new name “{ranges.shown_name(c.new_name.strip())}” can't be used: {problem}")
    mapping = {c.column: c.new_name.strip() for c in p.columns if c.new_name.strip() and c.new_name.strip() != c.column}
    names = [mapping.get(name, name) for name in df.columns]
    if duplicates := sorted({n for n in names if names.count(n) > 1}):
        raise ActionError(f"After renaming, these names exist twice: {', '.join(duplicates)}")
    return df.rename(mapping)


def _renamed_twice(rows) -> list[str]:
    """A column in several rows of Rename with different new names (a project file can have them):
    which one is meant is not clear, so the step stops; before, the last row counted. The same new
    name in several rows counts once. Rows without a column or a new name are the list's to report."""
    names: dict[str, dict[str, list[int]]] = {}  # column -> new name -> its rows
    for number, row in enumerate(rows if isinstance(rows, list) else [], start=1):
        column, new = row.get("column"), row.get("new_name")
        if isinstance(column, str) and column and isinstance(new, str) and new.strip():
            names.setdefault(column, {}).setdefault(new.strip(), []).append(number)
    return [_in_rows("Rename", column, "new names", new) for column, new in names.items() if len(new) > 1]


def _in_rows(label: str, column: str, kind: str, values: dict[str, list[int]]) -> str:
    """The problem of a column that a list (``label``) gives several values (``kind``) in its rows:
    "Rename, rows 1 and 3: column 'A' has two new names, 'B' and 'C'. Give each column one row"."""
    numbers = sorted(number for rows in values.values() for number in rows)
    if len(numbers) <= 4:
        rows = ", ".join(map(str, numbers[:-1])) + f" and {numbers[-1]}"
    else:
        rows = f"{', '.join(map(str, numbers[:3]))} and {len(numbers) - 3:,} more"
    listed = [f"'{value}'" for value in values]
    count = "two" if len(listed) == 2 else f"{len(listed):,}"
    shown = ", ".join(listed[:-1]) + f" and {listed[-1]}"
    return f"{label}, rows {rows}: column '{column}' has {count} {kind}, {shown}. Give each column one row"


@action(
    "columns.select",
    "Keep, remove or reorder columns",
    category="Columns",
    params=[
        P.Choice(
            "mode",
            "Mode",
            [
                ("keep", "Keep only these columns, in this order"),
                ("remove", "Remove these columns"),
                ("front", "Move these columns to the front"),
            ],
        ),
        P.Columns("columns", "Columns", required=True),
    ],
    summary=lambda p: {"keep": "Keep", "remove": "Remove", "front": "Move to front:"}[p.mode] + " " + ", ".join(p.columns),
)
def select(df, p, ctx):
    """Keeps only some columns (in the order listed), removes columns, or moves columns to
    the front while keeping all others behind them."""
    names = list(dict.fromkeys(p.columns))  # a column named twice (in a project file): at its first place
    if p.mode == "keep":
        return df.select(cols(names))
    if p.mode == "remove":  # one selector: Polars nests a list of columns here, and thousands overflow its stack
        return df.drop(selector(names))
    chosen = set(names)
    return df.select(cols([*names, *(c for c in df.columns if c not in chosen)]))


@action(
    "columns.change_type",
    "Change type / format",
    category="Columns",
    params=[
        P.List(
            "columns",
            "Columns",
            fields=[
                P.Column("column", "Column"),
                P.Choice("type", "New type", _TYPES),
                P.Text("format", "Format", placeholder="dd.mm.yyyy  |  #,##0.00  |  00000"),
            ],
            min_items=1,
        ),
        P.Choice("decimal", "Decimal separator in text", [(",", "Comma: 1.234,56"), (".", "Point: 1,234.56")]),
        P.Choice(
            "on_error",
            "Values that can't be converted",
            [("empty", "become empty (with a warning)"), ("fail", "stop with an error")],
        ),
    ],
    summary=lambda p: "Change type: " + ", ".join(f"{c.column} → {_TYPE_LABELS.get(c.type, c.type)}" for c in p.columns),
)
def change_type(df, p, ctx):
    """Converts columns to another type.

    Format examples — dates: dd.mm.yyyy, yyyy-mm-dd, dd.mm.yyyy hh:mm, d. mmmm yyyy; numbers as
    text: 0.00, #,##0.00, 00000 (pads with zeros, e.g. postal codes), 0%, #,##0.00 €. Without a
    date format, common formats are detected; two-digit years are read like in Excel (25 = 2025,
    75 = 1975). Month and day names (mmm, mmmm, ddd, dddd) are English. Numbers become dates as
    Excel day numbers (45658 = 01.01.2025); with a format of digits only, such as yyyymmdd, their
    digits are read with it (20260131 = 31.01.2026). Whole numbers keep all their digits (up to
    9,223,372,036,854,775,807); decimal numbers keep about 15.
    """
    changed: dict[str, pl.Series] = {}  # the new columns, put into the table at the end: one by one took time with
    for c in p.columns:  # the square of the column count (4,000 columns 4-11 s). One after the other, so a column
        source, rounded = (changed[c.column] if c.column in changed else df[c.column]), None  # can be converted twice
        if c.type == "integer" and source.dtype == pl.String:  # the numbers and the rounded values from one reading
            converted, rounded = dtypes.parse_whole_numbers(source, p.decimal)
        else:
            converted = _convert(source, c.type, c.format.strip(), p.decimal)
        converted = ranges.check_values(converted, c.column)  # dates of the years 1 to 9999
        # fixed names from here: Polars' Series methods would read a name like ^a.*$ as a pattern
        source, converted = source.alias("value"), converted.alias("value")
        failed = source.is_not_null() & converted.is_null()
        if source.dtype == pl.String:
            failed = failed & (source.str.strip_chars() != "")
        if count := failed.sum():
            examples = _examples(source.filter(failed))
            message = f"{c.column}: {count:,} value(s) could not be converted to {_TYPE_LABELS[c.type]}, e.g. {examples}"
            hint = ""
            if c.type == "integer":
                hint = _whole_number_hint(source.filter(failed), p.decimal)
            elif c.type in ("date", "datetime"):
                hint = _day_number_hint(source.filter(failed), c)
            if p.on_error == "fail":
                raise ActionError(message + hint)
            ctx.warn(message + " (now empty)" + hint)
        if c.type == "number":
            _warn_rounded(c.column, source, converted, p.decimal, ctx)
        elif c.type == "integer":
            _warn_whole(c.column, source, converted, p.decimal, ctx, rounded)
        changed[c.column] = converted.alias(c.column)
    return df.with_columns(list(changed.values())) if changed else df


def _whole_number_hint(values: pl.Series, decimal: str) -> str:
    """Why ``values`` (named "value"), numbers that became no whole number, failed: beyond
    9,223,372,036,854,775,807, or, as text with an exponent, beyond 2^53: such a text is read as a
    decimal number (see ``dtypes.parse_integers``), which keeps about 15 digits, so
    4503599627370497e1 can't become 45035996273704970. Empty for values that are no number (x, inf)."""
    number = pl.col("number").abs()  # in one query: a step can have thousands of such columns
    finite = number.is_finite().fill_null(False)
    if values.dtype == pl.String:
        exponent = (finite & (number < 2**63) & pl.col("value").str.contains("[eE]")).fill_null(False)
    else:  # numbers that are no text have no exponent
        exponent = pl.lit(False)
    numbers = pl.DataFrame([values.alias("value"), _numbers(values, decimal).alias("number")])
    beyond, written = numbers.select((finite & ~exponent).any(), exponent.any().alias("exponent")).row(0)
    hints = []
    if beyond:
        hints.append("Whole numbers go up to 9,223,372,036,854,775,807: keep longer IDs as text")
    if written:
        hints.append(
            "A number with an exponent is read as a decimal number, which keeps about 15 digits: Whole number takes "
            "it only below 9,007,199,254,740,992 (Decimal number takes it)"
        )
    return "".join(f". {hint}" for hint in hints)


def _day_number_hint(values: pl.Series, c) -> str:
    """Why ``values`` (named "value"), numbers read as Excel day numbers, became no date: Excel's
    day 60, which doesn't exist (see ``dtypes.excel_day_60``), or a number beyond Excel's days (not
    NaN or infinity), which is probably a date written as digits, such as 20260131. Empty for
    other values, and for numbers read with a format of digits."""
    if not values.dtype.is_numeric() or dtypes.is_digit_format(c.format.strip()):
        return ""
    on_60 = dtypes.excel_day_60(values)
    hints = [dtypes.EXCEL_DAY_60] if on_60.any() else []
    if values.filter(~on_60).cast(pl.Float64).is_finite().any():
        hints.append("Numbers are Excel day numbers, up to 2,958,465 (31.12.9999): for a number such as 20260131, give the format yyyymmdd")
    return "".join(f". {hint}" for hint in hints)


def _warn_rounded(name: str, source: pl.Series, converted: pl.Series, decimal: str, ctx) -> None:
    """A decimal number keeps about 15 digits: say which values lost some, and which types keep
    them: a whole number only those without decimal places, up to 9,223,372,036,854,775,807."""
    rounded = dtypes.float_loses_digits(source, decimal) & converted.is_not_null()
    if rounded.any():
        values, numbers = source.filter(rounded), converted.filter(rounded)
        # decimal places: in a decimal number that isn't whole, else read from the values (a long
        # whole number such as 1234567890123456789,5 is a whole decimal number)
        whole = not (numbers != numbers.floor()).any() and not dtypes.rounded_to_whole(values, decimal).any()
        if whole and _whole_numbers_hold(values, numbers, decimal):
            keep = "Whole number and Text keep them all"
        elif isinstance(source.dtype, pl.Decimal):
            keep = "exact decimals and Text keep them all"
        else:
            keep = "Text keeps them all"
        ctx.warn(
            f"{name}: {rounded.sum():,} value(s) were rounded, e.g. {_examples(values)}: a decimal number keeps "
            f"about 15 digits ({keep})"
        )


def _whole_numbers_hold(values: pl.Series, numbers: pl.Series, decimal: str) -> bool:
    """Whether Whole number holds all these whole values (``numbers``: their decimal numbers): it
    goes up to 9,223,372,036,854,775,807, and makes a longer one empty (and one of text with an
    exponent beyond 2^53). A value whose decimal number is below 2^53 fits; the others are
    converted, as Change type to Whole number does."""
    near = (numbers.abs() >= 2**53).fill_null(False)
    return not near.any() or not _convert(values.filter(near), "integer", "", decimal).is_null().any()


def _warn_whole(name: str, source: pl.Series, converted: pl.Series, decimal: str, ctx, rounded: pl.Series | None) -> None:
    """A whole number has no decimal places: say which values were rounded (half away from zero).
    ``rounded``: those values, when the conversion gave them already (from text)."""
    rounded = (dtypes.rounded_to_whole(source, decimal) if rounded is None else rounded) & converted.is_not_null()
    if rounded.any():
        examples = _examples(source.filter(rounded))
        ctx.warn(
            f"{name}: {rounded.sum():,} value(s) were rounded, e.g. {examples}: a whole number has no decimal "
            "places (Decimal number and Text keep them)"
        )


def _examples(values: pl.Series) -> str:
    """Up to three different ones of these values (named "value"), for a message: '1.5', '2.25'."""
    return ", ".join(f"'{v}'" for v in values.unique(maintain_order=True).head(3).to_list())


def _kind(dtype: pl.DataType) -> str:
    """A column of this type in a message: "a date column", "an object column"."""
    return dtypes.with_article(f"{dtypes.type_label(dtype)} column")


def _numbers(s: pl.Series, decimal: str) -> pl.Series:
    """The values as decimal numbers (empty where they aren't numbers)."""
    return dtypes.parse_numbers(s, decimal) if s.dtype == pl.String else s.cast(pl.Float64, strict=False)


def _convert(s: pl.Series, target: str, fmt: str, decimal: str) -> pl.Series:
    source = s.dtype
    if target == "text":
        if source == pl.String:
            return s
        if source == pl.Date:
            return _dates_as_text(s, fmt or "dd.mm.yyyy")
        if source == pl.Datetime:  # by default with the fractions of a second of a value that has some: .500, .000001
            return _dates_as_text(s, fmt or "%d.%m.%Y %H:%M:%S%.f")
        if source == pl.Time and fmt:
            return _times_as_text(s, fmt)
        if source.is_numeric():
            return dtypes.format_numbers(s, fmt, decimal)
        if source == pl.Binary:  # as hex digits, like SQL Server shows them: 0x0102FF (a fixed name, as in change_type)
            return ("0x" + s.alias("value").bin.encode("hex").str.to_uppercase()).alias(s.name)
        return _text_of(s)
    if target in ("number", "integer"):
        if source == pl.String:
            if target == "integer":
                return dtypes.parse_integers(s, decimal)  # exact, also beyond 15 digits
            numbers = dtypes.parse_numbers(s, decimal).alias("value")  # a fixed name, as in change_type
            # beyond decimal numbers a number stops the step (1e400 is infinite, 1e-400 is 0); the text inf stays ∞
            outside = ranges.floats_outside(s, numbers)
            if outside.any():
                rows = outside.arg_true()
                count, first = rows.len(), rows[0]
                problem = ranges.float_problem(str(s[first]).strip(), numbers[first], None, count)
                raise ranges.OutsideRange(f"{s.name}: {problem}. Text keeps {'it' if count == 1 else 'them'}")
            return numbers.alias(s.name)
        if not (source.is_numeric() or source == pl.Boolean):
            raise ActionError(f"{s.name}: {_kind(source)} can't become a number")
        if target == "number":
            return s.cast(pl.Float64)
        if isinstance(source, pl.Decimal) and source.scale:
            return _whole_of_decimals(s)
        if source.is_float():
            s = s.alias("value").round(0, mode="half_away_from_zero").alias(s.name)  # a fixed name, as in change_type
        return s.cast(pl.Int64, strict=False)
    if target in ("date", "datetime"):
        if source == pl.String:
            parsed = dtypes.parse_dates(s, fmt) if target == "date" else _datetimes_of_texts(s, fmt)
        elif source == pl.Date:
            parsed = s.cast(pl.Datetime("us"))
        elif source == pl.Datetime:  # the local time of a time zone, as the grid shows it, with all its digits
            parsed = _local_times(s, dates=target == "date")
        elif source.is_numeric():  # Excel day numbers; with a format of digits such as yyyymmdd, the digits. Day 60
            parsed = dtypes.numbers_to_datetimes(s, fmt, empty_day_60=True)  # follows "Values that can't be converted"
        else:
            raise ActionError(f"{s.name}: {_kind(source)} can't become a date")
        if target == "date" and parsed.dtype != pl.Date:
            return parsed.alias("value").dt.date().alias(s.name)  # a fixed name, as in change_type
        return parsed
    if target == "boolean":
        if source == pl.String:
            return dtypes.parse_booleans(s)
        if source.is_numeric():
            return s != 0
        if source == pl.Boolean:
            return s
        raise ActionError(f"{s.name}: {_kind(source)} can't become true/false")
    raise ActionError(f"Unknown type '{target}'")


# A fraction of a second (after a point or a comma) with digits below a microsecond, or below a nanosecond
_BELOW_MICROSECONDS = r"[.,][0-9]{6}[0-9]*[1-9]"
_BELOW_NANOSECONDS = r"[.,][0-9]{9}[0-9]*[1-9]"


def _datetimes_of_texts(s: pl.Series, fmt: str) -> pl.Series:
    """Texts as date-times, in microseconds; in nanoseconds when a text has digits below a
    microsecond (2026-01-01 08:30:15.123456789), which would be cut, so that none is. Nanoseconds
    reach only from 1677 to 2262: with a date-time beyond them the step stops, as with digits below
    a nanosecond, which no date-time keeps."""
    parsed = dtypes.parse_datetimes(s, fmt)
    texts = s.alias("value")  # a fixed name, as in change_type
    if not texts.str.contains(_BELOW_MICROSECONDS).any():  # mostly: one look at the texts (4,000 columns take 0.4 s)
        return parsed
    texts = texts.str.strip_chars()
    finer = (texts.str.contains(_BELOW_MICROSECONDS) & parsed.is_not_null()).fill_null(False)
    if not finer.any():
        return parsed
    tiny = (texts.str.contains(_BELOW_NANOSECONDS) & parsed.is_not_null()).fill_null(False)
    if tiny.any():
        raise ActionError(f"{s.name}: '{texts.filter(tiny)[0]}' has digits below a nanosecond, which no date-time keeps")
    exact = dtypes.parse_datetimes(s, fmt, time_unit="ns")  # a date-time beyond nanoseconds comes out as another one:
    fits = parsed.is_null() | (exact.to_physical() // 1000 == parsed.to_physical()).fill_null(False)  # see the microseconds
    if fits.all():
        return exact
    text, far = texts.filter(finer)[0], texts.filter(~fits)[0]
    beyond = "" if text == far else f", and '{far}' is beyond them"
    raise ActionError(
        f"{s.name}: '{text}' has digits below a microsecond, which only nanoseconds keep, but they reach only from 1677 to "
        f"2262{beyond}: write at most 6 digits after the seconds"
    )


def _local_times(s: pl.Series, *, dates: bool = False) -> pl.Series:
    """Date-times as Date and time: those of a column with a time zone as the local time of that
    zone, without the zone, as the grid shows them (not the time in UTC); in microseconds, or in
    nanoseconds for a column of them, so that no digit is lost. A local time that nanoseconds don't
    hold (before 1677, after 2262: a moment within a day of their ends can have one) makes the
    column microseconds, as Fill empty values does; the step stops when that would cut digits below
    a microsecond. With ``dates`` (for Date) never: a date needs none of them."""
    local = dtypes.local_datetimes_series(s, "us" if s.dtype.time_unit == "ms" else None)
    if local.null_count() > s.null_count():  # empty only where nanoseconds don't hold the local time
        if not dates and (s.alias("value").dt.nanosecond() % 1000 != 0).any():  # a fixed name, as in change_type
            raise ActionError(_beyond_nanoseconds(s, local))
        local = dtypes.local_datetimes_series(s, "us")
    return local


def _beyond_nanoseconds(s: pl.Series, local: pl.Series) -> str:
    """The message of Change type to Date and time for a column of nanoseconds with a time zone
    (``s``, its local times ``local``) that has a local time beyond them and digits below a
    microsecond, which microseconds would cut."""
    values = s.alias("value")  # a fixed name, as in change_type
    beyond = values.filter(local.is_null() & values.is_not_null()).head(1)
    cut = values.filter(values.dt.nanosecond() % 1000 != 0).head(1)
    shown = [pl.select(dtypes.text_expr(pl.lit(one), one.dtype)).item() for one in (beyond, cut)]
    rounded = pl.select(dtypes.text_expr(dtypes.local_datetimes(pl.lit(cut), cut.dtype, "us"), pl.Datetime("us"))).item()
    return (
        f"{s.name}: its local time {shown[0]} is beyond nanoseconds, which reach only from 1677 to 2262, so as Date and "
        f"time the column holds microseconds, but it has values with nanoseconds (e.g. {shown[1]} would become {rounded})"
    )


def _whole_of_decimals(s: pl.Series) -> pl.Series:
    """Exact decimals rounded half away from zero to whole numbers (empty beyond those), worked out
    from their units, the digits without the point: Polars rounds them with their decimal places,
    where the result can need more than 38 digits (-9999999999999999999999999999.9999999999 of a
    decimal(38, 10) becomes -10000000000000000000000000000.0000000000), and then stops the step."""
    units = pl.col("value").to_physical()  # a fixed name, as in change_type
    one, half = (pl.lit(n, dtype=pl.Int128) for n in (10**s.dtype.scale, 10**s.dtype.scale // 2))
    magnitude = units.abs()
    whole = magnitude // one + (magnitude % one >= half).cast(pl.Int128)
    rounded = pl.when(units < 0).then(pl.lit(0, dtype=pl.Int128) - whole).otherwise(whole)  # Polars has no - for Int128
    return s.alias("value").to_frame().select(rounded.cast(pl.Int64, strict=False).alias(s.name)).to_series()


# Two date-times that differ in every part that a date format writes, also in AM/PM, the weekday and
# the quarter (%q); both in winter time, so that a zone's name alone (%Z) writes no part of a date
_SAMPLES = pl.Series(["2001-02-03 04:05:06.789012", "2002-11-04 17:16:17.891234"]).str.to_datetime("%Y-%m-%d %H:%M:%S%.f")
_FORMATS: dict[tuple[str, bool, str | None], tuple[str, bool]] = {}  # the date formats checked so far: see _format_check


def _dates_as_text(s: pl.Series, fmt: str) -> pl.Series:
    """Dates or date-times as text with a date format; one that can't write them stops the step.
    With a time in the format, dates are written at midnight (00:00), as Excel writes them."""
    key = (fmt, s.dtype == pl.Date, s.dtype.time_zone if s.dtype == pl.Datetime else None)
    if key not in _FORMATS:
        _FORMATS[key] = _format_check(*key)
    problem, at_midnight = _FORMATS[key]
    if problem:
        raise ActionError(f"{s.name}: {problem}")
    if at_midnight:
        s = s.alias("value").cast(pl.Datetime("us")).alias(s.name)  # a fixed name, as in change_type
    return dtypes.format_dates(s, fmt)


def _format_check(fmt: str, dates: bool, zone: str | None) -> tuple[str, bool]:
    """Whether dates (``dates``) or date-times (with the time ``zone``) can be written with the
    format ``fmt``: why not (a number format such as 0.00, or a format that writes no part of a
    date: with 00000 each value would be 00000; letters that are no codes: TT.MM.JJJJ would write
    TT.12.JJJJ; see ``dtypes.format_problem``), and whether dates need a time of day for it (they
    get midnight). It doesn't depend on the values: also a column without any stops the step."""
    if problem := dtypes.format_problem(fmt, dates):
        quotes = ', and put other text in quotes ("Uhr")' if problem.startswith("has letters") else ""
        return f"the format '{fmt}' {problem}. Use codes such as dd.mm.yyyy hh:mm:ss{quotes}", False
    samples = _SAMPLES.dt.date() if dates else _SAMPLES
    if zone:  # for a format with the zone's name (%Z)
        samples = samples.dt.replace_time_zone("UTC").dt.convert_time_zone(zone)
    code = dtypes.to_strftime(fmt)
    texts, at_midnight = None, False
    try:
        texts = samples.dt.strftime(code).to_list()
    except pl.exceptions.ComputeError:
        if dates:  # a format with a time: the dates at midnight
            try:
                texts, at_midnight = samples.cast(pl.Datetime("us")).dt.strftime(code).to_list(), True
            except pl.exceptions.ComputeError:
                pass
    if texts is None and not dates and _writes_a_time_zone(code):  # %Z, %z or %+ for a column without a zone
        return (
            f"date-times can't be written with the format '{fmt}': the column has no time zone, which the format writes. "
            "Use codes without %Z, %z or %+, such as dd.mm.yyyy hh:mm:ss"
        ), False
    if texts is None:
        return (
            f"{'dates' if dates else 'date-times'} can't be written with the format '{fmt}'. Use codes such as "
            "dd.mm.yyyy hh:mm:ss, and .000, .000000 or .000000000 for fractions of a second"
        ), False
    if texts[0] == texts[1]:  # also hh:mm for dates: 00:00 for each one
        return f"the format '{fmt}' writes no part of a date. Use codes such as dd.mm.yyyy hh:mm:ss", False
    return "", at_midnight


def _writes_a_time_zone(code: str) -> bool:
    """Whether the strftime ``code`` writes date-times that have a time zone: one that Polars can't
    write without a zone has a code for the zone (%Z, %z, %:z or %+)."""
    try:
        _SAMPLES.dt.replace_time_zone("UTC").dt.strftime(code)
    except pl.exceptions.ComputeError:
        return False
    return True


# Two times of day that differ in every part that a time format writes, also in AM/PM
_TIME_SAMPLES = pl.Series(["04:05:06.789012345", "17:16:17.891234567"]).str.to_time("%H:%M:%S%.f")
_TIME_FORMATS: dict[str, str] = {}  # the time formats checked so far, with their problem ("" for none)
# strftime's letters for parts of a date (%m is the month, %M the minutes; %s since 1970, %q the quarter, %v d-mmm-yyyy)
_DATE_CODES = set("YymbBhdeaAjDFxcUWVGguwCsqv")
_ZONE_CODES = set("Zz:+")  # %Z, %z, %:z and %+ write a time zone or its offset


def _times_as_text(s: pl.Series, fmt: str) -> pl.Series:
    """Times of day as text with a time format (hh:mm, hh:mm:ss.000, h:mm AM/PM). A format with a
    part of a date (dd.mm.yyyy) or a time zone (%Z) stops the step, as one that writes no part of a
    time: a time has neither, and each value would be the same text."""
    if fmt not in _TIME_FORMATS:
        _TIME_FORMATS[fmt] = _time_format_check(fmt)
    if problem := _TIME_FORMATS[fmt]:
        raise ActionError(f"{s.name}: {problem}")
    return s.alias("value").dt.strftime(dtypes.to_strftime(fmt)).alias(s.name)  # a fixed name, as in change_type


def _time_format_check(fmt: str) -> str:
    """Why times can't be written with the format ``fmt``, or "" (see ``_times_as_text``)."""
    code = dtypes.to_strftime(fmt)
    use = "Use codes such as hh:mm:ss, and .000 for fractions of a second"
    codes = [part.lstrip("-_0^#")[:1] for part in code.replace("%%", "").split("%")[1:]]
    if any(letter in _DATE_CODES for letter in codes):
        return f"the format '{fmt}' writes a part of a date, but a time has none. {use}"
    if any(letter in _ZONE_CODES for letter in codes):  # Polars would crash (a panic) on times
        return f"the format '{fmt}' writes a time zone, but a time has none. {use}"
    if not _writes_date_parts(code):  # a number format such as 0.00, or one without codes (00000, General)
        return f"the format '{fmt}' writes no part of a time. {use}"
    if letters := dtypes.letters_without_codes(fmt):  # hh:mm Uhr would write 08:30 U8r
        return (
            f"the format '{fmt}' has letters that are no codes: {', '.join(letters)}. "
            'Use codes such as hh:mm:ss, and put other text in quotes ("Uhr")'
        )
    if any(digits not in ("3", "6", "9") for digits in re.findall(r"%\.?([0-9])f", code)):  # Polars crashes on times
        return f"times can't be written with the format '{fmt}': use .000, .000000 or .000000000 for fractions of a second"
    try:  # first on a date-time: there, Polars stops at a code it doesn't know (%Q); on times it crashes and prints it
        _SAMPLES.head(1).dt.strftime(code)
        texts = _TIME_SAMPLES.dt.strftime(code).to_list()
    except (pl.exceptions.PolarsError, pl.exceptions.PanicException):  # PanicException: a crash on times all the same
        return f"times can't be written with the format '{fmt}'. {use}"
    if texts[0] == texts[1]:
        return f"the format '{fmt}' writes no part of a time. {use}"
    return ""


def _writes_date_parts(code: str) -> bool:
    """Whether the strftime ``code`` (from ``dtypes.to_strftime``) has a code for a part of a date
    or time: a % and a letter, but not a fraction of a second alone (%.3f, %f) or %% (a % sign)."""
    for part in code.replace("%%", "").split("%")[1:]:
        letter = part.lstrip("-_0^#")[:1]
        if letter.isalpha() and letter != "f":
            return True
    return False


def _text_of(s: pl.Series) -> pl.Series:
    """The values as text, the same on every PC, as Pivot and Split column write them (see
    ``dtypes.text_expr``): 08:30:00.500 for a time (Polars' cast leaves out the fractions of a
    second), 1d 2h 3m for a time span (Polars has no cast for it), true and false. Lists, records
    and a plugin's own values stop the step."""
    if s.dtype.is_nested() or s.dtype == pl.Object:
        raise ActionError(f"{s.name}: the column holds {dtypes.type_label(s.dtype)} values, which can't become text")
    return s.alias("value").to_frame().select(dtypes.text_expr(pl.col("value"), s.dtype)).to_series().alias(s.name)
