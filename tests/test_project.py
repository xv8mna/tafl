import hashlib
import json
import math
import re
import stat
import tempfile
import time
from pathlib import Path

import pytest

from tafl.core import Project, ProjectError, Table


def sample_project() -> Project:
    project = Project(name="Sales")
    project.add_connection("local", "sqlserver", server=r".\SQLEXPRESS", database="Sales")
    orders = project.add_table("Orders")
    project.add_step(orders, "csv.import", {"file": "orders.csv"})
    sort = project.add_step(orders, "rows.sort", {"by": [{"column": "Date", "order": "desc"}]})
    sort.enabled = False
    sort.note = "check later"
    summary = project.add_table("Summary")
    project.add_step(summary, "table.derive", {"table": orders.id})
    return project


def test_save_and_load_round_trip(tmp_path):
    project = sample_project()
    path = project.save(tmp_path / "sales.tafl")
    loaded = Project.load(path)
    assert loaded.to_dict() == project.to_dict()
    assert loaded.directory == tmp_path.resolve()
    assert [p.name for p in tmp_path.iterdir()] == ["sales.tafl"]  # no temp files left


def test_plain_messages_when_the_project_cant_be_saved(tmp_path, monkeypatch):
    project = sample_project()
    path = project.save(tmp_path / "sales.tafl")
    path.chmod(stat.S_IREAD)
    try:
        with pytest.raises(ProjectError, match=r"^sales.tafl is read-only, so it can't be saved$"):
            project.save(path)
    finally:
        path.chmod(stat.S_IREAD | stat.S_IWRITE)
    assert [p.name for p in tmp_path.iterdir()] == ["sales.tafl"]

    def denied(*args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(tempfile, "mkstemp", denied)
    with pytest.raises(ProjectError, match=r"^No permission to save in .*sub: save the project in another folder$"):
        project.save(tmp_path / "sub" / "sales.tafl")


def long_paths(folder, name: str) -> None:
    """Skips the test on a computer that can't have a file ``name`` in ``folder`` (a path of more
    than 260 characters needs Windows' long paths)."""
    try:
        (folder / name).write_bytes(b"")
    except OSError:
        pytest.skip("this computer has no long paths")
    (folder / name).unlink()


@pytest.mark.parametrize("length", [243, 244, 250, 255])
@pytest.mark.parametrize("letter", ["p", "😀"])  # an emoji counts twice in a file name
def test_a_file_name_of_up_to_255_characters_can_be_saved(tmp_path, length, letter):
    """The file that a save writes first has a name that fits too: up to 0.6.4 a name of 244 to
    255 characters gave a system error about that file."""
    name = letter * ((length - len(".tafl")) // (2 if letter == "😀" else 1)) + ".tafl"
    long_paths(tmp_path, name)
    project = sample_project()
    path = project.save(tmp_path / name)
    assert path.name == name and Project.load(path).to_dict() == project.to_dict()
    assert [p.name for p in tmp_path.iterdir()] == [name]  # no temporary file left


def test_a_file_name_longer_than_windows_allows_gets_a_plain_message(tmp_path):
    """Worded as the file actions word it. Before: "The file name is too long (267 characters)" for
    136 characters, 131 of them emoji."""
    rule = r"^A file name can have at most 255 characters \(an emoji counts as 2\): "
    with pytest.raises(ProjectError, match=rule + r"p{50}… has 256$"):
        sample_project().save(tmp_path / ("p" * 251 + ".tafl"))
    with pytest.raises(ProjectError, match=rule + r"😀{50}… has 267$"):
        sample_project().save(tmp_path / ("😀" * 131 + ".tafl"))
    with pytest.raises(ProjectError, match=rule + r"😀{50}… has 257$"):
        sample_project().save(tmp_path / ("😀" * 126 + ".tafl"))
    assert list(tmp_path.iterdir()) == []


def test_file_is_readable_json(tmp_path):
    path = sample_project().save(tmp_path / "sales.tafl")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["format"] == "tafl-project"
    assert data["tables"][0]["steps"][1] == {
        "id": "s2",
        "action": "rows.sort",
        "version": 1,
        "enabled": False,
        "note": "check later",
        "params": {"by": [{"column": "Date", "order": "desc"}]},
    }


def test_ids_are_unique_and_tables_found_by_id_or_name():
    project = sample_project()
    assert [t.id for t in project.tables] == ["t1", "t2"]
    assert [s.id for t in project.tables for s in t.steps] == ["s1", "s2", "s3"]
    assert project.table("t2").name == "Summary"
    assert project.table("orders").id == "t1"
    with pytest.raises(ProjectError):
        project.table("nope")
    with pytest.raises(ProjectError):
        project.add_table("ORDERS")


def test_a_lookup_by_id_only_finds_no_table_by_its_name():
    """What a step holds is an id: a table whose name looks like an id is found by that name
    only where a person types a name."""
    project = sample_project()
    named = project.add_table("T7")
    assert project.find_table("t7") is named
    assert project.find_table("t7", by_name=False) is None and project.find_table("Summary", by_name=False) is None
    assert project.find_table(named.id, by_name=False) is named


def test_a_step_finds_its_table_by_the_id_or_by_a_name_not_shaped_like_an_id():
    """A step holds the id of the table it uses; a file written by hand may hold its name. A text
    shaped like an id is taken as an id: when that table is gone, a table named like the id is
    not used in its place."""
    project = sample_project()
    named = project.add_table("t7")
    assert project.used_table(named.id) is named and project.used_table("t1").name == "Orders"
    assert project.used_table("t7") is None and project.used_table("t07") is None
    assert project.used_table("summary").name == "Summary" and project.used_table("T7") is named
    assert project.used_table("Gone") is None


@pytest.mark.parametrize(
    ("action", "params"),
    [
        ("table.derive", {"table": "t2"}),
        ("table.append", {"tables": ["t1", "t2"]}),
        ("flow.skip_if_empty", {"which": "this", "table": "t2"}),  # hidden until "which" is "other"
        ("missing.plugin", {"rows": [{"other": "t2"}]}),  # an action that no plugin here provides
    ],
)
def test_a_new_table_never_gets_the_id_of_a_deleted_table_that_a_step_names(action, params):
    """A step whose table was deleted says that the table doesn't exist. A new table with that id
    (New table, Duplicate, a sheet, New table from this one) would be used by it without a word."""
    project = Project()
    first, deleted = project.add_table("First"), project.add_table("Deleted")
    project.add_step(first, action, params)
    project.tables.remove(deleted)
    assert project.add_table("New").id == "t3"
    assert project.add_table("Next").id == "t4"


@pytest.mark.parametrize("digits", [4000, 4301, 5000])
def test_new_tables_beside_a_setting_of_t_and_thousands_of_digits(digits):
    """A text setting can be "t" and thousands of digits, e.g. a code to find (Python turns no
    text of more than 4300 digits into a number). New tables still get ids, and different ones; a
    table's id has at most 18 digits, so after 4000 nines they start again from the lowest free
    one (up to 0.7.0 they had 4001 digits). Only ASCII digits count."""
    project = Project()
    first = project.add_table("First")
    project.add_step(first, "text.replace", {"replacements": [{"find": "t" + "9" * digits}, {"find": "t7"}, {"find": "t٩"}]})
    ids = [project.add_table(name).id for name in ("A", "B", "C")]
    assert ids == (["t2", "t3", "t4"] if digits == 4000 else ["t8", "t9", "t10"])


def test_a_file_with_names_or_ids_beyond_tafls_ranges_does_not_open(tmp_path):
    """Names of at most 1,000 characters (a project with a name of 10 million took 37 s to open),
    ids of at most 64, and a table's id of t and at most 18 digits: one of t and 4,301 digits gave
    "damaged: ValueError: Exceeds the limit (4300 digits)"."""

    def opened(**changes) -> str | None:
        data = {"format": "tafl-project", "name": "P", "groups": [{"name": "G", "id": "g1"}], "parameters": [{"name": "Day"}]}
        data["tables"] = [{"name": "T", "id": "t1", "group": "g1", "steps": [{"action": "csv.import", "id": "s1"}]}, {"name": "U"}]
        for path, value in changes.items():
            *keys, last = path.split(".")
            where = data
            for key in keys:
                where = where[int(key)] if key.isdigit() else where[key]
            where[last] = value
        file = tmp_path / "p.tafl"
        file.write_text(json.dumps(data), encoding="utf-8")
        try:
            Project.load(file)
        except ProjectError as error:
            return str(error)
        return None

    assert opened(**{"name": "n" * 1000, "tables.0.name": "t" * 1000, "groups.0.name": "g" * 1000}) is None
    assert opened(**{"tables.0.id": "t" + "9" * 18, "tables.0.steps.0.id": "s" * 64, "groups.0.id": "g" * 64}) is None
    assert opened(**{"tables.0.name": "T" * 1001}) == (
        f"The project can't be opened: the name of table 1 has 1,001 characters (“{'T' * 39}…”), and a name can have at most 1,000"
    )
    assert opened(name="<b>x</b>" + "y " * 5_000_000).startswith("The project can't be opened: the name of the project has 10,000,008")
    assert opened(**{"parameters.0.name": "D" * 1001}).startswith("The project can't be opened: the name of parameter 1 has")
    assert opened(**{"tables.0.id": "t" + "9" * 19}) == (
        "The project can't be opened: the id of table 1 is t and 19 digits (“t9999999999999999999”), and a table's id has at most 18"
    )
    assert opened(**{"tables.0.id": "t" + "1" * 4301}).startswith("The project can't be opened: the id of table 1 has 4,302 characters")
    assert opened(**{"tables.0.steps.0.id": "s" * 65}).startswith("The project can't be opened: the id of step 1 of table 1 has 65")


def test_a_project_that_would_not_open_again_is_not_saved(tmp_path):
    project = sample_project()
    project.tables[0].name = "x" * 1001
    with pytest.raises(ProjectError, match="The project can't be saved: the name of table 1 has 1,001 characters"):
        project.save(tmp_path / "p.tafl")
    assert not (tmp_path / "p.tafl").exists()


def test_ids_after_18_digits_start_from_the_lowest_free_one():
    data = {"format": "tafl-project", "tables": [{"name": "T", "id": "t" + "9" * 18}, {"name": "U"}, {"name": "V", "id": "t1"}]}
    project = Project.from_dict(data)
    assert [t.id for t in project.tables] == ["t" + "9" * 18, "t2", "t1"]
    assert project.add_table("W").id == "t3"


def test_duplicate_or_missing_ids_are_repaired():
    data = sample_project().to_dict()
    data["tables"][1]["id"] = "t1"
    data["tables"][1]["steps"][0]["id"] = ""
    project = Project.from_dict(data)
    ids = [t.id for t in project.tables] + [s.id for t in project.tables for s in t.steps]
    assert len(ids) == len(set(ids)) and all(ids)


def test_new_ids_count_on_from_the_highest_number_of_their_letter():
    steps = [{"action": "a", "id": "s007"}, {"action": "b"}, {"action": "c", "id": "t12"}]
    tables = [
        {"name": "T", "id": "x9", "group": "g3", "steps": steps},
        {"name": "U", "group": "g9", "steps": [{"action": "d", "id": "s007"}, {"action": "e", "id": "g"}]},
    ]
    groups = [{"name": "A", "id": "g3"}, {"name": "B"}, {"name": "C", "id": "g3"}]
    project = Project.from_dict({"format": "tafl-project", "groups": groups, "tables": tables})
    assert [g.id for g in project.groups] == ["g3", "g4", "g5"]
    assert [(t.id, t.group) for t in project.tables] == [("x9", "g3"), ("t13", "")]
    assert [s.id for t in project.tables for s in t.steps] == ["s007", "s8", "t12", "s9", "g"]


def test_steps_without_an_id_take_about_as_long_as_steps_with_one():
    """20,000 steps without an id, a file of 332 KB, once took three minutes."""

    def best_time(steps):  # of some tries: a test run can be busy for a moment
        data = {"format": "tafl-project", "tables": [{"name": "T", "steps": steps}]}
        times = []
        for _ in range(3):
            started = time.perf_counter()
            project = Project.from_dict(data)
            times.append(time.perf_counter() - started)
        return min(times), project

    with_ids, _ = best_time([{"action": "x", "id": f"s{n}"} for n in range(20_000)])
    without_ids, project = best_time([{"action": "x"} for _ in range(20_000)])
    assert project.tables[0].steps[-1].id == "s20000"
    assert without_ids < 10 * with_ids


def test_a_value_that_a_file_can_not_hold_is_refused_and_the_file_stays(tmp_path):
    project = sample_project()
    path = project.save(tmp_path / "project.tafl")
    before = path.read_bytes()
    loop = []
    loop.append(loop)
    for value in (object(), b"bytes", loop):
        project.tables[0].filters = [{"column": "City", "values": [value]}]
        with pytest.raises(ProjectError, match="holds a value that can't be stored in its file"):
            project.save()
        assert path.read_bytes() == before and list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan])
