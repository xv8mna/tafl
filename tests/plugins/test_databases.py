import datetime as dt
import decimal
import json
import os
import random
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import polars as pl
import pytest

from tafl import cli, crash
from tafl.api import ActionError, Cancelled, Connector, Context, P, frame_from_cursor, unique_names
from tafl.api import database as api_database
from tafl.api.parameters import Fixed
from tafl.api.testing import StubContext
from tafl.core import Engine, Parameter, Project
from tafl.plugins import databases

D = decimal.Decimal


def test_unique_names_take_the_first_free_number():
    assert unique_names(["a", "a", "a (2)", "a", "b", "a", "A"]) == ["a", "a (2)", "a (2) (2)", "a (3)", "b", "a (4)", "A"]
    assert unique_names(["a (3)", "a", "a", "a", "a"]) == ["a (3)", "a", "a (2)", "a (4)", "a (5)"]
    generator = random.Random(1)
    for _ in range(500):
        names = generator.choices(["a", "a (2)", "a (3)", "a (2) (2)", "b", ""], k=generator.randrange(1, 30))
        seen: list[str] = []
        for name in names:  # by the rule itself: each name counts up from 2
            number = 1
            while (candidate := name if number == 1 else f"{name} ({number})") in seen:
                number += 1
            seen.append(candidate)
        assert unique_names(names) == seen, names


def test_many_equal_names_take_no_long_time():
    """All names of a file can be equal. Each name counted up from 2 again: 20,000 took 40 s."""
    start = time.perf_counter()
    names = unique_names(["a"] * 8_000)
    assert time.perf_counter() - start < 2
    assert names[:3] == ["a", "a (2)", "a (3)"] and names[-1] == "a (8000)"


@pytest.fixture
def project(tmp_path) -> Project:
    con = sqlite3.connect(tmp_path / "data.db")
    con.executescript(
        """
        CREATE TABLE orders (id INTEGER, customer TEXT, amount REAL, day TEXT);
        INSERT INTO orders VALUES (1, 'A', 10.5, '2025-01-01'), (2, 'B', NULL, '2025-01-02');
        CREATE TABLE messy (value);
        INSERT INTO messy VALUES (1), ('two'), (NULL);
        """
    )
    con.commit()
    con.close()
    project = Project(name="Db")
    project.path = tmp_path / "db.tafl"
    project.add_connection("db", "sqlite", file="data.db")
    return project


def import_table(project, registry, **params):
    table = project.add_table(f"T{len(project.tables) + 1}")
    project.add_step(table, "db.import", {"connection": "db", **params})
    return Engine(project, registry).evaluate(table.id)


def test_import_table_and_query(project, registry):
    result = import_table(project, registry, table="orders")
    assert result.df.to_dicts() == [
        {"id": 1, "customer": "A", "amount": 10.5, "day": "2025-01-01"},
        {"id": 2, "customer": "B", "amount": None, "day": "2025-01-02"},
    ]
    query = import_table(project, registry, mode="query", query="SELECT customer, id * 10 AS big FROM orders", detect_types=True)
    assert query.df.to_dicts() == [{"customer": "A", "big": 10}, {"customer": "B", "big": 20}]


@pytest.mark.parametrize("mode", ["preview", "run"])
def test_an_import_never_changes_the_database(project, registry, tmp_path, mode):
    """Imports run while editing (e.g. when someone else's project is opened): a query that
    changes data stops, and the database stays as it was."""
    before = (tmp_path / "data.db").read_bytes()
    for query in ("DELETE FROM orders RETURNING id", "DROP TABLE orders", "UPDATE orders SET id = 0", "VACUUM"):
        table = project.add_table(f"T{len(project.tables) + 1}")
        project.add_step(table, "db.import", {"connection": "db", "mode": "query", "query": query})
        assert not Engine(project, registry).evaluate(table.id, mode=mode).ok, query
    assert (tmp_path / "data.db").read_bytes() == before
    deleted = import_table(project, registry, mode="query", query="DELETE FROM orders")
    assert deleted.first_error == "This SQLite database can't be changed: the file is read-only, or this step only reads"


@pytest.mark.parametrize(
    ("action", "params"),
    [
        ("db.export", {"table": "orders", "mode": "insert", "create": False}),
        ("db.command", {"sql": "DELETE FROM orders"}),
    ],
)
def test_a_read_only_file_stops_a_step_that_writes(project, registry, tmp_path, action, params):
    """The message serves all steps: these two are no imports."""
    table = project.add_table("Writes")
    project.add_step(table, "db.import", {"connection": "db", "mode": "query", "query": "SELECT 3 AS id"})
    project.add_step(table, action, {"connection": "db", **params})
    file = tmp_path / "data.db"
    os.chmod(file, stat.S_IREAD)
    try:
        result = Engine(project, registry).evaluate(table.id, mode="run")
    finally:
        os.chmod(file, stat.S_IREAD | stat.S_IWRITE)
    assert result.first_error == "This SQLite database can't be changed: the file is read-only, or this step only reads"


@pytest.mark.parametrize("mode", ["preview", "run"])
def test_a_journal_beside_a_database_deletes_nothing(project, registry, tmp_path, leave_journal, mode):
    """Recovery after an interrupted change writes, and it deletes the file that the journal names,
    wherever that is: an import never starts it."""
    database, journal = tmp_path / "data.db", tmp_path / "data.db-journal"
    named = tmp_path / "elsewhere" / "token.txt"
    named.parent.mkdir()
    named.write_text("one line", encoding="utf-8")
    leave_journal(database, named)
    before = database.read_bytes(), journal.read_bytes()
    table = project.add_table("Orders")
    project.add_step(table, "db.import", {"connection": "db", "table": "orders"})
    result = Engine(project, registry).evaluate(table.id, mode=mode)
    assert "open it once in its own program" in result.first_error
    assert named.read_text(encoding="utf-8") == "one line"
    assert (database.read_bytes(), journal.read_bytes()) == before


_STOPS_DURING_A_CHANGE = """
import os, sqlite3, sys

con = sqlite3.connect(sys.argv[1], isolation_level=None)
con.execute("PRAGMA cache_size = 1")  # so that pages of the change reach the file
con.execute("CREATE TABLE big (a)")
con.executemany("INSERT INTO big VALUES (?)", [("x" * 2000,) for _ in range(300)])
con.execute("BEGIN")
con.execute("UPDATE big SET a = 'y' || a")
os._exit(9)
"""


def test_a_really_interrupted_database_says_what_to_do(project, registry, tmp_path):
    database, journal = tmp_path / "data.db", tmp_path / "data.db-journal"
    database.unlink()
    subprocess.run([sys.executable, "-c", _STOPS_DURING_A_CHANGE, str(database)], check=False, timeout=60)
    assert journal.stat().st_size > 0
    before = database.read_bytes(), journal.read_bytes()
    result = import_table(project, registry, table="big")
    assert result.first_error == (
        "This SQLite database was left unfinished: a program stopped during a change. Tafl only reads it and "
        "doesn't repair it. To repair it, open it once in its own program, then calculate again. If Tafl is the "
        "program that writes this file, run a step that writes to it once: Export to database or Run SQL command."
    )
    assert (database.read_bytes(), journal.read_bytes()) == before
    with closing(sqlite3.connect(database)) as repairs:  # what its own program does
        repairs.execute("SELECT COUNT(*) FROM big").fetchone()
    assert import_table(project, registry, table="big").df["a"].str.starts_with("x").all()


@pytest.mark.parametrize(
    ("action", "params"),
    [("db.export", {"table": "more", "mode": "insert"}), ("db.command", {"sql": "SELECT 1"})],
)
def test_a_step_that_writes_repairs_what_the_message_says_it_does(project, registry, tmp_path, action, params):
    """A file that only Tafl writes has no other program to open it, when Tafl ended during an export."""
    database = tmp_path / "data.db"
    database.rename(tmp_path / "other.db")
    project.add_connection("other", "sqlite", file="other.db")
    subprocess.run([sys.executable, "-c", _STOPS_DURING_A_CHANGE, str(database)], check=False, timeout=60)
    assert (tmp_path / "data.db-journal").stat().st_size > 0
    assert "left unfinished" in import_table(project, registry, table="big").first_error
    table = project.add_table("Writes")
    project.add_step(table, "db.import", {"connection": "other", "table": "orders"})
    project.add_step(table, action, {"connection": "db", **params})
    assert Engine(project, registry).evaluate(table.id, mode="run").ok
    assert not (tmp_path / "data.db-journal").exists()
    assert import_table(project, registry, table="big").df["a"].str.starts_with("x").all()


def _wal_database(database) -> None:
    """``database`` in WAL mode, with rows that are only in its -wal file, which stays."""
    live = database.parent / "live" / database.name
    live.parent.mkdir()
    con = sqlite3.connect(live)
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA wal_autocheckpoint = 0")
    con.execute("CREATE TABLE big (a)")
    con.executemany("INSERT INTO big VALUES (?)", [(i,) for i in range(1000)])
    con.commit()
    shutil.copy(live, database)
    shutil.copy(f"{live}-wal", f"{database}-wal")
    con.close()


def test_a_wal_database_is_read_and_stays_as_it_was(project, registry, tmp_path):
    """A look moved the rows of the -wal file into the database and deleted the -wal file."""
    database, wal, memory = tmp_path / "data.db", tmp_path / "data.db-wal", tmp_path / "data.db-shm"
    _wal_database(database)
    before = database.read_bytes(), wal.read_bytes()
    assert not memory.exists()
    for _ in range(2):  # without a -shm file, then with the one that the first read made
        assert import_table(project, registry, table="big").df.height == 1000
        assert (database.read_bytes(), wal.read_bytes()) == before
    assert memory.exists()


def test_a_wal_database_without_its_other_files(project, registry, tmp_path):
    database = tmp_path / "data.db"
    with closing(sqlite3.connect(database)) as con:
        con.execute("PRAGMA journal_mode = WAL")
    before = database.read_bytes()
    assert not (tmp_path / "data.db-wal").exists() and not (tmp_path / "data.db-shm").exists()
    assert import_table(project, registry, table="orders").df.height == 2
    assert database.read_bytes() == before


@pytest.mark.parametrize("mode", ["preview", "run"])
def test_an_empty_file_keeps_the_wal_file_beside_it(project, registry, tmp_path, mode):
    """SQLite deletes a -wal file beside a database without pages on the first read, also from a
    read-only connection: here all rows of a copy that failed, or a file with another use."""
    database, wal = tmp_path / "data.db", tmp_path / "data.db-wal"
    _wal_database(database)
    database.write_bytes(b"")
    before = wal.read_bytes()
    table = project.add_table("Look")
    project.add_step(table, "db.import", {"connection": "db", "mode": "query", "query": "SELECT 1 AS a"})
    result = Engine(project, registry).evaluate(table.id, mode=mode)
    assert result.first_error == (
        "This SQLite file is empty, and the file data.db-wal lies beside it. SQLite would delete that file on the "
        "first read, so Tafl doesn't open the database. Put the complete database file back, or move data.db-wal to "
        "another folder."
    )
    assert database.read_bytes() == b"" and wal.read_bytes() == before


def test_an_empty_file_is_an_empty_database(project, registry, tmp_path):
    database, journal = tmp_path / "data.db", tmp_path / "data.db-journal"
    database.write_bytes(b"")
    journal.write_text("a file with another use", encoding="utf-8")
    assert import_table(project, registry, mode="query", query="SELECT 1 AS a").df["a"].to_list() == [1]
    assert "no such table: orders" in import_table(project, registry, table="orders").first_error
    assert database.read_bytes() == b"" and journal.read_text(encoding="utf-8") == "a file with another use"


def test_a_wal_database_that_a_program_has_open(project, registry, tmp_path):
    """An import sees what the program has committed so far, and leaves the program alone."""
    with closing(sqlite3.connect(tmp_path / "data.db", autocommit=True)) as con:
        con.execute("PRAGMA journal_mode = WAL")
        con.execute("BEGIN")
        con.execute("INSERT INTO orders (id) VALUES (3)")
        assert import_table(project, registry, table="orders").df.height == 2
        con.execute("COMMIT")
        assert import_table(project, registry, table="orders").df.height == 3
        con.execute("INSERT INTO orders (id) VALUES (4)")
    assert import_table(project, registry, table="orders").df.height == 4


@pytest.mark.parametrize(
    ("create", "query"),
    [
        ("CREATE VIRTUAL TABLE t USING fts5(a)", "SELECT rowid AS n FROM t WHERE t MATCH 'word'"),
        ("CREATE VIRTUAL TABLE t USING fts4(a)", "SELECT rowid AS n FROM t WHERE t MATCH 'word'"),
        ("CREATE VIRTUAL TABLE t USING rtree(id, x1, x2)", "SELECT id AS n FROM t"),
        ("CREATE VIEW t AS SELECT 1 AS n", "SELECT n FROM t"),
        ("CREATE TABLE t (a, b GENERATED ALWAYS AS (a) VIRTUAL, PRIMARY KEY (a)) WITHOUT ROWID", "SELECT b AS n FROM t"),
    ],
)
def test_what_sqlite_runs_by_itself_for_a_query_is_allowed(project, registry, tmp_path, create, query):
    """Its virtual tables read PRAGMAs of their own, such as data_version, on the same connection."""
    with closing(sqlite3.connect(tmp_path / "data.db")) as con:
        con.execute(create)
        if "VIEW" not in create:
            con.execute("INSERT INTO t VALUES (1, 2, 3)" if "rtree" in create else "INSERT INTO t (a) VALUES ('word')")
        con.commit()
    before = (tmp_path / "data.db").read_bytes()
    result = import_table(project, registry, mode="query", query=query)
    assert result.ok, result.first_error
    assert result.df.height == 1
    assert (tmp_path / "data.db").read_bytes() == before


def test_an_import_can_use_temporary_storage(project, registry, tmp_path):
    before = (tmp_path / "data.db").read_bytes()
    assert import_table(project, registry, mode="query", query="CREATE TEMP TABLE t AS SELECT * FROM orders").ok
    many = "WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM c WHERE n < 200000) "
    sorted_ = import_table(project, registry, mode="query", query=f"{many}SELECT n FROM c ORDER BY hex(randomblob(40)) LIMIT 3")
    assert sorted_.df.height == 3
    assert (tmp_path / "data.db").read_bytes() == before


@pytest.mark.parametrize("name", ["with space", "100% sure", "a%20b", "a#b", "Müller & Söhne", "a;b=c&d+e"])
def test_a_file_path_with_characters_that_mean_something_in_a_uri(project, registry, tmp_path, name):
    folder = tmp_path / name
    folder.mkdir()
    shutil.move(tmp_path / "data.db", folder / f"{name}.db")
    project.connections[0].settings["file"] = f"{name}/{name}.db"
    assert import_table(project, registry, table="orders").df.height == 2


@pytest.mark.skipif(os.name != "nt", reason="paths of Windows")
def test_a_read_only_uri_keeps_a_share_a_share():
    """SQLite takes what follows file:// as a server name, and only "localhost": a share needs the
    empty one and its own two slashes."""
    assert databases._read_only_uri(Path(r"C:\a b\c#1.db")) == "file:///C%3A/a%20b/c%231.db?mode=ro"
    assert databases._read_only_uri(Path(r"\\host\share\50% off.db")) == "file:////host/share/50%25%20off.db?mode=ro"


@pytest.mark.skipif(os.name != "nt", reason="a share of Windows")
def test_an_import_from_a_share(project, registry, tmp_path):
    drive, folder = os.path.splitdrive(tmp_path)
    share = Path(rf"\\127.0.0.1\{drive[0]}${folder}")
    if not share.is_dir():
        pytest.skip("this login can't use the administrative share of its own computer")
    shutil.move(tmp_path / "data.db", tmp_path / "d #1 100%.db")
    project.connections[0].settings["file"] = str(share / "d #1 100%.db")
    assert import_table(project, registry, table="orders").df.height == 2


@pytest.fixture
def program_limits():
    """Puts back what a PRAGMA changes for the whole program. The tests use values that do no harm:
    a hard_heap_limit of 1 would stop every later use of SQLite in this process."""
    yield
    with closing(sqlite3.connect(":memory:")) as con:
        for pragma in ("hard_heap_limit = 0", "soft_heap_limit = 0", "temp_store_directory = ''", "data_store_directory = ''"):
            con.execute(f"PRAGMA {pragma}")


def _heap_limits() -> tuple[int, int]:
    with closing(sqlite3.connect(":memory:")) as con:
        return con.execute("PRAGMA hard_heap_limit").fetchone()[0], con.execute("PRAGMA soft_heap_limit").fetchone()[0]


@pytest.mark.parametrize(
    "query",
    [
        "PRAGMA hard_heap_limit = 2000000000",
        "pragma main.HARD_HEAP_LIMIT(2000000000)",
        'PRAGMA "soft_heap_limit" = 2000000000',
        "SELECT * FROM pragma_hard_heap_limit",
        "SELECT * FROM pragma_soft_heap_limit",
        "PRAGMA temp_store_directory = '{folder}'",
        "PRAGMA data_store_directory = '{folder}'",
        "PRAGMA wal_checkpoint",
        "PRAGMA shrink_memory",
        "PRAGMA optimize",
        "PRAGMA writable_schema = ON",
        "PRAGMA threads = 2",
        "PRAGMA user_version = 5",
        "PRAGMA journal_mode = DELETE",
        "PRAGMA a_pragma_of_a_later_version",
    ],
)
@pytest.mark.parametrize("mode", ["preview", "run"])
def test_an_import_refuses_a_pragma_that_reaches_beyond_it(project, registry, tmp_path, program_limits, query, mode):
    """A limit on the heap holds for the whole program, and with a small one every later use of
    SQLite fails until the program ends: a rollback can't undo that."""
    table = project.add_table("Pragma")
    project.add_step(table, "db.import", {"connection": "db", "mode": "query", "query": query.format(folder=tmp_path)})
    result = Engine(project, registry).evaluate(table.id, mode=mode)
    assert result.first_error == "An import can use only PRAGMAs that read, such as table_info"
    assert _heap_limits() == (0, 0)


@pytest.mark.parametrize(
    ("query", "column", "value"),
    [
        ("PRAGMA table_info(orders)", "name", "id"),
        ("PRAGMA main.table_xinfo('orders')", "name", "id"),
        ("PRAGMA TABLE_INFO = orders", "name", "id"),
        ("SELECT * FROM pragma_table_info('orders')", "name", "id"),
        ("SELECT p.name FROM sqlite_master AS m, pragma_table_info(m.name) AS p WHERE m.name = 'orders'", "name", "id"),
        ("PRAGMA table_list", "name", "orders"),
        ("PRAGMA table_list(orders)", "name", "orders"),
        ("PRAGMA database_list", "name", "main"),
        ("PRAGMA integrity_check", "integrity_check", "ok"),
        ("PRAGMA quick_check(1)", "quick_check", "ok"),
        ("PRAGMA user_version", "user_version", 0),
        ("PRAGMA journal_mode", "journal_mode", "delete"),
        ("PRAGMA encoding", "encoding", "UTF-8"),
        ("SELECT page_count * page_size > 0 AS size FROM pragma_page_count, pragma_page_size", "size", 1),
    ],
)
def test_pragmas_that_read_keep_working(project, registry, query, column, value):
    result = import_table(project, registry, mode="query", query=query)
    assert result.ok and value in result.df[column].to_list()


def test_the_pragmas_that_read_are_all_known_to_sqlite():
    with closing(sqlite3.connect(":memory:")) as con:
        known = {name for (name,) in con.execute("SELECT name FROM pragma_pragma_list")}
    assert databases._READING_PRAGMAS <= known
    assert databases._PRAGMAS_WITH_ARGUMENT <= databases._READING_PRAGMAS


def test_only_imports_are_read_only(project, registry, tmp_path):
    """A connection stays writable for all that writes, and a read-only one stays so whatever it runs."""
    context = StubContext(connections={"db": (registry.connectors["sqlite"], {"file": str(tmp_path / "data.db")})})
    with context.database("db") as db:
        db.execute("DELETE FROM orders WHERE id = 2")
    with context.database("db", read_only=True) as db:
        assert db.read("SELECT COUNT(*) AS n FROM orders")["n"].to_list() == [1]
        with pytest.raises(ActionError, match="can't be changed"):
            db.execute("DELETE FROM orders")


def test_read_only_asks_nothing_of_a_connector_that_cant_do_it():
    """A connector from a plugin has ``connect`` and nothing more: it gives a normal connection."""
    asked = []

    class Plain(Connector):
        def connect(self, settings, ctx, *, create=False):
            asked.append(create)
            return "connection"

    assert Plain().open({}, Context(), read_only=True).raw == "connection"
    assert asked == [False]
    with pytest.raises(ActionError, match="not available"):
        Context().database("none", read_only=True)


class _SqliteFile(Connector):
    """A connector from a plugin, for a SQLite file."""

    id = name = "plugin"
    params = (P.File("file", "File"),)

    def connect(self, settings, ctx, *, create=False):
        return sqlite3.connect(ctx.resolve_path(settings.file))


class _OwnOpen(_SqliteFile):
    """``open`` with the keywords it had before ``read_only``."""

    def open(self, settings, ctx, *, create=False):
        return super().open(settings, ctx, create=create)


class _RequiredCreate(_SqliteFile):
    """``connect`` without a default for ``create``: ``open`` always gives it."""

    def connect(self, settings, ctx, *, create):
        return super().connect(settings, ctx, create=create)


@pytest.mark.parametrize("plugin", [_OwnOpen, _RequiredCreate])
def test_an_import_works_with_a_connector_that_knows_nothing_of_read_only(plugin, project, registry, monkeypatch):
    monkeypatch.setitem(registry.connectors, "plugin", plugin())
    project.add_connection("plugin", "plugin", file="data.db")
    result = import_table(project, registry, connection="plugin", table="orders")
    assert result.first_error is None and result.df["id"].to_list() == [1, 2]


class _Decimals(_SqliteFile):
    """A plugin's connector whose driver gives exact decimals (texts of the table, as Python's
    Decimal), and says that they have 38 digits with 10 decimal places."""

    def connect(self, settings, ctx, *, create=False):
        con = super().connect(settings, ctx, create=create)
        con.row_factory = lambda _cursor, row: tuple(decimal.Decimal(v) if isinstance(v, str) else v for v in row)
        return con

    def dtype_for(self, description):
        return pl.Decimal(38, 10)


def test_exact_decimals_beyond_38_digits_stop_the_import_or_are_rounded(project, registry, monkeypatch, tmp_path):
    """Tafl takes in exact decimals of up to 38 digits. A value with more decimal places than the
    driver's type made Polars end with a crash (1E-39 for 10 decimal places); now the import stops
    with a plain message, or rounds them to fewer decimal places as its setting says."""
    D = decimal.Decimal
    con = sqlite3.connect(tmp_path / "data.db")
    con.execute("CREATE TABLE amounts (amount TEXT)")
    con.executemany("INSERT INTO amounts VALUES (?)", [("-1.23456789012345678E-30",), ("12.5",), (None,)])
    con.commit()
    con.close()
    monkeypatch.setitem(registry.connectors, "plugin", _Decimals())
    project.add_connection("plugin", "plugin", file="data.db")
    result = import_table(project, registry, connection="plugin", table="amounts")
    assert result.first_error == (
        "Column “amount”: an exact decimal holds 38 digits, which Tafl takes in, decimal places included; beside the column's "
        "longest whole part, 36 decimal places fit, and 1 value has more: e.g. -0.00000000000000000000000000000123456789012345678. "
        "The step's setting “Values outside Tafl's ranges” can round them to 36 decimal places"
    )
    assert result.steps[0].remedy == {"outside": "cut"}
    cut = import_table(project, registry, connection="plugin", table="amounts", outside="cut")
    assert cut.first_error is None
    rounded = D("-0.000000000000000000000000000001234568")
    assert cut.df.schema == {"amount": pl.Decimal(38, 36)} and cut.df["amount"].to_list() == [rounded, D("12.5"), None]
    assert cut.steps[0].messages == [
        ("warning", "1 value of [amount] was rounded to 36 decimal places, to fit into the 38 digits of an exact decimal")
    ]
    fitting = sqlite3.connect(tmp_path / "data.db")
    fitting.execute("UPDATE amounts SET amount = '0.1234567890123456789' WHERE amount LIKE '-1.2%'")
    fitting.commit()
    fitting.close()
    exact = import_table(project, registry, connection="plugin", table="amounts")
    assert exact.df.schema == {"amount": pl.Decimal(38, 19)} and exact.df["amount"].to_list() == [D("0.1234567890123456789"), D("12.5"), None]


