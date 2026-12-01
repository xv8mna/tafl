"""Values outside Tafl's ranges in the window: the stop message of an import offers to cut them."""

import datetime as dt

import polars as pl
import pytest

from tafl.core import Project, Status


def _project(tmp_path):
    days = pl.Series("Due", [0, 2_932_897, None], dtype=pl.Int32).cast(pl.Date)  # 1970-01-01, 10000-01-01
    pl.DataFrame([days]).write_parquet(tmp_path / "far.parquet")
    project = Project(name="Far")
    table = project.add_table("Due dates")
    project.add_step(table, "parquet.import", {"file": "far.parquet"}, version=3)
    project.add_step(table, "rows.sort", {"by": [{"column": "Due", "order": "asc"}]})
    return project.save(tmp_path / "far.tafl")


def test_the_stop_message_offers_to_cut_and_undo_takes_it_back(window, session, settle, tmp_path):
    window.open_path(_project(tmp_path))
    table = session.project.tables[0]
    session.select_table(table.id)
    session.select_step(table.steps[0].id)
    settle(session)
    panel = window.settings_panel
    assert session.step_result(session.step).status == Status.ERROR
    assert panel.error.text().startswith("Column “Due”: 1 value is outside the dates that Tafl takes in")
    assert not panel.remedy_button.isHidden() and panel.remedy_button.text() == "Cut them to the limit"
    panel.remedy_button.click()  # one undo step
    settle(session)
    assert table.steps[0].params["outside"] == "cut"
    assert panel.error.isHidden() and panel.remedy_button.isHidden()
    assert panel.warning.text() == "1 value of [Due] was cut to 9999-12-31"
    assert session.result.df["Due"].to_list() == [dt.date(1970, 1, 1), dt.date(9999, 12, 31), None]
    assert panel.form.values()["outside"] == "cut"  # the step's settings show the choice
    session.undo()
    settle(session)
    table = session.project.tables[0]  # as it was before the cut
    assert "outside" not in table.steps[0].params and not panel.remedy_button.isHidden()
    session.select_step(table.steps[1].id)  # a step after it: blocked, no button
    settle(session)
    assert panel.remedy_button.isHidden()


def test_errors_without_a_way_on_show_no_button(window, session, settle, tmp_path):
    pl.DataFrame({"A\x00B": [1]}).write_parquet(tmp_path / "names.parquet")
    project = Project(name="Names")
    table = project.add_table("Names")
    project.add_step(table, "parquet.import", {"file": "names.parquet"}, version=3)
    window.open_path(project.save(tmp_path / "names.tafl"))
    session.select_table(session.project.tables[0].id)
    session.select_step(session.project.tables[0].steps[0].id)
    settle(session)
    panel = window.settings_panel
    assert "control character U+0000" in panel.error.text() and panel.remedy_button.isHidden()


def test_a_table_name_has_at_most_1000_characters(window, session, settle, demo):
    """A longer one would make a project file that doesn't open again."""
    window.open_path(demo)
    table = session.project.tables[0]
    session.rename_table(table.id, "N" * 1000)
    assert session.project.tables[0].name == "N" * 1000
    with pytest.raises(ValueError, match=r"A table's name can have at most 1,000 characters \(this one has 1,001\)"):
        session.rename_table(table.id, "N" * 1001)
    session.undo()


def test_a_group_name_has_at_most_1000_characters(window, session, settle, demo):
    """Typed in the window, as a table's: before, saving the project refused it."""
    window.open_path(demo)
    table = session.project.tables[0]
    group = session.add_group("G" * 1000, [table.id])
    assert group.name == "G" * 1000
    with pytest.raises(ValueError, match=r"A group's name can have at most 1,000 characters \(this one has 1,001\)"):
        session.rename_group(group.id, "G" * 1001)
    with pytest.raises(ValueError, match=r"A group's name can have at most 1,000 characters"):
        session.add_group("H" * 1001, [])
    assert session.project.group(group.id).name == "G" * 1000 and len(session.project.groups) == 1


def test_a_connection_name_has_at_most_1000_characters(session, qtbot, monkeypatch):
    """Typed in the dialog of connections, as a table's: before, saving the project refused it."""
    from tafl.core import Connection
    from tafl.ui import connections_dialog

    told = []
    monkeypatch.setattr(connections_dialog, "message_box", lambda parent, title, text: told.append(text))
    session.project.connections = [Connection("db", "sqlite", {"file": "a.db"})]
    dialog = connections_dialog.ConnectionsDialog(session)
    qtbot.addWidget(dialog)
    dialog.list.setCurrentRow(0)
    dialog.name.setText("c" * 1001)
    dialog._accept()
    assert told == ["A connection's name can have at most 1,000 characters (one has 1,001)."]
    assert [c.name for c in session.project.connections] == ["db"]
    dialog.name.setText("c" * 1000)
    dialog._accept()
    assert [c.name for c in session.project.connections] == ["c" * 1000]
