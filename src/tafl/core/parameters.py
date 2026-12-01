"""The values of a project's parameters, and filling them into the settings of a step."""

from __future__ import annotations

import datetime as dt
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from decimal import Decimal
from typing import Any

import polars as pl

from tafl.api import ActionError, Cancelled, P, dtypes, expressions, ranges
from tafl.api.parameters import (
    NAME,
    PLACE,
    DateTimeText,
    Failed,
    Fixed,
    _fixed_all,
    as_text,
    fill_formula,
    fill_setting,
    fill_sql,
    fill_text,
    formula_places,
    plain,
    too_long_number,
    unknown,
)
from tafl.api.params import Param, is_visible, resolve

from .cancel import stopping
from .project import NAME_CHARACTERS, Project

TIME_LIMIT = 5.0  # seconds a parameter's formula may take
NOT_WORKED_OUT = "not worked out in protected view"
# A date-time parameter is a Python date-time, which keeps microseconds: in formulas, SQL and settings
_KEEPS = "digits below a microsecond, which a date-time parameter doesn't keep"
# The digits of a second, before an offset: 02:30:00.1234567, 02:30:00,1234567Z, 20261025T023000.1234567+0200,
# 02:30:00.1234567+05:30:15.5 (Python takes an offset with seconds too)
_FRACTION = re.compile(r"[0-9]{2}[.,]([0-9]+)(?:\s*(?:[zZ]|[+-][0-9:.]+))?$")


def _below_microseconds(text: str) -> bool:
    """Whether a date-time typed as a fixed value has digits below a microsecond that aren't 0
    (2026-10-25 02:30:00.1234567, also with a comma and in the compact form 20261025T023000.1234567):
    Python reads it without them."""
    fraction = _FRACTION.search(text.strip())
    return fraction is not None and fraction[1][6:].strip("0") != ""
# The settings that get the values as text (P.Code with a language other than SQL too)
_TEXTS = (P.Text, P.File, P.Folder, P.Column, P.Columns)

SqlFill = Callable[[str, Mapping[str, Any]], str]
SqlSpans = Callable[[str], list[tuple[int, int, str]]]


def values(project: Project, overrides: Mapping[str, str] | None = None, *, limit: float = TIME_LIMIT) -> dict[str, Any]:
    """Name -> value of each parameter, in their order: fixed values typed (a ``Fixed``),
    formulas calculated (a formula can use the parameters above it, and may take ``limit``
    seconds). ``overrides`` (e.g. from ``tafl run --set``) replace the values written in the
    project; a value that can't be worked out is a Failed. A formula that fails with an
    override of another type than the project's value says so. Stopping the work while a
    formula runs (see ``cancel.stopping_queries``) raises Cancelled."""
    given = {name.strip().lower(): value for name, value in (overrides or {}).items()}
    names = [parameter.name.strip().lower() for parameter in project.parameters]
    texts = [given.get(names[index], parameter.value) for index, parameter in enumerate(project.parameters)]
    fixed_values = _fixed_values([text for text in texts if not text.lstrip().startswith("=")])  # all at once
    found: dict[str, Any] = {}
    own: dict[str, Any] | None = None  # the values without the overrides, worked out when needed
    for index, parameter in enumerate(project.parameters):
        text = texts[index]
        value = fixed_values[text] if text in fixed_values else _value(text, found, names[index:], limit)
        if isinstance(value, Failed) and given and text.lstrip().startswith("="):
            if own is None:
                own = values(project, limit=limit)
            value = _override_hint(value, text.lstrip()[1:], found, own, given)
        found[parameter.name] = value
    return found


def written(project: Project) -> dict[str, Any]:
    """``values`` with nothing worked out, for protected view: the fixed values as typed, and a
    Failed for each formula."""
    fixed_values = _fixed_values([parameter.value for parameter in project.parameters if not parameter.value.lstrip().startswith("=")])
    return {
        parameter.name: Failed(NOT_WORKED_OUT) if parameter.value.lstrip().startswith("=") else fixed_values[parameter.value]
        for parameter in project.parameters
    }


