"""The open project, the current selection and the latest results.

All edits go through the session: it records an undo step, marks the project as changed, tells
the panels to update and schedules a recalculation in the background.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import os
import re
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import polars as pl
from PySide6.QtCore import QObject, QSettings, QTimer, Signal

from tafl.api import Action, ActionError, Context, Kind, Mode, files
from tafl.api.parameters import PLACE
from tafl.api.params import List, Param
from tafl.core import (
    Connection,
    Engine,
    Group,
    Parameter,
    Project,
    Registry,
    Status,
    Step,
    StepResult,
    Table,
    TableResult,
    parameters,
    sheet,
)
from tafl.core.project import NAME_CHARACTERS

from . import trust
from .labels import shortened
from .theme import GROUP_COLORS
from .worker import Worker

PROTECTED = "Protected view: nothing is calculated until you trust this project."
_DEFAULT_TABLE_NAME = re.compile(r"Table \d+")
_UNDO_LIMIT = 100
_KEY_NAME = re.compile(r"(?i)(id|nr|no|number|key|code|nummer)$")
_REQUIRED = ": required"  # how the check of a setting says that it is empty (tafl.api.params)
_SUMMARY = 300  # characters of a step's summary the window shows at most
_SHEET_STAMPS = 200  # files whose stamp is remembered

# How one table can use another, as created from the project map: kind -> (action, preset).
LINK_KINDS: dict[str, tuple[str, dict[str, Any]]] = {
    "lookup": ("table.merge", {"how": "lookup"}),
    "left": ("table.merge", {"how": "left"}),
    "inner": ("table.merge", {"how": "inner"}),
    "full": ("table.merge", {"how": "full"}),
    "append": ("table.append", {}),
    "matching": ("table.merge", {"how": "matching"}),
    "non_matching": ("table.merge", {"how": "non_matching"}),
}


class Session(QObject):
    project_changed = Signal()  # another project was opened or created
    structure_changed = Signal()  # tables or steps were added, removed, renamed or moved
    step_changed = Signal(str)  # the settings (or on/off) of a step changed: step id
    selection_changed = Signal()
    results_changed = Signal()
    busy_changed = Signal(bool)
    run_busy_changed = Signal(bool)
    dirty_changed = Signal(bool)
    run_finished = Signal(object)  # {table id: TableResult}
    run_stopped = Signal(object)  # a run was stopped: {table id: TableResult} of what ran (see run_project)
    undo_changed = Signal()
    layout_changed = Signal()  # table positions on the project map changed
    filters_changed = Signal(str)  # the instant filters of a table changed: table id
    new_sheet_wanted = Signal(bool, object, object)  # paste?, map position or None, group id or None
    sheet_edit_wanted = Signal(str)  # step id
    protected_changed = Signal(bool)  # the project is in protected view now, or not any more
    run_wants_trust = Signal(object)  # a run in protected view: the tables of run_project
    error = Signal(str)  # unexpected problems (tracebacks)

    def __init__(self, registry: Registry, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.registry = registry
        self.project = Project()
        self.engine = Engine(self.project, registry)
        self.results: dict[str, TableResult] = {}
        self.table_id: str | None = None
        self.step_id: str | None = None
        self.dirty = False
        self.overview = False  # True while the project map is shown: calculate every table
        self._all = False  # calculate_all: the tables without a result are calculated too
        self._undo: list[dict[str, Any]] = []
        self._redo: list[dict[str, Any]] = []
        self._stamp: tuple[int, int] | None = None  # the project file as it was opened or saved
        self._digest = ""  # its SHA-256 then: what trusting the project adds to the list of known files
        self._saved: tuple[str, Path] | None = None  # what the last save added to that list
        self._opened = 0  # counts the projects opened here (the Project object can't tell: an undo replaces it)
        self._run_opened = 0  # that count when the latest run started
        self._run_engine: Engine | None = None  # the snapshot the latest run works on
        self._stopping = False
        self.run_seconds: float | None = None  # how long the last run took
        self._run_done: dict[str, TableResult] = {}  # the tables the latest run has calculated so far
        # Tables whose results are out of date (a table they use changed, or Reload data): they
        # are calculated again after the selected table, so that no table shows an old status.
        self._recheck: set[str] = set()
        # What each table of the project calculated (_calculated) before the edit that is being made
        # (see _checkpoint)
        self._before_edit: dict[str, tuple] | None = None
        # Step id -> its settings, action, version and the tables they name (_named_by): kept while
        # the step has the same settings object (an edit replaces the settings, never changes them)
        self._step_refs: dict[str, tuple[dict[str, Any], str, int, list[str]]] = {}
        # The table that was selected at the latest edit (of any table), until a calculation that
        # started after that edit reports it: a click on another table stops that calculation
        self._unsettled: str | None = None
        self._held = False  # the calculation of _recheck waits for a stopped job (see _calculate_stale)
        self._waiting: dict[str, tuple[str, int, list[str]] | None] = {}  # waits_for, until results change
        # The last stamp of the files that sheets wrote, or that the user was told about (normalised
        # path -> stamp). It outlives the project: after an undo or a project that wasn't saved, a
        # step holds an older stamp, though nobody else changed the file.
        self._sheet_stamps: dict[str, str | None] = _saved_sheet_stamps()

        self._worker = Worker(self)
        self._worker.finished.connect(self._on_results)
        self._worker.failed.connect(self._failed)
        self._worker.busy_changed.connect(self.busy_changed)
        self._worker.drained.connect(self._on_drained)
        self._runner = Worker(self)
        self._runner.finished.connect(self._on_run_finished)
        self._runner.failed.connect(self._on_run_failed)
        self._runner.cancelled.connect(self._on_run_stopped)
        self._runner.busy_changed.connect(self.run_busy_changed)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self.calculate_now)

    # --- files -------------------------------------------------------------------------------

    def new_project(self) -> None:
        self._set_project(Project())

    def open_project(self, path: str | Path, trusted: bool | None = None) -> list[Step]:
        """Open a project; returns the steps that were upgraded to newer action versions. A
        project that isn't ``trusted`` opens in protected view (None: as ``trust`` knows its file)."""
        project = Project.load(path)
        if trusted is None:
            trusted = trust.is_known(project.digest, project.path)
        stamp = _stamp(project.path)
        self._set_project(project, protected=not trusted)
        self._stamp = stamp
        upgraded = self.engine.upgrade_steps()
        if upgraded:
            self._set_dirty(True)
        return upgraded

    def save_project(self, path: str | Path | None = None) -> Path:
        target = Path(path).resolve() if path is not None else self.project.path
        if target is None:
            raise ValueError("No file name")
        old_dir = self.project.directory
        steps = [step for table in self.project.tables for step in table.steps]
        before = None
        if old_dir != target.parent:
            before = [copy.deepcopy(s.params) for s in steps], [copy.deepcopy(c.settings) for c in self.project.connections]
            self._rebase_paths(old_dir, target.parent)
        try:
            saved = self.project.save(target)
        except BaseException:
            if before is not None:  # not saved: the paths stay relative to the old folder
                for step, params in zip(steps, before[0]):
                    step.params = params
                for connection, settings in zip(self.project.connections, before[1]):
                    connection.settings = settings
            raise
        self._stamp = _stamp(saved)
        self._digest = self.project.digest
        if self.protected:  # saving in protected view makes nothing known, whatever was at that path
            trust.forget_path(saved)
        else:  # a file this window wrote; the state it replaces in that file takes no place on the list
            if self._saved is not None and self._saved[1] == saved:
                trust.drop(*self._saved)
            # A value that was on the list stays there: it can also stand for another file in that folder
            self._saved = (self._digest, saved) if trust.add(self._digest, saved) else None
        self._set_dirty(False)
        if before is not None:
            self._rebase_history(old_dir, target.parent)
        self.structure_changed.emit()
        return saved

    def changed_on_disk(self, path: str | Path | None = None) -> bool:
        """Whether the project file (or ``path``, if it is the project file) was changed since
        this window opened or saved it, e.g. by another window with the same project."""
        current = self.project.path
        if current is None or self._stamp is None or (path is not None and Path(path).resolve() != current):
            return False
        now = _stamp(current)
        return now is not None and now != self._stamp

    @property
    def protected(self) -> bool:
        """The project is in protected view: it can be read and edited, but the engine calculates
        nothing and looks at none of its files or databases."""
        return self.engine.protected

    def trust_project(self) -> None:
        """"Trust this project": its file counts as known, and the project works as always."""
        if self.protected:
            trust.add(self._digest, self.project.path)
            self.engine.protected = False
            self.calculate_now()
            self.protected_changed.emit(False)

    def _set_project(self, project: Project, protected: bool = False) -> None:
        self._worker.forget()
        self._opened += 1
        self._stamp = None
        self._digest = project.digest
        self._saved = None
        self.project = project
        self.engine = Engine(project, self.registry, self.engine.cache)
        self.engine.protected = protected
        self.results = {}
        self._all = False
        self._recheck.clear()
        self._before_edit = None
        self._step_refs.clear()
        self._unsettled = None
        self._hold(False)
        self._waiting.clear()
        self._undo.clear()
        self._redo.clear()
        self.table_id = project.tables[0].id if project.tables else None
        self.step_id = None
        self._set_dirty(False)
        self.project_changed.emit()
        self.structure_changed.emit()
        self.selection_changed.emit()
        self.undo_changed.emit()
        self.protected_changed.emit(protected)
        self.calculate_now()

    # --- selection ---------------------------------------------------------------------------

    @property
    def table(self) -> Table | None:
        return self.project.find_table(self.table_id) if self.table_id else None

    @property
    def step(self) -> Step | None:
        """The selected step; without a selection, the last step of the table."""
        table = self.table
        if table is None or not table.steps:
            return None
        return next((s for s in table.steps if s.id == self.step_id), table.steps[-1])

    @property
    def step_index(self) -> int | None:
        table, step = self.table, self.step
        return None if step is None else table.steps.index(step)

    def select_table(self, table_id: str | None) -> None:
        if table_id == self.table_id:
            return
        if self.table_id is not None and (self._timer.isActive() or self._unsettled == self.table_id):
            # An edit that isn't calculated yet: the calculation of the other table stops it
            self._recheck |= ({self.table_id} | self.users({self.table_id})) & set(self.results)
        self._unsettled = None
        self.table_id = table_id
        self.step_id = None
        self.selection_changed.emit()
        self.calculate_now()

    def select_step(self, step_id: str | None) -> None:
        if step_id != self.step_id:
            self.step_id = step_id
            self.selection_changed.emit()

    def action(self, step: Step | None) -> Action | None:
        return self.registry.actions.get(step.action) if step is not None else None

    # --- results -----------------------------------------------------------------------------

    @property
    def result(self) -> TableResult | None:
        return self.results.get(self.table_id) if self.table_id else None

    def step_result(self, step: Step | None) -> StepResult | None:
        result = self.result
        if step is None or result is None:
            return None
        return next((r for r in result.steps if r.step_id == step.id), None)

    def input_frame(self, step: Step | None) -> pl.DataFrame | None:
        """The table going into ``step``: the result of the last step before it that has one.
        None while the steps before it are not calculated as they are now (e.g. one was just
        moved), when one of them has an error, and in protected view: no formula sees data there."""
        table, result = self.table, self.result
        if self.protected or step is None or table is None or result is None or step not in table.steps:
            return None
        before = table.steps[: table.steps.index(step)]
        if [r.step_id for r in result.steps[: len(before)]] != [s.id for s in before]:
            return None  # results of another order of steps: wait for the new ones
        for outcome in reversed(result.steps[: len(before)]):
            if outcome.status in (Status.ERROR, Status.BLOCKED):
                return None
            if outcome.skip_rest is not None and outcome.df is not None and outcome.df.width == 0:
                return None  # an import that skipped the rest without data: its columns are unknown
            if outcome.df is not None:
                return outcome.df
        return None

    def input_problem(self, step: Step | None) -> str:
        """Why ``input_frame(step)`` has no data, in a sentence (for the formula window)."""
        table, result = self.table, self.result
        if table is None or step is None or step not in table.steps:
            return ""
        if self.protected:
            return PROTECTED
        index = table.steps.index(step)
        if not table.enabled:
            return f"“{table.name}” is turned off, so it isn't calculated. Turn it on to see a preview."
        if result is not None and result.skipped:
            return f"“{table.name}” is not calculated: it {result.skipped}."
        if index == 0:
            return "This is the first step of the table: there is no data going into it."
        before = result.steps[:index] if result is not None else []
        for number, outcome in enumerate(before, start=1):
            if outcome.skip_rest is not None and outcome.status == Status.OK:
                return f"Step {number} skips the rest of the table ({outcome.skip_reason}): no data goes into this step."
        if result is not None and any(r.status in (Status.ERROR, Status.BLOCKED) for r in result.steps[:index]):
            failed = first_error(result)
            if failed is not None and (needed := missing_settings(failed[1])):
                return f"Step {failed[0]} is not complete yet (fill in {', '.join(needed)}): the preview follows when it is."
            if failed is not None and (waiting := self.waits_for(table.id)) is not None:
                return f"Step {failed[0]} {waiting_text(waiting)}: the preview follows when it is."
            return "A step before this one has an error: fix it to see a preview here."
        return "The steps before this one are still being calculated: the preview follows."

    def input_columns(self, step: Step | None) -> list[str] | None:
        """Columns of the table going into ``step`` (the last good result before it)."""
        frame = self.input_frame(step)
        return frame.columns if frame is not None else None

    def table_columns(self, table_id: str) -> list[str] | None:
        result = self.results.get(table_id)
        return result.df.columns if result is not None and result.df is not None else None

    def parameter_values(self) -> dict[str, Any]:
        """Name -> value of the project's parameters, as the calculation uses them (a Failed for
        a formula with an error), for the checks of formulas while typing. They are worked out
        again when the parameters change and on Reload data (see ``Engine.parameter_values``)."""
        return self.engine.parameter_values()

    def table_status(self, table_id: str) -> str:
        """The table's status: "ok", "error", "incomplete" (a step is not filled in yet),
        "waiting" (it uses a table that is incomplete), "disabled" (turned off), "skipped"
        (uses a table that is off) or "pending" (not calculated yet). A table that is gone (the map
        shows its box a moment longer) has no result: "pending", also when another table has its
        id as a name."""
        table = self.project.find_table(table_id, by_name=False)
        if table is not None and not table.enabled:
            return "disabled"
        result = self.results.get(table_id)
        if result is None:
            return "pending"
        if result.skipped:
            return "skipped"
        if result.ok:
            return "ok"
        failed = first_error(result)
        if result.error is None and failed is not None and missing_settings(failed[1]):
            return "incomplete"
        return "waiting" if self.waits_for(table_id) is not None else "error"

    def waits_for(self, table_id: str) -> tuple[str, int, list[str]] | None:
        """When all that keeps a table from being calculated is a table it uses (directly or
        through other tables) with a step that is not filled in yet: the name of that table, the
        number of that step and the settings it needs. None for anything else."""
        if table_id not in self._waiting:
            self._waiting[table_id] = self._waits_for(table_id, set())
        return self._waiting[table_id]

    def _waits_for(self, table_id: str, seen: set[str]) -> tuple[str, int, list[str]] | None:
        result = self.results.get(table_id)
        failed = first_error(result)
        if result is None or result.error is not None or failed is None or not failed[1].inherited:
            return None
        if self.project.find_table(table_id, by_name=False) is None:  # gone: the map shows its box a moment longer
            return None
        seen.add(table_id)
        for link in self.engine.links(table_id):
            used = self.results.get(link.source)
            if link.step != failed[1].step_id or link.source in seen or used is None or used.ok or used.skipped:
                continue
            # The first table of the step that can't be calculated: the step's error is about it
            own = first_error(used)
            if used.error is None and own is not None and (needed := missing_settings(own[1])):
                return self.project.table(link.source).name, own[0], needed
            return self._waits_for(link.source, seen)
        return None

    def missing_settings(self, step: Step | None) -> list[str]:
        """The settings the selected table's ``step`` still needs, when that is all that is
        wrong with it (see ``missing_settings``)."""
        return missing_settings(self.step_result(step))

    def dependents(self, table_id: str) -> list[Table]:
        """Tables whose steps use ``table_id``."""
        return [t for t in self.project.tables if t.id != table_id and table_id in self.engine.dependencies(t.id)]

    def users(self, table_ids: Iterable[str], engine: Engine | None = None) -> set[str]:
        """Ids of the tables that use any of ``table_ids``, directly or through other tables, in
        the open project (or in the project of ``engine``)."""
        if engine is not None:
            direct: dict[str, set[str]] = {}
            for link in engine.links():
                if link.enabled:
                    direct.setdefault(link.source, set()).add(link.target)
            return _reached(direct, table_ids)
        return _reached(self._used_by(self.project), table_ids)

    def _used_by(self, project: Project) -> dict[str, set[str]]:
        """Table id -> the ids of the tables whose steps (those that are on) use it in ``project``,
        as ``Engine.links`` finds them."""
        by_id: dict[str, Table] = {}
        for table in project.tables:
            by_id.setdefault(table.id, table)
        direct: dict[str, set[str]] = {}
        for table in project.tables:
            for step in table.steps:
                if step.enabled:
                    for ref in self._named_by(step):
                        if (source := by_id.get(ref) or project.used_table(ref)) is not None:
                            direct.setdefault(source.id, set()).add(table.id)
        return direct

    def _named_by(self, step: Step) -> list[str]:
        """``Engine.step_refs``, kept while the step has the same settings (an edit replaces them,
        never changes them in place): reading the settings of every step takes long in a big
        project, and every edit, Undo and Redo asks."""
        known = self._step_refs.get(step.id)
        if known is not None and known[0] is step.params and known[1:3] == (step.action, step.version):
            return known[3]
        refs = self.engine.step_refs(step)
        self._step_refs[step.id] = (step.params, step.action, step.version, refs)
        return refs

    def describe(self, step: Step) -> str:
        """The summary of a step for the window: a summary that lists thousands of values is
        cut short."""
        return shortened(self.engine.describe(step), _SUMMARY)

    def describe_in_run(self, step: Step) -> str:
        """``describe`` for a step of the latest run: it names the tables of that run."""
        return shortened(self.run_engine.describe(step), _SUMMARY)

    # --- calculating -------------------------------------------------------------------------

    def recalculate(self) -> None:
        left = self._unsettled
        if left is not None and left != self.table_id and self.project.find_table(left, by_name=False) is not None:
            # An edit selected another table (Duplicate, New table, an arrow, ...) before an edit
            # of the table selected then was calculated: as a click, it stops that calculation
            self._recheck |= ({left} | self.users({left})) & set(self.results)
        self._unsettled = self.table_id
        self._timer.start()

    def calculate_now(self) -> None:
        """Calculate the selected table; on the project map (or for ``calculate_all``), all other
        tables afterwards, and else the tables whose results are out of date (see ``_on_results``)."""
        self._timer.stop()
        table_id = self.table_id if self.table_id and self.project.find_table(self.table_id) else None
        if table_id is not None:
            self._calculate("table", table_id)
        elif self._wants_all() and self.project.tables:
            self._calculate("all", None)
        else:
            self._calculate_stale()

    def _calculate(self, scope: str, table_id: str | None, table_ids: list[str] | None = None) -> None:
        if self.protected:  # the engine would calculate nothing: no background work for that
            return
        self._held = False  # the worker says that it is busy now
        engine = self.engine.snapshot()
        if scope == "table":
            self._worker.start(lambda cancel: ("table", engine.evaluate_all(table_id, cancel=cancel)))
        elif scope == "tables":
            self._worker.start(lambda cancel: ("tables", engine.run(table_ids, mode=Mode.PREVIEW, cancel=cancel)))
        else:
            self._worker.start(lambda cancel: ("all", engine.run(mode=Mode.PREVIEW, cancel=cancel)))

    def _calculate_stale(self) -> None:
        stale = [t.id for t in self.project.tables if t.id in self._recheck]
        if stale and self._worker.running and not self._worker.busy:
            # A stopped job still runs its step, maybe the read of the same big file: after it, the
            # cache has the data. Now both threads would read it, and the next click would wait.
            self._hold(True)
        elif stale:
            self._calculate("tables", None, stale)

    def _on_drained(self) -> None:
        if self._held and not self._timer.isActive():  # (an edit: its timer calculates first)
            self._calculate_stale()
        self._hold(False)

    def _hold(self, held: bool) -> None:
        """Only while the worker isn't busy: ``busy`` changes with it."""
        if held != self._held:
            self._held = held
            self.busy_changed.emit(held)

    def set_overview(self, enabled: bool) -> None:
        """While the project map is shown, every table is calculated (for its status)."""
        if enabled != self.overview:
            self.overview = enabled
            self.calculate_now()

    def calculate_all(self, enabled: bool = True) -> None:
        """While enabled (for the Find panel's Problems filter in the tables view), the tables that
        have no result yet are calculated after the selected table, until every table has one: a
        selection or an edit calculates the selected table first, and then they go on. The project
        map calculates them anyway."""
        self._all = enabled
        if enabled and not self.overview and self._wants_all():
            self._calculate("all", None)

    def _wants_all(self) -> bool:
        """Whether every table is calculated after the selected one: on the project map, and for
        ``calculate_all`` while a table has no result yet."""
        return self.overview or (self._all and any(t.id not in self.results for t in self.project.tables))

    def reload_sources(self) -> None:
        """Read files and databases again: the selected table first, then every other table
        that has a result, so that none keeps the status of data that has changed."""
        self.engine.reload()
        self._recheck = set(self.results)
        self.calculate_now()

    def run_project(self, table_ids: list[str] | None = None) -> None:
        """Run tables (default: all) with exports and commands, in the background. During a run
        this does nothing: a new run would end that one without a report. A run that is stopped
        sends run_stopped with the tables calculated before the stop, and the one that was stopped
        (``TableResult.stopped``, with the steps that ran). A run goes on when another project is
        opened, and reports as always, but the tables of that project don't take its results. In
        protected view nothing runs: run_wants_trust goes out, and the main window asks."""
        if self.running:
            return
        if self.protected:
            self.run_wants_trust.emit(table_ids)
            return
        engine = self.engine.snapshot()
        done: dict[str, TableResult] = {}  # filled while the run goes on

        def work(cancel):
            started = time.perf_counter()
            results = engine.run(table_ids, cancel=cancel, done=done.__setitem__)
            return results, engine.reload_token, time.perf_counter() - started

        self._stopping = False
        self._run_done = done
        self._run_opened = self._opened
        self._run_engine = engine
        self._runner.start(work)

    def cancel_run(self) -> None:
        """Stop the run after the step that is running."""
        if self._runner.busy:
            self._stopping = True
        self._runner.cancel()

    def cancel_calculation(self) -> None:
        """Stop the calculation of the tables (not a run), e.g. when the window closes: it ends
        after the step that runs, a formula or a database query at once, and reports nothing
        more. A calculation that waits for an edit to be over doesn't start."""
        self._timer.stop()
        self._worker.forget()

    @property
    def run_engine(self) -> Engine:
        """The engine with the project as the latest run has it, for the report of that run."""
        return self._run_engine if self._run_engine is not None else self.engine

    @property
    def run_is_open(self) -> bool:
        """The project of the latest run is still the open project."""
        return self._run_opened == self._opened

    @property
    def stopping(self) -> bool:
        """Stop was pressed, and the run is finishing the step it is in."""
        return self._stopping and self._runner.busy

    @property
    def busy(self) -> bool:
        return self._worker.busy or self._held

    @property
    def running(self) -> bool:
        return self._runner.busy

    def wait(self, msecs: int = 30_000) -> bool:
        """Wait for background work (tests, closing the app). The calculation that waits for a
        stopped job (see _calculate_stale) doesn't start after this: the window may be closed."""
        done = self._worker.wait(msecs) and self._runner.wait(msecs)
        self._hold(False)
        return done

    def _on_results(self, outcome: tuple[str, dict[str, TableResult]]) -> None:
        scope, results = outcome
        pending = self._timer.isActive()  # an edit waits: the results can be older than the project
        if self._unsettled in results and not pending:  # only a job after the edit can report now
            self._unsettled = None
        changed = [t for t, r in results.items() if _signature(self.results.get(t)) != _signature(r)]
        self._update_results(results)
        if pending:  # checked again after the selected table, which the timer calculates first
            # (not a table that is gone, also when another table has its id as a name)
            self._recheck |= {t for t in results if self.project.find_table(t, by_name=False) is not None}
        if scope == "table" and changed:  # the tables that use a changed table show old results now
            self._recheck |= (self.users(changed) & set(self.results)) - set(results)
        self.results_changed.emit()
        if pending:  # the job of the timer goes on from here
            return
        if scope == "table" and self._wants_all():  # the selected table first, then everything else
            self._calculate("all", None)
        elif scope == "table":
            self._calculate_stale()

    def _failed(self, text: str) -> None:
        # Not again and again after every edit or selection
        self._recheck.clear()
        self._unsettled = None
        self._all = False
        self.error.emit(text)

    def _update_results(self, results: dict[str, TableResult]) -> None:
        self.results.update(results)
        self._recheck -= set(results)
        self._waiting.clear()
        self._forget_gone()

    def _forget_gone(self) -> None:
        """No result and no recheck mark for a table that is gone (deleted, or the undo of a
        Duplicate): its frames are freed. A calculation or a run that began before can report it,
        and the map, which shows its box a moment longer, shows it as not calculated."""
        tables = {table.id for table in self.project.tables}
        for table_id in [table_id for table_id in self.results if table_id not in tables]:
            del self.results[table_id]
        self._recheck &= tables

    def _on_run_finished(self, outcome: tuple[dict[str, TableResult], int, float]) -> None:
        results, reload_token, self.run_seconds = outcome
        if self.run_is_open:  # not a run of the project before: table ids repeat across projects
            reloaded = self.engine.reload_token > reload_token  # during the run: its results are older
            self.engine.reload_token = max(self.engine.reload_token, reload_token)  # previews reuse the run
            changed = self._changed_since_run() | (set(results) if reloaded else set())
            moved = [t for t, r in results.items() if t not in changed and _signature(self.results.get(t)) != _signature(r)]
            self._update_results({t: r for t, r in results.items() if t not in changed})
            self._recheck |= changed
            # As after a preview: the tables that use a table whose result changed, and that were not
            # in the run, show old results now (the preview after a run of an edit finds no change)
            self._recheck |= (self.users(moved) & set(self.results)) - set(results)
            self._forget_gone()  # (a table deleted during the run is among the changed ones)
            self.results_changed.emit()
        self.run_finished.emit(results)
        self._run_done = {}  # its frames: nothing else needs them, and no limit counts them
        self.calculate_now()

    def _changed_since_run(self) -> set[str]:
        """The tables that are no longer what the latest run calculated, and the tables that use
        them, as they are now or as the run had them (a table it used may be gone)."""
        engine = self._run_engine
        ran, now = engine.project, self.project
        same_parameters = [p.to_dict() for p in ran.parameters] == [p.to_dict() for p in now.parameters]
        same_connections = [c.to_dict() for c in ran.connections] == [c.to_dict() for c in now.connections]
        if not (same_parameters and same_connections):
            return {t.id for t in now.tables}
        before = {t.id: _calculated(t) for t in ran.tables}
        after = {t.id: _calculated(t) for t in now.tables}
        changed = {id_ for id_ in before.keys() | after.keys() if before.get(id_) != after.get(id_)}
        return changed | self.users(changed) | self.users(changed, engine)

    def _on_run_stopped(self) -> None:
        # The run has ended (only the latest run reports it): its tables are no longer changing
        self._take_token()
        self.run_stopped.emit(dict(self._run_done))
        self._run_done = {}

    def _on_run_failed(self, text: str) -> None:
        self._take_token()
        self._run_done = {}
        self.error.emit(text)

    def _take_token(self) -> None:
        """After a run that didn't end: the cache keeps the steps of a few reads, so the steps of the
        run push out what the open project read before, but only the steps that it reached. The
        steps after them would stay, older than the new read of the steps they use."""
        if self.run_is_open:  # a project opened since then has reads of its own
            self.engine.reload_token = max(self.engine.reload_token, self._run_engine.reload_token)

    # --- editing tables ----------------------------------------------------------------------

    def add_table(
        self,
        source: Action,
        name: str | None = None,
        position: tuple[float, float] | None = None,
        group: str | None = None,
    ) -> Table:
        """A new table starting with ``source`` (an import); ``position`` places it on the map."""
        self._checkpoint()
        table = self.project.add_table(name or self._free_name("Table"))
        table.position = _rounded(position)
        table.group = group or ""
        self.project.add_step(table, source, _initial_params(source))
        self.table_id, self.step_id = table.id, None
        self._edited(structure=True)
        self.selection_changed.emit()
        return table

    def rename_table(self, table_id: str, name: str) -> None:
        name = name.strip()
        table = self.project.table(table_id)
        if not name:
            raise ValueError("A table needs a name")
        if len(name) > NAME_CHARACTERS:
            raise ValueError(f"A table's name can have at most {NAME_CHARACTERS:,} characters (this one has {len(name):,})")
        if name == table.name:
            return
        if self._name_taken(name, table):
            raise ValueError(f"A table named '{name}' already exists")
        self._checkpoint()
        table.name = name
        self._edited(structure=True)

    def _name_taken(self, name: str, table: Table | None = None) -> bool:
        """Whether a table other than ``table`` has ``name`` as its id, or as its name in any case:
        as a step finds a table by its name, and as a project file is checked when it opens (two
        tables of one name don't open). find_table alone let a table take its own id as its name
        ("t2") while another table was named "t2" or "T2": it finds the table itself by its id."""
        lowered = name.lower()
        return any(other is not table and (other.id == name or other.name.lower() == lowered) for other in self.project.tables)

    def duplicate_table(self, table_id: str) -> Table:
        self._checkpoint()
        original = self.project.table(table_id)
        copy_ = self.project.add_table(self._free_name(f"{original.name} (copy)"))
        copy_.group = original.group
        copy_.filters = copy.deepcopy(original.filters)
        for step in original.steps:
            new = self.project.add_step(copy_, step.action, copy.deepcopy(step.params), version=step.version)
            new.enabled, new.note, new.stored_enabled = step.enabled, step.note, step.stored_enabled
        self.table_id, self.step_id = copy_.id, None
        self._edited(structure=True)
        self.selection_changed.emit()
        return copy_

    def delete_table(self, table_id: str) -> None:
        self.delete_tables([table_id])

    def delete_tables(self, table_ids: Iterable[str]) -> None:
        """Delete tables (one undo step)."""
        doomed = set(table_ids)
        if not doomed:
            return
        self._checkpoint()
        first = min(i for i, t in enumerate(self.project.tables) if t.id in doomed)
        self.project.tables = [t for t in self.project.tables if t.id not in doomed]
        for table_id in doomed:
            self.results.pop(table_id, None)
        if self.table_id in doomed:
            remaining = self.project.tables
            self.table_id = remaining[min(first, len(remaining) - 1)].id if remaining else None
            self.step_id = None
            self.selection_changed.emit()
        self._edited(structure=True)

    def set_positions(
        self,
        positions: dict[str, tuple[float, float]] | None,
        groups: dict[str, str | None] | None = None,
        group_positions: dict[str, tuple[float, float]] | None = None,
    ) -> None:
        """Remember where the tables (and collapsed groups) sit on the project map; ``None``
        arranges everything automatically. ``groups`` (table id -> group id or None) changes
        memberships in the same undo step."""

        new = {t.id: _rounded((positions or {}).get(t.id)) for t in self.project.tables}
        new_groups = {
            g.id: _rounded((group_positions or {}).get(g.id, g.position if positions else None)) for g in self.project.groups
        }
        changes = {tid: gid or "" for tid, gid in (groups or {}).items() if self.project.table(tid).group != (gid or "")}
        same = all(t.position == new[t.id] for t in self.project.tables) and all(
            g.position == new_groups[g.id] for g in self.project.groups
        )
        if not changes and same:
            return
        self._checkpoint()
        for table in self.project.tables:
            table.position = new[table.id]
            table.group = changes.get(table.id, table.group)
        for group in self.project.groups:
            group.position = new_groups[group.id]
        self._set_dirty(True)
        if changes:
            self.structure_changed.emit()
        self.layout_changed.emit()

    def set_table_enabled(self, table_ids: Iterable[str], enabled: bool) -> None:
        """Turn tables on or off. A table that is off is not calculated or run, and tables that
        use it are skipped."""
        tables = [self.project.table(t) for t in table_ids]
        if all(t.enabled == enabled and t.stored_enabled is None for t in tables):
            return
        self._checkpoint()
        for table in tables:
            table.enabled, table.stored_enabled = enabled, None  # true or false, also for "maybe" in the file
        self._edited(structure=True)

    def set_groups_collapsed(
        self,
        group_ids: Iterable[str],
        collapsed: bool,
        positions: dict[str, tuple[float, float]] | None = None,
        group_positions: dict[str, tuple[float, float]] | None = None,
    ) -> None:
        """Show groups on the map as one box each (collapsed) or as their tables. ``positions``
        and ``group_positions`` move tables and collapsed groups in the same undo step (so the
        map can make room for expanded groups)."""
        groups = [g for g in map(self.project.group, group_ids) if g is not None and g.collapsed != collapsed]
        if not groups:
            return
        self._checkpoint()
        for group in groups:
            group.collapsed = collapsed
            if not collapsed:
                group.position = None  # only a collapsed group has a position of its own
        for table_id, position in (positions or {}).items():
            self.project.table(table_id).position = _rounded(position)
        for group_id, position in (group_positions or {}).items():
            group = self.project.group(group_id)
            if group is not None and group.collapsed:
                group.position = _rounded(position)
        self._edited(structure=True, calculate=False)

    # --- data sheets -------------------------------------------------------------------------

    def want_new_sheet(self, paste: bool, position: tuple[float, float] | None = None, group: str | None = None) -> None:
        """Open a sheet for a new table, with the clipboard's data if ``paste``. The panels ask for
        it here, the main window opens it."""
        self.new_sheet_wanted.emit(paste, position, group)

    def want_sheet_edit(self, step_id: str) -> None:
        """Open the file of an import step in a sheet."""
        self.sheet_edit_wanted.emit(step_id)

    def sheet_format(self, step: Step | None) -> sheet.SheetFormat | None:
        """The format of the file of ``step``, if it is an import of a file that a sheet wrote."""
        return sheet.source_format(step.action, step.params) if step is not None else None

    def sheet_file(self, step: Step, settings: dict[str, Any] | None = None) -> Path:
        """The full path of the file of an import step, or that these settings of the step give.
        A wrong path is an ActionError."""
        values = step.params if settings is None else settings
        params = parameters.fill(self.action(step).params, values, self.parameter_values())
        return Path(os.path.normpath(Context(project_dir=self.project.directory).resolve_path(params["file"])))

    def sheet_outdated(self, step: Step) -> bool:
        """Whether the file of ``step`` is no longer as Tafl last wrote it (see ``sheet_seen``). In
        protected view it isn't looked at."""
        if self.protected:
            return False
        path = self.sheet_file(step)
        known = (self._sheet_stamps.get(os.path.normcase(path)), step.params[files.SHEET_KEY].get("stamp"))
        return sheet.stamp_of(path) not in known

    def sheet_seen(self, path: Path) -> None:
        """The user was told that the file has changed, and opens it: the question comes once."""
        if not self.protected:
            self._remember_stamp(path, sheet.stamp_of(path))

    def sheet_path_problem(self, path: Path) -> str | None:
        """Why the import of a sheet's file could not read it back as it is stored in a step: a
        setting with ``%NAME%`` or ``{Name}`` gets another value, and a path is such a setting."""
        action = self.registry.actions[sheet.FORMATS[path.suffix.lower()].action]
        raw = {"source": "file", "file": self._stored_path(path)}
        try:
            filled = parameters.fill(action.params, raw, self.parameter_values())
            found = Context(project_dir=self.project.directory).resolve_path(filled["file"])
        except ActionError:
            found = None
        if found is not None and _same_path(found, path):
            return None
        return "This path can't be used: %NAME% and {Name} have a meaning in the settings of a step. Choose another folder."

    def add_sheet_table(
        self, path: Path, suffix: str, position: tuple[float, float] | None = None, group: str | None = None
    ) -> Table:
        """A new table with one import of ``path``, a file that a sheet has just written. It is a
        normal table from then on. Undo removes the table; the file stays."""
        sheet_format = sheet.FORMATS[suffix]
        action = self.registry.actions[sheet_format.action]
        name = self._free_name(path.stem)
        self._checkpoint()
        table = self.project.add_table(name)
        table.position = _rounded(position)
        table.group = group if group and self.project.group(group) is not None else ""
        params = {
            **_initial_params(action),
            **sheet_format.settings,
            "source": "file",
            "file": self._stored_path(path),
            files.SHEET_KEY: sheet.mark(path),
        }
        self.project.add_step(table, action, params)
        self.table_id, self.step_id = table.id, None
        self._edited(structure=True)
        self.selection_changed.emit()
        return table

    def sheet_saved(self, path: Path) -> None:
        """A sheet has written ``path``: the imports of that file read it again. A file can't be
        undone, so this is no undo step; the new stamp belongs into the project file."""
        stamp = sheet.stamp_of(path)
        self._remember_stamp(path, stamp)
        first: dict[str, int] = {}  # of the tables that the new data reaches, the first step it reaches
        for table in self.project.tables:
            for index, step in enumerate(table.steps):
                if self._imports(step, path):
                    first.setdefault(table.id, index)
                    if self.sheet_format(step) is not None:
                        # New settings, not changed in place: the undo steps hold the old ones
                        step.params = {**step.params, files.SHEET_KEY: {**step.params[files.SHEET_KEY], "stamp": stamp}}
                        self._set_dirty(True)
        if first:
            stale = set(first) | self.users(first)
            for link in self.engine.links():
                if link.enabled and link.source in stale:
                    first[link.target] = min(first.get(link.target, link.index), link.index)
            # A file can't be undone: the results of the old file would only take up memory. Steps
            # before these keep theirs: a database that they read isn't asked again.
            self.engine.cache.forget(s.id for t in self.project.tables if t.id in first for s in t.steps[first[t.id] :])
            self._recheck |= stale & set(self.results)
            self.calculate_now()

    def reads_file(self, path: Path) -> bool:
        """Whether an import of the project reads this file."""
        return any(self._imports(step, path) for table in self.project.tables for step in table.steps)

    def _imports(self, step: Step, path: Path) -> bool:
        """Whether this step reads the file: an import of it, or of a folder that holds it."""
        action = self.registry.actions.get(step.action)
        if action is None or action.kind != Kind.SOURCE:
            return False
        if step.params.get("source", "file" if "file" in step.params else "folder") == "file":
            return "file" in step.params and self._reads(step, path)
        return "folder" in step.params and self._lists(step, action, path)

    def _lists(self, step: Step, action: Action, path: Path) -> bool:
        try:  # the settings as the import reads them: with the defaults, and "no" is off
            params = action.resolve(parameters.fill(action.params, step.params, self.parameter_values()))
            folder = Context(project_dir=self.project.directory).resolve_path(params["folder"])
        except ActionError:
            return False
        return files.in_folder(path, Path(os.path.normpath(folder)), params.get("pattern", "*"), params.get("subfolders") is True)

    def _remember_stamp(self, path: Path, stamp: str | None) -> None:
        stamps = self._sheet_stamps
        key = os.path.normcase(path)
        stamps.pop(key, None)
        stamps[key] = stamp
        for old in list(stamps)[:-_SHEET_STAMPS]:
            del stamps[old]
        QSettings().setValue("sheet_stamps", json.dumps(stamps))

    def _reads(self, step: Step, path: Path) -> bool:
        try:
            return _same_path(self.sheet_file(step), path)
        except ActionError:  # a path that can't be read: it isn't this one
            return False

    def _stored_path(self, path: Path) -> str:
        """As a file chosen in a step's settings: relative to the project's folder for a file in
        or below it, else the full path (see ``_rebase``, which does the same on Save as)."""
        folder = self.project.directory
        if folder is None:
            return str(path)
        try:
            relative = os.path.relpath(path, folder)
        except ValueError:  # on another drive
            return str(path)
        return str(path) if relative.startswith(("..", "~")) else Path(relative).as_posix()

    # --- the project map ---------------------------------------------------------------------

    def add_link(self, source_id: str, target_id: str, kind: str) -> Step:
        """Let table ``target`` use table ``source``: a merge/join or append step (see
        ``LINK_KINDS``), placed before the target's exports and selected."""
        action_id, preset = LINK_KINDS[kind]
        action = self.registry.actions[action_id]
        table = self.project.table(target_id)
        params = {**_initial_params(action), **preset}
        if action_id == "table.append":
            params["tables"] = [source_id]
        else:
            key = self.guess_key(target_id, source_id)
            params["other"] = source_id
            params["match"] = [{"column": key, "other_column": key}]
        index = len(table.steps)
        while index > 1 and (previous := self.action(table.steps[index - 1])) is not None and previous.side_effects:
            index -= 1
        self._checkpoint()
        step = self.project.add_step(table, action, params, index=index)
        self.table_id, self.step_id = table.id, step.id
        self._edited(structure=True)
        self.selection_changed.emit()
        return step

    def guess_key(self, target_id: str, source_id: str) -> str:
        """A column both tables have, preferring key-like names (CustomerNo, ID, Code, ...)."""
        target, source = self.table_columns(target_id) or [], self.table_columns(source_id) or []
        common = [c for c in target if c in source]
        return next((c for c in common if _KEY_NAME.search(c)), common[0] if common else "")

    def add_derived_table(
        self, source_id: str, position: tuple[float, float] | None = None, group: str | None = None
    ) -> Table:
        """A new table that starts from the result of ``source``."""
        source = self.project.table(source_id)
        self._checkpoint()
        table = self.project.add_table(self._free_name(f"{source.name} (derived)"))
        self.project.add_step(table, self.registry.actions["table.derive"], {"table": source.id})
        table.position = _rounded(position)
        table.group = group or ""
        self.table_id, self.step_id = table.id, None
        self._edited(structure=True)
        self.selection_changed.emit()
        return table

    # --- groups ------------------------------------------------------------------------------

    def add_group(
        self,
        name: str,
        table_ids: Iterable[str] = (),
        color: str | None = None,
        positions: dict[str, tuple[float, float]] | None = None,
    ) -> Group:
        """A new group with these tables. ``positions`` moves tables on the map in the same undo
        step; without it, the map places the group's tables together. A name of more than 1,000
        characters is a ValueError, as a table's (a project file holds no longer one)."""
        _check_group_name(name.strip())
        used = {g.color for g in self.project.groups}
        colors = list(GROUP_COLORS)
        color = color or next((c for c in colors if c not in used), colors[len(self.project.groups) % len(colors)])
        self._checkpoint()
        group = self.project.add_group(name.strip() or "Group", color)
        for table_id in table_ids:
            table = self.project.table(table_id)
            table.group = group.id
            if positions is None:
                table.position = None  # the map puts the group's tables together
        for table_id, position in (positions or {}).items():
            self.project.table(table_id).position = _rounded(position)
        self._edited(structure=True, calculate=False)
        self.layout_changed.emit()
        return group

    def rename_group(self, group_id: str, name: str) -> None:
        """A new name for a group; one of more than 1,000 characters is a ValueError (see add_group)."""
        group = self.project.group(group_id)
        _check_group_name(name.strip())
        if group is not None and name.strip() and name.strip() != group.name:
            self._checkpoint()
            group.name = name.strip()
            self._edited(structure=True, calculate=False)

    def set_group_color(self, group_id: str, color: str) -> None:
        group = self.project.group(group_id)
        if group is not None and color != group.color:
            self._checkpoint()
            group.color = color
            self._edited(structure=True, calculate=False)

    def delete_group(self, group_id: str) -> None:
        """Remove the group; its tables stay, without a group."""
        if self.project.group(group_id) is None:
            return
        self._checkpoint()
        self.project.groups = [g for g in self.project.groups if g.id != group_id]
        for table in self.project.members(group_id):
            table.group = ""
        self._edited(structure=True, calculate=False)

    def set_table_group(self, table_ids: Iterable[str], group_id: str | None) -> None:
        """Put tables into a group (on the map they move to its other tables) or out of their
        group (``None``)."""
        tables = [self.project.table(t) for t in table_ids]
        if all(t.group == (group_id or "") for t in tables):
            return
        self._checkpoint()
        for table in tables:
            _join(table, group_id)
        self._edited(structure=True, calculate=False)
        self.layout_changed.emit()

    def place_table(self, table_id: str, group_id: str | None, *, before: str | None = None, after: str | None = None) -> None:
        """Move a table in the list (tables view drag and drop): into ``group_id``, before or
        after another table, or else to the end of its group."""
        table = self.project.table(table_id)
        if table_id in (before, after):
            before = after = None
            if table.group == (group_id or ""):
                return
        self._checkpoint()
        _join(table, group_id)
        tables = self.project.tables
        tables.remove(table)
        if before:
            index = tables.index(self.project.table(before))
        elif after:
            index = tables.index(self.project.table(after)) + 1
        else:
            members = [i for i, t in enumerate(tables) if table.group and t.group == table.group]
            index = members[-1] + 1 if members else len(tables)
        tables.insert(index, table)
        self._edited(structure=True, calculate=False)

    # --- editing steps -----------------------------------------------------------------------

    def add_step(self, action: Action, index: int | None = None, params: dict[str, Any] | None = None) -> Step:
        """Add a step after the selected one (or at ``index``) and select it; ``params`` are
        settings that differ from the defaults."""
        table = self.table
        if table is None:
            raise ValueError("No table selected")
        if index is None:
            current = self.step_index
            index = len(table.steps) if current is None else current + 1
        self._checkpoint()
        step = self.project.add_step(table, action, {**_initial_params(action), **(params or {})}, index=index)
        self.step_id = step.id
        self._edited(structure=True)
        self.selection_changed.emit()
        return step

    def set_params(self, step_id: str, params: dict[str, Any]) -> None:
        table, step = self.find_step(step_id)
        merged = {**step.params, **params}
        if _json_equal(merged, step.params):
            return
        if files.SHEET_KEY in merged and not self._reads_the_same_file(step, merged):
            del merged[files.SHEET_KEY]  # a normal import from now on; Undo brings the mark back
        self._checkpoint()
        step.params = merged
        if table.steps[0] is step:
            self._name_table_after_file(table, step)
        self._edited(step_id=step_id)

    def _reads_the_same_file(self, step: Step, settings: dict[str, Any]) -> bool:
        if settings.get("file") == step.params.get("file"):
            return True
        if not files.sheet_marked(settings):
            return False
        try:
            return _same_path(self.sheet_file(step), self.sheet_file(step, settings))
        except ActionError:
            return False

    def set_enabled(self, step_id: str, enabled: bool) -> None:
        _, step = self.find_step(step_id)
        if step.enabled != enabled or step.stored_enabled is not None:
            self._checkpoint()
            step.enabled, step.stored_enabled = enabled, None  # true or false, also for "maybe" in the file
            self._edited(step_id=step_id)

    def set_note(self, step_id: str, note: str) -> None:
        _, step = self.find_step(step_id)
        if step.note != note:
            self._checkpoint()
            step.note = note
            self._edited(step_id=step_id)

    def delete_step(self, step_id: str) -> None:
        table, step = self.find_step(step_id)
        self._checkpoint()
        index = table.steps.index(step)
        table.steps.remove(step)
        if self.step_id == step_id:
            self.step_id = table.steps[index - 1].id if index > 0 and table.steps else None
            self.selection_changed.emit()
        self._edited(structure=True)

    def move_step(self, step_id: str, new_index: int) -> None:
        table, step = self.find_step(step_id)
        index = table.steps.index(step)
        new_index = max(0, min(new_index, len(table.steps) - 1))
        if new_index == index:
            return
        self._checkpoint()
        table.steps.insert(new_index, table.steps.pop(index))
        self._edited(structure=True)

    def duplicate_step(self, step_id: str) -> Step:
        table, step = self.find_step(step_id)
        self._checkpoint()
        new = self.project.add_step(
            table, step.action, copy.deepcopy(step.params), version=step.version, index=table.steps.index(step) + 1
        )
        new.enabled, new.note, new.stored_enabled = step.enabled, step.note, step.stored_enabled
        self.step_id = new.id
        self._edited(structure=True)
        self.selection_changed.emit()
        return new

    # --- instant filters ---------------------------------------------------------------------

    def filters(self, table_id: str) -> list[dict[str, Any]]:
        table = self.project.find_table(table_id)
        return [dict(f) for f in table.filters] if table is not None else []

    def set_filters(self, table_id: str, filters: list[dict[str, Any]]) -> None:
        """Instant filters only change what the grid shows: they are saved with the project
        but are not an edit (no undo step, nothing is recalculated)."""
        table = self.project.table(table_id)
        filters = [dict(f) for f in filters]
        if table.filters == filters:
            return
        table.filters = filters
        self._set_dirty(True)
        self.filters_changed.emit(table_id)

    def set_connections(self, connections: list[Connection], renames: dict[str, str] | None = None) -> None:
        """Replace the project's connections; ``renames`` (old name -> new name) also updates
        the steps that use a renamed connection."""
        renames = {old: new for old, new in (renames or {}).items() if old != new}
        if not renames and [c.to_dict() for c in self.project.connections] == [c.to_dict() for c in connections]:
            return
        self._checkpoint()
        self.project.connections = connections
        for table in self.project.tables:
            for step in table.steps:
                action = self.registry.actions.get(step.action)
                for param in action.params if action else ():
                    value = step.params.get(param.key)
                    if param.kind == "connection" and isinstance(value, str) and value in renames:
                        # New settings, not changed in place: the undo step holds the old ones
                        step.params = {**step.params, param.key: renames[value]}
        self._recheck |= set(self.results)  # any table can use a connection, not only the selected one
        self._edited(structure=True)

    def set_parameters(self, new: list[Parameter], renames: dict[str, str] | None = None) -> None:
        """Replace the project's parameters; ``renames`` (old name -> new name) also writes
        ``{New}`` for ``{Old}`` in the settings of the steps and the connections, and in the
        values of the parameters."""
        renames = {old: new_name for old, new_name in (renames or {}).items() if old != new_name}
        if not renames and [p.to_dict() for p in self.project.parameters] == [p.to_dict() for p in new]:
            return
        self._checkpoint()
        marked = [step for table in self.project.tables for step in table.steps if self.sheet_format(step) is not None]
        files_before = {step.id: self._file_or_none(step) for step in marked}
        self.project.parameters = [Parameter(p.name, parameters.renamed(p.value, renames)) for p in new]
        if renames:
            for table in self.project.tables:
                for step in table.steps:
                    step.params = parameters.renamed(step.params, renames)
            for connection in self.project.connections:
                connection.settings = parameters.renamed(connection.settings, renames)
        for step in marked:
            before, now = files_before[step.id], self._file_or_none(step)
            if before is None or now is None or not _same_path(before, now):  # as in ``set_params``
                step.params = {key: value for key, value in step.params.items() if key != files.SHEET_KEY}
        self._recheck |= set(self.results)  # any table can use a parameter, not only the selected one
        self._edited(structure=True)

    def _file_or_none(self, step: Step) -> Path | None:
        try:
            return self.sheet_file(step)
        except ActionError:
            return None

    # --- undo --------------------------------------------------------------------------------

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def undo(self) -> None:
        if self._undo:
            self._redo.append(self._state())
            self._restore(self._undo.pop())

    def redo(self) -> None:
        if self._redo:
            self._undo.append(self._state())
            self._restore(self._redo.pop())

    def _checkpoint(self) -> None:
        """Called before every edit: the undo step, and what ``_edited`` compares with afterwards."""
        state = self._state()
        self._undo.append(state)
        del self._undo[:-_UNDO_LIMIT]
        self._redo.clear()
        self._before_edit = _contents(self.project)
        self.undo_changed.emit()

    def _state(self) -> dict[str, Any]:
        return {"project": self.project.to_dict(), "table": self.table_id, "step": self.step_id}

    def _restore(self, state: dict[str, Any]) -> None:
        restored = Project.from_dict(state["project"], path=self.project.path)
        previous = self.project
        filters = {t.id: t.filters for t in previous.tables}  # undo is for edits, not for filters
        same_parameters = [p.to_dict() for p in previous.parameters] == [p.to_dict() for p in restored.parameters]
        same_connections = [c.to_dict() for c in previous.connections] == [c.to_dict() for c in restored.connections]
        for table in restored.tables:
            table.filters = filters.get(table.id, table.filters)
        self.project = restored
        self.engine.project = restored
        self.table_id = state["table"] if restored.find_table(state["table"] or "") else None
        self.step_id = state["step"]
        self._before_edit = None
        self._mark_changed(_contents(previous))
        if not (same_parameters and same_connections):  # any table can use them, as after set_parameters
            self._recheck |= set(self.results)
        self._forget_gone()  # e.g. the copy that an undo of Duplicate takes back
        self._waiting.clear()
        self._set_dirty(True)
        self.structure_changed.emit()
        self.selection_changed.emit()
        self.undo_changed.emit()
        self.recalculate()

    # --- helpers -----------------------------------------------------------------------------

    def _mark_changed(self, before: dict[str, tuple]) -> None:
        """The rule of every edit, Undo and Redo, so that no table keeps an old status: a table
        whose calculation reads something that changed (``_calculated``; ``before``: of each table
        before the change) is calculated again, and so are the tables that use it, as they did
        before or do now (nothing uses a deleted table now, and a renamed one can be used by name).
        The selected table is calculated anyway, and the tables that use it follow when its result
        changes (``_on_results``). Not so when its name, its on/off state or the tables that its
        steps use changed: its result doesn't show that (a step after a failing step, or after
        "Skip the rest", doesn't run), but the tables that use it name it, are in a circular
        reference with it or not, or name the table on their way to a table that is off. Only
        tables with a result are marked: the others are calculated when they are looked at.

        The tables that used a changed table before and don't now are found in the open project
        too: on their way to it, the first table that changed is one of them, and so they use that
        one now. Only a table that was deleted or renamed can be used by a table that hasn't
        changed, and not any more: for that, the tables are looked up as they were then."""
        after = _contents(self.project)
        changed = {id_ for id_ in before.keys() | after.keys() if before.get(id_) != after.get(id_)}
        same_tables = before.keys() == after.keys() and all(before[id_][0] == after[id_][0] for id_ in after)
        then = self.project if same_tables else self._as_before(before)  # the tables and names before
        selected = self.table_id
        if selected in changed and selected in before and before[selected][:2] == after[selected][:2]:
            steps = [
                Step(action=a, params=p, id=i, version=v, enabled=on, stored_enabled=stored)
                for i, a, v, (on, stored), p in before[selected][2]
            ]
            if self._dependencies(steps, then) == self._dependencies(self.project.table(selected).steps, self.project):
                changed.discard(selected)  # only its steps changed, not the tables they use
        if not changed:
            return
        users = self.users(changed)
        if not same_tables:
            users |= _reached(self._used_by(then), changed)
        self._recheck |= ((changed | users) - {selected}) & set(self.results)
        self._recheck &= set(after)  # a table that is gone isn't calculated again

    def _dependencies(self, steps: Iterable[Step], project: Project) -> list[str]:
        """The tables that ``steps`` (of one table; those that are on) use in ``project``, in their
        order, once each, as ``Engine.dependencies`` finds them."""
        found = []
        for step in steps:
            if step.enabled:
                found += [source.id for ref in self._named_by(step) if (source := project.used_table(ref)) is not None]
        return list(dict.fromkeys(found))

    def _as_before(self, before: dict[str, tuple]) -> Project:
        """The open project with the tables and names of ``before``: a table that is still there
        with its steps now, a deleted one without steps (what it used doesn't matter here)."""
        now = {table.id: table for table in self.project.tables}
        tables = []
        for id_, (name, (enabled, stored), _steps) in before.items():
            table = now.get(id_)
            if table is None:
                table = Table(name=name, id=id_, enabled=enabled, stored_enabled=stored)
            elif table.name != name:
                table = dataclasses.replace(table, name=name)
            tables.append(table)
        return Project(tables=tables)

    def _edited(self, *, structure: bool = False, step_id: str | None = None, calculate: bool = True) -> None:
        self._waiting.clear()
        self._set_dirty(True)
        if self._before_edit is not None:
            before, self._before_edit = self._before_edit, None
            self._mark_changed(before)
        if structure:
            self.structure_changed.emit()
        if step_id is not None:
            self.step_changed.emit(step_id)
        if calculate:
            self.recalculate()

    def _set_dirty(self, dirty: bool) -> None:
        if dirty != self.dirty:
            self.dirty = dirty
            self.dirty_changed.emit(dirty)

    def find_step(self, step_id: str) -> tuple[Table, Step]:
        for table in self.project.tables:
            for step in table.steps:
                if step.id == step_id:
                    return table, step
        raise KeyError(step_id)

    def _free_name(self, base: str) -> str:
        """``base``, or ``base`` with the first number that no table has as its name or id."""
        if base == "Table" or self._name_taken(base):
            number = 1
            while self._name_taken(f"{base} {number}"):
                number += 1
            return f"{base} {number}"
        return base

    def _name_table_after_file(self, table: Table, step: Step) -> None:
        """A new table called "Table 3" takes the name of the file it imports (or of the
        folder, when it imports all files of a folder)."""
        folder = step.params.get("source") == "folder"
        file = step.params.get("folder" if folder else "file")
        if not file or not _DEFAULT_TABLE_NAME.fullmatch(table.name):
            return
        path = Path(str(file))
        stem = (path.name if folder else path.stem).strip()
        if stem and self.project.find_table(stem) is None:
            table.name = stem
            self.structure_changed.emit()

    def _rebase_paths(self, old_dir: Path | None, new_dir: Path) -> None:
        """Keep file paths valid when the project is saved in another folder: relative paths are
        relative to the project file. A path that starts with a parameter ({Folder}\\orders.csv)
        stays as it is: the parameter may stand for a whole folder. The settings get new dicts:
        the undo and redo steps share the old ones (see ``_rebase_history``)."""
        look = not self.protected
        for table in self.project.tables:
            for step in table.steps:
                action = self.registry.actions.get(step.action)
                if action is not None:
                    step.params = _rebased(step.params, action.params, old_dir, new_dir, look=look)
        for connection in self.project.connections:
            connector = self.registry.connectors.get(connection.type)
            if connector is not None:
                connection.settings = _rebased(connection.settings, connector.params, old_dir, new_dir, look=look)

    def _rebase_history(self, old_dir: Path | None, new_dir: Path) -> None:
        """The paths in the undo and redo steps, after the project was saved in another folder:
        else undoing an edit of a path made before brings back a path relative to the old folder,
        which then points into the new one. The steps share the dicts of the settings that didn't
        change between them: each dict is rebased once, and they share the new one."""
        done: dict[int, tuple[dict, dict]] = {}  # id of a dict: the dict (kept alive), its new one

        def rebased(values: dict[str, Any], spec: tuple[Param, ...]) -> dict[str, Any]:
            if id(values) not in done:
                done[id(values)] = values, _rebased(values, spec, old_dir, new_dir, look=not self.protected)
            return done[id(values)][1]

        for state in (*self._undo, *self._redo):
            data = state["project"]
            for table in data["tables"]:
                for step in table["steps"]:
                    if (action := self.registry.actions.get(step["action"])) is not None:
                        step["params"] = rebased(step["params"], action.params)
            for connection in data["connections"]:
                if (connector := self.registry.connectors.get(connection["type"])) is not None:
                    connection["settings"] = rebased(connection["settings"], connector.params)