class _Vancouver(_SqliteFile):
    """A plugin's connector whose driver gives date-times of America/Vancouver (from the texts of
    the table, with their offsets), a time zone whose rules in Tafl are older from 2026-11-01 on."""

    def connect(self, settings, ctx, *, create=False):
        con = super().connect(settings, ctx, create=create)
        zone = ZoneInfo("America/Vancouver")
        con.row_factory = lambda _cursor, row: tuple(dt.datetime.fromisoformat(v).astimezone(zone) if isinstance(v, str) else v for v in row)
        return con

    def dtype_for(self, description):
        return pl.Datetime("us", "America/Vancouver")


def test_a_date_time_of_a_plugins_connection_in_a_period_of_older_rules_stops_with_advice_about_the_database(
    project, registry, monkeypatch, tmp_path
):
    """Not about a file: the database or the plugin can give the column in UTC, or without a time
    zone. No built-in connection gives such a column (SQL Server's datetimeoffset comes in UTC).
    Polars reads the driver's 13:00 (20:00 in UTC by the current rules) by Tafl's rules: 21:00."""
    con = sqlite3.connect(tmp_path / "data.db")
    con.execute("CREATE TABLE times (at TEXT)")
    con.executemany("INSERT INTO times VALUES (?)", [("2026-07-01T19:00:00+00:00",), ("2026-12-01T20:00:00+00:00",)])
    con.commit()
    con.close()
    monkeypatch.setitem(registry.connectors, "plugin", _Vancouver())
    project.add_connection("plugin", "plugin", file="data.db")
    result = import_table(project, registry, connection="plugin", table="times")
    assert result.first_error == (
        "Column “at”: Tafl's rules of the time zone America/Vancouver are older than its current rules, and give other local "
        "times in some periods. 1 value is in such a period, e.g. 2026-12-01 21:00:00 in UTC (the period from 2026-11-01 "
        "09:00:00 to 2027-03-14 10:00:00 in UTC). Read the column in UTC, or as date-times without a time zone, from the "
        "database or the plugin of this step"
    )


def test_an_import_gives_read_only_to_a_connector_that_overrides_connect_read_only(project, registry, monkeypatch):
    opened = []

    class Careful(_SqliteFile):
        def connect_read_only(self, settings, ctx):
            opened.append("connect_read_only")
            return super().connect(settings, ctx)

        def open(self, settings, ctx, *, create=False, read_only=False):
            opened.append(read_only)
            return super().open(settings, ctx, create=create, read_only=read_only)

    monkeypatch.setitem(registry.connectors, "plugin", Careful())
    project.add_connection("plugin", "plugin", file="data.db")
    assert import_table(project, registry, connection="plugin", table="orders").df["id"].to_list() == [1, 2]
    assert opened == [True, "connect_read_only"]


class _OwnOpenWithoutCheck(_SqliteFile):
    """A connection type of a plugin whose own ``open`` connects without ``Connector.open``, with
    a setting that is on or off; it notes each connection that it opens."""

    params = (P.File("file", "File"), P.Bool("trust", "Trust the server certificate", default=True))

    def __init__(self):
        self.opened = []

    def open(self, settings, ctx, *, create=False):
        self.opened.append("open")
        return api_database.Database(self, sqlite3.connect(ctx.resolve_path(settings["file"])))


@pytest.mark.parametrize("stored", ["maybe", 2])
def test_a_connection_type_with_its_own_open_doesnt_connect_with_another_value(stored, project, registry, monkeypatch, tmp_path):
    """A setting that is on or off and holds another value stops every way to the connection
    before the type's own ``open``, by the rule of ``setting_problems``: ``open_database``, the
    connections of a plugin's tests, and a step, which says once which connection it is."""
    connector = _OwnOpenWithoutCheck()
    settings = {"file": str(tmp_path / "data.db"), "trust": stored}
    problem = f"Trust the server certificate: {json.dumps(stored)} is not true or false"
    with pytest.raises(ActionError) as error:
        api_database.open_database(connector, settings, Context())
    assert str(error.value) == problem
    with pytest.raises(ActionError) as error:
        StubContext(connections={"db": (connector, settings)}).database("db", read_only=True)
    assert str(error.value) == problem
    monkeypatch.setitem(registry.connectors, "plugin", connector)
    project.add_connection("own", "plugin", **settings)
    assert import_table(project, registry, connection="own", table="orders").first_error == f"Connection 'own': {problem}"
    assert connector.opened == []
    project.connections[-1].settings["trust"] = "no"
    assert import_table(project, registry, connection="own", table="orders").df["id"].to_list() == [1, 2]
    assert connector.opened == ["open"]


class _CountedConnects(_SqliteFile):
    """A connection type with a setting that is on or off, whose ``connect`` notes each call; it
    opens with ``Connector.open``."""

    params = (P.File("file", "File"), P.Bool("trust", "Trust the server certificate", default=True))

    def __init__(self):
        self.connects = []

    def connect(self, settings, ctx, *, create=False):
        self.connects.append(settings.trust)
        return super().connect(settings, ctx, create=create)


@pytest.mark.parametrize("stored", ["maybe", 2])
def test_a_setting_with_another_value_stops_before_connect_is_called(stored, project, registry, monkeypatch, tmp_path):
    """No connection opens and closes again: ``Connector.open`` checks the settings before it
    calls ``connect``, also when a plugin calls it itself, and so does a step."""
    connector = _CountedConnects()
    settings = {"file": str(tmp_path / "data.db"), "trust": stored}
    with pytest.raises(ActionError) as error:
        connector.open(settings, Context())
    assert str(error.value) == f"Trust the server certificate: {json.dumps(stored)} is not true or false"
    assert connector.connects == []
    monkeypatch.setitem(registry.connectors, "plugin", connector)
    project.add_connection("counted", "plugin", **settings)
    result = import_table(project, registry, connection="counted", table="orders")
    assert result.first_error == f"Connection 'counted': {error.value}" and connector.connects == []
    project.connections[-1].settings["trust"] = "no"
    assert import_table(project, registry, connection="counted", table="orders").df["id"].to_list() == [1, 2]
    assert connector.connects == [False]


def test_a_connector_that_knows_nothing_of_read_only_still_gets_create():
    asked = []

    class Recording(Connector):
        def open(self, settings, ctx, *, create=False):
            asked.append(create)

    api_database.open_database(Recording(), {}, Context(), create=True)
    assert asked == [True]


@pytest.mark.parametrize("keywords", [{}, {"read_only": True}])
def test_a_stub_context_opens_a_connector_that_knows_nothing_of_read_only(keywords, project, tmp_path):
    context = StubContext(connections={"db": (_OwnOpen(), {"file": str(tmp_path / "data.db")})})
    with context.database("db", **keywords) as db:
        assert db.read("SELECT COUNT(*) AS n FROM orders")["n"].to_list() == [2]


def test_an_import_on_a_stub_context_works_with_a_fake_that_is_no_connector(act, project, tmp_path):
    class Fake:
        def open(self, settings, ctx, *, create=False):
            return api_database.Database(Connector(), sqlite3.connect(tmp_path / "data.db"))

    context = StubContext(connections={"db": (Fake(), {})})
    out = act("db.import", params={"connection": "db", "mode": "table", "table": "orders"}, ctx=context)
    assert out["id"].to_list() == [1, 2]


def test_a_stub_context_gives_read_only_to_a_connector_that_overrides_connect_read_only(project, tmp_path):
    opened = []

    class Careful(_SqliteFile):
        def connect_read_only(self, settings, ctx):
            opened.append("connect_read_only")
            return super().connect(settings, ctx)

    context = StubContext(connections={"db": (Careful(), {"file": str(tmp_path / "data.db")})})
    with context.database("db"):
        assert opened == []
    with context.database("db", read_only=True):
        assert opened == ["connect_read_only"]


def test_the_default_for_work_that_only_reads_gives_connect_its_create(tmp_path):
    with _RequiredCreate().open({"file": str(tmp_path / "a.db")}, Context(), read_only=True) as db:
        assert db.read("SELECT 1 AS a")["a"].to_list() == [1]


class _Refuses(Connector):
    """The list of tables ends in ``error``. Errors of the driver get words of this connector."""

    def __init__(self, error):
        self.error = error

    def list_tables(self, conn):
        raise self.error

    def error_message(self, error):
        return f"The driver says: {error}"


@pytest.mark.parametrize("error", [ActionError("Ask the admin for the list of tables"), Cancelled()])
def test_the_list_of_tables_leaves_a_message_of_the_connector_and_stop_as_they_are(error):
    with pytest.raises(type(error)) as raised:
        api_database.Database(_Refuses(error), None).tables()
    assert raised.value is error


def test_the_list_of_tables_puts_an_error_of_the_driver_in_the_words_of_the_connector():
    with pytest.raises(ActionError, match="^The driver says: gone$"):
        api_database.Database(_Refuses(sqlite3.OperationalError("gone")), None).tables()


def test_detect_types_turns_iso_text_into_dates(project, registry):
    result = import_table(project, registry, table="main.orders", detect_types=True)
    assert result.df["day"].to_list() == [dt.date(2025, 1, 1), dt.date(2025, 1, 2)]


def test_detect_types_says_why_long_numbers_stay_text(project, registry):
    query = "SELECT '98765432109876543210' AS id, '12' AS n"
    result = import_table(project, registry, mode="query", query=query, detect_types=True)
    assert result.df.schema == pl.Schema({"id": pl.String, "n": pl.Int64})
    assert result.steps[0].messages == [
        ("warning", "id stays text: its numbers are too long to be kept exactly, e.g. '98765432109876543210'")
    ]


def import_new(project, registry, **params):
    """``import_table`` with a step of this version of the action (``import_table`` makes one of
    version 1, as projects saved before 0.6.4 have it)."""
    table = project.add_table(f"T{len(project.tables) + 1}")
    project.add_step(table, registry.actions["db.import"], {"connection": "db", **params})
    return Engine(project, registry).evaluate(table.id)