def _fixed_values(texts: Sequence[str]) -> dict[str, Any]:
    """Fixed values (text -> its ``Fixed``), with one query for all the date-times with a time zone
    among them: one each took about 1.3 ms. A date-time with digits below a microsecond is a
    Failed: a date-time parameter keeps microseconds; so is a value beyond Tafl's ranges
    (``_in_range``, and ``_zoned_years`` for a date-time with an offset)."""
    found: dict[str, Any] = {}
    for text, value in zip(texts, _fixed_all(texts), strict=True):
        if isinstance(value.value, dt.datetime) and _below_microseconds(value.text):
            found[text] = Failed(f"'{value.text}' has {_KEEPS}: write at most 6 digits after the seconds")
        elif (beyond := _zoned_years(text, value)) is not None:  # Python has no date-time beyond the year 9999
            found[text] = Failed(beyond)
        else:
            found[text] = _in_range(value)
    return found


def problems(project: Project, overrides: Mapping[str, str] | None = None, *, ignore_unused: bool = False) -> list[str]:
    """Names that can't be used, twice the same name, and overrides for no parameter. With
    ``ignore_unused``, a name that can't be used is no problem as long as nothing uses it
    (see ``ignored``)."""
    found, seen = [], set()
    for parameter in project.parameters:
        name = parameter.name
        if (problem := _name_problem(name)) is not None:
            if not (ignore_unused and not used(project, name)):
                found.append(problem)
        elif name.strip().lower() in seen:
            found.append(f"There are two parameters named '{name}'")
        seen.add(name.strip().lower())
    for name in overrides or {}:
        if name.strip().lower() not in seen:
            listed = ", ".join(p.name for p in project.parameters) or "none"
            found.append(f"The project has no parameter '{name}' (its parameters: {listed})")
    return found


def ignored(project: Project) -> list[str]:
    """Warnings for the parameters whose names can't be used, but that nothing uses: a
    calculation can do without them."""
    return [
        f"{problem}. Nothing uses it, so it is ignored"
        for parameter in project.parameters
        if (problem := _name_problem(parameter.name)) is not None and not used(project, parameter.name)
    ]


def used(project: Project, name: str) -> bool:
    """Whether a step, a connection or a parameter's value has ``{name}`` (upper and lower case
    and the spaces around the name don't matter)."""
    place = re.compile(r"\{\s*" + re.escape(name.strip()) + r"\s*\}", re.IGNORECASE)
    found = [
        *(step.params for table in project.tables for step in table.steps),
        *(connection.settings for connection in project.connections),
        *(parameter.value for parameter in project.parameters),
    ]
    return any(place.search(text) for text in _strings(found))


def fill(params: Sequence[Param], raw: Mapping[str, Any], values: Mapping[str, Any], sql: SqlFill = fill_sql) -> dict[str, Any]:
    """The settings ``raw`` of a step with ``{Name}`` filled in where they are shown: in formulas
    typed values, in SQL typed values written by ``sql`` (e.g. ``Connector.fill_sql``), in all
    other texts the values as text. Hidden settings stay as they are."""
    if not values:
        return dict(raw)
    filled = dict(raw)
    shown = _shown(params, raw)
    for param in params:
        if param.key in filled and is_visible(param, shown):
            filled[param.key] = _fill_value(param, filled[param.key], values, sql)
    return filled


