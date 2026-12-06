import datetime as dt
import decimal
import logging
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import openpyxl
import polars as pl
import pytest
import xlsxwriter

from tafl.api import ActionError, ValidationContext, xlsx
from tafl.api.testing import StubContext
from tafl.core import Engine, Parameter, Project


@pytest.fixture
def workbook(tmp_path):
    path = tmp_path / "report.xlsx"
    wb = xlsxwriter.Workbook(path)
    date_format = wb.add_format({"num_format": "dd.mm.yyyy"})
    ws = wb.add_worksheet("Daten")
    ws.write("A1", "Monthly report")
    ws.write_row("A3", ["Kunde", "Menge", "Preis", "Datum", None, "Notiz"])
    ws.write_row("A4", ["Anna", 3, 9.99])
    ws.write_datetime("D4", dt.datetime(2025, 1, 31), date_format)
    ws.write("F4", "urgent")
    ws.write_row("A5", ["Ben", 5, 1.5])
    ws.write_datetime("D5", dt.datetime(2025, 2, 1), date_format)
    ws.write("F5", 12)
    wb.add_worksheet("Other").write_row("A1", ["x"])
    wb.close()
    return path


def test_import_sheet_with_header_further_down(act, workbook):
    df = act("excel.import", None, {"file": str(workbook), "sheet": "daten", "header_row": 3})
    assert df.columns == ["Kunde", "Menge", "Preis", "Datum", "Notiz"]  # empty unnamed column dropped
    assert df.schema == {"Kunde": pl.String, "Menge": pl.Int64, "Preis": pl.Float64, "Datum": pl.Date, "Notiz": pl.String}
    assert df["Datum"].to_list() == [dt.date(2025, 1, 31), dt.date(2025, 2, 1)]
    assert df["Notiz"].to_list() == ["urgent", "12"]


def test_unknown_sheet_lists_the_sheets(act, workbook):
    with pytest.raises(ActionError, match="Sheets: Daten, Other"):
        act("excel.import", None, {"file": str(workbook), "sheet": "Nope"})


def test_export_with_formats(act, tmp_path):
    df = pl.DataFrame(
        {
            "Name": ["Anna", "Ben"],
            "Qty": [3, 5],
            "Price": [1234.5, 0.25],
            "Rate": [0.19, 0.07],
            "Day": [dt.date(2025, 12, 31), None],
        }
    )
    path = tmp_path / "out.xlsx"
    act(
        "excel.export",
        df,
        {"file": str(path), "sheet": "Orders", "column_formats": [{"column": "Rate", "format": "0%"}]},
    )
    ws = openpyxl.load_workbook(path)["Orders"]
    assert [c.value for c in ws[1]] == ["Name", "Qty", "Price", "Rate", "Day"]
    assert ws["A1"].font.b
    assert ws.freeze_panes == "A2"
    assert ws["B2"].number_format == "0"
    assert ws["C2"].number_format == "#,##0.00"
    assert ws["D2"].number_format == "0%"
    assert ws["E2"].number_format == "dd.mm.yyyy"
    assert ws["E2"].value == dt.datetime(2025, 12, 31)


def formats(*rows):
    return [{"column": column, "format": written} for column, written in rows]


def test_a_column_with_two_formats_stops_the_export(registry, act, tmp_path):
    """A project file can give a column several rows of Formats for single columns: the last row
    counted, without a word. Different formats stop the export now, before it writes; the same
    format twice counts once, and a row without a format (or with spaces only, see
    test_a_format_of_only_invisible_characters_counts_as_none) is left out, as before."""
    df = pl.DataFrame({"Rate": [0.19], "Qty": [3]})
    path = tmp_path / "out.xlsx"
    action = registry.actions["excel.export"]
    rows = formats(("Rate", "0.00"), ("Qty", "0"), ("Rate", "0%"), ("Qty", "#,##0"), ("Qty", "0"))
    problems = [
        "Formats for single columns, rows 1 and 3: column 'Rate' has two formats, '0.00' and '0%'. Give each column one row",
        "Formats for single columns, rows 2, 4 and 5: column 'Qty' has two formats, '0' and '#,##0'. Give each column one row",
    ]
    params = {"file": str(path), "column_formats": rows}
    assert action.check(action.resolve(params), ValidationContext(columns=df.columns)) == problems
    with pytest.raises(ActionError, match="^" + re.escape("\n".join(problems)) + "$"):
        act("excel.export", df, params, StubContext(mode="run"))
    assert not path.exists()
    same = {"file": str(path), "column_formats": formats(("Rate", "0%"), ("Qty", ""), ("Rate", "0%"), ("Qty", "0.0"), ("Rate", "  "))}
    assert action.check(action.resolve(same), ValidationContext(columns=df.columns)) == []
    act("excel.export", df, same, StubContext(mode="run"))
    cells = openpyxl.load_workbook(path)["Sheet1"]
    assert [cells["A2"].number_format, cells["B2"].number_format] == ["0%", "0.0"]


@pytest.mark.parametrize("blank", ["\u200b", "\ufeff", " \u200b\t\ufeff\u3000"], ids=["zero-width space", "byte order mark", "mixed"])
def test_a_format_of_only_invisible_characters_counts_as_none(registry, act, tmp_path, blank):
    """Whitespace and format characters (Unicode category Cf) show nothing: such a format counts
    as none, as an empty one does. Beside another row of the column it is left out, and as the
    format of a type the default counts. Before, the step stopped for two formats, or wrote the
    characters as the format code (Excel then showed only them)."""
    df = pl.DataFrame({"Rate": [0.19], "Qty": [3], "Day": [dt.date(2025, 12, 31)]})
    path = tmp_path / "out.xlsx"
    action = registry.actions["excel.export"]
    rows = formats(("Rate", blank), ("Rate", "0%"), ("Qty", blank))
    params = {"file": str(path), "column_formats": rows, "date_format": blank, "integer_format": blank}
    assert action.check(action.resolve(params), ValidationContext(columns=df.columns)) == []
    act("excel.export", df, params, StubContext(mode="run"))
    cells = openpyxl.load_workbook(path)["Sheet1"]
    assert [cells["A2"].number_format, cells["B2"].number_format, cells["C2"].number_format] == ["0%", "0", "dd.mm.yyyy"]
    assert cells["C2"].value == dt.datetime(2025, 12, 31)


@pytest.mark.parametrize(
    ("written", "shown"),
    [("\u200byyyy", "'<U+200B>yyyy'"), ("yyyy\u00a0", "'yyyy<U+00A0>'"), ("yyyy\t", "'yyyy<U+0009>'"), ("yyyy\x01", "'yyyy<U+0001>'")],
    ids=["zero-width space", "no-break space", "tab", "U+0001"],
)
def test_the_message_of_two_formats_shows_the_characters_that_arent_printable(registry, written, shown):
    """So that two formats that look the same can be told apart; before, the message showed
    'yyyy' twice. Printable characters stay as they are."""
    action = registry.actions["excel.export"]
    rows = formats(("Day", written), ("Day", "yyyy"))
    problems = action.check(action.resolve({"file": "x.xlsx", "column_formats": rows}), ValidationContext(columns=["Day"]))
    assert problems[-1] == f"Formats for single columns, rows 1 and 2: column 'Day' has two formats, {shown} and 'yyyy'. Give each column one row"
    rows = formats(("Day", "dd.mm.yyyy €"), ("Day", "yyyy 年"))
    problems = action.check(action.resolve({"file": "x.xlsx", "column_formats": rows}), ValidationContext(columns=["Day"]))
    assert problems == ["Formats for single columns, rows 1 and 2: column 'Day' has two formats, 'dd.mm.yyyy €' and 'yyyy 年'. Give each column one row"]


@pytest.mark.parametrize(
    ("written", "code"),
    [("dd.mm.yyyy\x01", "U+0001"), ("\x000", "U+0000"), ("\x0b0%", "U+000B"), ("0%\x1c", "U+001C"), ("0\r", "U+000D"),
     ("0\ufffe", "U+FFFE"), ("\uffff", "U+FFFF"), ("0\t%", "U+0009"), ("dd\tmm\tyyyy", "U+0009"), ("0\t", "U+0009"),
     ('0"\tpcs"', "U+0009"), ("yyyy\ud800", "U+D800"), ("\udc80yyyy", "U+DC80")],
)
def test_a_format_with_a_character_that_an_excel_file_cant_hold_stops_the_export(registry, act, tmp_path, written, code):
    """Control characters other than line feed, U+FFFE, U+FFFF and a lone surrogate (half of a
    character; a plugin or tafl run --set can give one): in the check before the step runs (a
    preview shows it) and in the run, before a file is written. A file that is there stays as it
    was, and no temporary file is left. Before (0.7.1), the character went into the file: with
    most control characters, U+FFFE or U+FFFF it was no valid XML (openpyxl couldn't open it,
    LibreOffice showed it without any formats, 31.01.2025 as 45688); a tab or a carriage return
    came back from the file as a space ("0<tab>%" as "0 %"); a lone surrogate stopped the run with
    Python's UnicodeEncodeError and left a temporary file (~$out.<…>.xlsx) beside a new file or one
    replaced as a whole."""
    df = pl.DataFrame({"Day": [dt.date(2025, 1, 31)], "Qty": [7]})
    path, there = tmp_path / "out.xlsx", tmp_path / "there.xlsx"
    act("excel.export", df, {"file": str(there)}, StubContext(mode="run"))
    kept = there.read_bytes()
    action = registry.actions["excel.export"]
    tail = f"holds the character {code}, which an Excel file can't hold in a format. Remove it"
    for given, problem in (
        ({"date_format": written}, f"Date format: the format {tail}"),
        ({"datetime_format": written}, f"Date-time format: the format {tail}"),
        ({"integer_format": written}, f"Whole number format: the format {tail}"),
        ({"number_format": written}, f"Decimal number format: the format {tail}"),
        ({"column_formats": formats(("Qty", "0"), ("Day", written))}, f"Formats for single columns, row 2: the format of column 'Day' {tail}"),
    ):
        for file, existing in ((path, "file"), (there, "file"), (there, "sheet")):
            params = {"file": str(file), "existing": existing, **given}
            assert action.check(action.resolve(params), ValidationContext(columns=df.columns)) == [problem]
            with pytest.raises(ActionError) as stop:
                act("excel.export", df, params, StubContext(mode="run"))
            assert str(stop.value) == problem
            assert sorted(item.name for item in tmp_path.iterdir()) == ["there.xlsx"]  # no new file, no temporary file
            assert there.read_bytes() == kept