def _same_path(one: Path, other: Path) -> bool:
    return os.path.normcase(os.path.normpath(one)) == os.path.normcase(os.path.normpath(other))


def _saved_sheet_stamps() -> dict[str, str | None]:
    try:
        stamps = json.loads(str(QSettings().value("sheet_stamps", "{}")))
    except ValueError:
        return {}
    return stamps if isinstance(stamps, dict) else {}


def _stamp(path: Path | None) -> tuple[int, int] | None:
    """When a file was last written, and its size (None if it isn't there)."""
    try:
        info = path.stat() if path is not None else None
    except OSError:
        return None
    return (info.st_mtime_ns, info.st_size) if info is not None else None


def count(number: int, word: str) -> str:
    """"1 row", "2,500 rows"."""
    return f"{number:,} {word}{'' if number == 1 else 's'}"


def size_text(df: pl.DataFrame) -> str:
    """"1 row × 3 columns"."""
    return f"{count(df.height, 'row')} × {count(df.width, 'column')}"


def first_error(result: TableResult | None) -> tuple[int, StepResult] | None:
    """The number and the result of the table's first step with an error."""
    steps = result.steps if result is not None else []
    return next(((n, r) for n, r in enumerate(steps, start=1) if r.status == Status.ERROR), None)


def waiting_text(waiting: tuple[str, int, list[str]], *, capital: bool = False) -> str:
    """"waits for “Orders”, whose step 9 is not complete yet" (see ``Session.waits_for``)."""
    name, number, _ = waiting
    return f"{'W' if capital else 'w'}aits for “{name}”, whose step {number} is not complete yet"


