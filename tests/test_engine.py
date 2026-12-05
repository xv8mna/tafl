import contextlib
import datetime as dt
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import duckdb
import polars as pl
import pytest

from tafl.api import ActionError, Cancelled, Mode, P, SkipRest, action, connector, expressions, ranges
from tafl.api.parameters import Failed
from tafl.core import Connection, Engine, Parameter, Project, Registry, ResultCache, Status
from tafl.core import parameters as core_parameters
from tafl.core.cancel import CancelEvent
from tafl.core.engine import Imported, _Evaluation
from tafl.core.parameters import NOT_WORKED_OUT

CSV = "Id;Customer;Amount;Date\n1;A;10,5;01.01.2025\n2;B;20;02.01.2025\n3;A;5;03.01.2025\n"


@pytest.fixture
def project(tmp_path) -> Project:
    (tmp_path / "orders.csv").write_text(CSV, encoding="utf-8")
    project = Project(name="Test")
    project.path = tmp_path / "test.tafl"
    orders = project.add_table("Orders")
    project.add_step(orders, "csv.import", {"file": "orders.csv"})
    project.add_step(orders, "rows.filter_formula", {"condition": "[Amount] > 6"})
    project.add_step(orders, "calc.columns", {"columns": [{"name": "Gross", "formula": "ROUND([Amount] * 1.19, 2)"}]})
    project.add_step(orders, "csv.export", {"file": "out/orders.csv"})
    return project


def statuses(result):
    return [s.status for s in result.steps]


def test_preview_calculates_and_skips_exports(project, registry, tmp_path):
    result = Engine(project, registry).evaluate("Orders")
    assert result.ok
    assert statuses(result) == [Status.OK, Status.OK, Status.OK, Status.SKIPPED]
    assert result.df.to_dicts() == [
        {"Id": 1, "Customer": "A", "Amount": 10.5, "Date": pl.Series(["2025-01-01"]).str.to_date()[0], "Gross": 12.5},
        {"Id": 2, "Customer": "B", "Amount": 20.0, "Date": pl.Series(["2025-01-02"]).str.to_date()[0], "Gross": 23.8},
    ]
    assert not (tmp_path / "out").exists()


def test_run_executes_exports(project, registry, tmp_path):
    engine = Engine(project, registry)
    engine.evaluate("Orders")
    results = engine.run()
    assert results["t1"].ok
    assert not any(s.cached for s in results["t1"].steps)  # a run reads everything again
    preview = engine.evaluate("Orders")  # ... and the preview afterwards reuses the run's results
    assert [s.cached for s in preview.steps[:3]] == [True, True, True]
    written = (tmp_path / "out" / "orders.csv").read_text(encoding="utf-8-sig")
    assert written.splitlines()[0] == "Id;Customer;Amount;Date;Gross"
    assert written.splitlines()[1] == "1;A;10,5;01.01.2025;12,5"


def test_only_changed_steps_are_recalculated(project, registry):
    engine = Engine(project, registry)
    engine.evaluate("Orders")
    again = engine.evaluate("Orders")
    assert [s.cached for s in again.steps[:3]] == [True, True, True]

    project.tables[0].steps[2].params["columns"][0]["formula"] = "[Amount] * 2"
    changed = engine.evaluate("Orders")
    assert [s.cached for s in changed.steps[:3]] == [True, True, False]
    assert changed.df["Gross"].to_list() == [21.0, 40.0]


def test_a_cached_step_keeps_its_messages(project):
    module = types.ModuleType("talking")

    @action("demo.talk", "Talk")
    def talk(df, p, ctx):
        ctx.warn("Something to know")
        return df.with_columns(pl.lit(1).alias("one"))

    @action("demo.check", "Check")
    def check(df, p, ctx):
        ctx.log("Looked at it")
        return df  # passed through: the result stays the one of the step before

    module.talk, module.check = talk, check
    registry = Registry()
    registry.load_builtin()
    registry.add_module(module)
    project.add_step("Orders", "demo.talk", {}, index=1)
    project.add_step("Orders", "demo.check", {}, index=2)
    engine = Engine(project, registry)
    first = engine.evaluate("Orders")
    again = engine.evaluate("Orders")
    assert again.steps[1].cached and again.steps[1].messages == first.steps[1].messages == [("warning", "Something to know")]
    assert again.steps[2].messages == [("info", "Looked at it")]
    assert again.steps[0].cached and again.steps[0].messages == first.steps[0].messages  # the import's own message
    assert first.steps[0].messages


def test_summaries_show_what_is_still_to_fill_in(project, registry):
    engine = Engine(project, registry)

    def summary(action_id, params):
        return engine.describe(project.add_step("Orders", registry.actions[action_id], params))

    assert summary("rows.filter_formula", {"condition": ""}) == "Keep rows where ?"
    assert summary("calc.columns", {"columns": [{"name": "", "formula": ""}]}) == "Calculate ?"
    assert summary("calc.columns", {"columns": [{"name": "Net", "formula": ""}]}) == "Calculate Net"
    assert summary("table.merge", {"how": "lookup"}) == "Lookup ? on ?"
    assert summary("table.merge", {"how": "lookup", "other": "t1", "match": [{"column": "Id"}]}) == "Lookup Orders on Id"
    assert summary("columns.select", {"columns": []}) == "Keep ?"
    assert summary("csv.export", {"file": ""}) == "Export to ?"
    assert summary("rows.sort", {"by": [{"column": "Id", "order": "desc"}]}) == "Sort by Id ↓"


def test_source_file_change_is_picked_up(project, registry, tmp_path):
    engine = Engine(project, registry)
    assert engine.evaluate("Orders").df.height == 2
    (tmp_path / "orders.csv").write_text(CSV + "4;C;99;04.01.2025\n", encoding="utf-8")
    result = engine.evaluate("Orders")
    assert not result.steps[0].cached
    assert result.df["Id"].to_list() == [1, 2, 4]


def test_reload_rereads_sources(project, registry):
    engine = Engine(project, registry)
    engine.evaluate("Orders")
    engine.reload()
    assert not engine.evaluate("Orders").steps[0].cached


def test_error_blocks_later_steps(project, registry):
    project.tables[0].steps[1].params["condition"] = "[Amout] > 6"
    result = Engine(project, registry).evaluate("Orders")
    assert not result.ok and result.df is None
    assert statuses(result) == [Status.OK, Status.ERROR, Status.BLOCKED, Status.BLOCKED]
    assert "column [Amout] not found (did you mean [Amount]?)" in result.first_error


def test_settings_are_checked_before_running(project, registry):
    project.add_step("Orders", "rows.sort", {"by": [{"column": "amount"}]}, index=2)
    result = Engine(project, registry).evaluate("Orders")
    assert result.steps[2].error == "Sort by, row 1 – Column: column 'amount' not found (did you mean 'Amount'?)"


def test_settings_of_the_wrong_kind_are_step_errors(project, registry):
    """E.g. from a project file written by hand: a number where a table belongs."""
    derived = project.add_table("Derived")
    step = project.add_step(derived, "table.derive", {"table": 5})
    match = [{"column": "Id", "other_column": "Id"}]
    project.add_step(derived, "table.merge", {"other": ["t1"], "match": match, "columns": 3})
    engine = Engine(project, registry)
    assert engine.links(derived.id) == [] and engine.describe(step) == "Start from 5"
    assert engine.evaluate("Derived").steps[0].error == "Table: 5 is not a table"
    step.params["table"] = "t1"
    errors = engine.evaluate("Derived").steps[1].error.splitlines()
    assert errors == ['Other table: ["t1"] is not a table', "Columns to add (empty = all): 3 is not a list of columns"]


MISSPELLED = "Setting 'delimeter' is not known (did you mean 'delimiter'?): it has no effect"


def test_a_setting_that_isnt_known_has_no_effect_and_a_warning(project, registry):
    """E.g. a key misspelled in a project file written by hand: the step runs as before (the
    setting keeps its default), now with a warning, also from the cache and in a run."""
    before = Engine(project, registry).evaluate("Orders").steps[0]
    project.tables[0].steps[0].params["delimeter"] = ","
    engine = Engine(project, registry)
    for cached in (False, True):
        step = engine.evaluate("Orders").steps[0]
        assert step.cached is cached and step.status == Status.OK
        assert step.messages == [("warning", MISSPELLED), *before.messages] and step.df.equals(before.df)
    run = engine.run()["t1"].steps
    assert run[0].messages[0] == ("warning", MISSPELLED) and not run[0].cached
    assert [level for level, _ in run[3].messages] == ["info"]  # the export, without one


