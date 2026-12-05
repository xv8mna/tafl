"""Excel export keeps text as text: on every path, each text is a string cell, exactly as it is.
No formula, no link, no raw XML and no empty cell comes from a text, and these tests look at the
parts of the file for that."""

import random
import re
import warnings
import zipfile

import fastexcel
import openpyxl
import polars as pl
import pytest
import xlsxwriter
from lxml import etree

from tafl.api import ActionError, xlsx
from tafl.api.testing import StubContext

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
OFFICE = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PATHS = ("new file", "whole file replaced", "sheet replaced", "sheet added", "xlsm", "formatted")

NEXT_CELLS = (  # XML that would close its cell and go on with other cells
    '<r><t>one</t></r></is></c><c r="C2"><f>Report!A1+1</f></c><c r="D2" t="inlineStr"><is><r><t>end</t></r>'
)
FORMULAS = ["=1+1", "{=1+1}", '{=HYPERLINK("http://127.0.0.1:9/a","text")}', "{=", "{=}"]
LINKS = [
    "http://127.0.0.1:9/a",
    "https://127.0.0.1:9/b",
    "ftp://127.0.0.1:9/c",
    "mailto:nobody@127.0.0.1",
    r"external:\\127.0.0.1\share\x.xlsx",
    r"external:C:\Windows\win.ini",
    "internal:Sheet1!A1",
    "file:///C:/Windows/win.ini",
]
RICH = [
    "<r>abc</r>",
    "<r>a&b</r>",
    "<r><t>x</t></r>",
    "<r></r>",
    "<r><t>A</t></r></si><si><r><t>B</t></r>",
    "<r><t>a</r>",
    '<r><rPr><color rgb="FFFFFFFF"/><sz val="1"/></rPr><t>tiny white</t></r>',
    "<r>line\nbreak</r>",
    "<r>  spaces  </r>",
    "<r>\x01</r>",
    "<r>_x0041_</r>",
    NEXT_CELLS,
    "<r>",
    "</r>",
    "plain <r>x</r>",
    "<R>x</R>",
]
ESCAPES = [
    "_x0041_",
    "_x0041_x0042_",
    "a_x0041_x0042_b",
    "poster_x1200_x1600_final",
    "_x0041__x0042_",
    "\x01_x0041_",
    "Serial _x0041\x01 end",
    "_x000D\x1f",
    "_x005F_x0041_",
]
PLAIN = ["plain", "Müller & <Co>", "Tom's", '"Gold"', "a < b", " leading", "trailing ", "line\nbreak", "line\r\nbreak", "\ttab", "€ÄÖ"]
TEXTS = [*FORMULAS, *LINKS, *RICH, *ESCAPES, *PLAIN]
NAMES = [
    "<r>x</r>",
    "<r>a&b</r>",
    "<r><t>x</t></r>",
    "<r><t>A</t></r></si><si><r><t>B</t></r>",
    NEXT_CELLS,
    "{=1+1}",
    "=1+1",
    "http://127.0.0.1:9/a",
    "mailto:nobody@127.0.0.1",
    "a\x01b",
    "_x0041_",
    "_x0041_x0042_",
    "Müller & <Co>",
    "[x]",
]


def _old_workbook(path, macros=None) -> None:
    book = xlsxwriter.Workbook(path)
    book.add_worksheet("Report").write_formula("A1", "=SUM(1,2)", None, 3)
    book.add_worksheet("Data").write_row("A1", ["old", "rows"])
    if macros is not None:
        book.add_vba_project(str(macros))
    book.close()


def _export(act, how, folder, frame, ctx=None):
    """Exports the frame by one of the paths; gives the file and the name of the sheet."""
    path = folder / ("book.xlsm" if how == "xlsm" else "book.xlsx")
    params = {"file": str(path), "sheet": "Data"}
    if how == "whole file replaced":
        _old_workbook(path)
    elif how == "sheet replaced":
        _old_workbook(path)
        params["existing"] = "sheet"
    elif how == "sheet added":
        _old_workbook(path)
        params |= {"existing": "sheet", "sheet": "Fresh"}
    elif how == "xlsm":
        macros = folder / "vbaProject.bin"
        macros.write_bytes(b"not a real macro project, it only has to stay")
        _old_workbook(path, macros)
        params["existing"] = "sheet"
    elif how == "formatted":
        formats = [{"column": name, "format": "@"} for name in frame.columns]
        params |= {"table_style": "Table Style Medium 2", "autofit": False, "bold_header": False, "column_formats": formats}
    act("excel.export", frame, params, ctx)
    return path, params["sheet"]


