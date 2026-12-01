import datetime as dt
import random
import time
from decimal import Decimal

import polars as pl
import pytest
from PySide6.QtCore import QLocale, Qt

from tafl.api.dtypes import text_expr
from tafl.ui import frame_model
from tafl.ui.frame_model import DisplayFormat, FrameModel, _start_of_text
from tafl.ui.labels import LONG_TIP_LINES, tooltip_text

start = _start_of_text

DF = pl.DataFrame(
    {
        "t": ["a", None],
        "i": [1, 2],
        "f": [1234.5, None],
        "d": [dt.date(2025, 12, 31), None],
        "ts": [dt.datetime(2025, 1, 2, 3, 4, 5), None],
        "b": [True, False],
    }
)


def model_for(locale: QLocale) -> FrameModel:
    model = FrameModel()
    model.display = DisplayFormat(locale)
    model.set_frame(DF)
    return model


def test_values_follow_the_regional_settings(qapp):
    german = model_for(QLocale(QLocale.Language.German, QLocale.Country.Germany))
    assert [german.data(german.index(0, c)) for c in range(6)] == ["a", "1", "1234,5", "31.12.2025", "02.01.2025 03:04:05", "true"]
    english = model_for(QLocale(QLocale.Language.English, QLocale.Country.UnitedKingdom))
    assert english.data(english.index(0, 2)) == "1234.5"
    assert english.data(english.index(0, 3)) == "31/12/2025"


def test_exact_decimals_show_every_digit_with_the_regional_separator(qapp):
    values = pl.Series("n", [Decimal("12345678901234.5678"), Decimal("1.1000"), Decimal("-0.0001")], pl.Decimal(18, 4))
    for language, country, separator in (("German", "Germany", ","), ("English", "UnitedKingdom", ".")):
        model = FrameModel()
        model.display = DisplayFormat(QLocale(getattr(QLocale.Language, language), getattr(QLocale.Country, country)))
        model.set_frame(values.to_frame())
        shown = [model.data(model.index(row, 0)) for row in range(3)]
        assert shown == [t.replace(".", separator) for t in ("12345678901234.5678", "1.1000", "-0.0001")]
        assert model.data(model.index(0, 0), Qt.ItemDataRole.TextAlignmentRole) & Qt.AlignmentFlag.AlignRight


TINY = [  # a value, its text in the grid
    (1e-12, "1E-12"),
    (-1e-12, "-1E-12"),
    (4e-11, "4E-11"),
    (1.23456789012e-5, "1.23456789012E-05"),
    (1.5e-10, "1.5E-10"),
    (5e-324, "5E-324"),
    (3.0000000000000004e-13, "3E-13"),  # at most 15 digits, as Excel: the rest only comes from binary
    (-3.0000000000000004e-13, "-3E-13"),
    (1.2345678901234567e-12, "1.23456789012346E-12"),
]
ORDINARY = [  # shown as before: all their digits fit, or they are not tiny
    (0.00005, "0.00005"),
    (-0.0000015, "-0.0000015"),
    (1e-10, "0.0000000001"),
    (2.9999999999999997e-05, "0.00003"),  # 0.00003 computed in binary: no digit is lost
    (0.1 + 0.2, "0.3"),
    (1 / 3, "0.3333333333"),
    (0.000123456789012, "0.0001234568"),
    (1234.5, "1234.5"),
    (-0.0, "0"),
    (0.0, "0"),
    (1e16, "10000000000000000"),
]


def test_a_tiny_number_shows_and_copies_all_its_digits(qapp):
    """Up to 0.6.4 the grid, Ctrl+C and the list of a filter card showed 1e-12 as 0, and
    1.23456789012e-5 as 0.0000123457. Now as Excel's General format: with an exponent."""
    values = pl.Series("n", [value for value, _ in TINY + ORDINARY], pl.Float64)
    for language, country, separator in (("German", "Germany", ","), ("English", "UnitedKingdom", ".")):
        model = FrameModel()
        model.display = DisplayFormat(QLocale(getattr(QLocale.Language, language), getattr(QLocale.Country, country)))
        model.set_frame(values.to_frame())
        expected = [text.replace(".", separator) for _, text in TINY + ORDINARY]
        assert [model.data(model.index(row, 0)) for row in range(values.len())] == expected
        assert model.copier()(values) == expected