def test_a_setting_that_isnt_known_in_a_row_of_a_list(project, registry):
    project.tables[0].steps[2].params["columns"].append({"name": "Net", "formula": "[Amount]", "formul": "[Amount] / 2"})
    step = Engine(project, registry).evaluate("Orders").steps[2]
    assert step.status == Status.OK and step.df["Net"].to_list() == [10.5, 20.0]
    assert step.messages == [("warning", "New columns, row 2: setting 'formul' is not known (did you mean 'formula'?): it has no effect")]


def test_the_warning_on_an_export_that_doesnt_run_and_on_a_step_with_an_error(project, registry):
    project.tables[0].steps[3].params["delimeter"] = ","
    project.tables[0].steps[1].params = {"conditon": "[Amount] > 6"}  # misspelled: the condition is missing
    result = Engine(project, registry).evaluate("Orders")
    assert result.steps[1].status == Status.ERROR and result.steps[1].error == "Condition: required"
    assert result.steps[1].messages == [("warning", "Setting 'conditon' is not known (did you mean 'condition'?): it has no effect")]
    project.tables[0].steps[1].params = {"condition": "[Amount] > 6"}
    export = Engine(project, registry).evaluate("Orders").steps[3]
    assert export.status == Status.SKIPPED
    assert export.messages == [("warning", MISSPELLED), ("info", "Runs only when the project is run")]


def test_the_warnings_of_a_step_stay_with_the_error_of_a_parameter(project, registry):
    """A {Name} parameter with an error stops the step before it runs: the warnings found before
    it (a setting that isn't known, a {Name} that is no parameter) stay with the error."""
    project.parameters = [Parameter("Bad", "=1 +* 2")]
    project.add_step("Orders", "calc.columns", {"columns": [{"name": "N {Dya}", "formula": "{Bad}"}], "colums": 1}, index=1)
    step = Engine(project, registry).evaluate("Orders").steps[1]
    assert step.status == Status.ERROR and step.error.startswith("The parameter {Bad} has an error")
    assert step.messages == [
        ("warning", "Setting 'colums' is not known (did you mean 'columns'?): it has no effect"),
        ("warning", "{Dya} is not a parameter of the project: it was left as it is"),
    ]


def test_the_warnings_stay_when_the_settings_cant_be_read(project, registry, monkeypatch):
    """Also an unexpected error while the parameters are filled in keeps them."""

    def broken(*args, **kwargs):
        raise RuntimeError("a plugin's own way of filling in failed")

    project.tables[0].steps[0].params["delimeter"] = ","
    monkeypatch.setattr(core_parameters, "fill", broken)
    step = Engine(project, registry).evaluate("Orders").steps[0]
    assert step.error == "Could not read the step settings: a plugin's own way of filling in failed"
    assert step.messages == [("warning", MISSPELLED)]


def _reloaded(project: Project, change) -> Project:
    """The project saved, its file changed by ``change`` (the data as JSON), and opened again."""
    project.save(project.path)
    data = json.loads(project.path.read_text(encoding="utf-8"))
    change(data)
    project.path.write_text(json.dumps(data), encoding="utf-8")
    return Project.load(project.path)


@pytest.mark.parametrize("mode", [Mode.PREVIEW, Mode.RUN])
@pytest.mark.parametrize("stored", ["maybe", 2, []])
def test_a_step_stored_neither_on_nor_off_stops_and_names_the_value(project, registry, tmp_path, mode, stored):
    """E.g. "enabled": "maybe" in a project file: no guess. The step stops with the value, the
    steps after it don't run, and the export doesn't write; a table that uses it has an error."""
    user = project.add_table("Uses")
    project.add_step(user, "table.derive", {"table": "Orders"})
    project = _reloaded(project, lambda data: data["tables"][0]["steps"][1].update(enabled=stored))
    engine = Engine(project, registry)
    result = engine.evaluate("Orders", mode=mode)
    assert statuses(result) == [Status.OK, Status.ERROR, Status.BLOCKED, Status.BLOCKED]
    assert result.steps[1].error == f"Step is on: {json.dumps(stored)} is not true or false"
    assert not (tmp_path / "out" / "orders.csv").exists()
    assert engine.evaluate("Uses", mode=mode).first_error.endswith(f"Step is on: {json.dumps(stored)} is not true or false")


@pytest.mark.parametrize("mode", [Mode.PREVIEW, Mode.RUN])
def test_a_table_stored_neither_on_nor_off_stops_and_names_the_value(project, registry, tmp_path, mode):
    """Its first step shows the problem, as an error; none of its steps runs, its export doesn't
    write, and a table that uses it has an error (it is not skipped as if it were off)."""
    user = project.add_table("Uses")
    project.add_step(user, "table.derive", {"table": "Orders"})
    project = _reloaded(project, lambda data: data["tables"][0].update(enabled="maybe"))
    engine = Engine(project, registry)
    result = engine.evaluate("Orders", mode=mode)
    message = 'Table is on: "maybe" is not true or false'
    assert result.error == message and result.first_error == message and result.skipped is None
    assert statuses(result) == [Status.ERROR, Status.BLOCKED, Status.BLOCKED, Status.BLOCKED] and result.steps[0].error == message
    assert not (tmp_path / "out" / "orders.csv").exists()
    used = engine.evaluate("Uses", mode=mode)
    assert used.skipped is None and message in used.first_error


@pytest.mark.parametrize(("stored", "off"), [("false", True), ("No", True), ("0", True), ("", False), (None, False), ("yes", False)])
def test_a_step_or_table_stored_as_a_text_is_on_or_off_by_the_rule_of_settings(project, registry, stored, off):
    """"false" is off now (before, it was on); "" and null are on (before, they were off)."""
    step = _reloaded(project, lambda data: data["tables"][0]["steps"][1].update(enabled=stored))
    assert statuses(Engine(step, registry).evaluate("Orders"))[1] == (Status.DISABLED if off else Status.OK)
    table = _reloaded(project, lambda data: data["tables"][0].update(enabled=stored))
    assert (Engine(table, registry).evaluate("Orders").skipped == "turned off") is off


@pytest.mark.parametrize(("stored", "rows"), [("false", 4), ("No", 4), ("0", 4), ("true", 3), ("", 3), (0, 4)])
def test_a_setting_that_is_on_or_off_stored_as_a_text(project, registry, stored, rows):
    """E.g. written by a program that writes every value as a text: "false" is false (before, the
    first row of data became the column names), and an empty text is the default (on)."""
    project.tables[0].steps[0].params["header"] = stored
    step = Engine(project, registry).evaluate("Orders").steps[0]
    assert step.status == Status.OK and step.df.height == rows
    assert step.df.columns[0] == ("Id" if rows == 3 else "Column 1")


def test_a_setting_that_is_on_or_off_with_another_value_stops_the_step(project, registry):
    project.tables[0].steps[0].params["header"] = "maybe"
    step = Engine(project, registry).evaluate("Orders").steps[0]
    assert step.status == Status.ERROR and step.error == 'First row has the column names: "maybe" is not true or false'


def test_a_connection_setting_that_is_on_or_off(project, tmp_path):
    """A connection's setting that is on or off reads "no" as false, and another value stops the
    step that uses the connection, with the connection's name: no connection with a guess. A
    setting that the connection doesn't show isn't checked, as a step's own hidden settings."""
    with contextlib.closing(sqlite3.connect(tmp_path / "shop.db")) as connection:
        connection.execute("CREATE TABLE Orders (Id INTEGER)")
        connection.execute("INSERT INTO Orders VALUES (7)")
        connection.commit()
    registry = Registry()
    registry.load_builtin()
    module = types.ModuleType("strict")
    sqlite = type(registry.connectors["sqlite"])
    params = [
        P.File("file", "Database file"),
        P.Bool("strict", "Strict"),
        P.Choice("mode", "Mode", ["a", "b"]),
        P.Bool("cached", "Cached", visible_if={"mode": "b"}),
    ]
    module.strict = connector("demo.strict", "Strict SQLite", params=params)(sqlite)
    registry.add_module(module)
    project.connections = [Connection("Sales", "demo.strict", {"file": "shop.db", "strict": "no", "cached": "maybe"})]
    table = project.add_table("Shop")
    project.add_step(table, "db.import", {"connection": "Sales", "table": "Orders"})
    step = Engine(project, registry).evaluate(table.id).steps[0]
    assert step.status == Status.OK and step.df["Id"].to_list() == [7]  # "cached" is hidden
    project.connections[0].settings["strict"] = "maybe"
    step = Engine(project, registry).evaluate(table.id).steps[0]
    assert step.status == Status.ERROR and step.error == "Connection 'Sales': Strict: \"maybe\" is not true or false"
    project.connections[0].settings |= {"strict": "no", "mode": "b"}  # "cached" is shown now
    step = Engine(project, registry).evaluate(table.id).steps[0]
    assert step.status == Status.ERROR and step.error == "Connection 'Sales': Cached: \"maybe\" is not true or false"