@pytest.mark.parametrize(
    "written", ["\x0b", "\x0c\x1c\x1d\x1e\x1f", " \x0b\u200b", "\t", "\t\n", " \t \r"],
    ids=["U+000B", "U+000C, U+001C to U+001F", "mixed", "tab", "tab and line feed", "spaces, tab and carriage return"],
)
def test_a_format_of_only_such_characters_that_are_whitespace_is_still_none(registry, act, tmp_path, written):
    """Tab, line feed, carriage return, U+000B, U+000C and U+001C to U+001F are whitespace: such a
    format counts as none, and doesn't stop (see test_a_format_of_only_invisible_characters_counts_as_none).
    Before (0.7.1), a format of only a tab was written, and came back from the file as a space."""
    df = pl.DataFrame({"Day": [dt.date(2025, 1, 31)], "Qty": [7]})
    path = tmp_path / "out.xlsx"
    action = registry.actions["excel.export"]
    params = {"file": str(path), "date_format": written, "column_formats": formats(("Qty", written))}
    assert action.check(action.resolve(params), ValidationContext(columns=df.columns)) == []
    act("excel.export", df, params, StubContext(mode="run"))
    cells = openpyxl.load_workbook(path)["Sheet1"]
    assert [cells["A2"].number_format, cells["B2"].number_format] == ["dd.mm.yyyy", "0"]


@pytest.mark.parametrize(
    "written", ["0\n%", "0%\x7f", "0%\x80", "0%\x85", "0%\x9f"], ids=["line feed", "DEL", "U+0080", "U+0085", "U+009F"]
)
def test_a_format_keeps_a_line_feed_del_and_the_control_characters_from_u0080(registry, act, tmp_path, written):
    """They are XML: xlsxwriter writes a line feed as &#xA; and the others as they are, and the
    file gives them back as they were (a tab or a carriage return it would give back as a space:
    they stop, see above). The same as in 0.7.1."""
    df = pl.DataFrame({"Rate": [0.25], "Qty": [7]})
    path = tmp_path / "out.xlsx"
    action = registry.actions["excel.export"]
    params = {"file": str(path), "number_format": written, "column_formats": formats(("Qty", written))}
    assert action.check(action.resolve(params), ValidationContext(columns=df.columns)) == []
    act("excel.export", df, params, StubContext(mode="run"))
    cells = openpyxl.load_workbook(path)["Sheet1"]
    assert [cells["A2"].number_format, cells["B2"].number_format] == [written, written]


@pytest.mark.parametrize(
    ("column", "shown"),
    [("A\nB", "A␊B"), ("A\tB", "A␉B"), ("A\r\nB", "A␍␊B"), ("A\x85B", "A␤B"), ("A\u2028B", "A␤B"), ("A\u2029B", "A␤B"),
     ("L" * 70, "L" * 59 + "…"), ("*", "*"), ("^A.*$", "^A.*$")],
    ids=["line feed", "tab", "line break of Windows", "U+0085", "U+2028", "U+2029",
         "long", "star", "regular expression"],
)
def test_the_messages_about_the_formats_of_a_column_show_its_name_on_one_line(registry, column, shown):
    """A column's name can hold a line break (an Excel header often does) or a tab: the messages
    show such a name as other messages do (with ␊, ␉ and ␍, and ␤ for the line breaks U+0085, U+2028
    and U+2029; a long one cut). Before (0.7.1), the message of two formats showed the name as it
    was, and a line break in it ran the message over two lines."""
    action = registry.actions["excel.export"]
    rows = formats((column, "0"), (column, "0\x01"))
    problems = action.check(action.resolve({"file": "x.xlsx", "column_formats": rows}), ValidationContext(columns=[column]))
    assert problems == [
        f"Formats for single columns, row 2: the format of column '{shown}' holds the character U+0001, which an Excel file "
        "can't hold in a format. Remove it",
        f"Formats for single columns, rows 1 and 2: column '{shown}' has two formats, '0' and '0<U+0001>'. Give each column one row",
    ]


def test_a_format_that_an_excel_file_cant_hold_is_a_warning_while_editing_and_stops_a_run(registry, tmp_path):
    (tmp_path / "rates.csv").write_text("Rate\n0,19\n", encoding="utf-8")
    project = Project(name="Test")
    project.path = tmp_path / "test.tafl"
    table = project.add_table("Rates")
    project.add_step(table, "csv.import", {"file": "rates.csv"})
    project.add_step(table, "excel.export", {"file": "out.xlsx", "number_format": "0.00\x01"})
    problem = "Decimal number format: the format holds the character U+0001, which an Excel file can't hold in a format. Remove it"
    preview = Engine(project, registry).run(mode="preview")[table.id]
    assert preview.ok and ("warning", problem) in preview.steps[1].messages
    run = Engine(project, registry).run(mode="run")[table.id]
    assert not run.ok and run.steps[1].error == problem
    assert not (tmp_path / "out.xlsx").exists()


def test_a_column_with_two_formats_is_a_warning_while_editing_and_stops_a_run(registry, tmp_path):
    (tmp_path / "rates.csv").write_text("Rate\n0,19\n", encoding="utf-8")
    project = Project(name="Test")
    project.path = tmp_path / "test.tafl"
    table = project.add_table("Rates")
    project.add_step(table, "csv.import", {"file": "rates.csv"})
    params = {"file": "out.xlsx", "column_formats": formats(("Rate", "0.00"), ("Rate", "0%"))}
    project.add_step(table, "excel.export", params)
    problem = "Formats for single columns, rows 1 and 2: column 'Rate' has two formats, '0.00' and '0%'. Give each column one row"
    preview = Engine(project, registry).run(mode="preview")[table.id]
    assert preview.ok and ("warning", problem) in preview.steps[1].messages
    run = Engine(project, registry).run(mode="run")[table.id]
    assert not run.ok and run.steps[1].error == problem
    assert not (tmp_path / "out.xlsx").exists()


def test_export_checks_file_and_sheet_names(act, tmp_path):
    df = pl.DataFrame({"a": [1]})
    with pytest.raises(ActionError, match=r"\.xlsx"):
        act("excel.export", df, {"file": str(tmp_path / "out.xls")})
    with pytest.raises(ActionError, match="31 characters"):
        act("excel.export", df, {"file": str(tmp_path / "out.xlsx"), "sheet": "a/b"})


SHEET_NAMES = (
    "Sheet names have 1 to 31 characters (an emoji counts as two; spaces at the ends don't count), "
    "no [ ] : * ? / \\, no control characters and no ' at the start or end"
)


@pytest.mark.parametrize(
    "name",
    ["Da\x00ta", "Da\x01ta", "Da\tta", "Da\nta", "Da\rta", "Da\x1fta", "Da\x7fta", "Da\x80ta", "Da\x85ta", "Da\x9fta", "Da\ufffeta",
     "Data\uffffs", "Da\ud800ta", "\udfffData", "Data\x1f", "Data\n", "\tData", "\rData", "Data\x0b", "Data\x85", " Data\t ", "\t"],
    ids=["U+0000", "U+0001", "tab", "line feed", "carriage return", "U+001F", "DEL", "U+0080", "U+0085", "U+009F", "U+FFFE",
         "U+FFFF", "lone surrogate", "lone surrogate at the start", "U+001F at the end", "line feed at the end",
         "tab at the start", "carriage return at the start", "U+000B at the end", "U+0085 at the end",
         "tab between spaces at the end", "only a tab"],
)
@pytest.mark.parametrize("existing", [False, True], ids=["new file", "into a workbook"])
def test_a_sheet_name_with_a_control_character_stops_the_export(act, tmp_path, name, existing):
    """All control characters (Unicode category Cc: U+0000 to U+001F and U+007F to U+009F), U+FFFE,
    U+FFFF and a lone surrogate, also at the start or end of the name (spaces there are cut, see
    test_spaces_at_the_ends_of_a_sheet_name_are_cut). The workbook stays as it was, and no
    temporary file is left. Before (0.7.1): with most control characters, U+FFFE or U+FFFF a new
    file got the name as it was and was no valid XML (openpyxl couldn't open it), without a
    message, and into a workbook lxml stopped with its own message; a tab, line feed or carriage
    return inside went into the name (in a new file a tab or a carriage return came back as a
    space), as DEL and U+0080 to U+009F did; a lone surrogate stopped the run with Python's
    UnicodeEncodeError and left a temporary file (~$out.<…>.xlsx) beside a new file; at the start
    or end, the control characters that are whitespace (tab, line feed, carriage return, U+000B,
    U+000C, U+001C to U+001F and U+0085) were cut without a message."""
    path = tmp_path / "out.xlsx"
    frame = pl.DataFrame({"A": [1]})
    if existing:
        act("excel.export", frame, {"file": str(path), "sheet": "First"}, StubContext(mode="run"))
    kept = path.read_bytes() if existing else None
    with pytest.raises(ActionError) as stop:
        act("excel.export", frame, {"file": str(path), "sheet": name, "existing": "sheet"}, StubContext(mode="run"))
    assert str(stop.value) == SHEET_NAMES
    assert sorted(item.name for item in tmp_path.iterdir()) == (["out.xlsx"] if existing else [])  # no temporary file
    if existing:
        assert path.read_bytes() == kept


@pytest.mark.parametrize("name", ["  Data ", "Data\xa0", "\u3000Data"], ids=["spaces", "U+00A0", "U+3000"])
@pytest.mark.parametrize("existing", [False, True], ids=["new file", "into a workbook"])
def test_spaces_at_the_ends_of_a_sheet_name_are_cut(act, tmp_path, name, existing):
    """As in 0.7.1. So is other whitespace that is no control character, such as U+00A0 and
    U+3000 (a known limit: a workbook can have a sheet "Data " with a space at the end, and an
    export to it adds a sheet "Data")."""
    path = tmp_path / "out.xlsx"
    frame = pl.DataFrame({"A": [1]})
    if existing:
        act("excel.export", frame, {"file": str(path), "sheet": "First"}, StubContext(mode="run"))
    act("excel.export", frame, {"file": str(path), "sheet": name, "existing": "sheet"}, StubContext(mode="run"))
    assert openpyxl.load_workbook(path).sheetnames == (["First", "Data"] if existing else ["Data"])


