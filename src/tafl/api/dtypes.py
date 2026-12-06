"""Detecting, parsing and formatting values: numbers, dates, booleans.

The app uses Excel-style format codes everywhere (``dd.mm.yyyy hh:mm:ss``, ``#,##0.00``).
``to_strftime`` converts date codes for Polars; formats containing ``%`` are strftime already.
Month and day names (``mmm``, ``mmmm``, ``ddd``, ``dddd``) are English. Two-digit years are
read like in Excel: 00-29 are 2000-2029, 30-99 are 1930-1999.

Standard column types in the app: Int64, Float64, String, Date, Datetime, Boolean.
"""

from __future__ import annotations

import datetime as dt
import functools
import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Context, Decimal

import polars as pl

from .errors import ActionError
from .names import col
from .ranges import DECIMAL_DIGITS, OutsideRange, date_outside, dates_outside, too_many_digits, typed_too_long

TRUE_WORDS = frozenset({"true", "yes", "y", "ja", "j", "wahr", "x", "1"})
FALSE_WORDS = frozenset({"false", "no", "n", "nein", "falsch", "0"})

_INTEGER = r"^[+-]?(0|[1-9][0-9]{0,18})$"
_LEADING_ZERO = r"^[+-]?0[0-9]+$"  # "01067": an ID or postal code, not the number 1067
_VALUE = pl.col("value")  # see _apply
_PLAIN_NUMBER = r"^[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)$"  # after _number_text
# Thousands separators come after 1 to 3 digits that don't start with 0: 0.500 is not 500.
_NUMBER = {
    ",": r"^[+-]?([0-9]+|[1-9][0-9]{0,2}(\.[0-9]{3})+)(,[0-9]+)?$",
    ".": r"^[+-]?([0-9]+|[1-9][0-9]{0,2}(,[0-9]{3})+)(\.[0-9]+)?$",
}
_GROUPED = {
    ",": r"^[+-]?[1-9][0-9]{0,2}(\.[0-9]{3})+(,[0-9]*)?$",
    ".": r"^[+-]?[1-9][0-9]{0,2}(,[0-9]{3})+(\.[0-9]*)?$",
}
_SPACES = r"[   ]"
_CURRENCY = "€$£"

# (strftime format, regex every value must match first). The regex keeps e.g. "01.02.25" from
# being read as the year 25 by "%Y".
_DATE_PATTERNS = (
    ("%Y-%m-%d", r"^[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}$"),
    ("%d.%m.%Y", r"^[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{4}$"),
    ("%d.%m.%y", r"^[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{2}$"),
    ("%Y/%m/%d", r"^[0-9]{4}/[0-9]{1,2}/[0-9]{1,2}$"),
)
_DATETIME_PATTERNS = (
    ("%Y-%m-%d %H:%M:%S%.f", r"^[0-9]{4}-[0-9]{1,2}-[0-9]{1,2} [0-9]{1,2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?$"),
    ("%Y-%m-%dT%H:%M:%S%.f", r"^[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}T[0-9]{1,2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?$"),
    ("%Y-%m-%d %H:%M", r"^[0-9]{4}-[0-9]{1,2}-[0-9]{1,2} [0-9]{1,2}:[0-9]{2}$"),
    ("%d.%m.%Y %H:%M:%S", r"^[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{4} [0-9]{1,2}:[0-9]{2}:[0-9]{2}$"),
    ("%d.%m.%Y %H:%M", r"^[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{4} [0-9]{1,2}:[0-9]{2}$"),
    ("%d.%m.%y %H:%M:%S", r"^[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{2} [0-9]{1,2}:[0-9]{2}:[0-9]{2}$"),
    ("%d.%m.%y %H:%M", r"^[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{2} [0-9]{1,2}:[0-9]{2}$"),
)

# Excel's day numbers: 1 is 1900-01-01, 59 is 1900-02-28, 60 the day 1900-02-29 that Excel counts but
# that doesn't exist, and 61 is 1900-03-01. So the days before 60 count from 1899-12-31 (0 is Excel's
# 1900-01-00, lower numbers go on backwards), the days from 61 on from 1899-12-30, as the Export to
# Excel file step writes them.
_EXCEL_EPOCH = dt.datetime(1899, 12, 30)
_EARLY_EPOCH = dt.datetime(1899, 12, 31)
_DAY_60 = (60 * 86_400_000, 61 * 86_400_000)  # in milliseconds
# The day numbers of the dates that the app shows: the years 1 to 9999 (2958465 is 31.12.9999)
_FIRST_DAY = (dt.datetime(1, 1, 1) - _EARLY_EPOCH).days
_LAST_DAY = (dt.datetime(9999, 12, 31) - _EXCEL_EPOCH).days
# The expressions of excel_serial_to_datetime, built once (4,000 columns took 1 s more with them built
# for each one). They read the day numbers from the column "days".
_DAY_MS = (pl.col("days") * 86_400_000).round(0)  # to the millisecond, as Excel shows them
_DAYS_INSIDE = _DAY_MS.is_between(_FIRST_DAY * 86_400_000, (_LAST_DAY + 1) * 86_400_000, closed="left")  # not NaN or inf
_LATER_DAYS = pl.lit(_EXCEL_EPOCH) + pl.duration(milliseconds=pl.when(_DAYS_INSIDE).then(_DAY_MS).cast(pl.Int64))
_EARLY_DAY = (_DAY_MS < _DAY_60[0]).cast(pl.Int64) * 86_400_000  # the days before 60: one day more, from 1899-12-31
_ALL_DAYS = pl.lit(_EXCEL_EPOCH) + pl.duration(milliseconds=pl.when(_DAYS_INSIDE).then(_DAY_MS + _EARLY_DAY).cast(pl.Int64))
_ON_DAY_60 = _DAY_MS.is_between(*_DAY_60, closed="left")
# Quoted text ("Uhr") and backslash escapes are literal, like in Excel formats.
_DATE_TOKEN = re.compile(r'(?i)"[^"]*"|\\.|am/pm|y+|m+|d+|h+|s+|[.,]0+|.', re.S)
# Number formats: also _x (a space as wide as x), *x (fill with x) and [...] (color, currency).
_NUMBER_TOKEN = re.compile(r'"[^"]*"|\\.|_.|\*.|\[[^\]]*\]|[eE][+-]|.', re.S)
_COLORS = re.compile(r"(?i)black|blue|cyan|green|magenta|red|white|yellow|colou?r ?[0-9]+")
_DECIMAL_CONTEXT = Context(prec=400, rounding=ROUND_HALF_UP)  # room for every float's digits
_INFINITE = (float("inf"), float("-inf"))
# Letters that don't take their base letter apart in Unicode (NFKD): how they sort.
_FOLD = {"ß": "ss", "æ": "ae", "œ": "oe", "ø": "o", "đ": "d", "ð": "d", "ł": "l", "þ": "th", "ı": "i"}
# The Latin letters with accents and the combining accents: their sort keys are worked out once.
_LATIN = ((0x80, 0x250), (0x300, 0x370), (0x1E00, 0x1F00))
_SAMPLE = 10_000  # values that tell whether a column has many repeated values


# --- date formats ----------------------------------------------------------------------------


def to_strftime(fmt: str) -> str:
    """Convert an Excel-style date format (``dd.mm.yyyy hh:mm:ss``) to strftime codes.

    ``m``/``mm`` mean minutes right after an hour code or right before a seconds code, otherwise
    month (the Excel rule). Formats that already contain ``%`` are returned unchanged.
    """
    if "%" in fmt:
        return fmt
    tokens = _DATE_TOKEN.findall(fmt)
    kinds = [_token_kind(t) for t in tokens]
    twelve_hour = "ampm" in kinds
    out = []
    for i, (token, kind) in enumerate(zip(tokens, kinds)):
        n = len(token)
        if kind == "y":
            out.append("%Y" if n > 2 else "%y")
        elif kind == "m":
            before = next((k for k in reversed(kinds[:i]) if k), None)
            after = next((k for k in kinds[i + 1 :] if k), None)
            if n <= 2 and (before == "h" or after == "s"):
                out.append("%M")
            else:
                out.append({1: "%-m", 2: "%m", 3: "%b"}.get(n, "%B"))
        elif kind == "d":
            out.append({1: "%-d", 2: "%d", 3: "%a"}.get(n, "%A"))
        elif kind == "h":
            code = "I" if twelve_hour else "H"
            out.append(f"%{code}" if n > 1 else f"%-{code}")
        elif kind == "s":
            out.append("%S")
        elif kind == "ampm":
            out.append("%p")
        elif kind == "fraction" and token.startswith(","):  # ss,000 (as German Excel writes it): the digits after a comma
            out.append(f",%{n - 1}f")
        elif kind == "fraction":
            out.append(f"%.{n - 1}f")
        elif token.startswith('"') and token.endswith('"') and n >= 2:
            out.append(token[1:-1])
        elif token.startswith("\\") and n == 2:
            out.append(token[1])
        else:
            out.append(token)
    return "".join(out)


def _token_kind(token: str) -> str | None:
    lower = token.lower()
    if lower.startswith(('"', "\\")):
        return None
    if lower == "am/pm":
        return "ampm"
    if lower[0] in "ymdhs" and len(set(lower)) == 1:
        return lower[0]
    if token.startswith((".", ",")) and len(token) > 1 and set(token[1:]) == {"0"}:
        return "fraction"
    return None


def letters_without_codes(fmt: str) -> list[str]:
    """The letters of a date format (Excel's codes, see ``to_strftime``) that are no codes, each
    once: TT.MM.JJJJ (another language's codes) has T and J, which would be written as they are
    (TT.01.JJJJ), and so have letters of other scripts (yyyy年mm月dd日, dd.mm.yyyy г.). Text in
    quotes ("Uhr") or after a backslash, and a T or t right between a date and a time
    (yyyy-mm-ddThh:mm:ss, as ISO writes it), are no such letters; a format of strftime's codes
    (with %) has none."""
    if "%" in fmt:
        return []
    tokens = _DATE_TOKEN.findall(fmt)
    kinds = [_token_kind(t) for t in tokens]
    found: list[str] = []
    for i, token in enumerate(tokens):
        if kinds[i] is not None or len(token) != 1 or not token.isalpha() or token in found:
            continue
        if token in "Tt" and 0 < i < len(tokens) - 1 and kinds[i - 1] in ("y", "m", "d") and kinds[i + 1] == "h":
            continue  # not the T of JJJJ-MM-TT hh:mm; ISO 8601 (RFC 3339) allows a t too
        found.append(token)
    return found


# Two date-times that differ in every part that a date format writes, also in AM/PM, the weekday and
# the quarter (%q); both in winter time, so that a zone's name alone (%Z) writes no part of a date
_FORMAT_SAMPLES = pl.Series(["2001-02-03 04:05:06.789012", "2002-11-04 17:16:17.891234"]).str.to_datetime("%Y-%m-%d %H:%M:%S%.f")


