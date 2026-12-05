"""Excel files: import and export."""

from __future__ import annotations

import dataclasses
import datetime as dt
import fnmatch
import logging
import re
from pathlib import Path

import fastexcel
import polars as pl
import polars.selectors as cs
import xlsxwriter

from tafl.api import (
    ActionError,
    AddedColumn,
    Endpoint,
    P,
    SkipRest,
    action,
    col,
    combine,
    dtypes,
    endpoints,
    file_endpoint,
    files,
    ranges,
    source_columns,
    source_endpoints,
    source_files,
    source_params,
    source_summary,
    sources_fingerprint,
    unique_names,
    xlsx,
)

# fastexcel says on the console when a column holds different kinds of values (it becomes text)
logging.getLogger("fastexcel").setLevel(logging.ERROR)

_TABLE_STYLES = [
    ("none", "None"),
    ("Table Style Light 1", "Light grey"),
    ("Table Style Light 9", "Light blue"),
    ("Table Style Medium 2", "Medium blue"),
    ("Table Style Medium 4", "Medium green"),
    ("Table Style Medium 7", "Medium orange"),
]
_INTEGER_TYPES = (pl.Int8, pl.Int16, pl.Int32, pl.Int64, pl.UInt8, pl.UInt16, pl.UInt32, pl.UInt64)
# Cells with only a time are date-times on Excel's day 0
_DAY_ZERO = [dt.date(1899, 12, 30), dt.date(1899, 12, 31), dt.date(1904, 1, 1)]
_MAX_ROWS, _MAX_COLUMNS = 1_048_575, 16_384  # below the header row


def _migrate_import(params: dict, from_version: int) -> dict:
    """Version 1 read one sheet of one file; version 2 can also read all files of a folder
    and several sheets; version 3 can go on without files in the folder."""
    if from_version < 2:
        params.setdefault("source", "file")
        params.setdefault("sheets", "one")
    if from_version < 3:
        params.setdefault("no_files", "error")
    return params


_SEVERAL_SHEETS = ("all", "matching")


def _import_endpoints(p) -> list[Endpoint]:
    """The file or the folder, with the sheets. The mode starts with the sheets ("first sheet, with
    subfolders"), and its setting is the one that chooses them."""
    words, sheet, setting = [], "", ""
    if p.get("sheets", "one") == "all":
        words, setting = ["all sheets"], "sheets"
    elif p.get("sheets") == "matching":
        words, setting = [f"sheets {p.get('sheet_pattern') or '*'}"], "sheet_pattern"
    elif str(p.get("sheet") or "").strip():
        sheet = str(p.sheet)
    else:
        words, setting = ["first sheet"], "sheet"
    return [
        dataclasses.replace(
            found,
            part=sheet,
            mode=", ".join([*words, *([found.mode] if found.mode else [])]),
            mode_setting=setting or found.mode_setting,
        )
        for found in source_endpoints(p)
    ]