def _calculated(table: Table) -> tuple:
    """What a calculation of the table reads: not its place on the map, group, filters or notes.
    On or off is (enabled, stored_enabled): a value in the file that is neither stops the step."""
    steps = [(s.id, s.action, s.version, (s.enabled, s.stored_enabled), s.params) for s in table.steps]
    return table.name, (table.enabled, table.stored_enabled), steps


def _reached(direct: dict[str, set[str]], table_ids: Iterable[str]) -> set[str]:
    """The tables that ``direct`` (table id -> the tables that use it) leads to from ``table_ids``."""
    found: set[str] = set()
    todo = list(table_ids)
    while todo:
        for user in direct.get(todo.pop(), ()):
            if user not in found:
                found.add(user)
                todo.append(user)
    return found


def _contents(project: Project) -> dict[str, tuple]:
    """``_calculated`` of each table, by id. A step's settings are replaced on an edit, never
    changed in place (the undo steps share them), so this keeps the settings as they are now."""
    return {table.id: _calculated(table) for table in project.tables}


def _signature(result: TableResult | None) -> tuple | None:
    """What a table that uses this one depends on: if it changes, that table's result is old."""
    return None if result is None else (result.key, result.ok, result.first_error, result.skipped)


def missing_settings(result: StepResult | None) -> list[str]:
    """The settings a step still needs (e.g. "File", "Columns, row 2 – Name") when that is all
    that is wrong with it: a step just added and not filled in yet. Empty for anything else."""
    if result is None or result.status != Status.ERROR or result.inherited or not result.error:
        return []
    lines = [line.strip() for line in result.error.splitlines() if line.strip()]
    if not lines or not all(line.endswith(_REQUIRED) for line in lines):
        return []
    return list(dict.fromkeys(line.removesuffix(_REQUIRED) for line in lines))


