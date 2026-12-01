"""Copying cells from the data grid (Ctrl+C): fast with big data, never freezing the window."""

import time

import polars as pl
from PySide6.QtCore import QItemSelection, QItemSelectionModel
from PySide6.QtWidgets import QApplication

from tafl.ui import data_panel, frame_model
from tafl.ui.data_panel import DataPanel
from tafl.ui.frame_model import FrameModel


def grid(session, df: pl.DataFrame) -> DataPanel:
    panel = DataPanel(session)
    panel.resize(1000, 700)
    panel.model.set_frame(df)
    panel.stack.setCurrentWidget(panel.view)
    panel.show()
    QApplication.processEvents()
    return panel


def select(panel: DataPanel, *ranges: tuple[int, int, int, int]) -> None:
    """Select cells: (top, bottom, left, right) each, inclusive."""
    selection = QItemSelection()
    for top, bottom, left, right in ranges:
        selection.select(panel.model.index(top, left), panel.model.index(bottom, right))
    panel.view.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)


def test_copy_cells_as_excel_pastes_them(session, qtbot):
    df = pl.DataFrame({"Name": ["Anna", "Ben\tBerlin", 'Say "hi"\nthere', None], "Net": [1.5, 2.0, None, 4.25], "No": [1, 2, 3, 4]})
    panel = grid(session, df)
    qtbot.addWidget(panel)
    select(panel, (0, 1, 0, 1))
    panel.copy_selection()
    decimal = panel.model.display.decimal
    assert QApplication.clipboard().text() == f'Anna\t1{decimal}5\r\n"Ben\tBerlin"\t2'
    select(panel, (1, 2, 0, 0), (3, 3, 2, 2))  # Ctrl+click: the cells between stay empty
    panel.copy_selection()
    assert QApplication.clipboard().text() == '"Ben\tBerlin"\t\r\n"Say ""hi""\nthere"\t\r\n\t4'


def test_a_cell_that_the_grid_cuts_is_copied_whole(session, qtbot):
    value = bytes(range(256)) * 10
    df = pl.DataFrame({"B": [value], "L": [[value]]}, schema={"B": pl.Binary, "L": pl.List(pl.Binary)})
    panel = grid(session, df)
    qtbot.addWidget(panel)
    select(panel, (0, 0, 0, 1))
    panel.copy_selection()
    assert QApplication.clipboard().text() == f"0x{value.hex().upper()}\t{[value]}"  # bytes as Change type writes them


def test_select_all_and_copy_a_big_grid(session, qtbot):
    """300,000 × 4 cells: Ctrl+A took 3.5 s and Ctrl+C 5 s, and copied nothing."""
    rows = 300_000
    df = pl.DataFrame({"A": range(rows), "B": [f"Customer {i % 977}" for i in range(rows)], "C": [i * 0.5 for i in range(rows)]})
    df = df.with_columns(D=pl.lit("x"))
    panel = grid(session, df)
    qtbot.addWidget(panel)
    messages = []
    panel.status_message.connect(messages.append)
    started = time.perf_counter()
    panel.view.selectAll()
    QApplication.processEvents()  # drawing the selection
    panel.copy_selection()  # in the background
    assert time.perf_counter() - started < 1.5
    assert panel.copying and messages == ["Copying 1,200,000 cells…"]
    qtbot.waitUntil(lambda: not panel.copying, timeout=20_000)
    text = QApplication.clipboard().text()
    lines = text.split("\r\n")
    assert len(lines) == rows and lines[1] == f"1\tCustomer 1\t0{panel.model.display.decimal}5\tx"
    assert messages[-1] == "Copied 1,200,000 cells"


def test_too_many_cells_are_refused_with_a_message(session, qtbot, monkeypatch):
    monkeypatch.setattr(data_panel, "MAX_COPY_CELLS", 10)
    panel = grid(session, pl.DataFrame({"A": range(20)}))
    qtbot.addWidget(panel)
    messages = []
    panel.status_message.connect(messages.append)
    QApplication.clipboard().setText("before")
    panel.view.selectAll()
    panel.copy_selection()
    assert QApplication.clipboard().text() == "before"
    assert messages == ["20 cells are too many to copy (at most 10): select fewer, or export the table"]


