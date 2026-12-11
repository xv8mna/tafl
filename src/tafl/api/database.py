"""Database connections: connector plugins and the open-connection wrapper actions use."""

from __future__ import annotations

import datetime as dt
import decimal
import re
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

import polars as pl

from . import ranges
from .errors import NO_MEMORY, ActionError, Cancelled, TaflError
from .names import col
from .parameters import fill_sql, sql_literal, sql_spans
from .params import Bool, Param, Params, ValidationContext, is_visible, resolve

if TYPE_CHECKING:
    from .context import Context

DtypeFor = Callable[[Sequence[Any]], "pl.DataType | None"]

# "No such table" in the words of SQLite, SQL Server, PostgreSQL, MySQL, Oracle, DuckDB, ...
_MISSING_TABLE = re.compile(
    r"no such table|invalid object name|table or view does not exist|(table|relation|view)\b.*\b(does not|doesn't) exist"
    r"|unknown table|table .* not found",
    re.IGNORECASE,
)
# Errors that certainly don't mean a missing table
_OTHER_ERROR = re.compile(r"permission|denied|not authori[sz]ed|privilege|access|locked|timeout|connection|login", re.IGNORECASE)
# The digits of the decimal context rows are written in: more than a decimal (38 digits) and its
# scale together
_EXACT_DIGITS = 100
_BATCH_SECONDS = 0.05  # what a batch of a read may take, so that Stop and the memory check come in time