@action(
    "excel.import",
    "Import Excel files",
    category="Import",
    kind="source",
    params=[
        *source_params("Excel files (*.xlsx *.xlsm *.xlsb *.xls *.ods);;All files (*.*)", "*.xlsx;*.xlsm;*.xlsb;*.xls"),
        P.Choice(
            "sheets",
            "Sheets",
            [("one", "One sheet"), ("all", "All sheets"), ("matching", "Sheets whose name matches")],
        ),
        P.Text("sheet", "Sheet", placeholder="empty = first sheet", visible_if={"sheets": "one"}),
        P.Text(
            "sheet_pattern",
            "Sheet names",
            default="*",
            visible_if={"sheets": "matching"},
            help="* stands for any text, e.g. 2025* or Sales*; several patterns with ;",
        ),
        P.Bool("sheet_column", "Add a column with the sheet name", default=True, visible_if={"sheets": _SEVERAL_SHEETS}),
        P.Int("header_row", "Row with the column names", default=1, min=0, help="0 = the sheet has no header row"),
        P.Bool("whole_numbers", "Whole numbers as integers", default=True),
        P.Bool("dates_without_time", "Date-times at midnight as dates", default=True),
    ],
    version=3,
    migrate=_migrate_import,
    summary=lambda p: f"Import {source_summary(p)}" + _sheets_summary(p),
    fingerprint=sources_fingerprint,
    endpoints=_import_endpoints,
    adds_columns=[
        *source_columns(),
        AddedColumn("Sheet", "text", when={"sheets": _SEVERAL_SHEETS, "sheet_column": True}),  # combine's sheet_column below
    ],
)
def import_excel(df, p, ctx):
    """Reads Excel files (xlsx, xlsm, xlsb, xls) or OpenDocument spreadsheets: one file or all
    files of a folder (and its subfolders), one sheet, all sheets or the sheets whose names
    match, into one table.

    Rows above the header row are skipped. Excel stores every number as a decimal number;
    columns that only hold whole numbers become integers, cells with only a time become
    times. Sheets and files are matched by column names; a column missing in one stays empty
    there.

    Merged cells keep their value in the first cell only: 'Fill empty values' fills the
    others. Formulas give the results Excel saved with the file; a file written by another
    program may have none (the column stays empty): open it in Excel and save it.
    """
    try:
        paths, folder = source_files(p, ctx)
    except SkipRest as skipped:  # no files: the empty table has the Sheet column too, as with "Continue with an empty table"
        if p.sheets in _SEVERAL_SHEETS and p.sheet_column and ctx.imported_folder is not None:
            raise SkipRest(skipped.message, combine([], p, ctx.imported_folder, sheet_column=True)) from None
        raise

    def convert(data: pl.DataFrame) -> pl.DataFrame:  # each sheet on its own, as the setting says
        if p.whole_numbers:
            data = dtypes.whole_numbers_to_int(data)
        if p.dates_without_time:
            data = dtypes.midnight_to_date(data)
        return data

    parts = []
    for path in paths:
        try:
            reader = fastexcel.read_excel(str(path))
        except Exception as e:
            if isinstance(e, OSError) or "(os error " in str(e):  # e.g. open in a program that doesn't let others read it
                raise files.read_error(e, path) from None
            raise ActionError(f"Could not open {path.name}: {e}") from None
        for sheet in _chosen_sheets(list(reader.sheet_names), p, path, several_files=folder is not None):
            ctx.check_cancelled()
            parts.append((path, sheet, convert(_read_sheet(reader, sheet, p, path, ctx.warn))))
    if not parts and paths:
        raise ActionError(f"No sheet named {p.sheet_pattern} in {len(paths)} file{'s' if len(paths) != 1 else ''}")
    if folder is not None:  # the files the import read: a workbook without a chosen sheet isn't one
        ctx.imported_files = tuple(dict.fromkeys(path for path, _, _ in parts))

    out = combine(parts, p, folder, sheet_column=p.sheets in _SEVERAL_SHEETS and p.sheet_column, warn=ctx.warn)
    out = ranges.check_frame(_far_dates_as_text(out, ctx.warn))  # column names and dates that Tafl takes in
    if len(parts) == 1:
        ctx.log(f"Sheet '{parts[0][1]}'")
    elif parts:
        ctx.log(f"{len(parts)} sheets from {len(paths)} file{'s' if len(paths) != 1 else ''}")
    return out


def _sheets_summary(p) -> str:
    if p.get("sheets", "one") == "all":
        return ", all sheets"
    if p.get("sheets") == "matching":
        return f", sheets {p.get('sheet_pattern') or '*'}"
    return f" ({p.sheet})" if p.get("sheet") else ""


def _chosen_sheets(names: list[str], p, path: Path, several_files: bool) -> list[str]:
    """The sheets to read from one file. With a pattern, a file of a folder may have none."""
    if not names:
        raise ActionError(f"{path.name} has no sheets")
    if p.sheets == "all":
        return names
    if p.sheets == "matching":
        wanted = [w.strip().lower() for w in re.split(r"[;,]", p.sheet_pattern or "") if w.strip()] or ["*"]
        chosen = [n for n in names if any(fnmatch.fnmatchcase(n.lower(), w) for w in wanted)]
        if not chosen and not several_files:
            raise ActionError(f"No sheet named {p.sheet_pattern} in {path.name}. Sheets: {', '.join(names)}")
        return chosen
    if not p.sheet:
        return names[:1]
    sheet = next((s for s in names if s.lower() == p.sheet.strip().lower()), None)
    if sheet is None:
        raise ActionError(f"Sheet '{p.sheet}' not found in {path.name}. Sheets: {', '.join(names)}")
    return [sheet]