def test_a_map_position_that_is_not_a_finite_number_is_refused_and_the_file_stays(tmp_path, value):
    project = sample_project()
    project.add_group("G")
    path = project.save(tmp_path / "project.tafl")
    before = path.read_bytes()
    for item in (project.tables[0], project.groups[0]):
        item.position = (value, 0.0)
        with pytest.raises(ProjectError, match="holds a value that can't be stored in its file"):
            project.save()
        assert path.read_bytes() == before and list(tmp_path.iterdir()) == [path]
        item.position = None


@pytest.mark.parametrize("value", [math.inf, -math.inf, math.nan])
def test_a_stored_map_position_that_is_not_a_finite_number_counts_as_not_set(tmp_path, value):
    project = sample_project()
    project.add_group("G")
    project.tables[1].position = (10.0, 20.0)
    data = project.to_dict()
    data["tables"][0]["position"] = [value, 0]
    data["groups"][0]["position"] = [0, value]
    path = tmp_path / "project.tafl"
    path.write_text(json.dumps(data), encoding="utf-8")
    loaded = Project.load(path)
    assert loaded.tables[0].position is None and loaded.groups[0].position is None
    assert Project.load(loaded.save()).tables[1].position == (10.0, 20.0)


def test_invalid_files_are_rejected(tmp_path):
    other = tmp_path / "other.json"
    other.write_text('{"hello": 1}', encoding="utf-8")
    with pytest.raises(ProjectError, match="not a project file"):
        Project.load(other)
    damaged = tmp_path / "damaged.tafl"
    damaged.write_text('{"format": "tafl-project", ', encoding="utf-8")
    with pytest.raises(ProjectError, match="damaged"):
        Project.load(damaged)
    newer = tmp_path / "newer.tafl"
    newer.write_text('{"format": "tafl-project", "format_version": 99}', encoding="utf-8")
    with pytest.raises(ProjectError, match="newer"):
        Project.load(newer)