class Connector:
    """A database type such as SQL Server or SQLite. Subclass it and decorate with ``@connector``.

    ``params`` are the connection settings shown when a connection is defined in a project.
    """

    id: str = ""
    name: str = ""
    params: tuple[Param, ...] = ()
    plugin: str = ""  # set by the registry
    # Whether every value of a column fits the type that ``dtype_for`` gives it (the database's own
    # type of the column, as SQL Server describes its decimal(10, 0) columns): then a column of
    # decimals is made in that type without looking at each value (``frame_from_cursor``). False:
    # each value is looked at, so that a type too narrow for the values can't cut them (1.5 in a
    # type without decimal places).
    types_fit: bool = False

    def connect(self, settings: Params, ctx: Context, *, create: bool = False) -> Any:
        """Return an open DB-API 2 connection (autocommit off)."""
        raise NotImplementedError

    def connect_read_only(self, settings: Params, ctx: Context) -> Any:
        """``connect`` for work that only reads (``ctx.database(…, read_only=True)``). A database
        that can open a connection so that nothing can be written overrides it, and only such a
        connector gets ``read_only=True`` in ``open``; the default is a normal connection."""
        return self.connect(settings, ctx, create=False)

    def quote(self, identifier: str) -> str:
        return '"' + identifier.replace('"', '""') + '"'

    def qualified(self, name: str) -> str:
        """Quote a possibly schema-qualified name: ``dbo.Orders`` -> ``"dbo"."Orders"``."""
        return ".".join(self.quote(part) for part in split_name(name))

    def list_tables(self, conn: Any) -> list[str]:
        return []

    def dtype_for(self, description: Sequence[Any]) -> pl.DataType | None:
        """Polars type for one ``cursor.description`` entry; ``None`` = infer from the values."""
        return None

    def error_message(self, error: Exception) -> str:
        """Readable text for a driver error."""
        return str(error)

    def literal(self, value: Any) -> str:
        """``value`` written into SQL (for parameters: ``WHERE Day = {Day}``). The default suits
        most databases: texts in single quotes, dates as '2026-10-01'."""
        return sql_literal(value)

    def sql_spans(self, sql: str) -> list[tuple[int, int, str]]:
        """Where ``sql`` has its texts, names, comments and $$texts$$, as this database reads
        them: (start, end, kind), see ``parameters.sql_spans`` (here with its defaults).
        ``fill_sql`` fills in the parameters by them, and the warnings about a ``{Name}`` that
        is no parameter use them. Override it for a database that reads them differently, e.g.
        ``parameters.sql_spans(sql, nested_comments=False)``: a value written where the database
        doesn't expect it could change the SQL."""
        return sql_spans(sql)

    def fill_sql(self, sql: str, values: Mapping[str, Any]) -> str:
        """``sql`` with the parameters' ``{Name}`` filled in (values: name -> value; a fixed
        value is a ``parameters.Fixed``: ``parameters.plain`` gives its value, ``as_text`` its
        text), for the SQL settings of the steps that use this connection: written by
        ``literal`` (with a space between it and a word, a number or a quote right next to it),
        and as text inside '…' with the quotes doubled; names, comments and $$texts$$ (found by
        ``sql_spans``) stay as they are. A database that takes values in another form at some
        places overrides it and gives ``parameters.fill_sql`` a ``literal_at`` instead of
        ``literal``: it gets the plain value and the position of its ``{Name}`` in ``sql`` (the
        built-in SQL Server connector writes the arguments of EXEC as constants that way)."""
        return fill_sql(sql, values, self.literal, spans=self.sql_spans(sql))

    def missing_table(self, error: Exception, table: str) -> bool:
        """True if ``error``, from reading ``table``, means that the table doesn't exist, rather
        than e.g. a missing permission. The default knows the messages of the common databases;
        other errors count as a missing table unless they speak of permissions, locks or the
        connection."""
        text = str(error)
        return bool(_MISSING_TABLE.search(text)) or not _OTHER_ERROR.search(text)

    # --- writing (used by exports; override what your database does differently) ---------------

    def sql_type(self, series: pl.Series, temporary: bool = False) -> str:
        """The column type for ``CREATE TABLE`` that fits the values of ``series``."""
        dtype = series.dtype
        if dtype.is_integer():
            return "BIGINT"
        if dtype.is_float() or isinstance(dtype, pl.Decimal):
            return "DOUBLE PRECISION"
        if dtype == pl.Boolean:
            return "BOOLEAN"
        if dtype == pl.Date:
            return "DATE"
        if dtype == pl.Datetime:
            return "TIMESTAMP"
        if dtype == pl.Time:
            return "TIME"
        if dtype == pl.Binary:
            return "BLOB"
        return f"VARCHAR({text_length(series)})"

    def same(self, left: str, right: str) -> str:
        """SQL that is true when two values are equal; two empty values count as equal."""
        return f"({left} = {right} OR ({left} IS NULL AND {right} IS NULL))"

    def temp_table(self, name: str) -> tuple[str, str]:
        """``CREATE`` keywords and the name of a table that disappears with the connection."""
        return "CREATE TEMPORARY TABLE", name

    def fit_frame(self, df: pl.DataFrame, types: Mapping[str, str]) -> pl.DataFrame:
        """The data fitted to the columns of an existing table, before ``prepare_frame``:
        ``types`` has the type of each column of ``df`` there, as ``column_types`` tells it (a
        column it leaves out has no known type). For example, times cut to the precision of
        their columns, as the driver does with date-times, so that every export mode stores the
        same values. The default changes nothing."""
        return df

    def prepare_frame(self, df: pl.DataFrame) -> pl.DataFrame:
        """The data in a form the driver can write: here, NaN becomes an empty value."""
        return df.with_columns(col(c).fill_nan(None) for c, t in df.schema.items() if t.is_float())

    def prepare_cursor(self, cursor: Any) -> None:
        """Called before writing many rows with one cursor (e.g. to switch on bulk mode)."""

    def input_sizes(
        self, df: pl.DataFrame, types: Mapping[str, str] | None = None, temporary: bool = False
    ) -> Sequence[Any] | None:
        """The type and size of each column's values for the driver (DB-API ``setinputsizes``)
        when the rows of ``df`` are written, or None to let the driver find them (also as an
        item: the driver finds that column's). ``types``: the type each column of ``df`` has in
        the table the rows go into (a column it leaves out has no known type), as
        ``column_types`` tells it, or, when the rows go into a table made by ``temp_table``
        (``temporary``), whose columns a driver may not be able to look up, as its ``CREATE``
        gave it."""
        return None

    def stage_types(self, conn: Any, table: str) -> dict[str, str]:
        """The column types for a temporary table (``temp_table``) that holds rows for the
        existing ``table`` while the export matches them by key: by column name, the types of
        the table's own columns, so that values arrive there as in the table itself and keys
        compare as its columns do (e.g. with their collation). A column it leaves out gets
        ``sql_type(series, temporary=True)``; the default leaves out all."""
        return {}

    def matching(self, keys: Sequence[str], left: str = "x", right: str = "s") -> str:
        """Rows ``left`` and ``right`` have the same values in the key columns (empty = empty)."""
        return " AND ".join(self.same(f"{left}.{self.quote(k)}", f"{right}.{self.quote(k)}") for k in keys)

    def update_sql(self, table: str, stage: str, columns: Sequence[str], keys: Sequence[str]) -> str:
        """``UPDATE``: the rows of ``table`` that match a row of ``stage`` get its ``columns``."""
        sets = ", ".join(f"{self.quote(c)} = s.{self.quote(c)}" for c in columns)
        return f"UPDATE {table} AS x SET {sets} FROM {stage} AS s WHERE {self.matching(keys)}"

    def delete_sql(self, table: str, stage: str, keys: Sequence[str]) -> str:
        """``DELETE``: the rows of ``table`` that match a row of ``stage``."""
        return f"DELETE FROM {table} AS x WHERE EXISTS (SELECT 1 FROM {stage} AS s WHERE {self.matching(keys)})"

    def insert_missing_sql(self, table: str, stage: str, columns: Sequence[str], keys: Sequence[str]) -> str:
        """``INSERT``: the rows of ``stage`` that match no row of ``table``."""
        names = ", ".join(self.quote(c) for c in columns)
        picked = ", ".join(f"s.{self.quote(c)}" for c in columns)
        return (
            f"INSERT INTO {table} ({names}) SELECT {picked} FROM {stage} AS s "
            f"WHERE NOT EXISTS (SELECT 1 FROM {table} AS x WHERE {self.matching(keys)})"
        )

    def index_sql(self, stage: str, keys: Sequence[str]) -> str:
        """An index on the key columns of a temporary table, so matching rows is fast. It may
        also be SQL that leaves the index out when the database can't index those columns."""
        return f"CREATE INDEX {stage.lstrip('#')}_keys ON {stage} ({', '.join(self.quote(k) for k in keys)})"

    def run_script(self, conn: Any, sql: str) -> int:
        """Run SQL written by the user (possibly several statements); returns the affected rows
        or -1."""
        cursor = conn.cursor()
        try:
            cursor.execute(sql)
            return all_results(cursor)
        finally:
            cursor.close()

    def column_types(self, conn: Any, table: str) -> dict[str, str]:
        """The type of each column of an existing table, in lower case (e.g. ``"int"``,
        ``"nvarchar(50)"`` or ``"datetime2(0)"``), as far as the database tells; the default
        tells nothing."""
        return {}

    def read_table_sql(self, conn: Any, table: str) -> str:
        """The SQL that reads a whole table or view: ``SELECT *`` from it. Override it to convert
        columns the driver can't read."""
        return f"SELECT * FROM {self.qualified(table)}"

    def setting_problems(self, settings: Mapping[str, Any]) -> list[str]:
        """Why a connection with these stored settings doesn't open: a setting that is on or off,
        shown, and holds another value (e.g. "maybe" in a project file; ``Bool`` reads the
        stored values). ``open`` and ``open_database`` stop with them before anything connects,
        also for a test of the connection."""
        params = resolve(self.params, settings)
        return [
            problem
            for param in self.params
            if isinstance(param, Bool) and is_visible(param, params)
            for problem in param.check(params[param.key], ValidationContext(), params)
        ]

    def open(self, settings: Mapping[str, Any], ctx: Context, *, create: bool = False, read_only: bool = False) -> Database:
        if problems := self.setting_problems(settings):  # no connection with a guess
            raise ActionError("\n".join(problems))
        params = resolve(self.params, settings)
        try:
            raw = self.connect_read_only(params, ctx) if read_only else self.connect(params, ctx, create=create)
        except ActionError:
            raise
        except Exception as e:
            raise ActionError(f"Could not connect to {self.name}: {_reason(e)}") from e
        return Database(self, raw)


