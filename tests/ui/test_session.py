import json
import re
import tempfile
from pathlib import Path

import pytest

from tafl.core import Connection, Engine, Parameter, Project, ProjectError, Status


def test_open_select_and_calculate(qtbot, settle, session, demo):
    session.open_project(demo)
    settle(session)
    assert session.table.name == "Customers" and session.result.ok
    session.select_table(session.project.table("Orders").id)
    settle(session)
    assert session.result.df.height == 156
    assert "t1" in session.results  # Customers, used by the merge, is known too
    assert session.input_columns(session.table.steps[3]) == ["OrderNo", "CustomerNo", "Date", "Net", "Status"]


def test_add_edit_undo_redo(qtbot, settle, session, demo, registry):
    session.open_project(demo)
    session.select_table(session.project.table("Orders").id)
    session.select_step(session.table.steps[2].id)
    step = session.add_step(registry.actions["rows.sort"])
    assert session.table.steps[3] is step and session.step is step
    assert step.params["by"] == [{"column": "", "order": "asc"}]  # a list that needs a row starts with one
    session.set_params(step.id, {"by": [{"column": "Net", "order": "desc"}]})
    settle(session)
    net = session.step_result(step).df["Net"].to_list()
    assert net == sorted(net, reverse=True)

    session.undo()
    assert session.find_step(step.id)[1].params["by"] == [{"column": "", "order": "asc"}]
    session.undo()
    assert step.id not in [s.id for s in session.table.steps]
    session.redo()
    session.redo()
    assert session.find_step(step.id)[1].params["by"][0]["column"] == "Net"
    assert session.dirty


def test_errors_reach_the_step_result(qtbot, settle, session, demo, registry):
    session.open_project(demo)
    session.select_table(session.project.table("Orders").id)
    step = session.add_step(registry.actions["rows.sort"])
    settle(session)
    result = session.step_result(step)
    assert result.status == Status.ERROR and "Sort by, row 1 – Column: required" in result.error


def test_new_table_is_named_after_its_file(qtbot, settle, session, registry, tmp_path):
    csv = tmp_path / "sales 2026.csv"
    csv.write_text("a;b\n1;2\n", encoding="utf-8")
    table = session.add_table(registry.actions["csv.import"])
    assert table.name == "Table 1"
    session.set_params(table.steps[0].id, {"file": str(csv)})
    assert table.name == "sales 2026"
    settle(session)
    assert session.result.df.columns == ["a", "b"]

    lake = tmp_path / "daily exports"
    lake.mkdir()
    (lake / "2026-01-01.csv").write_text("a;b\n3;4\n", encoding="utf-8")
    folder = session.add_table(registry.actions["csv.import"])
    session.set_params(folder.steps[0].id, {"source": "folder", "folder": str(lake)})
    assert folder.name == "daily exports"  # a folder import is named after the folder
    settle(session)
    assert session.result.df.columns == ["File", "a", "b"]


def test_saving_elsewhere_keeps_file_paths_working(qtbot, settle, session, demo, tmp_path):
    session.open_project(demo)
    session.save_project(tmp_path / "elsewhere" / "copy.tafl")
    first = session.project.tables[0].steps[0]
    assert Path(first.params["file"]).is_absolute()  # the data is outside the new folder
    session.save_project(demo)  # back next to the data: relative again
    assert first.params["file"] == "data/customers.xlsx"
    assert not session.dirty