@pytest.mark.parametrize(
    "name",
    [" ", "   ", "\xa0", "\u3000", " \u3000\xa0 ", "\u2028"],
    ids=["space", "spaces", "U+00A0", "U+3000", "mixed", "U+2028"],
)
@pytest.mark.parametrize("existing", ["new file", "file", "sheet"], ids=["new file", "existing=file", "existing=sheet"])
def test_a_sheet_name_of_only_spaces_stops_the_export(act, tmp_path, name, existing):
    """A sheet's name can't be empty, and the cut at the ends (see
    test_spaces_at_the_ends_of_a_sheet_name_are_cut) leaves nothing of a name of only spaces or other
    whitespace: the export stops before it writes a file. Before (0.7.1), a new file, and a workbook
    replaced as a whole, got the sheet Sheet1 while the message said "(sheet '')", and a sheet
    written into a workbook got an empty name."""
    path = tmp_path / "out.xlsx"
    frame = pl.DataFrame({"A": [1]})
    if existing != "new file":
        act("excel.export", frame, {"file": str(path), "sheet": "First"}, StubContext(mode="run"))
    kept = path.read_bytes() if existing != "new file" else None
    params = {"file": str(path), "sheet": name, "existing": "sheet" if existing == "sheet" else "file"}
    with pytest.raises(ActionError) as stop:
        act("excel.export", frame, params, StubContext(mode="run"))
    assert str(stop.value) == SHEET_NAMES
    assert [item.name for item in tmp_path.iterdir()] == ([] if kept is None else ["out.xlsx"])  # no temporary file
    if kept is not None:
        assert path.read_bytes() == kept


def test_a_sheet_name_of_only_characters_that_the_cut_takes_stops_the_export(act, tmp_path):
    """Every character that the cut at the ends takes (Python's whitespace; those that are control
    characters stop as such): found by trying all characters, not from a list."""
    blanks = [chr(code) for code in range(sys.maxunicode + 1) if not chr(code).strip()]
    assert {" ", "\t", "\x85", "\xa0", "\u2000", "\u2028", "\u3000"} <= set(blanks)
    for blank in blanks:
        with pytest.raises(ActionError) as stop:
            act("excel.export", pl.DataFrame({"A": [1]}), {"file": str(tmp_path / "out.xlsx"), "sheet": blank * 2})
        assert str(stop.value) == SHEET_NAMES, ascii(blank)
    assert not any(tmp_path.iterdir())


def test_a_sheet_name_of_only_spaces_from_a_parameter_stops_the_run(act, registry, tmp_path):
    """The name is known when the project runs: a preview writes nothing, and the run stops before
    it changes the workbook."""
    (tmp_path / "t.csv").write_text("A;B\n1;2\n", encoding="utf-8")
    path = tmp_path / "out.xlsx"
    act("excel.export", pl.DataFrame({"A": [1]}), {"file": str(path), "sheet": "First"}, StubContext(mode="run"))
    kept = path.read_bytes()
    project = Project(name="Test")
    project.path = tmp_path / "test.tafl"
    project.parameters = [Parameter("Sheet", "\u3000 ")]
    table = project.add_table("T")
    project.add_step(table, "csv.import", {"file": "t.csv"})
    project.add_step(table, "excel.export", {"file": "out.xlsx", "sheet": "{Sheet}", "existing": "sheet"})
    assert Engine(project, registry).run(mode="preview")[table.id].ok
    run = Engine(project, registry).run(mode="run")[table.id]
    assert not run.ok and run.steps[1].error == SHEET_NAMES
    assert sorted(item.name for item in tmp_path.iterdir()) == ["out.xlsx", "t.csv"]
    assert path.read_bytes() == kept


@pytest.mark.parametrize("existing", [False, True], ids=["new file", "into a workbook"])
def test_an_empty_sheet_name_is_the_default_sheet1(act, tmp_path, existing):
    """As in 0.7.1: an empty setting is the setting's default, not a name of only spaces."""
    path = tmp_path / "out.xlsx"
    frame = pl.DataFrame({"A": [1]})
    if existing:
        act("excel.export", frame, {"file": str(path), "sheet": "First"}, StubContext(mode="run"))
    ctx = StubContext(mode="run")
    act("excel.export", frame, {"file": str(path), "sheet": "", "existing": "sheet"}, ctx)
    assert openpyxl.load_workbook(path).sheetnames == (["First", "Sheet1"] if existing else ["Sheet1"])
    assert "sheet 'Sheet1'" in [text for level, text in ctx.messages if level == "info"][-1]


def test_a_sheet_name_counts_as_excel_counts_it(act, tmp_path):
    """An emoji is two characters for Excel (two units of UTF-16): 15 of them fit, 16 don't. Spaces
    at the ends don't count (they are cut): 31 characters between them fit, 32 don't."""
    df = pl.DataFrame({"a": [1]})
    act("excel.export", df, {"file": str(tmp_path / "fits.xlsx"), "sheet": "\U0001f600" * 15 + "x"})
    assert openpyxl.load_workbook(tmp_path / "fits.xlsx").sheetnames == ["\U0001f600" * 15 + "x"]
    with pytest.raises(ActionError, match="31 characters"):
        act("excel.export", df, {"file": str(tmp_path / "out.xlsx"), "sheet": "\U0001f600" * 16})
    assert not (tmp_path / "out.xlsx").exists()
    act("excel.export", df, {"file": str(tmp_path / "ends.xlsx"), "sheet": "  " + "x" * 31 + " "})
    assert openpyxl.load_workbook(tmp_path / "ends.xlsx").sheetnames == ["x" * 31]
    with pytest.raises(ActionError, match="31 characters"):
        act("excel.export", df, {"file": str(tmp_path / "out.xlsx"), "sheet": " " + "x" * 32 + " "})
    assert not (tmp_path / "out.xlsx").exists()


@pytest.fixture
def edges(tmp_path):
    """A workbook as other programs write it: merged cells, formulas without saved results,
    cells with only a time."""
    path = tmp_path / "edges.xlsx"
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "S"
    sheet.append(["Region", "Name", "Summe", "Zeit"])
    for row in (["Nord", "a", "=1+1", dt.time(9, 30)], [None, "b", "=1/0", dt.time(10, 0)], ["Süd", "c", "=2+2", dt.time(11, 15)]):
        sheet.append(row)
    sheet.merge_cells("A2:A3")
    book.save(path)
    return path


def test_import_cells_with_only_a_time(act, edges, caplog):
    with caplog.at_level(logging.WARNING):
        df = act("excel.import", None, {"file": str(edges)})
    assert df.schema["Zeit"] == pl.Time
    assert df["Zeit"].to_list() == [dt.time(9, 30), dt.time(10, 0), dt.time(11, 15)]
    assert df["Region"].to_list() == ["Nord", None, "Süd"]  # merged cells: the value is in the first cell only
    assert df["Summe"].to_list() == [None, None, None]  # formulas without saved results
    assert not [r for r in caplog.records if r.name.startswith("fastexcel")]  # its note on the console about them


def test_a_header_row_below_the_data(act, edges):
    ctx = StubContext()
    df = act("excel.import", None, {"file": str(edges), "header_row": 100}, ctx)
    assert df.shape == (0, 0)
    assert ctx.warnings == ["Sheet 'S' of edges.xlsx has nothing in row 100 (the row with the column names) or below"]


def test_export_binary_values_decimals_and_long_texts(act, tmp_path):
    df = pl.DataFrame(
        {
            "data": [b"\x01\x02\xff", None],
            "price": pl.Series([decimal.Decimal("1.50"), decimal.Decimal("2.25")], dtype=pl.Decimal(10, 2)),
            "text": ["x" * 40_000, "short"],
        }
    )
    ctx = StubContext()
    path = tmp_path / "out.xlsx"
    act("excel.export", df, {"file": str(path)}, ctx)
    ws = openpyxl.load_workbook(path).active
    assert [ws["A2"].value, ws["A3"].value] == ["0x0102FF", None]
    assert ws["B2"].value == 1.5 and ws["B2"].number_format == "#,##0.00"
    assert len(ws["C2"].value) == 32_767
    assert ctx.warnings == ["1 text was cut to 32,767 characters (an emoji counts as two), the most an Excel cell holds"]


@pytest.mark.parametrize(("zone", "local"), [("Europe/Berlin", "2262-04-12 00:47:16.855"), ("Asia/Tokyo", "2262-04-12 08:47:16.855")])
def test_export_of_a_local_time_beyond_nanoseconds(act, tmp_path, zone, local):
    """The last date-time of nanoseconds (pandas' open end) in a column with a time zone east of UTC:
    its local time is beyond nanoseconds; the cell has it. Before, Polars made it one of 1677 (also in
    0.7.0)."""
    end = pl.Series([2**63 - 1, None], dtype=pl.Int64).cast(pl.Datetime("ns")).dt.replace_time_zone("UTC")
    path = tmp_path / "out.xlsx"
    act("excel.export", pl.DataFrame({"At": end.dt.convert_time_zone(zone)}), {"file": str(path)}, StubContext())
    cell = openpyxl.load_workbook(path).active["A2"].value
    assert cell.isoformat(sep=" ", timespec="milliseconds") == local


def test_a_column_name_cut_for_excel_gets_a_warning(act, tmp_path):
    """A column's name of more than 32,767 characters (a plugin can make one) was cut in its
    header cell without a word, as texts get one."""
    df = pl.DataFrame({"N" * 32_768: [1], "short": [2]})
    ctx = StubContext()
    act("excel.export", df, {"file": str(tmp_path / "out.xlsx")}, ctx)
    ws = openpyxl.load_workbook(tmp_path / "out.xlsx").active
    assert len(ws["A1"].value) == 32_767 and ws["B1"].value == "short"
    assert ctx.warnings == [f"1 column name was cut to 32,767 characters (an emoji counts as two), the most an Excel cell holds: “{'N' * 40}…”"]
    ctx = StubContext()
    act("excel.export", pl.DataFrame({"N" * 32_767: [1]}), {"file": str(tmp_path / "fits.xlsx")}, ctx)
    assert ctx.warnings == []


_HOLDS_1900 = "Excel files hold dates from 1900-01-01 to 9999-12-31 23:59:59.999 (earlier ones are shown as ##### or as another day)"
_TO_TEXT = "To export them, change this column to text before this step (Change type / format)"


def _target(tmp_path: Path, existing: str, date_1904: bool = False) -> dict:
    """The settings of an export to a new file ("file"), or into the sheet Data of a workbook
    ("sheet"; of the 1904 date system with ``date_1904``)."""
    path = tmp_path / "out.xlsx"
    if existing == "file":
        return {"file": str(path)}
    book = xlsxwriter.Workbook(str(path), {"date_1904": date_1904})
    book.add_worksheet("Data").write("A1", "old")
    book.close()
    return {"file": str(path), "sheet": "Data", "existing": "sheet"}