def format_problem(fmt: str, dates: bool = False) -> str | None:
    """Why the date format ``fmt`` writes wrong text for date-times, or with ``dates`` for dates
    (at midnight where it has a time): "writes no part of a date" for a format without a code for
    a part of a date or time (General, 00000, 0.00), "has letters that are no codes: T, J" (see
    ``letters_without_codes``), and "writes no part of a date" for one that writes the same text
    for two different values (hh:mm for dates). None when it writes them, or when Polars can't
    write them with it at all (the callers say that)."""
    code = to_strftime(fmt)
    parts = (part.lstrip("-_0^#")[:1] for part in code.replace("%%", "").split("%")[1:])  # %% is a % sign
    # %f and %.3f: a fraction of a second alone; %+ is the whole date-time with its offset (ISO 8601)
    if not any((letter.isalpha() and letter != "f") or letter == "+" for letter in parts):
        return "writes no part of a date"
    if letters := letters_without_codes(fmt):
        return f"has letters that are no codes: {', '.join(letters)}"
    samples = _FORMAT_SAMPLES.dt.date() if dates else _FORMAT_SAMPLES
    try:
        texts = samples.dt.strftime(code).to_list()
    except pl.exceptions.ComputeError:
        try:  # dates with a time: at midnight
            texts = _FORMAT_SAMPLES.dt.truncate("1d").dt.strftime(code).to_list() if dates else None
        except pl.exceptions.ComputeError:
            texts = None
    return "writes no part of a date" if texts is not None and texts[0] == texts[1] else None


# --- parsing ---------------------------------------------------------------------------------


def number_expr(expr: pl.Expr, decimal: str = ",") -> pl.Expr:
    """Text -> Float64 expression. Ignores spaces, currency signs and thousands separators,
    understands a trailing minus (``123,45-``). Anything else becomes empty."""
    return _number_text(expr, decimal).cast(pl.Float64, strict=False)


def parse_numbers(s: pl.Series, decimal: str = ",") -> pl.Series:
    """Text -> Float64 (see ``number_expr``)."""
    return _apply_once(s, number_expr(_VALUE, decimal))


def parse_decimal(text: str, decimal: str = ",", column: str | None = None) -> Decimal | None:
    """One number typed as text -> an exact decimal (Python's Decimal), e.g. to compare it with
    a Decimal column: it keeps all the digits, ``parse_numbers`` about 15. None when the text
    isn't a number. A number of more digits than Tafl takes in for a typed number (1,000 before
    the decimal separator and 1,000 after it, written out: ``ranges.TYPED_DIGITS``) is an
    OutsideRange, told by its exponent before its digits are written: 1e999999999 wrote a billion
    of them. ``column`` names the column in its message."""
    plain = _apply(pl.Series([text], dtype=pl.String), _number_text(_VALUE, decimal))[0]
    if too_many_digits(plain):
        raise OutsideRange(typed_too_long(text, column))
    return exact_decimal(plain)


def exact_decimal(plain: str | None) -> Decimal | None:
    """A number as ``parse_typed_numbers`` writes it ("plain": 1234.5, -1e5) -> an exact decimal
    with all its digits (1e5 as 100000), as ``parse_decimal`` reads a text. None when it isn't a
    finite number. Python alone, no query. A number of more digits than Tafl takes in
    (``ranges.too_many_digits``) is an OutsideRange, before its digits are written: the steps look
    at the text first, for a message with the text and the column."""
    try:
        number = Decimal(plain)
    except (ArithmeticError, TypeError, ValueError):  # not a number
        return None
    if not number.is_finite():
        return None
    if too_many_digits(number):
        raise OutsideRange(typed_too_long(plain))
    return Decimal(format(number, "f"))  # 1e5 as 100000


def parse_typed_numbers(texts: Sequence[str]) -> pl.DataFrame:
    """Numbers typed into the settings of steps (a value of Filter rows, Fill empty values or
    Replace), all read in one query: one row per text, with "number" (a decimal number, as
    ``parse_numbers`` reads it), "integer" (a whole number, as ``parse_integers``) and "plain" (the
    number as it is read: without spaces, currency signs and thousands separators, with a leading
    minus and a point; ``exact_decimal`` makes it an exact decimal, as ``parse_decimal`` reads the
    text). Each text has its own decimal separator (see ``decimal_separator``), from the text as it
    is; the number is read without the spaces around it (Python's ``str.strip``). Empty values where
    a text is no number. A query for each value took a millisecond or more: thousands of values in
    a step took seconds."""
    values = [str(text) for text in texts]
    read = pl.DataFrame(
        [pl.Series("value", values, dtype=pl.String), pl.Series("stripped", [value.strip() for value in values], dtype=pl.String)]
    ).select(
        bare=_bare_number(pl.col("value")),
        comma=_number_text(pl.col("stripped"), ","),
        point=_number_text(pl.col("stripped"), "."),
    )
    plain = [comma if _separator(bare or "") == "," else point for bare, comma, point in read.iter_rows()]
    return pl.DataFrame([pl.Series("plain", plain, dtype=pl.String)]).select(
        number=pl.col("plain").cast(pl.Float64, strict=False), integer=_integer(pl.col("plain")), plain=pl.col("plain")
    )


def whole_number_problem(values: pl.Series, value: int | float, plain: str | None) -> str | None:
    """Why the whole numbers ``values`` (a column) and a typed number ``value`` don't all keep their
    values in the type that the column gets with that number, which is the type of both that Polars
    gives (Fill empty values and Replace widen a column so: 300 makes a column of 0 to 255 one of 0
    to 65,535). A number below 0 makes a column of unsigned 64-bit (128-bit) numbers one with a
    sign, which holds them only up to 2^63 - 1 (2^127 - 1). A decimal number (``value`` is a float
    when the number has decimal places, or when neither Int64 nor the column's type holds it) makes
    the column decimal numbers, which keep about 15 digits: of the column's values, and of the
    typed number (``plain``: what it was read from, see ``parse_typed_numbers``). The text follows
    "'…' doesn't fit column '…': ". None when every value keeps its value, also for a column that
    holds no whole numbers."""
    if not values.dtype.is_integer():
        return None
    if isinstance(value, int):
        if value >= 0 or values.dtype not in (pl.UInt64, pl.UInt128):
            return None
        high = _whole_range(pl.Int64 if values.dtype == pl.UInt64 else pl.Int128)[1]
        top = values.max()
        if top is None or top <= high:
            return None
        return f"with numbers below 0 the column holds whole numbers up to {high}, but it has bigger ones (e.g. {top})"
    low, top = values.min(), values.max()  # a quick look first: a decimal number keeps every whole number up to 2^53
    rounded = values.filter(float_loses_digits(values)) if top is not None and max(-low, top) > 2**53 else values.clear()
    if rounded.len():
        return (
            "with it the column holds decimal numbers, which keep about 15 digits, but it has longer whole numbers "
            f"(e.g. {rounded[0]} would become {int(float(rounded[0]))})"
        )
    if not abs(value) < float("inf"):
        return None
    exact = exact_decimal(plain)  # finite: at most about 310 digits
    if exact is None or exact in (Decimal(value), Decimal(repr(value))):
        return None
    becomes = int(value) if value.is_integer() else pl.select(text_expr(pl.lit(value), pl.Float64)).item()
    return f"with it the column holds decimal numbers, which keep about 15 digits, so it would become {becomes}"


@functools.lru_cache(maxsize=32)
def _whole_range(dtype: pl.DataType) -> tuple[int, int]:
    """The lowest and the highest value of a type of whole numbers."""
    return pl.select(low=dtype.min(), high=dtype.max()).row(0)


_EXACT = Context(prec=2 * DECIMAL_DIGITS)  # room for all digits of a column's value (the default keeps 28)


def decimal_on_scale(value: object, scale: int) -> Decimal | None:
    """A typed exact decimal with the ``scale`` decimal places of a column of exact decimals, or None
    when no value of such a column equals it (also for a value that is no exact decimal). Zeros
    beyond the column's decimal places cut nothing: 1,5000 is 1.50 in a column of 2, 7,00 is 7 in a
    column of whole numbers; other digits there do (1,505), and so do 38 digits or more before the
    decimal point."""
    if not isinstance(value, Decimal) or value.copy_abs() >= Decimal(1).scaleb(DECIMAL_DIGITS - scale):
        return None
    exact = value.quantize(Decimal(1).scaleb(-scale), context=_EXACT)
    return exact if exact == value else None


def decimal_type_with(dtype: pl.Decimal, value: Decimal) -> pl.Decimal:
    """The type of a column of exact decimals (``dtype``) that gets the typed ``value`` too, as Fill
    empty values and Replace give it: its own, or with the decimal places and the digits before the
    decimal point that the value needs too, at most 38 digits. Zeros beyond the column's decimal
    places count as none (see ``decimal_on_scale``); with other digits there, the column gets as
    many decimal places as the value is written with: 1,50 gives a column of whole numbers 2 of
    them. (``decimal_problem`` tells whether the value and the column's values fit.) A filled column
    of Polars would have 38 digits: a database export would make a column of them, and SQLite one
    of text."""
    on_scale = decimal_on_scale(value, dtype.scale)
    _, digits, exponent = (value if on_scale is None else on_scale).as_tuple()
    places = max(dtype.scale, -exponent)
    whole = max((dtype.precision or DECIMAL_DIGITS) - dtype.scale, len(digits) + exponent)
    return pl.Decimal(min(whole + places, DECIMAL_DIGITS), places)


def decimal_problem(values: pl.Series, value: Decimal | float, text: str, name: str) -> str | None:
    """Why the column ``name`` of exact decimals ``values`` can't get the typed number ``value``
    (``text``: as typed, for the message) in the type that ``decimal_type_with`` gives it, as Fill
    empty values and Replace give it; None when it can. NaN and infinity (a float) are no exact
    decimals. An exact decimal holds 38 digits, decimal places included: the value, and each value
    of the column with the decimal places that the value adds (123.45 with 37 decimal places has 40
    digits)."""
    if not isinstance(value, Decimal):
        return f"'{text}' doesn't fit column '{name}': an exact decimal holds no NaN or infinity (a decimal number does)"
    on_scale = decimal_on_scale(value, values.dtype.scale)
    value = value if on_scale is None else on_scale
    places = max(values.dtype.scale, -value.as_tuple().exponent)
    if places > DECIMAL_DIGITS or value.copy_abs() >= Decimal(1).scaleb(DECIMAL_DIGITS - places):
        return f"'{text}' has too many digits for column '{name}': an exact decimal holds {DECIMAL_DIGITS}, decimal places included"
    extremes = [v for v in (values.min(), values.max()) if v is not None]
    longest = max(extremes, key=Decimal.copy_abs, default=None)  # exact: abs() rounds to 28 digits (38 nines to 1E+38)
    if longest is not None and longest.copy_abs() >= Decimal(1).scaleb(DECIMAL_DIGITS - places):
        return (
            f"'{text}' has too many decimal places for the values of column '{name}' (e.g. {longest}): "
            f"an exact decimal holds {DECIMAL_DIGITS} digits, decimal places included"
        )
    return None


def parse_integers(s: pl.Series, decimal: str = ",") -> pl.Series:
    """Text -> Int64, like ``parse_numbers`` but exact for all 19 digits (a Float64 keeps 15).
    Decimals are rounded half away from zero, like in Excel; numbers outside the range of Int64
    become empty."""
    return _apply(_apply_once(s, _number_text(_VALUE, decimal)), _integer(_VALUE))


def parse_whole_numbers(s: pl.Series, decimal: str = ",") -> tuple[pl.Series, pl.Series]:
    """Text -> Int64 as ``parse_integers``, and which values were rounded (as ``rounded_to_whole``
    says), from one reading of the texts: that reading is the slow part."""
    text = _apply_once(s, _number_text(_VALUE, decimal)).alias("value")
    out = text.to_frame().select(_integer(_VALUE).alias("whole"), _has_fraction(_VALUE).alias("rounded"))
    rounded = out["rounded"] & out["whole"].is_not_null()  # fixed names: see _clean_text
    return out["whole"].alias(s.name), rounded.alias(s.name)