def test_a_connection_with_a_setting_that_isnt_known(project, registry, tmp_path):
    """Each step that uses the connection says so, also with the name in other case; the step
    runs as before. Tafl's own marks (_) and the steps that don't use it get no warning."""
    with contextlib.closing(sqlite3.connect(tmp_path / "shop.db")) as connection:
        connection.execute("CREATE TABLE Orders (Id INTEGER)")
        connection.execute("INSERT INTO Orders VALUES (7)")
        connection.commit()
    project.connections = [Connection("Sales", "sqlite", {"file": "shop.db", "fiel": "other.db", "_note": "mine"})]
    first, second = project.add_table("First"), project.add_table("Second")
    project.add_step(first, "db.import", {"connection": "Sales", "table": "Orders"})
    project.add_step(second, "db.import", {"connection": "sales", "mode": "query", "query": "SELECT Id + 1 AS Id FROM Orders"})
    engine = Engine(project, registry)
    warned = ("warning", "Connection 'Sales': setting 'fiel' is not known (did you mean 'file'?): it has no effect")
    for table, value in ((first, 7), (second, 8)):
        step = engine.evaluate(table.id).steps[0]
        assert step.status == Status.OK and step.df["Id"].to_list() == [value]
        assert [message for message in step.messages if message[0] == "warning"] == [warned]
    assert all(level == "info" for step in engine.evaluate("Orders").steps for level, _ in step.messages)


def test_a_row_that_is_no_object_of_settings_gets_a_warning(project, registry):
    """E.g. a check written as a text in a project file: the step runs as before, with a row of
    the defaults there ("at least 1 row"), and now says so."""
    project.add_step("Orders", "check.data", {"checks": ["at most 2 rows"]}, index=1)
    step = Engine(project, registry).evaluate("Orders").steps[1]
    assert step.status == Status.OK and step.df.height == 3
    assert step.messages[0] == ("warning", 'Checks, row 1: "at most 2 rows" is not a row of settings: a row with the defaults is used')
    assert step.messages[1][0] == "info" and len(step.messages) == 2


def test_the_warnings_of_a_step_stay_with_an_error_from_a_table_it_uses(project, registry):
    """A table that doesn't exist, a circular reference and a used table with an error stop the
    step before it runs: its warnings (a setting that isn't known, a {Name} that is no parameter)
    are kept with the error."""
    project.parameters = [Parameter("Day", "2026-10-01")]
    warned = [
        ("warning", "Setting 'sufix' is not known (did you mean 'suffix'?): it has no effect"),
        ("warning", "{Dya} is not a parameter of the project: it was left as it is"),
    ]

    def merging(name: str, other: str) -> str:
        table = project.add_table(name)
        project.add_step(table, "csv.import", {"file": "orders.csv"})
        match = [{"column": "Id", "other_column": "Id"}]
        project.add_step(table, "table.merge", {"other": other, "match": match, "suffix": " {Dya}", "sufix": "x"})
        return table.id

    missing = merging("Missing", "t99")
    first = project.add_table("First").id
    second = merging("Second", first)
    project.add_step(first, "csv.import", {"file": "orders.csv"})
    project.add_step(first, "table.merge", {"other": second, "match": [{"column": "Id", "other_column": "Id"}]})
    project.tables[0].steps[1].params["condition"] = "nonsense ("  # Orders has an error
    using = merging("Using", "t1")
    engine = Engine(project, registry)
    for table_id, error in (
        (missing, "Table 't99' does not exist"),
        (second, "Circular reference: Second → First → Second"),
        (using, "Table 'Orders' has an error: Formula error"),
    ):
        step = engine.evaluate(table_id).steps[1]
        assert step.status == Status.ERROR and step.error.startswith(error), step.error
        assert step.messages == warned, table_id


def test_hidden_settings_and_tafls_own_marks_are_known(project, registry):
    """The import reads one file: Folder and File names are hidden, and _sheet is the mark of a
    data sheet (here of another file: it counts for nothing)."""
    project.tables[0].steps[0].params |= {"folder": "daily", "pattern": "*.txt", "_sheet": {"file": "other.csv", "stamp": 1}}
    result = Engine(project, registry).evaluate("Orders")
    assert result.ok and all(level == "info" for step in result.steps for level, _ in step.messages)


def test_the_stored_projects_have_no_setting_that_isnt_known(registry, tmp_path):
    """The examples and the big test project: also after the steps of an older version are
    brought up to date."""
    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("make_big_project", root / "tools" / "make_big_project.py")
    big = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(big)
    paths = [root / "examples" / "demo.tafl", root / "examples" / "excel-check.tafl", big.build_project().save(tmp_path / "big.tafl")]
    steps = 0
    for path in paths:
        for table in Project.load(path).tables:
            for step in table.steps:
                action = registry.actions[step.action]
                assert P.unknown_settings(action.params, action.upgrade(step.params, step.version)) == [], (path.name, step)
                steps += 1
    assert steps >= 480
    shutil.copytree(root / "examples" / "data", tmp_path / "data")
    demo = Project.load(shutil.copy(root / "examples" / "demo.tafl", tmp_path / "demo.tafl"))
    results = Engine(demo, registry).run(mode=Mode.PREVIEW)
    assert all(result.ok for result in results.values()) and len(results) == 3
    assert all("is not known" not in text for result in results.values() for step in result.steps for _, text in step.messages)


def test_unknown_action_shows_error_and_survives_saving(project, registry, tmp_path):
    project.add_step("Orders", "fancy.plugin", {"keep": "me"})
    result = Engine(project, registry).evaluate("Orders")
    assert "Unknown action 'fancy.plugin'" in result.steps[-1].error
    project.save()
    reloaded = Project.load(project.path)
    assert reloaded.tables[0].steps[-1].params == {"keep": "me"}


def test_step_position_rules(project, registry):
    project.add_step("Orders", "csv.import", {"file": "orders.csv"})
    assert "can only be the first step" in Engine(project, registry).evaluate("Orders").steps[-1].error
    lonely = project.add_table("Lonely")
    project.add_step(lonely, "rows.sort", {"by": [{"column": "x"}]})
    assert "needs an input table" in Engine(project, registry).evaluate("Lonely").steps[0].error
    empty = project.add_table("Empty")
    assert Engine(project, registry).evaluate(empty.id).error == "The table has no steps yet"


def test_disabled_step_passes_data_through(project, registry):
    project.tables[0].steps[1].enabled = False
    result = Engine(project, registry).evaluate("Orders")
    assert result.steps[1].status == Status.DISABLED
    assert result.df.height == 3


def test_until_calculates_only_the_first_steps(project, registry):
    result = Engine(project, registry).evaluate("Orders", until=0)
    assert len(result.steps) == 1 and result.df.height == 3


def test_dependencies_and_order(project, registry):
    customers = project.add_table("Customers")
    project.add_step(customers, "table.derive", {"table": "t1"})
    project.add_step(customers, "calc.aggregate", {"group_by": ["Customer"], "calculations": [{"function": "sum", "column": "Amount"}]})
    report = project.add_table("Report")
    project.add_step(report, "table.derive", {"table": customers.id})
    project.tables.reverse()  # order in the project doesn't matter
    engine = Engine(project, registry)
    assert engine.dependencies(report.id) == [customers.id]
    assert engine.execution_order() == ["t1", customers.id, report.id]
    results = engine.run(mode="preview")
    assert results[report.id].df.to_dicts() == [{"Customer": "A", "Sum of Amount": 10.5}, {"Customer": "B", "Sum of Amount": 20.0}]
    assert engine.describe(customers.steps[0]) == "Start from Orders"


def test_a_step_uses_a_table_by_its_id_only(project, registry):
    """Ids are t1, t2, ... and a name can look like one. A step whose table is gone must not use
    a table named like its id: it has an error, as in a fresh window, and the map no arrow."""
    other = project.add_table("Other")
    step = project.add_step(other, "table.derive", {"table": "t1"})
    named = project.add_table("T1")  # a name, not the id of Orders
    project.add_step(named, "csv.import", {"file": "orders.csv"})
    project.tables.remove(project.table("Orders"))
    engine = Engine(project, registry)
    assert engine.links(other.id) == [] and engine.describe(step) == "Start from t1"
    assert engine.evaluate(other.id).steps[0].error == "Table 't1' does not exist"


