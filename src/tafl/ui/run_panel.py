"""Results of the last project run: every table and step, with errors and messages."""

from __future__ import annotations

import datetime as dt

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHeaderView, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget

from tafl.core import Status, TableResult

from . import theme
from .labels import LONG_TIP_LINES, WrappedLabel, tooltip_text
from .session import Session, size_text

_STATUS = {
    Status.OK: "ok",
    Status.ERROR: "error",
    Status.SKIPPED: "skipped",
    Status.DISABLED: "disabled",
    Status.BLOCKED: "blocked",
}


class RunPanel(QWidget):
    def __init__(self, session: Session, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.session = session
        self._warnings = 0  # of the run shown
        self._lines_open = False  # the project of the run shown is the open project
        self.summary = WrappedLabel("No run yet. Press F5 to run the project.", self)
        self.summary.setObjectName("Dim")
        self.tree = QTreeWidget(self)
        self.tree.setHeaderLabels(["Step", "Result", "Time"])
        self.tree.setRootIsDecorated(True)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setStretchLastSection(False)
        self.tree.setColumnWidth(1, 260)
        self.tree.setColumnWidth(2, 70)
        self.tree.setExpandsOnDoubleClick(False)  # a double-click goes to the step: its warnings stay open
        self.tree.itemDoubleClicked.connect(self._jump)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 6)
        layout.addWidget(self.summary)
        layout.addWidget(self.tree, 1)
        session.run_finished.connect(self._run_finished)
        session.run_stopped.connect(self.show_stopped)
        session.project_changed.connect(self._project_changed)

    def _project_changed(self) -> None:
        self._lines_open = False

    def _run_finished(self, results: dict[str, TableResult]) -> None:
        self.show_results(results, self.session.run_seconds)

    def show_stopped(self, results: dict[str, TableResult] | None = None) -> None:
        """A run that was stopped: ``results`` has the tables calculated before the stop (their
        exports and commands are done) and the table that was stopped, with the steps that ran."""
        self._show_tables(results or {})
        stopped = dt.datetime.now().strftime("%H:%M:%S")
        self.summary.setText(f"Run stopped at {stopped}: what ran before the stop is done (exports too), the rest did not run.")
        self.summary.setStyleSheet(f"color: {theme.STATUS_TEXT['warning']};")

    def show_results(self, results: dict[str, TableResult], seconds: float | None = None) -> None:
        """``seconds``: how long the run took (without it, the time of its steps added up)."""
        failed, skipped, total = self._show_tables(results)
        finished = dt.datetime.now().strftime("%H:%M:%S")
        tables = len(results)
        problems = f"{failed} with errors" if failed else "no errors"
        if self._warnings:
            problems += f", {_warnings_text(self._warnings)}"
        if skipped:
            problems += f", {skipped} skipped"
        total = seconds if seconds is not None else total
        self.summary.setText(f"Run finished at {finished}: {tables} table{'s' if tables != 1 else ''}, {problems}, {total:.2f} s")
        color = "error" if failed else "warning" if self._warnings else "ok"
        self.summary.setStyleSheet(f"color: {theme.STATUS_TEXT[color]};")

    def _show_tables(self, results: dict[str, TableResult]) -> tuple[int, int, float]:
        """The tables and their steps. Returns how many tables have errors, how many were skipped,
        and the time of their steps added up; ``_warnings`` is how many warnings the steps gave.
        The steps with warnings are open, so that the warnings are seen. Names and steps are those
        of the run: its project may be closed or edited by now, and ids repeat across projects."""
        self.tree.clear()
        self._lines_open = self.session.run_is_open
        project = self.session.run_engine.project
        failed = skipped = 0
        total = 0.0
        self._warnings = 0
        for table_id, result in results.items():
            table = project.find_table(table_id)
            if table is None:
                continue
            if result.skipped:
                skipped += 1
                top = QTreeWidgetItem([table.name, f"skipped: {result.skipped}", ""])
                top.setIcon(0, theme.status_icon("disabled"))
                top.setForeground(1, theme.status_text_color("skipped"))
                top.setToolTip(1, tooltip_text(f"Not calculated: it {result.skipped}"))
                top.setData(0, Qt.ItemDataRole.UserRole, (table_id, None, table.name))
                self.tree.addTopLevelItem(top)
                continue
            steps = {s.id: (n, s) for n, s in enumerate(table.steps, start=1)}
            table_seconds = sum(r.seconds for r in result.steps)
            total += table_seconds
            ok = result.ok
            failed += result.failed
            warnings = sum(level == "warning" for r in result.steps for level, _ in r.messages)
            self._warnings += warnings
            text = "ok" if ok else (result.first_error or "error")
            if ok and (ended := result.skipped_from) is not None:
                text = f"ok, rest skipped: {ended.skip_reason}"
            if ok and warnings:
                text += f", {_warnings_text(warnings)}"
            ran = {r.step_id for r in result.steps}
            not_run = [s for s in table.steps if s.id not in ran] if result.stopped else []
            if not_run:
                text = f"stopped at step {steps[not_run[0].id][0]}"
            elif result.stopped:
                text = "stopped"
            top = QTreeWidgetItem([table.name, text, f"{table_seconds:.2f} s"])
            top.setToolTip(1, tooltip_text(text, LONG_TIP_LINES))
            top.setIcon(0, theme.status_icon("warning" if result.stopped else "ok" if ok else "error"))
            if result.stopped or (ok and warnings):
                top.setForeground(1, theme.status_text_color("warning"))
            top.setData(0, Qt.ItemDataRole.UserRole, (table_id, None, table.name))
            warned = []  # the steps with warnings: opened below
            for step_result in result.steps:
                number, step = steps.get(step_result.step_id, (0, None))
                if step is None:
                    continue
                text = _result_text(step_result)
                child = QTreeWidgetItem([f"{number}. {self.session.describe_in_run(step)}", text, f"{step_result.seconds:.2f} s"])
                status = _STATUS[step_result.status]
                if any(level == "warning" for level, _ in step_result.messages):
                    status = "warning" if status == "ok" else status  # as in the list of steps
                    warned.append(child)
                child.setIcon(0, theme.status_icon(status))
                child.setToolTip(1, tooltip_text(step_result.error or text, LONG_TIP_LINES))
                child.setData(0, Qt.ItemDataRole.UserRole, (table_id, step.id, table.name))
                for level, message in step_result.messages:
                    if step_result.status == Status.SKIPPED and message == step_result.skip_rest:  # in its result
                        continue
                    note = QTreeWidgetItem([("⚠ " if level == "warning" else "") + message, "", ""])
                    note.setForeground(0, theme.status_text_color("warning" if level == "warning" else "skipped"))
                    child.addChild(note)
                top.addChild(child)
            for index, step in enumerate(not_run):  # the step that was running, then the rest
                text = "not run" if index else "stopped"
                child = QTreeWidgetItem([f"{steps[step.id][0]}. {self.session.describe_in_run(step)}", text, ""])
                child.setIcon(0, theme.status_icon("pending" if index else "warning"))
                child.setForeground(1, theme.status_text_color("skipped" if index else "warning"))
                child.setToolTip(1, "Not run: the run was stopped before this step" if index else "The run was stopped here")
                child.setData(0, Qt.ItemDataRole.UserRole, (table_id, step.id, table.name))
                for level, message in [] if index else result.stopped_messages:  # e.g. how many files it moved
                    note = QTreeWidgetItem([("⚠ " if level == "warning" else "") + message, "", ""])
                    note.setForeground(0, theme.status_text_color("warning" if level == "warning" else "skipped"))
                    child.addChild(note)
                top.addChild(child)
            self.tree.addTopLevelItem(top)
            top.setExpanded(not ok or any(r.messages for r in result.steps))
            for child in warned:
                child.setExpanded(True)
        return failed, skipped, total

    def _jump(self, item: QTreeWidgetItem, _column: int) -> None:
        target = item.data(0, Qt.ItemDataRole.UserRole) or (item.parent() and item.parent().data(0, Qt.ItemDataRole.UserRole))
        if not target or not self._lines_open:
            return
        table_id, step_id, name = target
        # The table of the run: by its id only, not another table named like it (T3 for t3); and with
        # its name of the run, as a new table can get the id of one deleted since the run
        table = self.session.project.find_table(table_id, by_name=False)
        if table is None or table.name != name:
            return
        self.session.select_table(table_id)
        if step_id:
            self.session.select_step(step_id)


def _warnings_text(count: int) -> str:
    return "1 warning" if count == 1 else f"{count:,} warnings"


def _result_text(result) -> str:
    if result.status == Status.ERROR:
        return (result.error or "error").splitlines()[0]
    if result.status == Status.BLOCKED:
        return "not run (earlier error)"
    if result.status == Status.DISABLED:
        return "off"
    if result.status == Status.SKIPPED and result.skip_rest:
        return f"skipped: {result.skip_reason}"
    if result.df is not None:
        return size_text(result.df)
    return ""
