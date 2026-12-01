"""Parquet files: the column-based file format of data lakes."""

from __future__ import annotations

import re
from pathlib import Path

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

from tafl.api import (
    ActionError,
    action,
    col,
    combine,
    dtypes,
    expressions,
    files,
    source_columns,
    source_endpoints,
    source_files,
    source_params,
    source_summary,
    sources_fingerprint,
)

_MAX_DIGITS = 38  # of a decimal number that Polars keeps exactly (Decimal)


def _migrate_import(params: dict, from_version: int) -> dict:
    """Version 2 can go on without files in the folder."""
    if from_version < 2:
        params.setdefault("no_files", "error")
    return params


@action(
    "parquet.import",
    "Import Parquet files",
    category="Import",
    kind="source",
    params=source_params("Parquet files (*.parquet *.pq);;All files (*.*)", "*.parquet;*.pq"),
    version=2,
    migrate=_migrate_import,
    summary=lambda p: f"Import {source_summary(p)}",
    fingerprint=sources_fingerprint,
    endpoints=source_endpoints,
    adds_columns=source_columns(),
)
def import_parquet(df, p, ctx):
    """Reads a Parquet file, or all Parquet files of a folder (and its subfolders) into one
    table. Parquet is the compact, column-based format of data lakes (written by Spark,
    Databricks, pandas, DuckDB, ...); column types are stored in the file, so nothing has to
    be detected. Decimal columns keep all their digits: those without decimal places become
    whole numbers when every value fits, the others stay exact decimals; numbers of more than
    38 digits become text. Whole numbers of 128 bits follow the same rules. Files are matched by
    column names."""
    files, folder = source_files(p, ctx)
    parts = []
    for path in files:
        ctx.check_cancelled()
        parts.append((path, None, _shown_digits(_read(path, ctx.warn))))
    if len(files) > 1:
        ctx.log(f"{len(files)} files")
    return combine(parts, p, folder, prepare=lambda data: _standard_types(data, ctx.warn), warn=ctx.warn)


def _standard_types(data: pl.DataFrame, warn) -> pl.DataFrame:
    columns = [dtypes.normalize(data[name], exact=True) for name in data.columns]
    # data.schema once: each call builds the types of all columns again
    for column, dtype in zip(columns, data.schema.values()):  # whole numbers of 128 bits with more than 38 digits
        if dtype.is_integer() and column.dtype == pl.String:
            # a fixed name: Polars' Series methods would read a name like ^a.*$ as a pattern
            warn(_too_long(column.name, column[column.alias("text").str.len_chars().arg_max()]))
    return data.with_columns(columns)


def _shown_digits(data: pl.DataFrame) -> pl.DataFrame:
    """Decimal numbers of 32 bits (Float32) as the decimal numbers (Float64) of the digits they show,
    through their shortest text: 0.1 stays 0.1. Changed to Float64 as they were, they had the digits of
    their binary value, 0.10000000149011612 (the grid showed 0.1000000015). In each file, before the
    files are put together: a Float64 column of another file made them Float64 as they were."""
    floats = [name for name, dtype in data.schema.items() if dtype == pl.Float32]
    return data.with_columns(col(name).cast(pl.String).cast(pl.Float64) for name in floats) if floats else data


# A time zone that is an offset of hours and minutes, such as +05:30: Polars takes whole hours only
_OFFSET_ZONE = re.compile(r"[+-][0-9]{2}:?(?!00)[0-9]{2}")


def _unreadable(path: Path) -> str:
    """The message for a file that Polars stopped on while reading it (a crash, not an error): a
    column of date-times with a time zone that is an offset of hours and minutes (+05:30), or else
    one in general words."""
    try:
        fields = list(pq.read_schema(path))
    except Exception:
        fields = []
    for field in fields:
        if pa.types.is_timestamp(field.type) and field.type.tz and _OFFSET_ZONE.fullmatch(field.type.tz):
            return (
                f"Could not read {path.name}: column '{field.name}' has the time zone {field.type.tz}, an offset "
                "with minutes, which Tafl can't read. Write the file with the name of a time zone (such as "
                "Asia/Kolkata) or in UTC"
            )
    return f"Could not read {path.name}: it has a type of values that Tafl can't read"


def _too_long(name: str, longest: str) -> str:
    return f"{name} becomes text: its numbers are too long to be kept exactly, e.g. '{longest}'"


def _read(path: Path, warn) -> pl.DataFrame:
    try:
        return pl.read_parquet(path, glob=False)  # a [ is part of the name, not a pattern
    except Exception as e:
        if isinstance(e, OSError) or "(os error " in str(e):  # e.g. open in a program that doesn't let others read it
            raise files.read_error(e, path) from None
        error = ActionError(f"Could not read {path.name}: {str(e).splitlines()[0]}")
    except BaseException as e:  # a crash inside Polars (Rust) is not an Exception
        if not expressions.is_panic(e):
            raise
        raise ActionError(_unreadable(path)) from None
    try:  # Polars can't read decimals of more than 38 digits: pyarrow can
        wide = [f.name for f in pq.read_schema(path) if pa.types.is_decimal(f.type) and f.type.precision > _MAX_DIGITS]
        table = pq.read_table(path) if wide else None
    except Exception:
        table = None
    if table is None:
        raise error from None
    for name in wide:
        i = table.schema.get_field_index(name)
        column = table.column(i)
        try:  # the values may be short enough
            column = column.cast(pa.decimal128(_MAX_DIGITS, column.type.scale))
        except (pa.ArrowInvalid, ValueError):
            column = column.cast(pa.string())
            longest = max((v for v in column.to_pylist() if v is not None), key=len, default="")
            warn(_too_long(name, longest))
        table = table.set_column(i, name, column)
    return pl.from_arrow(table)