def _sheet_xml(path: Path) -> str:
    """The XML of the first sheet of the workbook (the workbooks here have one)."""
    with zipfile.ZipFile(path) as archive:
        return archive.read(next(name for name in archive.namelist() if name.startswith("xl/worksheets/sheet"))).decode()


def _day_numbers(path: Path, column: str = "A") -> list[float]:
    """The numbers of a column below its header, as the file holds them: for dates and date-times,
    Excel's day numbers (openpyxl and the import read Excel's day 60, its 1900-02-29, as
    1900-02-28: they can't tell it from day 59)."""
    return [float(number) for number in re.findall(rf'<c r="{column}\d+"(?: s="\d+")?><v>([^<]*)</v>', _sheet_xml(path))]


def _widths(path: Path) -> dict[int, float]:
    """The widths of the columns (1 for A), as the file holds them."""
    found = re.findall(r'<col min="(\d+)" max="(\d+)" width="([0-9.]+)"', _sheet_xml(path))
    return {column: float(width) for low, high, width in found for column in range(int(low), int(high) + 1)}


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        (dt.datetime(1850, 1, 1, 12), "1850-01-01 12:00:00"),  # Excel: #####, other programs: 1849-12-31 12:00
        (dt.datetime(1899, 12, 31, 12), "1899-12-31 12:00:00"),  # Excel's day 0: 1900-01-00 12:00
        (dt.datetime(1899, 12, 31, 23, 59, 59, 999999), "1899-12-31 23:59:59.999999"),
        (dt.date(1899, 12, 31), "1899-12-31"),
    ],
)
@pytest.mark.parametrize("existing", ["file", "sheet"])
def test_dates_before_the_first_day_of_excel_files_stop_the_export(act, tmp_path, value, shown, existing):
    """In Excel's 1900 date system, a date before 1900-01-01 shows as ##### or as Excel's day 0
    (1900-01-00): such dates were written so, without a word. The old file stays as it was; from
    1900-01-01 on, the dates are written, as Excel's day 1 and on."""
    params = _target(tmp_path, existing)
    path = Path(params["file"])
    if existing == "file":
        act("excel.export", pl.DataFrame({"x": [1]}), params)
    before = path.read_bytes()
    with pytest.raises(ActionError) as raised:
        act("excel.export", pl.DataFrame({"When": [value, None]}), params, StubContext(mode="run"))
    assert str(raised.value) == f"{_HOLDS_1900}. Dates outside: When has 1 (e.g. {shown}). {_TO_TEXT}"
    assert path.read_bytes() == before
    first = dt.datetime(1900, 1, 1) if isinstance(value, dt.datetime) else dt.date(1900, 1, 1)
    act("excel.export", pl.DataFrame({"When": [first, None]}), params, StubContext(mode="run"))
    assert _day_numbers(path) == [1]
    assert openpyxl.load_workbook(path).worksheets[0]["A2"].value == dt.datetime(1900, 1, 1)


_EARLY = [
    dt.datetime(1900, 1, 1),
    dt.datetime(1900, 1, 1, 8, 30),
    dt.datetime(1900, 2, 28),
    dt.datetime(1900, 2, 28, 12),
    dt.datetime(1900, 2, 28, 23, 59, 59, 999000),
    dt.datetime(1900, 3, 1),
    dt.datetime(1950, 6, 30, 8, 30, 15, 250000),
    None,
]
# Excel's day numbers of these date-times: it counts a day 1900-02-29 (day 60)
_EARLY_DAYS = [1, 1 + 8.5 / 24, 59, 59.5, 60 - 1 / 86_400_000, 61, 18444 + (8.5 * 3600 + 15.25) / 86_400]


@pytest.mark.parametrize("existing", ["file", "sheet"])
def test_dates_of_january_and_february_1900_are_written_as_excel_counts_them(act, tmp_path, existing):
    """Excel counts a day 1900-02-29 that doesn't exist: its day 1 is 1900-01-01, day 59 is
    1900-02-28 and day 61 1900-03-01. These dates stopped the export; before, a date-time of
    1900-01-01 was written as day 0 (Excel: 1900-01-00) and one of 1900-02-28 after midnight as
    day 60 (1900-02-29); dates were right. Each unit of date-times, with the date-time format
    (or the column's own format) and the width of a column of other date-times."""
    params = _target(tmp_path, existing) | {"column_formats": [{"column": "ns", "format": "yyyy-mm-dd hh:mm"}]}
    path = Path(params["file"])
    moments = pl.Series(_EARLY, dtype=pl.Datetime("us"))
    df = pl.DataFrame(
        {
            "ms": moments.dt.cast_time_unit("ms"),
            "us": moments,
            "ns": moments.dt.cast_time_unit("ns"),
            "Later": moments.dt.offset_by("100y"),
            "Day": moments.dt.date(),
        }
    )
    act("excel.export", df, params, StubContext(mode="run"))
    for column in "ABC":
        assert _day_numbers(path, column) == pytest.approx(_EARLY_DAYS, abs=1e-9), column  # far below a millisecond
    assert _day_numbers(path, "E") == [1, 1, 59, 59, 59, 61, 18444]
    sheet = openpyxl.load_workbook(path).worksheets[0]
    assert [sheet[cell].number_format for cell in ("A2", "B8", "C2", "D2")] == ["dd.mm.yyyy hh:mm:ss"] * 2 + [
        "yyyy-mm-dd hh:mm",
        "dd.mm.yyyy hh:mm:ss",
    ]
    assert [sheet[f"B{row}"].value for row in range(2, 9)] == _EARLY[:7]  # openpyxl counts as Excel does
    widths = _widths(path)
    assert widths[1] == widths[2] == widths[4], widths  # as wide as a column of later date-times


@pytest.mark.parametrize(("fmt", "written"), [("", "dd.mm.yyyy hh:mm:ss"), ("General", "General"), ("yyyy-mm-dd hh:mm", "yyyy-mm-dd hh:mm")])
def test_day_number_columns_take_the_steps_date_time_format_as_other_date_times(act, tmp_path, fmt, written):
    """A column with a date-time of January 1900, written as Excel's day numbers, gets the format
    of every other date-time column, also General; an empty one is the default format."""
    path = tmp_path / "out.xlsx"
    df = pl.DataFrame({"Early": [dt.datetime(1900, 1, 1, 8, 30)], "Later": [dt.datetime(2025, 1, 1, 8, 30)]})
    act("excel.export", df, {"file": str(path), "datetime_format": fmt}, StubContext(mode="run"))
    sheet = openpyxl.load_workbook(path).worksheets[0]
    assert [sheet["A2"].number_format, sheet["B2"].number_format] == [written, written]


_FORMATS = {"date_format": "dd.mm.yyyy", "datetime_format": "dd.mm.yyyy hh:mm:ss", "integer_format": "0", "number_format": "#,##0.00"}


@pytest.mark.parametrize("empty", ["", "  "])
@pytest.mark.parametrize("existing", ["file", "sheet"])
def test_an_empty_format_is_the_default_format(act, tmp_path, empty, existing):
    """An empty format of the export (or one of spaces) is its default format, as when the setting
    is missing; so is that of a row of the formats for single columns. Before, such a format of a
    type was written into the file as it is, as an empty format code (formatCode="") or one of
    spaces, and so was a column's format of spaces."""
    params = _target(tmp_path, existing) | dict.fromkeys(_FORMATS, empty)
    params["column_formats"] = [{"column": "Later", "format": empty}]
    path = Path(params["file"])
    df = pl.DataFrame(
        {
            "Day": [dt.date(2025, 1, 31)],
            "At": [dt.datetime(2025, 1, 31, 8, 30)],
            "Early": [dt.datetime(1900, 1, 1, 8, 30)],  # Excel's day numbers
            "Whole": [7],
            "Decimal": [1.5],
            "Exact": pl.Series([decimal.Decimal("2.50")], dtype=pl.Decimal(10, 2)),
            "Id": pl.Series([decimal.Decimal("12")], dtype=pl.Decimal(20, 0)),
            "Later": [dt.datetime(2025, 2, 1)],
        }
    )
    act("excel.export", df, params, StubContext(mode="run"))
    sheet = openpyxl.load_workbook(path).worksheets[0]
    assert [sheet.cell(row=2, column=column).number_format for column in range(1, 9)] == [
        _FORMATS["date_format"],
        *[_FORMATS["datetime_format"]] * 2,
        _FORMATS["integer_format"],
        *[_FORMATS["number_format"]] * 2,
        _FORMATS["integer_format"],
        _FORMATS["datetime_format"],
    ]
    with zipfile.ZipFile(path) as archive:
        assert 'formatCode=""' not in archive.read("xl/styles.xml").decode()