def hand_written(tmp_path, *names: str) -> Path:
    """A project file as a program may write it: tables with these names (each reads a.csv)."""
    tables = [
        {"id": f"t{number}", "name": name, "steps": [{"id": f"s{number}", "action": "csv.import", "params": {"file": "a.csv"}}]}
        for number, name in enumerate(names, start=1)
    ]
    path = tmp_path / "hand.tafl"
    path.write_text(json.dumps({"format": "tafl-project", "format_version": 1, "tables": tables}), encoding="utf-8")
    return path


def test_a_file_with_two_tables_of_one_name_does_not_open(tmp_path):
    """A step finds a table by its name too: it used the first of the two, and after a change of
    their order the other one, and nothing was calculated again. The app never writes such a file."""
    path = hand_written(tmp_path, "Orders", "Customers", "Orders")
    message = (
        "The project file hand.tafl can't be opened: the tables “Orders” (t1) and “Orders” (t3) have the same "
        "name. Each table needs a name of its own: rename one of them in the file."
    )
    with pytest.raises(ProjectError) as caught:
        Project.load(path)
    assert str(caught.value) == message
    with pytest.raises(ProjectError, match=r"“Orders” \(t1\) and “orders” \(t2\) have the same name \(upper and lower case count as the same\)"):
        Project.load(hand_written(tmp_path, "Orders", "orders"))
    with pytest.raises(ProjectError, match=r"“" + "x" * 50 + r"…” \(t1\) and “" + "X" * 50 + r"…” \(t2\)"):
        Project.load(hand_written(tmp_path, "x" * 1_000, "X" * 1_000))  # the longest names that Tafl takes in
    assert [t.name for t in Project.load(hand_written(tmp_path, "Orders", "Orders 2", "t1")).tables] == ["Orders", "Orders 2", "t1"]