def _read_sheet(reader, sheet: str, p, path: Path, warn) -> pl.DataFrame:
    exact = files.sheet_marked(p)  # a file of a data sheet: the table is exactly what the sheet showed
    try:
        loaded = reader.load_sheet(
            sheet,
            header_row=p.header_row - 1 if p.header_row > 0 else None,
            schema_sample_rows=None,
            dtype_coercion="coerce",
            whitespace_as_null=not exact,
        )
        out = loaded.to_polars()
        places = [info.absolute_index for info in loaded.selected_columns]  # each column's place in the sheet
    except Exception as e:
        raise ActionError(f"Could not read sheet '{sheet}' of {path.name}: {e}") from None
    if not out.width and p.header_row > 1:
        warn(f"Sheet '{sheet}' of {path.name} has nothing in row {p.header_row} (the row with the column names) or below")

    # Header cells without text get "Column N"; such columns are dropped when they are empty. In a
    # file of a data sheet, every column has a name: only the number of the column itself is such a cell.
    generated = [
        (name == f"__UNNAMED__{index}" if exact else name.startswith("__UNNAMED__")) or not name.strip()
        for index, name in enumerate(out.columns)
    ]
    names = [f"Column {i}" if gen else name.strip() for i, (name, gen) in enumerate(zip(out.columns, generated), 1)]
    names = unique_names(names)
    out = out.rename(dict(zip(out.columns, names)))
    out = out.drop([name for name, gen in zip(out.columns, generated) if gen and out[name].null_count() == out.height])
    _check_day_60(reader, sheet, p, path, out, dict(zip(names, places)), exact)  # before empty rows go: rows as in the sheet
    if out.width and not exact:
        out = out.filter(~pl.all_horizontal(pl.all().is_null()))
    return out.with_columns([_time_only(dtypes.normalize(out[c])) for c in out.columns])


# Excel's day 60 is 1900-02-29, a day that doesn't exist (1900 was no leap year), but Excel counts it:
# fastexcel gives it as 1900-02-28, as day 59, and a cell of it in a column of several kinds of cells as
# the text 1900-02-28 00:00:00. Read as a duration, a cell gives its day number itself (60 days).
_FEBRUARY_28 = (dt.datetime(1900, 2, 28), dt.datetime(1900, 3, 1))
_DAY_60 = (dt.timedelta(days=60), dt.timedelta(days=61))


def _check_day_60(reader, sheet: str, p, path: Path, out: pl.DataFrame, places: dict[str, int], exact: bool) -> None:
    """Stops at a cell on Excel's day 60 (see ``_DAY_60``), so that it is corrected in the workbook:
    before, it came in as 1900-02-28 without a message. Only the columns with a value on 1900-02-28
    are read again, together, as Excel's day numbers. ``places``: each column's place in the sheet,
    as fastexcel counts it. (A column with durations and other cells can't be read: no duration
    of 60 days is taken for a date here.)"""
    found = out.select(  # selectors: an expression for each column took 0.4 s for 4,000 columns
        cs.datetime().is_between(*_FEBRUARY_28, closed="left").any(),
        cs.string().str.starts_with("1900-02-28").any(),
    )
    maybe = [name for name, hit in zip(found.columns, found.row(0) if found.width else ()) if hit]
    if not maybe:
        return
    try:
        loaded = reader.load_sheet(
            sheet,
            header_row=p.header_row - 1 if p.header_row > 0 else None,
            schema_sample_rows=None,
            dtype_coercion="coerce",
            whitespace_as_null=not exact,
            use_columns=[places[name] for name in maybe],
            dtypes=dict.fromkeys((places[name] for name in maybe), "duration"),
        )
        days = loaded.to_polars()
        read = [info.absolute_index for info in loaded.selected_columns]
    except Exception as e:
        raise ActionError(f"Could not read sheet '{sheet}' of {path.name}: {e}") from None
    names = {places[name]: name for name in maybe}
    for place, values in sorted(zip(read, days.iter_columns()), key=lambda pair: pair[0]):  # in the sheet's order
        rows = values.is_between(*_DAY_60, closed="left").arg_true()
        if rows.len():
            raise ActionError(
                f"Sheet '{sheet}' of {path.name}, column '{names[place]}': the date 1900-02-29, first in row "
                f"{p.header_row + 1 + rows[0]}, doesn't exist (1900 was no leap year), although Excel counts it as its "
                "day 60. Correct the date in the workbook"
            )


def _far_dates_as_text(data: pl.DataFrame, warn) -> pl.DataFrame:
    """Columns of dates or date-times with a value beyond the years 1 to 9999 that Tafl takes in (a
    date format on a number of 2958466 or more, such as an id): text, with a warning, as type
    detection keeps such a column of a CSV file. The dates as Change type writes them, those beyond
    the years too (10000-01-01)."""
    changed = []
    for name, dtype in data.schema.items():
        if dtype not in (pl.Date, pl.Datetime):
            continue
        values = data.get_column(name).alias("value")  # a fixed name: Polars' Series methods read ^a.*$ as a pattern
        # the lowest and the highest value first (a cast, then min and max, no query: a sheet can have thousands of
        # date columns), the values beyond only when one is
        physical = values.cast(pl.Int32 if dtype == pl.Date else pl.Int64)
        low, high = physical.min(), physical.max()
        if low is None or not (ranges.date_outside(low, dtype) or ranges.date_outside(high, dtype)):
            continue
        rows = ranges.dates_outside(values).arg_true()
        texts = pl.select(dtypes.text_expr(pl.lit(values), dtype)).to_series()
        far = pl.Series([ranges.text_of(physical[row], dtype) for row in rows], dtype=pl.String)  # Polars: +10000-01-01
        changed.append(texts.scatter(rows, far).alias(name))
        kind = "dates" if dtype == pl.Date else "date-times"
        warn(f"{name} becomes text: its {kind} are outside the years 1 to 9999 that Tafl takes in, e.g. '{far[0]}'")
    return data.with_columns(changed) if changed else data