def test_a_step_finds_a_table_by_its_name_from_a_file_written_by_hand(project, registry, tmp_path):
    """The app stores the id of the table that a step uses; a project file written by hand may
    hold the table's name, in any case. The step uses that table, the map draws the arrow and
    the summary names it. A text shaped like an id finds no table by its name (see above)."""
    (tmp_path / "customers.csv").write_text("Customer;Name\nA;Anna\nB;Ben\n", encoding="utf-8")
    customers = project.add_table("Customers")
    project.add_step(customers, "csv.import", {"file": "customers.csv"})
    summary = project.add_table("Summary")
    merge = {"other": "customers", "match": [{"column": "Customer", "other_column": "Customer"}]}
    steps = [
        project.add_step(summary, "table.derive", {"table": "Orders"}),
        project.add_step(summary, "table.merge", merge, version=2),
        project.add_step(summary, "table.append", {"tables": ["ORDERS"]}),
        project.add_step(summary, "flow.skip_if_empty", {"which": "other", "table": "Customers"}),
    ]
    engine = Engine(project, registry)
    assert [(link.source, link.index) for link in engine.links(summary.id)] == [
        ("t1", 0),
        (customers.id, 1),
        ("t1", 2),
        (customers.id, 3),
    ]
    assert [engine.describe(step) for step in steps] == [
        "Start from Orders",
        "Lookup Customers on Customer",
        "Append Orders",
        "Skip the rest if Customers is empty",
    ]
    result = engine.evaluate(summary.id)
    assert result.ok and result.df["Name"].to_list() == ["Anna", "Ben", None, None]


def test_referenced_table_errors_are_reported(project, registry):
    project.tables[0].steps[1].params["condition"] = "nonsense ("
    other = project.add_table("Other")
    project.add_step(other, "table.derive", {"table": "t1"})
    result = Engine(project, registry).evaluate("Other")
    assert result.steps[0].error.startswith("Table 'Orders' has an error: Formula error")
    # one level further: still points at Orders, no nested messages
    third = project.add_table("Third")
    project.add_step(third, "table.derive", {"table": other.id})
    assert Engine(project, registry).evaluate("Third").first_error == result.steps[0].error


def test_circular_references_are_detected(project, registry):
    a, b = project.add_table("A"), project.add_table("B")
    project.add_step(a, "table.derive", {"table": b.id})
    project.add_step(b, "table.derive", {"table": a.id})
    result = Engine(project, registry).evaluate("A")
    assert result.first_error == "Circular reference: A → B → A"


def test_old_step_settings_are_migrated(project):
    module = types.ModuleType("versioned")

    def migrate(params, from_version):
        if from_version < 2:
            params["factor"] = params.pop("multiplier")
        return params

    @action("demo.scale", "Scale", params=[P.Int("factor", "Factor", default=1)], version=2, migrate=migrate)
    def scale(df, p, ctx):
        return df.with_columns(pl.col("Amount") * p.factor)

    module.scale = scale
    registry = Registry()
    registry.load_builtin()
    registry.add_module(module)
    project.add_step("Orders", "demo.scale", {"multiplier": 10}, version=1)
    assert Engine(project, registry).evaluate("Orders").df["Amount"].to_list() == [105.0, 200.0]
    project.tables[0].steps[-1].version = 3
    assert "saved by a newer version" in Engine(project, registry).evaluate("Orders").steps[-1].error


def test_old_merge_steps_keep_their_behavior(project, registry, tmp_path):
    """A merge saved by version 1 with "all matches" must still be a left join after upgrading."""
    (tmp_path / "customers.csv").write_text("Customer;Region\nA;North\nA;South\n", encoding="utf-8")
    customers = project.add_table("Customers")
    project.add_step(customers, "csv.import", {"file": "customers.csv"})
    project.add_step(
        "Orders",
        "table.merge",
        {"other": customers.id, "match": [{"column": "Customer", "other_column": "Customer"}], "multiple": "all"},
        version=1,
        index=3,
    )
    engine = Engine(project, registry)
    before = engine.evaluate("Orders").df
    assert before["Region"].to_list() == ["North", "South", None]

    changed = engine.upgrade_steps()  # the imports (added without a version) are upgraded too
    step = project.tables[0].steps[3]
    assert [s for s in changed if s.action == "table.merge"] == [step]
    assert step.version == 2 and step.params["how"] == "left"
    assert engine.evaluate("Orders").df.equals(before)
    assert engine.upgrade_steps() == []


def test_add_step_records_the_action_version(project, registry):
    step = project.add_step("Orders", registry.actions["table.merge"], {})
    assert step.action == "table.merge" and step.version == 2


def test_snapshot_shares_the_cache_but_not_the_project(project, registry):
    engine = Engine(project, registry)
    engine.evaluate("Orders")
    twin = engine.snapshot()
    assert all(s.cached for s in twin.evaluate("Orders").steps[:3])
    twin.project.tables[0].name = "Changed"
    assert project.tables[0].name == "Orders"


def test_evaluate_all_returns_the_tables_used(project, registry):
    report = project.add_table("Report")
    project.add_step(report, "table.derive", {"table": "t1"})
    results = Engine(project, registry).evaluate_all("Report")
    assert set(results) == {"t1", report.id}
    assert results["t1"].df.height == 2


def test_cancel(project, registry):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        Engine(project, registry).evaluate("Orders", cancel=cancel)


def test_relative_paths_follow_the_project_file(project, registry, tmp_path):
    moved = tmp_path / "moved"
    moved.mkdir()
    (moved / "orders.csv").write_text("Id;Customer;Amount;Date\n9;Z;100;01.01.2025\n", encoding="utf-8")
    project.save(moved / "test.tafl")
    assert Engine(project, registry).evaluate("Orders").df["Id"].to_list() == [9]
    assert os.path.exists(moved / "test.tafl")


def test_a_table_that_is_off_is_skipped_with_the_tables_using_it(project, registry, tmp_path):
    report = project.add_table("Report")
    project.add_step(report, "table.derive", {"table": "t1"})
    project.add_step(report, "csv.export", {"file": "out/report.csv"})
    summary = project.add_table("Summary")
    project.add_step(summary, "table.derive", {"table": report.id})
    project.tables[0].enabled = False
    results = Engine(project, registry).run()
    orders = results["t1"]
    assert orders.skipped == "turned off" and orders.steps == []
    assert not orders.ok and not orders.failed  # skipped is not an error
    assert results[report.id].skipped == "uses “Orders”, which is turned off"
    assert results[summary.id].skipped == "uses “Report”, which is skipped"
    assert not (tmp_path / "out").exists()  # no exports ran
    assert Engine(project, registry).evaluate(summary.id).skipped is not None  # the preview too

    data = project.to_dict()
    assert data["tables"][0]["enabled"] is False and "enabled" not in data["tables"][1]
    assert Project.from_dict(data).tables[0].enabled is False

    project.tables[0].enabled = True
    results = Engine(project, registry).run()
    assert all(r.ok for r in results.values()) and (tmp_path / "out" / "report.csv").exists()


@pytest.mark.parametrize("outside", ["off", "skipped"])
def test_a_circle_that_uses_a_table_that_is_off_is_skipped_whatever_is_calculated_first(project, registry, outside):
    """A imports and appends B, B starts from A and appends C: a circular reference. C is off (or
    skipped: it starts from D, which is off), so both are skipped, as any table that uses such a
    table. The window calculates the selected table first, a run the tables in their order."""
    a, b, c, d = (project.add_table(name) for name in ("A", "B", "C", "D"))
    project.add_step(a, "csv.import", {"file": "orders.csv"})
    project.add_step(a, "table.append", {"tables": [b.id]})
    project.add_step(b, "table.derive", {"table": a.id})
    project.add_step(b, "table.append", {"tables": [c.id]})
    project.add_step(d, "csv.import", {"file": "orders.csv"})
    if outside == "off":
        project.add_step(c, "csv.import", {"file": "orders.csv"})
        c.enabled = False
    else:
        project.add_step(c, "table.derive", {"table": d.id})
        d.enabled = False
    expected = {a.id: "uses “B”, which is skipped", b.id: f"uses “C”, which is {'turned off' if outside == 'off' else 'skipped'}"}
    engine = Engine(project, registry)
    for results in (
        engine.evaluate_all(a.id),
        engine.evaluate_all(b.id),
        {a.id: engine.evaluate(a.id), b.id: engine.evaluate(b.id)},
        engine.run(mode="preview"),
        engine.run([a.id], mode="preview"),
        engine.run([b.id], mode="preview"),
    ):
        assert {t: results[t].skipped for t in expected} == expected

    (c if outside == "off" else d).enabled = True  # a circle without a table that is off: an error
    for results in (engine.evaluate_all(a.id), engine.evaluate_all(b.id)):
        assert all(results[t].first_error.startswith("Circular reference: ") for t in expected)