def test_two_names_are_the_same_where_a_step_finds_the_same_table(tmp_path):
    """The check folds names as a step's lookup does (lower case): Straße and STRASSE are two
    tables for a step, and such a file opens (the app can make it: a rename folds the same way);
    STRAẞE (capital sharp s) and Straße are one."""
    project = Project.load(hand_written(tmp_path, "Straße", "STRASSE"))
    assert [project.find_table(name).id for name in ("straße", "strasse", "STRAẞE")] == ["t1", "t2", "t1"]
    with pytest.raises(ProjectError, match=r"“Straße” \(t1\) and “STRAẞE” \(t2\) have the same name \(upper and lower"):
        Project.load(hand_written(tmp_path, "Straße", "STRAẞE"))


def test_the_message_shows_long_ids_cut_and_line_breaks_plainly(tmp_path):
    """Its form stays: an id of 5,000 characters gave a message of 5,171, and a line break in a name
    broke the message into lines."""
    tables = [
        {"id": "x" * 64, "name": "Orders\nnew", "steps": []},  # the longest id that Tafl takes in
        {"id": "t2", "name": "ORDERS\nNEW", "steps": []},
    ]
    path = tmp_path / "ids.tafl"
    path.write_text(json.dumps({"format": "tafl-project", "format_version": 1, "tables": tables}), encoding="utf-8")
    with pytest.raises(ProjectError) as caught:
        Project.load(path)
    message = str(caught.value)
    assert message == (
        f"The project file ids.tafl can't be opened: the tables “Orders⏎new” ({'x' * 50}…) and “ORDERS⏎NEW” (t2) have the "
        "same name (upper and lower case count as the same). Each table needs a name of its own: rename one of them in the file."
    )
    cases = [("a\r\nb", "a⏎b"), ("a\rb", "a⏎b"), ("a b", "a⏎b"), ("a\x85b", "a⏎b"), ("a\tb", "a\tb"), ("⏎" * 70, "⏎" * 50 + "…")]
    for name, shown in cases:
        with pytest.raises(ProjectError, match="“" + shown.replace("\t", "\\t") + "”"):
            Project.load(hand_written(tmp_path, name, name))