def open_database(
    connector: Connector, settings: Mapping[str, Any], ctx: Context, *, create: bool = False, read_only: bool = False
) -> Database:
    """``connector.open``. A connector may override ``open`` without the keyword ``read_only``, so
    that keyword goes only to one that overrides ``connect_read_only``: others have no use for it.
    A fake in a plugin's tests need not be a ``Connector`` at all.

    The problems of the settings (``Connector.setting_problems``) stop it before anything
    connects, also for a connector whose own ``open`` doesn't call ``Connector.open``: no
    connection opens with a guess, in a step, in a test of the connection or in a plugin's tests.
    (A step says first which connection it is.)"""
    if (problems_of := getattr(connector, "setting_problems", None)) is not None and (problems := problems_of(settings)):
        raise ActionError("\n".join(problems))
    default = Connector.connect_read_only
    if read_only and getattr(type(connector), "connect_read_only", default) is not default:
        return connector.open(settings, ctx, create=create, read_only=True)
    return connector.open(settings, ctx, create=create)


def connector(id: str, name: str, *, params: Sequence[Param] = ()) -> Callable[[type], Connector]:
    """Declare a database type by decorating a ``Connector`` subclass."""

    def wrap(cls: type) -> Connector:
        instance = cls()
        instance.id, instance.name, instance.params = id, name, tuple(params)
        return instance

    return wrap