@pytest.mark.parametrize("first_step", ["works", "fails"])
def test_each_table_of_a_circle_names_the_circle_from_itself_whatever_is_calculated_first(project, registry, first_step):
    """A imports and appends B, B starts from A; D, outside the circle, starts from A. The window
    calculates the selected table first, a run the tables in their order. When the import of A
    fails, A has that error, and B still names the circle."""
    a, b, d = (project.add_table(name) for name in ("A", "B", "D"))
    project.add_step(a, "csv.import", {"file": "orders.csv" if first_step == "works" else "missing.csv"})
    project.add_step(a, "table.append", {"tables": [b.id]})
    project.add_step(b, "table.derive", {"table": a.id})
    project.add_step(d, "table.derive", {"table": a.id})
    engine = Engine(project, registry)
    for results in (
        engine.evaluate_all(a.id),
        engine.evaluate_all(b.id),
        engine.evaluate_all(d.id),
        engine.run(mode="preview"),
        engine.run([b.id], mode="preview"),
        engine.run([d.id, b.id], mode="preview"),
    ):
        assert results[b.id].first_error == "Circular reference: B → A → B"
        if first_step == "works":
            assert results[a.id].first_error == "Circular reference: A → B → A"
        else:
            assert "missing.csv" in results[a.id].first_error
        if d.id in results:  # it says what A says
            assert results[a.id].first_error in results[d.id].first_error


def test_a_skipped_table_names_the_first_skipped_table_it_uses(project, registry):
    """Without a circular reference, the table named is the first one that is off or skipped, in
    the order of the steps, also when another one is nearer to the table that is off. The tables
    it uses before that one are calculated."""
    orders = project.tables[0]
    off, middle, report = (project.add_table(name) for name in ("Off", "Middle", "Report"))
    project.add_step(off, "csv.import", {"file": "orders.csv"})
    project.add_step(middle, "table.derive", {"table": off.id})
    project.add_step(report, "table.derive", {"table": orders.id})
    project.add_step(report, "table.append", {"tables": [middle.id, off.id]})
    off.enabled = False
    results = Engine(project, registry).evaluate_all(report.id)
    assert results[report.id].skipped == "uses “Middle”, which is skipped"
    assert results[middle.id].skipped == "uses “Off”, which is turned off"
    assert results[orders.id].ok


def test_a_time_span_on_an_empty_table_is_a_step_error(project, registry):
    """It used to crash inside Polars and stop the calculation."""
    project.tables[0].steps[1].params["condition"] = "[Amount] > 1000"  # keeps no rows
    project.tables[0].steps[2].params["columns"] = [{"name": "Age", "formula": "GETDATE() - [Date]"}]
    result = Engine(project, registry).evaluate("Orders")
    assert result.steps[2].status == Status.ERROR and "time span" in result.steps[2].error


def test_a_crash_inside_polars_becomes_a_step_error(project):
    """Polars reports crashes as PanicException, which is not an Exception."""

    class PanicException(BaseException):  # recognized by its name, like the one from Polars
        pass

    module = types.ModuleType("crashing")

    @action("demo.crash", "Crash")
    def crash(df, p, ctx):
        raise PanicException("called `Result::unwrap()` on an `Err` value")

    module.crash = crash
    registry = Registry()
    registry.load_builtin()
    registry.add_module(module)
    project.add_step("Orders", "demo.crash", {})
    result = Engine(project, registry).evaluate("Orders")
    assert result.steps[-1].status == Status.ERROR and "PanicException" in result.steps[-1].error


@pytest.fixture
def quitting_registry() -> Registry:
    """The built-in actions plus ones that try to end the program, and a slow one that fails."""
    module = types.ModuleType("quitting")

    @action("demo.exit", "Exit")
    def exit_(df, p, ctx):
        raise SystemExit("bye")

    @action("demo.interrupt", "Interrupt")
    def interrupt(df, p, ctx):
        raise KeyboardInterrupt

    @action("demo.slow_failure", "Slow failure", params=[P.Bool("unexpected", "Unexpected")])
    def slow_failure(df, p, ctx):
        time.sleep(0.2)
        if p.unexpected:
            raise RuntimeError("the connection timed out")
        raise ActionError("The server did not answer")

    module.exit_, module.interrupt, module.slow_failure = exit_, interrupt, slow_failure
    registry = Registry()
    registry.load_builtin()
    registry.add_module(module)
    return registry


def test_a_step_that_tries_to_end_the_program_is_a_step_error(project, quitting_registry):
    """sys.exit() or KeyboardInterrupt in a plugin's step used to end the app."""
    project.add_step("Orders", "demo.exit", {})
    result = Engine(project, quitting_registry).evaluate("Orders")
    assert result.steps[-1].status == Status.ERROR
    assert result.steps[-1].error == "The plugin 'quitting' tried to end the program (SystemExit: bye)"
    assert "SystemExit" in result.steps[-1].details

    project.tables[0].steps[-1].action = "demo.interrupt"
    result = Engine(project, quitting_registry).evaluate("Orders")
    assert result.steps[-1].error == "The plugin 'quitting' tried to end the program (KeyboardInterrupt)"


def test_an_actions_own_checks(project):
    """``checks`` finds what the parameters can't check on their own: its problems stop the step
    in a run, and show as warnings for an export or command in the preview, where it doesn't run.
    A checks function that fails is the step's error."""
    module = types.ModuleType("checked")

    def needs_files(p, vc):
        if p.mode == "broken":
            raise RuntimeError("no idea")
        return [] if vc.imported or p.mode == "any" else ["The table didn't read files from a folder"]

    ran = []
    module.send = action(
        "demo.send", "Send", kind="command", params=[P.Text("mode", "Mode")], checks=needs_files
    )(lambda df, p, ctx: ran.append(p.mode))
    registry = Registry()
    registry.load_builtin()
    registry.add_module(module)
    step = project.add_step("Orders", "demo.send", {"mode": "files"})
    preview = Engine(project, registry).evaluate("Orders").steps[-1]
    assert preview.status == Status.SKIPPED
    assert preview.messages == [("warning", "The table didn't read files from a folder"), ("info", "Runs only when the project is run")]
    run = Engine(project, registry).run()["t1"].steps[-1]
    assert run.status == Status.ERROR and run.error == "The table didn't read files from a folder" and ran == []
    step.params["mode"] = "any"
    assert Engine(project, registry).run()["t1"].ok and ran == ["any"]
    step.params["mode"] = "broken"
    assert Engine(project, registry).evaluate("Orders").steps[-1].messages == [("info", "Runs only when the project is run")]
    failed = Engine(project, registry).run()["t1"].steps[-1]
    assert failed.error == "Could not check the step settings: RuntimeError: no idea" and ran == ["any"]


def _leaving_registry(error: BaseException) -> Registry:
    """The built-in actions plus ones whose migrate, summary and fingerprint raise ``error``."""

    def leave(*_):
        raise error

    module = types.ModuleType("leaving")
    module.old = action("demo.old", "Old", version=2, migrate=leave, summary=leave)(lambda df, p, ctx: df)
    module.source = action("demo.source", "Source", kind="source", fingerprint=leave)(lambda df, p, ctx: pl.DataFrame({"a": [1]}))
    module.titled = action("demo.titled", "Titled", summary=leave)(lambda df, p, ctx: df)
    registry = Registry()
    registry.load_builtin()
    registry.add_module(module)
    return registry


@pytest.mark.parametrize(
    ("error", "shown"), [(SystemExit("bye"), "SystemExit: bye"), (KeyboardInterrupt(), "KeyboardInterrupt")]
)
def test_plugin_code_besides_run_that_tries_to_end_the_program(project, error, shown):
    """A migrate, summary or fingerprint function that calls sys.exit() or raises
    KeyboardInterrupt fails like other broken code."""
    project.add_step("Orders", "demo.old", {}, version=1)
    project.add_step("Orders", "demo.titled", {})
    engine = Engine(project, _leaving_registry(error))
    assert engine.describe(project.tables[0].steps[-2]) == "Old"
    assert engine.describe(project.tables[0].steps[-1]) == "Titled"
    assert project.tables[0].steps[-2] not in engine.upgrade_steps() and engine.links() == []
    failed = engine.evaluate("Orders").steps[-2]
    assert failed.status == Status.ERROR
    assert failed.error == f"Could not read the step settings: The plugin 'leaving' tried to end the program ({shown})"

    project.add_step(project.add_table("Other"), "demo.source", {})
    assert engine.evaluate("Other").df.to_dicts() == [{"a": 1}]  # without a fingerprint: read every time
    assert not engine.evaluate("Other").steps[0].cached