def test_a_tiny_32_bit_number_shows_its_own_digits(qapp):
    """A Float32 value comes as a 64-bit number with more digits (1e-12 is 9.999999960041972e-13)."""
    values = pl.Series("n", [1e-12, -1.2345678e-5, -1.2345e-5, 5e-05, 0.1, 2.5], pl.Float32)
    model = FrameModel()
    model.display = DisplayFormat(QLocale(QLocale.Language.English, QLocale.Country.UnitedKingdom))
    model.set_frame(values.to_frame())
    shown = [model.data(model.index(row, 0)) for row in range(values.len())]
    assert shown == ["1E-12", "-1.2345678E-05", "-0.000012345", "0.00005", "0.1000000015", "2.5"]  # 0.1 as before


def test_empty_cells_headers_and_alignment(qapp):
    model = model_for(QLocale(QLocale.Language.English, QLocale.Country.UnitedKingdom))
    assert model.rowCount() == 2 and model.columnCount() == 6
    assert model.data(model.index(1, 0)) == ""
    assert model.headerData(1, Qt.Orientation.Horizontal) == "i\ninteger"
    assert model.headerData(1, Qt.Orientation.Vertical) == "2"
    assert model.data(model.index(0, 1), Qt.ItemDataRole.TextAlignmentRole) & Qt.AlignmentFlag.AlignRight


def test_a_big_binary_cell_shows_its_first_bytes(qapp):
    """The grid lays out the text at each paint: a cell shows the hex digits of the first bytes."""
    frame = pl.DataFrame({"B": [b"\xff" * 3, b"\xff" * 1_000_000]}, schema={"B": pl.Binary})
    model = FrameModel()
    model.set_frame(frame)
    assert model.data(model.index(0, 0)) == "0xFFFFFF"
    text = model.data(model.index(1, 0))
    assert text == "0x" + "FF" * 249 + "…" and len(text) == 501
    tip = model.data(model.index(1, 0), Qt.ItemDataRole.ToolTipRole)
    assert 0 < len(tip) < 3_000 and "…" in tip


def test_binary_values_show_and_copy_as_change_type_writes_them(qapp):
    """0x00FF, as Change type writes them as text; the grid, Ctrl+C and the filter cards showed
    Python's text: b'\\x00\\xff'. Ctrl+C copies all the bytes."""
    values = pl.Series("B", [b"\x00\xff", b"", b"abc", None, b"\x01" * 300], dtype=pl.Binary)
    model = FrameModel()
    model.set_frame(values.to_frame())
    assert [model.data(model.index(row, 0)) for row in range(4)] == ["0x00FF", "0x", "0x616263", ""]
    assert model.data(model.index(4, 0)) == "0x" + "01" * 249 + "…"
    copied = model.copier()(values)
    assert copied == ["0x00FF", "0x", "0x616263", "", "0x" + "01" * 300]
    changed = pl.select(text_expr(pl.lit(values), pl.Binary)).to_series().to_list()  # as Change type writes them
    assert copied[:3] == changed[:3] and copied[4] == changed[4]
    assert DisplayFormat().formatter(pl.Binary)(b"\x00\xff") == "0x00FF"  # the filter cards


SPANS = [  # nanoseconds, the text (as Change type to Text writes it)
    (0, "0ns"),
    (1, "1ns"),
    (2, "2ns"),
    (1_500, "1500ns"),
    (1_000, "1µs"),
    (-20_000_000, "-20ms"),
    (-3_600 * 10**9, "-1h"),
    ((2 * 86_400 + 3 * 3_600 + 4 * 60) * 10**9, "2d 3h 4m"),
    (86_400 * 10**9 + 1, "1d 1ns"),
    (59 * 10**9 + 999_999_999, "59s 999999999ns"),
]


def test_time_spans_show_and_copy_as_change_type_writes_them(qapp):
    """With their nanoseconds: the grid showed Python's text, -20 ms as -1 day, 23:59:59.980000, and
    1 ns and 2 ns both as 0:00:00."""
    spans = pl.Series("S", [ns for ns, _ in SPANS] + [None], dtype=pl.Int64).cast(pl.Duration("ns"))
    model = FrameModel()
    model.set_frame(pl.DataFrame([spans, pl.Series("n", range(spans.len()))]))
    expected = [text for _, text in SPANS]
    assert [model.data(model.index(row, 0)) for row in range(spans.len())] == [*expected, ""]
    assert model.text(5, 0) == "-20ms" and model.value(len(SPANS), 0) is None  # e.g. for the menu of the cell
    assert model.copier()(spans) == [*expected, ""]
    assert pl.select(text_expr(pl.lit(spans), spans.dtype)).to_series().to_list() == [*expected, None]
    for unit, ms in (("us", -20_000), ("ms", -20)):  # the other units
        model.set_frame(pl.Series("S", [ms, None], dtype=pl.Int64).cast(pl.Duration(unit)).to_frame())
        assert model.data(model.index(0, 0)) == "-20ms"
    assert DisplayFormat().formatter(pl.Duration("us"))(dt.timedelta(milliseconds=-20)) == "-20ms"  # a value of Python