class Database:
    """An open connection, handed to actions by ``ctx.database(name)``.

    Use it as a context manager: changes are committed when the block ends without an error,
    rolled back otherwise, and the connection is closed either way.
    """

    def __init__(self, connector: Connector, raw: Any) -> None:
        self.connector = connector
        self.raw = raw

    def read(self, sql: str, params: Sequence[Any] = (), between: Callable[[], None] | None = None) -> pl.DataFrame:
        """The rows of the first result that has columns: a SQL Server batch reports the row
        counts of its INSERTs into temporary tables first (unless it says SET NOCOUNT ON).
        ``between``: see ``frame_from_cursor``."""
        cursor = self.raw.cursor()
        try:
            self._execute(cursor, sql, params)
            while cursor.description is None and self._next_result(cursor):
                pass
            try:
                fit = getattr(self.connector, "types_fit", False)  # a plugin's tests may give another object
                return frame_from_cursor(cursor, self.connector.dtype_for, between=between, types_fit=fit)
            except (ActionError, Cancelled):
                raise
            except Exception as e:  # e.g. a value of a later row that the server can't convert
                raise ActionError(_reason(e, self.connector.error_message)) from e
        finally:
            cursor.close()

    def read_table(self, name: str, between: Callable[[], None] | None = None) -> pl.DataFrame:
        return self.read(self.connector.read_table_sql(self.raw, name), between=between)

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        """Run a statement; returns the number of affected rows (-1 if unknown)."""
        cursor = self.raw.cursor()
        try:
            self._execute(cursor, sql, params)
            return cursor.rowcount
        finally:
            cursor.close()

    def run_script(self, sql: str) -> int:
        """Run SQL written by the user (``connector.run_script``); returns the affected rows or -1."""
        try:
            return self.connector.run_script(self.raw, sql)
        except (ActionError, Cancelled):
            raise
        except Exception as e:
            raise ActionError(_reason(e, self.connector.error_message)) from e

    def _next_result(self, cursor: Any) -> bool:
        """Move to the next result of a batch (DB-API ``nextset``, which not every driver has).
        An error in a later statement of the batch shows up here."""
        nextset = getattr(cursor, "nextset", None)
        if nextset is None:
            return False
        try:
            return bool(nextset())
        except Exception as e:
            if type(e).__name__ == "NotSupportedError":
                return False
            raise ActionError(_reason(e, self.connector.error_message)) from e

    def _execute(self, cursor: Any, sql: str, params: Sequence[Any]) -> None:
        try:
            if params:
                cursor.execute(sql, tuple(params))
            else:
                cursor.execute(sql)
        except Exception as e:
            raise ActionError(_reason(e, self.connector.error_message)) from e

    def execute_many(
        self,
        sql: str,
        rows: Iterable[Sequence[Any]],
        batch_size: int = 10_000,
        between: Callable[[], None] | None = None,
        sizes: Sequence[Any] | None = None,
    ) -> int:
        """Run one statement for many rows of values, in batches; ``between`` is called after
        each batch (e.g. ``ctx.check_cancelled``). ``sizes``: the type and size of each value for
        the driver (``setinputsizes``), e.g. from ``connector.input_sizes``. Decimals go to the
        driver in a decimal context that keeps all their digits. Returns the number of rows."""
        cursor = self.raw.cursor()
        total = 0
        try:
            self.connector.prepare_cursor(cursor)
            if sizes is not None:
                cursor.setinputsizes(sizes)
            batch: list[Sequence[Any]] = []
            for row in rows:
                batch.append(tuple(row))
                if len(batch) >= batch_size:
                    total += self._many(cursor, sql, batch)
                    batch = []
                    if between is not None:
                        between()
            if batch:
                total += self._many(cursor, sql, batch)
        finally:
            cursor.close()
        return total

    def _many(self, cursor: Any, sql: str, rows: list[Sequence[Any]]) -> int:
        try:
            # A driver may convert decimals in the thread's decimal context (pyodbc does with
            # fast_executemany): its 28 digits would round a numeric(38) value
            with decimal.localcontext(prec=_EXACT_DIGITS):
                cursor.executemany(sql, rows)
        except Exception as e:
            raise ActionError(_reason(e, self.connector.error_message)) from e
        return len(rows)

    def columns(self, table: str) -> list[str] | None:
        """The column names of a table, or None if there is no such table. Other errors (e.g. no
        permission to read it) are reported as they are."""
        cursor = self.raw.cursor()
        try:
            cursor.execute(f"SELECT * FROM {self.qualified(table)} WHERE 1 = 0")
            return [str(d[0]) for d in cursor.description or ()]
        except Exception as e:
            if self.connector.missing_table(e, table):
                return None
            raise ActionError(_reason(e, self.connector.error_message)) from e
        finally:
            cursor.close()

    def tables(self) -> list[str]:
        try:
            return self.connector.list_tables(self.raw)
        except TaflError:
            raise
        except Exception as e:
            raise ActionError(_reason(e, self.connector.error_message)) from e

    def quote(self, identifier: str) -> str:
        return self.connector.quote(identifier)

    def qualified(self, name: str) -> str:
        return self.connector.qualified(name)

    def commit(self) -> None:
        self.raw.commit()

    def rollback(self) -> None:
        self.raw.rollback()

    def close(self) -> None:
        self.raw.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            if exc_type is None:
                self.raw.commit()
            else:
                self.raw.rollback()
        finally:
            self.raw.close()