def test_a_keyboard_interrupt_from_plugin_code_after_cancelling_stops(project):
    """Ctrl+C on the command line sets the cancel event before it interrupts: then a
    KeyboardInterrupt in a migrate, summary or fingerprint function stops the work."""
    project.add_step("Orders", "demo.old", {}, version=1)
    project.add_step("Orders", "demo.titled", {})
    engine = Engine(project, _leaving_registry(KeyboardInterrupt()))
    engine.cancel = threading.Event()
    engine.cancel.set()
    for work in (
        lambda: engine.describe(project.tables[0].steps[-2]),
        lambda: engine.describe(project.tables[0].steps[-1]),
        engine.upgrade_steps,
        engine.links,
    ):
        with pytest.raises(Cancelled):
            work()

    # The step settings and the fingerprint, while calculating
    cancel = threading.Event()

    def ctrl_c(*_):
        cancel.set()
        raise KeyboardInterrupt

    module = types.ModuleType("stopping")
    module.old = action("demo.old2", "Old", version=2, migrate=ctrl_c)(lambda df, p, ctx: df)
    module.source = action("demo.source2", "Source", kind="source", fingerprint=ctrl_c)(lambda df, p, ctx: pl.DataFrame())
    registry = Registry()
    registry.load_builtin()
    registry.add_module(module)
    project.add_step(project.add_table("Old"), "csv.import", {"file": "orders.csv"})
    project.add_step("Old", "demo.old2", {}, version=1)
    project.add_step(project.add_table("New"), "demo.source2", {})
    for table in ("Old", "New"):
        cancel.clear()
        with pytest.raises(Cancelled):
            Engine(project, registry).evaluate(table, cancel=cancel)


def test_after_ctrl_c_all_steps_of_the_stopped_table_are_described(project):
    """The listing after Ctrl+C describes every step of the stopped table: one whose settings
    can't be read (here saved by a newer version) shows its action's name, and the steps after
    it follow."""
    cancel = threading.Event()
    module = types.ModuleType("interrupted")

    @action("demo.ctrl_c", "Ctrl+C")
    def ctrl_c(df, p, ctx):
        cancel.set()
        raise KeyboardInterrupt

    module.ctrl_c = ctrl_c
    registry = Registry()
    registry.load_builtin()
    registry.add_module(module)
    project.add_step("Orders", "demo.ctrl_c", {}, index=1)
    newer = project.add_step("Orders", "rows.sort", {"by": [{"column": "Id"}]}, version=99, index=2)
    engine = Engine(project, registry)
    engine.cancel = cancel
    listed = []

    def done(table_id, result):  # as the command line prints a table
        listed.extend(engine.describe(step) for step in project.table(table_id).steps)

    with pytest.raises(Cancelled):
        engine.run(cancel=cancel, done=done)
    assert listed == ["Import orders.csv", "Ctrl+C", "Sort", "Keep rows where [Amount] > 6", "Calculate Gross", "Export to orders.csv"]
    assert engine.describe(newer) == "Sort"


def test_an_interruption_after_cancelling_stops_the_calculation(project):
    """Ctrl+C on the command line sets the cancel event first, then interrupts the step."""
    cancel = threading.Event()
    module = types.ModuleType("interrupted")

    @action("demo.ctrl_c", "Ctrl+C")
    def ctrl_c(df, p, ctx):
        cancel.set()
        raise KeyboardInterrupt

    module.ctrl_c = ctrl_c
    registry = Registry()
    registry.load_builtin()
    registry.add_module(module)
    project.add_step("Orders", "demo.ctrl_c", {})
    with pytest.raises(Cancelled):
        Engine(project, registry).evaluate("Orders", cancel=cancel)


@pytest.mark.parametrize(
    "error", [ActionError("Formula error: Query interrupted"), duckdb.InterruptException("Query interrupted")]
)
def test_an_error_after_cancelling_stops_the_calculation(project, error):
    """Ctrl+C stops a DuckDB query, which reports it as an error: with the cancel event set,
    that is the stop, also in the last step."""
    cancel = threading.Event()
    module = types.ModuleType("interrupted")

    @action("demo.stopped_query", "Stopped query")
    def stopped_query(df, p, ctx):
        cancel.set()
        raise error

    module.stopped_query = stopped_query
    registry = Registry()
    registry.load_builtin()
    registry.add_module(module)
    project.add_step("Orders", "demo.stopped_query", {})
    with pytest.raises(Cancelled):
        Engine(project, registry).evaluate("Orders", cancel=cancel)
    assert Engine(project, registry).evaluate("Orders").steps[-1].status == Status.ERROR  # not stopping: an error


SLOW = "(SELECT COUNT(*) FROM range(3000000000) t(i) WHERE i % 7 = 8) = 0"  # many seconds


def test_a_formula_that_is_interrupted_stops_the_calculation(project):
    """The cancel event is set while a formula runs, and its DuckDB query is interrupted."""
    cancel = threading.Event()
    module = types.ModuleType("interrupting")

    @action("demo.interrupted_formula", "Interrupted formula")
    def interrupted_formula(df, p, ctx):
        con = expressions._connection()  # this thread's: the one the formula uses
        lock = threading.Lock()
        running = [True]

        def ctrl_c():
            cancel.set()
            while True:  # DuckDB forgets an interrupt that comes before the query starts
                with lock:  # never after the formula: it would stop the next query on this thread
                    if not running[0]:
                        return
                    con.interrupt()
                time.sleep(0.02)

        thread = threading.Thread(target=ctrl_c, daemon=True)
        thread.start()
        try:
            return expressions.filter_rows(df, SLOW)
        finally:
            with lock:
                running[0] = False
            thread.join()

    module.interrupted_formula = interrupted_formula
    registry = Registry()
    registry.load_builtin()
    registry.add_module(module)
    project.add_step("Orders", "demo.interrupted_formula", {})
    started = time.perf_counter()
    with pytest.raises(Cancelled):
        Engine(project, registry).evaluate("Orders", cancel=cancel)
    assert time.perf_counter() - started < 5


def test_stopping_a_calculation_stops_the_formula_that_runs(project, registry):
    """A CancelEvent (the window's Stop, Ctrl+C on the command line) interrupts DuckDB itself:
    the step doesn't have to look at it."""
    project.add_step("Orders", "rows.filter_formula", {"condition": SLOW})
    cancel = CancelEvent()
    threading.Timer(0.3, cancel.set).start()
    started = time.perf_counter()
    with pytest.raises(Cancelled):
        Engine(project, registry).evaluate("Orders", cancel=cancel)
    assert time.perf_counter() - started < 5
    after = Engine(project, registry).evaluate("Orders", until=1)  # the next query on this thread runs
    assert after.ok


def test_a_run_reports_each_table_and_the_one_it_stopped_in(project, tmp_path):
    cancel = threading.Event()
    module = types.ModuleType("interrupted")

    @action("demo.ctrl_c", "Ctrl+C")
    def ctrl_c(df, p, ctx):
        cancel.set()
        raise KeyboardInterrupt

    module.ctrl_c = ctrl_c
    registry = Registry()
    registry.load_builtin()
    registry.add_module(module)
    second = project.add_table("Second")
    project.add_step(second, "table.derive", {"table": "t1"})
    project.add_step(second, "rows.sort", {"by": [{"column": "Id"}]})
    project.add_step(second, "demo.ctrl_c", {})
    project.add_step(second, "csv.export", {"file": "out/second.csv"})
    reported = []
    with pytest.raises(Cancelled):
        Engine(project, registry).run(cancel=cancel, done=lambda table_id, result: reported.append((table_id, result)))
    assert [table_id for table_id, _ in reported] == ["t1", second.id]
    orders, stopped = reported[0][1], reported[1][1]
    assert orders.ok and not orders.stopped and (tmp_path / "out" / "orders.csv").exists()
    assert stopped.stopped and statuses(stopped) == [Status.OK, Status.OK]  # the steps before the stop
    assert not stopped.ok and not stopped.failed and stopped.df is None

    reported.clear()
    results = Engine(project, registry).run(["t1"], done=lambda table_id, result: reported.append((table_id, result)))
    assert reported == list(results.items()) and results["t1"].ok


def test_a_failed_step_has_the_time_it_ran(project, quitting_registry):
    project.add_step("Orders", "demo.slow_failure", {})
    for unexpected in (False, True):
        project.tables[0].steps[-1].params["unexpected"] = unexpected
        failed = Engine(project, quitting_registry).evaluate("Orders").steps[-1]
        assert failed.status == Status.ERROR and failed.seconds >= 0.2
    project.add_step("Orders", "rows.sort", {"by": [{"column": "amount"}]}, index=1)  # doesn't run
    assert Engine(project, quitting_registry).evaluate("Orders").steps[1].seconds == 0


def test_the_cache_keeps_the_last_two_settings_of_a_step(project, registry):
    engine = Engine(project, registry, ResultCache())
    calculate = project.tables[0].steps[2]
    keys = []
    for factor in (2, 3, 4):
        calculate.params["columns"][0]["formula"] = f"[Amount] * {factor}"
        keys.append(engine.evaluate("Orders").steps[2].key)
    assert engine.cache.get(keys[0]) is None  # two edits ago
    assert engine.cache.get(keys[1]) is not None and engine.cache.get(keys[2]) is not None

    calculate.params["columns"][0]["formula"] = "[Amount] * 3"  # undo
    assert engine.evaluate("Orders").steps[2].cached
    calculate.params["columns"][0]["formula"] = "[Amount] * 5"  # a new edit: the one undone is dropped
    engine.evaluate("Orders")
    assert engine.cache.get(keys[2]) is None and engine.cache.get(keys[1]) is not None
    assert engine.evaluate("Orders").steps[0].cached  # the steps before it keep theirs