def _time_only(s: pl.Series) -> pl.Series:
    """Date-times that are all on Excel's day 0 were cells with only a time: they become times."""
    stamps = s.alias("value")  # a fixed name: Polars' Series methods would read a name like ^a.*$ as a pattern
    if s.dtype == pl.Datetime and s.null_count() < len(s) and stamps.dt.date().is_in(_DAY_ZERO).all():
        return stamps.dt.time().alias(s.name)
    return s


def _export_endpoints(p) -> list[Endpoint]:
    if not p.file.strip():
        return []
    mode = "replace only this sheet" if p.existing == "sheet" else ""
    how = "existing" if mode else ""
    return [file_endpoint(p.file, endpoints.OUT, part=p.sheet, mode=mode, setting="file", mode_setting=how)]


def _migrate_export(params: dict, from_version: int) -> dict:
    """Version 1 always replaced the whole file; versions 1 and 2 also wrote an empty table."""
    if from_version < 2:
        params.setdefault("existing", "file")
    if from_version < 3:
        params.setdefault("skip_empty", False)
    return params


@action(
    "excel.export",
    "Export to Excel file",
    category="Export",
    kind="export",
    params=[
        P.File("file", "File", mode="save", filter="Excel files (*.xlsx *.xlsm)"),
        P.Text("sheet", "Sheet name", default="Sheet1"),
        P.Choice(
            "existing",
            "If the file exists",
            [("file", "Replace the whole file"), ("sheet", "Replace only this sheet, keep the other sheets")],
            help="Replace the whole file: a new workbook with only this sheet. Replace only this sheet: everything "
            "else in the workbook stays as it is (the other sheets with their formulas, formatting, charts, pivot "
            "tables and macros) and shows the new data when Excel opens the file.",
        ),
        P.Bool(
            "skip_empty", "Don't export an empty table", default=False, help="When the table has no rows, the file is left as it is."
        ),
        P.Bool("bold_header", "Bold header row", default=True),
        P.Bool("freeze_header", "Freeze the header row", default=True),
        P.Bool("autofilter", "Filter buttons in the header", default=True),
        P.Bool("autofit", "Fit column widths to the content", default=True),
        P.Choice("table_style", "Table style", _TABLE_STYLES),
        P.Text("date_format", "Date format", default="dd.mm.yyyy"),
        P.Text("datetime_format", "Date-time format", default="dd.mm.yyyy hh:mm:ss"),
        P.Text("integer_format", "Whole number format", default="0"),
        P.Text("number_format", "Decimal number format", default="#,##0.00"),
        P.List(
            "column_formats",
            "Formats for single columns",
            fields=[
                P.Column("column", "Column"),
                P.Text("format", "Excel format", placeholder="#,##0.00 €  |  0%  |  dd.mm.yyyy"),
            ],
        ),
    ],
    version=3,
    migrate=_migrate_export,
    summary=lambda p: f"Export to {Path(p.file).name} ({p.sheet}"
    + (", other sheets kept)" if p.get("existing") == "sheet" else ")"),
    endpoints=_export_endpoints,
    checks=lambda p, vc: _formats_twice(p.column_formats),
)
def export_excel(df, p, ctx):
    """Writes the table to an .xlsx file, as an Excel table with formats. An existing file is
    replaced, or only the sheet is: in a workbook with reports, charts and pivot tables built
    on the sheet, also in one with macros (.xlsm). The Excel table keeps its name; charts,
    named ranges and pivot tables that covered the old rows cover the new rows. The file is
    replaced when the new one is complete: if the export fails, the old file stays as it was.

    Formats use Excel's codes: #,##0.00 for numbers with thousands separators, 0% for
    percentages, dd.mm.yyyy for dates. Excel shows them in your regional style. Binary values
    are written as hex text (0x0102FF). A sheet holds up to 1,048,575 rows below its header
    and 32,767 characters in a cell. Column names must differ in more than upper and lower
    case: an Excel table can't tell Name and NAME apart, so the export stops.

    Text stays text, exactly as it is: =1+1 is no formula, and a web address is no clickable
    link in the file.
    """
    path = ctx.resolve_path(p.file)
    suffix = path.suffix.lower()
    if suffix not in (".xlsx", ".xlsm"):
        raise ActionError("The file name must end with .xlsx (or .xlsm for a workbook with macros)")
    sheet = (p.sheet or "Sheet1").strip()
    # Excel counts the characters of a name in units of UTF-16: a character beyond U+FFFF, such as an emoji, is two
    units = len(sheet.encode("utf-16-le", "surrogatepass")) // 2
    if units > 31 or re.search(r"[\[\]:*?/\\]", sheet) or sheet.startswith("'") or sheet.endswith("'"):
        raise ActionError(
            "Sheet names have at most 31 characters (an emoji counts as two), no [ ] : * ? / \\ and no ' at the start or end"
        )
    if problems := _formats_twice(p.column_formats):  # the engine reports them before the step runs
        raise ActionError("\n".join(problems))
    if p.skip_empty and df.height == 0:
        ctx.log("Not exported: the table is empty")
        return
    if df.height > _MAX_ROWS:
        raise ActionError(
            f"The table has {df.height:,} rows, but an Excel sheet holds at most {_MAX_ROWS:,} below its header row: "
            "filter the table, or export it to a CSV file"
        )
    if df.width > _MAX_COLUMNS:
        raise ActionError(f"The table has {df.width:,} columns, but an Excel sheet holds at most {_MAX_COLUMNS:,}")
    xlsx.table_names(df.columns)  # names that can't be in a table stop the export before it touches a file
    into_sheet = p.existing == "sheet" and path.is_file()
    if suffix == ".xlsm" and not into_sheet:
        raise ActionError(
            "A workbook with macros (.xlsm) can't be created, only a sheet written into an existing one: "
            "the file must exist, and 'If the file exists' must be 'Replace only this sheet'"
        )
    data = _excel_values(df)
    texts = [c for c, t in data.schema.items() if t == pl.String or isinstance(t, (pl.Categorical, pl.Enum))]
    # a fixed name: Polars' Series methods would read a name like ^a.*$ as a pattern
    long = sum(int((data[c].alias("text").cast(pl.String).str.len_chars() > xlsx.MAX_TEXT).sum()) for c in texts)
    rounded = _beyond_fifteen_digits(df)
    rows = f"{df.height:,} row{'s' if df.height != 1 else ''}"
    if into_sheet:
        replaced = xlsx.replace_sheet(path, sheet, lambda book: _write(data, book, sheet, p), ctx.warn)
        what = "replaced" if replaced else "added"
        ctx.log(f"Wrote {rows} to sheet '{replaced or sheet}' of {path} (sheet {what}, the other sheets are kept)")
    else:
        with files.replace_file(path, ctx.warn) as temporary:
            try:
                _write(data, temporary, sheet, p)
            except Exception as e:
                if isinstance(e.__context__, OSError):  # xlsxwriter's FileCreateError
                    raise e.__context__ from None
                raise
        ctx.log(f"Wrote {rows} to {path} (sheet '{sheet}')")
    if long:
        texts = "1 text was" if long == 1 else f"{long:,} texts were"
        ctx.warn(f"{texts} cut to {xlsx.MAX_TEXT:,} characters, the most an Excel cell holds")
    if names := [name for name in df.columns if len(name) > xlsx.MAX_TEXT]:  # a header cell holds no more either
        shown = "".join(character if character.isprintable() else " " for character in names[0][:40]) + "…"
        what = "1 column name was" if len(names) == 1 else f"{len(names):,} column names were"
        ctx.warn(f"{what} cut to {xlsx.MAX_TEXT:,} characters, the most an Excel cell holds: “{shown}”")
    if rounded:
        ctx.warn(_rounded_message(rounded))