def _sheet(path, name) -> tuple[etree._Element, list[etree._Element]]:
    """The sheet's XML and its relationships. All XML parts of the file must be well formed."""
    with zipfile.ZipFile(path) as package:
        parts = {part: package.read(part) for part in package.namelist() if part.endswith((".xml", ".rels"))}
    xml = {part: etree.fromstring(content) for part, content in parts.items()}
    entry = next(e for e in xml["xl/workbook.xml"].iter(f"{MAIN}sheet") if e.get("name") == name)
    relation = next(r for r in xml["xl/_rels/workbook.xml.rels"] if r.get("Id") == entry.get(f"{OFFICE}id"))
    part = relation.get("Target").lstrip("/").removeprefix("xl/")
    relations = xml.get(f"xl/worksheets/_rels/{part.rsplit('/', 1)[1]}.rels")
    return xml[f"xl/{part}"], [] if relations is None else list(relations)


def _assert_only_strings(path, name) -> None:
    """No formula, no link: each cell that holds something is a string."""
    sheet, relations = _sheet(path, name)
    assert not list(sheet.iter(f"{MAIN}f"))
    assert not list(sheet.iter(f"{MAIN}hyperlink"))
    assert [r for r in relations if r.get("TargetMode") == "External"] == []
    kinds = {cell.get("t") for cell in sheet.iter(f"{MAIN}c") if len(cell)}
    assert kinds <= {"s", "inlineStr"}


def _read(path, name) -> pl.DataFrame:
    return fastexcel.read_excel(str(path)).load_sheet(name, whitespace_as_null=False, schema_sample_rows=None).to_polars()


def _texts(*columns) -> pl.DataFrame:
    return pl.DataFrame({f"c{i}": column for i, column in enumerate(columns)}, schema={f"c{i}": pl.String for i in range(len(columns))})


def _table_names(path) -> list[str]:
    with zipfile.ZipFile(path) as package:
        (part,) = [p for p in package.namelist() if re.fullmatch(r"xl/tables/table\d+\.xml", p)]
        return [column.get("name") for column in etree.fromstring(package.read(part)).iter(f"{MAIN}tableColumn")]


def _refused(act, how, folder, frame) -> str:
    """The export stops, and nothing has changed: the old file is as it was, and no file is left.
    Gives the message."""
    before = {}

    def export(action, data, params, ctx=None):
        before.update({file: file.read_bytes() for file in folder.iterdir()})
        act(action, data, params, ctx)

    with pytest.raises(ActionError) as refused:
        _export(export, how, folder, frame)
    assert {file: file.read_bytes() for file in folder.iterdir()} == before
    return str(refused.value)


@pytest.mark.parametrize("how", PATHS)
def test_each_text_stays_a_string_exactly(act, tmp_path, how):
    path, sheet = _export(act, how, tmp_path, _texts(TEXTS, TEXTS[::-1]))
    _assert_only_strings(path, sheet)
    back = _read(path, sheet)
    assert back["c0"].to_list() == TEXTS and back["c1"].to_list() == TEXTS[::-1]


@pytest.mark.parametrize("how", PATHS)
def test_each_column_name_stays_a_string_exactly(act, tmp_path, how):
    frame = pl.DataFrame({name: [f"value {i}"] for i, name in enumerate(NAMES)})
    path, sheet = _export(act, how, tmp_path, frame)
    _assert_only_strings(path, sheet)
    back = _read(path, sheet)
    assert back.columns == NAMES and back.row(0) == frame.row(0)