def test_the_memory_of_freed_tables_goes_back_at_once():
    """Set when the package is imported: polars reads the option when it is loaded."""
    code = "import os, sys; import tafl; print(os.environ['MIMALLOC_PURGE_DELAY'], 'polars' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.split() == ["0", "False"]


def test_forgetting_the_results_of_steps():
    cache = ResultCache()
    df = pl.DataFrame({"a": [1]})
    cache.put("one", df, step="s1")
    cache.put("two", df, step="s1")
    cache.put("shared", df, step="s1")
    cache.put("shared", df, step="s2")
    cache.put("other", df, step="s2")
    cache.forget(["s1", "gone"])
    assert cache.get("one") is None and cache.get("two") is None
    assert cache.get("shared") is df and cache.get("other") is df  # still results of s2
    cache.forget(["s2"])
    assert len(cache) == 0 and cache._bytes == 0


def test_a_result_that_another_step_still_has_stays():
    cache = ResultCache()
    df = pl.DataFrame({"a": [1]})
    cache.put("shared", df, step="s1")
    cache.put("shared", df, step="s2")
    cache.put("k2", df, step="s2")
    cache.put("k3", df, step="s2")
    assert cache.get("shared") is df  # still the result of s1
    cache.put("k4", df, step="s1")
    cache.put("k5", df, step="s1")
    assert cache.get("shared") is None and len(cache) == 4


def test_the_cache_keeps_the_files_an_import_read(tmp_path):
    cache = ResultCache()
    df = pl.DataFrame({"a": [1]})
    read = Imported(tmp_path, (tmp_path / "a.csv", tmp_path / "b.csv"))
    cache.put("k1", df, step="s1", imported=read)
    assert cache.find("k1") == (cache.lookup("k1"), read) and cache.lookup("k1") == (df, None, ())
    cache.put("k1", df, step="s2")  # passed through unchanged: the result keeps its messages and files
    assert cache.find("k1")[1] == read
    cache.put("k1", df, step="s2", messages=[])
    assert cache.find("k1")[1] is None and cache.find("k2") is None


def test_a_lock_that_ctrl_c_left_taken_doesnt_stop_its_thread(project, registry):
    """Ctrl+C can come right after a thread took a lock, before the block that releases it
    begins (CPython looks for it right after ``__enter__``): the command line's thread then
    still lists the parameters of the stopped run and uses the cache, instead of waiting."""
    from tafl.core import Parameter

    project.parameters = [Parameter("Day", "2026-10-01")]
    engine = Engine(project, registry)
    found = []

    def after_ctrl_c() -> None:
        engine._parameter_lock.acquire()  # as Ctrl+C left them
        engine.cache._lock.acquire()
        found.append(engine.parameter_values()["Day"].text)
        engine.cache.put("k", pl.DataFrame({"a": [1]}), step="s")
        found.append(engine.cache.get("k").height)

    thread = threading.Thread(target=after_ctrl_c, daemon=True)
    thread.start()
    thread.join(10)
    assert not thread.is_alive() and found == ["2026-10-01", 1]


def test_the_cache_limit_follows_the_installed_memory(monkeypatch):
    from tafl.core import engine

    assert engine.installed_memory() > 1024**3  # this computer
    monkeypatch.setattr(engine, "installed_memory", lambda: 16 * 1024**3)
    assert ResultCache().max_bytes == 4 * 1024**3
    monkeypatch.setattr(engine, "installed_memory", lambda: 1024**3)
    assert ResultCache().max_bytes == 512 * 1024**2
    monkeypatch.setattr(engine, "installed_memory", lambda: None)
    assert ResultCache().max_bytes == 2 * 1024**3
    assert ResultCache(100).max_bytes == 100


def test_a_protected_engine_calculates_nothing(project, registry, monkeypatch):
    """Protected view: every calculation stops before the first step, so no source is looked at, and
    the formulas of the parameters are not worked out."""
    project.parameters.append(Parameter("Day", "=TODAY()"))
    engine = Engine(project, registry)
    engine.protected = True
    with monkeypatch.context() as stopped:
        stopped.setattr(_Evaluation, "_step", lambda *_arguments: pytest.fail("a step was calculated"))
        stopped.setattr(expressions, "evaluate", lambda *_arguments: pytest.fail("a formula was worked out"))
        twin = engine.snapshot()
        assert twin.protected
        results = [twin.evaluate("Orders"), twin.evaluate("Orders", until=0), *twin.run().values(), *twin.run(mode="preview").values()]
        assert all(result.skipped and not result.steps and not result.ok for result in results)
        assert twin.evaluate_all("Orders") == {}
        assert twin.parameter_values()["Day"] == Failed(NOT_WORKED_OUT)

    engine.protected = False  # trusted: the values are worked out, none of the above was kept
    assert engine.parameter_values()["Day"] != Failed(NOT_WORKED_OUT)
    assert engine.evaluate("Orders").ok


# --- date-times in a period in which Tafl's rules of their time zone are older than its current rules

VANCOUVER = "America/Vancouver"  # -07:00 all year from 2026-11-01 on; Tafl's rules still have its clock changes
VANCOUVER_PERIOD = "(the period from 2026-11-01 09:00:00 to 2027-03-14 10:00:00 in UTC)"


def _vancouver(*moments: dt.datetime) -> pl.Series:
    """Moments given in UTC, in the time zone America/Vancouver."""
    return pl.Series(list(moments), dtype=pl.Datetime("us")).dt.replace_time_zone("UTC").dt.convert_time_zone(VANCOUVER)


@pytest.fixture
def zoned(tmp_path):
    """A project whose tables start from frames of the test (a plugin's import step), its registry,
    and those frames."""
    frames: dict[str, pl.DataFrame] = {}
    module = types.ModuleType("frames")

    @action("demo.frame", "Frame", kind="source", params=[P.Text("name", "Name")])
    def frame(df, p, ctx):
        return frames[p.name]

    module.frame = frame
    registry = Registry()
    registry.load_builtin()
    registry.add_module(module)
    project = Project(name="Zones")
    project.path = tmp_path / "zones.tafl"
    return types.SimpleNamespace(project=project, registry=registry, frames=frames)


def _table(zoned, name: str, data: pl.DataFrame, *steps: tuple[str, dict]):
    zoned.frames[name] = data
    table = zoned.project.add_table(name)
    zoned.project.add_step(table, "demo.frame", {"name": name})
    for action_id, params in steps:
        zoned.project.add_step(table, action_id, params)
    return table


MAIN = pl.DataFrame({"S": _vancouver(dt.datetime(2026, 10, 1, 19), dt.datetime(2027, 4, 1, 19)), "D": [dt.date(2026, 12, 1)] * 2, "g": ["x", "x"]})
NAIVE_KEY = pl.DataFrame({"S": [dt.datetime(2026, 12, 1, 12)]})  # a local time: 20:00 in UTC by Tafl's rules (by the current ones 19:00)
DATE_KEY = pl.DataFrame({"S": [dt.date(2026, 12, 1)]})  # midnight there: 08:00 in UTC by Tafl's rules (07:00)