def _has_fraction(text: pl.Expr) -> pl.Expr:
    """For text from ``_number_text``: whether the number has decimal places other than zeros. With
    an exponent, by its decimal number (1.5e3 has none), below 1 by its digits: 1e-400 has decimal
    places, although its decimal number is 0."""
    number = text.cast(pl.Float64, strict=False)  # e.g. 1.5e0
    return (
        pl.when(text.str.contains(_PLAIN_NUMBER))
        .then(text.str.contains(r"\.[0-9]*[1-9]"))
        .when(number.abs() < 1)
        .then(text.str.contains("^[^eE]*[1-9]"))
        .otherwise(number.round(0) != number)
        .fill_null(False)
    )


def _exponent_parts(texts: pl.Series) -> pl.DataFrame:
    """For numbers with an exponent from ``_number_text`` (-1.25e2): the digits of the whole part
    and of the decimal places, the point moved by the exponent ("125" and "", "12" and "5" for
    1.25e1, "" and "1" for 1e-400: without the zeros before the first digit), as the columns
    "whole" and "places". A whole part is cut after 40 digits: from 39 on it is beyond whole
    numbers anyway (Int128). In steps, each part worked out once; eager selects: a lazy query took
    a third less time, but 140 MB more for a million values (the working memory of its threads)."""
    big = pl.when(pl.col("power").str.starts_with("-")).then(pl.lit(-(2**62))).otherwise(pl.lit(2**62))  # 1e-99999999999999999999
    parts = texts.to_frame("value").select(
        halves=_VALUE.str.extract(r"^[+-]?([0-9]*\.?[0-9]*)[eE][+-]?[0-9]+$", 1).str.split_exact(".", 1),
        power=_VALUE.str.extract(r"[eE]([+-]?[0-9]+)$", 1),
    )
    parts = parts.unnest("halves").select(
        pl.col("power"),
        before=pl.col("field_0").str.len_chars().cast(pl.Int64),
        written=pl.col("field_0") + pl.col("field_1").fill_null(""),
    )
    parts = parts.with_columns(digits=pl.col("written").str.strip_chars_start("0"))
    parts = parts.select(
        pl.col("digits"),
        point=pl.col("before") + pl.col("power").cast(pl.Int64, strict=False).fill_null(big)
        - (pl.col("written").str.len_chars() - pl.col("digits").str.len_chars()).cast(pl.Int64),
    )
    parts = parts.with_columns(width=pl.when(pl.col("digits") != "").then(pl.col("point").clip(0, 40)).otherwise(0))  # 0e400 has none
    return parts.select(
        whole=pl.col("digits").str.slice(0, pl.col("width")).str.pad_end(pl.col("width"), "0"),
        places=pl.col("digits").str.slice(pl.col("point").clip(0, 2**62)),
    )


def _integer(text: pl.Expr) -> pl.Expr:
    """``parse_integers`` for text from ``_number_text``."""
    negative = text.str.starts_with("-")
    whole = text.str.replace(r"\.[0-9]*$", "")  # "-12.5" -> "-12", ".5" -> ""
    whole = pl.when(whole.str.contains("[0-9]")).then(whole).otherwise(whole + pl.lit("0"))
    truncated = whole.cast(pl.Int64, strict=False)
    limit = pl.when(negative).then(pl.lit(-(2**63), pl.Int64)).otherwise(pl.lit(2**63 - 1, pl.Int64))
    step = pl.when(negative).then(pl.lit(-1, pl.Int64)).otherwise(pl.lit(1, pl.Int64))
    up = text.str.contains(r"\.[5-9][0-9]*$")
    exact = pl.when(~up).then(truncated).when(truncated != limit).then(truncated + step)
    number = text.cast(pl.Float64, strict=False)  # e.g. 1e5
    rounded = pl.when(number.abs() < 2**53).then(number.round(0, mode="half_away_from_zero").cast(pl.Int64))
    return pl.when(text.str.contains(_PLAIN_NUMBER)).then(exact).otherwise(rounded)


def float_loses_digits(s: pl.Series, decimal: str = ",") -> pl.Series:
    """True for the values that a decimal number (Float64) doesn't keep, as numbers or as text: a
    whole number whose decimal number is another number (some beyond 2^53, which is
    9,007,199,254,740,992), and a number with decimal places whose decimal number reads back with
    other digits: all its significant digits count (12345678901234.5678 becomes
    12345678901234.568, while 0.1 and the exact decimal 1.100000000000000000 keep theirs). A
    decimal number keeps every number of up to 15 significant digits, and some of 16 or 17."""
    name, s = s.name, s.alias("value")  # a fixed name, as in _clean_text
    if s.dtype.is_integer() or (isinstance(s.dtype, pl.Decimal) and not s.dtype.scale):
        back = s.cast(pl.Float64).cast(s.dtype, strict=False)  # empty when rounded beyond the type: 2^127 for 2^127 - 1
        return ((back != s).fill_null(True) & s.is_not_null()).alias(name)
    lost = pl.repeat(False, s.len(), eager=True).alias(name)
    if isinstance(s.dtype, pl.Decimal):  # below 10^15 units (its digits without the point) a value has at most 15 digits
        top = max((abs(value) for value in (s.min(), s.max()) if value is not None), default=0)
        if top < Decimal(10) ** (15 - s.dtype.scale):
            return lost
        if s.len() > _FEW_DECIMALS and top < Decimal(10) ** (15 - _places_used(s)):  # so do amounts in a decimal(38, 18)
            return lost
        if s.len() <= _PYTHON_DECIMALS:  # Python is quicker than Polars' calls here
            return pl.Series(name, [_decimal_lost(value) for value in s.to_list()], dtype=pl.Boolean)
        units, (ten, at_16, at_18) = _VALUE.to_physical(), (pl.lit(10**k, dtype=pl.Int128) for k in (1, 15, 17))
        found = s.to_frame().select(  # 18 digits or more without a zero at the end: a decimal number can't keep them (_digits_lost)
            many=((units.abs() >= at_18) & (units % ten != 0)).fill_null(False),
            check=(units.abs() >= at_16).fill_null(False),
        )
        lost, rows = found["many"].alias(name), (found["check"] & ~found["many"]).arg_true()
        if rows.len():
            lost = lost.scatter(rows, _in_parts(s.gather(rows), _decimal_digits_lost))
        return lost
    if s.dtype != pl.String:
        return lost
    long = (s.str.len_bytes() > 15).fill_null(False)  # shorter texts have at most 15 digits, ...
    short = (s.str.contains_any(["e", "E"]).fill_null(False) & ~long).arg_true()
    if short.len():  # ... which an exponent can move beyond 2^53 or near 0: 1e23, 1e-400
        texts = s.gather(short)
        power = texts.str.extract(r"[eE]([+-]?[0-9]+)[^0-9]*$", 1).cast(pl.Int64, strict=False)
        far = ((power + texts.str.count_matches("[0-9]") >= 16) | (power <= -277)).fill_null(False)
        long = long.scatter(short.filter(far), True)
    rows = long.arg_true()
    if rows.len():
        lost = lost.scatter(rows, _in_parts(s.gather(rows), lambda part: _text_digits_lost(part, decimal)))
    return lost


def rounded_to_whole(s: pl.Series, decimal: str = ",") -> pl.Series:
    """True for the values with decimal places other than zeros (2.5, the text "1.000,5"), which a
    whole number keeps only rounded (``parse_integers`` for text). False for empty values and for
    those that are no number."""
    name, s = s.name, s.alias("value")  # a fixed name, as in _clean_text
    if s.dtype == pl.String:
        rounded = pl.repeat(False, s.len(), eager=True).alias(name)
        rows = s.str.contains_any([".", ",", "e", "E"]).fill_null(False).arg_true()  # the others have no decimal places
        if rows.len():
            text = _apply_once(s.gather(rows), _number_text(_VALUE, decimal))  # once: the slow part
            rounded = rounded.scatter(rows, _apply(text, _has_fraction(_VALUE)))
        return rounded
    if s.dtype.is_float():
        return (s.round(0) != s).fill_null(False).alias(name)  # NaN and infinity are equal to themselves here
    if isinstance(s.dtype, pl.Decimal):  # by the units (the digits without the point): a rounding can need 39 digits
        fraction = _VALUE.to_physical() % pl.lit(10**s.dtype.scale, dtype=pl.Int128)
        return _apply(s, (fraction != 0).fill_null(False)).alias(name)
    return pl.repeat(False, s.len(), eager=True).alias(name)


def parse_dates(s: pl.Series, fmt: str = "") -> pl.Series:
    """Text -> Date. Without a format, the common formats are recognized (31.12.2025, 31.12.25,
    2025-12-31, 2025/12/31, also with a time). With a format of digits only, such as yyyymmdd, a
    text needs exactly its digits."""
    text = _VALUE
    if fmt:
        code = to_strftime(fmt)
        parsed = _datetime_expr(text, code).dt.date() if _has_time(code) else _date_expr(text, code)
        parsed = _all_digits(parsed, text, fmt)
    else:
        parsed = pl.coalesce(
            [pl.when(text.str.contains(pattern)).then(_date_expr(text, f)) for f, pattern in _DATE_PATTERNS]
            + [
                pl.when(text.str.contains(pattern)).then(_datetime_expr(text, f).dt.date())
                for f, pattern in _DATETIME_PATTERNS
            ]
        )
    return _apply(_clean_text(s), parsed)


def parse_datetimes(s: pl.Series, fmt: str = "", *, time_unit: str = "us") -> pl.Series:
    """Text -> Datetime. Without a format, the common formats are recognized (see
    ``parse_dates``). ``time_unit`` "ns" keeps nanoseconds (2025-12-31 08:30:00.000000001)."""
    text = _VALUE
    if fmt:
        code = to_strftime(fmt)
        parsed = _datetime_expr(text, code, time_unit) if _has_time(code) else _date_expr(text, code).cast(pl.Datetime(time_unit))
        parsed = _all_digits(parsed, text, fmt)
    else:
        parsed = pl.coalesce(
            [pl.when(text.str.contains(pattern)).then(_datetime_expr(text, f, time_unit)) for f, pattern in _DATETIME_PATTERNS]
            + [
                pl.when(text.str.contains(pattern)).then(_date_expr(text, f).cast(pl.Datetime(time_unit)))
                for f, pattern in _DATE_PATTERNS
            ]
        )
    return _apply(_clean_text(s), parsed)


def parse_times(s: pl.Series) -> pl.Series:
    """Text -> Time: 08:30, 08:30:15 or 08:30:15.250. Others become empty."""
    parsed = pl.coalesce(_VALUE.str.to_time("%H:%M:%S%.f", strict=False), _VALUE.str.to_time("%H:%M", strict=False))
    return _apply(_clean_text(s), parsed)


def parse_booleans(s: pl.Series) -> pl.Series:
    """Text -> Boolean: true/yes/ja/x/1 and false/no/nein/0 (any case). Others become empty."""
    mapping = {w: True for w in TRUE_WORDS} | {w: False for w in FALSE_WORDS}
    text = s.cast(pl.String).alias("text").str.strip_chars().str.to_lowercase()  # a fixed name, as in _clean_text
    return text.replace_strict(mapping, default=None, return_dtype=pl.Boolean).alias(s.name)