@pytest.mark.parametrize("date_1904", [False, True])
def test_write_frame_writes_dates_as_the_export_does(tmp_path, date_1904):
    """A plugin's sheet (``xlsx.write_frame``) gets the dates of the Export to Excel file step:
    date-times of January and February 1900 as Excel's day numbers, with the date-time format of
    its ``dtype_formats`` (or Polars' own, or the column's own), a date-time after Excel's last
    moment as that moment, date-times with a time zone as their local times, and a date that the
    workbook can't hold stops before the sheet is added. Before, a date-time of 1900-01-01 was
    written as Excel's day 0, a date-time after the last moment beyond it, a date before the first
    day as another day or as a number before it, and a time zone stopped with xlsxwriter's words."""
    path = tmp_path / "book.xlsx"
    book = xlsxwriter.Workbook(str(path), {"date_1904": date_1904})
    early = pl.DataFrame({"When": pl.Series(_EARLY, dtype=pl.Datetime("us"))})
    too_early = pl.DataFrame({"When": [dt.datetime(1903 if date_1904 else 1899, 12, 31, 12)]})
    with pytest.raises(ActionError) as raised:
        xlsx.write_frame(too_early, book, "Data")
    holds = (
        "This workbook holds dates from 1904-01-01 to 9999-12-31 23:59:59.999, as it uses the 1904 date system"
        if date_1904
        else _HOLDS_1900
    )
    shown = "1903-12-31 12:00:00" if date_1904 else "1899-12-31 12:00:00"
    assert str(raised.value) == f"{holds}. Dates outside: When has 1 (e.g. {shown}). {_TO_TEXT}"
    assert book.worksheets() == []
    last = pl.DataFrame({"When": [dt.datetime(9999, 12, 31, 23, 59, 59, 999999)]})
    xlsx.write_frame(last, book, "Last", table_name="Last")
    moments = pl.Series([dt.datetime(2024, 7, 1, 3), dt.datetime(2262, 4, 11, 23)]).dt.replace_time_zone("UTC")
    zoned = pl.DataFrame({"When": moments.dt.cast_time_unit("ns").dt.convert_time_zone("Asia/Tokyo")})
    xlsx.write_frame(zoned, book, "Zone", table_name="Zone")
    local = [dt.datetime(2024, 7, 1, 12), dt.datetime(2262, 4, 12, 8)]  # the second one: after the last nanosecond
    if not date_1904:
        xlsx.write_frame(early, book, "Early", table_name="Early")
        xlsx.write_frame(early, book, "Own", table_name="Own", dtype_formats={pl.Datetime: "dd.mm.yyyy hh:mm"})
        xlsx.write_frame(early, book, "Column", table_name="Column", column_formats={"When": "yyyy-mm-dd"})
    book.close()
    sheets = openpyxl.load_workbook(path)
    assert sheets["Last"]["A2"].value == dt.datetime(9999, 12, 31, 23, 59, 59, 999000)
    assert [sheets["Zone"][f"A{row}"].value for row in (2, 3)] == local
    if date_1904:
        return
    with zipfile.ZipFile(path) as archive:
        numbers = re.findall(r'<c r="A\d+"(?: s="\d+")?><v>([^<]*)</v>', archive.read("xl/worksheets/sheet3.xml").decode())
    assert [float(number) for number in numbers] == pytest.approx(_EARLY_DAYS, abs=1e-9)
    assert [sheets[name]["A2"].number_format for name in ("Early", "Own", "Column")] == [
        "yyyy-mm-dd hh:mm:ss",
        "dd.mm.yyyy hh:mm",
        "yyyy-mm-dd",
    ]
    assert [sheets["Early"][f"A{row}"].value for row in range(2, 9)] == _EARLY[:7]  # openpyxl counts as Excel does


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        pytest.param(pl.Datetime, "dd.mm.yyyy hh:mm", id="kind"),
        pytest.param(pl.Datetime("ms"), "dd.mm.yyyy hh:mm", id="unit"),  # the type of the columns, with its unit
        pytest.param(pl.Datetime("us"), "yyyy-mm-dd hh:mm:ss", id="other unit"),  # Polars' own format for both
        pytest.param((pl.Datetime, pl.Date), "dd.mm.yyyy hh:mm", id="group"),
        pytest.param(frozenset({pl.Datetime, pl.Duration}), "dd.mm.yyyy hh:mm", id="frozenset"),
    ],
)
def test_write_frame_gives_day_numbers_the_format_of_the_other_date_times(tmp_path, key, expected):
    """A column of date-times before 1900-03-01, written as Excel's day numbers, gets the format
    that a plugin's ``dtype_formats`` gives the other date-times, whatever kind of key has it.
    (In 0.7.1 such date-times were no day numbers: they were written a day off, see
    test_write_frame_writes_dates_as_the_export_does.)"""
    path = tmp_path / "book.xlsx"
    frame = pl.DataFrame(
        {
            "Early": pl.Series([dt.datetime(1900, 1, 1, 8)], dtype=pl.Datetime("ms")),
            "Later": pl.Series([dt.datetime(2025, 1, 1, 8)], dtype=pl.Datetime("ms")),
        }
    )
    with xlsxwriter.Workbook(str(path)) as book:
        xlsx.write_frame(frame, book, "S", dtype_formats={key: "dd.mm.yyyy hh:mm"})
    cells = openpyxl.load_workbook(path)["S"]
    assert cells["A2"].value == dt.datetime(1900, 1, 1, 8)  # openpyxl counts as Excel does
    assert [cells["A2"].number_format, cells["B2"].number_format] == [expected, expected]


@pytest.mark.parametrize("unit", ["us", "ns"])
def test_write_frame_gives_zoned_day_numbers_the_format_of_the_other_date_times(tmp_path, unit):
    """Polars writes date-times with a time zone as their local times, those of nanoseconds in
    microseconds (see xlsx._local_type): the day numbers of such a column get the format of the
    key that Polars uses for the later date-times of the same type."""
    path = tmp_path / "book.xlsx"
    moments = [dt.datetime(1900, 1, 1, 8), dt.datetime(2025, 1, 1, 8)]
    zoned = pl.Series(moments, dtype=pl.Datetime(unit)).dt.replace_time_zone("Europe/Berlin")
    frame = pl.DataFrame({"Early": zoned[:1], "Later": zoned[1:]})
    with xlsxwriter.Workbook(str(path)) as book:
        xlsx.write_frame(frame, book, "S", dtype_formats={pl.Datetime("us"): "dd.mm.yyyy hh:mm"})
    cells = openpyxl.load_workbook(path)["S"]
    assert [cells["A2"].value, cells["B2"].value] == moments  # local times
    assert [cells["A2"].number_format, cells["B2"].number_format] == ["dd.mm.yyyy hh:mm"] * 2


def test_a_row_without_a_format_leaves_a_day_number_column_the_steps_format(act, tmp_path):
    """A row of the formats for single columns without a format counts for nothing, also for a
    column written as Excel's day numbers."""
    path = tmp_path / "out.xlsx"
    df = pl.DataFrame({"Early": [dt.datetime(1900, 1, 1, 8, 30)], "Later": [dt.datetime(2025, 1, 1, 8, 30)]})
    rows = [{"column": "Early", "format": ""}, {"column": "Later", "format": ""}]
    act("excel.export", df, {"file": str(path), "column_formats": rows}, StubContext(mode="run"))
    sheet = openpyxl.load_workbook(path).worksheets[0]
    assert [sheet["A2"].number_format, sheet["B2"].number_format] == ["dd.mm.yyyy hh:mm:ss"] * 2


def test_nanoseconds_of_january_1900_and_of_2262_are_written_as_excel_counts_them(act, tmp_path):
    """A column of nanoseconds holds date-times up to 2262-04-11: counted from Excel's day 0, the
    nanoseconds after 2192 are beyond 64 bits. Its day numbers are counted in microseconds, as all
    date-times are written."""
    path = tmp_path / "out.xlsx"
    moments = [dt.datetime(1900, 1, 1, 12), dt.datetime(2192, 6, 1), dt.datetime(2262, 4, 11, 23, 47, 16, 854775)]
    act("excel.export", pl.DataFrame({"When": pl.Series(moments, dtype=pl.Datetime("ns"))}), {"file": str(path)})
    later = [(moment - dt.datetime(1899, 12, 30)) / dt.timedelta(days=1) for moment in moments[1:]]
    assert _day_numbers(path) == pytest.approx([1.5, *later], abs=1e-9)
    assert act("excel.import", None, {"file": str(path)})["When"].to_list() == [
        *moments[:2],
        dt.datetime(2262, 4, 11, 23, 47, 16, 855000),  # to the millisecond, as Excel shows it
    ]


@pytest.mark.parametrize("existing", ["file", "sheet"])
def test_date_times_with_a_time_zone_count_by_their_local_time_at_both_ends(act, tmp_path, existing):
    """The local time is checked and written, as the grid shows it: in Berlin one hour ahead of
    UTC, in New York five hours behind (in winter, also in 1899 and in 9999)."""
    params = _target(tmp_path, existing)
    path = Path(params["file"])

    def micros(moment: dt.datetime) -> int:
        return (moment - dt.datetime(1970, 1, 1)) // dt.timedelta(microseconds=1)

    def zoned(zone: str, *values: int) -> pl.Series:  # microseconds since 1970 in UTC: also after 9999
        return pl.Series([*values, None], dtype=pl.Int64).cast(pl.Datetime("us", "UTC")).dt.convert_time_zone(zone)

    end, hour = micros(dt.datetime(9999, 12, 31, 23, 59, 59, 999999)), 3_600_000_000
    berlin, new_york = micros(dt.datetime(1899, 12, 31, 23)), micros(dt.datetime(1900, 1, 1, 5))  # 1900-01-01 00:00
    inside = pl.DataFrame(
        {"Berlin": zoned("Europe/Berlin", berlin, end - hour), "New York": zoned("America/New_York", new_york, end + 5 * hour)}
    )
    act("excel.export", inside, params, StubContext(mode="run"))
    last = 2958466 - 1 / 86_400_000  # 9999-12-31 23:59:59.999
    assert _day_numbers(path, "A") == pytest.approx([1, last], abs=1e-9)
    assert _day_numbers(path, "B") == pytest.approx([1, last], abs=1e-9)
    outside = {
        "Berlin": (zoned("Europe/Berlin", berlin - 1), "1899-12-31 23:59:59.999999"),
        "Late Berlin": (zoned("Europe/Berlin", end - hour + 1), "+10000-01-01 00:00:00"),
        "New York": (zoned("America/New_York", new_york - 1), "1899-12-31 23:59:59.999999"),
        "Late New York": (zoned("America/New_York", end + 5 * hour + 1), "+10000-01-01 00:00:00"),
    }
    for name, (values, shown) in outside.items():
        with pytest.raises(ActionError) as raised:
            act("excel.export", values.to_frame(name), params, StubContext(mode="run"))
        assert str(raised.value) == f"{_HOLDS_1900}. Dates outside: {name} has 1 (e.g. {shown}). {_TO_TEXT}"


@pytest.mark.parametrize(("existing", "date_1904"), [("file", False), ("sheet", False), ("sheet", True)])
def test_date_times_after_excels_last_moment_are_written_as_that_moment(act, tmp_path, existing, date_1904):
    """Excel counts in milliseconds, up to 9999-12-31 23:59:59.999: a date-time after it and before
    10000-01-01, such as the end of SQL Server's datetime2 (9999-12-31 23:59:59.9999999, .999999 in
    microseconds), is written as that moment, without a warning. It stopped the export; before, it
    was written as the day after 9999 (##### in Excel). 10000-01-01 stops, also in a workbook of
    the 1904 date system, whose day numbers start at 1904-01-01."""
    params = _target(tmp_path, existing, date_1904)
    path = Path(params["file"])
    last_day = 2957003 if date_1904 else 2958465
    moments = [dt.datetime(9999, 12, 31, 23, 59, 59, micro) for micro in (998000, 999000, 999500, 999999)]
    ctx = StubContext(mode="run")
    act("excel.export", pl.DataFrame({"When": [*moments, None]}), params, ctx)
    assert ctx.warnings == []
    numbers = _day_numbers(path)
    assert numbers[1] == numbers[2] == numbers[3] == pytest.approx(last_day + 1 - 1 / 86_400_000, abs=1e-9)
    assert numbers[0] < numbers[1] < last_day + 1
    back = act("excel.import", None, {"file": str(path), "sheet": params.get("sheet", "")})  # without the empty row
    assert back["When"].to_list() == [moments[0], *[dt.datetime(9999, 12, 31, 23, 59, 59, 999000)] * 3]
    after = pl.Series([dt.datetime(9999, 12, 31)]).dt.offset_by("1d")  # 10000-01-01, beyond Python's dates
    with pytest.raises(ActionError, match=r"Dates outside: When has 1 \(e\.g\. \+10000-01-01 00:00:00\)\. To export"):
        act("excel.export", after.to_frame("When"), params, StubContext(mode="run"))