@pytest.mark.parametrize(
    ("action_id", "params", "other", "column", "example"),
    [
        ("table.merge", {"other": "Other", "match": [{"column": "S", "other_column": "S"}], "how": "full"}, NAIVE_KEY, "S", "1 value is in such a period, e.g. 2026-12-01 20:00:00"),
        ("table.merge", {"other": "Other", "match": [{"column": "S", "other_column": "S"}], "how": "full"}, DATE_KEY, "S", "1 value is in such a period, e.g. 2026-12-01 08:00:00"),
        ("table.append", {"tables": ["Other"], "columns": "all"}, DATE_KEY, "S", "1 value is in such a period, e.g. 2026-12-01 08:00:00"),
        ("reshape.unpivot", {"mode": "these", "columns": ["S", "D"], "name": "Column", "value": "Value", "drop_empty": False}, None, "Value", "2 values are in such a period, e.g. 2026-12-01 08:00:00"),
        ("calc.aggregate", {"group_by": [], "calculations": [{"function": "mean", "column": "S", "name": "S"}]}, None, "S", "1 value is in such a period, e.g. 2026-12-31 19:00:00"),
        ("calc.aggregate", {"group_by": ["g"], "calculations": [{"function": "median", "column": "S", "name": "^a.*$"}]}, None, "^a.*$", "1 value is in such a period, e.g. 2026-12-31 19:00:00"),
        ("reshape.pivot", {"rows": [], "column": "g", "value": "S", "function": "mean", "order": "sorted"}, None, "x", "1 value is in such a period, e.g. 2026-12-31 19:00:00"),
    ],
    ids=["merge a local time", "merge a date", "append a date", "unpivot a date", "average", "median", "pivot average"],
)
def test_a_step_that_puts_a_date_time_into_a_period_of_older_rules_stops(zoned, action_id, params, other, column, example):
    """Merge, Append and Unpivot put another table's or column's values into a column of the time
    zone, as its local times by Tafl's older rules; Average and Median calculate new moments. The
    engine looks at the data of every step that ran. The advice works: with the column changed to
    Date and time before the step (in this table: the other one has none), the step runs. Merge
    has an advice of its own (see the next test)."""
    if other is not None:
        _table(zoned, "Other", other)
    table = _table(zoned, "Main", MAIN, (action_id, params))
    result = Engine(zoned.project, zoned.registry).evaluate("Main")
    assert [step.status for step in result.steps] == [Status.OK, Status.ERROR]
    advice = ranges.ZONE_MERGE if action_id == "table.merge" else ranges.ZONE_RESULT
    assert result.steps[1].error == (
        f"Column “{column}”: Tafl's rules of the time zone America/Vancouver are older than its current rules, and give "
        f"other local times in some periods. {example} in UTC {VANCOUVER_PERIOD}. {advice}"
    )
    zoned.project.add_step(table, "columns.change_type", {"columns": [{"column": "S", "type": "datetime"}]}, index=1)
    assert Engine(zoned.project, zoned.registry).evaluate("Main").ok


THIS_KEY = pl.DataFrame({"K": _vancouver(dt.datetime(2026, 7, 1, 19)), "a": [1]})  # 12:00 there
UTC_ROWS = [(dt.datetime(2026, 7, 1, 19), 1, 2), (dt.datetime(2026, 12, 1, 20), None, 3)]  # the moments, in UTC


@pytest.mark.parametrize(
    ("other", "follow", "right"),
    [
        ([dt.datetime(2026, 7, 1, 12), dt.datetime(2026, 12, 1, 12)], "change", [(dt.datetime(2026, 7, 1, 12), 1, 2), (dt.datetime(2026, 12, 1, 12), None, 3)]),
        ([dt.date(2026, 7, 1), dt.date(2026, 12, 1)], "change", [(dt.datetime(2026, 7, 1, 12), 1, None), (dt.datetime(2026, 7, 1), None, 2), (dt.datetime(2026, 12, 1), None, 3)]),
        (pl.Series([dt.datetime(2026, 7, 1, 19), dt.datetime(2026, 12, 1, 20)]).dt.replace_time_zone("UTC"), "utc", UTC_ROWS),
        (pl.Series([dt.datetime(2026, 7, 1, 19), dt.datetime(2026, 12, 1, 20)]).dt.replace_time_zone("UTC").dt.convert_time_zone("America/Los_Angeles"), "utc", UTC_ROWS),
    ],
    ids=["no time zone", "dates", "UTC", "another time zone"],
)
def test_merges_advice_gives_the_right_rows_when_it_is_followed(zoned, other, follow, right):
    """A full join gives the rows of the other table this key's time zone. A key without a time zone,
    and dates, are compared with this key's local times: with this key changed to Date and time,
    Merge compares local times. Two time zones are compared in UTC: with this key in UTC in its
    source (here the plugin's frame), the moments. The other way round no rows would match that
    should (a local time compared with a time in UTC). The rows: each key's local time or moment
    by the current rules (the other table's 12:00 in winter is 20:00 in UTC there)."""
    _table(zoned, "Other", pl.DataFrame({"K": other, "b": [2, 3]}))
    merge = ("table.merge", {"other": "Other", "match": [{"column": "K", "other_column": "K"}], "how": "full"})
    table = _table(zoned, "Main", THIS_KEY, merge)
    result = Engine(zoned.project, zoned.registry).evaluate("Main")
    assert result.steps[1].error.startswith("Column “K”: ") and result.steps[1].error.endswith(f"{VANCOUVER_PERIOD}. {ranges.ZONE_MERGE}")
    if follow == "change":
        zoned.project.add_step(table, "columns.change_type", {"columns": [{"column": "K", "type": "datetime"}]}, index=1)
    else:
        zoned.frames["Main"] = THIS_KEY.with_columns(pl.col("K").dt.convert_time_zone("UTC"))
    out = Engine(zoned.project, zoned.registry).evaluate("Main").df
    if follow == "utc":
        assert out.schema["K"] == pl.Datetime("us", "UTC")
        out = out.with_columns(pl.col("K").dt.replace_time_zone(None))
    assert out.rows() == right


def test_the_data_of_an_import_step_or_a_plugins_step_in_such_a_period_stops(zoned, tmp_path):
    """The message of a built-in import is about its file; that of another first step (a plugin's
    source here) about its database or plugin; a later step's about the steps before it. Also the
    data of a step that skips the rest of the table, and such date-times in a list."""
    module = types.ModuleType("winter")

    @action("demo.winter", "Winter")
    def winter(df, p, ctx):
        return df.with_columns(_vancouver(dt.datetime(2026, 12, 1, 20), dt.datetime(2026, 7, 1, 19)).alias("S"))

    @action("demo.winter_and_stop", "Winter and the rest skipped")
    def winter_and_stop(df, p, ctx):
        raise SkipRest("Nothing more to do", winter(df, p, ctx))

    @action("demo.winter_list", "Winter in a list")
    def winter_list(df, p, ctx):
        return df.with_columns(pl.Series("S", [_vancouver(dt.datetime(2026, 7, 1, 19)), _vancouver(dt.datetime(2026, 12, 1, 20))]))

    module.winter, module.winter_and_stop, module.winter_list = winter, winter_and_stop, winter_list
    zoned.registry.add_module(module)
    summer = pl.DataFrame({"S": _vancouver(dt.datetime(2026, 7, 1, 19), dt.datetime(2027, 7, 1, 19))})
    winter_data = pl.DataFrame({"S": _vancouver(dt.datetime(2026, 7, 1, 19), dt.datetime(2026, 12, 1, 20))})
    _table(zoned, "Import", winter_data)
    _table(zoned, "Plugin", summer, ("demo.winter", {}))
    _table(zoned, "Skipped", summer, ("demo.winter_and_stop", {}))
    _table(zoned, "List", summer, ("demo.winter_list", {}))
    for name, data in (("File", winter_data), ("File list", pl.DataFrame({"S": [None, winter_data["S"]]}))):
        data.write_parquet(tmp_path / f"{name}.parquet")
        zoned.project.add_step(zoned.project.add_table(name), "parquet.import", {"source": "file", "file": str(tmp_path / f"{name}.parquet")})
    engine = Engine(zoned.project, zoned.registry)
    stop = "1 value is in such a period, e.g. 2026-12-01 20:00:00 in UTC"
    for name, advice in (("Import", ranges.ZONE_SOURCE), ("File", ranges.ZONE_FILE), ("File list", ranges.ZONE_FILE)):
        imported = engine.evaluate(name).steps[0]
        assert imported.status == Status.ERROR and stop in imported.error and imported.error.endswith(f". {advice}"), name
    for name in ("Plugin", "Skipped", "List"):
        step = engine.evaluate(name).steps[1]
        assert step.status == Status.ERROR and stop in step.error and step.error.endswith(f". {ranges.ZONE_RESULT}")


def test_the_check_of_the_time_zones_skips_a_cached_step_and_a_table_passed_through(zoned, monkeypatch, tmp_path):
    """A cached result was looked at when it was made; an export passes the table through unchanged."""
    looked: list[list[str]] = []
    check = ranges.check_zones
    monkeypatch.setattr(ranges, "check_zones", lambda df, advice: (looked.append(df.columns), check(df, advice)))
    summer = pl.DataFrame({"S": _vancouver(dt.datetime(2026, 7, 1, 19), dt.datetime(2027, 7, 1, 19)), "N": [1, 2]})
    _table(zoned, "Main", summer, ("rows.sort", {"by": [{"column": "N", "order": "desc"}]}), ("csv.export", {"file": str(tmp_path / "out.csv")}))
    engine = Engine(zoned.project, zoned.registry)
    assert engine.evaluate("Main").ok and len(looked) == 2  # the import and Sort; the export is skipped in a preview
    assert engine.evaluate("Main").ok and len(looked) == 2  # both cached
    assert engine.run()["t1"].ok and len(looked) == 4  # a run calculates again; the export passes the table through
    assert (tmp_path / "out.csv").exists()