def _formats_twice(rows) -> list[str]:
    """A column in several rows of the formats for single columns with different formats (a project
    file can have them): which one is meant is not clear, so the export stops; before, the last row
    counted. The same format in several rows counts once; a row without a format is left out, as the
    export leaves it out."""
    formats: dict[str, dict[str, list[int]]] = {}  # column -> format -> its rows
    for number, row in enumerate(rows if isinstance(rows, list) else [], start=1):
        column, written = row.get("column"), row.get("format")
        if isinstance(column, str) and column and isinstance(written, str) and written:
            formats.setdefault(column, {}).setdefault(written, []).append(number)
    problems = []
    for column, found in formats.items():
        if len(found) > 1:
            numbers = sorted(number for rows in found.values() for number in rows)
            if len(numbers) <= 4:
                where = ", ".join(map(str, numbers[:-1])) + f" and {numbers[-1]}"
            else:
                where = f"{', '.join(map(str, numbers[:3]))} and {len(numbers) - 3:,} more"
            listed = [f"'{written}'" for written in found]
            count = "two" if len(listed) == 2 else f"{len(listed):,}"
            problems.append(
                f"Formats for single columns, rows {where}: column '{column}' has {count} formats, "
                f"{', '.join(listed[:-1])} and {listed[-1]}. Give each column one row"
            )
    return problems