def test_time_spans_of_a_million_rows_show_at_once(qapp):
    """Only the block of rows on screen is written as text."""
    spans = pl.Series("S", range(1_000_000), dtype=pl.Int64).cast(pl.Duration("ns"))
    model = FrameModel()
    model.set_frame(spans.to_frame())
    started = time.perf_counter()
    assert model.data(model.index(999_999, 0)) == "999999ns"
    assert time.perf_counter() - started < 0.5


def test_a_big_list_or_record_shows_its_first_characters(qapp):
    """They can hold cells of any size, and Qt lays out the text at each paint."""
    big = b"\xff" * 1_000
    frame = pl.DataFrame(
        {"L": [[big], [b"a"]], "S": [{"x": big}, {"x": b"a"}]},
        schema={"L": pl.List(pl.Binary), "S": pl.Struct({"x": pl.Binary})},
    )
    model = FrameModel()
    model.set_frame(frame)
    for column in (0, 1):
        text = model.data(model.index(0, column))
        assert len(text) == 501 and text.endswith("…")
    assert model.data(model.index(1, 0)) == "[b'a']"


def test_the_time_for_the_start_of_a_list_or_a_record_does_not_grow_with_its_size(qapp):
    """The text of all of a list with a million values took seconds, at each paint, and so did a
    record with many fields."""
    shown = []

    class Value:
        def __repr__(self):
            shown.append(1)
            return "v"

    assert _start_of_text([Value()] * 1_000_000) == "[" + ", ".join(["v"] * 167) + "…"
    assert len(shown) < 1_000
    shown.clear()
    assert _start_of_text({"x": [[Value()] * 1_000] * 1_000}).startswith("{'x': [[v, v")
    assert len(shown) < 1_000
    shown.clear()
    values = "[" + ", ".join(["v"] * 1_000) + "]"
    text = "{" + ", ".join(f"'f{i}': {values}" for i in range(1_000)) + "}"
    assert _start_of_text({f"f{i}": [Value()] * 1_000 for i in range(1_000)}) == text[:500] + "…"
    assert len(shown) < 1_000


def test_the_start_of_a_list_or_a_record_is_the_start_of_all_of_its_text(qapp):
    """Texts and bytes in it are cut too: their quotes must stay as the whole value has them."""
    rng = random.Random(7)
    pieces = ["a", "'", '"', "\\", "\n", "\t", "é", "€", "\x00"]

    def value(depth, small):
        kind = rng.choice(["str", "bytes", "number", "none", "list", "dict"] if depth < 3 else ["str", "bytes", "number"])
        if kind in ("str", "bytes"):
            size = rng.choice([0, 1, 3, 40] if small else [0, 1, 40, 499, 500, 501, 520, 1_200])
            text = "".join(rng.choice(pieces) for _ in range(size))
            return text if kind == "str" else text.encode()
        if kind == "number":
            return rng.choice([1, -2.5, float("nan"), 10**30, Decimal("1.50"), dt.date(2025, 1, 2)])
        if kind == "list":
            count = rng.choice([0, 1, 2, 5] if small else [0, 1, 2, 30, 300])
            return [value(depth + 1, small or count > 2) for _ in range(count)]
        count = rng.choice([1, 3] if small else [1, 3, 60])
        return None if kind == "none" else {f"f{i}": value(depth + 1, small or count > 3) for i in range(count)}

    def whole():
        count = rng.choice([1, 5, 200])
        return rng.choice([[value(1, count > 5) for _ in range(count)], {"a": value(1, False), "b": value(1, False)}])

    # The quotes only after the cut: random texts have both early
    quoted = [["a" * 600 + "'"], ["a" * 600 + '"'], ["a" * 600 + "'\""], [b"a" * 600 + b"'"], {"x": "a" * 4_500 + "'"}]
    # Records that end at the cut after their first field, and records of many small fields
    records = [{"a": "x" * 491, "b": 1}, {"a": "x" * 3_991, "b": 1}, {f"f{i}": i for i in range(1_000)}]
    for cell in [*quoted, *records, *(whole() for _ in range(400))]:
        text = str(cell)
        for most in (500, 4_000):
            assert _start_of_text(cell, most) == (text if len(text) <= most else text[:most] + "…")