def _rounded(position: tuple[float, float] | None) -> tuple[float, float] | None:
    return (round(position[0]), round(position[1])) if position is not None else None


def _join(table: Table, group_id: str | None) -> None:
    """Change the group of a table. Joining a group, it forgets its place on the map: the map
    puts it below the group's other tables (a table leaving a group just leaves the frame)."""
    if table.group != (group_id or ""):
        table.group = group_id or ""
        if group_id:
            table.position = None


def _initial_params(action: Action) -> dict[str, Any]:
    """Parameters for a new step: the defaults, as plain JSON. Lists that need rows get them,
    so their fields are visible right away."""
    params = action.resolve({})
    for param in action.params:
        if isinstance(param, List) and not params[param.key]:
            params[param.key] = [param.new_row() for _ in range(param.min_items)]
    return json_ready(params)


def json_ready(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: json_ready(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_ready(v) for v in value]
    return value


def _json_equal(a: Any, b: Any) -> bool:
    return json_ready(a) == json_ready(b)


def _rebased(
    values: dict[str, Any], spec: tuple[Param, ...], old_dir: Path | None, new_dir: Path, *, look: bool = True
) -> dict[str, Any]:
    values = dict(values)
    _rebase(values, spec, old_dir, new_dir, look)
    return values


def _rebase(values: dict[str, Any], spec: tuple[Param, ...], old_dir: Path | None, new_dir: Path, look: bool) -> None:
    """``look``: whether the disk may be asked (not in protected view)."""
    for param in spec:
        if param.kind not in ("file", "folder"):
            continue
        text = str(values.get(param.key) or "").strip()
        path, expanded = Path(text), os.path.expandvars(text)
        # A variable that says where the path starts means the same in the new folder
        if not text or text.startswith("~") or PLACE.match(text) or Path(expanded).anchor != path.anchor:
            continue
        first = re.split(r"[\\/]", expanded, maxsplit=1)[0]
        # A variable of a batch file or another PC, if no file or folder has that name
        if re.match(r"%[^%]+%", first) and not (look and old_dir is not None and (old_dir / first).exists()):
            continue
        if not path.is_absolute():
            if old_dir is None:
                continue
            path = old_dir / path
        try:
            relative = Path(os.path.relpath(path, new_dir)).as_posix()
        except ValueError:  # on another drive
            relative = ".."
        # Files inside the project folder are stored relative to it, all others with their full path.
        values[param.key] = str(path) if relative.startswith(("..", "~")) else relative


def _check_group_name(name: str) -> None:
    """A group's name that a project file can't hold (more than 1,000 characters): a ValueError."""
    if len(name) > NAME_CHARACTERS:
        raise ValueError(f"A group's name can have at most {NAME_CHARACTERS:,} characters (this one has {len(name):,})")
