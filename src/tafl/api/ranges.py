"""The ranges of values that Tafl takes in, and the plain messages for a value outside them.

Tafl takes in only values that are known, tested and work. A value outside these ranges stops
the step that brings it in, with a message that names the column, an example and how many values
are outside, and how to keep such a value where there is a way. Only at an import step, and only
for dates and exact decimals, the user can choose to cut such values to the limit
instead: the step's setting "Values outside Tafl's ranges" (``outside_param``, stored as
``OUTSIDE``), with a warning on each calculation. The checks run where values come in (imports,
typed values, parameters) and in the steps that make new values (formulas, Change type, Fill,
Replace, and the sums of time spans in Aggregate and Pivot), not on every result. Only date-times
of a time zone with periods (the last item) are checked in the data of every step that ran
(``check_zones``, called by the engine): many steps can put such values into a column.

- Dates and date-times: the years 1 to 9999; a date-time with a time zone both by its moment
  in UTC and in the local time of its zone, which the grid shows (Python holds neither beyond
  them).
- Date-times in nanoseconds: from 1677-09-22 to 2262-04-10 (DuckDB keeps the ends of the
  nanoseconds for -infinity and infinity). A step that makes a value beyond them makes the
  column microseconds, when no value has digits below a microsecond. Only a formula's highest
  value of a type and its negative are named infinity and -infinity (they are DuckDB's); those
  of a file are named as the dates they are.
- Decimal numbers read from text: finite, at most 1.7976931348623157e308, and a value other
  than 0 at least 2.2250738585072014e-308 (a smaller one keeps fewer digits, or becomes 0). The
  words nan and inf are read as they are. For a plugin's column of decimal numbers of 32 bits:
  at most 3.4028235e38, and a value other than 0 at least 1.1754944e-38.
- A value that becomes a decimal number keeps its digits (a decimal number keeps every
  number of up to 15 significant digits, one of 32 bits of up to 6): checked where the digits
  decide which rows match.
- Exact decimals: at most 38 digits, decimal places included.
- Typed numbers (in a step's settings, and fixed parameters kept exactly): at most 1,000 digits
  before the decimal separator and 1,000 after it, written out (1e400 has 401). Up to them, a
  number beyond every column is compared exactly (1e400 is above every value).
- Column names: no control characters other than tabs and line breaks, at most 1,000
  characters.
- Sizes: a formula of at most 1,000,000 characters (and ``FORMULA_DEPTH`` levels), Calculate
  columns with at most 1,000 formulas, Filter rows with at most 4,000 conditions.
- Time spans: at most 10,000 years either way (the longest span between two dates that Tafl takes in).
- Date-times with a time zone, also in lists, arrays and records: not in a period in which
  Tafl's rules of that zone (Polars' own copy) are older than the zone's current rules (Python's,
  from the tzdata package) and give other local times, such as the winters from November 2026 in
  Vancouver (``_zone_periods``, written by tools/zone_periods.py). Change type and formulas make
  no such values: their date-times have no time zone.
"""

from __future__ import annotations

import bisect
import contextlib
import contextvars
import functools
import re
import struct
import sys
from collections.abc import Callable, Iterator, Sequence
from decimal import ROUND_HALF_UP, Context, Decimal
from pathlib import PurePath
from typing import Any, NamedTuple

import polars as pl
import polars.selectors as cs

from . import params as P
from ._zone_periods import PERIODS as _ZONE_PERIODS
from .errors import ActionError
from .names import col

FIRST_YEAR, LAST_YEAR = 1, 9999
# The nanoseconds since 1970 (UTC) of 1677-09-22 00:00:00 and of 2262-04-10 23:59:59.999999999
NANOSECONDS = (-9_223_286_400_000_000_000, 9_223_286_399_999_999_999)
SPAN_DAYS = 3_652_425  # of time spans: 10,000 years of 365.2425 days
FLOAT_LARGEST = sys.float_info.max  # 1.7976931348623157e308
FLOAT_SMALLEST = sys.float_info.min  # 2.2250738585072014e-308, the smallest that keeps all its digits
# Decimal numbers of 32 bits (Float32, only a plugin's columns have them): the largest (shown as 3.4028235e+38), and
# the smallest that keeps all its digits (1.1754944e-38); every number of up to 6 significant digits keeps its digits
# there (of up to 15 in 64 bits)
FLOAT32_LARGEST = 3.4028234663852886e38
FLOAT32_SMALLEST = 1.1754943508222875e-38
_KEPT_DIGITS = {pl.Float32: 6, pl.Float64: 15}
DECIMAL_DIGITS = 38
NAME_CHARACTERS = 1_000
FORMULA_CHARACTERS = 1_000_000
# Levels of a formula, as DuckDB counts them (a chain of additions has one for each +). Python 3.12
# ended the program at about 870 levels: DuckDB's own work on them overflows the stack of the thread
FORMULA_DEPTH = 800
FORMULAS = 1_000  # of one Calculate columns: about 3,700 took 28 seconds and then DuckDB ran out of memory
CONDITIONS = 4_000  # of one Filter rows
TYPED_DIGITS = 1_000  # of a typed number, before the decimal separator and after it: 1e999999999 wrote a billion

OUTSIDE = "outside"  # the setting of an import step: "stop" (the default) or "cut"
CUT = {OUTSIDE: "cut"}
CUT_BUTTON = "Cut them to the limit"
SPLIT = "split it into several steps"

_EPOCH_DAYS = 719_162  # days from 0001-01-01 to 1970-01-01
_INFINITY = 2**63 - 1  # DuckDB's infinity of date-times (and -infinity, its negative), in their unit
_DATE_INFINITY = 2**31 - 1  # and of dates, in days
_FIRST_DAY = -_EPOCH_DAYS  # 0001-01-01, in days since 1970
_LAST_DAY = 2_932_896  # 9999-12-31
_DAY_SECONDS = 86_400
_PER_SECOND = {"ms": 1_000, "us": 1_000_000, "ns": 1_000_000_000}
_UNIT_WORDS = {"ms": "milliseconds", "us": "microseconds", "ns": "nanoseconds"}
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # tab, line feed and carriage return are allowed
# What shown_name shows instead of a character: the control characters of ASCII (U+0000 to U+001F and DEL) as their
# pictures (␀ ␁ … ␟ ␡), so that they can be seen, and the other characters at which str.splitlines ends a line
# (U+0085, U+2028 and U+2029) as ␤, so that a name stays on its line of a message: the console splits messages there
_SHOWN_CONTROL = {code: chr(0x2400 + code) for code in range(32)} | {0x7F: "␡", 0x85: "␤", 0x2028: "␤", 0x2029: "␤"}