def test_saving_into_a_folder_without_permission(qtbot, settle, session, demo, tmp_path, monkeypatch):
    session.open_project(demo)
    first = session.project.tables[0].steps[0]
    session.set_note(first.id, "checked")  # an undo step: its paths stay as they were too

    def denied(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(tempfile, "mkstemp", denied)
    folder = tmp_path / "denied"
    with pytest.raises(ProjectError, match=f"^No permission to save in {re.escape(str(folder))}: save the project in another folder$"):
        session.save_project(folder / "copy.tafl")
    assert first.params["file"] == "data/customers.xlsx"  # not saved: the paths are as they were
    assert session.project.path == demo.resolve()
    session.undo()
    assert session.find_step(first.id)[1].params["file"] == "data/customers.xlsx"


def test_undo_and_redo_after_saving_elsewhere_keep_file_paths_working(session, registry, tmp_path):
    """The undo and redo steps get the paths of the new folder too. Before, undoing an edit of a
    path made before saving brought back a path relative to the old folder, which then pointed
    into the new one."""
    project = Project(name="x")
    project.add_connection("shop", "sqlite", file="data/shop.db")
    step = project.add_step(project.add_table("Orders"), registry.actions["csv.import"], {"file": "data/orders.csv"})
    project.save(tmp_path / "here" / "x.tafl")
    session.open_project(tmp_path / "here" / "x.tafl")
    session.set_params(step.id, {"file": "data/orders 2.csv"})
    session.set_connections([Connection("shop", "sqlite", {"file": "data/shop 2.db"})])
    session.set_note(step.id, "checked")  # its undo step shares the settings with the edit before
    session.undo()  # the note is a redo step now
    session.save_project(tmp_path / "x.tafl")  # one folder up: the paths start with here/

    def paths() -> tuple[str, str]:
        return session.find_step(step.id)[1].params["file"], session.project.connections[0].settings["file"]

    assert paths() == ("here/data/orders 2.csv", "here/data/shop 2.db")
    session.redo()
    assert session.find_step(step.id)[1].note == "checked" and paths() == ("here/data/orders 2.csv", "here/data/shop 2.db")
    session.undo()
    session.undo()
    assert paths() == ("here/data/orders 2.csv", "here/data/shop.db")
    session.undo()
    assert paths() == ("here/data/orders.csv", "here/data/shop.db")
    session.redo()
    session.redo()
    assert paths() == ("here/data/orders 2.csv", "here/data/shop 2.db")


def test_saving_elsewhere_keeps_paths_that_start_with_a_parameter(session, registry, tmp_path):
    """{Folder}\\orders.csv may stand for any folder: it stays as it is. A parameter later in a
    relative path is part of a file name: the path is kept working as any other."""
    project = Project(name="x", parameters=[Parameter("Folder", "D:\\Data"), Parameter("Day", "2026-10-01")])
    project.add_connection("shop", "sqlite", file="{Folder}\\shop.db")
    table = project.add_table("Orders")
    project.add_step(table, registry.actions["csv.import"], {"file": "{Folder}\\orders.csv"})
    daily = project.add_table("Daily")
    project.add_step(daily, registry.actions["csv.import"], {"file": "data\\{Day}.csv"})
    project.save(tmp_path / "here" / "x.tafl")
    session.open_project(tmp_path / "here" / "x.tafl")
    session.save_project(tmp_path / "elsewhere" / "x.tafl")
    assert session.project.tables[0].steps[0].params["file"] == "{Folder}\\orders.csv"
    assert session.project.connections[0].settings["file"] == "{Folder}\\shop.db"
    moved = session.project.tables[1].steps[0].params["file"]
    assert Path(moved).resolve() == (tmp_path / "here" / "data" / "{Day}.csv").resolve()  # outside the new folder: the full path
    session.save_project(tmp_path / "here" / "x.tafl")  # back: relative again
    assert session.project.tables[1].steps[0].params["file"] == "data/{Day}.csv"
    assert session.project.tables[0].steps[0].params["file"] == "{Folder}\\orders.csv"


def test_parameter_values_stay_until_a_reload(session, settle, demo):
    """The checks of formulas use the values of the calculation: worked out again when the
    parameters change and on Reload data, not with every edit (=RANDOM() stays the same)."""
    session.open_project(demo)
    session.set_parameters([Parameter("R", "=RANDOM()")])
    first = session.parameter_values()["R"]
    session.set_note(session.project.tables[0].steps[0].id, "An edit")
    settle(session)
    assert session.parameter_values()["R"] == first == session.engine.snapshot().parameter_values()["R"]
    session.reload_sources()
    second = session.parameter_values()["R"]
    assert second != first
    session.set_parameters([Parameter("R", "=RANDOM()"), Parameter("S", "1")])
    assert session.parameter_values()["R"] not in (first, second)
    session.undo()
    assert session.parameter_values()["R"] == second  # the same parameters as before: the same values


def test_calculating_all_tables_goes_on_after_a_selection_or_an_edit(qtbot, settle, session, demo):
    """calculate_all (the Find panel's Problems filter in the tables view): the selected table is
    calculated first, then the others, until every table has a result. Before, a selection or an
    edit while it calculated stopped it for good."""

    def calculated() -> set[str]:
        settle(session)
        return set(session.results) & {t.id for t in session.project.tables}

    session.open_project(demo)
    customers, orders, revenue = (t.id for t in session.project.tables)
    assert calculated() == {customers}
    session.calculate_all()
    session.select_table(orders)  # the selected table first: it stops the others for a while
    assert calculated() == {customers, orders, revenue}

    session.open_project(demo)  # another project: only the selected table again
    session.select_table(orders)
    assert calculated() == {customers, orders}
    session.calculate_all()
    session.set_note(session.project.tables[0].steps[0].id, "An edit")
    session.calculate_now()  # what the edit starts a moment later
    assert calculated() == {customers, orders, revenue}

    session.open_project(demo)
    session.calculate_all()
    session.calculate_all(False)  # the filter is turned off again
    session.select_table(orders)
    assert calculated() == {customers, orders}


def test_calculating_all_tables_stops_after_an_unexpected_error(qtbot, settle, session, demo, monkeypatch):
    """An unexpected error while all tables are calculated is shown once, not again after every
    selection."""
    session.open_project(demo)
    settle(session)
    errors = []
    session.error.connect(errors.append)
    monkeypatch.setattr(Engine, "run", lambda self, *args, **kwargs: 1 / 0)
    session.calculate_all()
    settle(session)
    for table in session.project.tables[1:]:
        session.select_table(table.id)
        settle(session)
    assert len(errors) == 1 and "ZeroDivisionError" in errors[0]


def test_run_project_writes_exports_and_previews_reuse_it(qtbot, settle, session, demo):
    session.open_project(demo)
    settle(session)
    with qtbot.waitSignal(session.run_finished, timeout=30_000) as finished:
        session.run_project()
    assert all(r.ok for r in finished.args[0].values())
    assert (demo.parent / "output" / "revenue.xlsx").exists()
    settle(session)
    assert session.result.steps[0].cached


def test_renaming_a_connection_updates_its_steps(session, registry, tmp_path):
    project = Project(name="x")
    project.add_connection("db", "sqlite", file="data.db")
    table = project.add_table("T")
    step = project.add_step(table, registry.actions["db.import"], {"connection": "db", "table": "t"})
    project.save(tmp_path / "x.tafl")
    session.open_project(tmp_path / "x.tafl")
    session.set_connections([Connection("main", "sqlite", {"file": "data.db"})], {"db": "main"})
    assert session.find_step(step.id)[1].params["connection"] == "main"
    session.find_step(step.id)[1].params["connection"] = ["main"]  # a file written by hand
    session.set_connections([Connection("db", "sqlite", {"file": "data.db"})], {"main": "db"})
    assert session.find_step(step.id)[1].params["connection"] == ["main"] and session.dirty


def test_undo_of_a_connection_rename_brings_back_the_old_name_in_the_steps(session, registry, tmp_path):
    project = Project(name="x")
    project.add_connection("Old", "sqlite", file="data.db")
    table = project.add_table("T")
    step = project.add_step(table, registry.actions["db.import"], {"connection": "Old", "table": "t"})
    project.save(tmp_path / "x.tafl")
    session.open_project(tmp_path / "x.tafl")
    session.set_connections([Connection("New", "sqlite", {"file": "data.db"})], renames={"Old": "New"})
    assert session.find_step(step.id)[1].params["connection"] == "New"
    session.undo()
    assert [c.name for c in session.project.connections] == ["Old"]
    assert session.find_step(step.id)[1].params["connection"] == "Old"
    session.redo()
    assert [c.name for c in session.project.connections] == ["New"]
    assert session.find_step(step.id)[1].params["connection"] == "New"
    session.undo()
    assert session.find_step(step.id)[1].params["connection"] == "Old"


def test_the_input_of_a_step_waits_for_new_results(qtbot, settle, session, demo):
    """After a step is moved, the old results don't show what goes into the steps after it."""
    session.open_project(demo)
    session.select_table(session.project.table("Orders").id)
    settle(session)
    calculate, numbering = session.table.steps[5], session.table.steps[6]
    assert "Gross" not in session.input_columns(calculate)
    session.move_step(numbering.id, 5)  # now before Calculate columns
    assert session.input_frame(calculate) is None  # not the old output of the numbering step
    assert session.input_problem(calculate).startswith("The steps before this one are still being calculated")
    settle(session)
    assert session.input_columns(calculate)[-1] == "Order of customer" and "Gross" not in session.input_columns(calculate)


def test_why_a_step_has_no_input(qtbot, settle, session, demo):
    session.open_project(demo)
    orders = session.project.table("Orders")
    session.select_table(orders.id)
    settle(session)
    assert session.input_problem(orders.steps[0]).startswith("This is the first step")
    session.set_table_enabled([orders.id], False)
    settle(session)
    assert session.input_frame(orders.steps[5]) is None
    assert session.input_problem(orders.steps[5]) == "“Orders” is turned off, so it isn't calculated. Turn it on to see a preview."


def test_a_circle_that_uses_a_table_that_is_off_shows_skipped_whichever_table_is_selected(session, settle, tmp_path):
    """A imports and appends B, B starts from A and appends C, which is off: both are skipped. The
    selected table is calculated first."""
    actions = session.registry.actions
    (tmp_path / "a.csv").write_text("A\n1\n", encoding="utf-8")
    project = Project()
    a, b, c = (project.add_table(name) for name in ("A", "B", "C"))
    project.add_step(a, actions["csv.import"], {"file": "a.csv"})
    project.add_step(b, actions["table.derive"], {"table": a.id})
    project.add_step(c, actions["csv.import"], {"file": "a.csv"})
    project.add_step(b, actions["table.append"], {"tables": [c.id]})
    project.add_step(a, actions["table.append"], {"tables": [b.id]})
    session.open_project(project.save(tmp_path / "circle.tafl"), trusted=True)
    session.calculate_all(True)
    settle(session)
    session.calculate_all(False)
    session.set_table_enabled([c.id], False)  # right-click C: Turn table off
    settle(session)
    for table in (a, b, a):
        session.select_table(table.id)
        settle(session)
        assert [session.table_status(t.id) for t in (a, b)] == ["skipped", "skipped"]
    assert session.results[a.id].skipped == "uses “B”, which is skipped"
    assert session.results[b.id].skipped == "uses “C”, which is turned off"


def _with_odd_values(tmp_path) -> Path:
    """Orders (its filter step stored "enabled": "maybe") and Summary, which is off, as files store them."""
    (tmp_path / "orders.csv").write_text("Id;N\n1;5\n2;50\n", encoding="utf-8")
    steps = [
        {"id": "s1", "action": "csv.import", "version": 3, "params": {"file": "orders.csv", "delimiter": ";"}},
        {"id": "s2", "action": "rows.filter_formula", "version": 1, "params": {"condition": "[N] > 6"}, "enabled": "maybe"},
    ]
    tables = [
        {"id": "t1", "name": "Orders", "enabled": "maybe", "steps": steps},
        {"id": "t2", "name": "Summary", "enabled": False, "steps": [{"id": "s3", "action": "table.derive", "version": 1, "params": {"table": "t1"}}]},
    ]
    path = tmp_path / "odd.tafl"
    path.write_text(json.dumps({"format": "tafl-project", "format_version": 1, "name": "odd", "tables": tables}), encoding="utf-8")
    return path


def test_turning_on_a_table_stored_neither_on_nor_off_calculates_it_again(qtbot, settle, session, tmp_path):
    """Turn on for a selection of it and a table that is off: both are on, with a real true, and
    the table that had stopped with its message is calculated again."""
    session.open_project(_with_odd_values(tmp_path), trusted=True)
    session.find_step("s2")[1].stored_enabled = None  # the table's own value only
    third = session.add_table(session.registry.actions["csv.import"], name="Third")
    session.set_params(third.steps[0].id, {"file": str(tmp_path / "orders.csv"), "delimiter": ";"})
    session.select_table("t1")
    settle(session)
    assert session.result.first_error == 'Table is on: "maybe" is not true or false'
    session.select_table(third.id)  # a table that doesn't use it: it is calculated again as one that changed
    settle(session)
    session.set_table_enabled(["t1", "t2"], True)
    settle(session)
    assert [(t.enabled, t.stored_enabled) for t in session.project.tables[:2]] == [(True, None), (True, None)]
    assert session.results["t1"].ok and session.results["t1"].df.height == 1


def test_a_copy_of_a_step_stored_neither_on_nor_off_stops_too(qtbot, settle, session, tmp_path):
    """No guess in the copy either: it keeps the stored value, as a copy of a step that is off is off."""
    session.open_project(_with_odd_values(tmp_path), trusted=True)
    session.set_table_enabled(["t1"], True)
    copy_ = session.duplicate_step("s2")
    session.set_enabled("s2", True)  # the original switched on: a real true, and it runs
    settle(session)
    assert copy_.stored_enabled == "maybe" and session.step_result(session.find_step("s2")[1]).status == Status.OK
    assert session.step_result(copy_).error == 'Step is on: "maybe" is not true or false'
    session.set_enabled(copy_.id, True)
    settle(session)
    assert (copy_.enabled, copy_.stored_enabled) == (True, None) and session.result.ok


@pytest.mark.parametrize("first_name", ["t2", "T2"])
def test_no_rename_gives_two_tables_one_name(session, tmp_path, first_name):
    """A table may take its own id as its name ("t2"), but not while another table is named "t2" or
    "T2": the rename found the table itself by its id, and the saved file didn't open again (two
    tables of one name). A name of another table in any case, or another table's id, is refused."""
    project = Project()
    project.add_table("Orders")  # t1
    path = project.save(tmp_path / "mine.tafl")
    session.open_project(path, trusted=True)
    session.rename_table("t1", first_name)  # there is no table t2 yet
    copy_ = session.duplicate_table("t1")  # the copy gets the id t2
    assert copy_.id == "t2" and copy_.name == f"{first_name} (copy)"
    for name in ("t2", "T2", "t1"):
        with pytest.raises(ValueError, match=f"^A table named '{name}' already exists$"):
            session.rename_table("t2", name)
    session.rename_table("t1", "t1")  # its own id, and no other table has that name
    session.rename_table("t2", first_name.swapcase())  # the name t1 had, in other case
    session.save_project(path)
    assert [t.name for t in Project.load(path).tables] == ["t1", first_name.swapcase()]


def test_every_new_name_of_a_table_is_free_in_any_case(session, registry, tmp_path):
    """Duplicate, a table derived from another, a sheet's table and a table named after its file
    take a name that no table has in any case, nor as its id."""
    (tmp_path / "ORDERS.csv").write_text("A\n1\n", encoding="utf-8")
    (tmp_path / "t3.csv").write_text("A\n1\n", encoding="utf-8")
    project = Project()
    project.add_table("Orders")  # t1
    project.add_table("orders (COPY)")  # t2
    path = project.save(tmp_path / "names.tafl")
    session.open_project(path, trusted=True)
    copy_ = session.duplicate_table("t1")
    derived = session.add_derived_table("t1")
    sheet = session.add_sheet_table(tmp_path / "ORDERS.csv", ".csv")
    named = session.add_table(registry.actions["csv.import"])
    session.set_params(named.steps[0].id, {**named.steps[0].params, "file": "ORDERS.csv"})
    other = session.add_table(registry.actions["csv.import"])
    session.set_params(other.steps[0].id, {**other.steps[0].params, "file": "t3.csv"})
    names = [t.name for t in session.project.tables]
    assert copy_.name == "Orders (copy) 1" and sheet.name == "ORDERS 1" and named.name.startswith("Table ")
    assert other.name.startswith("Table ") and derived.name == "Orders (derived)"
    assert len({name.lower() for name in names}) == len(names)
    session.save_project(path)
    assert len(Project.load(path).tables) == len(names)