def test_the_window_shows_the_message(window, session):
    window.data_panel.status_message.emit("Copied 3 cells")
    assert window.statusBar().currentMessage() == "Copied 3 cells"


def test_a_row_of_thousands_of_time_span_columns_is_copied_in_one_go(qapp, monkeypatch):
    """Polars writes all time spans of the selection at once: a call for each column took a third
    of a second for a row of 4,000 such columns, in the window's thread. The text is the same as
    column by column, also for a selection of several ranges."""
    spans = {f"S{i}": pl.Series([i * 1_000, None, -20_000_000], dtype=pl.Int64).cast(pl.Duration("ns")) for i in range(4_000)}
    frame = pl.DataFrame({**spans, "B": [b"\x00\xff", None, b""], "T": ["a\tb", "c", None], "N": [1.5, None, 2.0]})
    model = FrameModel()
    model.set_frame(frame)
    texts = model.copier()
    columns = [texts(frame.to_series(column)) for column in range(frame.width)]  # each column on its own
    calls = []
    written = frame_model.span_texts
    monkeypatch.setattr(frame_model, "span_texts", lambda values: calls.append(values.name) or written(values))
    started = time.perf_counter()
    copied = data_panel.selection_text(frame, [(0, 0, 0, frame.width - 1)], texts)
    assert time.perf_counter() - started < 1 and calls == []
    assert copied == "\t".join(column[0] for column in columns)
    ranges = [(0, 0, 0, 1), (2, 2, 3_999, frame.width - 1)]  # rows 0 and 2; columns 0, 1 and 3,999 on
    tail = columns[3_999:]
    rows = [[columns[0][0], columns[1][0], *[""] * len(tail)], ["", "", *(column[2] for column in tail)]]
    assert data_panel.selection_text(frame, ranges, texts) == "\r\n".join("\t".join(row) for row in rows) and calls == []


def test_time_spans_in_columns_named_like_patterns(qapp):
    """Columns are taken by their names: read as patterns, ^a.*$ and * would also take the binary and
    text columns beside them, and Polars would stop on those (the grid's blocks and Ctrl+C)."""
    frame = pl.DataFrame(
        {
            "^a.*$": pl.Series([-20_000_000, None], dtype=pl.Int64).cast(pl.Duration("ns")),
            "abc": pl.Series([b"\x00\xff", None], dtype=pl.Binary),
            "*": pl.Series([1, 2], dtype=pl.Int64).cast(pl.Duration("us")),
            "a text": ["x\ty", None],
            ".*": pl.Series([3_600_000, None], dtype=pl.Int64).cast(pl.Duration("ms")),
            "^S$": pl.Series([b"", b"\x01"], dtype=pl.Binary),
            "S": pl.Series([None, 86_400], dtype=pl.Int64).cast(pl.Duration("ms")),
        }
    )
    model = FrameModel()
    model.set_frame(frame)
    shown = [[model.data(model.index(row, column)) for column in range(frame.width)] for row in range(2)]
    assert shown == [["-20ms", "0x00FF", "1µs", "x\ty", "1h", "0x", ""], ["", "", "2µs", "", "", "0x01", "1m 26s 400ms"]]
    copied = data_panel.selection_text(frame, [(0, 1, 0, frame.width - 1)], model.copier())
    assert copied == '-20ms\t0x00FF\t1µs\t"x\ty"\t1h\t0x\t\r\n\t\t2µs\t\t\t0x01\t1m 26s 400ms'
    assert copied.split("\r\n")[1] == data_panel.selection_text(frame, [(1, 1, 0, frame.width - 1)], model.copier())
    written = frame_model.spans_as_text(frame, range(frame.width))
    assert [str(dtype) for dtype in written.dtypes] == ["String", "Binary", "String", "String", "String", "Binary", "String"]