class OutsideRange(ActionError):
    """A value outside a range that Tafl supports (see the module). ``remedy``: the settings of
    the step that let it go on, such as ``CUT`` for an import step, or None."""

    def __init__(self, message: str, *, remedy: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.remedy = remedy


def outside_param() -> P.Choice:
    """The setting of an import step for values outside Tafl's ranges (dates, exact
    decimals): stop the step (the default), or cut them to the limit with a warning."""
    return P.Choice(
        OUTSIDE,
        "Values outside Tafl's ranges",
        [("stop", "Stop the step"), ("cut", "Cut them to the limit, with a warning")],
        help="Dates from the year 1 to 9999 and exact decimals of up to 38 digits. Cut: dates beyond them become "
        "0001-01-01 or 9999-12-31 23:59:59.999999 (with a time zone: the first or last moment that is inside both in "
        "UTC and in the local time), and exact decimals lose decimal places (rounded) until they fit.",
    )


def cutting(params: Any) -> bool:
    """Whether an import step's settings say to cut values outside the ranges."""
    try:
        return params.get(OUTSIDE) == "cut"
    except AttributeError:
        return False


# --- dates, date-times and time spans --------------------------------------------------------------


def check_frame(
    df: pl.DataFrame,
    *,
    cuttable: bool = False,
    cut: bool = False,
    warn: Callable[[str], None] | None = None,
    parts: Sequence[tuple[Any, Any, pl.DataFrame]] | None = None,
    advice: str | None = None,
) -> pl.DataFrame:
    """The data of an import step, checked: its column names, and the values of its dates
    and date-times and time spans, with the lowest and the highest value of all
    such columns from one query. Raises an ``OutsideRange``. ``cuttable``: the step has the
    setting ``OUTSIDE``, and the error tells to cut (its ``remedy``); with ``cut``, dates and
    date-times beyond the years 1 to 9999 become the first or the last moment of them instead,
    and ``warn`` is told how many of each column. A column in nanoseconds beyond 1677-09-22 to
    2262-04-10 becomes microseconds. A value is named as it is, also the highest of its type
    (the last nanosecond is 2262-04-11 23:47:16.854775807, not infinity). Then the date-times in
    a period of ``check_zone_periods``, of all columns at once (``check_zones``, also in lists and
    records), with ``advice``, what to do (``ZONE_FILE`` when it is None; ``ZONE_SOURCE`` for data
    that comes from a database or a plugin). ``parts``: for the data of several files put
    together, the parts of ``files.combine`` (file, sheet, data): the message for such a date-time
    names the file of the value (see ``_in_file``)."""
    check_names(df.columns)
    if not df.height:
        return df
    out = df
    columns = [(name, dtype) for name, dtype in df.schema.items() if dtype in (pl.Date, pl.Datetime, pl.Duration)]
    if columns:
        # a frame's min: quick for thousands; with names of its own (its min and max name each column, and
        # Polars reads a name like * or ^a.*$ as a pattern there)
        physical = df.select(col(name).to_physical().alias(f"c{k}") for k, (name, _) in enumerate(columns))
        lows, highs = physical.min().row(0), physical.max().row(0)
        changed = []
        for k, (name, _dtype) in enumerate(columns):
            fitted = _fitted(df.get_column(name), name, lows[k], highs[k], cuttable=cuttable, cut=cut, warn=warn)
            if fitted is not None:
                changed.append(fitted.alias(name))
        if changed:
            out = df.with_columns(changed)
    try:  # the values as they come in (cut, or in microseconds); one column at a time took 1.4 s for 4,000 of them
        check_zones(out, advice or ZONE_FILE)
    except _InPeriod as e:
        if parts is None or len(parts) < 2:
            raise
        raise _in_file(e, parts) from None
    return out


def check_values(s: pl.Series, column: str | None = None, *, infinity: bool = False) -> pl.Series:
    """``check_frame`` for the values of one column that a step made (a formula's, Change type's,
    a filled or replaced column): an OutsideRange for dates beyond the years 1 to 9999 and time
    spans beyond 10,000 years; date-times in nanoseconds beyond 1677-09-22 to 2262-04-10 become
    microseconds. ``column``: the column's name in a message (None: the message names none,
    e.g. for a formula's result). ``infinity``: the values are a formula's, whose highest value of
    the type and its negative are infinity and -infinity (DuckDB's), and the message says so;
    else they are named as the dates they are (before, always infinity)."""
    if s.dtype not in (pl.Date, pl.Datetime, pl.Duration):
        return s
    physical = s.alias("value").to_physical()  # a fixed name: a Series method reads a name like ^a.*$ as a pattern
    fitted = _fitted(s, column, physical.min(), physical.max(), cuttable=False, advice=ZONE_STEP, infinity=infinity)
    return s if fitted is None else fitted.alias(s.name)


def _fitted(
    values: pl.Series,
    name: str | None,
    low: int | None,
    high: int | None,
    *,
    cuttable: bool,
    cut: bool = False,
    warn: Callable[[str], None] | None = None,
    advice: str | None = None,
    infinity: bool = False,
) -> pl.Series | None:
    """The checks of ``check_frame`` for one column, whose lowest and highest physical values are
    ``low`` and ``high``: None when they are all inside, else the column changed, or an
    OutsideRange. ``advice``: what to do about a date-time in a period of ``check_zone_periods``
    (None: not looked at here, as ``check_frame`` looks at all columns at once). ``infinity``:
    see ``check_values``."""
    if low is None or high is None:
        return None
    dtype = values.dtype
    if dtype == pl.Duration:
        check_spans(values, name, low, high)
        return None
    if isinstance(dtype, pl.Datetime) and dtype.time_unit == "ns":
        fitted = _nanoseconds(values, name, low, high, infinity=infinity)
    else:
        fitted = _dates(values, name, low, high, cuttable=cuttable, cut=cut, warn=warn, infinity=infinity)
    if isinstance(dtype, pl.Datetime) and dtype.time_zone is not None and advice is not None:
        if fitted is None:
            check_zone_periods(values, name, advice, low, high)
        else:  # in microseconds now, or cut to the years 1 to 9999
            check_zone_periods(fitted, name, advice)
    return fitted


def _dates(
    values: pl.Series,
    name: str | None,
    low: int,
    high: int,
    *,
    cuttable: bool,
    cut: bool,
    warn: Callable[[str], None] | None,
    infinity: bool = False,
) -> pl.Series | None:
    """For a column of dates or date-times (not nanoseconds) whose lowest and highest physical
    values are ``low`` and ``high``: None when all are in the years 1 to 9999; with ``cut`` the
    column cut to them; else an OutsideRange. A column with a time zone is checked by its moments
    in UTC (its physical values) and in its local time, worked out only for the values near the
    ends: Python holds neither beyond the years 1 to 9999 (Polars stops at such a value)."""
    dtype = values.dtype
    first, last = _limits(dtype)
    zone = dtype.time_zone if isinstance(dtype, pl.Datetime) else None
    margin = 0 if zone is None else 2 * _DAY_SECONDS * _PER_SECOND[dtype.time_unit]  # a zone is less than a day away
    if first + margin <= low and high <= last - margin:
        return None
    physical = values.alias("value").to_physical()
    below, above = physical < first, physical > last  # in UTC for a column with a time zone
    if zone is not None:
        local_below, local_above = _local_outside(physical, dtype, first, last, margin)
        below, above = below | local_below, above | local_above
    count_below, count_above = int(below.sum()), int(above.sum())
    if not count_below and not count_above:
        return None
    if not cut:
        example = physical.filter(below | above)[0]
        message = _dates_message(name, dtype, example, count_below + count_above, cuttable=cuttable, infinity=infinity)
        raise OutsideRange(message, remedy=CUT if cuttable else None)
    lowest, highest = _ends(dtype)
    out = pl.select(
        pl.when(pl.lit(below)).then(pl.lit(lowest, dtype=pl.Int64)).when(pl.lit(above)).then(pl.lit(highest, dtype=pl.Int64))
        .otherwise(pl.lit(physical).cast(pl.Int64))
    ).to_series()
    if warn is not None:
        warn(_cut_message(name, dtype, count_below, count_above))
    return out.cast(pl.Int32).cast(dtype) if dtype == pl.Date else out.cast(dtype)


def _limits(dtype: pl.DataType) -> tuple[int, int]:
    """The physical values of the first and the last moment of the years 1 to 9999 in a column of
    ``dtype`` (Date: days since 1970; Datetime: its unit since 1970)."""
    if dtype == pl.Date:
        return _FIRST_DAY, _LAST_DAY
    per_day = _DAY_SECONDS * _PER_SECOND[dtype.time_unit]
    return _FIRST_DAY * per_day, (_LAST_DAY + 1) * per_day - 1


def _local_outside(physical: pl.Series, dtype: pl.DataType, first: int, last: int, margin: int) -> tuple[pl.Series, pl.Series]:
    """For the moments ``physical`` of a column with a time zone: which have a local time before
    the year 1, and which after 9999. Only those within ``margin`` of the ends are worked out in
    local time; those beyond the margin are outside whatever their zone."""
    from .dtypes import local_datetimes_series

    near = ((physical < first + margin) | (physical > last - margin)) & ((physical >= first - margin) & (physical <= last + margin))
    rows = near.fill_null(False).arg_true()
    local = local_datetimes_series(physical.gather(rows).cast(dtype)).to_physical()
    below = (physical < first - margin).fill_null(False).scatter(rows, (local < first).fill_null(False))
    above = (physical > last + margin).fill_null(False).scatter(rows, (local > last).fill_null(False))
    return below, above


def _local_limit(dtype: pl.DataType, local: int) -> int:
    """The moment (physical) of the local time ``local`` (physical, without a zone) in the zone of
    ``dtype``; the earlier one if a clock change repeats it, the one an hour later if it skips it."""
    for shift in (0, 3600 * _PER_SECOND[dtype.time_unit]):
        naive = pl.Series([local + shift], dtype=pl.Int64).cast(pl.Datetime(dtype.time_unit))
        moment = naive.dt.replace_time_zone(dtype.time_zone, ambiguous="earliest", non_existent="null")
        if not moment.null_count():
            return moment.to_physical()[0]
    return local


def _dates_message(
    name: str | None, dtype: pl.DataType, example: int, count: int, *, cuttable: bool, infinity: bool = False
) -> str:
    """The message for ``count`` dates or date-times of a column outside the years 1 to 9999, with
    the first one (physical: in UTC for a column with a time zone). ``infinity``: see
    ``check_values``."""
    kind = "dates" if dtype == pl.Date else "date-times"
    zone = dtype.time_zone if isinstance(dtype, pl.Datetime) else None
    shown = text_of(example, dtype, infinity=infinity)
    if zone and shown not in ("infinity", "-infinity"):
        local = _local_text(example, dtype)
        shown = f"{local} in {zone} ({shown} in UTC)" if local else f"{shown} in UTC"
    values = f"{count:,} value{'s are' if count != 1 else ' is'}"
    where = f", in UTC and in the local time of its time zone ({zone})" if zone else ""
    message = f"{_subject(name)}{values} outside the {kind} that Tafl takes in, the years {FIRST_YEAR} to {LAST_YEAR}{where}: e.g. {shown}"
    if cuttable:
        message += (
            f". The step's setting “Values outside Tafl's ranges” can cut them to {_end_texts(dtype)[0]} and "
            f"{_end_texts(dtype)[1]}"
        )
    return message


def _subject(name: str | None) -> str:
    """The start of a message about the values of a column: "Column “Due”: ", or nothing."""
    return f"Column “{name}”: " if name is not None else ""


def _local_text(physical: int, dtype: pl.DataType) -> str | None:
    """The local time of a moment of a column with a time zone as text, when it is near enough to
    the years 1 to 9999 to have one."""
    first, last = _limits(dtype)
    margin = 2 * _DAY_SECONDS * _PER_SECOND[dtype.time_unit]
    from .dtypes import local_datetimes_series

    if not first - margin <= physical <= last + margin:
        return None
    local = local_datetimes_series(pl.Series([physical], dtype=pl.Int64).cast(dtype)).to_physical()[0]
    return None if local is None else text_of(local, pl.Datetime(dtype.time_unit))


def _cut_message(name: str, dtype: pl.DataType, below: int, above: int) -> str:
    """The warning when dates or date-times of a column were cut to the years 1 to 9999."""
    parts = [f"{count:,} to {_end_texts(dtype)[end]}" for count, end in ((below, False), (above, True)) if count]
    total = below + above
    values = f"{total:,} value{'s' if total != 1 else ''} of [{name}] {'were' if total != 1 else 'was'} cut"
    return f"{values} to {parts[0].partition(' to ')[2]}" if len(parts) == 1 else f"{values}: " + " and ".join(parts)


def _ends(dtype: pl.DataType) -> tuple[int, int]:
    """The first and the last value (physical) of the years 1 to 9999 in a column of ``dtype``, to
    which the cut takes those beyond; with a time zone the first and the last moment that are
    inside both in UTC and in the zone's local time (9999-12-31 23:59:59.999999 in UTC is in the
    year 10000 in Tokyo)."""
    first, last = _limits(dtype)
    if isinstance(dtype, pl.Datetime) and dtype.time_zone:
        return max(first, _local_limit(dtype, first)), min(last, _local_limit(dtype, last))
    return first, last


def _end_texts(dtype: pl.DataType) -> tuple[str, str]:
    """The texts of ``_ends``: with a time zone the local times there, as the grid shows them."""
    if not (isinstance(dtype, pl.Datetime) and dtype.time_zone):
        return _end_text(dtype, False), _end_text(dtype, True)
    lowest, highest = (f"{_local_text(end, dtype)} in {dtype.time_zone}" for end in _ends(dtype))
    return lowest, highest


def _end_text(dtype: pl.DataType, last: bool) -> str:
    """The first or the last moment of the years 1 to 9999 in the unit of ``dtype``."""
    if dtype == pl.Date:
        return "9999-12-31" if last else "0001-01-01"
    if not last:
        return "0001-01-01 00:00:00"
    return "9999-12-31 23:59:59." + "9" * {"ms": 3, "us": 6, "ns": 9}[dtype.time_unit]


def _nanoseconds(values: pl.Series, name: str | None, low: int, high: int, *, infinity: bool = False) -> pl.Series | None:
    """For a column of date-times in nanoseconds: None when all are from 1677-09-22 to
    2262-04-10; else the column in microseconds, when none of its values has digits below a
    microsecond; else an OutsideRange. ``infinity``: see ``check_values``; else the highest
    value and its negative are date-times like the others (2262-04-11 23:47:16.854775807)."""
    if NANOSECONDS[0] <= low and high <= NANOSECONDS[1]:
        return None
    physical = values.alias("value").to_physical()
    if infinity:
        infinite = physical.filter(physical.abs() == _INFINITY)  # DuckDB's: no date-time at all
        if infinite.len():
            raise OutsideRange(_dates_message(name, values.dtype, infinite[0], infinite.len(), cuttable=False, infinity=True))
    finer = physical.filter((physical % 1000) != 0)
    if finer.len():
        beyond = physical.filter((physical < NANOSECONDS[0]) | (physical > NANOSECONDS[1]))
        utc = " in UTC" if values.dtype.time_zone else ""  # the moments, as in _dates_message
        shown = [text_of(one, values.dtype, infinity=False) + utc for one in (beyond[0], finer[0])]
        raise OutsideRange(
            f"{f'Column “{name}”' if name is not None else 'The result'} holds date-times in nanoseconds, which Tafl takes in "
            "from 1677-09-22 to 2262-04-10, and "
            f"{beyond.len():,} {'is' if beyond.len() == 1 else 'are'} beyond (e.g. {shown[0]}); in "
            f"microseconds, which reach further, {finer.len():,} value{'s' if finer.len() != 1 else ''} would lose "
            f"{'its' if finer.len() == 1 else 'their'} digits below a microsecond (e.g. {shown[1]})"
        )
    return values.alias("value").dt.cast_time_unit("us").alias(values.name)  # a fixed name (see check_values)


def check_spans(values: pl.Series, name: str | None, low: int | None = None, high: int | None = None) -> None:
    """For a column of time spans: at most 10,000 years either way (``low`` and ``high``: its
    lowest and highest physical values, if they are known)."""
    if values.dtype != pl.Duration:
        return
    values = values.alias("value")  # a fixed name: a Series method reads a name like ^a.*$ as a pattern
    if low is None or high is None:
        physical = values.to_physical()
        low, high = physical.min(), physical.max()
        if low is None:
            return
    most = SPAN_DAYS * _DAY_SECONDS * _PER_SECOND[values.dtype.time_unit]
    if -most <= low and high <= most:
        return
    from .dtypes import text_expr

    physical = values.alias("value").to_physical()
    beyond = (physical < -most) | (physical > most)
    example = pl.select(text_expr(pl.lit(values.filter(beyond).head(1)), values.dtype)).item()
    count = int(beyond.sum())
    raise OutsideRange(
        f"{_subject(name)}{count:,} time span{'s are' if count != 1 else ' is'} longer than the 10,000 years that Tafl "
        f"takes in (at most {SPAN_DAYS:,} days either way), e.g. {example}"
    )


def text_of(physical: int, dtype: pl.DataType, *, infinity: bool = True) -> str:
    """A date or a date-time (its physical value, in UTC for a column with a time zone) as text,
    also far beyond the years that Python and Polars write: 10000-01-01, -0001-12-31 08:30:00;
    DuckDB's infinity (the highest value of the type, and its negative) as infinity. Without
    ``infinity`` those too as the dates they are, e.g. for a file's values: 2262-04-11
    23:47:16.854775807 for the last nanosecond."""
    if infinity and abs(physical) == (_DATE_INFINITY if dtype == pl.Date else _INFINITY):
        return "infinity" if physical > 0 else "-infinity"
    if dtype == pl.Date:
        return _civil(physical)
    per_second = _PER_SECOND[dtype.time_unit] if isinstance(dtype, pl.Datetime) else 1_000_000
    seconds, fraction = divmod(physical, per_second)
    days, rest = divmod(seconds, _DAY_SECONDS)
    hours, rest = divmod(rest, 3600)
    text = f"{_civil(days)} {hours:02d}:{rest // 60:02d}:{rest % 60:02d}"
    if fraction:
        text += "." + f"{fraction:0{len(str(per_second)) - 1}d}".rstrip("0")
    return text


def _civil(days: int) -> str:
    """Days since 1970-01-01 as a date of the calendar of today, also before the year 1 (the year
    before 1 is 0, as in ISO 8601) and after 9999: Howard Hinnant's algorithm."""
    z = days + 719_468
    era = z // 146_097
    day_of_era = z - era * 146_097
    year_of_era = (day_of_era - day_of_era // 1460 + day_of_era // 36_524 - day_of_era // 146_096) // 365
    day_of_year = day_of_era - (365 * year_of_era + year_of_era // 4 - year_of_era // 100)
    shifted = (5 * day_of_year + 2) // 153
    day = day_of_year - (153 * shifted + 2) // 5 + 1
    month = shifted + 3 if shifted < 10 else shifted - 9
    year = year_of_era + era * 400 + (month <= 2)
    sign = "-" if year < 0 else ""
    return f"{sign}{abs(year):04d}-{month:02d}-{day:02d}"


def date_outside(value: Any, dtype: pl.DataType) -> bool:
    """Whether one typed date or date-time (a Series of one, or its physical value) is outside
    the years 1 to 9999 (in the column's unit, without a zone)."""
    physical = value.alias("value").to_physical()[0] if isinstance(value, pl.Series) else value
    first, last = _limits(dtype)
    return physical is not None and not first <= physical <= last


def dates_outside(values: pl.Series) -> pl.Series:
    """For typed dates or date-times without a time zone (a Series, as read from text): True where
    one is outside the years 1 to 9999, which Python's dates don't reach either."""
    first, last = _limits(values.dtype)
    physical = values.alias("value").to_physical()
    return ((physical < first) | (physical > last)).fill_null(False)


def _short(text: str) -> str:
    """A typed value in a message: a long one cut (a number can have hundreds of zeros)."""
    return text if len(text) <= 60 else text[:59] + "…"


def typed_date_problem(text: str, column: str) -> str:
    """The message for a typed date or date-time outside the years 1 to 9999."""
    return f"'{_short(text.strip())}' is outside the years {FIRST_YEAR} to {LAST_YEAR} that Tafl takes in (column '{column}')"


def typed_moment_problem(text: str, zone: str, moment: int, column: str | None = None) -> str | None:
    """For a typed local time of the time zone ``zone`` (of a column, named when ``column`` is
    given) whose moment is ``moment`` (microseconds since 1970 in UTC): the message when that is
    outside the years 1 to 9999, which Tafl takes in also in UTC, else None."""
    if not date_outside(moment, pl.Datetime("us")):
        return None
    where = f"column '{column}', time zone {zone}" if column is not None else f"time zone {zone}"
    return (
        f"'{_short(text.strip())}' is {text_of(moment, pl.Datetime('us'))} in UTC ({where}), outside the years "
        f"{FIRST_YEAR} to {LAST_YEAR} that Tafl takes in"
    )


# --- time zones whose rules in Tafl are older than their current rules -----------------------------

# What to do about date-times in such a period: those of a file (a built-in import), or of a database or a
# plugin (another first step of a table); a typed one (Fill, Replace, Filter rows); those that a later step makes
# (Append, Unpivot, Aggregate, Pivot, a plugin's step), and the keys of Merge. Change type to Date and time keeps
# the local times that the grid shows, which are right outside the periods, and a typed local time is then one
# too; but 'now', 'today' and a date-time parameter are this PC's time then.
ZONE_FILE = "Save the column in UTC, or as date-times without a time zone, in the file"
ZONE_SOURCE = "Read the column in UTC, or as date-times without a time zone, from the database or the plugin of this step"
ZONE_STEP = (
    "Before this step, change the column with Change type / format to Date and time, which has no time zone and keeps "
    "the local times that the grid shows (then 'now', 'today' and date-time parameters are this PC's time)"
)
ZONE_RESULT = (
    "Before this step, change the columns of this time zone that it uses, also those of other tables, with Change type / "
    "format to Date and time, which has no time zone and keeps the local times that the grid shows (then 'now', 'today' "
    "and date-time parameters are this PC's time)"
)
# Merge (a full join gives the rows of the other table this key's time zone) compares a key without a time zone,
# and dates, with this key's local times, but two time zones in UTC: Change type of this key then compares local
# times with the times in UTC of the other key, and no rows match that should
ZONE_MERGE = (
    "If the other table's key has no time zone or holds dates: before this step, change this column with Change type / "
    "format to Date and time, which has no time zone and keeps the local times that the grid shows (then 'now', 'today' "
    "and date-time parameters are this PC's time). If the other table's key has another time zone, also UTC: save this "
    "column in UTC in its file instead, or read it in UTC from its database or plugin"
)
# For a value of a folder's file that has the column without a time zone (see _in_file)
_ZONE_FILES = (
    "In that file the column has no time zone, and putting the files together made its values local times of this "
    "time zone. Save the column without a time zone in all the files, or in UTC in all of them"
)
# The zones whose rules in formulas (DuckDB's) are older too, in their periods: there timezone() and AT TIME ZONE
# give other local times as well (tests/test_zone_periods.py compares them). An advice that names UTC says so for
# them, and puts date-times without a time zone first where they do as well (not for a key of Merge).
_OLD_IN_FORMULAS = frozenset(
    {
        "America/Araguaina", "America/Bahia", "America/Belem", "America/Boa_Vista", "America/Campo_Grande",
        "America/Cuiaba", "America/Eirunepe", "America/Fortaleza", "America/Havana", "America/Maceio",
        "America/Manaus", "America/Noronha", "America/Porto_Acre", "America/Porto_Velho", "America/Rainy_River",
        "America/Recife", "America/Rio_Branco", "America/Santarem", "America/Sao_Paulo", "America/Winnipeg",
        "Brazil/Acre", "Brazil/DeNoronha", "Brazil/East", "Brazil/West", "Canada/Central", "Cuba", "Eire",
        "Europe/Dublin",
    }
)
_FORMULAS_TOO = " (formulas such as timezone() have the older rules of this time zone too)"
_ZONE_FILE_LOCAL = "Save the column as date-times without a time zone, or in UTC, in the file" + _FORMULAS_TOO
_ZONE_SOURCE_LOCAL = "Read the column as date-times without a time zone, or in UTC, from the database or the plugin of this step" + _FORMULAS_TOO
_LOCAL_FIRST = {ZONE_FILE: _ZONE_FILE_LOCAL, ZONE_SOURCE: _ZONE_SOURCE_LOCAL}  # for those zones
_NAMES_UTC = (ZONE_MERGE, _ZONE_FILES)  # the other advice that names UTC


@functools.cache
def _zone_ends(zone: str) -> tuple[int, ...]:
    """The starts and ends of the periods of ``zone`` (see ``_zone_periods``) in seconds since 1970
    in UTC, in order: a moment is in a period when an odd number of them are at or before it. A
    period starts and ends at a whole second, so the second a moment is in tells it."""
    return tuple(end for period in _ZONE_PERIODS.get(zone, ()) for end in period)


@functools.cache
def _zone_days(zone: str) -> tuple[int, pl.Series]:
    """For a quick look at many values: the first day of the periods of ``zone`` (in days since
    1970), and for each day from it to the last day of a period: 0 when the whole day is
    outside the periods, 1 when it is inside one, 2 when one starts or ends within it."""
    ends = pl.Series("ends", _zone_ends(zone), dtype=pl.Int64)
    first, last = ends[0] // _DAY_SECONDS, (ends[-1] - 1) // _DAY_SECONDS
    starts = pl.int_range(first, last + 1, eager=True, dtype=pl.Int64) * _DAY_SECONDS
    before = ends.search_sorted(starts, side="right")  # the ends at or before the start of each day
    within = ends.search_sorted(starts + _DAY_SECONDS, side="left") - before  # and those after it within the day
    kinds = pl.select(pl.when(pl.lit(within) > 0).then(2).otherwise(pl.lit(before) % 2).cast(pl.UInt8)).to_series()
    return first, kinds


def check_zone_periods(values: pl.Series, name: str | None, advice: str, low: int | None = None, high: int | None = None) -> None:
    """For date-times with a time zone: an OutsideRange when one is in a period in which Tafl's
    rules of the zone give other local times than the zone's current rules (see the module),
    with ``advice``, what to do (``ZONE_FILE``, ``ZONE_SOURCE``, ``ZONE_STEP``, ``ZONE_RESULT``,
    ``ZONE_MERGE``); ``name``: the column. Nothing to do for the other zones (most of them);
    ``low`` and ``high``: the lowest and the highest physical value, if they are known (see
    ``_in_periods``)."""
    dtype = values.dtype
    if not isinstance(dtype, pl.Datetime) or dtype.time_zone not in _ZONE_PERIODS:
        return
    physical = values.alias("value").to_physical()  # a fixed name: a Series method reads a name like ^a.*$ as a pattern
    if low is None or high is None:
        low, high = physical.min(), physical.max()
    if (found := _in_periods(physical, dtype, low, high)) is not None:
        rows, places = found
        raise _InPeriod(name, dtype, rows.len(), physical[rows[0]], places[0], advice, rows[0])


def check_zones(df: pl.DataFrame, advice: str) -> None:
    """``check_zone_periods`` for each column of ``df`` whose time zone has periods, and for such
    date-times in lists, arrays and records (from Parquet files and plugins; the grid and the Excel
    export show them too), with ``advice`` (``ZONE_FILE`` for the data of a built-in file import,
    ``ZONE_SOURCE`` for another first step, ``ZONE_MERGE`` for Merge, else ``ZONE_RESULT``): the
    engine's look at the data of each step that ran, so that a step that puts values of other types
    or tables into such a column (Merge, Append, Unpivot), calculates new ones (Average and Median
    in Aggregate and Pivot) or comes from a plugin stops at a value in a period too. The lowest and
    the highest values of all such columns come from one query, and only the columns whose values
    reach a day of a period are looked at further: those of one type put one after the other, a
    million values at a time (a look at each of 4,000 columns of 1,000 values took 0.8 s, at all
    of them 0.09 s). Columns of many small chunks (after Filter rows, Append) are put into one chunk
    first, up to 256 MiB of them (see ``_CHUNK_ROWS`` and ``_CHUNK_BYTES``)."""
    if not df.height:
        return
    # the columns of such zones told by Polars from the types alone: their types in Python took 3 ms for 4,000
    # columns, a select of their data 0.2 s for 64 chunks each
    schema = df.lazy().select(_ZONED | cs.nested()).collect_schema() if df.width > _NARROW else df.schema
    columns, nested = [], []
    for name, dtype in schema.items():
        if isinstance(dtype, pl.Datetime) and dtype.time_zone in _ZONE_PERIODS:
            columns.append((name, dtype))
        elif dtype.is_nested() and any(leaf.time_zone in _ZONE_PERIODS for leaf in _leaf_types(dtype)):
            nested.append((name, dtype))
    if not columns and not nested:
        return
    picked = pl.DataFrame({name: df.get_column(name) for name, _ in [*columns, *nested]})  # (a list names a column "" column_0)
    if (chunks := max(picked.n_chunks("all"))) > 1 and picked.height < _CHUNK_ROWS * chunks and picked.estimated_size() <= _CHUNK_BYTES:
        picked = picked.rechunk()  # 4,000 columns of 64 chunks: 6 ms, and the look at them took 0.5 s instead of 0.1 s
    if columns:
        _check_columns(picked, columns, advice)
    if nested:
        _check_nested_columns(picked, nested, advice)


def _check_columns(df: pl.DataFrame, columns: list[tuple[str, pl.Datetime]], advice: str) -> None:
    """``check_zones`` for the columns ``columns`` of ``df``: date-times of zones with periods."""
    # with names of its own: a frame's min and max name each column, and Polars reads a name like * or ^a.*$ as a pattern
    physical = df.select(col(name).to_physical().alias(f"c{k}") for k, (name, _) in enumerate(columns))
    lows, highs = physical.min().row(0), physical.max().row(0)
    near: dict[pl.DataType, list[int]] = {}  # the columns whose values reach a day of a period, by type
    for k, (_name, dtype) in enumerate(columns):
        if _period_days(dtype, lows[k], highs[k]) is not None:
            near.setdefault(dtype, []).append(k)
    together = max(_TOGETHER // df.height, 1)  # columns at a time
    for dtype, places in near.items():
        for start in range(0, len(places), together):
            part = places[start : start + together]
            values = pl.concat([physical.get_column(f"c{k}") for k in part], rechunk=False).alias("value")
            if (found := _in_periods(values, dtype, min(lows[k] for k in part), max(highs[k] for k in part))) is None:
                continue
            rows, ends = found
            first = rows[0]
            k, row = part[first // df.height], first % df.height  # the column of the first value in a period, its row
            count = int(rows.is_between(first - row, first - row + df.height - 1).sum())  # the values of that column
            raise _InPeriod(columns[k][0], dtype, count, values[first], ends[0], advice, row)


def _leaf_types(dtype: pl.DataType) -> Iterator[pl.Datetime]:
    """The types of the date-times in a value of ``dtype``: itself, or those in its lists, arrays
    and records, at any depth."""
    if isinstance(dtype, pl.Datetime):
        yield dtype
    elif isinstance(dtype, (pl.List, pl.Array)):
        yield from _leaf_types(dtype.inner)
    elif isinstance(dtype, pl.Struct):
        for field in dtype.fields:
            yield from _leaf_types(field.dtype)


def _check_nested_columns(df: pl.DataFrame, nested: list[tuple[str, pl.DataType]], advice: str) -> None:
    """``check_zones`` for the columns ``nested`` of ``df``: lists, arrays and records with
    date-times of zones with periods. The lowest and the highest value of each kind in them come
    from one query; for the kinds whose values reach a day of a period, one more query tells
    whether a value is on a day on which a period starts, lasts or ends (``_zone_days``, as in
    ``_in_periods``). Only the columns with such a value are looked at further: for 4,000 columns
    of lists of 1,000 rows a look at each took 6 s, at all of them 0.1 s, or 0.5 s for values of
    many years (beside many periods, on none of their days)."""
    leaves = [(name, expr.to_physical(), leaf_type) for name, dtype in nested for expr, leaf_type in _leaf_exprs(col(name), dtype)]
    bounds = df.select(
        *(expr.min().alias(f"low{k}") for k, (_, expr, _) in enumerate(leaves)),
        *(expr.max().alias(f"high{k}") for k, (_, expr, _) in enumerate(leaves)),
    ).row(0)
    near = [k for k, (_, _, leaf_type) in enumerate(leaves) if _period_days(leaf_type, bounds[k], bounds[len(leaves) + k]) is not None]
    if not near:
        return
    days = []  # the highest kind of the days of each such kind's values (0 when none is on a day of a period)
    for k in near:
        _, expr, leaf_type = leaves[k]
        first, kinds = _zone_days(leaf_type.time_zone)
        day = expr // (_DAY_SECONDS * _PER_SECOND[leaf_type.time_unit]) - first  # toward the earlier day, as _in_periods
        days.append(pl.lit(kinds).gather(day.clip(0, kinds.len() - 1)).filter(day.is_between(0, kinds.len() - 1)).max().alias(f"d{k}"))
    on_days = {leaves[k][0] for k, kind in zip(near, df.select(days).row(0), strict=True) if kind}
    for name, dtype in nested:
        if name in on_days:
            _check_nested(df, name, dtype, advice)


def _leaf_exprs(expr: pl.Expr, dtype: pl.DataType) -> Iterator[tuple[pl.Expr, pl.Datetime]]:
    """The date-times of zones with periods in the values of ``dtype`` (``expr``): for each kind an
    expression of all of them, one after the other, and its type. The fields of records by their
    place, renamed (Polars reads a field's name like * as a pattern)."""
    if isinstance(dtype, pl.Datetime):
        if dtype.time_zone in _ZONE_PERIODS:
            yield expr, dtype
    elif isinstance(dtype, pl.List):
        yield from _leaf_exprs(expr.list.explode(), dtype.inner)
    elif isinstance(dtype, pl.Array):
        yield from _leaf_exprs(expr.arr.explode(), dtype.inner)
    elif isinstance(dtype, pl.Struct):
        fields = expr.struct.rename_fields([f"f{index}" for index in range(len(dtype.fields))])
        for index, field in enumerate(dtype.fields):
            yield from _leaf_exprs(fields.struct.field(f"f{index}"), field.dtype)


def _check_nested(df: pl.DataFrame, name: str, dtype: pl.DataType, advice: str) -> None:
    """``check_zones`` for the date-times of zones with periods in the column ``name`` of lists,
    arrays or records (``dtype``). The error's row is the row of the list or record (the import
    of a folder names the file of that row, see ``_in_file``)."""
    frame = df.select(pl.int_range(pl.len(), dtype=pl.Int64).alias("row"), col(name).alias("value"))
    for leaf, leaf_type in _leaves(frame, dtype):
        physical = leaf.get_column("value").to_physical()
        if (found := _in_periods(physical, leaf_type, physical.min(), physical.max())) is not None:
            rows, ends = found
            raise _InPeriod(name, leaf_type, rows.len(), physical[rows[0]], ends[0], advice, leaf.get_column("row")[rows[0]])


def _leaves(frame: pl.DataFrame, dtype: pl.DataType) -> Iterator[tuple[pl.DataFrame, pl.Datetime]]:
    """The date-times of zones with periods in the column "value" (of ``dtype``) of ``frame``, each
    kind in a frame of "row" and "value": the values of lists and arrays one a row, the fields of
    records by their place (Polars reads a field's name like * as a pattern)."""
    if isinstance(dtype, pl.Datetime):
        if dtype.time_zone in _ZONE_PERIODS:
            yield frame, dtype
    elif isinstance(dtype, pl.List):
        yield from _leaves(frame.explode("value"), dtype.inner)
    elif isinstance(dtype, pl.Array):
        yield from _leaves(frame.with_columns(col("value").arr.to_list()).explode("value"), dtype.inner)
    elif isinstance(dtype, pl.Struct):
        fields = frame.get_column("value").struct.unnest()
        for index, field in enumerate(dtype.fields):
            if any(leaf.time_zone in _ZONE_PERIODS for leaf in _leaf_types(field.dtype)):
                yield from _leaves(pl.DataFrame([frame.get_column("row"), fields.to_series(index).alias("value")]), field.dtype)


_TOGETHER = 1_000_000  # values that check_zones looks at together
_NARROW = 50  # columns whose types check_zones looks at itself (a selector costs more for fewer)
_ZONED = cs.datetime(time_zone=sorted(_ZONE_PERIODS))  # the date-times of the zones with periods, in each unit
_CHUNK_ROWS = 10_000  # fewer rows a chunk on average (Filter rows gives 16, Append one a part): check_zones puts them together
_CHUNK_BYTES = 256 * 2**20  # of such columns at most: a copy of more costs more memory than the time it saves
_TYPED_MARGIN = 2 * 3600  # of a compared local time (see typed_period_problem)


def _period_days(dtype: pl.Datetime, low: int | None, high: int | None) -> tuple[int, pl.Series, int, int] | None:
    """For values of ``dtype`` (a zone with periods) from ``low`` to ``high`` (physical): None when
    they are all before or after the periods, or when no period starts, ends or lasts on their days;
    else ``_zone_days`` and the first and the last place of their days in it."""
    ends, per_second = _zone_ends(dtype.time_zone), _PER_SECOND[dtype.time_unit]
    if low is None or high is None or high // per_second < ends[0] or low // per_second >= ends[-1]:
        return None
    first, kinds = _zone_days(dtype.time_zone)  # the days from the first (in days since 1970)
    per_day = _DAY_SECONDS * per_second
    low_day, high_day = max(low // per_day - first, 0), min(high // per_day - first, kinds.len() - 1)
    if not kinds.slice(low_day, high_day - low_day + 1).max():  # no period within the days of the values
        return None
    return first, kinds, low_day, high_day


def _in_periods(physical: pl.Series, dtype: pl.Datetime, low: int | None, high: int | None) -> tuple[pl.Series, pl.Series] | None:
    """The physical values of date-times of ``dtype`` (a zone with periods, a fixed name) that are in
    a period: their rows, and for each the place of the period's end in ``_zone_ends``; None if
    there are none. Quick for values whose days have no period, told by the lowest and the highest
    (``low`` and ``high``, see ``_period_days``). Else each value's day tells whether it is outside
    them, and only the values of the other days are looked at to the second (a million values took
    30 ms to the second, 6 ms by their days)."""
    if (days := _period_days(dtype, low, high)) is None:
        return None
    first, kinds, low_day, high_day = days
    per_second = _PER_SECOND[dtype.time_unit]
    per_day = _DAY_SECONDS * per_second
    day = physical // per_day - first  # the day of each value (toward the earlier one); empty for an empty value
    if low_day != low // per_day - first or high_day != high // per_day - first:  # some values are on days without a kind
        maybe = day.is_between(0, kinds.len() - 1) & (kinds.gather(day.clip(0, kinds.len() - 1)) > 0)
    else:
        maybe = kinds.gather(day) > 0
    if not maybe.any():
        return None
    rows = maybe.arg_true()  # not those of empty values
    seconds = physical.gather(rows) // per_second  # the second each of them is in (toward the earlier one)
    places = pl.Series("ends", _zone_ends(dtype.time_zone), dtype=pl.Int64).search_sorted(seconds, side="right")
    inside = (places % 2) == 1
    if not inside.any():
        return None
    return rows.filter(inside), places.filter(inside)


class _InPeriod(OutsideRange):
    """The OutsideRange of ``check_zone_periods``: ``count`` values of the column ``name`` (of
    ``dtype``) are in a period, the first of them ``example`` (physical) in the row ``row``, in the
    period that ends at ``_zone_ends[place]``; ``advice``: what to do. ``file``: the file of the
    value (see ``_in_file``). For a zone whose formulas have older rules too, an advice that names
    UTC says so, and puts date-times without a time zone first where they do as well."""

    def __init__(
        self, name: str | None, dtype: pl.Datetime, count: int, example: int, place: int, advice: str, row: int, file: str | None = None
    ) -> None:
        shown = advice
        if dtype.time_zone in _OLD_IN_FORMULAS:
            shown = _LOCAL_FIRST.get(advice) or (advice + _FORMULAS_TOO if advice in _NAMES_UTC else advice)
        values = f"{count:,} value{'s are' if count != 1 else ' is'}"
        source = f" from {file}" if file is not None else ""
        super().__init__(
            f"{_subject(name)}Tafl's rules of the time zone {dtype.time_zone} are older than its current rules, and give "
            f"other local times in some periods. {values} in such a period, e.g. {text_of(example, dtype)} in UTC{source} "
            f"(the period from {_period(_zone_ends(dtype.time_zone), place)}). {shown}"
        )
        self.name, self.dtype, self.count, self.example, self.place, self.advice, self.row = name, dtype, count, example, place, advice, row


def _in_file(error: _InPeriod, parts: Sequence[tuple[Any, Any, pl.DataFrame]]) -> _InPeriod:
    """``error`` for the data of several files put together (see ``check_frame``), with the file of
    the value that it names. When that file has the column without a time zone, putting the files
    together made its values (dates, or date-times without a zone) local times of the zone of the
    other files, by Tafl's older rules: then the advice is for all the files."""
    total = 0
    ends = [total := total + frame.height for _, _, frame in parts]  # the end of the rows of each file
    path, _sheet, frame = parts[bisect.bisect_right(ends, error.row)]
    own = frame.schema.get(error.name)  # the column's type in that file (lists and records: the date-times in them)
    zoned = own is not None and any(leaf.time_zone is not None for leaf in _leaf_types(own))
    advice = error.advice if zoned else _ZONE_FILES
    return _InPeriod(error.name, error.dtype, error.count, error.example, error.place, advice, error.row, PurePath(path).name)


def typed_period_problem(
    text: str, zone: str | None, moment: int, column: str | None = None, *, compared: bool = False
) -> str | None:
    """For a typed date-time whose moment is ``moment`` (microseconds since 1970 in UTC) in a column
    with the time zone ``zone`` (named when ``column`` is given): the message when it is in a
    period of ``check_zone_periods``, else None. A typed local time there is read by Tafl's older
    rules: its moment may be another one.

    ``compared``: a typed local time that is only compared with the column's values (Filter rows,
    Find), not written: None also when it is in a period, but two hours or more from both of its
    ends. No value of the column is in that period (every step stops at one, see ``check_zones``),
    and read by the current rules the local time is a moment in that period too, as both rules
    differ by an hour at most there (tests/test_zone_periods.py): each value is before both moments
    or after both, and the same rows match. Two hours: a local time that the current rules skip
    (2026-03-29 03:30 in Europe/Chisinau) is no moment by them, and Tafl's rules read each such
    time within two hours of an end. Outside the periods both rules read a local time as the same
    moment. Near every period tests/plugins/test_rows.py compares the rows of both rules. A typed
    moment (now, today by the current rules, a date-time parameter, one with a time zone) is
    compared exactly anyway: it needn't be checked; written, it stops in a period too."""
    if zone not in _ZONE_PERIODS:
        return None
    ends = _zone_ends(zone)
    second = moment // 1_000_000
    place = bisect.bisect_right(ends, second)
    if place % 2 == 0:  # outside the periods
        return None
    if compared and ends[place - 1] + _TYPED_MARGIN <= second < ends[place] - _TYPED_MARGIN:
        return None
    where = f" (column '{column}')" if column is not None else ""
    return (
        f"'{_short(text.strip())}'{where} is in a period in which Tafl's rules of the time zone {zone} are older than "
        f"its current rules and give other local times: from {_period(ends, place)}. {ZONE_STEP}"
    )


def _period(ends: tuple[int, ...], place: int) -> str:
    """The period that ends at ``ends[place]`` (in seconds) as text: 2026-11-01 09:00:00 to
    2027-03-14 10:00:00 in UTC."""
    start, end = (text_of(ends[k] * 1_000_000, pl.Datetime("us")) for k in (place - 1, place))
    return f"{start} to {end} in UTC"


# --- decimal numbers ---------------------------------------------------------------------------------


# The exponent at the end of a number's text: the digits before it are the number's own. Python reads it with
# re.ASCII, so that its \s takes fewer characters than the query's (without it, also \x1c to \x1f): an exponent
# that Python finds, the query finds too.
_EXPONENT = re.compile(r"[eE][+-]?[0-9]+\s*$", re.ASCII)


def floats_outside(texts: pl.Series, numbers: pl.Series) -> pl.Series:
    """For numbers read from text: True where the decimal number of a text written with digits
    is infinite (beyond 1.7976931348623157e308), or nearer to 0 than 2.2250738585072014e-308 while
    the number as it is read has a digit other than 0 before its exponent (1e-400 becomes 0; 0e5 €
    is 0). The words nan, inf and infinity are what they say. The mask is named "outside": a Series
    method reads a name like ^a.*$ as a pattern."""
    numbers = numbers.alias("number").cast(pl.Float64)
    outside = pl.repeat(False, numbers.len(), eager=True).alias("outside")
    # only an infinite number, 0 or one below the smallest can be one: the texts of those are looked at
    rows = (numbers.is_infinite() | (numbers.abs() < FLOAT_SMALLEST)).fill_null(False).arg_true()
    if not rows.len():
        return outside
    frame = pl.DataFrame([texts.alias("text").cast(pl.String).gather(rows), numbers.gather(rows)])
    mantissa = pl.col("text").str.replace(_EXPONENT.pattern, "")
    big = pl.col("number").is_infinite() & pl.col("text").str.contains("[0-9]")
    small = (pl.col("number").abs() < FLOAT_SMALLEST) & mantissa.str.contains("[1-9]")
    found = frame.select((big | small).fill_null(False)).to_series()
    # a 0 with a digit 1-9 before the end of its text: 1e-400, or one whose exponent is followed by more (0e5 €, 0e5-,
    # 0e1 1), which the number is read without. Only those are read again, as the number is read: 0e5 € is 0
    again = (found & (frame["number"] == 0)).arg_true()
    if again.len():
        from .dtypes import plain_numbers

        plain = plain_numbers(frame["text"].gather(again)).str.replace(_EXPONENT.pattern, "")
        found = found.scatter(again, plain.str.contains("[1-9]").fill_null(False))
    return outside.scatter(rows, found)


def typed_float_problem(
    text: str, number: float | None, column: str | None, plain: str | None = None, dtype: pl.DataType = pl.Float64
) -> str | None:
    """For one number typed in a setting (``number``: its decimal number) for the column
    ``column`` (None: no column): the message when it is beyond decimal numbers, else None.
    Only a number that its decimal number can't hold (1e400, 1e-400, 4e-320) needs the rules of
    ``floats_outside`` (a query): the others are told by their decimal number and their digits in
    Python, as those rules tell them. A step can read thousands of values: 0 took a query each.
    ``plain``: the number as ``dtypes.parse_typed_numbers`` read it with the other values of a step
    (without spaces and currency signs): a 0 is told by it, 0e5 € and 0e5- too; None: by the text.
    ``dtype``: the column's type, Float32 for decimal numbers of 32 bits (``FLOAT32_LARGEST``,
    ``FLOAT32_SMALLEST``): before, 3.5e38 became infinity there and 1e-46 became 0, without a message."""
    if number is None or number != number:  # no number; nan is what it says
        return None
    if dtype == pl.Float32 and number != 0 and abs(number) != float("inf"):  # 0, 1e-400, 1e400, inf: as below
        value = _float32(number)
        return None if FLOAT32_SMALLEST <= abs(value) < float("inf") else float_problem(text.strip(), value, column, dtype=dtype)
    if FLOAT_SMALLEST <= abs(number) < float("inf"):  # by far the most
        return None
    digits = text if plain is None else plain
    if number == 0 and not re.search("[1-9]", _EXPONENT.sub("", digits, count=1)):  # 0, -0, 0,00, 0e5 (not 1e-400)
        return None
    if abs(number) == float("inf") and not re.search("[0-9]", text):  # the words inf and infinity
        return None
    if not floats_outside(pl.Series([text]), pl.Series([number], dtype=pl.Float64))[0]:
        return None
    return float_problem(text.strip(), number, column, dtype=dtype)


def _float32(number: float) -> float:
    """The decimal number of 32 bits nearest to ``number``, as Polars makes it: infinite beyond them."""
    try:
        return struct.unpack("<f", struct.pack("<f", number))[0]
    except OverflowError:  # a finite number beyond them
        return float("inf") if number > 0 else float("-inf")


def _float32_text(value: float) -> str:
    """The shortest text of the decimal number of 32 bits ``value`` that is read back as it, as the
    grid shows such a number (0.1 for 0.10000000149011612): 9 digits are always enough."""
    for digits in range(1, 10):
        text = f"{value:.{digits}g}"
        if _float32(float(text)) == value:
            return text
    return repr(value)


def float_problem(text: str, number: float, column: str | None, count: int = 1, dtype: pl.DataType = pl.Float64) -> str:
    """The message for numbers beyond decimal numbers: ``text`` the first, ``count`` of them;
    ``dtype``: Float32 for decimal numbers of 32 bits (their own limits)."""
    what = f"'{_short(text)}'" if count == 1 else f"{count:,} values, e.g. '{_short(text)}',"
    verb = "is" if count == 1 else "are"
    where = f" (column '{column}')" if column is not None else ""
    if dtype == pl.Float32:  # the limits as such a number shows them, so that each can be typed as it is named
        kind, kinds = "decimal number of 32 bits", "decimal numbers of 32 bits"
        largest, smallest = _float32_text(FLOAT32_LARGEST), _float32_text(FLOAT32_SMALLEST)
    else:
        kind, kinds, largest, smallest = "decimal number", "decimal numbers", repr(FLOAT_LARGEST), repr(FLOAT_SMALLEST)
    if number != number or abs(number) == float("inf"):
        return f"{what} {verb} too big for a {kind}{where}: {kinds} reach up to {largest}"
    return f"{what} {verb} too close to 0 for a {kind}{where}: a value other than 0 needs to be at least {smallest}"


def typed_digits_problem(
    text: str,
    number: float | None,
    column: str | None,
    decimal: str | None = None,
    plain: str | None = None,
    dtype: pl.DataType = pl.Float64,
) -> str | None:
    """For one number typed in a setting that is compared with (or written into) the column
    ``column`` of decimal numbers (None: a value of its own): the message when its decimal number
    ``number`` doesn't keep its digits (a decimal number keeps about 15), else None. ``decimal``:
    its decimal separator (None: as ``dtypes.decimal_separator`` reads it, only when needed).
    ``plain``: the number as ``dtypes.parse_typed_numbers`` read it with the other values of a step;
    None: it is read here, a query for each value (4,000 numbers of 16 digits took 9 s). ``dtype``:
    Float32 for a column of decimal numbers of 32 bits, which keep about 7 digits (before, 16777217
    became 16777216 there without a message)."""
    from .dtypes import decimal_separator, plain_numbers, text_expr

    if number is None or number != number or abs(number) == float("inf"):
        return None
    if sum(character.isdigit() for character in text) <= _KEPT_DIGITS[dtype]:  # each such number keeps its digits
        return None
    if plain is None:
        plain = plain_numbers(pl.Series([text.strip()]), decimal or decimal_separator(text))[0]
    # the digits as typed, and those of the shortest text of its decimal number (1.7976931348623157e308 keeps them)
    kept = _float32_text(_float32(number)) if dtype == pl.Float32 else repr(number)
    try:
        if plain is None or Decimal(plain) == Decimal(kept):
            return None
    except ArithmeticError:  # no number after all
        return None
    shown = pl.select(text_expr(pl.lit(number, dtype=dtype), dtype)).item()  # as the grid shows it
    kind, digits = ("a decimal number of 32 bits", 7) if dtype == pl.Float32 else ("a decimal number", 15)
    where = f"in column '{column}' " if column is not None else ""
    return f"'{_short(text.strip())}' has more digits than {kind} keeps (about {digits}), so {where}it would be {_short(shown)}"


# --- exact decimals -------------------------------------------------------------------------------------


_ROUNDING = Context(prec=4 * DECIMAL_DIGITS, rounding=ROUND_HALF_UP)


def too_many_digits(number: Decimal | str | None) -> bool:
    """Whether a typed number has more digits than Tafl takes in (``TYPED_DIGITS`` before the
    decimal separator or after it, written out), told by its exponent without writing them: a
    Decimal, or a number as it is read (``dtypes.parse_typed_numbers``: 1234.5, -1e5). False for
    anything else (no number, NaN, infinity)."""
    if not isinstance(number, Decimal):
        try:
            number = Decimal(number)
        except (ArithmeticError, TypeError, ValueError):
            return False
    if not number.is_finite():
        return False
    _, digits, exponent = number.as_tuple()
    whole = 1 if digits == (0,) else len(digits) + exponent  # 0 is written 0 with any exponent
    return whole > TYPED_DIGITS or -exponent > TYPED_DIGITS


def typed_too_long(text: str, column: str | None = None) -> str:
    """The message for a typed number of more digits than Tafl takes in (``TYPED_DIGITS``)."""
    where = f" (column '{column}')" if column is not None else ""
    return (
        f"'{_short(text.strip())}' has more digits than Tafl takes in{where}: a typed number has at most "
        f"{TYPED_DIGITS:,} before the decimal separator and {TYPED_DIGITS:,} after it"
    )


def round_decimals(values: Sequence[Decimal | None], places: int) -> tuple[list[Decimal | None], int]:
    """``values`` rounded half away from zero to ``places`` decimal places, and how many of them
    changed."""
    quantum = Decimal(1).scaleb(-places)
    out, changed = [], 0
    for value in values:
        if value is None:
            out.append(None)
            continue
        rounded = value.quantize(quantum, context=_ROUNDING)
        changed += rounded != value
        out.append(rounded)
    return out, changed


class _Import(NamedTuple):
    cut: bool
    warn: Callable[[str], None] | None


_importing: contextvars.ContextVar[_Import | None] = contextvars.ContextVar("_importing", default=None)


@contextlib.contextmanager
def importing(params: Any, warn: Callable[[str], None] | None = None) -> Iterator[None]:
    """Within it, an import step with the setting ``OUTSIDE`` (``params``, its settings) reads
    its data: exact decimals of more than 38 digits (``fit_decimals``, as ``make_series`` gives
    them) are rounded when it says to cut them, and ``warn`` is told; else they stop the step with
    an error that tells to cut."""
    token = _importing.set(_Import(cutting(params), warn))
    try:
        yield
    finally:
        _importing.reset(token)


def fit_decimals(name: str, values: list[Decimal | None]) -> tuple[list[Decimal | None], int]:
    """Exact decimals that come in (Python's Decimal, finite), and the decimal places they
    get: as they are when they fit into 38 digits with the most decimal places among them; else
    rounded to as many decimal places as fit beside the longest whole part, in an import step that
    cuts them (``importing``, with a warning); else an OutsideRange, which tells to cut within an
    import step that can. A whole part of more than 38 digits always stops. A value that the
    rounding makes one whole digit longer (9…9.95 to 10…0.0) gets one decimal place fewer; with
    none left (38 nines and a half) it stops as a whole part beyond them. Values that would only
    lose zeros at the end of their scale (1.1200000000) come in as they are, without a word."""
    whole = places = 0
    for value in values:
        if value is not None:
            _, digits, exponent = value.as_tuple()
            whole, places = max(whole, len(digits) + exponent), max(places, -exponent)
    if whole + places <= DECIMAL_DIGITS:
        return values, places
    state = _importing.get()
    if whole > DECIMAL_DIGITS:
        long = [v for v in values if v is not None and len(v.as_tuple().digits) + v.as_tuple().exponent > DECIMAL_DIGITS]
        raise OutsideRange(decimals_message(name, format(max(long, key=abs), "f"), len(long), cuttable=False))
    fitted = DECIMAL_DIGITS - max(whole, 0)
    rounded, changed = round_decimals(values, fitted)
    if _whole_digits(rounded) > whole:  # rounded up into one more whole digit (9.95 to 10.0): one place fewer
        fitted -= 1
        if fitted < 0:  # 38 nines and a half: rounded, a whole part of 39 digits
            carried = [v for v, r in zip(values, rounded, strict=True) if r is not None and _whole_digits([r]) > whole]
            raise OutsideRange(decimals_message(name, format(carried[0], "f"), len(carried), cuttable=False, rounded_up=True))
        rounded, changed = round_decimals(values, fitted)
    if not changed:  # only zeros at the end of their scale went (decimal(40, 10), 29 whole digits): no value changed
        return rounded, fitted
    if state is None or not state.cut:
        example = next(v for v, r in zip(values, rounded, strict=True) if v is not None and v != r)
        message = decimals_message(name, format(example, "f"), changed, cuttable=state is not None, places=fitted)
        raise OutsideRange(message, remedy=CUT if state is not None else None)
    if state.warn is not None and changed:
        state.warn(rounded_message(name, changed, fitted))
    return rounded, fitted


def _whole_digits(values: Sequence[Decimal | None]) -> int:
    """The most digits before the decimal point among ``values`` (0 for 0.5)."""
    most = 0
    for value in values:
        if value is not None and value:
            _, digits, exponent = value.as_tuple()
            most = max(most, len(digits) + exponent)
    return most


def decimals_message(
    name: str, example: Any, count: int, *, cuttable: bool | None = None, places: int | None = None, rounded_up: bool = False
) -> str:
    """The message for exact decimals beyond 38 digits, with an example and how many values
    are beyond. ``places``: the decimal places that fit beside the longest whole part of the
    column, which ``count`` values have more of; None for whole parts of more than 38 digits.
    ``rounded_up`` (with ``places`` None): the values have 38 digits before the decimal point,
    which become 39 when they are rounded to a whole number (38 nines and a half).
    ``cuttable``: whether the step's setting can round them (None: say nothing of it)."""
    shown = str(example)
    shown = shown if len(shown) <= 60 else shown[:59] + "…"
    values = f"{count:,} value{'s have' if count != 1 else ' has'}"
    them = "it" if count == 1 else "them"
    if places is None and rounded_up:
        return (
            f"Column “{name}”: an exact decimal holds 38 digits, which Tafl takes in, and {values} {DECIMAL_DIGITS} digits "
            f"before the decimal point, which become {DECIMAL_DIGITS + 1} when {'it is' if count == 1 else 'they are'} "
            f"rounded to a whole number: e.g. {shown}. No number of decimal places makes {them} fit"
        )
    if places is None:
        return (
            f"Column “{name}”: an exact decimal holds 38 digits, which Tafl takes in, and {values} more before the decimal "
            f"point: e.g. {shown}. No number of decimal places makes {them} fit"
        )
    message = (
        f"Column “{name}”: an exact decimal holds 38 digits, which Tafl takes in, decimal places included; beside the "
        f"column's longest whole part, {places} decimal place{'s fit' if places != 1 else ' fits'}, and {values} more: e.g. {shown}"
    )
    if cuttable:
        plural = "s" if places != 1 else ""
        message += f". The step's setting “Values outside Tafl's ranges” can round them to {places} decimal place{plural}"
    return message


def rounded_message(name: str, count: int, places: int) -> str:
    """The warning when exact decimals were rounded to fit into 38 digits."""
    values = f"{count:,} value{'s' if count != 1 else ''} of [{name}] {'were' if count != 1 else 'was'}"
    return f"{values} rounded to {places} decimal place{'s' if places != 1 else ''}, to fit into the 38 digits of an exact decimal"


def literal_digits(text: str) -> int:
    """The digits of a number as a formula writes it (without an exponent), as DuckDB counts them
    for an exact decimal: those of its whole part without the zeros in front, and all its decimal
    places."""
    whole, _, places = text.replace("_", "").partition(".")
    return len(whole.lstrip("0")) + len(places)


# --- column names -------------------------------------------------------------------------------------


def name_problem(name: str) -> str | None:
    """Why a column can't have this name, or None."""
    if len(name) > NAME_CHARACTERS:
        return f"it has {len(name):,} characters, and a column's name can have at most {NAME_CHARACTERS:,}"
    found = _CONTROL.search(name)
    if found:
        return (
            f"it holds the control character U+{ord(found.group()):04X}, and a column's name can hold no control "
            "characters other than tabs and line breaks"
        )
    return None


def shown_name(name: str) -> str:
    """A column's name for a message, on one line: the control characters of ASCII as their pictures
    (␀), the other line breaks as ␤ (see _SHOWN_CONTROL), a long one cut."""
    shown = name if len(name) <= 60 else name[:59] + "…"
    return shown.translate(_SHOWN_CONTROL)


def check_names(names: Sequence[str], *, what: str = "Column") -> None:
    """An OutsideRange for the first name that a column can't have. Quick: one look at all of
    them first."""
    if not any(len(name) > NAME_CHARACTERS for name in names) and not _CONTROL.search("".join(names)):
        return
    for number, name in enumerate(names, start=1):
        if (problem := name_problem(name)) is not None:
            raise OutsideRange(f"{what} {number:,} (“{shown_name(name)}”) can't be used: {problem}")


# --- sizes --------------------------------------------------------------------------------------------------


def check_count(count: int, most: int, what: str, step: str) -> None:
    """A step with more than ``most`` of ``what`` (formulas, conditions) stops before its work
    starts."""
    if count > most:
        raise OutsideRange(f"{step} has {count:,} {what}, more than the {most:,} that one step takes: {SPLIT}")