def _reason(error: Exception, message: Callable[[Exception], str] = str) -> str:
    """The text of a driver's error, by ``message``; a MemoryError has none."""
    return NO_MEMORY if isinstance(error, MemoryError) else message(error)


def frame_from_cursor(
    cursor: Any,
    dtype_for: DtypeFor | None = None,
    batch_size: int = 1_000,
    between: Callable[[], None] | None = None,
    *,
    types_fit: bool = False,
) -> pl.DataFrame:
    """Read all rows of an executed DB-API cursor into a DataFrame. ``between`` is called after
    each batch: there may be no end of rows, so it can stop the read (e.g. ``ctx.check_cancelled``
    and ``ctx.check_memory``). One row can hold megabytes, so counting rows says nothing about
    time or memory: a batch starts with one row and grows, up to ``batch_size`` rows, for as long
    as it takes less than ``_BATCH_SECONDS``. ``types_fit``: every value fits the type that
    ``dtype_for`` gives its column (``Connector.types_fit``; see ``make_series``)."""
    description = cursor.description
    if not description:
        return pl.DataFrame()
    names = unique_names([str(d[0]) if d[0] else f"Column {i}" for i, d in enumerate(description, 1)])
    columns: list[list[Any]] = [[] for _ in names]
    size = 1
    while True:
        started = time.perf_counter()
        if not (rows := cursor.fetchmany(size)):
            break
        for index, values in enumerate(zip(*rows)):
            columns[index].extend(values)
        seconds = time.perf_counter() - started
        size = max(1, int(size * _BATCH_SECONDS / seconds)) if seconds > _BATCH_SECONDS else min(size * 2, batch_size)
        if between is not None:
            between()
    return pl.DataFrame(
        [
            make_series(name, values, dtype_for(d) if dtype_for else None, types_fit=types_fit)
            for name, values, d in zip(names, columns, description)
        ]
    )