def test_a_column_name_like_a_pattern_is_only_a_name(act, tmp_path):
    frame = pl.DataFrame({"^x$": [1], "^a.*$": [2], "ab": [3], "*": [4]})
    path, sheet = _export(act, "new file", tmp_path, frame)
    assert _read(path, sheet).columns == frame.columns and _read(path, sheet).row(0) == (1, 2, 3, 4)


@pytest.mark.parametrize("how", ["new file", "sheet replaced"])
def test_a_table_without_rows_has_its_column_names_too(act, tmp_path, how):
    frame = pl.DataFrame(schema={"<r>a&b</r>": pl.String, "{=1+1}": pl.Int64})
    path, sheet = _export(act, how, tmp_path, frame)
    _assert_only_strings(path, sheet)
    assert [c.value for c in openpyxl.load_workbook(path)[sheet][1]] == frame.columns


@pytest.mark.parametrize("how", ["new file", "sheet replaced", "formatted"])
def test_the_excel_table_has_the_names_of_the_header_cells(act, tmp_path, how):
    """Excel repairs a workbook in which an Excel table and its header cells differ."""
    frame = pl.DataFrame({name: [1] for name in NAMES})
    path, _ = _export(act, how, tmp_path, frame)
    assert [re.sub("_x([0-9A-F]{4})_", lambda found: chr(int(found[1], 16)), name) for name in _table_names(path)] == NAMES


def test_a_form_like_an_escape_before_a_noncharacter_stays_what_it_is():
    assert xlsx.escaped("_x0041\ufffe") == "_x005F_x0041_xFFFE_"
    assert xlsx.escaped("_x0041\uffff") == "_x005F_x0041_xFFFF_"


def test_a_tab_in_a_column_name_stays_a_tab_in_the_table(act, tmp_path):
    """An XML reader makes a space of a tab in an attribute, and then the table and its header differ."""
    path, _ = _export(act, "new file", tmp_path, pl.DataFrame({"a\tb": [1]}))
    assert _table_names(path) == ["a_x0009_b"]


@pytest.mark.parametrize("dtype", [pl.Categorical, pl.Enum(["x" * 40_000])], ids=["category", "enum"])
def test_the_cut_of_a_long_category_is_told_too(act, tmp_path, dtype):
    ctx = StubContext()
    frame = pl.DataFrame({"c": ["x" * 40_000]}).cast(dtype)
    _export(act, "new file", tmp_path, frame, ctx)
    assert ctx.warnings == ["1 text was cut to 32,767 characters (an emoji counts as two), the most an Excel cell holds"]


def test_escapes_in_a_column_name_are_read_as_excel_reads_the_cell(act, tmp_path):
    path, _ = _export(act, "new file", tmp_path, pl.DataFrame({"_x0041_x0042_": [1], "a\x01b": [2]}))
    with zipfile.ZipFile(path) as package:
        table = package.read("xl/tables/table1.xml").decode()
    assert 'name="_x005F_x0041_x005F_x0042_"' in table and 'name="a_x0001_b"' in table


def test_a_format_for_a_column_reaches_a_column_with_such_a_name(act, tmp_path):
    name = "<r>a&b</r>"
    frame = pl.DataFrame({name: [1.5], "other": [2.5]})
    path = tmp_path / "book.xlsx"
    act("excel.export", frame, {"file": str(path), "sheet": "Data", "column_formats": [{"column": name, "format": "0.000"}]})
    sheet = openpyxl.load_workbook(path)["Data"]
    assert sheet["A1"].value == name and sheet["A2"].number_format == "0.000" and sheet["B2"].number_format == "#,##0.00"
    assert sheet["A1"].font.b


@pytest.mark.parametrize("how", PATHS)
def test_no_url_gets_lost(act, tmp_path, how):
    """A sheet holds 65,530 links and a link 2,079 characters, and xlsxwriter leaves an empty cell
    after that. As text, they are all there."""
    long = "http://127.0.0.1:9/" + "x" * 2_100
    urls = [f"http://127.0.0.1:9/{number}" for number in range(65_540)] + [long]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        path, sheet = _export(act, how, tmp_path, _texts(urls))
    _assert_only_strings(path, sheet)
    assert _read(path, sheet)["c0"].to_list() == urls