def test_the_tooltip_of_a_list_takes_only_the_part_that_it_shows(qapp, monkeypatch):
    frame = pl.DataFrame({"L": [list(range(100_000))]})
    model = FrameModel()
    model.set_frame(frame)
    parts = []
    monkeypatch.setattr(frame_model, "_start_of_text", lambda value, most=500: parts.append(most) or start(value, most))
    tip = model.data(model.index(0, 0), Qt.ItemDataRole.ToolTipRole)
    assert tip == tooltip_text(str(frame["L"][0].to_list()), LONG_TIP_LINES) and 100 * LONG_TIP_LINES in parts


class NoText:
    """A value of a plugin's own type whose text fails."""

    def __str__(self):
        raise ValueError("no text")

    __repr__ = __str__


def test_a_value_without_a_text_shows_and_copies_a_short_text(qapp):
    """Only plugins make Object columns, with values of any type."""
    model = FrameModel()
    model.set_frame(pl.DataFrame([pl.Series("O", [NoText(), 5], dtype=pl.Object)]))
    assert [model.data(model.index(row, 0)) for row in (0, 1)] == ["(no text)", "5"]
    assert model.data(model.index(0, 0), Qt.ItemDataRole.ToolTipRole) is None
    assert model.text(0, 0) == "(no text)"  # e.g. for the menu of the cell
    assert model.copier()(model.frame["O"]) == ["(no text)", "5"]


def test_copied_categories_with_a_tab_or_a_line_break_are_in_quotes(qapp):
    """As texts are: else Excel splits the cell."""
    texts = ["a\tb", 'c "d"\ne', "f"]
    frame = pl.DataFrame([pl.Series("C", texts, dtype=pl.Categorical), pl.Series("E", texts, dtype=pl.Enum(texts))])
    model = FrameModel()
    model.set_frame(frame)
    for name in ("C", "E"):
        assert model.copier()(frame[name]) == ['"a\tb"', '"c ""d""\ne"', "f"]


class OwnText:
    """A value of a plugin's own type with a text."""

    def __init__(self, text):
        self.text = text

    def __str__(self):
        return self.text


def test_copied_values_of_a_plugins_own_type_with_a_tab_or_a_line_break_are_in_quotes(qapp):
    """As texts are: else Excel splits the cell."""
    values = [OwnText("a\tb"), OwnText('c "d"\ne'), OwnText("f"), NoText(), None]
    model = FrameModel()
    model.set_frame(pl.DataFrame([pl.Series("O", values, dtype=pl.Object)]))
    assert model.copier()(model.frame["O"]) == ['"a\tb"', '"c ""d""\ne"', "f", "(no text)", ""]


def test_large_frames_are_read_in_blocks(qapp):
    model = FrameModel()
    model.set_frame(pl.DataFrame({"n": range(100_000)}))
    assert model.rowCount() == 100_000
    assert model.data(model.index(99_999, 0)) == "99999"
    assert model.data(model.index(12_345, 0)) == "12345"


@pytest.mark.parametrize("names", [("At", "Day"), ("^a.*$", "*")])  # also names that Polars reads as patterns
def test_a_value_that_python_cant_hold_doesnt_fail_its_block(qapp, names):
    """A date-time whose local time is in the year 10000 (9999-12-31 23:00 in UTC is
    08:00 in Tokyo) failed the block of 256 rows with an OverflowError: the grid showed none of
    them. Tafl takes in no such value, but a plugin can make one: each cell of the block shows now,
    that one as its text in UTC; a date of the year 0 too."""
    model = model_for(QLocale(QLocale.Language.English, QLocale.Country.UnitedKingdom))
    zoned = pl.Series(names[0], [253_402_297_200_000_000, 0, None], dtype=pl.Int64).cast(pl.Datetime("us", "Asia/Tokyo"))
    year0 = pl.Series(names[1], [-719_163, 0, None], dtype=pl.Int32).cast(pl.Date)
    model.set_frame(pl.DataFrame([pl.Series("n", [1, 2, 3]), zoned, year0]))
    assert [model.text(row, 0) for row in range(3)] == ["1", "2", "3"]
    assert model.text(0, 1) == "9999-12-31 23:00:00 in UTC (beyond the years 1 to 9999 in Asia/Tokyo)"
    assert model.text(1, 1) == "01/01/1970 09:00:00" and model.text(2, 1) == ""
    assert model.text(0, 2) == "0000-12-31" and model.text(1, 2) == "01/01/1970"
    tip = model.data(model.index(0, 1), Qt.ItemDataRole.ToolTipRole)
    assert tip == tooltip_text("9999-12-31 23:00:00 in UTC (beyond the years 1 to 9999 in Asia/Tokyo)", LONG_TIP_LINES)
    copy = model.copier()
    assert copy(model.frame[names[1]]) == ["0000-12-31", "01/01/1970", ""]