def make_series(name: str, values: list[Any], dtype: pl.DataType | None = None, *, types_fit: bool = False) -> pl.Series:
    """Build a Series from Python values as a database driver returns them.

    Decimals keep all their digits, so that different IDs never become equal: whole numbers
    (when ``dtype`` is Int64 or a Decimal without decimal places) become Int64 when every value
    fits, other decimals Float64 when it keeps every value as it is; else they stay Decimal
    (``dtype`` when it is one that holds them). Beyond the 38 digits of an exact decimal, Tafl's
    range, they stop the reading (``ranges.fit_decimals``: within an import step that cuts them,
    they are rounded to fewer decimal places), and so do whole numbers beyond them. Whole numbers
    beside decimal numbers (possible in SQLite) follow the same rules, but a column that needs
    more digits for them becomes text. Columns holding several kinds of values, also decimals beside
    text, become text instead of losing values, with a blob as hex digits. A value that is an
    ``ActionError`` (what a driver's output converter gives for a value it can't read) stops the
    reading with its message, where ``{column}`` stands for the column's name. ``types_fit``:
    every value fits ``dtype`` (the database's own type of the column, ``Connector.types_fit``),
    so the decimals are made without looking at each value; else a type too narrow for them
    can't cut a value (1.5 stays 1.5 with a Decimal type without decimal places).
    """
    kinds = {type(v) for v in values if v is not None}
    if any(issubclass(kind, ActionError) for kind in kinds):
        problem = next(v for v in values if isinstance(v, ActionError))
        raise ActionError(str(problem).replace("{column}", name))
    if decimal.Decimal in kinds and kinds <= _NUMBERS:  # beside other kinds of values: text, below
        return _decimals(name, values, dtype, checked=not types_fit, exact_values=float not in kinds)
    if isinstance(dtype, pl.Decimal) and kinds and kinds <= {int, float}:
        # A connector's Decimal type for the driver's whole and decimal numbers: one too narrow for them
        # empties or rounds them (123456789012 in a Decimal(10, 0), 1.5 there is 2)
        return _as_decimals(name, values, dtype, float in kinds)
    if kinds == {int, float} and any(type(v) is int and abs(v) >= 10**15 for v in values):
        return _decimals(name, values, None)  # a Float64 might round them (15 digits always fit)
    if kinds and kinds <= set(_BLOBS):
        values = [None if v is None else bytes(v) for v in values]
        dtype = pl.Binary
    elif len(kinds) > 1 and not kinds <= {int, float} and not kinds <= {dt.date, dt.datetime}:
        values = [None if v is None else _text(v) for v in values]
        dtype = pl.String
    elif kinds and not kinds <= _NATIVE:
        values = [None if v is None else str(v) for v in values]  # e.g. UUID
        dtype = pl.String
    try:
        # named afterwards: Polars looks the Series up by its name while it makes date-times and
        # durations, where a name like ^a.*$ is a pattern that finds nothing
        series = pl.Series(values=values, dtype=dtype, strict=False).alias(name)
    except Exception:
        return pl.Series(name, [None if v is None else str(v) for v in values], dtype=pl.String)
    if series.dtype == pl.Object:  # date-times of several time zones, or with and without one
        return pl.Series(name, [None if v is None else str(v) for v in values], dtype=pl.String)
    if isinstance(series.dtype, (pl.Datetime, pl.Duration)) and series.null_count() > values.count(None):
        series = _coarser(name, values, series)
    # Whole numbers beyond Int64 as decimals: Polars would make them UInt64 or Int128, and empty
    # those beyond Int128
    if kinds == {int} and dtype in (None, pl.Int64) and (series.dtype != pl.Int64 or series.null_count() > values.count(None)):
        return _decimals(name, values, pl.Int64, exact_values=True)
    return series


def _coarser(name: str, values: list[Any], series: pl.Series) -> pl.Series:
    """Date-times or time spans of which ``series`` emptied some: a value beyond the range of the
    unit of its type (9999-12-31 in nanoseconds, a time span of more than 292,000 years in
    microseconds), which Polars makes empty. In a coarser unit they keep their values (Python's have
    no digits below a microsecond), and Tafl's range then stops a value beyond it with its message
    (``ranges.check_frame``), as for any other value. A unit that doesn't keep them all isn't taken:
    milliseconds would cut the digits of the others for nothing."""
    dtype = series.dtype
    for unit in {"ns": ("us", "ms"), "us": ("ms",)}.get(dtype.time_unit, ()):
        wider = pl.Datetime(unit, dtype.time_zone) if isinstance(dtype, pl.Datetime) else pl.Duration(unit)
        coarser = pl.Series(values=values, dtype=wider, strict=False).alias(name)  # named afterwards, see make_series
        if coarser.null_count() == values.count(None):
            return coarser
    return series


_NATIVE = {str, int, float, bool, dt.date, dt.datetime, dt.time, dt.timedelta}
_NUMBERS = {decimal.Decimal, int, float}  # what _decimals takes
_BLOBS = (bytes, bytearray, memoryview)


def _text(value: Any) -> str:
    """A value of a column of several kinds: a blob as Change type writes it, 0x0102FF."""
    return "0x" + bytes(value).hex().upper() if isinstance(value, _BLOBS) else str(value)