LONGEST = "<r>" + "&" * (32_767 - 7) + "</r>"


@pytest.mark.parametrize("how", PATHS)
def test_a_long_text_like_rich_text_is_cut_once_with_a_warning(act, tmp_path, how):
    """Its XML in the file is longer than the text, and the text stays whole up to the cut."""
    too_long = "<r>" + "&" * 40_000 + "</r>"
    cut_at_the_end_tag = LONGEST + "the rest"
    ctx = StubContext()
    path, sheet = _export(act, how, tmp_path, _texts([LONGEST, too_long, cut_at_the_end_tag, "x" * 40_000]), ctx)
    _assert_only_strings(path, sheet)
    assert _read(path, sheet)["c0"].to_list() == [LONGEST, too_long[:32_767], LONGEST, "x" * 32_767]
    assert ctx.warnings == ["3 texts were cut to 32,767 characters (an emoji counts as two), the most an Excel cell holds"]


def test_a_very_long_column_name_is_cut_in_the_cell_and_in_the_table(act, tmp_path):
    name = "<r>" + "&" * 40_000 + "</r>"
    path, sheet = _export(act, "new file", tmp_path, pl.DataFrame({name: [1], LONGEST: [2]}))
    assert _read(path, sheet).columns == [name[:32_767], LONGEST]
    assert _table_names(path) == [name[:32_767], LONGEST]


EMOJI = "\U0001f600" * 20_000  # 20,000 characters, and 40,000 units of UTF-16
FITS = "a" + "\U0001f600" * 16_383  # 32,767 units of UTF-16


@pytest.mark.parametrize("how", ["new file", "sheet replaced", "formatted"])
def test_a_text_is_cut_as_excel_counts_its_characters(act, tmp_path, how):
    """Excel counts the characters of a cell in units of UTF-16, where a character beyond U+FFFF,
    such as an emoji, is two. Tafl cuts a text or a column name at 32,767 of them, never between the
    two of one character, with a warning, and xlsxwriter cuts nothing more: the header cell and the
    table have the same name. Before, Tafl cut at 32,767 characters: up to 65,534 units."""
    ctx = StubContext()
    texts = [EMOJI, FITS, "a" * 32_766 + "\U0001f600b", "x"]
    path, sheet = _export(act, how, tmp_path, pl.DataFrame({EMOJI: texts}), ctx)
    cut = "\U0001f600" * 16_383  # 32,766 units: the next emoji doesn't fit
    back = _read(path, sheet)
    assert back.columns == [cut] and _table_names(path) == [cut]
    assert back[cut].to_list() == [cut, FITS, "a" * 32_766, "x"]
    shown = "\U0001f600" * 40
    assert ctx.warnings == [
        "2 texts were cut to 32,767 characters (an emoji counts as two), the most an Excel cell holds",
        f"1 column name was cut to 32,767 characters (an emoji counts as two), the most an Excel cell holds: “{shown}…”",
    ]


@pytest.mark.parametrize(
    ("text", "cut"),
    [
        ("x" * 32_767, "x" * 32_767),
        ("x" * 32_768, "x" * 32_767),
        (FITS, FITS),
        ("\U0001f600" * 16_384, "\U0001f600" * 16_383),
        ("x" * 32_766 + "\U0001f600", "x" * 32_766),  # never half of a character
        ("x" * 32_765 + "\U0001f600x", "x" * 32_765 + "\U0001f600"),
        ("x" * 32_767 + "\U0001f600", "x" * 32_767),  # beyond the cut only
        ("\U0001f600" * 8_000 + "x" * 40_000, "\U0001f600" * 8_000 + "x" * 16_767),
        ("\U0001f600" * 16_383 + "€" * 5, "\U0001f600" * 16_383 + "€"),  # € is one unit, as in Excel
        ("\ud83d\ude00" * 16_384, ("\ud83d\ude00" * 16_384)[:32_767]),  # lone halves (a plugin's text): one unit each
        ("\ud800" + "\U0001f600" * 16_384, "\ud800" + "\U0001f600" * 16_383),  # a lone half and emoji
    ],
    ids=["fits", "one more", "emoji fit", "one emoji more", "emoji at the cut", "emoji before it", "emoji after it", "both", "euro", "halves", "half and emoji"],
)
def test_cut_text_keeps_32767_units_of_utf16(text, cut):
    """The longest start of the text that fits."""
    assert xlsx.cut_text(text) == cut and xlsx.text_units(cut) <= xlsx.MAX_TEXT
    assert cut == text or xlsx.text_units(text[: len(cut) + 1]) > xlsx.MAX_TEXT