def test_detect_types_reads_a_decimal_comma_as_the_csv_import_does(project, registry, tmp_path):
    """123,40 stayed text: only a decimal point was read. With "Detect automatically", the choice
    of a new step, a column whose values show a decimal comma has one, amounts and percentages
    become numbers, as in the CSV import; the log names the columns. A column of values like
    1.000, which fit both, keeps the decimal point."""
    rows = [("123,40", "1.5", "1.234,50 €", "12,5%", "1.000", "0815", "1.234.567"), ("7,00", "2.25", "3,00 €", "1%", "2.000", None, "12")]
    with closing(sqlite3.connect(tmp_path / "data.db")) as con, con:
        con.execute("CREATE TABLE prices (comma TEXT, point TEXT, amount TEXT, share TEXT, either TEXT, code TEXT, big TEXT)")
        con.executemany("INSERT INTO prices VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    assert registry.actions["db.import"].resolve({})["decimal"] == "auto"
    result = import_new(project, registry, table="prices", detect_types=True)
    assert result.df.to_dict(as_series=False) == {
        "comma": [123.4, 7.0], "point": [1.5, 2.25], "amount": [1234.5, 3.0], "share": [0.125, 0.01],
        "either": [1.0, 2.0], "code": ["0815", None], "big": [1234567, 12],
    }  # fmt: skip
    assert result.steps[0].messages == [("info", "Decimal comma in comma, amount, share, big")]
    csv = tmp_path / "prices.csv"
    lines = [";".join(value or "" for value in row[:4] + row[5:]) for row in rows]
    csv.write_text("\n".join(["comma;point;amount;share;code;big", *lines]) + "\n", encoding="utf-8")
    from_csv = registry.actions["csv.import"](None, {"file": str(csv)}, StubContext())
    assert from_csv.select(pl.exclude("code")).rows() == result.df.select("comma", "point", "amount", "share", "big").rows()


_PRICES = {  # as text in a database, and what a step saved before 0.6.4 (version 1) gives
    "comma": (["123,40", "7,00"], ["123,40", "7,00"]),
    "point": (["1.5", "2.25"], [1.5, 2.25]),
    "thousands": (["1,000", "2,500"], [1000.0, 2500.0]),
    "either": (["1.000", "2.000"], [1.0, 2.0]),
    "amount": (["1.234,50 €", "3,00 €"], ["1.234,50 €", "3,00 €"]),
    "share": (["12,5%", "1%"], ["12,5%", "1%"]),
    "code": (["0815", "0816"], ["0815", "0816"]),
    "day": (["2025-01-31", "2025-02-01"], [dt.date(2025, 1, 31), dt.date(2025, 2, 1)]),
}


def _prices(path: Path) -> None:
    with closing(sqlite3.connect(path)) as con, con:
        con.execute(f"CREATE TABLE prices ({', '.join(f'{c} TEXT' for c in _PRICES)})")
        con.executemany(f"INSERT INTO prices VALUES ({', '.join('?' for _ in _PRICES)})", zip(*(t for t, _ in _PRICES.values())))


def test_a_step_saved_before_the_decimal_separator_detects_as_before(project, registry, tmp_path):
    """A step of version 1, as 0.6.3 saved it, also in a file without the step's version, gets
    "Point": it reads only numbers and dates with a decimal point, as it did, so that steps after it
    that turn such texts into numbers themselves (Replace, Change type) give the same results."""
    _prices(tmp_path / "data.db")
    action = registry.actions["db.import"]
    upgraded = {"detect_types": True, "decimal": ".", "datetimeoffset": "text", "outside": "stop"}
    assert action.version == 4 and action.upgrade({"detect_types": True}, 1) == upgraded
    before = {name: values for name, (_text, values) in _PRICES.items()}
    types = {"comma": pl.String, "point": pl.Float64, "thousands": pl.Float64, "either": pl.Float64}  # 1,000: not Int64
    old = import_table(project, registry, table="prices", detect_types=True).df
    assert old.to_dict(as_series=False) == before and {name: old.schema[name] for name in types} == types
    path = project.save(tmp_path / "old.tafl")
    data = json.loads(path.read_text(encoding="utf-8"))
    for table in data["tables"]:
        for step in table["steps"]:
            step.pop("version", None)
    path.write_text(json.dumps(data), encoding="utf-8")
    loaded = Project.load(path)
    again = Engine(loaded, registry).evaluate(loaded.tables[-1].id).df
    assert again.to_dict(as_series=False) == before and again.schema == old.schema


def test_point_and_comma_can_be_chosen(project, registry, tmp_path):
    """Point or Comma: numbers and dates with that decimal separator in every column, as a step of
    version 1 read them with the point; no amounts or percentages."""
    _prices(tmp_path / "data.db")
    point = import_new(project, registry, table="prices", detect_types=True, decimal=".").df
    assert point.to_dict(as_series=False) == {name: values for name, (_text, values) in _PRICES.items()}
    comma = import_new(project, registry, table="prices", detect_types=True, decimal=",").df
    assert comma.select("comma", "point", "thousands", "either", "amount").to_dict(as_series=False) == {
        "comma": [123.4, 7.0], "point": ["1.5", "2.25"], "thousands": [1.0, 2.5], "either": [1000.0, 2000.0],
        "amount": ["1.234,50 €", "3,00 €"],
    }  # fmt: skip


_D = decimal.Decimal


def _text_table(path: Path, table: str, columns: dict[str, list[str]]) -> None:
    """A SQLite table of text columns, for Detect numbers and dates."""
    with closing(sqlite3.connect(path)) as con, con:
        con.execute(f"CREATE TABLE {table} ({', '.join(f'{c} TEXT' for c in columns)})")
        con.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' for _ in columns)})", zip(*columns.values()))


_GAPS = {  # numbers as text, and what Detect automatically gives (None: the text as it is)
    "dollar": (["-$3.00", "$4.00"], [-3.0, 4.0]),
    "euro": (["-€3,00", "€4,00"], [-3.0, 4.0]),
    "comma": ([",5", "1,5"], [0.5, 1.5]),
    "dot": ([".5", "1.5"], [0.5, 1.5]),
    "code": (["00,5", "1,5"], None),
    "codes": (["00.5", "1.5"], None),
    "zero": (["0,5", "1,5"], [0.5, 1.5]),
}


def test_detect_automatically_reads_more_numbers_as_the_csv_import(project, registry, tmp_path):
    """-$3.00, -€3,00, ,5 and .5 are numbers (they stayed text), 00,5 is a code (it became 0.5), and
    a 5,00 € after the first 1,000 values counts (the column stayed text)."""
    _text_table(tmp_path / "data.db", "t", {name: texts for name, (texts, _) in _GAPS.items()})
    _text_table(tmp_path / "data.db", "late", {"amount": [f"{n},50" for n in range(1, 1201)] + ["5,00 €"]})
    result = import_new(project, registry, table="t", detect_types=True)
    assert result.df.to_dict(as_series=False) == {name: texts if new is None else new for name, (texts, new) in _GAPS.items()}
    assert result.steps[0].messages == [("info", "Decimal comma in euro, comma, zero")]
    late = import_new(project, registry, table="late", detect_types=True).df
    assert late.schema["amount"] == pl.Float64 and late["amount"].to_list()[-2:] == [1200.5, 5.0]
    # a step of version 1 (Point), as 0.6.3 saved it, reads them as 0.6.4 did: 00.5 is 0.5 there
    old = import_table(project, registry, table="t", detect_types=True).df
    assert old.to_dict(as_series=False) == {name: [0.5, 1.5] if name == "codes" else texts for name, (texts, _) in _GAPS.items()}
    assert import_table(project, registry, table="late", detect_types=True).df.schema["amount"] == pl.String


_LONG_DECIMALS = {"comma": ["12345678901234,5678", "12345678901234,5677"], "point": ["12345678901234.5678", "1.5"]}


def test_detect_automatically_keeps_the_digits_of_long_decimals(project, registry, tmp_path):
    """As the CSV import: a column with a decimal of more than 15 significant digits becomes exact
    decimals. 12345678901234,5678 and 12345678901234,5677 both became 12345678901234.568."""
    _text_table(tmp_path / "data.db", "t", _LONG_DECIMALS)
    df = import_new(project, registry, table="t", detect_types=True).df
    assert df.schema == {"comma": pl.Decimal(38, 4), "point": pl.Decimal(38, 4)}
    amounts = [_D("12345678901234.5678"), _D("12345678901234.5677")]
    assert df.to_dict(as_series=False) == {"comma": amounts, "point": [amounts[0], _D("1.5")]}


_LONG_WHOLE = {"plain": ["9223372036854775808", "10000000000000000000"], "grouped": ["9.223.372.036.854.775.808", "1.000"]}


def test_detect_automatically_keeps_the_digits_of_long_whole_numbers(project, registry, tmp_path):
    """As the CSV import: whole numbers beyond Int64 become exact decimals. 2^63 and 10^19 became
    decimal numbers, which a CSV export wrote as 9223372036854780000."""
    _text_table(tmp_path / "data.db", "t", _LONG_WHOLE)
    result = import_new(project, registry, table="t", detect_types=True)
    assert result.df.schema == {"plain": pl.Decimal(38, 0), "grouped": pl.Decimal(38, 0)}
    assert result.df.to_dict(as_series=False) == {"plain": [_D(2**63), _D(10**19)], "grouped": [_D(2**63), _D(1000)]}
    assert result.steps[0].messages == [("info", "Decimal comma in grouped")]


def test_a_step_saved_before_0_6_4_reads_numbers_as_before_and_keeps_long_ones_as_text(project, registry, tmp_path):
    """A step of version 1 (Point) reads numbers as 0.6.4 did, with ``dtypes.infer_types``, not with
    the rules of Detect automatically: 1.5, and 2^63 and 10^19 (which a decimal number holds), are
    decimal numbers; with a decimal comma or thousands separators they stay text. A decimal whose
    decimal number has other digits stays text, with a warning: 12345678901234.5678 became
    12345678901234.568 without a message."""
    _text_table(tmp_path / "data.db", "t", _LONG_DECIMALS | _LONG_WHOLE | {"ordinary": ["1.5", "2.25"]})
    result = import_table(project, registry, table="t", detect_types=True)
    assert result.df.to_dict(as_series=False) == {
        "comma": _LONG_DECIMALS["comma"], "point": _LONG_DECIMALS["point"], "plain": [2.0**63, 1e19], "grouped": _LONG_WHOLE["grouped"],
        "ordinary": [1.5, 2.25],
    }  # fmt: skip
    assert result.df.schema["plain"] == pl.Float64 and result.df.schema["ordinary"] == pl.Float64
    assert [message for message in result.steps[0].messages if message[0] == "warning"] == [
        ("warning", "point stays text: its numbers are too long to be kept exactly, e.g. '12345678901234.5678'")
    ]


def test_import_steps_saved_before_the_choice_read_datetimeoffset_as_text(registry):
    """Steps saved by versions 1 and 2 read SQL Server datetimeoffset columns as text with the
    offset, as 0.6.4 did: they keep their results. A new step reads date-times in UTC."""
    action = registry.actions["db.import"]
    assert action.version == 4
    assert action.upgrade({"connection": "x"}, 2) == {"connection": "x", "datetimeoffset": "text", "outside": "stop"}
    assert action.upgrade({"connection": "x"}, 1) == {"connection": "x", "decimal": ".", "datetimeoffset": "text", "outside": "stop"}
    assert action.upgrade({"connection": "x", "datetimeoffset": "utc"}, 3) == {"connection": "x", "datetimeoffset": "utc", "outside": "stop"}
    assert next(p for p in action.params if p.key == "datetimeoffset").default == "utc"


def test_tafl_run_of_an_old_project_is_unchanged(registry, tmp_path, capsys):
    """An old project that turned German amounts into numbers itself (Replace, then Change type)
    gives what 0.6.3 gave. With Detect automatically, its import would give numbers already, and the
    Replace would remove the decimal point of 1234.5."""
    _prices(tmp_path / "data.db")
    project = Project(name="Old")
    project.add_connection("db", "sqlite", file="data.db")
    table = project.add_table("Prices")
    project.add_step(table, "db.import", {"connection": "db", "mode": "table", "table": "prices", "detect_types": True}, version=1)
    replace = {"columns": ["amount", "comma"], "match": "contains", "replacements": [{"find": ".", "replace": ""}, {"find": " €", "replace": ""}]}
    project.add_step(table, registry.actions["text.replace"], replace)
    numbers = [{"column": "amount", "type": "number", "format": ""}, {"column": "comma", "type": "number", "format": ""}]
    project.add_step(table, registry.actions["columns.change_type"], {"columns": numbers, "decimal": ","})
    project.add_step(table, registry.actions["csv.export"], {"file": "out.csv"})
    assert cli.main(["run", str(project.save(tmp_path / "old.tafl"))]) == 0
    assert (tmp_path / "out.csv").read_text(encoding="utf-8-sig").splitlines() == [  # as 0.6.3 wrote it
        "comma;point;thousands;either;amount;share;code;day",
        "123,4;1,5;1000;1;1234,5;12,5%;0815;31.01.2025",
        "7;2,25;2500;2;3;1%;0816;01.02.2025",
    ]


def test_detect_types_keeps_nanoseconds(project, registry, tmp_path):
    """A text column of date-times with nanoseconds became microseconds (08:30:00.000000001 was
    08:30:00); beyond the years of nanoseconds it keeps microseconds, with a warning."""
    with closing(sqlite3.connect(tmp_path / "data.db")) as con, con:
        con.execute("CREATE TABLE stamps (exact TEXT, beyond TEXT)")
        con.executemany("INSERT INTO stamps VALUES (?, ?)", [("2025-01-01 08:30:00.000000001", "2025-01-01 08:30:00.000000001"),
                                                               ("2025-01-01 08:30:00", "1600-01-01 00:00:00")])  # fmt: skip
    result = import_table(project, registry, table="stamps", detect_types=True)
    assert result.df.schema == {"exact": pl.Datetime("ns"), "beyond": pl.Datetime("us")}
    assert result.df["exact"].cast(pl.Int64).to_list() == [1_735_720_200 * 10**9 + 1, 1_735_720_200 * 10**9]
    assert result.df["beyond"].dt.year().to_list() == [2025, 1600]
    assert [m for m in result.steps[0].messages if m[0] == "warning"] == [
        ("warning", "beyond: the digits below a microsecond were cut, e.g. in '2025-01-01 08:30:00.000000001': "
         "nanoseconds fit only from 1677 to 2262, and the column has date-times beyond")
    ]  # fmt: skip


_WIDE_DETECTION = """
import sqlite3
import sys

import polars as pl
from tafl.api.testing import StubContext
from tafl.core import Registry

registry = Registry()
registry.load_builtin()
with sqlite3.connect(sys.argv[1]) as con:
    con.execute("CREATE TABLE wide (" + ", ".join(f"c{i} TEXT" for i in range(2_000)) + ")")
    con.execute("INSERT INTO wide (c0, c1, c2) VALUES ('1,5', '2.5', '7')")
con.close()
ctx = StubContext(connections={"db": (registry.connectors["sqlite"], {"file": sys.argv[1]})})
out = registry.actions["db.import"](None, {"connection": "db", "mode": "table", "table": "wide", "detect_types": True}, ctx)
assert out.width == 2_000 and out.row(0)[:4] == (1.5, 2.5, 7, None), out.row(0)[:4]
assert ctx.messages == [("info", "Decimal comma in c0")], ctx.messages
"""


def test_detect_types_on_a_wide_table(tmp_path):
    """2,000 text columns, the most a SQLite table holds: the detection looks at all of them at
    once, and a deep Polars expression would end the process (in a process of its own, so that such
    an end shows as a failed test)."""
    done = subprocess.run([sys.executable, "-c", _WIDE_DETECTION, str(tmp_path / "wide.db")], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, f"exit code {done.returncode:#x}: {done.stderr[-800:]}"


def test_column_with_mixed_values_becomes_text(project, registry):
    assert import_table(project, registry, table="messy").df["value"].to_list() == ["1", "two", None]


@pytest.mark.parametrize(
    "stored, shown",
    [
        ((5, b"\x01\xff"), ["5", "0x01FF"]),  # bytes(5) would be five zero bytes
        ((-1, b"ab"), ["-1", "0x6162"]),
        (("abc", b"ab"), ["abc", "0x6162"]),
        ((1.5, b"ab"), ["1.5", "0x6162"]),
    ],
)
def test_a_blob_beside_another_kind_of_value_becomes_text(project, registry, tmp_path, stored, shown):
    con = sqlite3.connect(tmp_path / "data.db")
    con.execute("CREATE TABLE mixed (value)")
    con.executemany("INSERT INTO mixed VALUES (?)", [(value,) for value in (*stored, None)])
    con.commit()
    con.close()
    column = import_table(project, registry, table="mixed").df["value"]
    assert column.dtype == pl.String and column.to_list() == [*shown, None]


def test_whole_numbers_beside_decimal_numbers_keep_their_digits(project, registry, tmp_path):
    """SQLite keeps whole and decimal numbers in one column. A decimal number (Float64) keeps 15
    digits: beside a longer whole number that it would round, they become exact decimals."""
    con = sqlite3.connect(tmp_path / "data.db")
    con.execute("CREATE TABLE mixed (id, small, kept)")
    rows = [(2**53 + 1, 1, 2**53), (1.5, 2.5, 0.1), (None, None, None), (-(2**63), 3, -7)]
    con.executemany("INSERT INTO mixed VALUES (?, ?, ?)", rows)
    con.commit()
    con.close()
    df = import_table(project, registry, table="mixed").df
    assert df.schema == pl.Schema({"id": pl.Decimal(38, 1), "small": pl.Float64, "kept": pl.Float64})
    D = decimal.Decimal
    assert df["id"].to_list() == [D("9007199254740993.0"), D("1.5"), None, D("-9223372036854775808.0")]
    assert df["small"].to_list() == [1.0, 2.5, None, 3.0] and df["kept"].to_list() == [2.0**53, 0.1, None, -7.0]
    from tafl.api import make_series

    assert make_series("Id", [10**18, 1e-30]).dtype == pl.Float64  # the whole number as it is
    assert make_series("Id", [10**18 + 1, 1e-30]).to_list() == ["1000000000000000001", "1E-30"]  # beyond 38 digits
    assert make_series("Id", [10**18 + 1, float("inf")]).to_list() == ["1000000000000000001", "Infinity"]


def test_a_tiny_decimal_number_beside_a_long_whole_number_makes_text(project, registry, tmp_path):
    """The exact form of a tiny decimal number (6.62607015E-34) can have more decimal places than the
    38 an exact decimal holds: Polars stopped the import with an error of its own. Such a column
    becomes text, as one with more than 38 digits."""
    con = sqlite3.connect(tmp_path / "data.db")
    con.execute("CREATE TABLE tiny (id INTEGER, value)")
    con.executemany("INSERT INTO tiny VALUES (?, ?)", [(1, 12345678901234567), (2, 6.62607015e-34), (3, None)])
    con.commit()
    con.close()
    result = import_table(project, registry, table="tiny")
    assert result.ok, result.first_error
    assert result.df["value"].to_list() == ["12345678901234567", "6.62607015E-34", None]
    from tafl.api import make_series

    assert make_series("Id", [10**18 + 1, 1e-39]).to_list() == ["1000000000000000001", "1E-39"]
    assert make_series("Id", [2**56, 1e-40, None]).to_list() == ["72057594037927936", "1E-40", None]
    D = decimal.Decimal
    with pytest.raises(ActionError, match="21 decimal places fit, and 1 value has more: e.g. -0.000000000000000000000000000000000000001$"):
        make_series("Id", [D(12345678901234567), D("-1E-39")])
    assert make_series("Id", [10**18 + 1, 1e-38]).to_list() == ["1000000000000000001", "1E-38"]  # 38 places, as before
    assert make_series("Id", [D("0." + "1" * 38)]).dtype == pl.Decimal(38, 38)  # 38 places fit
    assert make_series("Id", [10**18 + 1, 0.5]).to_list() == [D("1000000000000000001.0"), D("0.5")]


@pytest.mark.parametrize(
    "values, dtype, kept, kind",
    [
        ([123456789012, 5, None], pl.Decimal(10, 0), [123456789012, 5, None], pl.Int64),
        ([12345678901234567890, 5, None], pl.Decimal(10, 0), [decimal.Decimal(12345678901234567890), decimal.Decimal(5), None], pl.Decimal(38, 0)),
        ([123456789012, 5, None], pl.Decimal(5, 2), [123456789012.0, 5.0, None], pl.Float64),
        ([12345678901234567, 5, None], pl.Decimal(5, 2), [decimal.Decimal(12345678901234567), decimal.Decimal(5), None], pl.Decimal(38, 0)),
        ([123456789012.0, 5.0, None], pl.Decimal(10, 0), [123456789012, 5, None], pl.Int64),
        ([1.5, 2.0, None], pl.Decimal(10, 0), [1.5, 2.0, None], pl.Float64),  # was [2, 2]
        ([1.125, 2.5, None], pl.Decimal(5, 2), [1.125, 2.5, None], pl.Float64),  # was 1.12
        ([float("inf"), 2.0, None], pl.Decimal(10, 0), [float("inf"), 2.0, None], pl.Float64),
        ([99999, 5, None], pl.Decimal(5, 0), [decimal.Decimal(99999), decimal.Decimal(5), None], pl.Decimal(5, 0)),  # at the limit: as before
        ([100000, 5, None], pl.Decimal(5, 0), [100000, 5, None], pl.Int64),  # just beyond
        ([999.99, 1.0, None], pl.Decimal(5, 2), [decimal.Decimal("999.99"), decimal.Decimal("1.00"), None], pl.Decimal(5, 2)),
        ([999.991, 1.0, None], pl.Decimal(5, 2), [999.991, 1.0, None], pl.Float64),
        ([2.0, -3, None], pl.Decimal(10, 0), [decimal.Decimal(2), decimal.Decimal(-3), None], pl.Decimal(10, 0)),  # 2.0 is 2: as before
    ],
)
def test_a_connectors_decimal_type_too_narrow_for_its_numbers_keeps_them(values, dtype, kept, kind):
    """A plugin's ``dtype_for`` gave a Decimal type that couldn't hold the whole and decimal numbers of
    the driver: Polars emptied them ([123456789012, 5] with Decimal(10, 0) was [empty, 5]) or rounded
    them (1.5 was 2). They are kept as the driver's decimals are: whole numbers, decimal numbers,
    exact decimals of the digits they need (beyond 38 digits, Tafl's range, they stop the reading:
    see the next test). Numbers that the type holds get it, as before."""
    from tafl.api import make_series

    class Cursor:
        description = [("n", None, None, None, None, None, None)]
        rows = [(value,) for value in values]

        def fetchmany(self, size):
            rows, self.rows = self.rows, []
            return rows

    for series in (make_series("n", values, dtype), frame_from_cursor(Cursor(), lambda description: dtype)["n"]):
        assert series.dtype == kind and series.to_list() == kept


def test_whole_numbers_beyond_38_digits_for_a_connectors_decimal_type_stop_the_reading():
    """As the driver's own exact decimals beyond the 38 digits that Tafl takes in (they were text)."""
    from tafl.api import make_series, ranges

    with pytest.raises(ranges.OutsideRange, match=r"^Column “n”: an exact decimal holds 38 digits, which Tafl takes in"):
        make_series("n", [10**39 + 7, 5, None], pl.Decimal(38, 0))


@pytest.mark.parametrize(
    "values, dtype, kept",
    [
        ([10**15 + 1, 0.5, None], pl.Decimal(19, 2), [D("1000000000000001.00"), D("0.50"), None]),  # was ...000.96
        ([9883310005563997, 0.25], pl.Decimal(18, 2), [D("9883310005563997.00"), D("0.25")]),  # was ...996.16
        ([2**53 + 1, -0.5], pl.Decimal(20, 2), [D("9007199254740993.00"), D("-0.50")]),  # beyond 2^53: each value's own text
        ([1234.56, 1.0], pl.Decimal(38, 10), [D("1234.5600000000"), D("1.0000000000")]),  # was 1234.5599999999
        ([0.1, 2.675, -0.0], pl.Decimal(10, 3), [D("0.100"), D("2.675"), D("0.000")]),
        ([123.45, 7], pl.Decimal(5, 2), [D("123.45"), D("7.00")]),  # at the limit
        ([-(2**53 + 1), 0.5], pl.Decimal(20, 2), [D("-9007199254740993.00"), D("0.50")]),  # beyond -2^53: also its own text
        ([1e16, 0.5], pl.Decimal(20, 2), [D("10000000000000000.00"), D("0.50")]),  # written with an exponent: was Float64
        ([-1.5e-6, 2.25, None], pl.Decimal(38, 10), [D("-0.0000015000"), D("2.2500000000"), None]),  # also 1e-6 and below
    ],
)
def test_whole_and_decimal_numbers_keep_their_digits_in_a_connectors_decimal_type(values, dtype, kept):
    """Polars made decimals of a driver's decimal numbers from their binary values, cut at the type's
    places (1234.56 was 1234.5599999999 with 10 places), and of whole numbers beside them through
    decimal numbers (1000000000000001 was 1000000000000000.96). The decimals come from the digits that
    each value shows, also for one written with an exponent (1e16, -1.5e-06); values that the type
    can't hold are kept as before (a decimal number, text)."""
    from tafl.api import make_series

    series = make_series("n", values, dtype)
    assert series.dtype == dtype and series.to_list() == kept
    assert make_series("n", [123.456, 7], pl.Decimal(5, 2)).to_list() == [123.456, 7.0]  # just beyond: a decimal number, as before
    assert make_series("n", [123456.5, 1], pl.Decimal(5, 1)).to_list() == [123456.5, 1.0]  # too long for the type: also
    assert make_series("n", [1.5e-7, 2.5], pl.Decimal(10, 3)).to_list() == [1.5e-7, 2.5]  # with an exponent, beyond the places: also
    assert make_series("n", [1e37, 0.5], pl.Decimal(38, 2)).to_list() == [1e37, 0.5]  # with an exponent, too long: also
    assert make_series("n", [float("nan"), 1.5], pl.Decimal(20, 2)).dtype == pl.Float64  # a Decimal has no NaN


@pytest.mark.parametrize(
    "values, dtype, kept, kind",
    [
        ([D("1.5"), D(2), None], pl.Decimal(10, 0), [1.5, 2.0, None], pl.Float64),  # was [1, 2]
        ([D("-0.25"), D(2), None], pl.Int64, [-0.25, 2.0, None], pl.Float64),  # was [0, 2]
        ([D("1.123456789012345678"), D(2), None], pl.Decimal(20, 2), [D("1.123456789012345678"), D(2), None], pl.Decimal(38, 18)),  # was 1.12
        ([D("1234567890123456789012.34"), D("5.5")], pl.Decimal(20, 2), [D("1234567890123456789012.34"), D("5.5")], pl.Decimal(38, 2)),  # was text
        ([D(12345678901234567890), D(5)], pl.Decimal(10, 0), [D(12345678901234567890), D(5)], pl.Decimal(38, 0)),  # was text
        ([D(7), D(-3), None], pl.Decimal(10, 0), [7, -3, None], pl.Int64),  # whole numbers: as before
        ([D("99999999999999999.99"), D(1)], pl.Decimal(19, 2), [D("99999999999999999.99"), D("1.00")], pl.Decimal(19, 2)),  # at the limit
        ([D("999999999999999999.99"), D(1)], pl.Decimal(19, 2), [D("999999999999999999.99"), D(1)], pl.Decimal(38, 2)),  # just beyond
    ],
)
def test_decimals_beside_a_connectors_type_too_narrow_for_them_keep_their_places(values, dtype, kept, kind):
    """A plugin's ``dtype_for`` gave a Decimal type without decimal places for decimals with some, and
    they were cut (1.5 was 1), or one with fewer places, and Polars rounded them (to 1.12). Such
    decimals keep their digits. A connector whose types are the database's own ones
    (``Connector.types_fit``, as the built-in SQL Server connector) has them taken as they are,
    without looking at each value, as before."""
    from tafl.api import make_series

    assert make_series("n", values, dtype).to_list() == kept and make_series("n", values, dtype).dtype == kind
    whole = [D(n) for n in range(20)]
    assert make_series("n", whole, pl.Int64, types_fit=True).to_list() == make_series("n", whole, pl.Int64).to_list() == list(range(20))


def test_a_connector_whose_types_fit_has_its_decimals_taken_as_they_are(monkeypatch):
    """The built-in SQL Server connector's types are the server's own (a decimal(10, 0) column has whole
    numbers): its decimals are made without looking at each value, as before, which costs nothing.
    The values of another connector are looked at."""
    from tafl.core import Registry

    checked = []
    real = api_database._decimals
    monkeypatch.setattr(api_database, "_decimals", lambda *args, **kwargs: checked.append(kwargs.get("checked")) or real(*args, **kwargs))

    class Raw:
        def cursor(self):
            return self

        description = [("n", decimal.Decimal, None, None, 10, 0, True)]

        def execute(self, sql):
            self.rows = [(D(5),), (D(7),)]

        def fetchmany(self, size):
            rows, self.rows = self.rows, []
            return rows

        def close(self):
            pass

    for connector, fit in ((Registry.default().connectors["sqlserver"], True), (Registry.default().connectors["sqlite"], False)):
        assert connector.types_fit is fit
        connector = type("Plugin", (Connector,), {"types_fit": fit, "dtype_for": lambda self, d: pl.Decimal(10, 0)})()
        assert api_database.Database(connector, Raw()).read("SELECT n").to_dict(as_series=False) == {"n": [5, 7]}
        assert checked.pop() is (not fit)


def test_a_column_of_blobs_stays_binary(project, registry, tmp_path):
    con = sqlite3.connect(tmp_path / "data.db")
    con.execute("CREATE TABLE blobs (value)")
    con.executemany("INSERT INTO blobs VALUES (?)", [(None,), (b"ab",)])
    con.commit()
    con.close()
    column = import_table(project, registry, table="blobs").df["value"]
    assert column.dtype == pl.Binary and column.to_list() == [None, b"ab"]


@pytest.mark.parametrize("name", ["*", "^a.*$", "^x$"])
def test_a_column_named_like_a_pattern_keeps_its_type(name):
    """Polars reads * as all columns and a name like ^a.*$ as a pattern, also while it makes a Series
    of date-times or time spans: such a column of a database (SQL Server's date-times, for example)
    became text."""
    from tafl.api import make_series

    stamp = dt.datetime(2026, 1, 2, 8, 30, 15, 600000)
    columns = [
        ([stamp, None], pl.Datetime("us")),
        ([stamp.replace(tzinfo=dt.UTC), None], None),
        ([dt.timedelta(seconds=5), None], None),
        ([dt.date(2026, 1, 2), dt.time(8, 30)], None),  # two kinds: text
        ([decimal.Decimal("12345678901234567.25"), None], pl.Decimal(20, 2)),
        ([2**70, 1], None),
    ]
    for values, dtype in columns:
        expected = make_series("v", values, dtype)
        got = make_series(name, values, dtype)
        assert (got.name, got.dtype, got.to_list()) == (name, expected.dtype, expected.to_list())

    class Cursor:
        description = [(name, None), ("abc", None)]
        rows = [(stamp, 1), (None, 2)]

        def fetchmany(self, size):
            rows, self.rows = self.rows, []
            return rows

    frame = frame_from_cursor(Cursor())
    assert frame.schema == pl.Schema({name: pl.Datetime("us"), "abc": pl.Int64})
    assert frame.rows() == [(stamp, 1), (None, 2)]


def test_date_times_of_several_time_zones_from_a_driver_become_text():
    """A driver's date-times of several time zones in one column, or with and without one: Polars
    2.2 keeps them as Python objects, which later steps can't sort or change. They become text, as
    with Polars 2.0. Date-times with offsets of UTC become date-times in UTC."""
    from tafl.api import make_series

    berlin, new_york = ZoneInfo("Europe/Berlin"), ZoneInfo("America/New_York")
    zones = [dt.datetime(2024, 1, 1, 10, tzinfo=berlin), dt.datetime(2024, 7, 1, 10, tzinfo=new_york), None]
    assert make_series("At", zones).to_list() == ["2024-01-01 10:00:00+01:00", "2024-07-01 10:00:00-04:00", None]
    mixed = [dt.datetime(2024, 1, 1, 10, tzinfo=dt.UTC), dt.datetime(2024, 1, 1, 10)]
    for dtype in (None, pl.Datetime("us")):
        assert make_series("At", mixed, dtype).to_list() == ["2024-01-01 10:00:00+00:00", "2024-01-01 10:00:00"]
    offsets = [dt.datetime(2024, 1, 1, 10, tzinfo=dt.timezone(dt.timedelta(hours=hours))) for hours in (1, 2)]
    offsets = make_series("At", offsets)
    assert offsets.dtype == pl.Datetime("us", "UTC")
    assert offsets.to_list() == [dt.datetime(2024, 1, 1, 9, tzinfo=dt.UTC), dt.datetime(2024, 1, 1, 8, tzinfo=dt.UTC)]


def test_a_drivers_date_times_and_time_spans_beyond_the_unit_of_their_type_keep_their_values():
    """A value beyond the range of the unit of its type (a date-time after 2262 or a time span of
    more than 292 years in nanoseconds, a time span of more than 292,000 years in microseconds):
    Polars 2.2 makes it empty, 2.0 made it another value (9999-12-31 became 1816-03-29). A coarser
    unit keeps it; a time span beyond the 10,000 years of Tafl's range stops the reading, as before."""
    from tafl.api import make_series, ranges

    late = [dt.datetime(9999, 12, 31), dt.datetime(2024, 1, 1), None]
    series = make_series("At", late, pl.Datetime("ns"))
    assert (series.dtype, series.to_list()) == (pl.Datetime("us"), late)
    zoned = [dt.datetime(9999, 12, 31, tzinfo=dt.UTC), None]
    series = make_series("At", zoned, pl.Datetime("ns", "UTC"))
    assert (series.dtype, series.to_list()) == (pl.Datetime("us", "UTC"), zoned)
    long = [dt.timedelta(days=1), dt.timedelta(days=200_000)]  # 547 years
    series = make_series("Span", long, pl.Duration("ns"))
    assert (series.dtype, series.to_list()) == (pl.Duration("us"), long)
    beyond = [dt.timedelta(days=1), dt.timedelta(days=106_751_992), None]  # beyond microseconds
    for dtype in (None, pl.Duration("us"), pl.Duration("ns")):
        series = make_series("Span", beyond, dtype)
        assert (series.dtype, series.to_list()) == (pl.Duration("ms"), beyond)
        with pytest.raises(ranges.OutsideRange, match="1 time span is longer than the 10,000 years that Tafl takes in"):
            ranges.check_frame(series.to_frame())


def test_a_drivers_times_dates_and_time_spans_keep_their_type_in_a_column_of_another_type():
    """A connector's type of another kind than the driver's values: times, dates and time spans
    keep their own type, as without a type. Polars 2.0 made the times text."""
    from tafl.api import make_series

    times, dates = [dt.time(10, 30, 0, 5), None], [dt.date(2024, 1, 1), None]
    spans = [dt.timedelta(days=1, microseconds=7), None]
    for values, kind, others in [
        (times, pl.Time, [pl.Date, pl.Datetime("us"), pl.Datetime("ns"), pl.Duration("us"), pl.Duration("ns")]),
        (dates, pl.Date, [pl.Time, pl.Duration("us"), pl.Duration("ns")]),
        (spans, pl.Duration("us"), [pl.Date, pl.Time, pl.Datetime("us")]),
    ]:
        for dtype in others:
            series = make_series("v", values, dtype)
            assert (series.dtype, series.to_list()) == (kind, values), dtype


def test_no_two_engines_share_a_read_of_a_database(project, registry, tmp_path):
    """A window keeps its cache for the next project, and a database can't say that it changed:
    the same file opened again, or another project with the same query, reads again."""
    table = project.add_table("T")
    project.add_step(table, "db.import", {"connection": "db", "table": "orders"})
    first = Engine(project, registry)
    assert first.evaluate(table.id).df.height == 2
    con = sqlite3.connect(tmp_path / "data.db")
    con.execute("INSERT INTO orders VALUES (3, 'C', 1.0, '2025-01-03')")
    con.commit()
    con.close()
    assert first.evaluate(table.id).df.height == 2  # from the cache, until Reload data
    second = Engine(project, registry, first.cache)
    assert second.evaluate(table.id).df.height == 3
    snapshot = first.snapshot()
    assert snapshot.reload_token == first.reload_token and snapshot.evaluate(table.id).df.height == 2
    tokens = {first.reload_token, second.reload_token}
    first.reload()
    assert first.reload_token not in tokens and first.evaluate(table.id).df.height == 3


def test_errors(project, registry):
    assert "no such table: nope" in import_table(project, registry, table="nope").first_error
    assert "connection 'other' is not defined" in import_table(project, registry, connection="other", table="x").first_error
    project.connections[0].settings["file"] = "missing.db"
    assert "SQLite file not found" in import_table(project, registry, table="orders").first_error


@pytest.mark.skipif(not os.environ.get("TAFL_TEST_SQLSERVER"), reason="set TAFL_TEST_SQLSERVER (e.g. .\\SQLEXPRESS)")
def test_sqlserver(registry, tmp_path):
    project = Project(name="SqlServer")
    project.add_connection("server", "sqlserver", server=os.environ["TAFL_TEST_SQLSERVER"], database="master")
    table = project.add_table("Databases")
    project.add_step(
        table,
        "db.import",
        {
            "connection": "server",
            "mode": "query",
            "query": "SELECT name, database_id, create_date, CAST(1.5 AS decimal(10,2)) AS dec, "
            "CAST('2025-01-02' AS date) AS d FROM sys.databases",
        },
    )
    result = Engine(project, registry).evaluate(table.id)
    assert result.ok, result.first_error
    assert "master" in result.df["name"].to_list()
    assert result.df.schema == {
        "name": pl.String,
        "database_id": pl.Int64,
        "create_date": pl.Datetime("us"),
        "dec": pl.Float64,
        "d": pl.Date,
    }
    project.tables[0].steps[0].params["query"] = "SELECT * FROM dbo.does_not_exist"
    assert Engine(project, registry).evaluate(table.id).first_error == "Invalid object name 'dbo.does_not_exist'."
    batch = "CREATE TABLE #t (n INT); INSERT INTO #t VALUES (1), (2); SELECT n * 10 AS ten FROM #t"
    project.tables[0].steps[0].params["query"] = batch  # without SET NOCOUNT ON: row counts come first
    assert Engine(project, registry).evaluate(table.id).df["ten"].to_list() == [10, 20]
    project.tables[0].steps[0].params["query"] = "SELECT 1 AS a INTO #u; SELECT CAST('x' AS int) AS b"
    assert "Conversion failed" in Engine(project, registry).evaluate(table.id).first_error  # not an empty table


class _Cursor:
    """A cursor of a database with no end of rows: ``each_batch`` is called for each one."""

    description = (("a", int, None, None, None, None, None),)
    rowcount = -1

    def __init__(self, each_batch):
        self.each_batch = each_batch

    def execute(self, sql):
        pass

    def fetchmany(self, size):
        self.each_batch()
        return [(1,)] * 10

    def close(self):
        pass


class _Endless(Connector):
    """Any database: nothing in the driver looks at Stop or at the free memory."""

    id = name = "endless"

    def __init__(self, each_batch):
        self.each_batch = each_batch

    def connect(self, settings, ctx, *, create=False):
        return self

    def cursor(self):
        return _Cursor(self.each_batch)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


def _endless_import(registry, monkeypatch, each_batch) -> tuple[Engine, str]:
    monkeypatch.setitem(registry.connectors, "endless", _Endless(each_batch))
    project = Project(name="Db")
    project.add_connection("endless", "endless")
    table = project.add_table("T")
    project.add_step(table, "db.import", {"connection": "endless", "mode": "query", "query": "SELECT 1"})
    return Engine(project, registry), table.id


def test_each_batch_of_a_read_gives_way():
    batches = iter([[(1, "a"), (2, "b")], [(3, "c")], []])

    class Rows(_Cursor):
        description = (("n", int, None, None, None, None, None), ("t", str, None, None, None, None, None))

        def fetchmany(self, size):
            return next(batches)

    calls = []
    frame = frame_from_cursor(Rows(None), between=lambda: calls.append("batch"))
    assert frame.to_dict(as_series=False) == {"n": [1, 2, 3], "t": ["a", "b", "c"]} and calls == ["batch", "batch"]
    batches = iter([[(1, "a")], []])
    assert frame_from_cursor(Rows(None)).height == 1


def _batch_sizes(monkeypatch, seconds_of_row, rows: int) -> list[int]:
    """The rows each batch of a read asks for, on a clock that runs only while rows are read.
    ``seconds_of_row``: the time that the row with this number takes."""
    now = [0.0]
    sizes = []

    class Timed(_Cursor):
        def fetchmany(self, size):
            first = sum(sizes)
            sizes.append(size)
            now[0] += sum(seconds_of_row(row) for row in range(first, min(first + size, rows)))
            return [(1,)] * (min(first + size, rows) - min(first, rows))

    monkeypatch.setattr(api_database, "time", SimpleNamespace(perf_counter=lambda: now[0]))
    assert frame_from_cursor(Timed(None)).height == rows
    return sizes


def test_small_rows_come_in_batches_of_a_thousand(monkeypatch):
    sizes = _batch_sizes(monkeypatch, lambda row: 0.000001, 6000)
    assert sizes[:13] == [1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1000, 1000, 1000]


def test_big_rows_come_in_small_batches(monkeypatch):
    """Rows of megabytes: 1,000 of them are gigabytes, and memory and Stop would wait for them all."""
    sizes = _batch_sizes(monkeypatch, lambda row: 0.005, 500)
    assert max(sizes) <= 20 and sum(sizes[:-1]) >= 500


def test_a_batch_gets_small_at_once_when_the_rows_get_big(monkeypatch):
    sizes = _batch_sizes(monkeypatch, lambda row: 0.000001 if row < 5000 else 0.1, 5100)
    assert sizes[-30:] == [1] * 30


def test_a_long_read_keeps_every_row_in_its_place(project, registry):
    many = "WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM c WHERE n < 25000) SELECT n, 'text ' || n AS t FROM c"
    frame = import_table(project, registry, mode="query", query=many).df
    assert frame["n"].to_list() == list(range(1, 25001))
    assert frame["t"].to_list() == [f"text {n}" for n in range(1, 25001)]


def test_the_checks_during_a_read_take_next_to_no_time(tmp_path):
    """Stop and the memory check come often, for rows that are big. Small rows must not pay for it:
    a look at the free memory and at Stop after each batch, and the handler in SQLite."""
    database = tmp_path / "many.db"
    with closing(sqlite3.connect(database)) as con:
        con.execute("CREATE TABLE t (n, s, x)")
        con.executemany("INSERT INTO t VALUES (?, ?, ?)", ((n, f"text {n}", n / 3) for n in range(400_000)))
        con.commit()

    def read(checks: bool) -> float:
        with closing(sqlite3.connect(database)) as con:
            if checks:
                databases._stoppable(con, Context())
            start = time.perf_counter()
            cursor = con.execute("SELECT * FROM t")
            options = {"between": crash.free_memory} if checks else {"batch_size": 50_000}
            assert frame_from_cursor(cursor, **options).height == 400_000
            return time.perf_counter() - start

    times = [(read(False), read(True)) for _ in range(5)]  # by turns: a busy PC slows both alike
    plain, checked = min(plain for plain, _ in times), min(checked for _, checked in times)
    assert checked < 1.3 * plain


def test_stop_ends_a_read_between_two_batches_on_any_database(registry, monkeypatch):
    cancel = threading.Event()
    batches = []

    def each_batch():
        batches.append(1)
        assert len(batches) < 20, "the read goes on"
        if len(batches) == 3:
            cancel.set()

    engine, table = _endless_import(registry, monkeypatch, each_batch)
    with pytest.raises(Cancelled):
        engine.evaluate(table, cancel=cancel)
    assert len(batches) == 3


def test_a_read_stops_when_memory_runs_short_on_any_database(registry, monkeypatch):
    free = [2 * 1024**3]
    batches = []

    def each_batch():
        batches.append(1)
        assert len(batches) < 20, "the read goes on"
        if len(batches) == 3:
            free[0] = 300 * 1024**2

    engine, table = _endless_import(registry, monkeypatch, each_batch)
    engine.cache.put("kept", pl.DataFrame({"a": [1]}))
    monkeypatch.setattr(crash, "free_memory", lambda: free[0])
    monkeypatch.setattr(crash, "_watching", True)
    result = engine.evaluate(table)
    assert result.first_error == (
        "Only 300 MB of memory is free on this computer, so this step stopped (it needs at least 512 MB). Close other "
        "programs, then calculate again."
    )
    assert len(batches) == 3 and len(engine.cache) == 0  # first it lets go of what can be calculated again


@pytest.mark.parametrize("where", ["execute", "fetchmany", "connect"])
def test_a_memory_error_has_a_plain_message(registry, monkeypatch, where):
    """Python's MemoryError has no text: the step ended with an error that said nothing."""

    def no_memory(*args, **options):
        raise MemoryError

    engine, table = _endless_import(registry, monkeypatch, lambda: None)
    monkeypatch.setattr({"connect": _Endless}.get(where, _Cursor), where, no_memory)
    expected = "There is not enough memory for this. Close other programs, then calculate again."
    prefix = "Could not connect to endless: " if where == "connect" else ""
    assert engine.evaluate(table).first_error == prefix + expected


def test_a_memory_error_in_a_command_has_a_plain_message(project, registry, monkeypatch):
    def no_memory(conn, sql):
        raise MemoryError

    monkeypatch.setattr(registry.connectors["sqlite"], "run_script", no_memory)
    table = project.add_table("Command")
    project.add_step(table, "db.import", {"connection": "db", "table": "orders"})
    project.add_step(table, "db.command", {"connection": "db", "sql": "DELETE FROM orders"})
    result = Engine(project, registry).evaluate(table.id, mode="run")
    assert result.first_error == "There is not enough memory for this. Close other programs, then calculate again."


_LONG = "WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM c WHERE n < 400000000) SELECT COUNT(*) AS n FROM c"
# A few rows, but each of them a megabyte: a table of documents
_BIG_ROWS = "WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM c WHERE n < 3000) SELECT randomblob(1000000) AS b FROM c"


def test_stop_ends_a_running_sqlite_query(project, registry):
    """It gives no row for a long time, so there is no batch to stop after."""
    table = project.add_table("Long")
    project.add_step(table, "db.import", {"connection": "db", "mode": "query", "query": _LONG})
    cancel = threading.Event()
    threading.Timer(0.2, cancel.set).start()
    start = time.perf_counter()
    with pytest.raises(Cancelled):
        Engine(project, registry).evaluate(table.id, cancel=cancel)
    assert time.perf_counter() - start < 5


def test_stop_ends_a_read_of_big_rows(project, registry):
    table = project.add_table("Documents")
    project.add_step(table, "db.import", {"connection": "db", "mode": "query", "query": _BIG_ROWS})
    cancel = threading.Event()
    threading.Timer(0.1, cancel.set).start()
    start = time.perf_counter()
    with pytest.raises(Cancelled):
        Engine(project, registry).evaluate(table.id, cancel=cancel)
    assert time.perf_counter() - start < 1.5


def test_a_read_of_big_rows_stops_when_memory_runs_short(project, registry, monkeypatch):
    table = project.add_table("Documents")
    project.add_step(table, "db.import", {"connection": "db", "mode": "query", "query": _BIG_ROWS})
    start = time.perf_counter()
    monkeypatch.setattr(crash, "free_memory", lambda: (2048 if time.perf_counter() - start < 0.1 else 300) * 1024**2)
    monkeypatch.setattr(crash, "_watching", True)
    assert "Only 300 MB of memory is free" in Engine(project, registry).evaluate(table.id).first_error
    assert time.perf_counter() - start < 1.5


def test_stop_ends_a_sqlite_query_whose_steps_take_long(project, registry):
    """It gives no row, and each row of its work takes a few steps of a millisecond."""
    query = _BIG_ROWS.replace("3000", "100000").replace("randomblob(1000000) AS b", "COUNT(randomblob(1000000)) AS n")
    table = project.add_table("Long")
    project.add_step(table, "db.import", {"connection": "db", "mode": "query", "query": query})
    cancel = threading.Event()
    threading.Timer(0.2, cancel.set).start()
    start = time.perf_counter()
    with pytest.raises(Cancelled):
        Engine(project, registry).evaluate(table.id, cancel=cancel)
    assert time.perf_counter() - start < 3


def test_stop_ends_a_running_sqlite_command_and_changes_nothing(project, registry, tmp_path):
    table = project.add_table("Long")
    project.add_step(table, "db.import", {"connection": "db", "table": "orders"})
    project.add_step(table, "db.command", {"connection": "db", "sql": f"CREATE TABLE made AS {_LONG}"})
    before = (tmp_path / "data.db").read_bytes()
    cancel = threading.Event()
    threading.Timer(0.2, cancel.set).start()
    start = time.perf_counter()
    with pytest.raises(Cancelled):
        Engine(project, registry).run([table.id], cancel=cancel)
    assert time.perf_counter() - start < 5
    assert (tmp_path / "data.db").read_bytes() == before


def test_a_sqlite_query_runs_on_when_nobody_stops_it(project, registry):
    query = _LONG.replace("400000000", "300000")
    assert import_table(project, registry, mode="query", query=query).df["n"].to_list() == [300000]


def test_sqlserver_writes_parameters_as_its_own_literals(registry):
    literal = registry.connectors["sqlserver"].literal
    assert literal(dt.date(2026, 10, 15)) == "CAST('2026-10-15' AS date)"  # whatever the server's language
    assert literal(dt.datetime(2026, 10, 15, 8, 30)) == "CAST('2026-10-15T08:30:00.000000' AS datetime2)"
    assert literal("Weiß O'Brien") == "N'Weiß O''Brien'"
    assert [literal(v) for v in (5, 2.5, True, None, -5, -2.5)] == ["5", "2.5", "1", "NULL", "-5", "-2.5"]
    assert registry.connectors["sqlite"].literal(dt.date(2026, 10, 15)) == "'2026-10-15'"
    fill = registry.connectors["sqlserver"].fill_sql
    values = {"Day": Fixed(dt.date(2026, 10, 1), "2026-10-01"), "Rate": Fixed(2.5, "2.50")}
    assert fill("d = {Day} AND r = {Rate} AND t = N'{Day} {Rate}'", values) == (
        "d = CAST('2026-10-01' AS date) AND r = 2.5 AND t = N'2026-10-01 2.50'"
    )


_EXEC = {
    "EXEC dbo.P {Day}": True,
    "exec dbo.P @a = 1, @Day = {Day}": True,
    "EXEC @rc = dbo.P @Day = {Day}": True,
    "INSERT INTO t EXEC dbo.P {Day}": True,
    "EXECUTE sp_executesql N'SELECT @Day', N'@Day date', @Day = {Day}": True,
    "EXEC [dbo].[P] -5, 'x', N'y', 0x1F, 1.5e3, DEFAULT, @v OUTPUT, @w OUT, {N}, {Day}": True,
    "EXEC db..P /* a comment */ {N},\n-- another one\n{Day}": True,
    'EXEC "dbo"."P" @a = [x], @Day = {Day} WITH RECOMPILE': True,
    "EXEC ('SELECT ?', {Day}) AT Server": True,
    "EXECUTE (N'SELECT ?, ?, ?' + @more, @v OUTPUT, {N}, {Day}) AT Server": True,
    "EXEC Out {Day}": True,  # a procedure named Out
    "EXEC @rc = Output {Day}": True,
    "EXEC dbo.P;1 {Day}": True,  # numbered procedures
    "EXEC dbo.P; 1 @Day = {Day}": True,
    "SELECT a, {Day}": False,
    "SELECT {N}, {Day}": False,
    "SELECT * FROM t WHERE x = {Day}": False,
    "DECLARE @d date = {Day}": False,
    "SET @d = {Day}": False,
    "EXEC('SELECT ' + {Day})": False,
    "EXEC (N'SELECT ' + {Day}, 1) AT Server": False,  # a part of the command
    "EXEC (N'SELECT 1') {Day}": False,
    "SELECT * FROM t WHERE x IN ('a', {Day})": False,
    "SELECT COALESCE(@a, {Day})": False,
    "EXEC dbo.P 1\nSELECT {Day}": False,
    "EXEC dbo.P 1; SELECT a, {Day}": False,
    "EXEC dbo.P @a = 1 + {Day}": False,
    "EXEC {Day}": False,
    "{Day}": False,
}


@pytest.mark.parametrize(("sql", "argument"), _EXEC.items())
def test_sqlserver_writes_the_arguments_of_exec_as_constants(registry, sql, argument):
    """SQL Server takes only constants and variables as the arguments of EXEC: there a date is
    '20261001' (read the same in every language setting), elsewhere a typed CAST."""
    fill = registry.connectors["sqlserver"].fill_sql
    filled = fill(sql, {"Day": dt.date(2026, 10, 1), "N": -5})
    written = "'20261001'" if argument else "CAST('2026-10-01' AS date)"
    assert filled == sql.replace("{Day}", written).replace("{N}", "-5")


def test_sqlserver_exec_arguments_by_type(registry):
    fill = registry.connectors["sqlserver"].fill_sql
    values = {
        "Day": dt.date(2026, 10, 1),
        "Stamp": dt.datetime(2026, 10, 1, 8, 30),
        "Milli": dt.datetime(2026, 10, 1, 8, 30, 15, 120000),
        "Micro": dt.datetime(2026, 10, 1, 8, 30, 15, 123456),
        "Name": "O'Brien",
        "N": -5,
        "Rate": 2.5,
        "Yes": True,
        "None": None,
    }
    sql = "EXEC dbo.P {Day}, {Stamp}, {Milli}, {Micro}, {Name}, {N}, {Rate}, {Yes}, {None}; SELECT {Stamp}, {N}"
    assert fill(sql, values) == (
        "EXEC dbo.P '20261001', '2026-10-01T08:30:00.000', '2026-10-01T08:30:15.120', '2026-10-01T08:30:15.123456', "
        "N'O''Brien', -5, 2.5, 1, NULL; SELECT CAST('2026-10-01T08:30:00.000000' AS datetime2), -5"
    )


def test_sqlserver_writes_a_negative_number_in_parentheses_after_times_and_divide(registry):
    """T-SQL ranks a minus sign below * / % and ~: 200 * -10 / 100 would be 200 * -(10 / 100) = 0."""
    fill = registry.connectors["sqlserver"].fill_sql
    sql = "SELECT 200 * {X} / 100, 10 / {X}, 7 % {X}, ~{X}, 2 */* c */ {X}, 2 *-- c\n{X}, 5 - {X}, {X} * 2, -{X}"
    assert fill(sql, {"X": -10}) == (
        "SELECT 200 * (-10) / 100, 10 / (-10), 7 % (-10), ~(-10), 2 */* c */ (-10), 2 *-- c\n(-10), 5 - -10, -10 * 2, - -10"
    )
    assert fill(sql, {"X": 10}) == sql.replace("{X}", "10")
    assert fill("EXEC dbo.P {X}; SELECT 2 * {X}", {"X": -10}) == "EXEC dbo.P -10; SELECT 2 * (-10)"


def test_each_database_reads_the_sql_its_own_way(registry):
    sql = "-- a\rb'c' /* d /* e */ f */"
    assert registry.connectors["sqlserver"].sql_spans(sql) == [(0, 4, "comment"), (6, 9, "text"), (10, 27, "comment")]
    assert registry.connectors["sqlite"].sql_spans(sql) == [(0, 27, "comment")]
    assert registry.connectors["sqlite"].sql_spans("/* d /* e */ 'f' */") == [(0, 12, "comment"), (13, 16, "text")]


def test_sqlite_takes_a_negative_number_where_it_needs_a_constant(registry):
    fill = registry.connectors["sqlite"].fill_sql
    con = sqlite3.connect(":memory:")
    try:
        con.execute(fill("PRAGMA cache_size = {Neg}", {"Neg": -500}))
        assert con.execute("PRAGMA cache_size").fetchone() == (-500,)
        assert con.execute(fill("SELECT 5-{Neg} AS a", {"Neg": -5})).fetchall() == [(10,)]
        # In SQLite only a line feed ends a -- comment: after a carriage return {X} is still in it
        cursor = con.execute(fill("SELECT 1 AS a -- note\r{X}\n, 2 AS b", {"X": "\n, 3 AS injected --"}))
        assert [d[0] for d in cursor.description] == ["a", "b"]
    finally:
        con.close()


def test_a_negative_value_after_a_minus(project, registry, tmp_path):
    """5-{Offset} with Offset = -5 must not become 5--5: the rest of the line would be a comment."""
    con = sqlite3.connect(tmp_path / "data.db")
    con.executescript("CREATE TABLE t (Version INTEGER, Region TEXT); INSERT INTO t VALUES (10, 'EU'), (10, 'US'), (5, 'EU'), (5, 'US');")
    con.close()
    project.parameters = [Parameter("Offset", "-5")]
    table = project.add_table("Delete")
    project.add_step(table, "db.import", {"connection": "db", "mode": "query", "query": "SELECT 5-{Offset} AS v, -{Offset} AS n"})
    project.add_step(table, "db.command", {"connection": "db", "sql": "DELETE FROM t WHERE Version = 5-{Offset} AND Region = 'EU'"})
    result = Engine(project, registry).run([table.id])[table.id]
    assert result.ok, result.first_error
    assert result.df.to_dicts() == [{"v": 10, "n": 5}]
    con = sqlite3.connect(tmp_path / "data.db")
    try:
        assert sorted(con.execute("SELECT * FROM t").fetchall()) == [(5, "EU"), (5, "US"), (10, "US")]
    finally:
        con.close()


def test_sqlite_values_never_change_the_sql(project, registry, tmp_path):
    """SQLite's own reading: /* */ comments don't nest, and a quote inside a variable such as
    $a(') starts no text. Read otherwise, these values would add a column or delete all rows."""
    fill = registry.connectors["sqlite"].fill_sql
    con = sqlite3.connect(":memory:")
    try:
        sql = fill("SELECT /* a /* b */ ' */ , {X} -- ' AS q", {"X": " AS injected --"})
        assert [d[0] for d in con.execute(sql).description] == ["q"]
    finally:
        con.close()
    con = sqlite3.connect(tmp_path / "data.db")
    con.executescript("CREATE TABLE t (x INTEGER); INSERT INTO t VALUES (1), (2);")
    con.close()
    project.parameters = [Parameter("X", "1 OR 1 = 1")]
    table = project.add_table("Delete")
    project.add_step(table, "db.import", {"connection": "db", "table": "orders"})
    project.add_step(table, "db.command", {"connection": "db", "sql": "DELETE FROM t WHERE x = $a(') OR x = {X} -- ')"})
    result = Engine(project, registry).run([table.id])[table.id]
    assert result.ok, result.first_error
    con = sqlite3.connect(tmp_path / "data.db")
    try:
        assert con.execute("SELECT COUNT(*) FROM t").fetchone() == (2,)
    finally:
        con.close()


def test_sqlserver_explains_the_drivers_own_syntax_errors(registry):
    """The ODBC driver reads {…} as an escape before the server sees the SQL; its own error
    says nothing about that."""
    error_message = registry.connectors["sqlserver"].error_message
    driver = "[42000] [Microsoft][ODBC Driver 17 for SQL Server]Syntax error, permission violation, or other nonspecific error"
    assert error_message(Exception("42000", f"{driver} (0) (SQLExecDirectW)")) == (
        "The ODBC driver couldn't read the SQL (Syntax error, permission violation, or other nonspecific error). "
        "It takes {…} outside texts and comments for an ODBC escape such as {fn …}; for the driver a comment "
        "ends at its first */, also in a comment inside another comment."
    )
    server = "[42000] [Microsoft][ODBC Driver 17 for SQL Server][SQL Server]Incorrect syntax near ','. (102) (SQLExecDirectW)"
    assert error_message(Exception("42000", server)) == "Incorrect syntax near ','."


class _Recorder:
    """A connection that keeps the batches it is given (``sent``: all it was given; ``batches``:
    the command's batches, without a check of the transaction at their end), with one open
    transaction (its id 7) that the batches don't end."""

    description = (("n",),)

    def __init__(self):
        self.batches, self.sent = [], []
        self.rowcount, self.row = -1, (1,)

    def cursor(self):
        return self

    def execute(self, sql):
        self.sent.append(sql)
        if _counts(sql):  # the open transactions at the start and after the last batch, the check after a batch
            self.rowcount, self.row = -1, (1, 7) if sql.endswith("CURRENT_TRANSACTION_ID()") else (1,)
            if _checks(sql):
                self.row = (7, 1)  # the same transaction, the marker still there
            return
        self.batches.append(sql.split(databases._TRANSACTION_CHECK.format(count=1))[0])
        self.rowcount = 1

    def fetchone(self):
        return self.row

    def nextset(self):
        return False

    def close(self):
        pass


def _counts(sql: str) -> bool:
    """Whether ``sql`` is what a command sends for the open transactions, at its start or after its
    last batch, or the check of the step's transaction after a batch (no batch of the command)."""
    return sql.endswith(("SELECT @@TRANCOUNT", "SELECT @@TRANCOUNT, CURRENT_TRANSACTION_ID()")) or _checks(sql)


def _checks(sql: str) -> bool:
    """Whether ``sql`` is the check of the step's transaction that follows each batch of a command."""
    return sql.startswith("SELECT CURRENT_TRANSACTION_ID(), OBJECT_ID(N'tempdb..#tafl_step_")


def test_sqlserver_batches_end_only_at_go_lines_outside_texts_and_comments(registry):
    connector = registry.connectors["sqlserver"]
    values = {"Text": "a\nGO\nb", "Note": "*/\nGO\n/*"}
    sql = "INSERT INTO #t VALUES ({Text})\ngo ;\r\nSELECT 1 /* x /* y */\nGO\n */\n  GO  \nSELECT '{Note}', [\nGO\n] -- GO\nGO"
    conn = _Recorder()
    assert connector.run_script(conn, connector.fill_sql(sql, values)) == 3
    assert [batch.strip() for batch in conn.batches] == [
        "INSERT INTO #t VALUES (N'a\nGO\nb')",
        "SELECT 1 /* x /* y */\nGO\n */",
        "SELECT '*/\nGO\n/*', [\nGO\n] -- GO",
    ]
    conn = _Recorder()  # a carriage return ends a -- comment; $a$ is no quote in T-SQL
    connector.run_script(conn, "SELECT 1 -- x\r'\nGO\n'\nGO\nDECLARE @$a$ int; SELECT '$a$'\nGO\nSELECT 2 -- $a$")
    assert [batch.strip() for batch in conn.batches] == ["SELECT 1 -- x\r'\nGO\n'", "DECLARE @$a$ int; SELECT '$a$'", "SELECT 2 -- $a$"]


@pytest.mark.skipif(not os.environ.get("TAFL_TEST_SQLSERVER"), reason="set TAFL_TEST_SQLSERVER (e.g. .\\SQLEXPRESS)")
def test_sqlserver_reads_parameters_back(registry):
    project = Project(name="SqlServer", parameters=[
        Parameter("Day", "2026-10-15"),
        Parameter("Stamp", "2026-10-15 08:30:15.123456"),
        Parameter("Name", "Weiß O'Brien ✓"),
        Parameter("Count", "3000000000"),
        Parameter("Rate", "2.5"),
    ])  # fmt: skip
    project.add_connection("server", "sqlserver", server=os.environ["TAFL_TEST_SQLSERVER"], database="tempdb")
    table = project.add_table("Values")
    query = "SELECT {Day} AS d, {Stamp} AS s, {Name} AS n, {Count} AS c, {Rate} AS r, '{Name}' AS t"
    project.add_step(table, "db.import", {"connection": "server", "mode": "query", "query": query})
    result = Engine(project, registry).evaluate(table.id)
    assert result.ok, result.first_error
    assert result.df.to_dicts() == [{
        "d": dt.date(2026, 10, 15),
        "s": dt.datetime(2026, 10, 15, 8, 30, 15, 123456),
        "n": "Weiß O'Brien ✓",
        "c": 3_000_000_000,
        "r": 2.5,
        "t": "Weiß O'Brien ?",  # inside '...' the text is written as it is: not an N'' text
    }]  # fmt: skip


@pytest.mark.skipif(not os.environ.get("TAFL_TEST_SQLSERVER"), reason="set TAFL_TEST_SQLSERVER (e.g. .\\SQLEXPRESS)")
def test_sqlserver_values_never_change_the_sql(registry):
    project = Project(name="SqlServer", parameters=[
        Parameter("Offset", "-5"),
        Parameter("Text", "a\nGO\nb"),
        Parameter("Note", "x */ , 2 AS injected /* y"),
    ])  # fmt: skip
    project.add_connection("server", "sqlserver", server=os.environ["TAFL_TEST_SQLSERVER"], database="tempdb")
    table = project.add_table("Values")
    query = "SELECT 5-{Offset} AS v, -{Offset} AS n /* a /* b */ c */, {Text} AS t, {Note} AS note"
    project.add_step(table, "db.import", {"connection": "server", "mode": "query", "query": query})
    script = "CREATE TABLE #g (t nvarchar(100));\nINSERT INTO #g VALUES ({Text});\nGO\nINSERT INTO #g SELECT t FROM #g WHERE t = {Text};"
    project.add_step(table, "db.command", {"connection": "server", "sql": script})
    result = Engine(project, registry).run([table.id])[table.id]
    assert result.ok, result.first_error
    assert result.df.to_dicts() == [{"v": 10, "n": 5, "t": "a\nGO\nb", "note": "x */ , 2 AS injected /* y"}]
    assert result.steps[1].messages == [("info", "Done: 2 rows changed")]  # one batch would have failed


@pytest.mark.skipif(not os.environ.get("TAFL_TEST_SQLSERVER"), reason="set TAFL_TEST_SQLSERVER (e.g. .\\SQLEXPRESS)")
def test_sqlserver_reads_texts_and_comments_as_the_server_does(registry):
    """Nested comments, $ in names and a carriage return that ends a -- comment: read another
    way, the value would add a column."""
    project = Project(name="SqlServer", parameters=[Parameter("X", " 1 AS injected --"), Parameter("Day", "2026-10-01")])
    project.add_connection("server", "sqlserver", server=os.environ["TAFL_TEST_SQLSERVER"], database="tempdb")
    table = project.add_table("Values")
    project.add_step(table, "db.import", {"connection": "server", "mode": "query", "query": ""})
    queries = {
        "SELECT 1 AS w /* a /* b */ ' */ , {X} AS q -- '": ["w", "q"],
        "DECLARE @$a$ nvarchar(20) = ' @$a$ '; SELECT @$a$ AS w, {X} AS q -- '": ["w", "q"],
        "SELECT 1 AS w -- note\r, ' \n, {X} AS q -- '": ["w", "Column 2"],
    }
    for query, columns in queries.items():
        table.steps[0].params["query"] = query
        result = Engine(project, registry).evaluate(table.id)
        assert result.ok, result.first_error
        assert result.df.columns == columns
    table.steps[0].params["query"] = "SELECT 1 AS w /* a /* b */ {Day} */"  # the driver ends the comment at */
    assert "ODBC escape" in Engine(project, registry).evaluate(table.id).first_error


@pytest.mark.skipif(not os.environ.get("TAFL_TEST_SQLSERVER"), reason="set TAFL_TEST_SQLSERVER (e.g. .\\SQLEXPRESS)")
def test_sqlserver_exec_arguments_in_every_language(registry):
    """The arguments of EXEC are constants that every language setting reads the same; a CAST
    there would be a syntax error. The control column shows that the setting was in force."""
    connector = registry.connectors["sqlserver"]
    values = {
        "Day": dt.date(2026, 10, 1),
        "Milli": dt.datetime(2026, 10, 1, 8, 30, 15, 120000),
        "Micro": dt.datetime(2026, 10, 1, 8, 30, 15, 123456),
        "N": -5,
        "Name": "Weiß O'Brien",
    }
    columns = "d date, dt datetime, sd smalldatetime, t datetime2, s datetime, n int, x nvarchar(50)"
    selected = "SELECT @d AS d, @dt AS dt, @sd AS sd, @t AS t, @s AS s, @n AS n, @x AS x, CAST('2026-10-02' AS datetime) AS control"
    arguments = "{Day}, {Day}, {Day}, {Micro}, {Milli}, {N}, {Name}"
    named = "@d = {Day}, @dt = {Day}, @sd = {Day}, @t = {Micro}, @s = {Milli}, @n = {N}, @x = {Name}"
    calls = [
        f"EXEC #p {arguments}",
        f"EXECUTE #p {named}",
        "DECLARE @rc int; EXEC @rc = #p {Day}, {Day}, {Day}, @t = {Micro}, @s = {Milli}, @n = {N}, @x = {Name}",
        f"DECLARE @r TABLE ({columns}, control datetime); INSERT INTO @r EXEC #p {arguments}; SELECT * FROM @r",
        f"EXEC sp_executesql N'{selected.replace(chr(39), chr(39) * 2)}', N'@{columns.replace(', ', ', @')}', {named}",
    ]
    expected = (
        dt.date(2026, 10, 1),
        dt.datetime(2026, 10, 1),
        dt.datetime(2026, 10, 1),
        dt.datetime(2026, 10, 1, 8, 30, 15, 123456),
        dt.datetime(2026, 10, 1, 8, 30, 15, 120000),
        -5,
        "Weiß O'Brien",
    )
    settings = {
        "SET LANGUAGE us_english;": dt.datetime(2026, 10, 2),
        "SET LANGUAGE Deutsch;": dt.datetime(2026, 2, 10),
        "SET LANGUAGE british;": dt.datetime(2026, 2, 10),
        "SET LANGUAGE us_english; SET DATEFORMAT dmy;": dt.datetime(2026, 2, 10),
    }
    with connector.open({"server": os.environ["TAFL_TEST_SQLSERVER"], "database": "tempdb"}, Context()) as db:
        db.execute(f"CREATE PROCEDURE #p @{columns.replace(', ', ', @')} AS {selected}")
        for setting, control in settings.items():
            for call in calls:
                row = db.read(connector.fill_sql(f"{setting} {call}", values)).row(0)
                assert row == (*expected, control), (setting, call)
            # Elsewhere a typed CAST: the columns are a date and a datetime2
            typed = db.read(connector.fill_sql(f"{setting} SELECT {{Day}} AS d, {{Micro}} AS t WHERE {{Day}} = '20261001'", values))
            assert typed.schema == {"d": pl.Date, "t": pl.Datetime("us")}
            assert typed.row(0) == (expected[0], expected[3])
            # A value for dynamic SQL goes in as a parameter of it
            dynamic = "DECLARE @Day date = {Day}; EXEC sp_executesql N'SELECT @Day AS d', N'@Day date', @Day = @Day"
            assert db.read(connector.fill_sql(f"{setting} {dynamic}", values)).row(0) == (expected[0],)
        # A text parameter gets the constant; inside quotes the date as it is written everywhere else
        db.execute("CREATE PROCEDURE #label @Label nvarchar(30) AS SELECT @Label AS label")
        assert db.read(connector.fill_sql("EXEC #label @Label = {Day}", values)).row(0) == ("20261001",)
        assert db.read(connector.fill_sql("EXEC #label @Label = '{Day}'", values)).row(0) == ("2026-10-01",)
        # The arguments of EXEC (…) AT a linked server: a CAST there would be a syntax error
        with pytest.raises(ActionError, match="tafl_no_such_server"):
            db.read(connector.fill_sql("EXEC ('SELECT ?, ?', {Day}, {N}) AT tafl_no_such_server", values))
        db.rollback()


@pytest.mark.skipif(not os.environ.get("TAFL_TEST_SQLSERVER"), reason="set TAFL_TEST_SQLSERVER (e.g. .\\SQLEXPRESS)")
def test_sqlserver_arithmetic_with_a_negative_value(registry):
    """The same results as with the value given as a parameter of the query."""
    connector = registry.connectors["sqlserver"]
    terms = ["200 * {X} / 100", "200 + 200 * {X} / 100", "10 / {X} * 2", "100 / {X} / 2", "7 % {X} * 2", "~{X} * 2", "5-{X} * 2"]
    columns = ", ".join(f"{term} AS c{i}" for i, term in enumerate(terms))
    with connector.open({"server": os.environ["TAFL_TEST_SQLSERVER"], "database": "tempdb"}, Context()) as db:
        for x in (-10, -5, -1, 3):
            bound = db.read("SELECT " + columns.replace("{X}", "?"), [x] * len(terms)).row(0)
            assert db.read(connector.fill_sql("SELECT " + columns, {"X": x})).row(0) == bound, x
        assert db.read(connector.fill_sql("SELECT 200 * {X} / 100 AS a", {"X": -10})).row(0) == (-20,)


@pytest.mark.parametrize("mode", ["preview", "run"])
def test_sqlite_import_attaches_no_database(project, registry, tmp_path, monkeypatch, leave_journal, mode):
    """An attached file is open for writing, also from a read-only connection: an ATTACH creates a
    missing file, and recovers one that a journal lies beside."""
    monkeypatch.chdir(tmp_path)
    made, other, named = tmp_path / "made.db", tmp_path / "other.db", tmp_path / "token.txt"
    with closing(sqlite3.connect(other)) as con:
        con.execute("CREATE TABLE t (a)")
    named.write_text("one line", encoding="utf-8")
    leave_journal(other, named)
    for name in (made, other):
        table = project.add_table(name.name)
        project.add_step(table, "db.import", {"connection": "db", "mode": "query", "query": f"ATTACH DATABASE '{name}' AS o"})
        result = Engine(project, registry).evaluate(table.id, mode=mode)
        assert result.first_error == "An import can't ATTACH a database"
    assert not made.exists() and named.exists() and (tmp_path / "other.db-journal").exists()


def test_a_value_the_driver_cant_read_names_its_column():
    """A driver's output converter gives an ActionError for a value it can't read."""
    from tafl.api import make_series

    with pytest.raises(ActionError, match=r"^Convert Value first, e.g. CAST\(\[Value\] AS text\)$"):
        make_series("Value", [None, 1, ActionError("Convert {column} first, e.g. CAST([{column}] AS text)")])


def test_decimals_keep_their_digits():
    """Different IDs never become equal: whole numbers become Int64 when they fit, decimals
    Float64 when it keeps them as they are; otherwise they stay exact (Decimal)."""
    from tafl.api import make_series

    D = decimal.Decimal
    ids = make_series("Id", [D("1234567890123456789"), D("1234567890123456788"), None], pl.Decimal(19, 0))
    assert ids.dtype == pl.Int64 and ids.to_list() == [1234567890123456789, 1234567890123456788, None]
    longer = make_series("Id", [D("12345678901234567891"), D("12345678901234567892")], pl.Decimal(20, 0))
    assert longer.dtype == pl.Decimal(20, 0) and longer.to_list() == [D("12345678901234567891"), D("12345678901234567892")]
    amounts = make_series("Amount", [D("12345678901234.5678"), D("0.1000")], pl.Decimal(18, 4))
    assert amounts.dtype == pl.Decimal(18, 4) and amounts.to_list() == [D("12345678901234.5678"), D("0.1000")]
    assert make_series("Rate", [D("1.10"), D("123.45000000000000000000")], pl.Decimal(38, 20)).to_list() == [1.1, 123.45]
    assert make_series("Rate", [D("1.5"), None]).dtype == pl.Float64  # a driver that gives no type
    assert make_series("Rate", [D("0.12345678901234567"), None]).dtype == pl.Decimal(38, 17)
    assert make_series("N", [D("5")], pl.Int64).to_list() == [5]
    with pytest.raises(ActionError, match="1 value has more before the decimal point: e.g. 1{40}. No number"):  # beyond 38 digits
        make_series("Huge", [D("1" * 40), D("1.5")])
    with pytest.raises(ActionError, match="0 decimal places fit, and 1 value has more: e.g. 1.5$"):  # 38 digits and a decimal place
        make_series("Id", [D("1" * 38), D("1.5")])
    assert make_series("Id", [D("1" * 20), D("NaN")]).to_list() == ["1" * 20, "NaN"]


def test_whole_numbers_beyond_int64_follow_the_rules_of_decimals():
    """A driver can give Python's whole numbers, which have no limit (e.g. for a HUGEINT column).
    Polars made them UInt64 or Int128, which are no standard types, and emptied those beyond
    Int128 without a word. Now they become exact decimals; beyond 38 digits they stop the reading
    (up to 0.7.0 they became text)."""
    from tafl.api import make_series

    D = decimal.Decimal
    for values in ([2**63, 1, None], [-(2**63) - 1, 5], [1] * 200 + [2**100], [10**38 - 1, -(10**38) + 1]):
        exact = make_series("Id", values)
        assert exact.dtype == pl.Decimal(38, 0) and exact.to_list() == [None if v is None else D(v) for v in values]
    for values in ([2**127, 1], [2**128, 1, None], [-(2**127) - 1, 1], [1] * 200 + [2**200], [10**38, 1]):
        with pytest.raises(ActionError, match="more before the decimal point: .*No number of decimal places makes it fit"):
            make_series("Id", values)
    told = make_series("Id", [2**64, 1], pl.Int64)  # a driver that says Int64
    assert told.dtype == pl.Decimal(38, 0) and told.to_list() == [D(2**64), D(1)]
    assert make_series("Id", [2**63 - 1, -(2**63), None]).dtype == pl.Int64  # as before


def test_decimals_beside_other_kinds_of_values_become_text():
    """As any other mix of kinds of values, which the driver of a database without column types
    can give: decimals as they are, a blob as hex digits."""
    from tafl.api import make_series

    D = decimal.Decimal
    mixed = make_series("Value", [D("1.50"), "abc", None, b"\x01\xff", True, dt.date(2025, 1, 31), 7, 2.5])
    assert mixed.dtype == pl.String
    assert mixed.to_list() == ["1.50", "abc", None, "0x01FF", "True", "2025-01-31", "7", "2.5"]
    assert make_series("Value", [D("12.30"), "n/a"], pl.Decimal(10, 2)).to_list() == ["12.30", "n/a"]


def test_sqlserver_fits_values_to_their_columns(registry):
    """As the driver does with date-times: times cut to their column's digits, date-times for a
    date column their date, offsets for datetimeoffset in the driver's form, decimals rounded."""
    fit = registry.connectors["sqlserver"].fit_frame
    df = pl.DataFrame({
        "Time": [dt.time(8, 0, 1, 567891)],
        "Second": [dt.datetime(2026, 10, 2, 8, 30, 1, 999999)],
        "Day": [dt.datetime(2026, 10, 2, 8, 30)],
        "Zoned": pl.Series([dt.datetime(2026, 7, 1, 8, 30, 0, 123456)]).dt.replace_time_zone("Europe/Berlin"),
        "Text": ["2026-10-01T08:30:00.1234567+02:00"],
        "Utc": ["2026-10-01T08:30:00.5Z"],
        "Price": pl.Series([decimal.Decimal("-2.675")], dtype=pl.Decimal(38, 8)),
        "Rate": pl.Series([decimal.Decimal("1.5")], dtype=pl.Decimal(38, 8)),
        "Other": ["x"],
    })  # fmt: skip
    types = {
        "Time": "time(3)", "Second": "datetime2(0)", "Day": "date", "Zoned": "datetimeoffset(2)",
        "Text": "datetimeoffset(3)", "Utc": "datetimeoffset(0)", "Price": "decimal(10,2)", "Rate": "float",
    }  # fmt: skip
    assert fit(df, types).row(0) == (
        dt.time(8, 0, 1, 567000), dt.datetime(2026, 10, 2, 8, 30, 1), dt.date(2026, 10, 2), "2026-07-01 08:30:00.12 +02:00",
        "2026-10-01 08:30:00.123 +02:00", "2026-10-01 08:30:00 +00:00", decimal.Decimal("-2.68"), 1.5, "x",
    )  # fmt: skip
    assert fit(df, {}).equals(df)


def test_sqlserver_rounds_decimals_half_away_from_zero(registry):
    """As SQL Server rounds a decimal for a column with fewer decimal places: 1.005 is 1.01 in a
    decimal(10,2), not 1.00 (half to even), so that keys find the rows it rounded itself."""
    fit = registry.connectors["sqlserver"].fit_frame
    D = decimal.Decimal
    df = pl.DataFrame({
        "Price": pl.Series([D(v) for v in ("1.005", "-0.005", "2.675", "0.125", "1.015", "-2.665", "1.004")], dtype=pl.Decimal(10, 3)),
        "Fee": pl.Series([*(D(v) for v in ("1.00005", "-0.00005", "2.00015", "0.00004", "1", "-1.00015")), None], dtype=pl.Decimal(12, 5)),
        "Huge": pl.Series([D("9" * 37 + ".5"), D("-" + "9" * 37 + ".5"), D("0.5"), D("2.5"), D("1.4"), D("-1.5"), None], dtype=pl.Decimal(38, 1)),
    })  # fmt: skip
    fitted = fit(df, {"Price": "decimal(10,2)", "Fee": "money", "Huge": "numeric(38,0)"})
    assert fitted["Price"].to_list() == [D(v) for v in ("1.01", "-0.01", "2.68", "0.13", "1.02", "-2.67", "1.00")]
    assert fitted["Fee"].to_list() == [*(D(v) for v in ("1.0001", "-0.0001", "2.0002", "0.0000", "1.0000", "-1.0002")), None]
    # A carry beyond the 38 digits of the decimal before the cast: rounded one by one
    assert fitted["Huge"].to_list() == [D("1" + "0" * 37), D("-1" + "0" * 37), D("1"), D("3"), D("1"), D("-2"), None]
    assert fitted.schema == {"Price": pl.Decimal(38, 2), "Fee": pl.Decimal(38, 4), "Huge": pl.Decimal(38, 0)}
    unchanged = fit(df, {"Price": "decimal(10,3)", "Fee": "decimal(20,6)"})
    assert unchanged["Price"].equals(df["Price"]) and unchanged["Fee"].equals(df["Fee"])


def _fit_decimals(values: list, dtype: pl.Decimal, kind: str) -> pl.Series:
    """Exact decimals for a SQL Server column of this type, as an export checks and fits them."""
    df, names, types = pl.DataFrame({"V": pl.Series(values, dtype=dtype)}), {"V": "V"}, {"V": kind}
    databases._check_whole_numbers(df, names, types, "dbo.T")
    df = databases._fit_decimals(df, names, types, "dbo.T", "sqlserver")
    df = databases._fit_whole_numbers(df, names, types, "dbo.T", "sqlserver")
    return databases._fit_lengths(df, names, types, "dbo.T", [])["V"]


@pytest.mark.parametrize(
    ("values", "dtype", "kind", "expected"),
    [
        (["2.00", "-3.00", None], pl.Decimal(10, 2), "int", [2, -3, None]),
        (["1.00", "0.00"], pl.Decimal(10, 2), "bit", [1, 0]),
        (["99999999999999999999"], pl.Decimal(20, 0), "decimal(20,0)", ["99999999999999999999"]),
        (["1.50", None], pl.Decimal(10, 2), "nvarchar(10)", ["1.50", None]),  # the same text on every PC
        (["-0.05"], pl.Decimal(10, 2), "varchar(max)", ["-0.05"]),
        (["999.994"], pl.Decimal(10, 3), "decimal(5,2)", ["999.994"]),  # rounded later: 999.99 fits
        (["0.5"], pl.Decimal(10, 1), "decimal(2,2)", ["0.5"]),
        (["922337203685477.5807"], pl.Decimal(38, 4), "money", ["922337203685477.5807"]),
        (["1.5"], pl.Decimal(10, 1), "float", ["1.5"]),  # fit_frame makes it a float
    ],
)
def test_sqlserver_exact_decimals_fit_their_columns(values, dtype, kind, expected):
    D = decimal.Decimal
    fitted = _fit_decimals([None if v is None else D(v) for v in values], dtype, kind)
    assert [None if v is None else str(v) for v in fitted.to_list()] == [None if v is None else str(v) for v in expected]


@pytest.mark.parametrize(
    ("values", "dtype", "kind", "message"),
    [
        (["2.00", "1.50"], pl.Decimal(10, 2), "int", "The column V of dbo.T holds whole numbers (int), but V has decimals (e.g. 1.50): "
         "they would be cut off. Round them first, e.g. ROUND([V]), or change the column's type in the database."),
        (["12345678901"], pl.Decimal(20, 0), "int", "The column V of dbo.T holds whole numbers from -2,147,483,648 to "
         "2,147,483,647 (int), but V has others (e.g. 12345678901). Change the column's type in the database, e.g. to bigint."),
        (["2.00"], pl.Decimal(10, 2), "bit", "The column V of dbo.T holds 0 and 1 (bit), but V has others (e.g. 2). Change the "
         "column's type in the database, e.g. to int."),
        (["1234.50"], pl.Decimal(10, 2), "nvarchar(3)", "The column V of dbo.T holds texts of up to 3 characters (nvarchar(3)), "
         "but V has longer ones (e.g. “1234.50”, 7 characters). Shorten them first, e.g. LEFT([V], 3), or make the column "
         "longer in the database."),
        (["1.00", "-12345.67"], pl.Decimal(10, 2), "decimal(5,2)", "The column V of dbo.T holds numbers of up to 3 digits before "
         "the decimal point (decimal(5,2)), but V has longer ones (e.g. -12345.67). Make the column wider in the database, "
         "e.g. decimal(38, 2)."),
        (["999.995"], pl.Decimal(10, 3), "decimal(5,2)", "The column V of dbo.T holds numbers of up to 3 digits before the "
         "decimal point (decimal(5,2)), but V has longer ones (e.g. 999.995). Make the column wider in the database, e.g. "
         "decimal(38, 2)."),  # 1000.00 when it is rounded as SQL Server rounds it
        (["1.5"], pl.Decimal(10, 1), "numeric(2,2)", "The column V of dbo.T holds numbers between -1 and 1 (numeric(2,2)), but V "
         "has others (e.g. 1.5). Make the column wider in the database, e.g. decimal(38, 2)."),
        (["214748.3648"], pl.Decimal(10, 4), "smallmoney", "The column V of dbo.T holds numbers from -214,748.3648 to "
         "214,748.3647 (smallmoney), but V has others (e.g. 214748.3648). Change the column's type in the database, e.g. "
         "to decimal(38, 4)."),
    ],
)
def test_sqlserver_exact_decimals_that_dont_fit_name_their_column(values, dtype, kind, message):
    """The driver's words named no column: "Converting decimal loses precision" (also for a text
    column, which takes them now), a long text about the TDS protocol, "A value doesn't fit…"."""
    with pytest.raises(ActionError) as error:
        _fit_decimals([decimal.Decimal(v) for v in values], dtype, kind)
    assert str(error.value) == message


@pytest.mark.parametrize(
    ("value", "dtype", "shown"),
    [
        ("9" * 36 + ".50", pl.Decimal(38, 2), "9" * 36 + ".50"),  # rounded, it needs 37 digits before the point
        ("0.0000000001", pl.Decimal(38, 10), "0.0000000001"),  # Python writes 1E-10
        ("-2.5", pl.Decimal(10, 1), "-2.5"),
    ],
)
def test_sqlserver_decimals_for_a_whole_number_column_are_shown_as_tafl_writes_them(value, dtype, shown):
    """The check of decimal places stopped with Polars' "overflow in decimal rounding: result
    doesn't fit Decimal(38, 2)" for a value of 36 digits before the point, and showed small ones as
    Python writes them (1E-10). Whole values pass: their range is checked later."""
    df = pl.DataFrame({"V": pl.Series([decimal.Decimal(value), None], dtype=dtype)})
    with pytest.raises(ActionError) as error:
        databases._check_whole_numbers(df, {"V": "V"}, {"V": "int"}, "dbo.T")
    assert str(error.value) == (
        f"The column V of dbo.T holds whole numbers (int), but V has decimals (e.g. {shown}): they would be cut off. Round them "
        "first, e.g. ROUND([V]), or change the column's type in the database."
    )
    whole = pl.DataFrame({"V": pl.Series([decimal.Decimal("9" * 36 + ".00")], dtype=pl.Decimal(38, 2))})
    databases._check_whole_numbers(whole, {"V": "V"}, {"V": "int"}, "dbo.T")


def test_sqlserver_reads_texts_for_date_columns_with_the_rule_of_change_type():
    """The driver read texts for date and time columns in Add (ISO only), and the keyed modes sent
    them to the server, which read them with its session's date format (01.10.2026 was 10 January).
    Now Tafl reads them in every mode, as Change type / format does without a format, and writes
    the dates, date-times and times; a datetimeoffset column keeps the offset of a text."""
    D = dt.datetime
    df = pl.DataFrame({
        "Day": ["01.10.2026", " 2026-10-02 ", "  ", None, "1.10.26 08:30"],
        "At": ["01.10.2026 08:00", "2026-10-01T08:30:15", "", None, "2026-10-01 08:00:00.5"],
        "Clock": ["08:00", "8:5", "08:00:00.1234567", "", None],
        "Moment": ["01.10.2026 08:00 +02:00", "2026-10-01T08:00:00.1234567Z", "2026-10-01 08:00:00.5", "2026-10-01 08:00-0530", None],
        "Note": ["01.10.2026", "x", "", None, "y"],
    })  # fmt: skip
    types = {"Day": "date", "At": "datetime2(3)", "Clock": "time(7)", "Moment": "datetimeoffset(7)", "Note": "nvarchar(20)"}
    read, texts = databases._read_date_texts(df, {c: c for c in df.columns}, types, "dbo.T", "sqlserver")
    assert read["Day"].to_list() == [dt.date(2026, 10, 1), dt.date(2026, 10, 2), None, None, dt.date(2026, 10, 1)]
    assert read["At"].to_list() == [D(2026, 10, 1, 8), D(2026, 10, 1, 8, 30, 15), None, None, D(2026, 10, 1, 8, 0, 0, 500000)]
    assert read["Clock"].to_list() == ["08:00:00.0000000", "08:05:00.0000000", "08:00:00.1234567", None, None]  # time(7): all 7 digits
    assert read["Moment"].to_list() == [
        "2026-10-01 08:00:00 +02:00", "2026-10-01 08:00:00.1234567 +00:00", "2026-10-01 08:00:00.5", "2026-10-01 08:00:00 -05:30", None,
    ]  # fmt: skip
    assert read["Note"].equals(df["Note"])
    # for the warnings of digits of a second that are cut: how many texts had them, the first one, its row
    assert texts == {"At": (0, "", -1), "Clock": (0, "", -1), "Moment": (0, "", -1)}
    assert databases._read_date_texts(df, {c: c for c in df.columns}, types, "T", "sqlite")[0].equals(df)  # SQL Server only


@pytest.mark.parametrize(
    ("kind", "texts", "expected"),
    [
        ("date", ["20261001", "2026-10-01T08:30", "2026-10-01T23:30:00-05:00", "20261001 08:30:15.5"], [dt.date(2026, 10, 1)] * 4),
        ("datetime2(3)", ["2026-10-01T08:30", "20261001", "20261001 08:30:15", "2026-10-01T08:30:15.123Z", "2026-10-01 08:30:15 +02:00"],
         [dt.datetime(2026, 10, 1, 8, 30), dt.datetime(2026, 10, 1), dt.datetime(2026, 10, 1, 8, 30, 15),
          dt.datetime(2026, 10, 1, 8, 30, 15, 123000), dt.datetime(2026, 10, 1, 8, 30, 15)]),  # an offset: the local time it names
        ("time(3)", ["2026-10-01T08:30:15.25", "20261001", "08:30"], [dt.time(8, 30, 15, 250000), dt.time(0), dt.time(8, 30)]),
        ("datetimeoffset(3)", ["2026-10-01T08:30", "20261001 08:30+02:00", "2026-10-01T08:30:15.5Z"],
         ["2026-10-01 08:30:00", "2026-10-01 08:30:00 +02:00", "2026-10-01 08:30:15.5 +00:00"]),
    ],
)
def test_sqlserver_reads_iso_8601_texts_for_date_columns(kind, texts, expected):
    """Every form of ISO 8601, which means the same in every language: with T or a space, with or
    without seconds, 20261001 for a date; texts of these forms that SQL Server read worked in 0.6.4
    in some modes, and must not stop an export now. The rule of Change type reads only some of them."""
    read = databases._read_date_texts(pl.DataFrame({"V": texts}), {"V": "V"}, {"V": kind}, "dbo.T", "sqlserver")[0]
    assert read["V"].to_list() == expected


@pytest.mark.parametrize("kind", ["datetime", "smalldatetime", "datetime2(0)", "datetime2(3)", "datetime2(7)"])
def test_sqlserver_reads_a_time_alone_as_on_1_january_1900(kind):
    """As SQL Server converts it (CAST('08:30' AS datetime) is 1900-01-01 08:30): tables made before
    SQL Server had a time type keep times so. In 0.6.4, Update and Upsert wrote such texts so (the
    server read them), and Add refused them. A date and time keeps its own date."""
    texts = [" 08:30 ", "8:5", "08:30:15.5", "2026-10-01 08:30", None]
    read = databases._read_date_texts(pl.DataFrame({"V": texts}), {"V": "V"}, {"V": kind}, "dbo.T", "sqlserver")[0]
    if kind == "datetime2(7)":  # as a text, with all 7 digits of a second
        expected = ["1900-01-01 08:30:00.0000000", "1900-01-01 08:05:00.0000000", "1900-01-01 08:30:15.5000000", "2026-10-01 08:30:00.0000000"]
    else:
        expected = [dt.datetime(1900, 1, 1, 8, 30), dt.datetime(1900, 1, 1, 8, 5), dt.datetime(1900, 1, 1, 8, 30, 15, 500000),
                    dt.datetime(2026, 10, 1, 8, 30)]  # fmt: skip
    assert read["V"].to_list() == [*expected, None]


@pytest.mark.parametrize(
    ("kind", "texts", "message"),
    [
        ("date", ["2026-10-01", "2026-13-01", "32.01.2026"], "holds dates (date), but V has texts that are no date (e.g. “2026-13-01”; 2 "
         "texts like it). Write them as 31.12.2025, 2025-12-31 or 20251231, or change them to dates first (Change type / format, with "
         "their format)."),
        ("datetime", ["12/31/2025 08:30"], "holds dates and times (datetime), but V has texts that are no date and time (e.g. "
         "“12/31/2025 08:30”). Write them as 31.12.2025 08:30 or 2025-12-31T08:30:00, or change them to date-times first (Change "
         "type / format, with their format)."),
        ("smalldatetime", ["2025-12-31 08:30 PM"], "holds dates and times (smalldatetime), but V has texts that are no date and time (e.g. "
         "“2025-12-31 08:30 PM”)"),
        ("datetime2(0)", ["08:30 PM"], "holds dates and times (datetime2(0)), but V has texts that are no date and time (e.g. “08:30 PM”)"),
        ("date", ["08:30"], "holds dates (date), but V has texts that are no date (e.g. “08:30”)"),
        ("time(0)", ["08:30 PM"], "holds times (time(0)), but V has texts that are no time (e.g. “08:30 PM”). Write them as 08:30, 08:30:15 "
         "or 08:30:15.250."),
        ("datetimeoffset(0)", ["2026-10-01 08:00 +15:00"], "holds dates and times with their offset from UTC (datetimeoffset(0)), but V has "
         "texts that are no date and time (e.g. “2026-10-01 08:00 +15:00”). Write them as 31.12.2025 08:30 +01:00 or "
         "2025-12-31T08:30:00+01:00."),
        ("datetimeoffset(0)", ["08:30"], "holds dates and times with their offset from UTC (datetimeoffset(0)), but V has texts that are no "
         "date and time (e.g. “08:30”)"),
    ],
)
def test_sqlserver_a_text_that_is_no_date_names_its_column(kind, texts, message):
    """Before, the driver refused it in Add without naming the column, and the server read it in
    the keyed modes, also as another date, or as 1900-01-01 for an empty text. Forms whose meaning
    depends on the language or the date format, and a time without a date for a date or a
    datetimeoffset column."""
    df = pl.DataFrame({"V": texts})
    with pytest.raises(ActionError) as error:
        databases._read_date_texts(df, {"V": "V"}, {"V": kind}, "dbo.T", "sqlserver")
    assert str(error.value).startswith(f"The column V of dbo.T {message}")


@pytest.mark.parametrize(
    ("values", "kind", "warning"),
    [
        ([dt.datetime(2026, 10, 1, 8, 0, 0, 500000), dt.datetime(2026, 10, 1, 8, 0, 1)], "datetime2(0)",
         "V: 1 value was cut to whole seconds (e.g. 2026-10-01 08:00:00.500 is 2026-10-01 08:00:00): the column V of dbo.T holds no "
         "parts of a second (datetime2(0))"),
        (["08:00:00.5", "08:00:01.25", "08:00:02"], "time(0)",
         "V: 2 values were cut to whole seconds (e.g. '08:00:00.5' is 08:00:00): the column V of dbo.T holds no parts of a second (time(0))"),
        ([dt.time(8, 0, 0, 123456)], "time(3)",
         "V: 1 value was cut to milliseconds (e.g. 08:00:00.123456 is 08:00:00.123): the column V of dbo.T holds 3 digits of a second (time(3))"),
        ([dt.datetime(2026, 10, 1, 8, 0, 0, 123456)], "datetime", None),  # 1/300 s and whole minutes: the column's own rule
        ([dt.datetime(2026, 10, 1, 8, 0, 29, 500000)], "smalldatetime", None),
        ([dt.datetime(2026, 10, 1, 8, 0, 0, 123456), dt.datetime(2026, 10, 1, 8, 0, 0, 123450)], "datetime2(5)",
         "V: 1 value was cut to 5 digits of a second (e.g. 2026-10-01 08:00:00.123456 is 2026-10-01 08:00:00.123450): the column V of "
         "dbo.T holds 5 digits of a second (datetime2(5))"),
        (["2026-10-01 08:00:00.5 +02:00"], "datetimeoffset(0)",
         "V: 1 value was cut to whole seconds (e.g. '2026-10-01 08:00:00.5 +02:00' is 2026-10-01 08:00:00 +02:00): the column V of "
         "dbo.T holds no parts of a second (datetimeoffset(0))"),
        (["2026-10-01T08:00:00.123456789"], "datetime2(7)",
         "V: 1 value was cut to 7 digits of a second (e.g. '2026-10-01T08:00:00.123456789' is 2026-10-01 08:00:00.1234567): the "
         "column V of dbo.T holds 7 digits of a second (datetime2(7))"),
        (["2026-10-01 08:00:00.1234567", "20261001"], "datetime2(7)", None),  # a text keeps its 7 digits
        ([dt.datetime(2026, 10, 1, 8, 0, 0, 123456)], "datetime2(7)", None),
        ([dt.datetime(2026, 10, 1, 8, 0, 0, 120000), dt.datetime(2026, 10, 1, 8)], "datetime2(2)", None),  # nothing to cut
        ([dt.datetime(2026, 10, 1, 8, 0, 0, 500000)], "date", None),  # a date column keeps the date, as before
        (["2026-10-01 08:00:00.1234567 +02:00"], "datetimeoffset(7)", None),  # the driver reads a text's 7 digits
    ],
)
def test_sqlserver_warns_of_digits_of_a_second_that_are_cut(values, kind, warning):
    """Fractions of a second beyond the column: Add refused texts with a wrong message ("a text is
    too long"), Update and Upsert rounded them (08:00:00.5 was 08:00:01), date-times were cut
    without a word. Now every mode cuts them, as the driver does, and says so."""
    df, names, types = pl.DataFrame({"V": values}), {"V": "V"}, {"V": kind}
    df, texts = databases._read_date_texts(df, names, types, "dbo.T", "sqlserver")
    assert databases._cut_seconds(df, types, texts, names, "dbo.T") == ([warning] if warning else [])


def test_sqlserver_one_digit_seconds_keep_their_parts_of_a_second():
    """The rule of Change type reads 8:5:3.25 as 08:05:03.250, but the parts of a second of a text
    were looked for only after two digits of seconds: for a time(7) column the text became
    08:05:03 without a word, and a time(0) column cut .25 without the warning."""
    df = pl.DataFrame({"T7": ["8:5:3.25", "08:30:5.1234567"], "T0": ["8:5:3.25", "08:30:05"], "D7": ["8:5:3.25", "08:30"]})
    types, names = {"T7": "time(7)", "T0": "time(0)", "D7": "datetime2(7)"}, {"T7": "T7", "T0": "T0", "D7": "D7"}
    read, texts = databases._read_date_texts(df, names, types, "dbo.T", "sqlserver")
    assert read["T7"].to_list() == ["08:05:03.2500000", "08:30:05.1234567"]
    assert read["D7"].to_list() == ["1900-01-01 08:05:03.2500000", "1900-01-01 08:30:00.0000000"]
    assert databases._cut_seconds(read, types, texts, names, "dbo.T") == [
        "T0: 1 value was cut to whole seconds (e.g. '8:5:3.25' is 08:05:03): the column T0 of dbo.T holds no parts of a second (time(0))"
    ]


def test_sqlserver_warns_once_of_digits_of_a_second_cut_in_several_columns():
    """One warning for all columns, with how many values and an example for each of the first 3,
    then how many more columns: a wide export gave a warning for each column."""
    moment, whole = dt.datetime(2026, 10, 1, 8, 0, 0, 500000), dt.datetime(2026, 10, 1, 8)
    df = pl.DataFrame({
        "A": [moment, moment], "B": [dt.time(8, 0, 0, 250000), dt.time(8)], "C": ["08:00:00.25", "08:00"], "D": [moment, whole],
        "E": [whole, moment], "F": [whole, whole],
    })  # fmt: skip
    types = {"A": "datetime2(0)", "B": "time(1)", "C": "time(0)", "D": "datetime2(0)", "E": "datetimeoffset(0)", "F": "datetime2(0)"}
    names = {c: c for c in df.columns}
    df, texts = databases._read_date_texts(df, names, types, "dbo.T", "sqlserver")
    assert databases._cut_seconds(df, types, texts, names, "dbo.T") == [
        "Parts of a second that their columns don't hold were cut in 5 columns: A: 2 values to whole seconds (e.g. 2026-10-01 "
        "08:00:00.500 is 2026-10-01 08:00:00; datetime2(0)); B: 1 value to 1 digit of a second (e.g. 08:00:00.250 is "
        "08:00:00.200; time(1)); C: 1 value to whole seconds (e.g. '08:00:00.25' is 08:00:00; time(0)); and 2 more columns."
    ]


def test_sqlserver_datetimeoffset_is_read_as_a_moment_in_utc(registry):
    """It was text with 6 digits of a second (2026-10-01T08:00:01.123456+02:00); a new step reads
    a date-time in UTC (a step can still choose the text). pyodbc describes it as text: with
    digits of a second it has a scale, without them it looks like a text of 26 characters; its
    values decide, as the step's converter gives them, and the step decides for an empty column."""
    import struct

    dtype_for = registry.connectors["sqlserver"].dtype_for
    assert dtype_for(("a", str, None, 34, 34, 7, True)) is None  # datetimeoffset(7)
    assert dtype_for(("a", str, None, 26, 26, 0, True)) is None  # datetimeoffset(0), or nvarchar(26)
    assert dtype_for(("a", str, None, 30, 30, 0, True)) == pl.String
    value = struct.pack("<6hI2h", 2026, 10, 1, 8, 0, 1, 123456789, 2, 0)  # 2026-10-01 08:00:01.1234567 +02:00
    assert databases._datetimeoffset(value) == dt.datetime(2026, 10, 1, 6, 0, 1, 123456, tzinfo=dt.UTC)
    assert databases._datetimeoffset_text(value) == "2026-10-01T08:00:01.123456+02:00"  # as 0.6.4 read it
    negative = struct.pack("<6hI2h", 2026, 1, 1, 0, 30, 0, 0, -5, -30)
    assert databases._datetimeoffset(negative) == dt.datetime(2026, 1, 1, 6, 0, tzinfo=dt.UTC)
    assert databases._datetimeoffset_text(negative) == "2026-01-01T00:30:00-05:30"
    edge = struct.pack("<6hI2h", 1, 1, 1, 8, 0, 0, 0, 14, 0)  # SQL Server itself holds none: only the driver's bytes
    beyond = databases._datetimeoffset(edge)
    assert isinstance(beyond, ActionError) and str(beyond).startswith(
        "The column {column} has a date and time (0001-01-01 08:00:00 +14:00) whose moment in UTC is before the year 1"
    )
    assert "Choose “Text with the offset” for SQL Server datetimeoffset columns in this step" in str(beyond)
    assert databases._datetimeoffset_text(edge) == "0001-01-01T08:00:00+14:00"  # text: no stop
    empty = pl.DataFrame({"Text": pl.Series([None, None], dtype=pl.Null), "At": [dt.datetime(2026, 10, 1, 8, 0, 1, 5)] * 2})
    described = [("Text", str, None, 26, 26, 0, True), ("At", dt.datetime, None, 27, 27, 7, True)]
    fitted, warnings = databases._as_described(empty, described)
    assert fitted.schema == {"Text": pl.String, "At": pl.Datetime("us")}  # an empty column of texts stays text
    offset7 = pl.DataFrame({"D": pl.Series([None], dtype=pl.Null)})
    for utc, dtype in ((True, pl.Datetime("us", "UTC")), (False, pl.String)):  # an empty datetimeoffset(7), as the step reads them
        assert databases._as_described(offset7, [("D", str, None, 34, 34, 7, True)], utc=utc)[0].schema == {"D": dtype}
    assert warnings == [
        "At: the column holds 7 digits of a second, but SQL Server's driver reads only 6 (to the microsecond), so a 7th digit, if any, is "
        "cut (e.g. in 2026-10-01 08:00:01.000005). Export to database finds such rows by these keys: it compares them to the "
        "microsecond."
    ]
    whole = empty.with_columns(At=pl.lit(dt.datetime(2026, 10, 1, 8)))
    assert databases._as_described(whole, described)[1] == []  # no part of a second: nothing to cut
    for count, listed in ((3, "C0, C1 and C2: the columns hold"), (8, "C0, C1, C2, C3, C4 and 3 more: the columns hold")):
        many = pl.DataFrame({f"C{i}": [dt.time(8, 0, 0, 5)] for i in range(count)})
        warnings = databases._as_described(many, [(f"C{i}", dt.time, None, 16, 16, 7, True) for i in range(count)])[1]
        assert len(warnings) == 1 and warnings[0].startswith(f"{listed} 7 digits of a second, ") and "(e.g. in C0: 08:00:00.000005)" in warnings[0]


def test_sqlserver_keys_of_seven_digits_are_compared_to_the_microsecond(registry):
    connector = registry.connectors["sqlserver"]
    kinds = {"K": "datetime2(7)", "T": "time(3)", "N": "int"}
    matched = connector.matching(["K", "T", "N"], "[x]", "[s]", kinds)
    cut = "DATEADD(NANOSECOND, -(DATEPART(NANOSECOND, [x].[K]) % 1000), [x].[K])"
    assert matched.startswith(f"({cut} = ") and f"OR ({cut} IS NULL AND " in matched  # as same(): SQL Server joins it by hashing
    assert "(DATEPART(NANOSECOND, [s].[K]) % 1000 = 0 OR [x].[K] = [s].[K] OR [s].[K] IS NULL)" in matched
    assert "([x].[T] = [s].[T] OR" in matched and "([x].[N] = [s].[N] OR" in matched
    assert "DATEPART" not in connector.matching(["K"], "[x]", "[s]")  # without the types: as before
    assert "DATEPART" in connector.update_sql("[t]", "#s", ["V"], ["K"], kinds) + connector.delete_sql("[t]", "#s", ["K"], kinds)
    assert "DATEPART" in connector.insert_missing_sql("[t]", "#s", ["K", "V"], ["K"], kinds)


_WIDE_FITTING = """
import datetime as dt
import decimal

import polars as pl
from tafl.plugins import databases

width = 4_200
kinds = ["date", "datetime2(0)", "time(0)", "datetimeoffset(0)", "int", "nvarchar(10)", "decimal(5,2)", "datetime"]
names = ["*", "^a.*$", *(f"c{i}" for i in range(width - 2))]
columns = {}
for i, name in enumerate(names):
    kind = kinds[i % len(kinds)]
    if kind in ("int", "nvarchar(10)", "decimal(5,2)"):
        columns[name] = pl.Series([decimal.Decimal("1.00"), None], dtype=pl.Decimal(10, 2))
    elif kind == "datetime":
        columns[name] = [dt.datetime(2026, 10, 1, 8, 0, 0, 123456), None]
    else:
        columns[name] = ["01.10.2026 08:00:00" if kind != "time(0)" else "08:00:00.5", None]
df = pl.DataFrame(columns)
types = {name: kinds[i % len(kinds)] for i, name in enumerate(names)}
targets = {name: name for name in names}
databases._check_whole_numbers(df, targets, types, "dbo.T")
df, texts = databases._read_date_texts(df, targets, types, "dbo.T", "sqlserver")
df = databases._fit_decimals(df, targets, types, "dbo.T", "sqlserver")
df = databases._fit_whole_numbers(df, targets, types, "dbo.T", "sqlserver")
df = databases._fit_lengths(df, targets, types, "dbo.T", [])
warnings = databases._cut_seconds(df, types, texts, targets, "dbo.T")
df = databases.SqlServer.fit_frame(df, types)
assert df.width == width and len(warnings) == 1, len(warnings)  # one for the time(0) columns (datetime: no warning)
assert warnings[0].startswith(f"Parts of a second that their columns don't hold were cut in {width // len(kinds):,} columns: c0: "), warnings
assert df["*"][0] == dt.date(2026, 10, 1) and df["^a.*$"][0] == dt.datetime(2026, 10, 1, 8), df.row(0)[:2]
described = [(name, str if i % 2 else dt.datetime, None, 26, 26, 7 * (i % 2 == 0), True) for i, name in enumerate(names)]
read = pl.DataFrame({name: pl.Series([None], dtype=pl.Null) if i % 2 else [dt.datetime(2026, 10, 1, 8, 0, 1, 5)] for i, name in enumerate(names)})
fitted, warnings = databases._as_described(read, described)
assert fitted.width == width and fitted.schema["^a.*$"] == pl.String
assert len(warnings) == 1 and warnings[0].startswith("*, c0, c2, c4, c6 and 2,095 more: the columns hold 7 digits"), warnings
print("ok")
"""


def test_sqlserver_fits_the_values_of_a_wide_table():
    """The checks and fits of a SQL Server export and import go over every column: 4,200 of them,
    named also * and ^a.*$ (in a process of its own: a deep Polars expression would end it)."""
    done = subprocess.run([sys.executable, "-c", _WIDE_FITTING], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0 and done.stdout.strip() == "ok", f"exit code {done.returncode:#x}: {done.stderr[-1500:]}"


def test_sqlserver_sends_texts_for_varchar_columns_as_unicode(registry):
    """The server converts them to the code page of the column's collation (as N'…'), in every
    mode; bound as varchar, the driver would convert them to this PC's code page first."""
    pyodbc = pytest.importorskip("pyodbc")
    sizes = registry.connectors["sqlserver"].input_sizes
    df = pl.DataFrame({"City": ["Łódź"], "Code": ["AB"], "Memo": ["x"], "Long": ["y"], "Name": ["z"], "N": [1], "Digits": [5]})
    stage = {
        "City": "VARCHAR(30) COLLATE Polish_CI_AS", "Code": "CHAR(5) COLLATE Latin1_General_CI_AS",
        "Memo": "VARCHAR(MAX) COLLATE Latin1_General_100_CI_AS_SC_UTF8", "Long": "VARCHAR(8000)", "Name": "NVARCHAR(50)",
        "N": "INT", "Digits": "VARCHAR(10)",
    }  # fmt: skip
    W, WCHAR = pyodbc.SQL_WVARCHAR, pyodbc.SQL_WCHAR
    assert sizes(df, stage, temporary=True) == [
        (W, 30, 0), (WCHAR, 5, 0), (W, 0, 0), (W, 0, 0), (W, 50, 0), (pyodbc.SQL_INTEGER, 10, 0), (W, 10, 0),
    ]  # fmt: skip
    # Into the database's own table only the texts for char and varchar columns: the driver
    # finds the others as before
    own = {"City": "varchar(30)", "Code": "char(5)", "Memo": "varchar(max)", "Long": "varchar(8000)", "Name": "nvarchar(50)",
           "N": "int", "Digits": "varchar(10)"}  # fmt: skip
    assert sizes(df, own) == [(W, 30, 0), (WCHAR, 5, 0), (W, 0, 0), (W, 0, 0), None, None, None]
    assert sizes(df, {"Name": "nvarchar(50)", "N": "int"}) is None and sizes(df, {}) is None and sizes(df) is None


@pytest.mark.skipif(not os.environ.get("TAFL_TEST_SQLSERVER"), reason="set TAFL_TEST_SQLSERVER (e.g. .\\SQLEXPRESS)")
def test_sqlserver_import_keeps_the_digits_of_numbers(registry):
    """numeric(19, 0) and longer IDs: whole numbers while they fit, else Decimal, as amounts
    with more digits than a Float64 keeps. They go back into the database as they were."""
    settings = {"server": os.environ["TAFL_TEST_SQLSERVER"], "database": "tempdb"}
    name = f"dbo.tafl_test_{uuid.uuid4().hex[:8]}"
    columns = "n19 numeric(19,0), n20 numeric(20,0), few numeric(20,0), d184 decimal(18,4), d102 decimal(10,2), m money, n3820 numeric(38,20)"
    project = Project(name="SqlServer")
    project.add_connection("server", "sqlserver", **settings)
    table = project.add_table("Numbers")
    project.add_step(table, "db.import", {"connection": "server", "table": name})
    project.add_step(table, "db.export", {"connection": "server", "table": f"{name}_copy"})
    with registry.connectors["sqlserver"].open(settings, Context()) as db:
        db.execute(f"CREATE TABLE {name} ({columns})")
        db.execute(f"CREATE TABLE {name}_copy ({columns})")
        db.execute(
            f"INSERT INTO {name} VALUES (1234567890123456789, 12345678901234567891, 5, 12345678901234.5678, 1.5, "
            "922337203685477.5807, 1.23456789012345678901), (1234567890123456788, 12345678901234567892, 6, 0.1, 2.25, 1, 0.5)"
        )
    try:
        result = Engine(project, registry).evaluate(table.id)
        assert result.ok, result.first_error
        assert result.df.schema == {
            "n19": pl.Int64, "n20": pl.Decimal(20, 0), "few": pl.Int64, "d184": pl.Decimal(18, 4), "d102": pl.Float64,
            "m": pl.Decimal(19, 4), "n3820": pl.Decimal(38, 20),
        }  # fmt: skip
        assert result.df["n19"].n_unique() == 2 and result.df["n20"].n_unique() == 2
        assert result.df["n20"].to_list() == [decimal.Decimal("12345678901234567891"), decimal.Decimal("12345678901234567892")]
        assert result.df["d184"].to_list() == [decimal.Decimal("12345678901234.5678"), decimal.Decimal("0.1000")]
        results = Engine(project, registry).run([table.id])
        assert results[table.id].ok, results[table.id].first_error
        with registry.connectors["sqlserver"].open(settings, Context()) as db:
            values = "SELECT CONCAT_WS(';', n19, n20, few, d184, d102, m, n3820) AS r FROM {} ORDER BY few"
            assert db.read(values.format(f"{name}_copy")).rows() == db.read(values.format(name)).rows()
    finally:
        with registry.connectors["sqlserver"].open(settings, Context()) as db:
            for t in (name, f"{name}_copy"):
                db.execute(f"IF OBJECT_ID('{t}') IS NOT NULL DROP TABLE {t}")


def test_text_sizes_count_utf16_code_units():
    """SQL Server counts an emoji as two characters: NVARCHAR(50) can't hold 50 of them."""
    from tafl.api import text_length

    assert text_length(pl.Series(["a" * 50, None])) == 50
    assert text_length(pl.Series(["😀" * 25 + "a"])) == 100


_SERVER = "[23000] [Microsoft][ODBC Driver 17 for SQL Server][SQL Server]"


def test_sqlserver_messages_name_a_temporary_table_as_it_was_created(registry):
    """SQL Server pads the name of a #temporary table in tempdb with underscores and a number."""
    error_message = registry.connectors["sqlserver"].error_message
    padded = "#tafl_stage_8cb96cd0" + "_" * 96 + "0000000001EC"
    text = (
        f"[42000] [Microsoft][ODBC Driver 17 for SQL Server][SQL Server]String or binary data would be truncated in table "
        f"'tempdb.dbo.{padded}', column 'T'. Truncated value: 'äö'. (2628) (SQLExecute); {_SERVER}The statement has been terminated. (3621)"
    )
    assert error_message(Exception("42000", text)) == (
        "String or binary data would be truncated in table 'tempdb.dbo.#tafl_stage_8cb96cd0', column 'T'. Truncated value: 'äö'."
    )
    kept = f"{_SERVER}Invalid column name 'a_________b'. (207)"  # underscores of a name stay
    assert error_message(Exception("42000", kept)) == "Invalid column name 'a_________b'."


class _Waiting:
    """A cursor of a driver whose statement runs until it is cancelled (from another thread)."""

    def __init__(self, calls: list):
        self.calls = calls
        self.cancelled = threading.Event()

    def execute(self, sql):
        self.calls.append("execute")
        if not self.cancelled.wait(10):
            raise AssertionError("the statement wasn't cancelled")
        raise RuntimeError("HY008", "[HY008] [Microsoft][ODBC Driver 17 for SQL Server]Der Vorgang wurde abgebrochen (0)")

    def fetchone(self):
        self.calls.append("fetchone")
        return (1,)

    def cancel(self):
        self.calls.append("cancel")
        self.cancelled.set()

    def close(self):
        self.calls.append("close")


def test_stop_cancels_a_sqlserver_statement_while_it_runs(registry):
    """Stop ended a SQL Server statement only when rows came: a query that gave no row for a long
    time, a command or an export that waited for a lock ran on. A thread looks at Stop while a
    statement is in the driver and cancels it there; a statement that is over is left alone."""
    cancel = threading.Event()
    calls, cursors = [], []

    class Connection:
        def cursor(self):
            cursors.append(_Waiting(calls))
            return cursors[-1]

        def close(self):
            calls.append("closed")

    connection = databases._Stoppable(Connection(), Context(cancel=cancel))
    done, waiting = connection.cursor(), connection.cursor()
    assert done.fetchone() == (1,)  # a call that ends by itself gives what the driver gives
    time.sleep(3 * databases._STOP_CHECK_SECONDS)
    assert calls == ["fetchone"]  # nothing is cancelled while nobody stops
    threading.Timer(0.2, cancel.set).start()
    start = time.perf_counter()
    with pytest.raises(RuntimeError, match="HY008"):
        waiting.execute("WAITFOR DELAY '00:01:00'")
    assert time.perf_counter() - start < 2 and calls[:3] == ["fetchone", "execute", "cancel"]
    seen = len(calls)
    time.sleep(3 * databases._STOP_CHECK_SECONDS)  # Stop is still set, but no statement runs
    assert len(calls) == seen and not cursors[0].cancelled.is_set()
    waiting.fast_executemany = True  # the driver's own settings go to its cursor
    assert cursors[1].fast_executemany is True
    connection.close()
    assert calls[-1] == "closed"
    driver = "[HY008] [Microsoft][ODBC Driver 17 for SQL Server]Der Vorgang wurde abgebrochen (0) (SQLExecDirectW)"
    message = registry.connectors["sqlserver"].error_message(RuntimeError("HY008", driver))
    assert message == "Stopped: SQL Server's statement was ended before it was done"  # not in the language of Windows


def test_sqlserver_messages_keep_their_values_and_say_things_once(registry):
    """The driver's records: without the prefixes and error numbers, the duplicate key value kept,
    each message once (the driver repeats some), and the same error for more rows counted."""
    error_message = registry.connectors["sqlserver"].error_message
    duplicate = (
        f"{_SERVER}Violation of PRIMARY KEY constraint 'PK__t__C3907C74'. Cannot insert duplicate key in object "
        "'dbo.t'. The duplicate key value is ({value}). (2627)"
    )
    terminated = f"{_SERVER}The statement has been terminated. (3621)"
    records = [duplicate.format(value=1) + " (SQLExecute)", terminated, duplicate.format(value=2), terminated]
    assert error_message(Exception("23000", "; ".join(records))) == (
        "Violation of PRIMARY KEY constraint 'PK__t__C3907C74'. Cannot insert duplicate key in object 'dbo.t'. "
        "The duplicate key value is (1). 1 more like it."
    )
    nulls = (
        f"{_SERVER}Cannot insert the value NULL into column 'Txt', table 'tempdb.dbo.t'; column does not allow nulls. "
        f"INSERT fails. (515) (SQLExecDirectW); {terminated}"
    )
    assert error_message(Exception("23000", nulls)) == (
        "Cannot insert the value NULL into column 'Txt', table 'tempdb.dbo.t'; column does not allow nulls. INSERT fails."
    )
    login = (
        "[28000] [Microsoft][ODBC Driver 17 for SQL Server][SQL Server]Login failed for user 'PC\\me'. (18456) "
        "(SQLDriverConnect); [28000] [Microsoft][ODBC Driver 17 for SQL Server][SQL Server]Cannot open database "
        '"x" requested by the login. The login failed. (4060)'
    )
    twice = f"{login}; {login.replace(' (SQLDriverConnect)', '')}"
    assert error_message(Exception("28000", twice)) == (
        "Login failed for user 'PC\\me'. Cannot open database \"x\" requested by the login. The login failed."
    )
    driver = "[08001] [Microsoft][ODBC Driver 17 for SQL Server]"
    server = (
        f"{driver}SQL Server Network Interfaces: Fehler beim Suchen des angegebenen Servers/der angegebenen Instanz "
        f"[xFFFFFFFF].  (-1) (SQLDriverConnect); {driver}Anmeldungstimeout abgelaufen (0); {driver}Netzwerkbezogener "
        "oder instanzspezifischer Fehler beim Herstellen einer Verbindung mit SQL Server. (-1)"
    )
    assert error_message(Exception("08001", server)) == (
        "SQL Server Network Interfaces: Fehler beim Suchen des angegebenen Servers/der angegebenen Instanz [xFFFFFFFF]. "
        "Anmeldungstimeout abgelaufen. Netzwerkbezogener oder instanzspezifischer Fehler beim Herstellen einer "
        "Verbindung mit SQL Server."
    )
    raised = "[42000] [Microsoft][ODBC Driver 17 for SQL Server][SQL Server]check (1) failed; really (50000) (SQLExecDirectW)"
    assert error_message(Exception("42000", raised)) == "check (1) failed; really"


def test_sqlserver_a_value_its_net_routine_cant_read_keeps_only_sql_servers_own_text(registry):
    """A text that is no geography, or a binary value that is none, stops SQL Server's .NET routine:
    its message is shown without the call stack. SQL Server's own texts have a number (24114: …);
    those of .NET have none and were shown in the language of Windows: they are left out."""
    error_message = registry.connectors["sqlserver"].error_message
    routine = (
        f'{_SERVER}A .NET Framework error occurred during execution of user-defined routine or aggregate "geography": \r\n'
        "System.FormatException: {text}\r\nSystem.FormatException: \r\n   at Microsoft.SqlServer.Types.GeographyTypes.Read()\r\n. "
        f"(6522) (SQLExecDirectW); {_SERVER}The statement has been terminated. (3621)"
    )
    numbered = routine.format(text="24114: The label abc in the input well-known text (WKT) is not valid.")
    assert error_message(Exception("42000", numbered)) == (
        "SQL Server can't read a value as geography: The label abc in the input well-known text (WKT) is not valid."
    )
    assert error_message(Exception("42000", routine.format(text="Input string was not in a correct format."))) == (
        "SQL Server can't read a value as geography."
    )


def test_sqlserver_uses_windows_own_driver_only_when_chosen(registry, monkeypatch):
    """The driver "SQL Server" that comes with Windows reads dates and times as text."""
    pyodbc = pytest.importorskip("pyodbc")
    connector = registry.connectors["sqlserver"]
    used = []

    class Connection:
        def add_output_converter(self, sql_type, convert):
            pass

    def connect(text, **options):
        used.append(text)
        return Connection()

    def open_with(drivers, driver=""):
        monkeypatch.setattr(pyodbc, "drivers", lambda: drivers)
        connector.open({"server": ".", "database": "db", "driver": driver}, Context())
        return used[-1].split(";")[0]

    monkeypatch.setattr(pyodbc, "connect", connect)
    windows = ["SQL Server", "Microsoft Access Driver (*.mdb, *.accdb)"]
    with pytest.raises(ActionError) as error:
        open_with(windows)
    assert str(error.value) == (
        "No suitable SQL Server ODBC driver is installed: install 'ODBC Driver 18 for SQL Server' (or 17) from "
        "Microsoft. The driver 'SQL Server' that comes with Windows is too old: it reads dates and times as text "
        "(to use it anyway, enter it as the connection's ODBC driver)."
    )
    with pytest.raises(ActionError, match=r"^No suitable SQL Server ODBC driver is installed: install .* Microsoft\.$"):
        open_with([])
    assert open_with(windows, "SQL Server") == "DRIVER={SQL Server}"
    assert open_with([*windows, "ODBC Driver 17 for SQL Server"]) == "DRIVER={ODBC Driver 17 for SQL Server}"
    with pytest.raises(ActionError) as error:
        open_with(windows, "ODBC Driver 99 for SQL Server")
    assert str(error.value) == (
        "The ODBC driver 'ODBC Driver 99 for SQL Server' is not installed. Installed for SQL Server: 'SQL Server'"
    )


def _connection_text(registry, monkeypatch, settings: dict, driver: str = "ODBC Driver 17 for SQL Server") -> str:
    """The text that the driver gets for these connection settings."""
    pyodbc = pytest.importorskip("pyodbc")
    used = []

    class Connection:
        def add_output_converter(self, sql_type, convert):
            pass

    def connect(text, **options):
        used.append(text)
        return Connection()

    monkeypatch.setattr(pyodbc, "drivers", lambda: [driver])
    monkeypatch.setattr(pyodbc, "connect", connect)
    registry.connectors["sqlserver"].open(settings, Context())
    return used[-1]


@pytest.mark.parametrize("server", [r".\SQLEXPRESS", "host", "host,1433", r"host\instance", "tcp:host.example.org,1433", "[::1],1433"])
def test_sqlserver_connection_text(registry, monkeypatch, server):
    text = _connection_text(registry, monkeypatch, {"server": server, "database": "Sales"})
    assert text == (
        f"DRIVER={{ODBC Driver 17 for SQL Server}};SERVER={server};DATABASE={{Sales}};Trusted_Connection=yes;APP=Tafl;"
        "TrustServerCertificate=yes"
    )


@pytest.mark.parametrize(
    "server",
    [
        r".\SQLEXPRESS;SAVEFILE=C:\x",
        r".\SQLEXPRESS;",
        "Address=127.0.0.1,9",
        "{host}",
        "ho{st",
        "ho}st",
        "host\nTrusted_Connection=no",
        "host\r",
        "host\t",
        "host\0",
        "host\x7f",
        "host\x85",
    ],
)
def test_a_server_name_cant_add_keywords(registry, monkeypatch, server):
    with pytest.raises(ActionError) as error:
        _connection_text(registry, monkeypatch, {"server": server, "database": "Sales"})
    assert str(error.value).startswith("A server name can't hold ; = { } or control characters: ")
    assert str(error.value).endswith(r"Write it like .\SQLEXPRESS, host,1433 or host\instance.")


@pytest.mark.parametrize(
    ("database", "written"),
    [
        ("My Sales", "{My Sales}"),
        ("  Sales ", "{Sales}"),  # as without the braces: the driver left spaces around a value out
        ("Sales;SAVEFILE=C:\\x", "{Sales;SAVEFILE=C:\\x}"),
        ("a=b", "{a=b}"),
        ("a{b", "{a{b}"),
        ("a}b", "{a}}b}"),
        ("a};SAVEFILE=C:\\x;", "{a}};SAVEFILE=C:\\x;}"),
        ("a}", "{a}}}"),
        ("}};", "{}}}};}"),
        ("", "{}"),
    ],
)
def test_a_database_name_cant_add_keywords(registry, monkeypatch, database, written):
    """In braces a value ends only at a } that isn't doubled: the Driver Manager, which writes
    the file of SAVEFILE, and both drivers read it so."""
    text = _connection_text(registry, monkeypatch, {"server": ".", "database": database})
    assert text == f"DRIVER={{ODBC Driver 17 for SQL Server}};SERVER=.;DATABASE={written};Trusted_Connection=yes;APP=Tafl;TrustServerCertificate=yes"


@pytest.mark.parametrize("database", ["a\nb", "a\rb", "a\0", "a\x1f"])
def test_a_database_name_has_no_control_characters(registry, monkeypatch, database):
    with pytest.raises(ActionError, match="^A database name can't hold control characters: "):
        _connection_text(registry, monkeypatch, {"server": ".", "database": database})


def test_the_check_of_the_connection_text_sees_the_filled_values(registry, monkeypatch):
    """Parameters fill the settings of a connection, also when a run changes them."""
    project = Project(name="Db")
    project.parameters.append(Parameter("Server", value=r".\SQLEXPRESS;SAVEFILE=C:\x"))
    project.add_connection("server", "sqlserver", server="{Server}", database="Sales")
    table = project.add_table("T")
    project.add_step(table, "db.import", {"connection": "server", "mode": "query", "query": "SELECT 1 AS a"})
    pyodbc = pytest.importorskip("pyodbc")
    monkeypatch.setattr(pyodbc, "drivers", lambda: ["ODBC Driver 17 for SQL Server"])
    monkeypatch.setattr(pyodbc, "connect", lambda *args, **options: pytest.fail("connected"))
    result = Engine(project, registry).evaluate(table.id)
    assert result.first_error.startswith("A server name can't hold ; = { } or control characters: ")


@pytest.mark.skipif(not os.environ.get("TAFL_TEST_SQLSERVER"), reason="set TAFL_TEST_SQLSERVER (e.g. .\\SQLEXPRESS)")
@pytest.mark.parametrize("value", ["tempdb;SAVEFILE={file}", "tempdb};SAVEFILE={file}", "a};SAVEFILE={file};", "a}}};SAVEFILE={file};"])
def test_a_database_name_writes_no_file(registry, tmp_path, value):
    """On a real server, with each driver: this name is a name, and no keyword of the driver."""
    pyodbc = pytest.importorskip("pyodbc")
    written = tmp_path / "written"
    for driver in {"ODBC Driver 17 for SQL Server", "ODBC Driver 18 for SQL Server", "SQL Server"} & set(pyodbc.drivers()):
        settings = {"server": os.environ["TAFL_TEST_SQLSERVER"], "database": value.replace("{file}", str(written)), "driver": driver}
        with pytest.raises(ActionError):
            registry.connectors["sqlserver"].open(settings, Context())
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(not os.environ.get("TAFL_TEST_SQLSERVER"), reason="set TAFL_TEST_SQLSERVER (e.g. .\\SQLEXPRESS)")
def test_sqlserver_connects_with_the_database_in_braces(registry):
    pyodbc = pytest.importorskip("pyodbc")
    for driver in {"ODBC Driver 17 for SQL Server", "ODBC Driver 18 for SQL Server", "SQL Server"} & set(pyodbc.drivers()):
        settings = {"server": os.environ["TAFL_TEST_SQLSERVER"], "database": "tempdb", "driver": driver}
        with registry.connectors["sqlserver"].open(settings, Context()) as db:
            assert db.read("SELECT DB_NAME() AS name")["name"].to_list() == ["tempdb"]


def test_sqlserver_go_with_a_repeat_count_and_a_comment(registry):
    """As in SSMS: GO 3 runs the batch before it three times, and a -- comment may follow GO."""
    connector = registry.connectors["sqlserver"]
    conn = _Recorder()
    sql = "INSERT INTO #t VALUES (1)\nGO 3\nSELECT 2\ngo -- the next one\r\nSELECT 3 -- GO 5\nGO 2 -- twice\nSELECT 4"
    assert connector.run_script(conn, sql) == 7
    assert [batch.strip() for batch in conn.batches] == [
        *["INSERT INTO #t VALUES (1)"] * 3, "SELECT 2", *["SELECT 3 -- GO 5"] * 2, "SELECT 4",
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("sql", "batches"),
    [
        ("BEGIN TRAN; INSERT INTO t VALUES (1); COMMIT", 1),
        ("INSERT INTO t VALUES (1)\nGO 2\n-- a comment\nSELECT 1 -- no newline at the end", 3),
        ("CREATE PROCEDURE p AS BEGIN INSERT INTO t VALUES (1); COMMIT END\nGO\nEXEC p", 2),
        ("/* first */ CREATE OR ALTER VIEW v AS SELECT 1 AS a\nGO\nALTER TRIGGER tr ON t AFTER INSERT AS ROLLBACK", 2),
        ("create function f() returns int as begin return 1 end\nGO\nCREATE TABLE t (n int); COMMIT", 2),
        ("BEGIN TRY\n  INSERT INTO t VALUES (1)\nEND TRY\nBEGIN CATCH\n  IF @@TRANCOUNT > 0 ROLLBACK;\n  THROW;\nEND CATCH", 1),
        ("INSERT INTO t VALUES (1); COMMIT; RETURN\nGO\nSELECT 2", 2),
    ],
)
def test_sqlserver_commands_check_their_transaction_after_each_batch(registry, sql, batches):
    """BEGIN TRAN, COMMIT and ROLLBACK are no longer refused: a script with its own BEGIN TRAN …
    COMMIT, or a CATCH with ROLLBACK and THROW, worked in 0.6.4 and works. Each batch is sent as it
    is, also one that must be alone (CREATE PROCEDURE, VIEW, …), and a request of its own after it
    checks the step's transaction (a check appended to the batch was skipped by a RETURN). The count
    at the start, and after the last batch, comes from the server."""
    conn = _Recorder()
    registry.connectors["sqlserver"].run_script(conn, sql)
    sent = conn.sent[1:-1]
    assert len(sent) == 2 * batches and all(_checks(check) for check in sent[1::2]), sent
    assert not any(_counts(batch) or databases._TRANSACTION_ENDED in batch for batch in sent[0::2])
    assert conn.sent[0].endswith("SELECT @@TRANCOUNT, CURRENT_TRANSACTION_ID()") and conn.sent[-1].endswith("SELECT @@TRANCOUNT")


def test_sqlserver_commands_on_a_server_without_transaction_ids_run_as_before(registry):
    """SQL Server before 2016 has no CURRENT_TRANSACTION_ID: a command counts the open transactions
    as before, and a failed statement gives SQL Server's message, as before."""

    class Older(_Recorder):
        def execute(self, sql):
            if "CURRENT_TRANSACTION_ID" in sql:
                raise RuntimeError("'CURRENT_TRANSACTION_ID' is not a recognized built-in function name. (195)")
            if "1/0" in sql:
                raise RuntimeError("Divide by zero error encountered. (8134)")
            super().execute(sql)

    conn = Older()
    assert registry.connectors["sqlserver"].run_script(conn, "INSERT INTO t VALUES (1)\nGO\nINSERT INTO t VALUES (2)") == 2
    assert conn.sent[0] == "SELECT @@TRANCOUNT" and conn.sent[-1].endswith("SELECT @@TRANCOUNT")
    assert [batch.strip() for batch in conn.batches] == ["INSERT INTO t VALUES (1)", "INSERT INTO t VALUES (2)"]
    assert all(sent.endswith(databases._TRANSACTION_CHECK.format(count=1)) for sent in conn.sent[1:-1])  # checked in the batch
    with pytest.raises(RuntimeError, match="Divide by zero"):  # the connector's own error: the step turns it into a message
        registry.connectors["sqlserver"].run_script(Older(), "DELETE FROM t; COMMIT; SELECT 1/0")
    conn = Older()  # a batch that must be alone gets no check: it would become a part of the procedure
    registry.connectors["sqlserver"].run_script(conn, "CREATE PROCEDURE p AS SELECT 1\nGO\nEXEC p")
    assert [sent.endswith(databases._TRANSACTION_CHECK.format(count=1)) for sent in conn.sent[1:-1]] == [False, True], conn.sent


@pytest.mark.parametrize(
    ("batch", "words"),
    [
        ("INSERT INTO t VALUES (1); COMMIT", {"COMMIT"}),
        ("BEGIN TRAN; INSERT INTO t VALUES (1); rollback transaction;", {"ROLLBACK"}),
        ("BEGIN TRAN; IF @@ERROR <> 0 ROLLBACK ELSE COMMIT", {"COMMIT", "ROLLBACK"}),
        ("INSERT INTO t VALUES ('COMMIT') -- ROLLBACK\nSELECT [commit] /* ROLLBACK */ FROM t", set()),
    ],
)
def test_sqlserver_a_command_that_ends_the_step_says_how(batch, words):
    """The message for a batch that ended the transaction of the step: a COMMIT stored what came
    before it, a ROLLBACK undid it (it ends every open transaction, also one that the command
    began itself; it said "a COMMIT stored what came before it" too). The batch's own words tell
    which one it was; with both, the message says what each does."""
    assert databases._ending_words(batch) == words
    error = Exception("[42000] [Microsoft][ODBC Driver 17 for SQL Server][SQL Server]" + databases._TRANSACTION_ENDED + " (50000)")
    message = databases._transaction_count_message(error, 1, batch)
    starts = {
        frozenset({"COMMIT"}): "The command ended the transaction of the step with a COMMIT that has no BEGIN TRAN of its own",
        frozenset({"ROLLBACK"}): "The command ended the transaction of the step with a ROLLBACK (in the batch that ends in line 1)",
    }
    assert message.startswith(starts.get(frozenset(words), "The command ended the transaction of the step with a COMMIT or ROLLBACK"))


@pytest.mark.skipif(not os.environ.get("TAFL_TEST_SQLSERVER"), reason="set TAFL_TEST_SQLSERVER (e.g. .\\SQLEXPRESS)")
def test_sqlserver_a_query_that_changes_the_user_leaves_no_broken_connection(registry):
    """An import query with EXECUTE AS and no REVERT left its connection in the pool in another user's
    context: SQL Server ended that session when the pool handed it out again, and the next step stopped
    with "Could not connect to SQL Server …: … the session is in the kill state". The next step gets
    another connection, also after several such queries at a time."""
    connector = registry.connectors["sqlserver"]
    settings = {"server": os.environ["TAFL_TEST_SQLSERVER"], "database": "tempdb"}
    ctx = StubContext(mode="run", connections={"server": (connector, settings)})

    def user(sql="SELECT USER_NAME() AS u"):
        return registry.actions["db.import"](None, {"connection": "server", "mode": "query", "query": sql}, ctx)["u"][0]

    assert user("EXECUTE AS USER = 'guest'; SELECT USER_NAME() AS u") == "guest"
    assert user() not in ("guest", None)
    with ctx.database("server") as first, ctx.database("server") as second, ctx.database("server") as third:
        for db in (first, second, third):  # three connections of the pool at a time
            assert db.read("EXECUTE AS USER = 'guest'; SELECT USER_NAME() AS u")["u"][0] == "guest"
    assert user() not in ("guest", None)
    registry.actions["db.command"](pl.DataFrame(), {"connection": "server", "sql": "EXECUTE AS USER = 'guest'"}, ctx)
    registry.actions["db.command"](pl.DataFrame(), {"connection": "server", "sql": "SELECT 1"}, ctx)
    assert ctx.messages[-1] == ("info", "Done")


@pytest.mark.skipif(not os.environ.get("TAFL_TEST_SQLSERVER"), reason="set TAFL_TEST_SQLSERVER (e.g. .\\SQLEXPRESS)")
def test_sqlserver_real_columns_keep_the_digits_they_show(registry):
    """A real column (a decimal number of 32 bits) gave the digits of its binary values: 0.1 was
    0.10000000149011612, and so it compared, calculated and was exported. Its values are the decimal
    numbers of the digits they show, as a Parquet file's Float32 values; a float column is as before."""
    connector = registry.connectors["sqlserver"]
    settings = {"server": os.environ["TAFL_TEST_SQLSERVER"], "database": "tempdb"}
    ctx = StubContext(mode="run", connections={"server": (connector, settings)})
    name = f"dbo.tafl_test_{uuid.uuid4().hex[:8]}"
    shown = [0.1, 2.675, 0.33333334, 16_777_216.0, -3.4028235e38, 1.1754944e-38, None]
    try:
        with ctx.database("server") as db:
            db.execute(f"CREATE TABLE {name} (n int, r real, f float, f24 float(24))")
            for n, value in enumerate(["0.1", "2.675", "1e0/3", "16777216", "-3.4028235e38", "1.1754944e-38", "NULL"]):
                db.execute(f"INSERT INTO {name} VALUES ({n}, {value}, {value}, {value})")

        def read(**params):
            return registry.actions["db.import"](None, {"connection": "server"} | params, ctx).sort("n")

        df = read(mode="table", table=name)
        assert df.schema == {"n": pl.Int64, "r": pl.Float64, "f": pl.Float64, "f24": pl.Float64}
        assert df["r"].to_list() == df["f24"].to_list() == shown
        assert df["f"].to_list()[:2] == [0.1, 2.675] and df["f"][2] == 1 / 3  # 64 bits: as before
        query = read(mode="query", query=f"SELECT n, r, IIF(n = 0, r * 2, NULL) AS twice, CAST(r AS float) AS wide FROM {name}")
        assert query["r"].to_list() == shown and query["twice"][0] == 0.2
        assert query["wide"][0] == 0.10000000149011612  # a float made of it: its binary value, as SQL Server has it
        kept = registry.actions["rows.filter"](df, {"conditions": [{"column": "r", "operator": "=", "value": "0,1"}]}, ctx)
        assert kept["n"].to_list() == [0]
    finally:
        with ctx.database("server") as db:
            db.execute(f"IF OBJECT_ID('{name}') IS NOT NULL DROP TABLE {name}")


@pytest.mark.skipif(not os.environ.get("TAFL_TEST_SQLSERVER"), reason="set TAFL_TEST_SQLSERVER (e.g. .\\SQLEXPRESS)")
def test_sqlserver_reads_sql_variant_and_clr_columns(registry):
    """pyodbc can't read them: a whole table gets them as text, a query stops with a hint."""
    connector = registry.connectors["sqlserver"]
    settings = {"server": os.environ["TAFL_TEST_SQLSERVER"], "database": "tempdb"}
    name = f"dbo.tafl_test_{uuid.uuid4().hex[:8]}"
    values = {
        "CAST(5 AS int)": "5",
        "CAST(3000000000 AS bigint)": "3000000000",
        "CAST(1.23456789012 AS float)": "1.23456789012",
        "CAST(12.3456 AS money)": "12.3456",
        "CAST(12.345 AS decimal(10, 3))": "12.345",
        "N'Łódź'": "Łódź",
        "CAST('2026-10-15' AS date)": "2026-10-15",
        "CAST('2026-10-15T08:30:15.123' AS datetime)": "2026-10-15 08:30:15.123",
        "CAST('2026-10-15 08:30:15.1234567' AS datetime2)": "2026-10-15 08:30:15.1234567",
        "CAST('08:30:15.1234567' AS time)": "08:30:15.1234567",
        "CAST(0x01FF AS varbinary(10))": "0x01FF",
        "CAST(1 AS bit)": "1",
        "N''": "",
        "NULL": None,
    }
    with connector.open(settings, Context()) as db:
        db.execute(f"CREATE TABLE {name} (n int, v sql_variant, g geography, h hierarchyid)")
        for n, value in enumerate(values):
            db.execute(f"INSERT INTO {name} (n, v) VALUES ({n}, {value})")
        db.execute(f"UPDATE {name} SET g = geography::Point(47.4, 8.5, 4326), h = hierarchyid::Parse('/1/2/') WHERE n = 0")
    try:
        project = Project(name="SqlServer")
        project.add_connection("server", "sqlserver", **settings)
        table = project.add_table("Variant")
        project.add_step(table, "db.import", {"connection": "server", "table": name})
        result = Engine(project, registry).evaluate(table.id)
        assert result.ok, result.first_error
        rows = result.df.sort("n")
        assert rows.schema == {"n": pl.Int64, "v": pl.String, "g": pl.String, "h": pl.String}
        assert rows["v"].to_list() == list(values.values())
        assert rows.row(0) == (0, "5", "POINT (8.5 47.4)", "/1/2/")
        queries = {
            f"SELECT n, v FROM {name}": "The column v is a sql_variant, which can't be read as it is: convert it to text "
            "in the query, e.g. CAST([v] AS nvarchar(4000)) AS [v]. Importing the whole table converts it by itself.",
            f"SELECT h, n FROM {name}": "The column h has a type such as geography or hierarchyid, which can't be read "
            "as it is: convert it to text in the query, e.g. CAST([h] AS nvarchar(max)) AS [h]. Importing the whole "
            "table converts it by itself.",
        }
        for query, message in queries.items():
            table.steps[0].params.update(mode="query", query=query)
            assert Engine(project, registry).evaluate(table.id).first_error == message
        table.steps[0].params["query"] = f"SELECT CAST(v AS nvarchar(4000)) AS v FROM {name} WHERE n = 5"
        assert Engine(project, registry).evaluate(table.id).df["v"].to_list() == ["Łódź"]
        # A value of a later row that the server can't convert: its message, not the driver's error
        query = (
            "SELECT CAST(CASE WHEN n = 9000 THEN 'x' ELSE '1' END AS int) AS v FROM (SELECT TOP 10000 ROW_NUMBER() "
            "OVER (ORDER BY (SELECT NULL)) AS n FROM sys.all_objects AS a CROSS JOIN sys.all_objects AS b) AS t"
        )
        table.steps[0].params["query"] = query
        assert Engine(project, registry).evaluate(table.id).first_error == (
            "Conversion failed when converting the varchar value 'x' to data type int."
        )
    finally:
        with connector.open(settings, Context()) as db:
            db.execute(f"DROP TABLE {name}")


def test_stop_between_batches_is_no_error_of_the_database(tmp_path, registry):
    path = tmp_path / "numbers.db"
    with closing(sqlite3.connect(path)) as raw, raw:
        raw.execute("CREATE TABLE t (n INTEGER)")
        raw.executemany("INSERT INTO t VALUES (?)", [(n,) for n in range(10)])
    connector = registry.connectors["sqlite"]

    def stop():
        raise Cancelled()

    with closing(sqlite3.connect(path)) as raw:
        with pytest.raises(Cancelled):
            api_database.Database(connector, raw).read("SELECT n FROM t", between=stop)


@pytest.mark.parametrize("code", ["SQLITE_READONLY_ROLLBACK", "SQLITE_READONLY_RECOVERY"])
def test_a_database_left_unfinished_gets_the_same_message_in_both_forms(code, registry):
    error = sqlite3.OperationalError("attempt to write a readonly database")
    error.sqlite_errorname = code
    assert registry.connectors["sqlite"].error_message(error).startswith("This SQLite database was left unfinished")


def test_sqlserver_reads_other_forms_only_for_the_texts_that_need_them(monkeypatch):
    """The reader of ISO 8601 and of a time alone ran on every text of a date column, also on those
    that the rule of Change type had read: three times the work for most data (1M x 20 with date
    texts in half of the columns: 4.6 s, 0.6.4 0.34 s). It gets only the texts still unread."""
    seen = []
    iso = databases._iso_datetimes
    monkeypatch.setattr(databases, "_iso_datetimes", lambda texts: seen.append(texts.drop_nulls().to_list()) or iso(texts))
    df = pl.DataFrame({"A": ["01.10.2026 08:00", "2026-10-01T08:30", None], "B": ["01.10.2026", "2026-10-02", None]})
    read, _ = databases._read_date_texts(df, {"A": "A", "B": "B"}, {"A": "datetime2(0)", "B": "date"}, "dbo.T", "sqlserver")
    assert read["A"].to_list() == [dt.datetime(2026, 10, 1, 8), dt.datetime(2026, 10, 1, 8, 30), None]
    assert read["B"].to_list() == [dt.date(2026, 10, 1), dt.date(2026, 10, 2), None]
    assert seen == [["2026-10-01T08:30"]]  # B: the rule of Change type read all


def test_sqlserver_import_makes_one_example_of_a_cut_7th_digit(monkeypatch):
    """The warning about columns of 7 digits of a second shows one example, but the import made one
    for every such column (100 x 4,000 datetime2: 2.8 s, 0.6.4 0.76 s)."""
    made = []
    text_expr = databases.dtypes.text_expr
    monkeypatch.setattr(databases.dtypes, "text_expr", lambda *args, **kwargs: made.append(1) or text_expr(*args, **kwargs))
    moment = dt.datetime(2026, 10, 1, 8, 0, 0, 5)
    df = pl.DataFrame({"A": [moment], "B": [dt.datetime(2026, 10, 1, 8)], "C": [moment], "D": [moment]})
    described = [(name, dt.datetime, None, 27, 27, 7, True) for name in df.columns]
    warnings = databases._as_described(df, described)[1]
    assert len(warnings) == 1 and warnings[0].startswith("A, C and D: the columns hold 7 digits") and "(e.g. in A: 2026-10-01 08:00:00.000005)" in warnings[0]
    assert len(made) == 1


def test_sqlserver_date_texts_have_one_rule_for_offsets_and_for_time_columns():
    """An offset beyond what SQL Server holds (2026-10-01 08:00:00 +14:30) gave the local time 08:00
    in a column without an offset; SQL Server, 0.6.4 and a datetimeoffset column refuse it. A time
    column took the time of 2026-10-01T08:30 but refused 01.10.2026 08:00, which 0.6.4's Update and
    Upsert stored as 08:00: it takes the time of both (of a date alone: 00:00)."""

    def read(kind, texts):
        return databases._read_date_texts(pl.DataFrame({"V": texts}), {"V": "V"}, {"V": kind}, "dbo.T", "sqlserver")[0]["V"].to_list()

    held = ["2026-10-01 08:00:00 +14:00", "2026-10-01T08:00-14:00", "2026-10-01T08:00+0530", "2026-10-01T08:00Z"]
    assert read("datetime2(0)", held) == [dt.datetime(2026, 10, 1, 8)] * 4
    for text in ("2026-10-01 08:00:00 +14:30", "2026-10-01T08:00+15:00", "2026-10-01T08:00+05:60"):
        for kind in ("datetime2(0)", "date", "time(0)"):
            with pytest.raises(ActionError) as error:
                read(kind, [text])
            assert f"has texts that are no {'time' if kind.startswith('time') else 'date'}" in str(error.value)
            assert f"(e.g. “{text}”)" in str(error.value), kind
    texts = ["01.10.2026 08:00", "31.12.2025 08:30:15", "2025-12-31 08:30:15.5", "01.10.2026", "2026-10-01T08:30", "08:45"]
    expected = [dt.time(8), dt.time(8, 30, 15), dt.time(8, 30, 15, 500000), dt.time(0), dt.time(8, 30), dt.time(8, 45)]
    assert read("time(3)", texts) == expected
    assert read("time(7)", texts[:3]) == ["08:00:00.0000000", "08:30:15.0000000", "08:30:15.5000000"]


def _last_nanosecond_in(zone: str) -> pl.Series:
    """pandas' last date-time (2262-04-11 23:47:16.854775807 in UTC) as a value of ``zone``: its
    local time east of UTC is beyond nanoseconds."""
    return pl.Series([2**63 - 1], dtype=pl.Int64).cast(pl.Datetime("ns")).dt.replace_time_zone("UTC").dt.convert_time_zone(zone)


def test_sqlserver_takes_the_local_time_of_nanoseconds_beyond_them(registry):
    """In Berlin the last nanosecond is 2262-04-12 00:47:16.854775807, beyond nanoseconds: SQL Server
    gets that local time to the microsecond (its driver passes no more), its date for a date column,
    and its local time with the offset for a datetimeoffset column. Before, Polars made it
    1677-09-21 01:12:43.145224 (also in 0.7.0)."""
    connector = registry.connectors["sqlserver"]
    df = pl.DataFrame({"At": _last_nanosecond_in("Europe/Berlin")})
    local = dt.datetime(2262, 4, 12, 0, 47, 16, 854775)
    for types, value in (
        ({"At": "datetime2(7)"}, local),
        ({"At": "datetime2(3)"}, local.replace(microsecond=854000)),
        ({"At": "date"}, local.date()),
        ({"At": "datetimeoffset(7)"}, "2262-04-12 00:47:16.854775 +01:00"),
        ({}, local),  # a column whose type isn't known
    ):
        assert connector.prepare_frame(connector.fit_frame(df, types))["At"].to_list() == [value], types
    assert databases._cut_seconds(df, {"At": "datetime2(3)"}, table="T") == [
        "At: 1 value was cut to milliseconds (e.g. 2262-04-12 00:47:16.854775807 is 2262-04-12 00:47:16.854): the column "
        "At of T holds 3 digits of a second (datetime2(3))"
    ]


class _FarStamps(_SqliteFile):
    """A plugin's connector whose driver gives date-times as microseconds since 1970 (numbers), and
    says that they are date-times: one of them is in the year 10000."""

    def dtype_for(self, description):
        return pl.Datetime("us") if description[0] == "at" else None


def test_the_import_cuts_date_times_beyond_the_year_9999_as_its_setting_says(project, registry, monkeypatch, tmp_path):
    con = sqlite3.connect(tmp_path / "data.db")
    con.execute("CREATE TABLE stamps (at INTEGER, n INTEGER)")
    con.executemany("INSERT INTO stamps VALUES (?, ?)", [(253_402_300_800_000_000, 1), (0, 2)])  # 10000-01-01 and 1970
    con.commit()
    con.close()
    monkeypatch.setitem(registry.connectors, "plugin", _FarStamps())
    project.add_connection("plugin", "plugin", file="data.db")
    stopped = import_table(project, registry, connection="plugin", table="stamps")
    assert stopped.first_error.startswith("Column “at”: 1 value is outside the date-times that Tafl takes in")
    assert stopped.steps[0].remedy == {"outside": "cut"}
    cut = import_table(project, registry, connection="plugin", table="stamps", outside="cut")
    assert cut.first_error is None and cut.df["at"].to_list() == [dt.datetime(9999, 12, 31, 23, 59, 59, 999999), dt.datetime(1970, 1, 1)]
    assert cut.steps[0].messages == [("warning", "1 value of [at] was cut to 9999-12-31 23:59:59.999999")]


def test_the_cut_of_make_series_that_rounds_up_takes_one_decimal_place_fewer():
    """As in a Parquet import: 9…9.95 (37 nines) to 1 decimal place is 10…0.0 of 39 digits, which
    ended with Polars' "Decimal is too large to fit in Decimal128"; values that lose only zeros of
    their scale come in as they are."""
    from tafl.api import make_series, ranges

    class Cut(dict):
        pass

    warnings = []
    with ranges.importing(Cut(outside="cut"), warnings.append):
        series = make_series("x", [decimal.Decimal("9" * 37 + ".95"), decimal.Decimal("1.5")])
    assert series.dtype == pl.Decimal(38, 0) and series.to_list() == [decimal.Decimal(10**37), decimal.Decimal(2)]
    assert warnings == ["2 values of [x] were rounded to 0 decimal places, to fit into the 38 digits of an exact decimal"]
    zeros = make_series("x", [decimal.Decimal("1" * 29 + ".1200000000"), decimal.Decimal("1.5000000000")])
    assert zeros.dtype == pl.Decimal(38, 9) and zeros.to_list() == [decimal.Decimal("1" * 29 + ".12"), decimal.Decimal("1.5")]