def _decimals(
    name: str, values: list[Any], dtype: pl.DataType | None, checked: bool = False, exact_values: bool = False
) -> pl.Series:
    """``make_series`` for decimal values (and the numbers among them), or for whole numbers
    beside decimal numbers or beyond Int64. ``checked``: ``dtype`` may not fit the values (a
    connector's type that isn't the database's own, ``Connector.types_fit``, or one too narrow for
    whole and decimal numbers, ``_as_decimals``): one without decimal places makes whole numbers
    only of values that are whole, only the values tell whether a decimal number keeps them, and
    a Decimal type is kept only when it holds each value as it is (Polars would round the others:
    1.125 is 1.12 with 2 decimal places). ``exact_values``: all values are exact (decimals or
    whole numbers), so that more than 38 digits are beyond Tafl's range of exact decimals (see
    ``ranges.fit_decimals``), not a mix of decimal numbers and long whole numbers, which is text."""
    numbers = [v if v is None or isinstance(v, decimal.Decimal) else decimal.Decimal(str(v)) for v in values]
    exact = dtype if isinstance(dtype, pl.Decimal) else None
    whole_numbers = dtype == pl.Int64 or (exact is not None and exact.scale == 0)
    if whole_numbers and checked:  # 1.5 would be 1
        whole_numbers = all(v is None or (v.is_finite() and v == v.to_integral_value()) for v in numbers)
    if whole_numbers:
        whole = [None if v is None else int(v) for v in numbers]
        if all(v is None or -(2**63) <= v < 2**63 for v in whole):
            return pl.Series(name, whole, dtype=pl.Int64)
    else:
        floats = [None if v is None else float(v) for v in numbers]
        short = not checked and exact is not None and (exact.precision or 38) <= 15  # then every value fits
        if short or all(_float_keeps(v, f) for v, f in zip(numbers, floats)):
            return pl.Series(name, floats, dtype=pl.Float64)
    if checked and exact is not None and not all(v is None or _held(v, exact) for v in numbers):
        exact = None  # the type the values need, which Polars finds
    series = None
    finite = all(v is None or v.is_finite() for v in numbers)
    # A Decimal has no NaN or infinity, and Polars stops at more than 38 decimal places (1e-39 from
    # SQLite has 39), below
    if finite and all(v is None or exact is not None or v.as_tuple().exponent >= -38 for v in numbers):
        try:
            series = pl.Series(values=numbers, dtype=exact).alias(name)  # named afterwards, as in make_series
        except Exception:  # more than the 38 digits a Decimal holds
            pass
        except BaseException as error:  # Polars (Rust) can crash at a value its type doesn't hold
            if type(error).__name__ != "PanicException":
                raise
    # Polars empties a value whose digits don't fit beside the decimal places of the others
    if series is None or series.null_count() > numbers.count(None):
        if exact_values and finite:  # exact decimals beyond 38 digits: rounded, or a stop (Tafl's range)
            fitted, places = ranges.fit_decimals(name, numbers)
            return pl.Series(values=fitted, dtype=pl.Decimal(38, places)).alias(name)
        return pl.Series(name, [None if v is None else str(v) for v in numbers], dtype=pl.String)
    return series


def _held(value: decimal.Decimal, dtype: pl.Decimal) -> bool:
    """Whether a decimal is a value of ``dtype`` as it is written: no more decimal places and no
    more digits before the point than the type holds (1.50 has 2 decimal places)."""
    _sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):  # NaN, infinity
        return False
    places = max(0, -exponent)
    return places <= dtype.scale and max(0, len(digits) + exponent) <= (dtype.precision or 38) - dtype.scale


def _as_decimals(name: str, values: list[Any], dtype: pl.Decimal, floats: bool) -> pl.Series:
    """``make_series`` for whole and decimal numbers (``floats``: some are decimal numbers) with a
    Decimal ``dtype``: of that type when it holds every value as it is, else as ``_decimals`` keeps
    the driver's decimals (whole numbers, decimal numbers, or text). Polars empties a value that
    doesn't fit, and rounds one with more decimal places (or one too close to 0). Of decimal numbers
    it makes decimals from their binary values, cut at the type's places (1234.56 is 1234.5599999999
    with 10), and of whole numbers beside them through decimal numbers (1000000000000001 is
    1000000000000000.96): so with decimal numbers, from the digits that each value shows, also for
    the few that Polars writes with an exponent (1e16, 1e-6)."""
    if floats:
        series, texts = _from_texts(values, dtype)
        plain = texts.str.contains(r"^-?[0-9]+(\.[0-9]+)?$").fill_null(True)  # not 1e+16, NaN, inf
        places = texts.str.extract(r"\.([0-9]*?)0*$", 1).str.len_chars().fill_null(0)  # 2.0 has none
        if series.filter(plain).null_count() == values.count(None) and bool((places.filter(plain) <= dtype.scale).all()):
            if bool(plain.all()):
                return series.alias(name)
            where = (~plain).arg_true()  # the digits of their own text, when the type holds each of them
            exact = [decimal.Decimal(repr(values[i])) for i in where.to_list()]
            if all(_held(value, dtype) for value in exact):  # not NaN or infinity
                return series.scatter(where, pl.Series(exact, dtype=dtype)).alias(name)
        return _decimals(name, values, dtype, checked=True)
    try:
        series = pl.Series(values=values, dtype=dtype, strict=False)  # named afterwards, as in make_series
    except Exception:  # e.g. a whole number beyond what Polars takes
        return _decimals(name, values, dtype, checked=True, exact_values=True)
    if series.null_count() == values.count(None):
        return series.alias(name)
    if not floats and dtype.scale == 0:  # whole numbers: Int64 when they fit, as _decimals gives them (at once)
        whole = pl.Series(values=values, dtype=pl.Int64, strict=False)
        if whole.null_count() == values.count(None):
            return whole.alias(name)
    return _decimals(name, values, dtype, checked=True, exact_values=not floats)