def test_the_table_finder_finds_what_used_table_finds():
    """By its id; else by its name in any case, unless the text looks like an id (t9 finds no table
    named t9); the first of two (a project made in code can have them)."""
    project = Project()
    for name in ("Orders", "orders", "t9", "T2", "Ä", "ä", "x"):
        project.tables.append(Table(name=name, id=f"t{len(project.tables) + 1}"))
    project.tables.append(Table(name="Copy", id="t1"))  # an id twice
    find = project.table_finder()
    refs = ["t1", "t2", "t9", "T2", "ORDERS", "orders", "Orders", "ä", "Ä", "x", "X", "t10", "", "nothing", "t01"]
    for ref in refs:
        assert find(ref) is project.used_table(ref), ref


def test_the_check_of_the_names_of_many_tables_takes_little_time(tmp_path):
    path = hand_written(tmp_path, *(f"Table {number}" for number in range(5_000)))
    times = []
    for _ in range(3):
        started = time.perf_counter()
        assert len(Project.load(path).tables) == 5_000
        times.append(time.perf_counter() - started)
    assert sorted(times)[1] < 2


# Valid JSON, but not what a project has: what the message says, and the change of the sample
# project (or the whole content) that causes it.
WRONG_CONTENT = [
    ('it holds [{"format": "tafl-project"}] instead of a project', [{"format": "tafl-project"}]),
    ('it holds "tafl-project" instead of a project', "tafl-project"),
    ('"tables" is 5 instead of a list', {"format": "tafl-project", "tables": 5}),
    ('"tables" is {"Orders": {}} instead of a list', {"format": "tafl-project", "tables": {"Orders": {}}}),
    ('"format_version" is "new" instead of a whole number', {"format": "tafl-project", "format_version": "new"}),
    ('table 3 is "Totals" instead of an object', lambda d: d["tables"].append("Totals")),
    ('table 2 has no "name"', lambda d: d["tables"][1].pop("name")),
    ('"steps" of table "Orders" is true instead of a list', lambda d: d["tables"][0].update(steps=True)),
    ('the "filters" of table "Orders" are 7 instead of a list', lambda d: d["tables"][0].update(filters=7)),
    ('step 1 of table "Orders" is null instead of an object', lambda d: d["tables"][0]["steps"].insert(0, None)),
    ('step 2 of table "Orders" has no "action"', lambda d: d["tables"][0]["steps"][1].pop("action")),
    ('the "params" of step 1 of table "Summary" are [1, 2] instead of an object',
     lambda d: d["tables"][1]["steps"][0].update(params=[1, 2])),
    ('the "version" of step 1 of table "Summary" is "2.1" instead of a whole number',
     lambda d: d["tables"][1]["steps"][0].update(version="2.1")),
    ('connection "local" has no "type"', lambda d: d["connections"][0].pop("type")),
    ('the "settings" of connection "local" are "x" instead of an object', lambda d: d["connections"][0].update(settings="x")),
    ('group 1 is ["Group"] instead of an object', lambda d: d.update(groups=[["Group"]])),
    ('"parameters" is "Day" instead of a list', lambda d: d.update(parameters="Day")),
    ('parameter 1 has no "name"', lambda d: d.update(parameters=[{"value": "1"}])),
]  # fmt: skip