def test_dates_near_excels_first_and_last_day_come_back_from_the_file(act, tmp_path):
    """The Excel import reads what the export wrote: also date-times of 1900-01-01, which were
    Excel's day 0 and came back as times of day, and the end of 9999 (to the millisecond)."""
    path = tmp_path / "out.xlsx"
    moments = [dt.datetime(1900, 1, 1, 8, 30), dt.datetime(1900, 2, 28, 12), dt.datetime(1900, 3, 1, 6)]
    df = pl.DataFrame(
        {
            "Day": [dt.date(1900, 1, 1), dt.date(1900, 2, 28), dt.date(1900, 3, 1), dt.date(9999, 12, 31)],
            "When": [*moments, dt.datetime(9999, 12, 31, 23, 59, 59, 999999)],
            "Morning": [dt.datetime(1900, 1, 1, 8, 30), dt.datetime(1900, 1, 1, 17), None, None],
        }
    )
    act("excel.export", df, {"file": str(path)}, StubContext(mode="run"))
    back = act("excel.import", None, {"file": str(path)})
    assert back["Day"].to_list() == df["Day"].to_list()
    assert back["When"].to_list() == [*moments, dt.datetime(9999, 12, 31, 23, 59, 59, 999000)]
    assert back["Morning"].to_list() == df["Morning"].to_list()  # date-times, not times of day


def test_dates_outside_excel_files_are_counted_by_column(act, tmp_path):
    """Only the dates outside are counted; a date after 9999 stopped with a technical message
    ("year must be in 1..9999")."""
    after = pl.Series([dt.date(9999, 12, 31)]).dt.offset_by("1d")  # beyond Python's dates
    df = pl.DataFrame(
        {
            "^D.*$": pl.Series([dt.date(1899, 12, 30), dt.date(2025, 1, 1)]).append(after),
            "Late": pl.Series([None, dt.datetime(2025, 1, 1)]).append(after.cast(pl.Datetime("us"))),
            "Early": [dt.datetime(1900, 1, 1), dt.datetime(9999, 12, 31, 23, 59, 59, 999999), None],
        }
    )
    with pytest.raises(ActionError) as raised:
        act("excel.export", df, {"file": str(tmp_path / "out.xlsx")}, StubContext(mode="run"))
    assert str(raised.value) == (
        f"{_HOLDS_1900}. Dates outside: ^D.*$ has 2 (e.g. 1899-12-30) and Late has 1 (e.g. +10000-01-01 00:00:00). To "
        "export them, change these columns to text before this step (Change type / format)"
    )
    path = tmp_path / "last.xlsx"
    early = pl.Series([-(2**63) + 1, 1_767_225_600_000_000_001], dtype=pl.Int64).cast(pl.Datetime("ns"))
    now = pl.Series([1_767_225_600_000_000_001, None], dtype=pl.Int64).cast(pl.Datetime("ns"))  # 2026-01-01
    with pytest.raises(ActionError, match=r"Dates outside: Early has 1 \(e\.g\. 1677-09-21 00:12:43\.145224193\)\. To export"):
        act("excel.export", pl.DataFrame({"Early": early, "Now": now}), {"file": str(path)}, StubContext(mode="run"))
    act("excel.export", pl.DataFrame({"Now": now}), {"file": str(path)}, StubContext(mode="run"))
    assert openpyxl.load_workbook(path).active["A2"].value == dt.datetime(2026, 1, 1)
    many = pl.DataFrame({f"C{i}": [dt.date(1, 1, 1)] for i in range(7)})
    with pytest.raises(ActionError, match=r"C4 has 1 \(e\.g\. 0001-01-01\) and 2 more columns have some\. To export them"):
        act("excel.export", many, {"file": str(tmp_path / "many.xlsx")}, StubContext(mode="run"))


def test_a_workbook_of_the_1904_date_system_holds_dates_from_1904(act, tmp_path):
    """A sheet written into a workbook of the 1904 date system (some made on a Mac): its day
    numbers start at 1904-01-01, so an earlier date stops the export."""
    path = tmp_path / "mac.xlsx"
    book = xlsxwriter.Workbook(str(path), {"date_1904": True})
    book.add_worksheet("Data").write("A1", "old")
    book.close()
    before = path.read_bytes()
    params = {"file": str(path), "sheet": "Data", "existing": "sheet"}
    with pytest.raises(ActionError) as raised:
        act("excel.export", pl.DataFrame({"When": [dt.datetime(1903, 12, 31, 23, 59, 59)]}), params, StubContext(mode="run"))
    assert str(raised.value) == (
        "This workbook holds dates from 1904-01-01 to 9999-12-31 23:59:59.999, as it uses the 1904 date system. Dates "
        f"outside: When has 1 (e.g. 1903-12-31 23:59:59). {_TO_TEXT}"
    )
    assert path.read_bytes() == before
    days = pl.DataFrame({"When": [dt.datetime(1904, 1, 1), dt.datetime(1904, 1, 2, 6)], "Day": [dt.date(1904, 1, 1), dt.date(1904, 1, 2)]})
    act("excel.export", days, params, StubContext(mode="run"))
    book = openpyxl.load_workbook(path)
    assert book.epoch == dt.datetime(1904, 1, 1)
    assert [book["Data"]["A3"].value, book["Data"]["B3"].value] == [dt.datetime(1904, 1, 2, 6), dt.datetime(1904, 1, 2)]


@pytest.mark.parametrize("existing", ["file", "sheet"])
def test_exact_decimals_without_decimal_places_get_the_whole_number_format(act, tmp_path, existing):
    """Every exact decimal got the decimal number format, so an ID of a decimal(30, 0) from a
    database showed as 12,345,678,901,234,600,000,000.00. Those without decimal places get the
    whole number format now, in a new workbook and in one sheet of an existing one; a format for
    the single column still comes first."""
    D = decimal.Decimal
    df = pl.DataFrame(
        {
            "Id": pl.Series([D("12345678901234567890123"), D("5")], dtype=pl.Decimal(30, 0)),
            "Code": pl.Series([D("17"), D("5")], dtype=pl.Decimal(5, 0)),
            "Amount": pl.Series([D("1.50"), D("2.25")], dtype=pl.Decimal(10, 2)),
            "Qty": [3, 5],
        }
    )
    path = tmp_path / "ids.xlsx"
    if existing == "sheet":
        act("excel.export", pl.DataFrame({"x": [1]}), {"file": str(path), "sheet": "Other"}, StubContext(mode="run"))
    params = {"file": str(path), "sheet": "Ids", "existing": existing}
    act("excel.export", df, params, StubContext(mode="run"))
    cells = openpyxl.load_workbook(path)["Ids"]
    assert [cells[f"{c}2"].number_format for c in "ABCD"] == ["0", "0", "#,##0.00", "0"]
    assert [cells["B2"].value, cells["C3"].value] == [17, 2.25]
    formats = {"integer_format": "#,##0", "column_formats": [{"column": "Code", "format": "00000"}]}
    act("excel.export", df, params | formats, StubContext(mode="run"))
    cells = openpyxl.load_workbook(path)["Ids"]
    assert [cells[f"{c}2"].number_format for c in "ABCD"] == ["#,##0", "00000", "#,##0.00", "#,##0"]


@pytest.mark.parametrize("existing", ["file", "sheet"])
def test_numbers_that_excel_rounds_are_counted(act, tmp_path, existing):
    """Excel keeps 15 significant digits: 9007199254740993 became 9007199254740992 without a
    word. Whole numbers and exact decimals stay numbers, and the step says how many of them each
    column has, in a new workbook and in one sheet of an existing one."""
    D = decimal.Decimal
    df = pl.DataFrame({
        "Id": pl.Series([9007199254740993, 9223372036854775807, 5, 10**18, None, -1234567890123456], dtype=pl.Int64),
        "Big": pl.Series([2**64 - 1, 7, 7, 7, 7, 7], dtype=pl.UInt64),
        "Amount": pl.Series([D("12345678901234567890.1234"), D("1.5"), D("123456789012345"), None, None, None], dtype=pl.Decimal(38, 4)),
        "Small": pl.Series([D("12345678.12")] * 6, dtype=pl.Decimal(10, 2)),  # at most 10 digits
        "Ratio": [0.1 + 0.2, 1e300, 2 / 3, 1.0, None, 123456789012345680.0],  # decimal numbers: Excel's own
    })  # fmt: skip
    path = tmp_path / "numbers.xlsx"
    if existing == "sheet":
        act("excel.export", pl.DataFrame({"x": [1]}), {"file": str(path), "sheet": "Other"}, StubContext(mode="run"))
    ctx = StubContext(mode="run")
    act("excel.export", df, {"file": str(path), "sheet": "Numbers", "existing": existing}, ctx)
    assert ctx.warnings == [
        "Excel keeps 15 significant digits of a number, and rounds longer ones: Id has 3 (e.g. 9007199254740993), Big has 1 "
        "(e.g. 18446744073709551615) and Amount has 1 (e.g. 12345678901234567890.1234). To keep all their digits, change "
        "these columns to text before this step (Change type / format)."
    ]
    cells = openpyxl.load_workbook(path)["Numbers"]
    assert [cells["A2"].value, cells["B2"].value, cells["C2"].value] == [9007199254740992, 1.844674407370955e19, 1.234567890123457e19]
    ctx = StubContext(mode="run")
    act("excel.export", df.select("Id", "Small", "Ratio").with_columns(pl.col("Id").cast(pl.String)), {"file": str(path), "sheet": "Numbers", "existing": existing}, ctx)
    assert not ctx.warnings and openpyxl.load_workbook(path)["Numbers"]["A2"].value == "9007199254740993"
    six = pl.DataFrame({f"N{i}": [10**17 + 1] for i in range(6)})
    ctx = StubContext(mode="run")
    act("excel.export", six, {"file": str(tmp_path / "six.xlsx")}, ctx)
    assert "N4 has 1 (e.g. 100000000000000001) and 1 more column has some. To keep" in ctx.warnings[0]
    ctx = StubContext(mode="run")
    act("excel.export", df.slice(1, 1).select("Id"), {"file": str(path), "sheet": "Numbers"}, ctx)
    assert ctx.warnings == [
        "Excel keeps 15 significant digits of a number, and rounds longer ones: Id has 1 (e.g. 9223372036854775807). To keep "
        "all their digits, change this column to text before this step (Change type / format)."
    ]