_EXCEL_DIGITS = 15  # the significant digits of a number that Excel keeps


def _beyond_fifteen_digits(df: pl.DataFrame) -> dict[str, tuple[int, object]]:
    """The whole numbers and exact decimals that have more than 15 significant digits, which Excel
    doesn't keep (9007199254740993 is 9007199254740992 there), by column: how many, and the first.
    Decimal numbers (Float) are what Excel has itself. Only values from 10^15 on (in units of the
    last decimal place) can have that many digits: the others are looked at no further."""
    limits = {
        name: 10.0 ** (_EXCEL_DIGITS - (dtype.scale if isinstance(dtype, pl.Decimal) else 0))
        for name, dtype in df.schema.items()
        if dtype.is_integer() or (isinstance(dtype, pl.Decimal) and (dtype.precision or 38) > _EXCEL_DIGITS)
    }
    if not limits:
        return {}
    # Working names: the column's own name could be read as a pattern
    big = df.select((col(name).cast(pl.Float64).abs() >= limit).any().alias(f"c{i}") for i, (name, limit) in enumerate(limits.items()))
    found = {}
    for (name, limit), any_big in zip(limits.items(), big.row(0)):
        if not any_big:
            continue
        values = df[name].alias("value")  # a fixed name, as above
        values = values.filter(values.cast(pl.Float64).abs() >= limit)
        digits = values.cast(pl.String).str.replace_all(r"[-.]", "").str.strip_chars("0").str.len_chars()
        lost = values.filter(digits > _EXCEL_DIGITS)
        if lost.len():
            found[name] = (lost.len(), lost[0])
    return found


# The days that an Excel file holds: from 1900-01-01, or from 1904-01-01 in a workbook of the 1904
# date system (some made on a Mac), to 9999-12-31 23:59:59.999. In the 1900 date system, Excel shows
# a date before the first day as ##### or as its day 0 (1900-01-00). Excel counts in milliseconds: a
# date-time after its last moment and before 10000-01-01 (the end of SQL Server's datetime2,
# 9999-12-31 23:59:59.9999999) is written as that moment.
_FIRST_DAY = {False: dt.date(1900, 1, 1), True: dt.date(1904, 1, 1)}
_LAST_MOMENT = dt.datetime(9999, 12, 31, 23, 59, 59, 999000)
_PER_MILLISECOND = {"ms": 1, "us": 10**3, "ns": 10**6}
# In the 1900 date system, Excel counts a day 1900-02-29 that doesn't exist (ECMA-376): its day 1 is
# 1900-01-01, day 59 is 1900-02-28, day 60 that 29th and day 61 1900-03-01. xlsxwriter writes dates
# with these numbers, but a date-time of 1900-01-01 as day 0 and one of 1900-02-28 after midnight as
# day 60: a column with date-times before 1900-03-01 is written as Excel's day numbers, counted from
# its day 0 (1899-12-31 before 1900-03-01, 1899-12-30 from then on).
_MARCH_1900 = dt.datetime(1900, 3, 1)
_DAY_0 = (dt.datetime(1899, 12, 31), dt.datetime(1899, 12, 30))


def _milliseconds(moment: dt.datetime) -> int:
    """The moment as Polars holds a date-time of milliseconds: milliseconds since 1970."""
    return (moment - dt.datetime(1970, 1, 1)) // dt.timedelta(milliseconds=1)


def _excel_bounds(dtype: pl.DataType, first: dt.date) -> tuple[int, int]:
    """The first value that an Excel file holds (see ``_FIRST_DAY``) and the first one after it
    ends, 10000-01-01, as numbers of ``dtype``'s physical type: days since 1970 for a date, its
    units since 1970 for a date-time (10000-01-01 in nanoseconds is beyond 64 bits: Polars compares
    with it as a number of 128)."""
    first_day = (first - dt.date(1970, 1, 1)).days
    after = (_LAST_MOMENT.date() - dt.date(1970, 1, 1)).days + 1
    if dtype == pl.Date:
        return first_day, after
    per_day = 86_400_000 * _PER_MILLISECOND[dtype.time_unit]
    return first_day * per_day, after * per_day