def _from_texts(values: list[Any], dtype: pl.Decimal) -> tuple[pl.Series, pl.Series]:
    """Whole and decimal numbers as decimals of ``dtype`` made from the shortest text of each value
    (Polars rounds places beyond the type's: the caller counts them), and those texts. Polars writes
    the texts at once, as Python's repr does, when every whole number is a decimal number as it is
    (up to 2^53); else each value is written on its own."""
    if max((abs(v) for v in values if type(v) is int), default=0) <= 2**53:
        texts = pl.Series(values=values, dtype=pl.Float64, strict=False).cast(pl.String)
    else:
        texts = pl.Series([None if v is None else repr(v) if type(v) is float else str(v) for v in values], dtype=pl.String)
    return texts.cast(dtype, strict=False), texts


def _float_keeps(value: decimal.Decimal | None, number: float | None) -> bool:
    """Whether the Float64 ``number`` is the decimal ``value`` as it is (15 digits always fit)."""
    if value is None or not value.is_finite() or len(value.as_tuple().digits) <= 15:
        return True
    return decimal.Decimal(repr(number)) == value


def text_length(series: pl.Series) -> int:
    """A text column's size for ``CREATE TABLE``: the longest value, with room to grow
    (50, 100, 255, 1000 or 4000 characters; 0 when longer, for "as long as needed"). A
    character outside the Basic Multilingual Plane, such as an emoji, counts twice: SQL Server
    counts the UTF-16 code units."""
    texts = series.cast(pl.String).alias("text")  # Polars' Series methods would read a name like ^a.*$ as a pattern
    longest = (texts.str.len_chars() + texts.str.count_matches(r"[\x{10000}-\x{10FFFF}]")).max() or 0
    for size in (50, 100, 255, 1000, 4000):
        if longest <= size:
            return size
    return 0


def unique_names(names: Sequence[str]) -> list[str]:
    """Make column names unique: ``id, id`` -> ``id, id (2)``."""
    seen: set[str] = set()
    numbers: dict[str, int] = {}  # the last number of each name: all up to it are taken
    result = []
    for name in names:
        candidate, number = name, numbers.get(name, 1)
        while candidate in seen:
            number += 1
            candidate = f"{name} ({number})"
        numbers[name] = number
        seen.add(candidate)
        result.append(candidate)
    return result


def all_results(cursor: Any) -> int:
    """Go through every result of a statement batch: a driver may report the error of a later
    statement only when its result is reached. Returns the rows changed in all of them, or -1."""
    total, counted = 0, False
    while True:
        if cursor.rowcount >= 0:
            total, counted = total + cursor.rowcount, True
        nextset = getattr(cursor, "nextset", None)
        try:
            if nextset is None or not nextset():
                break
        except Exception as e:
            if type(e).__name__ == "NotSupportedError":
                break
            raise
    return total if counted else -1


def split_name(name: str) -> list[str]:
    """Split ``[dbo].[My Table]`` / ``"main"."t"`` / ``dbo.Orders`` into its unquoted parts; a
    doubled closing character inside quotes (``"a""b"``, ``[a]]b]``) stands for itself."""
    parts, current, quote = [], [], None
    closing = {"[": "]", '"': '"', "`": "`"}
    text = name.strip()
    index = 0
    while index < len(text):
        ch = text[index]
        index += 1
        if quote:
            if ch == closing[quote] and text[index : index + 1] == ch:
                current.append(ch)
                index += 1
            elif ch == closing[quote]:
                quote = None
            else:
                current.append(ch)
            continue
        if ch in closing:
            quote = ch
        elif ch == ".":
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return [p.strip() for p in parts if p.strip()]