_WIDE_NUMBERS = """
import sys

import polars as pl
from tafl.api.testing import StubContext
from tafl.core import Registry

registry = Registry()
registry.load_builtin()
df = pl.DataFrame({f"c{i}": [9007199254740993, i] for i in range(4_001)})
ctx = StubContext(mode="run")
registry.actions["excel.export"](df, {"file": sys.argv[1]}, ctx)
assert ctx.warnings == [
    "Excel keeps 15 significant digits of a number, and rounds longer ones: "
    + ", ".join(f"c{i} has 1 (e.g. 9007199254740993)" for i in range(5))
    + " and 3,996 more columns have some. To keep all their digits, change these columns to text before this step "
    "(Change type / format)."
], ctx.warnings
"""


_WIDE_IDS = """
import sys
from decimal import Decimal

import openpyxl
import polars as pl
from tafl.api.testing import StubContext
from tafl.core import Registry

registry = Registry()
registry.load_builtin()
df = pl.DataFrame({f"c{i}": pl.Series([Decimal(i)], dtype=pl.Decimal(20 + i % 2, 0)) for i in range(4_001)})
registry.actions["excel.export"](df, {"file": sys.argv[1]}, StubContext(mode="run"))
cells = openpyxl.load_workbook(sys.argv[1], read_only=True).active
row = next(cells.iter_rows(min_row=2, max_row=2))
assert [cell.value for cell in row] == list(range(4_001)) and {cell.number_format for cell in row} == {"0"}, row[:3]
"""


_WIDE_DATES = """
import datetime as dt
import sys
import zipfile

import polars as pl
from tafl.api import ActionError
from tafl.api.testing import StubContext
from tafl.core import Registry

registry = Registry()
registry.load_builtin()
df = pl.DataFrame({f"c{i}": [dt.date(2025, 1, 1), dt.date(1899, 12, 30) if i % 2 else None] for i in range(4_001)})
try:
    registry.actions["excel.export"](df, {"file": sys.argv[1]}, StubContext(mode="run"))
    raise AssertionError("written")
except ActionError as error:
    message = str(error)
listed = ", ".join(f"c{i} has 1 (e.g. 1899-12-30)" for i in (1, 3, 5, 7, 9))
assert f"Dates outside: {listed} and 1,995 more columns have some. To export them" in message, message
inside = pl.DataFrame({f"c{i}": [dt.date(2025, 1, 1), dt.date(1900, 1, 1)] for i in range(4_001)})
registry.actions["excel.export"](inside, {"file": sys.argv[1]}, StubContext(mode="run"))
ends = [dt.datetime(1900, 1, 1, 12), dt.datetime(9999, 12, 31, 23, 59, 59, 999999)]  # Excel's day 1.5 and its last moment
registry.actions["excel.export"](pl.DataFrame({f"t{i}": ends for i in range(4_001)}), {"file": sys.argv[1]}, StubContext(mode="run"))
with zipfile.ZipFile(sys.argv[1]) as archive:
    xml = archive.read("xl/worksheets/sheet1.xml").decode()
assert xml.count("<v>1.5</v>") == 4_001 and xml.count("<v>2958465.999999988</v>") == 4_001
"""