def _excel_dates(df: pl.DataFrame, date_1904: bool) -> tuple[pl.DataFrame, list[str]]:
    """The table with its date-times as an Excel file of the 1904 date system (``date_1904``) or of
    the 1900 one holds them, and the names of the columns that hold Excel's day numbers now (see
    ``_MARCH_1900``): they need the date-time format. A date-time after Excel's last moment becomes
    that moment (see ``_FIRST_DAY``). Dates outside stop the export (``_dates_beyond_excel``). Only a
    column with a date-time before 1900-03-01 or after the last moment is looked at again."""
    changed, day_numbers = [], []
    march_and_last = (_milliseconds(_MARCH_1900), _milliseconds(_LAST_MOMENT))
    limits = {unit: [moment * per for moment in march_and_last] for unit, per in _PER_MILLISECOND.items()}
    for name, dtype, low, high in _dates_beyond_excel(df, date_1904):
        march, last = limits[dtype.time_unit]
        if low >= march and high <= last:
            continue
        values = col(name).to_physical()
        if high > last:
            values = values.clip(upper_bound=last)
        if low < march:  # (only in the 1900 date system: earlier ones stop the export in a 1904 workbook)
            changed.append(_excel_day_numbers(values, dtype.time_unit).alias(name))
            day_numbers.append(name)
        else:
            changed.append(values.cast(dtype).alias(name))
    return (df.with_columns(changed) if changed else df), day_numbers


def _excel_day_numbers(values: pl.Expr, unit: str) -> pl.Expr:
    """Date-times (``values``: their units since 1970) as the time since Excel's day 0 (see
    ``_MARCH_1900``), which xlsxwriter writes as it is. Nanoseconds are counted as microseconds, as
    Python's date-times hold them (rounded down, as Polars gives them to Python): counted from
    Excel's day 0, the nanoseconds after 2192 are beyond 64 bits."""
    if unit == "ns":
        values, unit = values // 1000, "us"
    per_millisecond = _PER_MILLISECOND[unit]
    march, early_day_0, day_0 = (pl.lit(_milliseconds(m) * per_millisecond, dtype=pl.Int64) for m in (_MARCH_1900, *_DAY_0))
    return (values - pl.when(values < march).then(early_day_0).otherwise(day_0)).cast(pl.Duration(unit))


def _dates_beyond_excel(df: pl.DataFrame, date_1904: bool) -> list[tuple[str, pl.Datetime, int, int]]:
    """Stops the export at dates and date-times that an Excel file can't hold (see ``_FIRST_DAY``),
    in a workbook of the 1904 date system (``date_1904``) or of the 1900 one: before, they were
    written as other days or as numbers before the first day, and a date after 9999 stopped with a
    technical message.
    The lowest and highest value of all columns are looked at in one go (4,000 columns of dates
    and 4,000 of date-times take about 0.1 seconds); only a column with one outside is counted.
    Returns the columns of date-times with values, each with its lowest and highest value (as
    numbers of its physical type)."""
    first = _FIRST_DAY[date_1904]
    picked = df.select(cs.date() | cs.datetime())
    if not picked.width:
        return []
    columns = list(picked.schema.items())
    physical = pl.all().to_physical()  # by place: no name is read as a pattern (^a.*$)
    ends = picked.select(physical.min().name.suffix("_low"), physical.max().name.suffix("_high")).row(0)
    found, datetimes = [], []
    for (name, dtype), low, high in zip(columns, ends[: len(columns)], ends[len(columns) :]):
        bounds = _excel_bounds(dtype, first)
        if low is not None and (low < bounds[0] or high >= bounds[1]):
            found.append((name, dtype, bounds))
        elif low is not None and dtype != pl.Date:
            datetimes.append((name, dtype, low, high))
    if not found:
        return datetimes
    parts = []
    for name, dtype, (lowest, after) in found[:5]:
        values = col(name).to_physical()
        outside = (values < lowest) | (values >= after)
        first_outside = df.select(outside.sum().alias("count"), col(name).filter(outside).first().alias("value"))
        # the example as the grid shows it (also +10000-01-01, which Python's dates can't hold)
        count, example = first_outside.select("count", dtypes.text_expr(pl.col("value"), dtype)).row(0)
        parts.append(f"{name} has {count:,} (e.g. {example})")
    if len(found) > 5:
        more = len(found) - 5
        parts.append(f"{more:,} more column{'s have' if more > 1 else ' has'} some")
    listed = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    these = "this column" if len(found) == 1 else "these columns"
    last = _LAST_MOMENT.isoformat(sep=" ", timespec="milliseconds")
    if date_1904:
        holds = f"This workbook holds dates from {first} to {last}, as it uses the 1904 date system"
    else:
        holds = f"Excel files hold dates from {first} to {last} (earlier ones are shown as ##### or as another day)"
    raise ActionError(
        f"{holds}. Dates outside: {listed}. To export them, change {these} to text before this step (Change type / format)"
    )