EDGE = "\U0001f600" * 16_384  # 16,384 characters, 32,768 units of UTF-16


def test_write_frame_cuts_a_text_of_16384_emoji(tmp_path):
    """A text of up to 16,383 characters always fits (32,766 units at most) and is written as it
    is; one of 16,384 characters can be more than 32,767 units: it is cut."""
    path = tmp_path / "book.xlsx"
    with xlsxwriter.Workbook(str(path)) as book:
        xlsx.write_frame(pl.DataFrame({"T": [EDGE]}), book, "S")
    assert openpyxl.load_workbook(path)["S"]["A2"].value == "\U0001f600" * 16_383


def test_the_export_cuts_a_text_of_16384_emoji_with_a_warning(act, tmp_path):
    path = tmp_path / "out.xlsx"
    ctx = StubContext(mode="run")
    act("excel.export", pl.DataFrame({"T": [EDGE, "x"]}), {"file": str(path)}, ctx)
    assert openpyxl.load_workbook(path).active["A2"].value == "\U0001f600" * 16_383
    assert ctx.warnings == ["1 text was cut to 32,767 characters (an emoji counts as two), the most an Excel cell holds"]


def test_long_texts_counts_the_texts_that_a_cell_doesnt_hold_whole():
    """Also in a column named like a pattern, and in categories."""
    long = ["x" * 32_768, "\U0001f600" * 16_384, "a" * 32_766 + "\U0001f600"]
    texts = pl.Series("^a.*$", [*long, "x" * 32_767, FITS, None, "short", "\U0001f600" * 16_383])
    assert xlsx.long_texts(texts) == 3
    assert xlsx.long_texts(texts.cast(pl.Categorical)) == 3
    assert xlsx.long_texts(pl.Series("t", [], dtype=pl.String)) == 0


def test_names_that_are_the_same_after_the_cut_of_an_emoji_stop_the_export(act, tmp_path):
    """Cut as Excel counts their characters (see test_a_text_is_cut_as_excel_counts_its_characters),
    the two names are the same. Before, they were written whole, and different."""
    start = "\U0001f600" * 16_383  # 32,766 units: one more emoji doesn't fit
    message = _refused(act, "new file", tmp_path, pl.DataFrame({start + "\U0001f600x": [1], start + "\U0001f601y": [2]}))
    assert "32,767 characters (an emoji counts as two)" in message and "rename one of them" in message
    assert len(message) < 400


SAME_FOR_EXCEL = [
    ("Name", "NAME"),
    ("Größe", "GRÖßE"),
    ("<r>x</r>", "<R>X</R>"),
    ("<r>x</r>", "<r>X</r>"),
    ("{=A1}", "{=a1}"),
]


@pytest.mark.parametrize("how", PATHS)
def test_names_that_differ_only_in_case_stop_the_export(act, tmp_path, how):
    """An Excel table holds no such names. xlsxwriter would leave the sheet without data, with no
    more than a Python warning."""
    message = _refused(act, how, tmp_path, pl.DataFrame({"Name": ["Anna", "Ben"], "NAME": ["x", "y"], "n": [1, 2]}))
    assert "“Name” and “NAME”" in message and "rename one of them" in message


@pytest.mark.parametrize(("one", "other"), SAME_FOR_EXCEL)
def test_all_such_pairs_of_names_are_found(act, tmp_path, one, other):
    frame = pl.DataFrame({"first": [0], one: [1], "middle": [2], other: [3]})
    assert f"“{one}” and “{other}”" in _refused(act, "sheet replaced", tmp_path, frame)