def test_dates_outside_excel_files_are_counted_in_a_wide_table(tmp_path):
    """4,001 columns of dates: the count looks at all of them at once; 4,001 columns of date-times
    in January 1900 and at the end of 9999 are written as Excel counts them (in a process of its
    own, so that an end of the process shows as a failed test)."""
    done = subprocess.run([sys.executable, "-c", _WIDE_DATES, str(tmp_path / "dates.xlsx")], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, f"exit code {done.returncode:#x}: {done.stderr[-800:]}"


def test_exact_decimals_without_decimal_places_of_a_wide_table_get_the_whole_number_format(tmp_path):
    """4,001 columns of two types of exact decimals without decimal places: each type gets the
    whole number format (in a process of its own, so that an end of the process shows as a failed
    test)."""
    done = subprocess.run([sys.executable, "-c", _WIDE_IDS, str(tmp_path / "ids.xlsx")], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, f"exit code {done.returncode:#x}: {done.stderr[-800:]}"


def test_numbers_that_excel_rounds_are_counted_in_a_wide_table(tmp_path):
    """4,001 columns of whole numbers: the count looks at all of them at once, and a deep Polars
    expression would end the process (in a process of its own, so that such an end shows as a
    failed test)."""
    done = subprocess.run([sys.executable, "-c", _WIDE_NUMBERS, str(tmp_path / "wide.xlsx")], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, f"exit code {done.returncode:#x}: {done.stderr[-800:]}"


class _Point:
    """A value of a plugin's own type."""

    def __str__(self) -> str:
        return "POINT (8.5 47.4)"


def test_export_lists_records_and_values_of_a_plugins_own_type_as_text(act, tmp_path):
    df = pl.DataFrame(
        [
            pl.Series("tags", [["red", "blue"], None, ["ab"] * 6_000]),
            pl.Series("size", [{"w": 1, "h": 2}, None, None]),
            pl.Series("place", [_Point(), None, None], dtype=pl.Object),
        ]
    )
    ctx = StubContext()
    path = tmp_path / "out.xlsx"
    act("excel.export", df, {"file": str(path)}, ctx)
    rows = [[cell.value for cell in row] for row in openpyxl.load_workbook(path).active.iter_rows()]
    assert rows[:3] == [["tags", "size", "place"], ["['red', 'blue']", "{'w': 1, 'h': 2}", "POINT (8.5 47.4)"], [None, None, None]]
    assert rows[3][0] == str(["ab"] * 6_000)[:32_767]
    assert ctx.warnings == ["1 text was cut to 32,767 characters (an emoji counts as two), the most an Excel cell holds"]


def test_export_more_rows_than_a_sheet_holds(act, tmp_path):
    with pytest.raises(ActionError, match=r"The table has 1,048,576 rows, but an Excel sheet holds at most 1,048,575"):
        act("excel.export", pl.DataFrame({"a": range(1_048_576)}), {"file": str(tmp_path / "big.xlsx")})
    assert not list(tmp_path.iterdir())


def test_the_help_fits_both_choices_for_an_existing_file(registry):
    existing = next(p for p in registry.actions["excel.export"].params if p.key == "existing")
    assert existing.help.startswith("Replace the whole file: a new workbook with only this sheet. Replace only this sheet:")


def test_dont_export_an_empty_table(act, registry, tmp_path):
    path, empty = tmp_path / "out.xlsx", pl.DataFrame(schema={"a": pl.Int64})
    act("excel.export", pl.DataFrame({"a": [1]}), {"file": str(path)})
    before = path.read_bytes()
    for existing in ("file", "sheet"):
        ctx = StubContext()
        act("excel.export", empty, {"file": str(path), "existing": existing, "skip_empty": True}, ctx)
        assert path.read_bytes() == before and ctx.messages == [("info", "Not exported: the table is empty")]
    act("excel.export", empty, {"file": str(tmp_path / "new.xlsx"), "skip_empty": True})
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out.xlsx"]
    act("excel.export", empty, {"file": str(path)})  # off: as before, the header only
    assert [[c.value for c in row] for row in openpyxl.load_workbook(path).active] == [["a"]]
    export = registry.actions["excel.export"]
    assert export.version == 3 and export.upgrade({"file": "a.xlsx"}, 2) == {"file": "a.xlsx", "skip_empty": False}
    assert export.upgrade({"file": "a.xlsx"}, 1) == {"file": "a.xlsx", "existing": "file", "skip_empty": False}


def test_a_table_without_columns_gives_an_empty_sheet(act, tmp_path):
    """As the CSV export gives an empty file, e.g. for a folder import without files and without
    its File column."""
    path = tmp_path / "out.xlsx"
    ctx = StubContext()
    act("excel.export", pl.DataFrame(), {"file": str(path), "sheet": "Data"}, ctx)
    book = openpyxl.load_workbook(path)
    assert book.sheetnames == ["Data"] and book["Data"].max_column == 1 and book["Data"]["A1"].value is None
    assert ctx.messages == [("info", f"Wrote 0 rows to {path} (sheet 'Data')")]
    act("excel.export", pl.DataFrame({"a": [1]}), {"file": str(path), "sheet": "Other", "existing": "sheet"})
    act("excel.export", pl.DataFrame(), {"file": str(path), "sheet": "Other", "existing": "sheet"})
    book = openpyxl.load_workbook(path)
    assert book.sheetnames == ["Data", "Other"] and book["Other"]["A1"].value is None


def test_a_failed_export_leaves_the_old_file(act, tmp_path, monkeypatch):
    path = tmp_path / "out.xlsx"
    act("excel.export", pl.DataFrame({"a": [1]}), {"file": str(path)})
    before = path.read_bytes()

    def broken(self, workbook=None, **options):
        Path(workbook.filename).write_bytes(b"PK")
        raise pl.exceptions.InvalidOperationError("broken")

    monkeypatch.setattr(pl.DataFrame, "write_excel", broken)
    with pytest.raises(pl.exceptions.InvalidOperationError):
        act("excel.export", pl.DataFrame({"a": [2]}), {"file": str(path)})
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["out.xlsx"]  # no temporary file left


@pytest.mark.skipif(sys.platform != "win32", reason="Windows locks open files")
def test_export_to_a_workbook_that_is_open(act, tmp_path):
    path = tmp_path / "out.xlsx"
    act("excel.export", pl.DataFrame({"a": [1]}), {"file": str(path)})
    before = path.read_bytes()
    with open(path, "rb"), pytest.raises(ActionError, match=r"out.xlsx is open in another program \(e.g. Excel\)"):
        act("excel.export", pl.DataFrame({"a": [2]}), {"file": str(path)})
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["out.xlsx"]


def test_a_column_name_that_tafl_doesnt_take_in_stops_the_import(act, tmp_path):
    """A header of more than 1,000 characters: later steps and the grid can't work with it."""
    path = tmp_path / "names.xlsx"
    workbook = openpyxl.Workbook()
    workbook.active.append(["n" * 1001, "x"])
    workbook.active.append([1, 2])
    workbook.save(path)
    with pytest.raises(ActionError, match="it has 1,001 characters, and a column's name can have at most 1,000"):
        act("excel.import", None, {"file": str(path)})


@pytest.mark.parametrize(("serial", "shown"), [(2958466, "10000-01-01"), (10_000_000, "29279-01-24")])
def test_dates_beyond_the_year_9999_make_their_column_text(act, tmp_path, serial, shown):
    """A date format on a number of 2958466 or more (an id, for example) is a date after 9999-12-31,
    which Python and Tafl don't take: the import stopped. The column is text now, with a warning, as
    type detection keeps such a column of a CSV file; 9999-12-31 itself is a date."""
    path = tmp_path / "far.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["Due", "Last", "n"])
    for row, (due, last) in enumerate([(serial, 2958465), (45000, 45000)], start=2):
        for column, value in ((1, due), (2, last)):
            sheet.cell(row=row, column=column, value=value).number_format = "yyyy-mm-dd"
        sheet.cell(row=row, column=3, value=row)
    workbook.save(path)
    ctx = StubContext()
    df = act("excel.import", None, {"file": str(path)}, ctx)
    assert df.schema["Due"] == pl.String and df["Due"].to_list() == [shown, "2023-03-15"]
    assert df.schema["Last"] == pl.Date and df["Last"].to_list() == [dt.date(9999, 12, 31), dt.date(2023, 3, 15)]
    assert ctx.warnings == [f"Due becomes text: its dates are outside the years 1 to 9999 that Tafl takes in, e.g. '{shown}'"]


def test_date_times_beyond_the_year_9999_make_their_column_text(act, tmp_path):
    """As dates: the warning says date-times, and the texts have their times (an empty cell stays
    empty)."""
    path = tmp_path / "far.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.append(["At", "n"])
    for row, value in enumerate([2958466.5, 45000.25, None], start=2):
        sheet.cell(row=row, column=1, value=value).number_format = "yyyy-mm-dd hh:mm:ss"
        sheet.cell(row=row, column=2, value=row)
    workbook.save(path)
    ctx = StubContext()
    df = act("excel.import", None, {"file": str(path)}, ctx)
    assert df.schema["At"] == pl.String and df["At"].to_list() == ["10000-01-01 12:00:00", "2023-03-15 06:00:00", None]
    assert ctx.warnings == [
        "At becomes text: its date-times are outside the years 1 to 9999 that Tafl takes in, e.g. '10000-01-01 12:00:00'"
    ]


def _day_numbers_book(path: Path, columns: dict[str, list], fmt: str = "dd.mm.yyyy", date_1904: bool = False, title: bool = False):
    """A workbook with the columns' values as Excel's day numbers with the format ``fmt`` (a text
    stays text), below a title and an empty row with ``title``."""
    book = xlsxwriter.Workbook(str(path), {"date_1904": date_1904})
    date = book.add_format({"num_format": fmt})
    sheet = book.add_worksheet("S")
    top = 2 if title else 0
    if title:
        sheet.write_string(0, 0, "A title")
    for column, (name, values) in enumerate(columns.items()):
        sheet.write_string(top, column, name)
        for row, value in enumerate(values, start=top + 1):
            if isinstance(value, str):
                sheet.write_string(row, column, value)
            elif value is not None:
                sheet.write_number(row, column, value, date)
    book.close()
    return path


def _day_60_message(column: str, row: int, file: str = "days.xlsx") -> str:
    return (
        f"Sheet 'S' of {file}, column '{column}': the date 1900-02-29, first in row {row}, doesn't exist (1900 was no leap "
        "year), although Excel counts it as its day 60; a cell that shows only a time of day can be on that day too. "
        "Correct the cell in the workbook"
    )


@pytest.mark.parametrize(
    ("values", "row"),
    [
        ([58, 60, 61, 60], 3),  # the first one: 1900-02-28 in row 3 (row 1 holds the column names)
        ([60.5, 59], 2),  # a date-time on that day
        ([59, 60.99998842592], 3),  # its last second
        ([None, 59, 60], 4),
        ([61, 60.5], 3),  # a date-time on that day, and no midnight of 1900-02-28 in the column
    ],
)
def test_excels_day_60_stops_the_import(act, tmp_path, values, row):
    """Excel's day 60 is 1900-02-29, a day that doesn't exist: it came in as 1900-02-28, as day 59,
    without a message. Now the import stops and names the column and the first row."""
    path = _day_numbers_book(tmp_path / "days.xlsx", {"n": [1] * len(values), "When": values}, "dd.mm.yyyy hh:mm:ss")
    with pytest.raises(ActionError) as raised:
        act("excel.import", None, {"file": str(path)})
    assert str(raised.value) == _day_60_message("When", row)


def test_a_time_of_day_on_excels_day_60_stops_the_import(act, tmp_path):
    """A cell of Excel's day 60 that shows only a time of day (60.25 as 06:00, as a sum of times
    can be): the message says that such a cell can be on that day."""
    path = _day_numbers_book(tmp_path / "days.xlsx", {"When": [0.25, 60.25]}, "hh:mm")
    with pytest.raises(ActionError) as raised:
        act("excel.import", None, {"file": str(path)})
    assert str(raised.value) == _day_60_message("When", 3)


def test_the_days_around_excels_day_60_come_in(act, tmp_path):
    """Day 59 is 1900-02-28 (also its last second), day 61 1900-03-01; a column without a value on
    1900-02-28 is not read again."""
    path = _day_numbers_book(tmp_path / "days.xlsx", {"When": [1, 59, 59.99998842592, 61, 61.5]}, "dd.mm.yyyy hh:mm:ss")
    df = act("excel.import", None, {"file": str(path)})
    assert df["When"].to_list() == [
        dt.datetime(1900, 1, 1),
        dt.datetime(1900, 2, 28),
        dt.datetime(1900, 2, 28, 23, 59, 59),
        dt.datetime(1900, 3, 1),
        dt.datetime(1900, 3, 1, 12),
    ]


def test_excels_day_60_counts_the_rows_of_the_sheet(act, tmp_path):
    """Below a title, with the column names in row 3; with no header row, from row 1."""
    path = _day_numbers_book(tmp_path / "days.xlsx", {"When": [59, 61, 60]}, title=True)
    with pytest.raises(ActionError) as raised:
        act("excel.import", None, {"file": str(path), "header_row": 3})
    assert str(raised.value) == _day_60_message("When", 6)
    with pytest.raises(ActionError) as raised:
        act("excel.import", None, {"file": str(path), "header_row": 0})
    assert str(raised.value) == _day_60_message("Column 1", 6)  # text: the title and the column name are in it


def test_excels_day_60_in_a_column_of_several_kinds_of_cells(act, tmp_path):
    """Such a column becomes text, with the date 1900-02-28 00:00:00 for day 60 (1900-02-28 12:00:00
    for 60.5): it stops too. The text 1900-02-28 itself is no day 60."""
    path = _day_numbers_book(tmp_path / "days.xlsx", {"Note": ["1900-02-28 00:00:00", 59, "x"], "Mixed": ["x", 59, 60]})
    with pytest.raises(ActionError) as raised:
        act("excel.import", None, {"file": str(path)})
    assert str(raised.value) == _day_60_message("Mixed", 4)
    path = _day_numbers_book(tmp_path / "noon.xlsx", {"Mixed": ["x", 60.5]})
    with pytest.raises(ActionError) as raised:
        act("excel.import", None, {"file": str(path)})
    assert str(raised.value) == _day_60_message("Mixed", 3, "noon.xlsx")
    path = _day_numbers_book(tmp_path / "text.xlsx", {"Note": ["1900-02-28 00:00:00", 59, "x"]})
    df = act("excel.import", None, {"file": str(path)})
    assert df["Note"].to_list() == ["1900-02-28 00:00:00", "1900-02-28 00:00:00", "x"]


def test_excels_day_60_names_the_first_column_of_the_sheet_with_it(act, tmp_path):
    """The columns are read again together: the first one in the sheet's order is named, a column of
    texts before one of dates too; a column without name and values before it changes nothing."""
    path = _day_numbers_book(tmp_path / "days.xlsx", {"Note": ["x", 60], "When": [60, 59]})
    with pytest.raises(ActionError) as raised:
        act("excel.import", None, {"file": str(path)})
    assert str(raised.value) == _day_60_message("Note", 3)
    path = _day_numbers_book(tmp_path / "days.xlsx", {"n": ["a", "b"], "": [None, None], "When": [59, 60]})
    with pytest.raises(ActionError) as raised:
        act("excel.import", None, {"file": str(path)})
    assert str(raised.value) == _day_60_message("When", 3)


def test_columns_on_1900_02_28_without_day_60_come_in(act, tmp_path):
    """Several columns with day 59 (1900-02-28) are read again together and come in as they are."""
    columns = {f"c{k}": [59, 61] if k % 2 else ["x", 59] for k in range(6)}
    df = act("excel.import", None, {"file": str(_day_numbers_book(tmp_path / "days.xlsx", columns))})
    assert df["c1"].to_list() == [dt.date(1900, 2, 28), dt.date(1900, 3, 1)]
    assert df["c4"].to_list() == ["x", "1900-02-28 00:00:00"]


def test_day_60_of_a_workbook_of_the_1904_date_system_is_a_day_as_others(act, tmp_path):
    """There, the day numbers count from 1904-01-01: 60 is 1904-03-01."""
    path = _day_numbers_book(tmp_path / "mac.xlsx", {"When": [0, 60]}, date_1904=True)
    df = act("excel.import", None, {"file": str(path)})
    assert df["When"].to_list() == [dt.date(1904, 1, 1), dt.date(1904, 3, 1)]


def test_excels_day_60_names_the_sheet_and_the_file(act, tmp_path):
    """Of all sheets of all files of a folder: the first one with day 60."""
    folder = tmp_path / "in"
    folder.mkdir()
    _day_numbers_book(folder / "a.xlsx", {"When": [59, 61]})
    _day_numbers_book(folder / "b.xlsx", {"When": [61, 60]})
    with pytest.raises(ActionError) as raised:
        act("excel.import", None, {"source": "folder", "folder": str(folder), "sheets": "all"})
    assert str(raised.value) == _day_60_message("When", 3, "b.xlsx")