@pytest.mark.parametrize("problem, change", WRONG_CONTENT)
def test_a_project_file_with_wrong_content_says_what_is_wrong(tmp_path, problem, change):
    data = change
    if callable(change):
        data = sample_project().to_dict()
        change(data)
    path = tmp_path / "broken.tafl"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ProjectError) as caught:
        Project.load(path)
    assert str(caught.value) == f"The project file broken.tafl is damaged: {problem}"


def test_binary_or_too_deeply_nested_files_are_refused(tmp_path):
    path = tmp_path / "picture.tafl"
    path.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\xff\xfe")
    with pytest.raises(ProjectError, match="picture.tafl can't be read: it is not UTF-8 text"):
        Project.load(path)
    deep = tmp_path / "deep.tafl"
    deep.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
    with pytest.raises(ProjectError, match="deep.tafl is damaged"):
        Project.load(deep)


def nested(levels: int, inner=1):
    for _ in range(levels):
        inner = [inner]
    return inner


NESTED_PLACES = [
    pytest.param(lambda data, value: data["tables"][0].update(filters=[{"column": "A", "values": value}]), id="filter values"),
    pytest.param(lambda data, value: data["tables"][0].update(filters=[{"column": value}]), id="filter column"),
    pytest.param(lambda data, value: data["tables"][0].update(filters=[{"column": "A", "options": {"x": value}}]), id="filter options"),
    pytest.param(lambda data, value: data["tables"][0]["steps"][0]["params"].update(file=value), id="step setting"),
    pytest.param(lambda data, value: data["tables"][0].update(note=value), id="note"),
    pytest.param(lambda data, value: data.update(other={"a": [{"b": value}]}), id="elsewhere"),
]