def excel_serial_to_datetime(s: pl.Series, *, empty_day_60: bool = False) -> pl.Series:
    """Excel day numbers (45658 = 2025-01-01, fractions = time of day) -> Datetime, as Excel counts
    them: 1 is 1900-01-01, 59 is 1900-02-28 and 61 is 1900-03-01 (see ``_EXCEL_EPOCH``). Day 60,
    Excel's 1900-02-29, doesn't exist: it stops with an OutsideRange (so does a time on that day;
    see ``excel_day_60``), or becomes empty with ``empty_day_60``. A day number whose date is not in
    the years 1 to 9999 (before -693594, which is 0001-01-01, or after 2958465, which is
    9999-12-31), NaN and infinity become empty. Before, the days up to 60 came out one day earlier:
    0 as 1899-12-30, 1 as 1899-12-31, 60 as 1900-02-28."""
    days = s.alias("days").cast(pl.Float64)  # a fixed name, as in _clean_text
    low = days.min()
    if low is None or low >= 61:  # a quick look: mostly all days are from 1900-03-01 on
        return days.to_frame().select(_LATER_DAYS.alias(s.name)).to_series()
    out = days.to_frame().select(_ALL_DAYS.alias("moment"), _ON_DAY_60.alias("day_60"))
    if count := out["day_60"].sum():
        if empty_day_60:
            return out.select(pl.when(~pl.col("day_60")).then(pl.col("moment")).alias(s.name)).to_series()
        example = s.filter(out["day_60"])[0]
        raise OutsideRange(
            f"{s.name}: {EXCEL_DAY_60}. {count:,} value{'s' if count > 1 else ''} (e.g. {example}): correct "
            f"{'them' if count > 1 else 'it'} before this step"
        )
    return out["moment"].alias(s.name)


EXCEL_DAY_60 = (
    "Excel's day number 60 is 1900-02-29, a day that doesn't exist (1900 was no leap year), although Excel counts it; "
    "with a fraction, such as 60.25, it is a time of day on that day"
)


def excel_day_60(s: pl.Series) -> pl.Series:
    """For Excel day numbers: whether each one is on Excel's day 60, 1900-02-29, which doesn't exist
    (see ``excel_serial_to_datetime``), to the millisecond, as Excel shows them: 59.9999999999 is,
    60.99999999999 is 1900-03-01. Empty values, NaN and infinity are not."""
    days = s.alias("days").cast(pl.Float64)  # a fixed name, as in _clean_text
    return days.to_frame().select(_ON_DAY_60.fill_null(False).alias(s.name)).to_series()


def numbers_to_datetimes(s: pl.Series, fmt: str = "", *, empty_day_60: bool = False) -> pl.Series:
    """Numbers -> Datetime. With a date format of digits only (yyyymmdd, ddmmyyyy, yymmdd,
    yyyymmddhhmmss), the digits of each whole number are read with it, as the text of the digits
    would be: 20260131 is 31.01.2026. A number with fewer digits than such a format lost its
    leading zeros, and gets them back (1012026 is 01012026 for ddmmyyyy), unless the format starts
    with a four-digit year. Decimal numbers that are whole count as whole (20260131.0); others
    can't be read with a format and become empty. With another format or none, the numbers are
    Excel day numbers (``excel_serial_to_datetime``, with ``empty_day_60``)."""
    width = _digit_format(fmt)
    if width is None:
        return excel_serial_to_datetime(s, empty_day_60=empty_day_60)
    name, s = s.name, s.alias("value")  # a fixed name, as in _clean_text
    text = text_expr(_VALUE, s.dtype).str.replace(r"\.0+$", "")  # 20260131.00 of an exact decimal: its digits
    if width:
        text = pl.when(text.str.contains("^[0-9]+$")).then(text.str.pad_start(width, "0")).otherwise(text)
    return parse_datetimes(_apply(s, text), fmt).alias(name)


def is_digit_format(fmt: str) -> bool:
    """Whether ``numbers_to_datetimes`` reads the digits of numbers with this date format (one of
    digit codes only, such as yyyymmdd), rather than taking them as Excel day numbers."""
    return _digit_format(fmt) is not None


def _digit_format(fmt: str) -> int | None:
    """For a date format of digit codes only (yyyy, yy, mm, dd, hh, ss): the number of digits a
    number is padded to with leading zeros, or 0 for none (a four-digit year first can't have lost
    a zero). None for a format with anything else, such as a separator, a month name or a strftime
    code; one with d or m instead of dd or mm is an ActionError (see ``_digit_codes``)."""
    tokens = _digit_codes(fmt)
    if tokens is None:
        return None
    return 0 if tokens[0].lower() == "yyyy" else _digit_width(tokens)


def _digit_codes(fmt: str) -> list[str] | None:
    """The codes of a date format of digit codes only, or None (see ``_digit_format``). Without
    separators, a code such as d (one or two digits) can't be told apart from the next one: such a
    format is an ActionError (1012026 with dmyyyy would be 10.12.0026)."""
    if not fmt or "%" in fmt:
        return None
    tokens = _DATE_TOKEN.findall(fmt)
    for token in tokens:
        kind, length = _token_kind(token), len(token)
        if kind not in ("y", "m", "d", "h", "s") or (kind != "y" and length > 2):
            return None
    if _digit_width(tokens) is None:
        raise ActionError(
            f"The date format “{fmt}” has no separators, so each part needs all its digits: use dd and mm, "
            "not d and m (and hh, ss and yyyy or yy), e.g. ddmmyyyy"
        )
    return tokens


def _digit_width(tokens: list[str]) -> int | None:
    """How many digits these codes read, when that is fixed (yyyy, yy, mm, dd, hh, ss: 8 for
    yyyymmdd); None when a code such as d reads one or two."""
    if all(len(token) in ((2, 4) if token[0].lower() == "y" else (2,)) for token in tokens):
        return sum(len(token) for token in tokens)
    return None


def _all_digits(parsed: pl.Expr, text: pl.Expr, fmt: str) -> pl.Expr:
    """``parsed``, but empty for a text that hasn't exactly the digits of a date format of digit
    codes only, such as 8 for yyyymmdd: Polars reads 1012026 with ddmmyyyy as 10.12.0026, and a
    text can't have lost leading zeros."""
    tokens = _digit_codes(fmt)
    width = None if tokens is None else _digit_width(tokens)
    return parsed if width is None else pl.when(text.str.contains(f"^[0-9]{{{width}}}$")).then(parsed)


def _text_digits_lost(texts: pl.Series, decimal: str) -> pl.Series:
    """``float_loses_digits`` for numbers typed as text: a whole part that a decimal number doesn't
    keep exactly, or decimal places other than zeros whose decimal number has other digits."""
    plain = _apply_once(texts, _number_text(_VALUE, decimal))  # each text once: a select works out what it uses for each use
    # 1.5e3: the digits 15, of which 1 is the whole part
    split = plain.to_frame("value").select(mantissa=_VALUE.str.replace(r"[eE].*$", ""), number=_VALUE.cast(pl.Float64, strict=False))
    split = split.with_columns(whole=pl.col("mantissa").str.split_exact(".", 1).struct.field("field_0").str.strip_chars_start("+-0"))
    exact = pl.col("whole").cast(pl.Int128, strict=False)
    parts = split.select(
        pl.col("number"),
        whole=((pl.col("whole").str.len_chars() > 38) | (exact.cast(pl.Float64).cast(pl.Int128, strict=False) != exact)).fill_null(False),
        places=pl.col("mantissa").str.contains(r"\.[0-9]*[1-9]").fill_null(False),
        digits=_significant_digits(pl.col("mantissa")),
    )
    places = parts["places"] & _digits_lost(parts["digits"], parts["number"])
    # near 0 a decimal number keeps fewer digits, and from about 1e-324 on none: 0,000...1 with 400 zeros is 0
    tiny = parts["places"] & (parts["number"].abs() < _SMALLEST_FULL).fill_null(False)
    lost = (parts["whole"] | places | tiny) & parts["number"].is_not_null()
    power = plain.str.contains_any(["e", "E"]).fill_null(False).arg_true()
    if power.len():  # an exponent moves the point: the same, with the parts it gives
        numbers = parts["number"].gather(power)
        lost = lost.scatter(power, _exponent_digits_lost(plain.gather(power), numbers, parts["digits"].gather(power)))
    return lost


def _exponent_digits_lost(texts: pl.Series, numbers: pl.Series, digits: pl.Series) -> pl.Series:
    """``_text_digits_lost`` for numbers with an exponent (``numbers``: their decimal numbers,
    ``digits``: their significant digits), by the parts that the exponent gives
    (``_exponent_parts``): the whole part of 4503599627370497e1 is 45035996273704970, whose decimal
    number is 45035996273704968, and that of 1e400 has more than 38 digits. Below 10^-300 a decimal
    number keeps fewer digits: there they are compared however few (1e-400 is 0, and
    1.234567890123e-315 is 1.23456789e-315)."""
    parts = _exponent_parts(texts)
    exact = parts["whole"].cast(pl.Int128, strict=False)
    whole = ((parts["whole"].str.len_chars() > 38) | (exact.cast(pl.Float64).cast(pl.Int128, strict=False) != exact)).fill_null(False)
    tiny = (numbers.abs() < 1e-300).fill_null(False)
    lost = whole | (parts["places"].str.contains("[1-9]").fill_null(False) & _digits_lost(digits, numbers, tiny))
    return lost & numbers.is_not_null()