@pytest.mark.parametrize("how", ["new file", "sheet replaced"])
def test_a_table_without_rows_with_such_names_stops_too(act, tmp_path, how):
    assert "“Name” and “NAME”" in _refused(act, how, tmp_path, pl.DataFrame(schema={"Name": pl.String, "NAME": pl.Int64}))


def test_a_table_that_is_left_out_as_empty_is_not_refused(act, tmp_path):
    path = tmp_path / "book.xlsx"
    ctx = StubContext()
    act("excel.export", pl.DataFrame(schema={"Name": pl.String, "NAME": pl.String}), {"file": str(path), "skip_empty": True}, ctx)
    assert not path.exists() and "Not exported: the table is empty" in [text for _, text in ctx.messages]


def test_a_refused_export_makes_no_folder(act, tmp_path):
    folder = tmp_path / "new folder"
    with pytest.raises(ActionError, match="rename one of them"):
        act("excel.export", pl.DataFrame({"a": [1], "A": [2]}), {"file": str(folder / "book.xlsx")})
    assert not folder.exists()


def test_write_frame_refuses_such_names_itself(tmp_path):
    book = xlsxwriter.Workbook(tmp_path / "book.xlsx")
    with pytest.raises(ActionError, match="“a” and “A”"):
        xlsx.write_frame(pl.DataFrame({"a": [1], "A": [2]}), book, "Data")
    assert book.worksheets() == []
    book.close()


def test_names_that_are_the_same_after_the_cut_stop_the_export(act, tmp_path):
    start = "n" * 32_767
    message = _refused(act, "sheet replaced", tmp_path, pl.DataFrame({start + "a": [1], start.upper() + "b": [2]}))
    assert "32,767 characters" in message and "rename one of them" in message and len(message) < 400


def test_names_that_differ_at_the_last_character_kept_are_written(act, tmp_path):
    start = "n" * 32_766
    frame = pl.DataFrame({start + "a" + "the rest": [1], start + "b": [2]})
    path, sheet = _export(act, "new file", tmp_path, frame)
    assert _table_names(path) == [start + "a", start + "b"] and _read(path, sheet).row(0) == (1, 2)


def test_the_message_has_the_names_short_and_on_one_line(act, tmp_path):
    name = "line\nbreak\x01" + "x" * 1_000
    message = _refused(act, "new file", tmp_path, pl.DataFrame({name: [1], name.upper(): [2]}))
    assert "“line break xxx" in message and "“LINE BREAK XXX" in message
    assert message.isprintable() and "…”" in message and len(message) < 400


@pytest.mark.parametrize("how", PATHS)
def test_names_that_differ_in_more_than_case_are_written(act, tmp_path, how):
    frame = pl.DataFrame({"Name": ["Anna"], "Name ": ["x"], "Name2": [1], "Maß": [2], "MASS": [3], "Müller": [4], "Mueller": [5], "Name (2)": [6]})
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        path, sheet = _export(act, how, tmp_path, frame)
    back = _read(path, sheet)
    assert back.columns == frame.columns and back.row(0) == frame.row(0)
    assert _table_names(path) == frame.columns


@pytest.mark.parametrize("how", PATHS)
def test_a_column_without_a_name_has_the_same_name_in_cell_and_table(act, tmp_path, how):
    """A Parquet file or a database can give such a column. Excel repairs a workbook with an
    Excel table that has an empty name, or another name than its header cell."""
    frame = pl.DataFrame({"a": [1], "": [2], "c": [3]})
    path, sheet = _export(act, how, tmp_path, frame)
    assert _table_names(path) == ["a", "Column2", "c"]
    back = _read(path, sheet)
    assert back.columns == ["a", "Column2", "c"] and back.row(0) == (1, 2, 3)


@pytest.mark.parametrize("names", [("", "Column1"), ("a", "", "COLUMN2")])
@pytest.mark.parametrize("how", ["new file", "sheet replaced"])
def test_a_column_without_a_name_can_meet_the_name_it_gets(act, tmp_path, how, names):
    message = _refused(act, how, tmp_path, pl.DataFrame({name: [1] for name in names}))
    assert f"“” and “{names[-1]}”" in message and "rename one of them" in message