@pytest.mark.parametrize("change", NESTED_PLACES)
@pytest.mark.parametrize("levels", [150, 500, 5000])
def test_data_nested_too_deeply_is_refused(tmp_path, change, levels):
    """A copy of the project recurses into all of it, so at some hundred levels it stopped with
    a RecursionError on each calculation. No project needs more than a few levels."""
    data = sample_project().to_dict()
    change(data, "VALUE")
    path = tmp_path / "deep.tafl"
    path.write_text(json.dumps(data).replace('"VALUE"', "[" * levels + "1" + "]" * levels), encoding="utf-8")
    with pytest.raises(ProjectError) as caught:
        Project.load(path)
    assert str(caught.value) == "The project file deep.tafl is damaged: its data is nested too deeply"


def test_data_nested_a_few_levels_opens(tmp_path):
    data = sample_project().to_dict()
    data["tables"][0]["filters"] = [{"column": "A", "values": nested(50)}]
    path = tmp_path / "nested.tafl"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert Project.load(path).tables[0].filters == [{"column": "A", "values": nested(50)}]


def test_a_project_file_with_a_byte_order_mark_opens(tmp_path):
    """Some editors (e.g. Notepad of older Windows versions) write UTF-8 with a BOM."""
    data = sample_project().to_dict()
    path = tmp_path / "edited.tafl"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps(data).encode("utf-8"))
    assert Project.load(path).to_dict() == data


def test_half_of_a_character_from_another_program_becomes_a_replacement_character(tmp_path):
    """Another program may write a lone surrogate ("\\ud800", e.g. from a text cut in the middle
    of a character): the rest of the text stays, and the project can be saved again."""
    data = sample_project().to_dict()
    steps = data["tables"][0]["steps"]
    steps[1]["note"] = "check \ud800 later"
    steps[0]["params"] = {"file": "orders\udc00.csv", "sheet\udbff": "a \U0001f600 b"}
    data["connections"][0]["settings"]["database"] = r"C:\ud800\Sales"  # a backslash and "ud800": no surrogate
    path = tmp_path / "other.tafl"
    path.write_text(json.dumps(data), encoding="utf-8")  # as \ud800, \udc00, \udbff and \ud83d\ude00
    project = Project.load(path)
    assert project.tables[0].steps[1].note == "check \ufffd later"
    assert project.tables[0].steps[0].params == {"file": "orders\ufffd.csv", "sheet\ufffd": "a \U0001f600 b"}
    assert project.connections[0].settings["database"] == r"C:\ud800\Sales"

    project.save()
    assert Project.load(path).to_dict() == project.to_dict()
    assert "check \ufffd later" in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("half", ["\ud800", "\ud9ff", "\udbff", "\udc00"])
@pytest.mark.parametrize("case", ["lower", "upper"])
def test_each_half_is_found_alone_in_either_case(tmp_path, half, case):
    """JSON allows \\uDC00 as well as \\udc00, and a file may hold no other escape: a text cut in
    the middle of an emoji leaves only a \\ud83d."""
    data = sample_project().to_dict()
    data["tables"][0]["steps"][0]["params"]["file"] = f"orders{half}.csv"
    text = json.dumps(data)
    if case == "upper":
        text = re.sub(r"\\u(d[0-9a-f]{3})", lambda m: "\\u" + m[1].upper(), text)
    assert len(re.findall(r"(?i)\\ud[89a-f]", text)) == 1
    path = tmp_path / "half.tafl"
    path.write_text(text, encoding="utf-8")
    project = Project.load(path)
    assert project.tables[0].steps[0].params["file"] == "orders\ufffd.csv"
    project.save()


def test_deep_data_with_half_of_a_character_is_refused_as_damaged(tmp_path):
    """The replacement recurses, so it comes after the check of the nesting."""
    data = sample_project().to_dict()
    data["tables"][0]["note"] = "VALUE"
    path = tmp_path / "deep.tafl"
    path.write_text(json.dumps(data).replace('"VALUE"', "[" * 5000 + '"\\ud800"' + "]" * 5000), encoding="utf-8")
    with pytest.raises(ProjectError, match="nested too deeply"):
        Project.load(path)