def _decimal_digits_lost(values: pl.Series) -> pl.Series:
    """``float_loses_digits`` for exact decimals with decimal places: a whole value whose decimal
    number is another whole number, or one with decimal places other than zeros whose decimal
    number has other digits. A comparison with the decimal number made exact again would see
    digits that it never showed (1.1 is 1.100000000000000128 with 18 decimal places)."""
    units, one = _VALUE.to_physical(), pl.lit(10**values.dtype.scale, dtype=pl.Int128)
    number = _VALUE.cast(pl.Float64)
    parts = pl.DataFrame([values.alias("value")]).select(
        number=number,
        whole=units % one == 0,
        changed=(number.cast(pl.Int128, strict=False) != units // one).fill_null(True),
        digits=_significant_digits(_VALUE.cast(pl.String)),
    )
    return pl.select(pl.when(parts["whole"]).then(parts["changed"]).otherwise(_digits_lost(parts["digits"], parts["number"]))).to_series()


def _digits_lost(digits: pl.Series, numbers: pl.Series, tiny: pl.Series | None = None) -> pl.Series:
    """Whether the decimal numbers ``numbers`` read back with other significant digits than
    ``digits``, those of the numbers they were made from. Up to 15 digits they don't: Polars makes
    the nearest decimal number of a text or an exact decimal, which keeps them. From 18 on they do:
    the shortest text that reads back as a decimal number has at most 17. Only 16 and 17 digits
    need that text, which Polars writes (with an exponent for some, 1.2345678901234568e+17, which
    doesn't change its digits). Being that close, the two can't have the same digits at another
    place. ``tiny``: the numbers that need that text with fewer digits too (near 0)."""
    count = digits.str.len_bytes()
    lost = (count > 17).fill_null(False)
    close = count.is_between(16, 17).fill_null(False)
    close = (close | tiny if tiny is not None else close).arg_true()
    if close.len():
        shown = numbers.gather(close).cast(pl.String).str.split_exact("e", 1).struct.field("field_0")
        lost = lost.scatter(close, _apply(shown, _significant_digits(_VALUE)) != digits.gather(close))
    return lost


_SMALLEST_FULL = 2.2250738585072014e-308  # the smallest decimal number that keeps all its digits
_PYTHON_DECIMALS = 500  # up to so many exact decimals, Python looks at them in less time than the calls of Polars take (2 ms)
_FEW_DECIMALS = 100  # and up to so many in less time than the query of the decimal places they use (_places_used, 0.35 ms)


def _places_used(s: pl.Series) -> int:
    """The decimal places that the exact decimals ``s`` use: the fewest after which all their digits
    are zeros (4 for amounts such as 1234.5678 in a decimal(38, 18)). By halving: about 5 queries."""
    scale, units = s.dtype.scale, s.to_frame("value").select(_VALUE.to_physical())
    low, high = 0, scale
    while low < high:
        middle = (low + high) // 2
        if units.select((_VALUE % pl.lit(10 ** (scale - middle), dtype=pl.Int128) == 0).all()).item():
            high = middle
        else:
            low = middle + 1
    return low


def _decimal_lost(value: Decimal | None) -> bool:
    """``float_loses_digits`` for one exact decimal: its nearest decimal number (Polars makes that
    one too) is another number when it is whole, else reads back as another number."""
    if value is None:
        return False
    number = float(value)
    if value == value.to_integral_value():
        return Decimal(number) != value
    return Decimal(repr(number)) != value


def _significant_digits(text: pl.Expr) -> pl.Expr:
    """The digits of a number written with a point (and perhaps a sign), without zeros at the start
    and the end. Text operations, not a pattern: three times as quick."""
    return text.str.strip_chars_start("+-").str.replace(".", "", literal=True).str.strip_chars("0")


_PART_VALUES = 1 << 17  # the values whose digits are compared together (see _in_parts)


def _in_parts(s: pl.Series, check: Callable[[pl.Series], pl.Series]) -> pl.Series:
    """``check`` of the values of ``s``, in parts of at most ``_PART_VALUES``: the comparison of
    digits makes several texts for each value, which for all values at once took much memory (a
    million long texts: 450 MB in all, 250 MB in parts)."""
    if s.len() <= _PART_VALUES:
        return check(s)
    return pl.concat([check(s.slice(start, _PART_VALUES)) for start in range(0, s.len(), _PART_VALUES)])


def decimal_separator(text: str) -> str:
    """Which separator is the decimal one in a number that someone typed into a setting, such as a
    value of Filter rows, Fill empty values or Replace: with both, the last of , and . (1.234,5 and
    1,234.5); a comma alone (1,5 and 1,000 are one and a half and one); a point alone unless it
    splits the number into thousands, groups of three digits after one to three digits (1.5 and
    1.0000 are decimals, 1.000 and 1.234.567 thousands). That is decided without spaces, currency
    signs and a minus at the end, as the number is read (-€1.000, 1.000 € and 1.000- are -1000,
    1000 and -1000, as 1.000 is 1000). The result goes to ``parse_numbers``, ``parse_decimal`` and
    ``parse_integers``; ``parse_typed_numbers`` reads many typed numbers in one query."""
    return _separator(_apply(pl.Series([text], dtype=pl.String), _bare_number(_VALUE))[0] or "")


def _separator(value: str) -> str:
    """``decimal_separator`` of a number from ``_bare_number``."""
    comma, point = value.rfind(","), value.rfind(".")
    if comma >= 0 and point >= 0:
        return "," if comma > point else "."
    if comma >= 0:
        return ","
    if point >= 0 and re.fullmatch(r"[+-]?[0-9]{1,3}(\.[0-9]{3})+", value):
        return ","
    return "."


# --- one type for the values of several columns ----------------------------------------------

_UNITS = ("ns", "us", "ms")  # of date-times and durations, the finest first
_NARROW_WHOLE = (pl.Int8, pl.Int16, pl.Int32, pl.Int64, pl.UInt8, pl.UInt16, pl.UInt32)  # whole numbers that Int64 holds


@dataclass(frozen=True)
class CommonType:
    """The type in which the values of several columns go into one column (``common_type``)."""

    dtype: pl.DataType | None  # None: lists, records or objects beside another type
    counted: tuple[bool, ...]  # for each column, whether its type counted (if not, its values are all empty)
    lost: int | None = None  # with text: the first column whose values the best common type would change


def common_type(columns: list[pl.Series]) -> CommonType:
    """The type for the values of these columns in one column, as Unpivot puts them into its value
    column and Append puts tables below each other. Columns of one type keep it. Whole numbers of
    other types become whole numbers (Int64), or beyond them exact decimals of up to 38 digits.
    Whole and decimal numbers become decimal numbers, whole numbers and exact decimals exact
    decimals, dates and date-times of one time zone date-times, durations durations (each in the
    finest unit that holds every value), when every value stays as it is. Any other mix becomes
    text, as ``to_common_type`` writes it: the same text on every PC. A column whose values are
    all empty doesn't count, whatever its type; when no column has a value (a table without
    rows), the types count, except Null. Lists, records and objects have no common type with
    another type (``dtype`` is None): they have no text."""
    columns = [s.alias("value") for s in columns]  # Polars' Series methods would read a name like ^a.*$ as a pattern
    has_values = [s.null_count() < s.len() for s in columns]
    counted = tuple(has_values) if any(has_values) else tuple(s.dtype != pl.Null for s in columns)
    types = list(dict.fromkeys(s.dtype for s, counts in zip(columns, counted, strict=True) if counts))
    if len(types) <= 1:
        return CommonType(types[0] if types else pl.Null, counted)
    if any(t.is_nested() or t == pl.Object for t in types):
        return CommonType(None, counted)
    first_lost = None
    for common in _common_types(types):
        changed = (i for i, s in enumerate(columns) if counted[i] and s.dtype != common and not _keeps_values(s, common))
        lost = next(changed, None)
        if lost is None:
            return CommonType(common, counted)
        first_lost = lost if first_lost is None else first_lost
    return CommonType(pl.String, counted, first_lost)


def to_common_type(expr: pl.Expr, dtype: pl.DataType, target: pl.DataType, *, text_bytes: bool = False) -> pl.Expr:
    """``expr``, of type ``dtype``, in the type that ``common_type`` gave: as text, the same text on
    every PC (``text_expr``: 2025-12-31, 2.5, 1d 2h 3m), and binary values with ``text_bytes``
    (they are all text, see ``bytes_are_text``) as that text; a date as midnight of a date-time's
    time zone (a plain cast would take midnight in UTC); else empty where a value doesn't fit."""
    if target == pl.String:
        return expr.cast(pl.String) if dtype == pl.Binary and text_bytes else text_expr(expr, dtype)
    if dtype == pl.Date and isinstance(target, pl.Datetime) and target.time_zone:  # 9999-12-31 is beyond ns: empty
        local = expr.cast(pl.Datetime(target.time_unit), strict=False)
        return local.dt.replace_time_zone(target.time_zone, ambiguous="earliest", non_existent="null")
    return expr.cast(target, strict=False)


def type_word(dtype: pl.DataType) -> str:
    """The word for a type in a message about columns of different types: ``type_label``, but an
    exact decimal and a date-time with a time zone are told apart ("date-time (UTC)")."""
    if isinstance(dtype, pl.Decimal):
        return "exact decimal"
    if isinstance(dtype, pl.Datetime) and dtype.time_zone:
        return f"date-time ({dtype.time_zone})"
    return type_label(dtype)


def with_article(text: str) -> str:
    """``text`` with "a" or "an" before it, for a message: "a date column", "an integer column",
    "an empty column"."""
    return f"{'an' if text[:1].lower() in tuple('aeiou') else 'a'} {text}"


def stack(frames: list[pl.DataFrame], warn: Callable[[str], None] | None = None, sources: str = "tables") -> pl.DataFrame:
    """The frames one below the other, their columns matched by name (a frame without a column
    gets empty values in it). A column of other types in other frames gets the type that
    ``common_type`` gives, in each of them, and ``warn`` is told which columns became text, with
    ``sources`` for the frames in its words ("tables", "files", "sheets"): up to three columns,
    then how many more. A list, record or object column beside another type is an
    ActionError. Each column is converted by its own name: Polars' own concat with types reads a
    name like ^a.*$ as a pattern."""
    schemas = [f.schema for f in frames]
    changes: list[list[pl.Expr]] = [[] for _ in frames]
    texts = []  # the columns that became text: (name, the words of their types, whether a value would change)
    for name in dict.fromkeys(c for f in frames for c in f.columns):
        where = [i for i, schema in enumerate(schemas) if name in schema]
        if len({schemas[i][name] for i in where}) == 1:
            continue
        common = common_type([frames[i][name] for i in where])
        counted = [schemas[i][name] for i, counts in zip(where, common.counted, strict=True) if counts]
        words = ", ".join(dict.fromkeys(type_word(dtype) for dtype in counted))
        if common.dtype is None:
            hint = " Remove the column from one of the tables before this step." if sources == "tables" else ""
            raise ActionError(
                f"“{name}” has different types in the {sources} ({words}): lists and records can't be in one column "
                f"with other values.{hint}"
            )
        if common.dtype == pl.String and not all(_is_text(dtype) for dtype in counted):  # categories are text too
            texts.append((name, words, common.lost is not None))
        # Bytes that are all text become that text, as in Clean text, Join texts and Merge: decided once
        # for the column, so that one value that is no text makes all of them hex digits
        binary = [i for i, counts in zip(where, common.counted, strict=True) if counts and schemas[i][name] == pl.Binary]
        text_bytes = all(bytes_are_text(frames[i][name].alias("value")) for i in binary)
        for i, counts in zip(where, common.counted, strict=True):
            if schemas[i][name] != common.dtype:  # a column with only empty values: empty values of that type
                if counts:
                    change = to_common_type(col(name), schemas[i][name], common.dtype, text_bytes=text_bytes)
                else:
                    change = pl.lit(None, common.dtype)
                changes[i].append(change.alias(name))
    if warn is not None:
        for name, words, lost in texts[:3]:
            if lost:  # e.g. whole numbers beyond 2^53 beside decimal numbers
                warn(f"“{name}” is text, so that none of its values changes ({words})")
            else:
                warn(f"“{name}” is text: it has different types in the {sources} ({words})")
        if len(texts) > 3:
            more = ", ".join(f"“{name}”" for name, *_ in texts[3:6]) + (", …" if len(texts) > 6 else "")
            if len(texts) == 4:
                warn(f"1 more column is text, as its types differ between the {sources}: {more}")
            else:
                warn(f"{len(texts) - 3:,} more columns are text, as their types differ between the {sources}: {more}")
    frames = [f.with_columns(change) if change else f for f, change in zip(frames, changes, strict=True)]
    return pl.concat(frames, how="diagonal")


def _is_text(dtype: pl.DataType) -> bool:
    """Text, also categories (Parquet's dictionary columns, a plugin's Enum): as text they stay as they are."""
    return dtype in (pl.String, pl.Categorical) or isinstance(dtype, pl.Enum)


def _common_types(types: list[pl.DataType]) -> list[pl.DataType]:
    """Types that can hold the values of all these types (if the values fit), the best first."""
    if all(t.is_integer() for t in types):  # beyond Int64, whole numbers keep their digits as exact decimals
        return [pl.Int64, pl.Decimal(38, 0)]
    if all(t.is_integer() or t.is_float() for t in types):
        return [pl.Float64]
    if all(t.is_integer() or isinstance(t, pl.Decimal) for t in types):
        return [pl.Decimal(38, max(t.scale for t in types if isinstance(t, pl.Decimal)))]
    # Dates and date-times of one time zone, or durations: date-times (durations) in the finest
    # unit of the columns, else in a coarser one (a nanosecond one ends in the year 2262)
    times = [t for t in types if t != pl.Date]
    if all(isinstance(t, pl.Datetime) for t in times) and len({t.time_zone for t in times}) == 1:
        return [pl.Datetime(unit, times[0].time_zone) for unit in _coarser(times)]
    if all(isinstance(t, pl.Duration) for t in types):
        return [pl.Duration(unit) for unit in _coarser(types)]
    return []


def _coarser(types: list[pl.DataType]) -> tuple[str, ...]:
    """The finest unit of these date-times or durations, and the coarser ones."""
    return _UNITS[min(_UNITS.index(t.time_unit) for t in types) :]


def _keeps_values(s: pl.Series, target: pl.DataType) -> bool:
    """Whether the values of ``s`` (named "value") come back unchanged from ``target``."""
    if s.dtype.is_float() and target == pl.Float64:
        return True
    if s.dtype.is_integer() and target == pl.Int64 and s.dtype in _NARROW_WHOLE:
        return True
    if s.dtype.is_integer() and (target in (pl.Float64, pl.Int64) or isinstance(target, pl.Decimal)):  # by their range
        low, high = s.min(), s.max()
        if target == pl.Float64:  # all whole numbers up to 2^53 are exact
            limits = (-(2**53), 2**53)
        elif target == pl.Int64:
            limits = (-(2**63), 2**63 - 1)
        else:  # the digits before the decimal point
            limits = (1 - 10 ** (target.precision - target.scale), 10 ** (target.precision - target.scale) - 1)
        return low is None or (limits[0] <= low and high <= limits[1])
    back = to_common_type(pl.col("value"), s.dtype, target)
    back = back.dt.date() if s.dtype == pl.Date else back.cast(s.dtype, strict=False)
    return s.to_frame().select((pl.col("value").is_null() | (back == pl.col("value")).fill_null(False)).all()).item()


# --- detecting types -------------------------------------------------------------------------


def infer_types(df: pl.DataFrame, decimal: str = ",", warn: Callable[[str], None] | None = None) -> pl.DataFrame:
    """Turn text columns into whole numbers, decimal numbers, dates, date-times or booleans when
    every value fits. Columns with leading zeros (IDs, postal codes) stay text, and so do numbers
    too long to be kept exactly (``warn`` is told about these)."""
    return df.with_columns([infer_series(df[name], decimal, warn) for name in df.columns])


def infer_series(s: pl.Series, decimal: str = ",", warn: Callable[[str], None] | None = None) -> pl.Series:
    if s.dtype != pl.String:
        return s
    text = _clean_text(s)
    values = text.alias("value").drop_nulls()  # a fixed name, as in _clean_text
    if values.len() == 0 or values.str.contains(_LEADING_ZERO).any():
        return s
    if values.str.contains(_INTEGER).all():
        whole = text.cast(pl.Int64, strict=False)
        if whole.null_count() == text.null_count():
            return whole
        return _too_long(s, values.filter(values.cast(pl.Int64, strict=False).is_null()), warn)
    if values.str.contains(_NUMBER[decimal]).all():
        lost = float_loses_digits(values, decimal)
        if lost.any():
            return _too_long(s, values.filter(lost), warn)
        return parse_numbers(text, decimal)
    for fmt, pattern in _DATE_PATTERNS:
        if values.str.contains(pattern).all():
            parsed = _apply(text, _date_expr(_VALUE, fmt))
            if parsed.null_count() == text.null_count():
                return _in_years(s, text, parsed, warn)
    for fmt, pattern in _DATETIME_PATTERNS:
        if values.str.contains(pattern).all():
            parsed = _apply(text, _datetime_expr(_VALUE, fmt))
            if parsed.null_count() == text.null_count():
                if _in_years(s, text, parsed, warn) is s:
                    return s
                if "%.f" in fmt and values.str.contains(_BELOW_MICROSECONDS).any():
                    return _with_nanoseconds(s.name, text, values, parsed, fmt, warn)
                return parsed
    if values.str.to_lowercase().is_in(["true", "false"]).all():
        return _apply(text, _VALUE.str.to_lowercase() == "true")
    return s


def _in_years(s: pl.Series, text: pl.Series, parsed: pl.Series, warn: Callable[[str], None] | None) -> pl.Series:
    """Dates or date-times detected in the text column ``s`` (``parsed``; ``text``: its cleaned
    texts): when one is outside the years 1 to 9999 that Tafl takes in (0000-12-31), the column
    stays text and ``warn`` is told, as for numbers too long to be kept. The lowest and the highest
    value first (a cast and two sums, no query: CSV type detection looks at thousands of columns
    one at a time), the values beyond only when one is."""
    physical = parsed.alias("value").cast(pl.Int32 if parsed.dtype == pl.Date else pl.Int64)  # a fixed name, as in _clean_text
    low, high = physical.min(), physical.max()
    if low is None or not (date_outside(low, parsed.dtype) or date_outside(high, parsed.dtype)):
        return parsed
    beyond = dates_outside(parsed)
    if warn is not None:
        kind = "dates" if parsed.dtype == pl.Date else "date-times"
        example = text.alias("value").filter(beyond)[0]
        warn(f"{s.name} stays text: its {kind} are outside the years 1 to 9999 that Tafl takes in, e.g. '{example}'")
    return s


_BELOW_MICROSECONDS = r"\.[0-9]{6}[0-9]*[1-9]"  # a fraction of a second with digits below a microsecond
_BELOW_NANOSECONDS = r"\.[0-9]{9}[0-9]*[1-9]"
# Nanoseconds reach from 1677-09-21 to 2262-04-11 (Int64), and Tafl takes them in from 1677-09-22
# to 2262-04-10 (DuckDB keeps the ends for -infinity and infinity: ranges.NANOSECONDS), in microseconds
_NANOSECOND_YEARS = (-9_223_286_400_000_000, 9_223_286_399_999_999)


def _with_nanoseconds(
    name: str, text: pl.Series, values: pl.Series, parsed: pl.Series, fmt: str, warn: Callable[[str], None] | None
) -> pl.Series:
    """Date-time texts with digits below a microsecond (``parsed``: as microseconds): a column of
    nanoseconds that keeps them, when all its date-times are within the years of nanoseconds; else
    the microseconds, and ``warn`` is told. Polars doesn't refuse a date-time beyond those years as
    nanoseconds: it would give another one, so the years are checked first."""
    micros = parsed.cast(pl.Int64)
    if _NANOSECOND_YEARS[0] <= micros.min() and micros.max() <= _NANOSECOND_YEARS[1]:
        exact = _apply(text, _datetime_expr(_VALUE, fmt, "ns"))
        if exact.null_count() == text.null_count():
            cut = values.filter(values.str.contains(_BELOW_NANOSECONDS))
            if cut.len() and warn is not None:
                warn(f"{name}: the digits below a nanosecond were cut, e.g. in '{cut[0]}'")
            return exact
    if warn is not None:
        example = values.filter(values.str.contains(_BELOW_MICROSECONDS))[0]
        warn(
            f"{name}: the digits below a microsecond were cut, e.g. in '{example}': nanoseconds fit only from 1677 to "
            "2262, and the column has date-times beyond"
        )
    return parsed


def plain_numbers(s: pl.Series, decimal: str = ",") -> pl.Series:
    """Numbers typed as text (1.234,50 €, 123,45-) as ``parse_numbers`` reads them, still as text:
    without spaces, currency signs at the ends and thousands separators, with a minus first and a
    point as the decimal separator (-1234.50). The digits stay as they are: for an exact decimal
    (Decimal), or to count them. A text that is no number comes out changed in the same way."""
    return _apply_once(s, _number_text(_VALUE, decimal))


def whole_numbers_to_int(df: pl.DataFrame) -> pl.DataFrame:
    """Float columns holding only whole numbers become Int64 (Excel stores all numbers as floats)."""
    updates = []
    for name, dtype in df.schema.items():
        if dtype.is_float():
            values = df[name].alias("value").drop_nulls()  # a fixed name, as in _clean_text
            if (
                values.len()
                and not values.is_nan().any()
                and values.abs().max() < 2**53
                and (values == values.floor()).all()
            ):
                updates.append(df[name].cast(pl.Int64))
    return df.with_columns(updates)


def midnight_to_date(df: pl.DataFrame) -> pl.DataFrame:
    """Datetime columns whose values are all at 00:00:00 become Date."""
    updates = []
    for name, dtype in df.schema.items():
        if dtype == pl.Datetime:
            column = df[name].alias("value")  # a fixed name, as in _clean_text
            values = column.drop_nulls()
            if values.len() and (values.dt.truncate("1d") == values).all():
                updates.append(column.dt.date().alias(name))
    return df.with_columns(updates)


def type_label(dtype: pl.DataType) -> str:
    """The word for a type that the app shows: text, integer, number, date, ... Categories
    (Polars' Categorical and Enum) are "text", as the grid shows them; lists of any length are
    "list", records (Parquet's structs) "record" and a plugin's own values "object"."""
    if dtype == pl.String or isinstance(dtype, (pl.Categorical, pl.Enum)):
        return "text"
    if dtype.is_integer():
        return "integer"
    if dtype.is_float() or isinstance(dtype, pl.Decimal):
        return "number"
    if dtype == pl.Date:
        return "date"
    if dtype == pl.Datetime:
        return "date-time"
    if dtype == pl.Time:
        return "time"
    if dtype == pl.Boolean:
        return "true/false"
    if dtype == pl.Duration:
        return "duration"
    if dtype == pl.Null:
        return "empty"
    if isinstance(dtype, (pl.List, pl.Array)):
        return "list"
    if isinstance(dtype, pl.Struct):
        return "record"
    if dtype == pl.Object:
        return "object"
    return str(dtype).lower()


# --- local times of a time zone -----------------------------------------------------------------

# Nanoseconds since 1970 that Int64 holds: 1677-09-21 00:12:43.145224192 to 2262-04-11 23:47:16.854775807 (UTC)
_NANOSECOND_ENDS = (-(2**63), 2**63 - 1)


def _shifted(moment: pl.Expr, shift: pl.Expr) -> pl.Expr:
    """Nanoseconds (Int64) moved by ``shift`` nanoseconds (an offset of a time zone, less than a day):
    empty where the result is beyond Int64, which Polars' addition would wrap to the other end."""
    fits = pl.when(shift >= 0).then(moment <= _NANOSECOND_ENDS[1] - shift).otherwise(moment >= _NANOSECOND_ENDS[0] - shift)
    return pl.when(fits).then(moment + shift)


def local_datetimes(expr: pl.Expr, dtype: pl.Datetime, unit: str | None = None) -> pl.Expr:
    """Date-times (``expr``, of type ``dtype``) as local times without a time zone, as the grid
    shows them: those of a column with a time zone as that zone's local time (by Polars' rules),
    others as they are; in their own unit, or in ``unit`` ("us" or "ns"). Never another value:
    for a local time that nanoseconds can't hold (before 1677-09-21 00:12:43 or after 2262-04-11
    23:47:16; only a moment within a day of the ends has one), Polars' replace_time_zone(None),
    dt.date(), dt.time() and dt.truncate() give a value of the other end, without an error. Here
    such a local time is empty in nanoseconds; in microseconds every local time fits (digits below
    a microsecond are cut, toward the earlier time), so its date is
    ``local_datetimes(expr, dtype, "us").dt.date()``."""
    unit = unit or dtype.time_unit
    if dtype.time_unit == "ns" and unit == "us":  # to the microsecond first (Polars cuts toward the earlier time)
        micros = expr.dt.cast_time_unit("us")
        return micros.dt.replace_time_zone(None) if dtype.time_zone is not None else micros  # microseconds: no wrap
    if dtype.time_unit == "ns" and dtype.time_zone is not None:
        moment = expr.to_physical()  # nanoseconds since 1970 (in UTC for a time zone)
        micros = moment // 1000  # the microsecond it is in, also before 1970
        local = micros.cast(pl.Datetime("us", dtype.time_zone)).dt.replace_time_zone(None)  # microseconds: no wrap
        offset = (local.to_physical() - micros) * 1000  # the zone's offset at that moment, in nanoseconds
        return _shifted(moment, offset).cast(pl.Datetime("ns"))
    local = expr.dt.replace_time_zone(None) if dtype.time_zone is not None else expr  # milliseconds and microseconds
    return local if unit == dtype.time_unit else local.cast(pl.Datetime(unit), strict=False)  # reach beyond 1 to 9999


_A_DAY = 86_400 * 10**9  # nanoseconds: more than a time zone's offset from UTC


def local_datetimes_series(s: pl.Series, unit: str | None = None) -> pl.Series:
    """``local_datetimes`` of the date-times ``s`` as a Series of the same name. Only a moment within
    a day of the ends of nanoseconds can have a local time beyond them: without one, Polars' own
    replace_time_zone(None) is right (a wide table of short columns takes the time of the check),
    with one, the values go through ``local_datetimes`` (lazily: Polars works out its parts once)."""
    dtype, unit = s.dtype, unit or s.dtype.time_unit
    values = s.alias("value")  # a fixed name: Polars' Series methods would read a name like ^a.*$ as a pattern
    if dtype.time_unit == "ns" and dtype.time_zone is not None and unit == "ns" and s.null_count() < s.len():
        moments = values.cast(pl.Int64)  # (a cast: Series methods such as to_physical make a query each)
        if moments.min() < _NANOSECOND_ENDS[0] + _A_DAY or moments.max() > _NANOSECOND_ENDS[1] - _A_DAY:
            frame = values.to_frame().lazy()
            return frame.select(local_datetimes(pl.col("value"), dtype)).collect().to_series().alias(s.name)
    if dtype.time_unit == "ns" and unit == "us":  # to the microsecond first (Polars cuts toward the earlier time): no wrap
        micros = values.dt.cast_time_unit("us")
        return (micros.dt.replace_time_zone(None) if dtype.time_zone is not None else micros).alias(s.name)
    local = values.dt.replace_time_zone(None) if dtype.time_zone is not None else values
    return (local if unit == dtype.time_unit else local.cast(pl.Datetime(unit), strict=False)).alias(s.name)


def zoned_datetimes(expr: pl.Expr, unit: str, zone: str) -> pl.Expr:
    """Local times without a time zone (``expr``, date-times in ``unit``) as the moments of
    ``zone``: empty for a local time that a clock change there skips or repeats (no moment or two),
    and for one whose moment nanoseconds can't hold (before 1677-09-21 00:12:43 or after 2262-04-11
    23:47:16 in UTC), where Polars' replace_time_zone gives a moment of the other end, without an
    error."""
    if unit != "ns":
        return expr.dt.replace_time_zone(zone, ambiguous="null", non_existent="null")
    local = expr.to_physical()
    micros = local // 1000
    moment = micros.cast(pl.Datetime("us")).dt.replace_time_zone(zone, ambiguous="null", non_existent="null")  # no wrap
    offset = (micros - moment.to_physical()) * 1000  # the zone's offset at that local time, in nanoseconds
    return _shifted(local, -offset).cast(pl.Datetime("ns", zone))


def text_expr(expr: pl.Expr, dtype: pl.DataType) -> pl.Expr:
    """The values of ``expr`` (of type ``dtype``) as text that is the same on every PC: text as it
    is, 1234, 1.5 and 2 (not 2.0), 5.00 for an exact decimal, 2025-12-31, 2025-12-31 08:30:00
    (fractions of a second only when there are some; a time zone's local time, without the
    offset), 08:30:00.500, 1d 2h 3m, true and false, 0x01FF for binary values. Decimal numbers
    keep every digit that tells them apart (the shortest text that reads back as the same number:
    0.1, 0.30000000000000004), without an exponent (1e16 is 10000000000000000)."""
    if dtype == pl.String:
        return expr
    if dtype.is_float():
        return expr.map_batches(_float_texts, return_dtype=pl.String, is_elementwise=True)
    if dtype == pl.Datetime:
        return expr.dt.to_string("%Y-%m-%d %H:%M:%S%.f")
    if dtype == pl.Time:
        return expr.dt.to_string("%H:%M:%S%.f")
    if dtype == pl.Duration:
        return expr.dt.to_string("polars")
    if dtype == pl.Binary:  # as hex digits, as Change type writes them (and keeping the name of expr)
        return expr.bin.encode("hex").str.to_uppercase().str.replace("^", "0x")
    return expr.cast(pl.String)


def _float_texts(s: pl.Series) -> pl.Series:
    """Decimal numbers as text (see ``text_expr``). Polars writes the shortest text that reads
    back as the number (a Float32 value with its own digits: 0.1, not 0.10000000149011612); those
    with an exponent are written again with the same digits, without it: -1.5e-7 is -0.00000015,
    1e+16 is 10000000000000000."""
    text = s.cast(pl.String).alias("text")  # Polars' Series methods would read a name like ^a.*$ as a pattern
    rows = text.str.contains("e", literal=True).fill_null(False).arg_true()  # NaN and inf have no "e"
    if rows.len():
        number = text.gather(rows).str.split_exact("e", 1).struct.rename_fields(["mantissa", "exponent"])
        mantissa = pl.col("mantissa")
        digits = mantissa.str.strip_chars_start("-").str.replace(".", "", literal=True)
        point = pl.col("exponent").cast(pl.Int64) + 1  # digits before the point: 1 + the exponent
        zeros = (1 - point).clip(lower_bound=0)  # in front, so that there is a digit before the point
        point = point + zeros
        digits = digits.str.pad_start(digits.str.len_bytes() + zeros, "0").str.pad_end(point, "0")
        sign = pl.when(mantissa.str.starts_with("-")).then(pl.lit("-")).otherwise(pl.lit(""))
        written = pl.concat_str(sign, digits.str.slice(0, point), pl.lit("."), digits.str.slice(point))
        text = text.scatter(rows, number.struct.unnest().select(written.str.strip_chars_end(".")).to_series())
    return text.str.strip_suffix(".0").replace("-0", "0").alias(s.name)


def bytes_are_text(values: pl.Series) -> bool:
    """Whether all these binary values are UTF-8 text. Where binary values are used as text, a
    column with bytes that are no text gives hex digits instead (0xFF00, as ``text_expr`` writes
    them)."""
    try:
        values.cast(pl.String)
    except pl.exceptions.ComputeError:
        return False
    return True


def normalize(s: pl.Series, *, exact: bool = False) -> pl.Series:
    """Map other types to the app's standard ones (Decimal -> Int64/Float64, Int32 -> Int64, ...).

    Whole numbers, also decimals (Decimal) without decimal places, become Int64 when every value
    fits; else they keep all their digits as exact decimals (Decimal), or as text beyond their 38
    digits. With ``exact``, the other decimals keep all their digits too (they stay Decimal);
    without it they become Float64 (a formula's 1.5 * 2)."""
    dtype = s.dtype
    if isinstance(dtype, pl.Decimal) and dtype.scale:
        return s if exact else s.cast(pl.Float64)
    if isinstance(dtype, pl.Decimal) or dtype in (pl.Int128, pl.UInt128):
        try:
            return s.cast(pl.Int64)
        except Exception:  # does not fit into Int64
            return _exact_whole_numbers(s)
    if dtype.is_integer() and dtype not in (pl.Int64, pl.UInt64):
        return s.cast(pl.Int64)
    if dtype == pl.Float32:
        return s.cast(pl.Float64)
    if dtype == pl.Null or isinstance(dtype, (pl.Categorical, pl.Enum)):  # categories also of a name of their own
        return s.cast(pl.String)
    return s


def _exact_whole_numbers(s: pl.Series) -> pl.Series:
    """Whole numbers beyond Int64 as exact decimals, or as text when one has more than their 38
    digits (a Decimal from DuckDB's HUGEINT can hold 39)."""
    exact = (s.cast(pl.Int128) if isinstance(s.dtype, pl.Decimal) else s).cast(pl.Decimal(38, 0), strict=False)
    if exact.null_count() > s.null_count():
        return s.cast(pl.String)
    return s if isinstance(s.dtype, pl.Decimal) else exact


# --- sorting ---------------------------------------------------------------------------------


def text_sort_key(texts: pl.Expr | pl.Series) -> pl.Expr | pl.Series:
    """A key that sorts text like Excel: upper and lower case count the same, letters with
    accents sort with their base letter (ä with a, é with e), ß like ss. Sort with
    ``maintain_order=True`` so that values with the same key keep their order.

    For an expression the key is an expression, for a Series a Series (that one is worked out
    right away)."""
    if isinstance(texts, pl.Series):
        return _text_keys(texts)
    return texts.map_batches(_text_keys, return_dtype=pl.String, is_elementwise=True)


def _text_keys(s: pl.Series) -> pl.Series:
    name, s = s.name, s.alias("text")  # a fixed name: Polars' Series methods would read a name like ^a.*$ as a pattern
    if s.len() > 2 * _SAMPLE:
        sample = s.gather_every(s.len() // _SAMPLE)
        if 2 * sample.n_unique() < sample.len():  # many repeated values: each one is worked out once
            values = s.unique().drop_nulls()
            return s.replace_strict(values, _keys(values), default=None, return_dtype=pl.String).alias(name)
    return _keys(s).alias(name)


def _keys(s: pl.Series) -> pl.Series:
    """The keys of ``text_sort_key``. Plain ASCII only needs lower case and most Latin letters a
    table: only the other texts go through Unicode's decomposition, the slow part."""
    keys = s.str.to_lowercase()
    others = _not_ascii(s)
    if others.len():
        latin = keys.gather(others).str.replace_many(_latin_keys())
        rest = _not_ascii(latin)
        if rest.len():
            latin = latin.scatter(rest, _unicode_keys(s.gather(others).gather(rest)))
        keys = keys.scatter(others, latin)
    return keys


def _unicode_keys(s: pl.Series) -> pl.Series:
    folded = s.str.normalize("NFKD").str.to_lowercase().str.replace_all(r"\p{M}+", "")
    return folded.str.replace_many(list(_FOLD), list(_FOLD.values()))


@functools.cache
def _latin_keys() -> dict[str, str]:
    """The characters of ``_LATIN`` whose key is plain ASCII (é: e, Ł: l, ß: ss, an accent: none),
    with that key. A character's key doesn't depend on the characters around it, and it is also
    the key of its capital letter."""
    chars = pl.Series([chr(c) for start, end in _LATIN for c in range(start, end)], dtype=pl.String)
    return {c: key for c, key in zip(chars, _unicode_keys(chars), strict=True) if key.isascii()}


def _not_ascii(s: pl.Series) -> pl.Series:
    """The rows of the texts with other characters than ASCII (those take more than a byte)."""
    return (s.str.len_bytes() != s.str.len_chars()).arg_true()


def text_key(text: str) -> str:
    """``text_sort_key`` for one text, e.g. to sort a Python list."""
    folded = unicodedata.normalize("NFKD", text).lower()
    folded = "".join(ch for ch in folded if not unicodedata.category(ch).startswith("M"))
    return "".join(_FOLD.get(ch, ch) for ch in folded)


# --- formatting ------------------------------------------------------------------------------


def format_dates(s: pl.Series, fmt: str) -> pl.Series:
    """Date/Datetime -> text, e.g. ``dd.mm.yyyy``."""
    return s.alias("value").dt.strftime(to_strftime(fmt)).alias(s.name)  # a fixed name, as in _clean_text


def format_numbers(s: pl.Series, fmt: str = "", decimal: str = ",") -> pl.Series:
    """Numbers -> text with an Excel-style format: ``0``, ``0.00``, ``#,##0.00``, ``00000``,
    ``0%``, ``#,##0.00 €``, ``"No. "0``.

    An empty format writes the number as it is. ``decimal`` is the decimal separator of the
    result; the thousands separator is the other one of ``.`` and ``,``. Text before and after
    the digits is written as it is (in quotes if it contains format codes); ``%`` multiplies by
    100. Sections separated by ``;`` are for positive numbers, negative numbers and zero; colors
    in [ ] are left out.
    """
    sections = _number_sections(fmt)
    swap = str.maketrans({",": ".", ".": ","}) if decimal == "," else None
    if sections is None and s.dtype == pl.Float32:  # its own digits, as text_expr writes them: 0.1, not 0.1000000015
        text = text_expr(_VALUE, pl.Float32).str.replace("NaN", "nan", literal=True)  # NaN as Python writes it
        return _apply(s, text.str.replace(".", ",", literal=True) if swap else text)

    def one(value) -> str:
        if sections is None or value != value or value in _INFINITE:
            text = str(value) if isinstance(value, int) else _plain_float(value)
            return text.translate(swap) if swap else text
        number = value if isinstance(value, Decimal) else Decimal(repr(value))
        section = sections[0]
        if number < 0 and len(sections) > 1:
            section, number = sections[1], number.copy_negate()  # the section writes its own minus, if any
        elif number == 0 and len(sections) > 2:
            section = sections[2]
        if section.spec is None:  # a section without digits: only its text
            return section.prefix
        scaled = number.scaleb(section.scale, context=_DECIMAL_CONTEXT)  # the default context keeps 28 digits
        rounded = scaled.quantize(section.quantum, context=_DECIMAL_CONTEXT)
        text = format(rounded, section.spec)
        sign = "-" if text.startswith("-") else ""
        if section.min_digits > 1 or sign:
            whole, dot, fraction = text.removeprefix("-").partition(".")
            text = whole.zfill(section.min_digits) + dot + fraction
        return sign + section.prefix + (text.translate(swap) if swap else text) + section.suffix

    return s.map_elements(one, return_dtype=pl.String, skip_nulls=True).alias(s.name)


@dataclass(frozen=True)
class _NumberSection:
    prefix: str
    suffix: str = ""
    spec: str | None = None  # for format(); None: no digits, only text
    quantum: Decimal = Decimal(1)  # the last decimal place
    min_digits: int = 0
    scale: int = 0  # a power of ten: each % multiplies by 100, each comma after the digits divides by 1000


def _number_sections(fmt: str) -> list[_NumberSection] | None:
    fmt = fmt.strip()
    if not fmt or fmt.lower() in ("general", "standard", "@"):
        return None
    parts: list[list[str]] = [[]]
    for token in _NUMBER_TOKEN.findall(fmt):
        if token == ";":
            parts.append([])
        else:
            parts[-1].append(token)
    sections = [_number_section(fmt, tokens) for tokens in parts[:3]]
    if sections[0].spec is None:
        raise ActionError(f"The number format “{fmt}” has no digits: use 0 or # for them, e.g. 0.00")
    return sections


def _number_section(fmt: str, tokens: list[str]) -> _NumberSection:
    if any(re.fullmatch(r"[eE][+-]", t) for t in tokens):
        raise ActionError(f"The number format “{fmt}”: numbers with an exponent (E+) are not supported")
    digits = [i for i, t in enumerate(tokens) if t in ("0", "#", "?")]
    if not digits:
        return _NumberSection(_format_text(fmt, tokens))
    first, last = digits[0], digits[-1]
    if first > 0 and tokens[first - 1] == ".":
        first -= 1
    number = tokens[first : last + 1]
    point = number.index(".") if "." in number else len(number)
    whole, fraction = number[:point], number[point + 1 :]
    if "," in fraction:  # #.##0,00
        raise ActionError(
            f"The number format “{fmt}”: write it with a comma for thousands and a point for decimals, "
            "as in Excel's codes: #,##0.00 (the result can still use a decimal comma)"
        )
    if any(t not in ("0", "#", "?", ",") for t in whole) or any(t not in ("0", "#", "?") for t in fraction):
        raise ActionError(f"The number format “{fmt}” has text between its digits: write text before or after them")
    end = last + 1
    while end < len(tokens) and tokens[end] == ",":
        end += 1
    return _NumberSection(
        prefix=_format_text(fmt, tokens[:first]),
        suffix=_format_text(fmt, tokens[end:]),
        spec=f"{',' if ',' in whole else ''}.{len(fraction)}f",
        quantum=Decimal(1).scaleb(-len(fraction)),
        min_digits=whole.count("0"),
        scale=2 * tokens.count("%") - 3 * (end - last - 1),
    )


def _format_text(fmt: str, tokens: list[str]) -> str:
    """The text that a part of a number format writes as it is."""
    out = []
    for token in tokens:
        if len(token) >= 2 and token[0] == token[-1] == '"':
            out.append(token[1:-1])
        elif len(token) == 2 and token[0] in "\\_*":
            out.append({"\\": token[1], "_": " ", "*": ""}[token[0]])  # _x: a space as wide as x
        elif token.startswith("[") and token.endswith("]"):
            inner = token[1:-1]
            if inner.startswith("$"):  # [$€-407]: a currency sign and a language
                out.append(inner[1:].split("-")[0])
            elif not _COLORS.fullmatch(inner):
                raise ActionError(f"The number format “{fmt}”: {token} is not supported")
        else:
            out.append(token)
    return "".join(out)


def _plain_float(value: float | Decimal) -> str:
    """A number as it is: a decimal number with up to 10 decimal places, an exact decimal with all
    its digits. (``format_numbers`` writes 32-bit numbers with their own digits, as text_expr.)"""
    if value != value or value in (float("inf"), float("-inf")):
        return str(value)
    if isinstance(value, Decimal):  # all its digits
        text = format(value, "f")
        text = text.rstrip("0").rstrip(".") if "." in text else text
    elif value and -_TINY < value < _TINY and (tiny := _tiny_float(value)) is not None:
        text = tiny
    else:
        text = f"{value:.10f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


_TINY = 0.0001  # below it, 10 decimal places can write a number as 0, or without some of its digits


def _tiny_float(value: float) -> str | None:
    """A number between -0.0001 and 0.0001 (not 0) with all its digits, without an exponent, as
    ``text_expr`` writes it (1e-12 is 0.000000000001), when 10 decimal places don't write them all;
    else None. As in the grid, a digit that only comes from computing in binary is none: a 64-bit
    number counts with 15 digits (0.00003 can be 2.9999999999999997e-05, and stays 0.00003)."""
    mantissa, _, exponent = repr(value).partition("e")  # with an exponent below 0.0001: 1.25e-05
    digits, power = mantissa.lstrip("-").replace(".", ""), int(exponent)
    counted = len(digits), power
    if len(digits) > 15:
        shown, _, shown_power = f"{abs(value):.15g}".partition("e")
        if not shown_power:  # with 15 digits it is 0.0001 (0.0003 / 3 is 9.999999999999999e-05)
            return None
        counted = len(shown.replace(".", "")), int(shown_power)
    if counted[0] - 1 - counted[1] <= 10:  # the decimal places that its digits need
        return None
    return ("-" if value < 0 else "") + "0." + "0" * (-power - 1) + digits


# --- internals -------------------------------------------------------------------------------


def _clean_text(s: pl.Series) -> pl.Series:
    text = s.cast(pl.String).alias("text").str.strip_chars()  # Polars' Series methods would read a name like ^a.*$ as a pattern
    return pl.select(pl.when(pl.lit(text) == "").then(None).otherwise(pl.lit(text)).alias(s.name)).to_series()


def _apply(s: pl.Series, expr: pl.Expr) -> pl.Series:
    """``expr``, written for the column ``_VALUE``, calculated for the values of ``s``."""
    return pl.DataFrame([s.alias("value")]).select(expr.alias(s.name)).to_series()


_ONCE = 10_000  # from so many values on, a query that works out each part of an expression once is quicker
_ONCE_PART = 1 << 15  # the values of such a query at a time: with 131,072 a million long texts took 300 MB more


def _apply_once(s: pl.Series, expr: pl.Expr) -> pl.Series:
    """``_apply`` for an expression that uses its parts several times, as ``_number_text`` does:
    for many values, a lazy query works each part out once (an eager select did it for each use,
    six times as long for a million values); for a few, the eager select is quicker. The query
    keeps the parts it works out once until its end, so it runs in parts of the values (a million
    long texts at once took 300 MB more)."""
    if s.len() < _ONCE:
        return _apply(s, expr)
    query = pl.DataFrame([s.alias("value")]).lazy()
    parts = [query.slice(start, _ONCE_PART).select(expr.alias(s.name)).collect().to_series() for start in range(0, s.len(), _ONCE_PART)]
    return parts[0] if len(parts) == 1 else pl.concat(parts)


def _number_text(expr: pl.Expr, decimal: str) -> pl.Expr:
    """A number typed as text, without spaces, currency signs and thousands separators, with a
    leading minus and a point as the decimal separator. The currency sign can be at either end, also
    after the sign (-$3.00 and -€3,00 are -3, as the imports read them), and a number can start
    with its decimal separator (,5 is 0.5)."""
    thousands = "." if decimal == "," else ","
    text = _bare_number(expr)
    text = (
        pl.when(text.str.contains(_GROUPED[decimal]))
        .then(text.str.replace_all(thousands, "", literal=True))
        .otherwise(text)
    )
    return text.str.replace(",", ".", literal=True) if decimal == "," else text


def _bare_number(expr: pl.Expr) -> pl.Expr:
    """A number typed as text without spaces and currency signs, with its minus at the start:
    -$3.00, -€1.000, 1.000 € and 1.000- are -3.00, -1.000, 1.000 and -1.000. ``_number_text`` and
    ``decimal_separator`` read its separators."""
    text = expr.cast(pl.String).str.strip_chars().str.replace_all(_SPACES, "").str.strip_chars(_CURRENCY)
    text = text.str.replace(f"^([+-])[{_CURRENCY}]", "${1}")  # the sign before the currency sign: -$3.00
    return pl.when(text.str.ends_with("-")).then(pl.lit("-") + text.str.strip_suffix("-")).otherwise(text)


def _too_long(s: pl.Series, examples: pl.Series, warn: Callable[[str], None] | None) -> pl.Series:
    if warn is not None:
        warn(f"{s.name} stays text: its numbers are too long to be kept exactly, e.g. '{examples[0]}'")
    return s


def _date_expr(text: pl.Expr, code: str) -> pl.Expr:
    parsed = text.str.to_date(code, strict=False)
    return _excel_years(parsed) if "%y" in code else parsed


def _datetime_expr(text: pl.Expr, code: str, time_unit: str = "us") -> pl.Expr:
    parsed = text.str.to_datetime(code, strict=False, time_unit=time_unit)
    return _excel_years(parsed) if "%y" in code else parsed


def _excel_years(parsed: pl.Expr) -> pl.Expr:
    """Dates read with a two-digit year, in the century Excel gives them: 00-29 are 2000-2029,
    30-99 are 1930-1999."""
    short = parsed.dt.year() % 100
    return parsed.dt.replace(year=pl.when(short < 30).then(short + 2000).otherwise(short + 1900))


def _has_time(code: str) -> bool:
    return any(c in code for c in ("%H", "%I", "%M", "%S", "%-H", "%-I", "%p"))