@pytest.mark.parametrize("how", ["new file", "sheet replaced"])
def test_a_name_like_rich_text_and_its_xml_are_two_names(act, tmp_path, how):
    """Each name goes to xlsxwriter as it is: these two differ, also for Excel."""
    frame = pl.DataFrame({"<r>x</r>": ["Anna"], "<R><t>&lt;r&gt;x&lt;/r&gt;</t></R>": ["Ben"]})
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        path, sheet = _export(act, how, tmp_path, frame)
    back = _read(path, sheet)
    assert back.columns == frame.columns and back.row(0) == ("Anna", "Ben") and _table_names(path) == frame.columns


def test_no_success_without_a_table(tmp_path):
    """When xlsxwriter can't make the table, it writes no cells, with only a Python warning: for
    example for a table name that Excel doesn't allow, which a plugin can give."""
    book = xlsxwriter.Workbook(tmp_path / "book.xlsx")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(ActionError, match="The Excel table can't be made"):
            xlsx.write_frame(pl.DataFrame({"a": [1]}), book, "Data", table_name="A1")
    book.close()


@pytest.mark.parametrize("how", PATHS)
def test_an_empty_text_is_an_empty_cell(act, tmp_path, how):
    path, sheet = _export(act, how, tmp_path, _texts(["", "x", None, "y"]))
    assert _read(path, sheet)["c0"].to_list() == [None, "x", None, "y"]


@pytest.mark.parametrize("how", ["new file", "sheet replaced"])
def test_columns_that_become_text_stay_text(act, tmp_path, how):
    """Categories, and lists and structures, which the export writes as text."""
    frame = pl.DataFrame(
        {
            "category": pl.Series(["{=1+1}", "http://127.0.0.1:9/a"], dtype=pl.Categorical),
            "list": [["=1"], ["http://127.0.0.1:9/a"]],
            "structure": [{"a": "{=1+1}"}, {"a": "x"}],
        }
    )
    path, sheet = _export(act, how, tmp_path, frame)
    _assert_only_strings(path, sheet)
    back = _read(path, sheet)
    assert back["category"].to_list() == ["{=1+1}", "http://127.0.0.1:9/a"]
    assert back["list"].to_list() == ["['=1']", "['http://127.0.0.1:9/a']"]
    assert back["structure"].to_list() == ["{'a': '{=1+1}'}", "{'a': 'x'}"]


@pytest.mark.parametrize("how", ["new file", "sheet replaced"])
def test_numbers_and_dates_beside_the_texts_stay_what_they_are(act, tmp_path, how):
    frame = pl.DataFrame({"text": ["{=1+1}"], "number": [1.5], "whole": [3], "yes": [True]})
    path, sheet = _export(act, how, tmp_path, frame)
    assert _read(path, sheet).row(0) == ("{=1+1}", 1.5, 3, True)


def test_the_other_sheets_stay_as_they_were(act, tmp_path):
    path, _ = _export(act, "sheet replaced", tmp_path, _texts(TEXTS))
    book = openpyxl.load_workbook(path)
    assert book["Report"]["A1"].value == "=SUM(1,2)" and book.sheetnames == ["Report", "Data"]


_PIECES = ["<r>", "</r>", "<t>", "</t>", "</si>", "<si>", "</is>", "&", "&amp;", "_x0041_", "_x", "0041", "_", "x", "\x01", "\x1f", "\n", "\r"]
_PIECES += [" ", "=", "{=", "{", "}", "http://", "mailto:", "é", '"', "'", "a", "1"]


@pytest.mark.parametrize("how", ["new file", "sheet replaced"])
def test_random_pieces_read_back_exactly(act, tmp_path, how):
    chance = random.Random(61)
    texts = list(dict.fromkeys("".join(chance.choices(_PIECES, k=chance.randint(1, 8))) for _ in range(3_000)))
    texts += [f"<r>{text}</r>" for text in texts[:500]]
    path, sheet = _export(act, how, tmp_path, _texts(texts))
    _assert_only_strings(path, sheet)
    assert _read(path, sheet)["c0"].to_list() == texts