def test_a_file_of_another_format_is_refused(tmp_path):
    other = tmp_path / "other.tafl"
    data = sample_project().to_dict()
    data["format"] = "something-else"
    other.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ProjectError):
        Project.load(other)


def test_the_digest_is_of_the_bytes_of_the_file(tmp_path):
    project = sample_project()
    assert project.digest == ""  # no file yet
    path = project.save(tmp_path / "sales.tafl")
    assert project.digest == hashlib.sha256(path.read_bytes()).hexdigest()
    assert Project.load(path).digest == project.digest

    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())  # the same project in other bytes
    other = Project.load(path)
    assert other == project and other.digest == hashlib.sha256(path.read_bytes()).hexdigest() != project.digest


_ON_OFF = {
    "step": lambda value: {"tables": [{"name": "T", "steps": [{"action": "csv.import", "enabled": value}]}]},
    "table": lambda value: {"tables": [{"name": "T", "enabled": value, "steps": [{"action": "csv.import"}]}]},
}
_READ = [(True, True), (False, False), ("true", True), (" No ", False), ("FALSE", False), ("1", True), ("0", False)]
_READ += [(1, True), (0, False), (1.0, True), (0.0, False), (None, True), ("", True)]


def _loaded(tmp_path, data: dict) -> Project:
    path = tmp_path / "p.tafl"
    path.write_text(json.dumps({"format": "tafl-project", "format_version": 1, "name": "p", **data}), encoding="utf-8")
    return Project.load(path)


@pytest.mark.parametrize("kind", ["step", "table"])
@pytest.mark.parametrize(("stored", "on"), _READ)
def test_on_or_off_of_a_step_or_table_is_read_as_a_setting_that_is_on_or_off(tmp_path, kind, stored, on):
    """"enabled": "false" is off (before, any text was on), nothing or "" is on; saving writes true or false."""
    project = _loaded(tmp_path, _ON_OFF[kind](stored))
    item = project.tables[0] if kind == "table" else project.tables[0].steps[0]
    assert item.enabled is on and item.stored_enabled is None and item.enabled_problem is None
    project.save(tmp_path / "again.tafl")
    saved = json.loads((tmp_path / "again.tafl").read_text(encoding="utf-8"))["tables"][0]
    assert (saved if kind == "table" else saved["steps"][0]).get("enabled", True) is on


@pytest.mark.parametrize("kind", ["step", "table"])
@pytest.mark.parametrize("stored", ["maybe", " ", "on", 2, -1, 0.5, [], {}, ["x"]])
def test_on_or_off_with_another_value_is_kept_and_named(tmp_path, kind, stored):
    """The project opens; the value is kept as it is, also when the project is saved, and the step
    or table says it: nothing runs with a guess. In memory it is a real true or false."""
    project = _loaded(tmp_path, _ON_OFF[kind](stored))
    item = project.tables[0] if kind == "table" else project.tables[0].steps[0]
    label = "Table is on" if kind == "table" else "Step is on"
    assert item.enabled is True and item.stored_enabled == stored
    assert item.enabled_problem == f"{label}: {json.dumps(stored)} is not true or false"
    project.save(tmp_path / "again.tafl")
    saved = json.loads((tmp_path / "again.tafl").read_text(encoding="utf-8"))["tables"][0]
    assert (saved if kind == "table" else saved["steps"][0])["enabled"] == stored


@pytest.mark.parametrize(("stored", "collapsed"), [(True, True), ("true", True), ("false", False), ("no", False), (1, True), ("maybe", False), (2, False), ([], False), ("", False)])
def test_collapsed_of_a_group_is_read_as_a_setting_that_is_on_or_off(tmp_path, stored, collapsed):
    """Another value is the default, not collapsed: it only changes the view."""
    project = _loaded(tmp_path, {"groups": [{"id": "g1", "name": "G", "collapsed": stored}], "tables": []})
    assert project.groups[0].collapsed is collapsed