def keyed(value: Any) -> Any:
    """Filled-in settings as the cache key of a step takes them: a date-time parameter's value (a
    ``DateTimeText``) is another value than the same text typed, and the first of two moments with
    the same local time (its fold is 0, see ``DateTimeText``) another value than the second."""
    if isinstance(value, DateTimeText):
        if not value.value.fold:
            return {"date-time parameter": str(value), "fold": 0}
        return {"date-time parameter": str(value)}
    if isinstance(value, dict):
        return {key: keyed(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [keyed(item) for item in value]
    return value


def unknown_names(
    params: Sequence[Param], raw: Mapping[str, Any], values: Mapping[str, Any], sql_spans: SqlSpans | None = None
) -> list[str]:
    """Names in ``{…}`` that are no parameter, in the shown texts, paths, column names and SQL of
    the settings ``raw`` (they are left as they are; formulas report them as an error). The
    texts, names and comments of SQL are found by ``sql_spans`` (e.g. ``Connector.sql_spans``)."""
    found = []
    for param, text in _texts(params, raw):
        sql = isinstance(param, P.Code) and param.language == "sql"
        if sql or (isinstance(param, _TEXTS) and not isinstance(param, P.Expression)):
            spans = sql_spans(text) if sql and sql_spans is not None else None
            found += unknown(text, values, sql=sql, spans=spans)
    return list(dict.fromkeys(found))


def renamed(value: Any, renames: Mapping[str, str]) -> Any:
    """A step's settings with ``{Old}`` written as ``{New}`` for each renamed parameter (old
    name -> new name; upper and lower case of the old name don't matter)."""
    if isinstance(value, dict):
        return {key: renamed(item, renames) for key, item in value.items()}
    if isinstance(value, list):
        return [renamed(item, renames) for item in value]
    if not isinstance(value, str) or "{" not in value:
        return value
    folded = {old.strip().lower(): new for old, new in renames.items()}
    return PLACE.sub(lambda m: "{" + folded[m[1].strip().lower()] + "}" if m[1].strip().lower() in folded else m[0], value)


def value_label(value: Any) -> str:
    """The word for the type of a parameter's value."""
    value = plain(value)
    if isinstance(value, bool):
        return "true/false"
    if isinstance(value, int):
        return "whole number"
    if isinstance(value, float | Decimal):
        return "number"
    if isinstance(value, dt.datetime):
        return "date-time"
    if isinstance(value, dt.date):
        return "date"
    if value is None:
        return "empty"
    return "text"


def _name_problem(name: str) -> str | None:
    if len(name) > NAME_CHARACTERS:
        return f"The parameter name '{name[:39]}…' can't be used: it has {len(name):,} characters, at most {NAME_CHARACTERS:,}"
    if name != name.strip() and name.strip():
        return f"The parameter name '{name}' can't be used: it starts or ends with a space"
    if not NAME.fullmatch(name):
        rule = "only letters A-Z, digits, _ and spaces, starting with a letter or _"
        return f"The parameter name '{name}' can't be used: {rule}"
    return None


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


def _override_hint(
    failed: Failed, formula: str, found: Mapping[str, Any], own: Mapping[str, Any], given: Mapping[str, str]
) -> Failed:
    """The error of a formula, saying which override it uses has another type than the
    project's own value of that parameter (e.g. --set Day=yesterday for a date)."""
    for _start, _end, name, place in formula_places(formula):
        key = next((k for k in found if k.strip().lower() == name.strip().lower()), None)
        if place != "formula" or key is None or key.strip().lower() not in given:
            continue
        value, before = found[key], own.get(key)
        if isinstance(value, Failed) or isinstance(before, Failed) or value_label(value) == value_label(before):
            continue
        hint = f"{{{key}}} was given as '{as_text(value)}', {_a(value_label(value))}"
        return Failed(f"{failed.message.rstrip('.')} ({hint}, but the project's value is {_a(value_label(before))})")
    return failed


def _a(label: str) -> str:
    return {"true/false": "true or false", "empty": "empty"}.get(label, f"a {label}")


def _shown(params: Sequence[Param], raw: Mapping[str, Any]) -> Mapping[str, Any]:
    """The values that decide which settings are shown: the stored ones, else the defaults."""
    try:
        return resolve(params, raw)
    except Exception:  # a broken value: the action reports it
        return raw


def _fill_value(param: Param, value: Any, values: Mapping[str, Any], sql: SqlFill) -> Any:
    if isinstance(param, P.List):
        if not isinstance(value, list):
            return value
        return [fill(param.fields, item, values, sql) if isinstance(item, dict) else item for item in value]
    if isinstance(value, list):
        return [_fill_value(param, item, values, sql) for item in value]
    if not isinstance(value, str) or "{" not in value:
        return value
    if isinstance(param, P.Expression):
        return fill_formula(value, values)
    if isinstance(param, P.Code) and param.language == "sql":
        return sql(value, values)
    if isinstance(param, P.Text) and not isinstance(param, P.Code):  # a date-time parameter alone has its value too
        return fill_setting(value, values)
    if isinstance(param, _TEXTS):
        return fill_text(value, values)
    return value


def _texts(params: Sequence[Param], raw: Mapping[str, Any]) -> Iterator[tuple[Param, str]]:
    """The shown settings that are texts (also in lists and in the rows of a P.List)."""
    shown = _shown(params, raw)
    for param in params:
        value = raw.get(param.key)
        if not is_visible(param, shown):
            continue
        if isinstance(param, P.List):
            for row in value if isinstance(value, list) else ():
                if isinstance(row, dict):
                    yield from _texts(param.fields, row)
            continue
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, str) and "{" in item:
                yield param, item


def _value(text: str, earlier: Mapping[str, Any], names: Sequence[str], limit: float) -> Any:
    """The value of a parameter; ``names`` are its own (folded) name and those below it."""
    if not text.lstrip().startswith("="):
        return _fixed_values([text])[text]
    formula = text.lstrip()[1:]
    above = {name.strip().lower() for name in earlier}
    for _start, _end, name, _place in formula_places(formula):
        folded = name.strip().lower()
        if folded in above:
            continue
        if folded == names[0]:
            return Failed("a parameter's formula can't use itself")
        if folded in names:
            return Failed(f"{{{name}}} is below this parameter: a formula can only use the parameters above it")
    try:
        formula = fill_formula(formula, earlier)
    except ActionError as e:
        return Failed(str(e))
    return _calculated(formula, limit)


_EPOCH = dt.datetime(1970, 1, 1)
_MICROSECOND = dt.timedelta(microseconds=1)


def _zoned_years(text: str, value: Fixed) -> str | None:
    """For a fixed date-time with an offset (2026-10-01 08:30+02:00), which is a moment, and the
    local time of this PC as a parameter (as NOW() in a formula; ``value``, the text itself when that
    is beyond the years 1 to 9999): why it can't be one. Tafl takes in the years 1 to 9999 both by
    the moment in UTC, as for a formula's date-time with a time zone (9999-12-31 23:30-05:00 is
    10000-01-01 04:30 UTC), and in that local time (9999-12-31 23:30+00:00 is in the year 10000 in
    Berlin). The moment from its numbers, which Python's date-times can't give beyond the year 9999;
    the local time as formulas work it out (DuckDB's rules). None for other values."""
    value_text = text.strip()
    if not ("T" in value_text or " " in value_text):
        return None
    try:
        stamp = dt.datetime.fromisoformat(value_text)
    except ValueError:
        return None
    if stamp.utcoffset() is None:
        return None
    micros = (stamp.replace(tzinfo=None) - _EPOCH) // _MICROSECOND - stamp.utcoffset() // _MICROSECOND
    if ranges.date_outside(micros, pl.Datetime("us")):
        shown = ranges.text_of(micros, pl.Datetime("us"))
        return f"'{value_text}' is {shown} UTC, outside the years 1 to 9999 that Tafl takes in (a date-time with a time zone also in UTC)"
    if not isinstance(value.value, str):  # its local time is a date-time of Python: inside
        return None
    seconds, rest = divmod(micros, 1_000_000)
    try:
        sql = "SELECT year(CAST(to_timestamp(?) AS TIMESTAMP) + to_microseconds(?))"  # whole seconds: no digit lost
        year = expressions._connection().execute(sql, [seconds, rest]).fetchone()[0]
    except Exception:  # e.g. stopped: the value is worked out as before
        return None
    if ranges.FIRST_YEAR <= year <= ranges.LAST_YEAR:
        return None
    return (
        f"'{value_text}' is in the year {year} in the local time of this PC, which a date-time parameter has (as NOW() in "
        "a formula), and Tafl takes in the years 1 to 9999: write it in local time, without the offset"
    )


def _in_range(value: Fixed) -> Any:
    """A fixed value, or a Failed when it is a decimal number beyond decimal numbers (1.0e400
    is infinite), or a number of more digits than Tafl takes in (``too_long_number``): in a formula
    and in SQL the value counts, and decides which rows match. (A number of more than 15
    significant digits is an exact decimal, see ``typed``: only a use as a decimal number that
    would lose some of them stops.)"""
    if isinstance(value.value, str) and too_long_number(value.text):
        return Failed(f"{ranges.typed_too_long(value.text)}. As text, write it with a formula: ='{value.text}'")
    if isinstance(value.value, float):
        problem = ranges.typed_float_problem(value.text, value.value, None)
        if problem is not None:
            return Failed(f"{problem}. As text, write it with a formula: ='{value.text}'")
    return value


def _calculated(formula: str, limit: float) -> Any:
    """The value of a formula. One that takes longer than ``limit`` seconds is stopped: a timer
    interrupts DuckDB on this thread, again and again until the formula is over (DuckDB forgets
    an interrupt that comes between two queries). A formula that fails while the work is being
    stopped (see ``cancel.stopping_queries``, e.g. Ctrl+C on the command line) has no error:
    it raises Cancelled."""
    con = expressions._connection()
    lock = threading.Lock()
    running, late = True, False

    def interrupt() -> None:
        nonlocal late
        while True:
            with lock:  # never after the formula is over: it would stop the next query on this thread
                if not running:
                    return
                late = True
                con.interrupt()
            time.sleep(0.05)

    timer = threading.Timer(limit, interrupt)
    timer.daemon = True
    timer.start()
    try:  # a date-time with a time zone (NOW()) as its moment: a local time alone can be two of them;
        # exact: a value that loses digits would compare with other rows
        result = expressions._evaluate_zoned(pl.DataFrame({"__one": [0]}), formula, exact=True)
    except Exception as e:
        if stopping():
            raise Cancelled() from None
        if late:
            return Failed(f"the formula took longer than {limit:g} seconds")
        message = str(e) if isinstance(e, ActionError) else f"{type(e).__name__}: {e}"
        return Failed(message.split("\nFormula:")[0].removeprefix("Formula error: "))
    finally:
        timer.cancel()
        with lock:
            running = False
    problem = _outside_years(result)
    if problem is not None:
        return Failed(problem)
    value = result[0]
    if result.dtype == pl.Datetime and result.dtype.time_unit == "ns" and (result.dt.nanosecond() % 1000).fill_null(0)[0]:
        shown = pl.select(dtypes.text_expr(pl.lit(result), result.dtype)).item()
        return Failed(f"the formula's date-time {shown} has {_KEEPS}: write CAST(... AS TIMESTAMP) around it")
    if result.dtype == pl.Time and (result.cast(pl.Int64) % 1000).fill_null(0)[0]:  # TIME_NS: Python's time ends there too
        shown = pl.select(dtypes.text_expr(pl.lit(result), result.dtype)).item()
        return Failed(
            f"the formula's time {shown} has digits below a microsecond, which a time parameter doesn't keep: write "
            "CAST(... AS TIME) around it"
        )
    if isinstance(value, dt.datetime):  # this PC's local time, whose fold tells the two moments of a repeated hour apart
        try:
            local = expressions._local_time(value)
        except ActionError as e:  # e.g. stopped
            if stopping():
                raise Cancelled() from None
            return Failed(str(e))
        if local is None:
            return Failed(
                f"the formula's date-time {value.replace(tzinfo=None).isoformat(sep=' ')} UTC is, in the local time of this PC, "
                "which a date-time parameter has, outside the years 1 to 9999 that Tafl takes in"
            )
        return local
    if isinstance(value, Decimal) and result.dtype.scale:  # one that a decimal number doesn't keep: all its digits,
        return value  # as a fixed value of more than 15 significant digits
    return int(value) if isinstance(value, Decimal) else value  # a whole number beyond Int64: an int, as a typed one


# The years 1 to 9999 that Tafl takes in: days and seconds since 1970 (UTC), the end not included
_DAYS = (-719_162, 2_932_897)
_SECONDS = (-62_135_596_800, 253_402_300_800)
_PER_SECOND = {"ms": 1_000, "us": 1_000_000, "ns": 1_000_000_000}


def _outside_years(result: pl.Series) -> str | None:
    """Why a formula's date or date-time can't be a parameter: it is beyond the years 1 to 9999
    (one with a time zone by its moment, in UTC), which Python's dates don't reach either (they
    raised an error of their own, which stopped all tables). None for other values."""
    dtype = result.dtype
    if dtype not in (pl.Date, pl.Datetime):
        return None
    raw = result.to_physical()[0]
    if raw is None:
        return None
    if dtype == pl.Date:
        if _DAYS[0] <= raw < _DAYS[1]:
            return None
        what, sql, zone = "date", "SELECT CAST(DATE '1970-01-01' + CAST(? AS INTEGER) AS VARCHAR)", ""
    elif dtype.time_unit == "ns" and abs(raw) == 2**63 - 1:  # DuckDB's infinity: its last nanosecond is one earlier
        return "the formula's date-time is outside the years 1 to 9999 that Tafl takes in"
    else:
        per_second = _PER_SECOND[dtype.time_unit]
        if _SECONDS[0] * per_second <= raw < _SECONDS[1] * per_second:
            return None
        raw = raw * 1_000_000 // per_second  # microseconds
        what, sql, zone = "date-time", "SELECT CAST(make_timestamp(CAST(? AS BIGINT)) AS VARCHAR)", " UTC" if dtype.time_zone else ""
    try:
        shown = f" {expressions._connection().execute(sql, [raw]).fetchone()[0]}{zone}"
    except Exception:  # e.g. infinity: the message without the value
        shown = ""
    return f"the formula's {what}{shown} is outside the years 1 to 9999 that Tafl takes in"