def _rounded_message(rounded: dict[str, tuple[int, object]]) -> str:
    """The warning about numbers that Excel rounds to 15 significant digits."""
    parts = [f"{name} has {count:,} (e.g. {example})" for name, (count, example) in rounded.items()]
    if len(parts) > 5:
        more = len(parts) - 5
        parts = [*parts[:5], f"{more:,} more column{'s have' if more > 1 else ' has'} some"]
    listed = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    these = "this column" if len(rounded) == 1 else "these columns"
    return (
        f"Excel keeps 15 significant digits of a number, and rounds longer ones: {listed}. To keep all their digits, "
        f"change {these} to text before this step (Change type / format)."
    )


def _excel_values(df: pl.DataFrame) -> pl.DataFrame:
    """Not-a-number and infinite values become empty cells (in Excel they would be errors that
    break every sum). Date-times lose their time zone (Excel has none) and keep the local time,
    in microseconds for a column of nanoseconds (Excel holds less than that anyway): a local time
    near 1677 or 2262 that nanoseconds don't hold is right there (see dtypes.local_datetimes).
    Binary values become hex text (0x0102FF). Lists, records and values of a plugin's own type
    become their text here (['red', 'blue']), as Polars' write_excel would write them: it takes
    such a column by a name that it reads as a pattern (^a.*$ would get the values of abc), and
    it stops at values of a plugin's own type."""
    return df.with_columns(
        *(pl.when(col(c).is_finite()).then(col(c)).alias(c) for c, t in df.schema.items() if t.is_float()),
        *(
            dtypes.local_datetimes(col(c), t, "us" if t.time_unit == "ns" else None)
            for c, t in df.schema.items()
            if isinstance(t, pl.Datetime) and t.time_zone
        ),
        *((pl.lit("0x") + col(c).bin.encode("hex").str.to_uppercase()).alias(c) for c, t in df.schema.items() if t == pl.Binary),
        *(_as_texts(df[c]) for c, t in df.schema.items() if t.is_nested() or t.is_object()),
    )


def _as_texts(series: pl.Series) -> pl.Series:
    """The values as Python writes them, under the column's own name."""
    return pl.Series(series.name, [None if v is None else str(v) for v in series.to_list()], dtype=pl.String)


def _write(df: pl.DataFrame, workbook, sheet: str, p) -> None:
    """Writes the table to a new workbook (a file, or an xlsxwriter workbook) as an Excel table. A
    table without columns, e.g. of a folder import without files, gives an empty sheet, as the CSV
    export writes an empty file."""
    own = not isinstance(workbook, xlsxwriter.Workbook)
    df, day_numbers = _excel_dates(df, not own and workbook.date_1904)  # a new workbook has the 1900 date system
    book = xlsxwriter.Workbook(str(workbook), xlsx.BOOK_OPTIONS) if own else workbook
    dtype_formats: dict = {pl.Date: p.date_format, pl.Datetime: p.datetime_format, pl.Duration: "[h]:mm:ss"}
    dtype_formats |= {t: p.integer_format for t in _INTEGER_TYPES}
    dtype_formats |= {pl.Float32: p.number_format, pl.Float64: p.number_format, pl.Decimal: p.number_format}
    # exact decimals without decimal places, such as IDs of a database, are whole numbers (by their own type)
    dtype_formats |= {t: p.integer_format for t in df.schema.values() if isinstance(t, pl.Decimal) and not t.scale}
    own_formats = {row.column: row.format for row in p.column_formats if row.column and row.format}
    xlsx.write_frame(
        df,
        book,
        sheet,
        column_formats=dict.fromkeys(day_numbers, p.datetime_format) | own_formats,  # the column's own format wins
        table_name=_table_name(sheet),
        table_style=None if p.table_style == "none" else p.table_style,
        header_format={"bold": True} if p.bold_header else None,
        autofilter=p.autofilter,
        autofit=p.autofit,
        freeze_panes="A2" if p.freeze_header else None,
        dtype_formats=dtype_formats,
    )
    if own:
        book.close()


def _table_name(sheet: str) -> str:
    """The Excel table's name, from the sheet name: letters, digits and _, not like a cell (B2, R1C1)."""
    name = re.sub(r"\W", "_", sheet)
    if not (name[:1].isalpha() or name.startswith("_")) or re.fullmatch(r"[A-Za-z]{1,3}\d+|[RrCc](\d+[RrCc]\d+)?", name):
        name = "Table_" + name
    return name
