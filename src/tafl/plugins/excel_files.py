"""Excel files: import and export."""

from __future__ import annotations

import dataclasses
import datetime as dt
import fnmatch
import logging
import re
import unicodedata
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
# The formats of the export's columns by type when the setting is missing or empty
_FORMATS = {"date_format": "dd.mm.yyyy", "datetime_format": "dd.mm.yyyy hh:mm:ss", "integer_format": "0", "number_format": "#,##0.00"}
_FORMAT_LABELS = {
    "date_format": "Date format",
    "datetime_format": "Date-time format",
    "integer_format": "Whole number format",
    "number_format": "Decimal number format",
}
# Characters that a format in an Excel file can't hold as they are: the control characters U+0000 to U+001F other
# than line feed (most of them are no XML; xlsxwriter writes a tab and a carriage return as they are, and an XML
# reader makes a space of them; a line feed it writes as &#xA;, which comes back as a line feed), U+FFFE and U+FFFF
# (no XML) and a lone surrogate (no UTF-8). DEL and U+0080 to U+009F are XML, and a format keeps them.
_UNWRITABLE = re.compile(r"[\x00-\x09\x0b-\x1f\ud800-\udfff\ufffe\uffff]")
# The characters that a sheet's name can't hold: all control characters (Unicode category Cc), U+FFFE, U+FFFF and a
# lone surrogate; checked before spaces are cut from the ends of the name, so that one at an end stops as one inside
_SHEET_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\ufffe\uffff]")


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
        rows = values.alias("days").is_between(*_DAY_60, closed="left").arg_true()  # a fixed name: arg_true reads ^a.*$ as a pattern
        if rows.len():
            raise ActionError(
                f"Sheet '{sheet}' of {path.name}, column '{names[place]}': the date 1900-02-29, first in row "
                f"{p.header_row + 1 + rows[0]}, doesn't exist (1900 was no leap year), although Excel counts it as its "
                "day 60; a cell that shows only a time of day can be on that day too. Correct the cell in the workbook"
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
        *(P.Text(key, label, default=_FORMATS[key]) for key, label in _FORMAT_LABELS.items()),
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
    checks=lambda p, vc: _format_problems(p),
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
    and 32,767 characters in a cell (an emoji counts as two). Column names must differ in more
    than upper and lower case: an Excel table can't tell Name and NAME apart, so the export stops.

    Text stays text, exactly as it is: =1+1 is no formula, and a web address is no clickable
    link in the file.
    """
    path = ctx.resolve_path(p.file)
    suffix = path.suffix.lower()
    if suffix not in (".xlsx", ".xlsm"):
        raise ActionError("The file name must end with .xlsx (or .xlsm for a workbook with macros)")
    given = p.sheet or "Sheet1"  # an empty setting is the default
    sheet = given.strip()  # spaces at the ends (and other whitespace that is no control character) are cut
    # Excel counts the characters of a name in units of UTF-16: a character beyond U+FFFF, such as an emoji, is two
    units = len(sheet.encode("utf-16-le", "surrogatepass")) // 2
    if (
        not 1 <= units <= 31  # a name of only such whitespace is empty after the cut: a sheet's name can't be empty
        or re.search(r"[\[\]:*?/\\]", sheet)
        or _SHEET_CONTROL.search(given)
        or sheet.startswith("'")
        or sheet.endswith("'")
    ):
        raise ActionError(
            "Sheet names have 1 to 31 characters (an emoji counts as two; spaces at the ends don't count), "
            "no [ ] : * ? / \\, no control characters and no ' at the start or end"
        )
    if problems := _format_problems(p):  # the engine reports them before the step runs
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
    long = sum(xlsx.long_texts(data[c]) for c in texts)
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
        ctx.warn(f"{texts} cut to {xlsx.MAX_TEXT:,} characters (an emoji counts as two), the most an Excel cell holds")
    if names := [name for name in df.columns if xlsx.text_units(name) > xlsx.MAX_TEXT]:  # a header cell holds no more either
        shown = "".join(character if character.isprintable() else " " for character in names[0][:40]) + "…"
        what = "1 column name was" if len(names) == 1 else f"{len(names):,} column names were"
        ctx.warn(f"{what} cut to {xlsx.MAX_TEXT:,} characters (an emoji counts as two), the most an Excel cell holds: “{shown}”")
    if rounded:
        ctx.warn(_rounded_message(rounded))


def _blank(written: str) -> bool:
    """A format of only whitespace and Unicode format characters (category Cf, such as U+200B and
    U+FEFF) counts as no format: Excel would show only those characters."""
    return all(c.isspace() or unicodedata.category(c) == "Cf" for c in written)


def _format_problems(p) -> list[str]:
    """Why the formats of the step can't be written: ``_unwritable`` and ``_formats_twice``."""
    return _unwritable(p) + _formats_twice(p.column_formats)


def _unwritable(p) -> list[str]:
    """The formats (of the types, and of single columns) that hold a character that a format in an
    Excel file can't hold (``_UNWRITABLE``): the export stops. With most control characters, U+FFFE
    or U+FFFF the file would be no valid XML (openpyxl couldn't open it, LibreOffice opened it
    without any of its formats); a tab or a carriage return would come back as a space ("0<tab>%"
    as "0 %"); a lone surrogate can't be written at all (no UTF-8). A format without one
    (``_blank``) is left out, as the export leaves it out."""
    problems = []
    for key, label in _FORMAT_LABELS.items():
        if (code := _unwritable_in(getattr(p, key, None))) is not None:
            problems.append(f"{label}: the format holds the character {code}, which an Excel file can't hold in a format. Remove it")
    for number, row in enumerate(p.column_formats if isinstance(p.column_formats, list) else [], start=1):
        column = row.get("column")
        if isinstance(column, str) and column and (code := _unwritable_in(row.get("format"))) is not None:
            problems.append(
                f"Formats for single columns, row {number:,}: the format of column '{ranges.shown_name(column)}' holds the "
                f"character {code}, which an Excel file can't hold in a format. Remove it"
            )
    return problems


def _unwritable_in(written) -> str | None:
    """The first character of a format (a text that is no ``_blank`` one) that an Excel file can't
    hold, as U+XXXX; None for another format."""
    if isinstance(written, str) and not _blank(written) and (found := _UNWRITABLE.search(written)):
        return f"U+{ord(found[0]):04X}"
    return None


def _formats_twice(rows) -> list[str]:
    """A column in several rows of the formats for single columns with different formats (a project
    file can have them): which one is meant is not clear, so the export stops; before, the last row
    counted. The same format in several rows counts once; a row without a format (see ``_blank``)
    is left out, as the export leaves it out."""
    formats: dict[str, dict[str, list[int]]] = {}  # column -> format -> its rows
    for number, row in enumerate(rows if isinstance(rows, list) else [], start=1):
        column, written = row.get("column"), row.get("format")
        if isinstance(column, str) and column and isinstance(written, str) and not _blank(written):
            formats.setdefault(column, {}).setdefault(written, []).append(number)
    problems = []
    for column, found in formats.items():
        if len(found) > 1:
            numbers = sorted(number for rows in found.values() for number in rows)
            if len(numbers) <= 4:
                where = ", ".join(map(str, numbers[:-1])) + f" and {numbers[-1]}"
            else:
                where = f"{', '.join(map(str, numbers[:3]))} and {len(numbers) - 3:,} more"
            listed = ["'" + "".join(c if c.isprintable() else f"<U+{ord(c):04X}>" for c in written) + "'" for written in found]
            count = "two" if len(listed) == 2 else f"{len(listed):,}"
            problems.append(
                f"Formats for single columns, rows {where}: column '{ranges.shown_name(column)}' has {count} formats, "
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
    break every sum). (Date-times with a time zone become their local times in xlsx.write_frame.)
    Binary values become hex text (0x0102FF). Lists, records and values of a plugin's own type
    become their text here (['red', 'blue']), as Polars' write_excel would write them: it takes
    such a column by a name that it reads as a pattern (^a.*$ would get the values of abc), and
    it stops at values of a plugin's own type."""
    return df.with_columns(
        *(pl.when(col(c).is_finite()).then(col(c)).alias(c) for c, t in df.schema.items() if t.is_float()),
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
    book = xlsxwriter.Workbook(str(workbook), xlsx.BOOK_OPTIONS) if own else workbook  # (its dates: see write_frame)
    # an empty format is the default one, as when the setting is missing (Excel would get an empty format code)
    fmt = {key: default if _blank(getattr(p, key)) else getattr(p, key) for key, default in _FORMATS.items()}
    dtype_formats: dict = {pl.Date: fmt["date_format"], pl.Datetime: fmt["datetime_format"], pl.Duration: "[h]:mm:ss"}
    dtype_formats |= {t: fmt["integer_format"] for t in _INTEGER_TYPES}
    dtype_formats |= {pl.Float32: fmt["number_format"], pl.Float64: fmt["number_format"], pl.Decimal: fmt["number_format"]}
    # exact decimals without decimal places, such as IDs of a database, are whole numbers (by their own type)
    dtype_formats |= {t: fmt["integer_format"] for t in df.schema.values() if isinstance(t, pl.Decimal) and not t.scale}
    own_formats = {row.column: row.format for row in p.column_formats if row.column and not _blank(row.format)}
    xlsx.write_frame(
        df,
        book,
        sheet,
        column_formats=own_formats,  # Excel's day numbers get the date-time format there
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
