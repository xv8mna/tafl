import hashlib
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import openpyxl
import polars as pl
import pytest

from tafl import cli
from tafl.api import expressions
from tafl.cli import Console, main
from tafl.core import Parameter, Project, catalog
from tafl.core.cancel import CancelEvent

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "make_examples.py"
TAFL_EXE = Path(__file__).resolve().parents[1] / "packaging" / "tafl_cli.py"  # how tafl.exe starts


@pytest.fixture
def demo(tmp_path) -> Path:
    """The demo project from examples/, built in a temporary folder."""
    spec = importlib.util.spec_from_file_location("make_examples", EXAMPLES)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    (tmp_path / "data").mkdir()
    module.write_customers(tmp_path / "data" / "customers.xlsx")
    module.write_orders(tmp_path / "data" / "orders.csv")
    return module.build_project().save(tmp_path / "demo.tafl")


def test_run_demo_project(demo, capsys):
    assert main(["run", str(demo)]) == 0
    output = capsys.readouterr().out
    assert "Done in" in output and "Revenue by customer" in output

    revenue = openpyxl.load_workbook(demo.parent / "output" / "revenue.xlsx")["Revenue"]
    header = [c.value for c in revenue[1]]
    assert header == ["Name", "City", "Revenue", "Orders", "Last order", "Share"]
    assert revenue["C2"].number_format == "#,##0.00 €"
    assert revenue["F2"].number_format == "0.0%"
    shares = [row[5].value for row in revenue.iter_rows(min_row=2)]
    assert sum(shares) == pytest.approx(1.0)

    orders_csv = (demo.parent / "output" / "orders.csv").read_text(encoding="utf-8-sig").splitlines()
    assert orders_csv[0] == "OrderNo;CustomerNo;Date;Net;Status;Name;City;Gross;Month;Size;Order of customer"


def test_preview_run_writes_nothing(demo, capsys):
    assert main(["run", str(demo), "--preview"]) == 0
    assert "(runs only when the project is run)" in capsys.readouterr().out
    assert not (demo.parent / "output").exists()


def test_show_a_step(demo, capsys):
    assert main(["show", str(demo), "--table", "Customers", "--step", "3"]) == 0
    output = capsys.readouterr().out
    assert "6 rows × 3 columns" in output
    assert "Bäckerei Weiß" in output  # repeated spaces collapsed
    assert main(["show", str(demo), "--table", "Customers", "--step", "9"]) == 2


def test_failing_project_returns_1(demo, capsys):
    text = demo.read_text(encoding="utf-8").replace("ROUND([Net] * 1.19, 2)", "ROUND([Nett] * 1.19, 2)")
    demo.write_text(text, encoding="utf-8")
    assert main(["run", str(demo)]) == 1
    output = capsys.readouterr().out
    assert "column [Nett] not found (did you mean [Net]?)" in output
    assert "Table 'Orders' has an error" in output  # Revenue by customer depends on Orders


def test_plugins_and_missing_project(capsys, tmp_path):
    assert main(["plugins"]) == 0
    assert "calc.enumerate" in capsys.readouterr().out
    assert main(["run", str(tmp_path / "missing.tafl")]) == 2


def test_a_project_with_two_tables_of_one_name_does_not_run(capsys, tmp_path):
    tables = [{"id": f"t{n}", "name": "Orders", "steps": []} for n in (1, 2)]
    path = tmp_path / "two.tafl"
    path.write_text(json.dumps({"format": "tafl-project", "format_version": 1, "tables": tables}), encoding="utf-8")
    assert main(["run", str(path)]) == 2
    printed = capsys.readouterr()
    assert "two.tafl can't be opened: the tables" in printed.out + printed.err
    assert "Orders” (t1) and “Orders” (t2) have the same name" in printed.out + printed.err


def test_a_console_without_unicode_gets_words_for_the_symbols(capsys):
    console = Console()
    console.unicode = False  # e.g. output to a file in the Windows code page
    console.print("4. Sort by Revenue ↓, Name → 2 × 3")
    assert capsys.readouterr().out == "4. Sort by Revenue desc, Name -> 2 x 3\n"


def test_long_step_summaries_are_shortened(capsys, monkeypatch):
    console, flushed = Console(), []
    monkeypatch.setattr("builtins.print", lambda *args, **kwargs: flushed.append(kwargs.get("flush")))
    console.step(3, "Keep rows where Kunde is one of " + ", ".join(f"K{i:05d}" for i in range(20_000)), None)
    console.unicode = False
    console.step(4, "Sort by Name", None)
    monkeypatch.undo()
    assert flushed == [True, True]  # each line reaches a log file at once, also if the run is ended then
    console.unicode = True
    console.step(3, "Keep rows where Kunde is one of " + ", ".join(f"K{i:05d}" for i in range(20_000)), None)
    line = capsys.readouterr().out.rstrip("\n")
    assert line.startswith("        3. Keep rows where Kunde is one of K00000, ") and line.endswith("…")
    assert len(line) == len("        3. ") + 300


def test_without_unicode_the_columns_of_a_table_line_up(capsys):
    console = Console()
    console.unicode = False
    console.table(pl.DataFrame({"From → to": ["A → B", "long…", "x"], "n": [1, 2, 3]}), 2)
    lines = capsys.readouterr().out.splitlines()
    assert len({len(line) for line in lines}) == 1, lines
    assert "From -> to" in lines[1] and "| A -> B " in lines[5] and "| long... " in lines[6]


@pytest.fixture
def plugins(tmp_path, monkeypatch) -> Path:
    """A plugin folder with actions that fail in different ways; no plugins of this computer."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.delenv("TAFL_PLUGINS", raising=False)
    folder = tmp_path / "plugins"
    folder.mkdir()
    (folder / "quits.py").write_text("import sys\nsys.exit('plugin says bye')\n", encoding="utf-8")
    (folder / "failing.py").write_text(FAILING, encoding="utf-8")
    return folder


FAILING = '''
import signal
import threading
import time

import polars as pl

from tafl.api import ActionError, action, expressions


@action("demo.interrupt", "Interrupt")
def interrupt(df, p, ctx):
    raise KeyboardInterrupt


@action("demo.ctrl_c", "Ctrl+C")
def ctrl_c(df, p, ctx):
    signal.raise_signal(signal.SIGINT)
    time.sleep(1)  # the handler runs before this ends
    return df


@action("demo.slow_failure", "Slow failure")
def slow_failure(df, p, ctx):
    time.sleep(0.2)
    raise ActionError("The server did not answer")


@action("demo.slow_formula", "Slow formula")
def slow_formula(df, p, ctx):
    threading.Timer(0.3, signal.raise_signal, (signal.SIGINT,)).start()  # Ctrl+C while it runs
    return expressions.filter_rows(df, "(SELECT COUNT(*) FROM range(3000000000) t(i) WHERE i % 7 = 8) = 0")


def _interrupt(*_):
    raise KeyboardInterrupt


@action("demo.old", "Old", version=2, migrate=_interrupt)
def old(df, p, ctx):
    return df


@action("demo.titled", "Titled", summary=_interrupt)
def titled(df, p, ctx):
    return df


@action("demo.source", "Source", kind="source", fingerprint=_interrupt)
def source(df, p, ctx):
    return pl.DataFrame({"a": [1]})
'''


def _plugin_project(folder: Path, *actions: str) -> Path:
    (folder / "orders.csv").write_text("Id\n1\n", encoding="utf-8")
    project = Project(name="Plugins")
    table = project.add_table("Orders")
    project.add_step(table, "csv.import", {"file": "orders.csv"})
    for action_id in actions:
        project.add_step(table, action_id, {})
    return project.save(folder / "plugins.tafl")


def test_plugins_that_try_to_end_the_program(plugins, tmp_path, capsys):
    path = _plugin_project(tmp_path, "demo.interrupt")
    assert main(["--plugins", str(plugins), "run", str(path)]) == 1
    output = capsys.readouterr()
    assert "Warning: Plugin 'quits' failed to load: SystemExit: plugin says bye" in output.err
    assert "The plugin 'failing' tried to end the program (KeyboardInterrupt)" in output.out
    assert "Failed in" in output.out


def test_ctrl_c_stops_a_run(plugins, tmp_path, capsys):
    before = signal.getsignal(signal.SIGINT)
    path = _plugin_project(tmp_path, "demo.ctrl_c", "demo.interrupt")
    assert main(["--plugins", str(plugins), "run", str(path)]) == 130
    output = capsys.readouterr()
    assert "Error: Stopped" in output.err and "Failed in" not in output.out
    assert signal.getsignal(signal.SIGINT) is before


def test_after_ctrl_c_what_ran_is_printed(plugins, tmp_path, capsys):
    """The tables that were done (with their exports), and the steps of the stopped table."""
    path = _plugin_project(tmp_path, "csv.export", "demo.ctrl_c", "demo.interrupt")
    project = Project.load(path)
    project.tables[0].steps[1].params["file"] = "out/orders.csv"
    first = project.add_table("First")
    project.tables.insert(0, project.tables.pop())  # calculated first
    project.add_step(first, "csv.import", {"file": "orders.csv"})
    project.add_step(first, "csv.export", {"file": "out/first.csv"})
    project.save(path)
    assert main(["--plugins", str(plugins), "run", str(path)]) == 130
    output = capsys.readouterr()
    lines = output.out.splitlines()
    assert lines[0] == "First" and lines[3].startswith("  ✓ 2. Export to first.csv   1 row × 1 column")
    assert lines[4] == f"          i Wrote 1 row to {tmp_path / 'out' / 'first.csv'}"
    assert lines[5] == "Orders" and lines[6].startswith("  ✓ 1. Import orders.csv   1 row × 1 column")
    assert lines[8].startswith("  ✓ 2. Export to orders.csv   1 row × 1 column")
    assert lines[10:12] == ["  · 3. Ctrl+C   (stopped)", "        4. Interrupt"]
    assert re.fullmatch(r"Stopped after \d+\.\d\ds", lines[12]) and len(lines) == 13
    assert output.err.endswith("\nError: Stopped\n")
    assert (tmp_path / "out" / "first.csv").exists() and (tmp_path / "out" / "orders.csv").exists()


def test_ctrl_c_while_a_formula_runs_stops_the_run(plugins, tmp_path, capsys):
    """DuckDB reports the interrupted query as an error: that is the stop, not a step error."""
    path = _plugin_project(tmp_path, "demo.slow_formula", "csv.export")
    before = signal.signal(signal.SIGINT, lambda *_: None)  # never a Ctrl+C for pytest itself
    try:
        started = time.perf_counter()
        assert main(["--plugins", str(plugins), "run", str(path)]) == 130
        assert time.perf_counter() - started < 10
    finally:
        signal.signal(signal.SIGINT, before)
    output = capsys.readouterr()
    assert "Query interrupted" not in output.out and "Failed in" not in output.out
    assert "  · 2. Slow formula   (stopped)" in output.out and output.err.endswith("Error: Stopped\n")


def test_ctrl_c_is_seen_at_once_while_python_waits_for_a_library():
    """A library call that doesn't look for signals (as a DuckDB query sometimes does) holds back
    the interruption until it is over, but the stop is set at once by another thread."""
    stop, seen = CancelEvent(), []
    stop.when_set(lambda: seen.append((threading.current_thread().name, time.perf_counter())))
    before = signal.signal(signal.SIGINT, lambda *_: None)  # never a Ctrl+C for pytest itself
    started = time.perf_counter()
    try:
        with pytest.raises(KeyboardInterrupt), cli._ctrl_c(stop):
            threading.Timer(0.05, signal.raise_signal, (signal.SIGINT,)).start()
            hashlib.pbkdf2_hmac("sha256", b"x", b"y", 2_000_000)  # a second or so without looking for signals
    finally:
        signal.signal(signal.SIGINT, before)
    ended = time.perf_counter()  # the interruption came when the call was over
    assert seen and seen[0][0] == "ctrl-c" and seen[0][1] - started < (ended - started) / 2
    assert signal.set_wakeup_fd(-1) == -1  # the watching ended


def test_ctrl_c_while_the_stop_event_holds_its_lock_doesnt_hang():
    """The Ctrl+C handler runs in the main thread, also in the middle of the stop event's own
    code: it must not wait for the event's lock, which that code holds (it hung there)."""
    stop, seen = CancelEvent(), []
    stop.when_set(lambda: seen.append(threading.current_thread().name))
    before = signal.signal(signal.SIGINT, lambda *_: None)  # never a Ctrl+C for pytest itself
    try:
        with pytest.raises(KeyboardInterrupt), cli._ctrl_c(stop):
            with stop._lock:  # as when the handler comes while a query's stopping is removed
                signal.raise_signal(signal.SIGINT)
                time.sleep(0.2)  # the handler runs here: it must return at once
    finally:
        signal.signal(signal.SIGINT, before)
    assert stop.is_set()
    deadline = time.perf_counter() + 5
    while not seen and time.perf_counter() < deadline:  # the watching thread calls the callbacks
        time.sleep(0.01)
    assert seen == ["ctrl-c"]


def test_a_stop_event_set_from_a_signal():
    stop, seen = CancelEvent(), []
    stop.when_set(lambda: seen.append("first"))
    with stop._lock:
        stop.set_from_signal()  # takes no lock
    assert stop.is_set() and seen == []
    stop.when_set(lambda: seen.append("later"))  # set already: at once
    stop.set()  # the rest: the callbacks
    assert seen == ["later", "first"]
    stop.clear()
    assert not stop.is_set()


def _one_table(folder: Path) -> Path:
    """A project that imports orders.csv and writes out.csv."""
    (folder / "orders.csv").write_text("Id\n1\n", encoding="utf-8")
    project = Project(name="Orders")
    table = project.add_table("Orders")
    project.add_step(table, "csv.import", {"file": "orders.csv"})
    project.add_step(table, "csv.export", {"file": "out.csv"})
    return project.save(folder / "orders.tafl")


def test_as_the_program_ctrl_c_is_ignored_once_the_work_is_over(tmp_path, monkeypatch, capsys):
    """tafl.exe, tafl and python -m tafl: a Ctrl+C while Python ends can make the program hang,
    so from the end of the work on Ctrl+C does nothing."""
    monkeypatch.setattr(sys, "argv", ["tafl", "run", str(_one_table(tmp_path))])
    before = signal.signal(signal.SIGINT, lambda *_: None)  # never a Ctrl+C for pytest itself
    try:
        assert main() == 0
        assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN
        signal.raise_signal(signal.SIGINT)  # does nothing
    finally:
        signal.signal(signal.SIGINT, before)
    assert "Done in" in capsys.readouterr().out
    assert main(["run", str(tmp_path / "orders.tafl")]) == 0  # called with a command line: as before
    assert signal.getsignal(signal.SIGINT) is before


def test_a_ctrl_c_as_the_program_ends_changes_nothing(tmp_path, monkeypatch, capsys):
    """Ctrl+C just after "Done in" (e.g. held down): the result stays, and Ctrl+C is still
    switched off, also when one comes just as the handler is changed."""
    monkeypatch.setattr(sys, "argv", ["tafl", "run", str(_one_table(tmp_path))])
    switch = signal.signal

    def switching(signum, handler):
        if handler is signal.SIG_IGN:
            signal.raise_signal(signal.SIGINT)  # Ctrl+C just then
        return switch(signum, handler)

    before = switch(signal.SIGINT, lambda *_: None)  # never a Ctrl+C for pytest itself
    try:
        monkeypatch.setattr(signal, "signal", switching)
        assert main() == 0
        monkeypatch.setattr(signal, "signal", switch)
        assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN
    finally:
        switch(signal.SIGINT, before)
    output = capsys.readouterr()
    assert "Done in" in output.out and "Stopped" not in output.err


def test_an_interruption_once_the_work_is_over_keeps_the_result(tmp_path, monkeypatch, capsys):
    """A KeyboardInterrupt that comes as the command ends (Ctrl+C just after "Done in")."""
    watch = cli._watch_for_ctrl_c

    def watching(stop):
        end = watch(stop)

        def ending():
            end()
            raise KeyboardInterrupt

        return ending

    monkeypatch.setattr(cli, "_watch_for_ctrl_c", watching)
    before = signal.getsignal(signal.SIGINT)
    assert main(["run", str(_one_table(tmp_path))]) == 0
    output = capsys.readouterr()
    assert "Done in" in output.out and "Stopped" not in output.err
    assert signal.getsignal(signal.SIGINT) is before


def test_a_ctrl_c_before_the_command_stops_it_at_once(tmp_path, capsys):
    """E.g. while tafl.exe loads its modules: packaging/tafl_cli.py keeps it for main()."""
    path, early = _one_table(tmp_path), threading.Event()
    before = signal.getsignal(signal.SIGINT)
    assert main(["run", str(path)], ctrl_c=early) == 0  # not set: the command runs
    assert "Done in" in capsys.readouterr().out
    (tmp_path / "out.csv").unlink()
    early.set()
    assert main(["run", str(path)], ctrl_c=early) == 130
    assert capsys.readouterr() == ("", "Error: Stopped\n")
    assert not (tmp_path / "out.csv").exists()
    assert signal.getsignal(signal.SIGINT) is before


START = '''
import builtins
import multiprocessing
import runpy
import signal
import sys

script, how, *args = sys.argv[1:]
load = builtins.__import__


def loading(name, *more, **options):
    if name == "tafl.cli":  # Ctrl+C while the program loads its modules
        builtins.__import__ = load
        signal.raise_signal(signal.SIGINT)
    return load(name, *more, **options)


def worker():
    print("worker", signal.getsignal(signal.SIGINT) is signal.default_int_handler)
    sys.exit(0)


if how == "ctrl-c":
    builtins.__import__ = loading
if how == "worker":
    multiprocessing.freeze_support = worker
    args = ["--multiprocessing-fork", "parent_pid=1", "pipe_handle=2"]
sys.argv = ["tafl", *args]
runpy.run_path(script, run_name="__main__")
'''


def test_tafl_exe_keeps_a_ctrl_c_that_comes_while_it_starts(tmp_path):
    """Without it, Ctrl+C in the first moment gives a KeyboardInterrupt in the middle of loading
    a library: a traceback, or a crash."""
    path = _one_table(tmp_path)
    (tmp_path / "start.py").write_text(START, encoding="utf-8")
    environment = {**os.environ, "APPDATA": str(tmp_path / "appdata")}  # no plugins of this computer
    environment.pop("TAFL_PLUGINS", None)

    def start(how: str, *args: str) -> subprocess.CompletedProcess:
        command = [sys.executable, "-I", str(tmp_path / "start.py"), str(TAFL_EXE), how, *args]
        return subprocess.run(command, capture_output=True, text=True, errors="replace", env=environment, timeout=120)

    stopped = start("ctrl-c", "run", str(path))
    assert (stopped.returncode, stopped.stderr) == (130, "Error: Stopped\n")
    assert not (tmp_path / "out.csv").exists()
    done = start("plain", "run", str(path))
    assert done.returncode == 0 and "Done in" in done.stdout and (tmp_path / "out.csv").exists()
    worker = start("worker")  # a plugin's worker process: Python's own handling of Ctrl+C
    assert (worker.returncode, worker.stdout) == (0, "worker True\n")


HOOKED = '''
import runpy
import signal
import sys

hook, script, *args = sys.argv[1:]
# PyInstaller runs its run-time hooks and then the script, all in the module __main__
names = runpy.run_path(hook, run_name="__main__")
signal.raise_signal(signal.SIGINT)  # a Ctrl+C while PyInstaller's other hooks load modules
sys.argv = ["tafl", *args]
runpy.run_path(script, init_globals=names, run_name="__main__")
'''


@pytest.mark.parametrize("command", ["run", "show"])
def test_tafl_exe_keeps_a_ctrl_c_from_its_run_time_hook_on(command, tmp_path):
    """The hook (packaging/pyi_rth_tafl_cli.py) runs before PyInstaller's other hooks: up to 0.6.4 a
    Ctrl+C while they loaded modules gave a traceback, and the exit code 1."""
    path = _one_table(tmp_path)
    (tmp_path / "hooked.py").write_text(HOOKED, encoding="utf-8")
    environment = {**os.environ, "APPDATA": str(tmp_path / "appdata"), "LOCALAPPDATA": str(tmp_path / "local")}
    environment.pop("TAFL_PLUGINS", None)
    arguments = ["run", str(path)] if command == "run" else ["show", str(path), "--table", "Orders"]
    command_line = [sys.executable, str(tmp_path / "hooked.py"), str(TAFL_EXE.parent / "pyi_rth_tafl_cli.py"), str(TAFL_EXE)]
    stopped = subprocess.run(
        [*command_line, *arguments], capture_output=True, text=True, errors="replace", env=environment, timeout=120
    )
    assert (stopped.returncode, stopped.stderr) == (130, "Error: Stopped\n")
    assert not (tmp_path / "out.csv").exists()


SLOW = "=(SELECT COUNT(*) FROM range(30000000000) t(i) WHERE i % 7 = 8)"  # takes minutes


@pytest.mark.parametrize("ctrl_c", ["signal", "watching"])
def test_ctrl_c_during_a_parameter_formula_stops_the_run(ctrl_c, tmp_path, monkeypatch, capsys):
    """At once, and as the stop: no error of the parameter. Also when only the thread that
    watches for Ctrl+C sets the stop (Python's own handling may not come while DuckDB runs)."""
    (tmp_path / "orders.csv").write_text("Id\n1\n", encoding="utf-8")
    project = Project(name="Slow", parameters=[Parameter("Slow", SLOW)])
    table = project.add_table("Orders")
    project.add_step(table, "csv.import", {"file": "orders.csv"})
    project.add_step(table, "calc.columns", {"columns": [{"name": "X", "formula": "{Slow}"}]})
    project.add_step(table, "csv.export", {"file": "out.csv"})
    path = project.save(tmp_path / "slow.tafl")

    running, stops, pressed, evaluate = threading.Event(), [], [], expressions.evaluate

    def evaluating(*args, **kwargs):  # the first formula is the parameter's
        running.set()
        return evaluate(*args, **kwargs)

    class Stop(CancelEvent):
        def __init__(self) -> None:
            super().__init__()
            stops.append(self)

    def press() -> None:
        running.wait(30)
        time.sleep(0.3)
        pressed.append(time.perf_counter())
        if ctrl_c == "signal":
            signal.raise_signal(signal.SIGINT)
        else:
            stops[0].set()

    monkeypatch.setattr(expressions, "evaluate", evaluating)
    monkeypatch.setattr(cli, "CancelEvent", Stop)
    before = signal.signal(signal.SIGINT, lambda *_: None)  # never a Ctrl+C for pytest itself
    try:
        threading.Thread(target=press, daemon=True).start()
        assert main(["run", str(path)]) == 130
        assert time.perf_counter() - pressed[0] < 3  # not the 5 seconds a parameter's formula may take
    finally:
        signal.signal(signal.SIGINT, before)
    output = capsys.readouterr()
    assert re.fullmatch(r"Stopped after \d+\.\d\ds\n", output.out) and output.err == "Error: Stopped\n"
    assert not (tmp_path / "out.csv").exists()


def test_keyboard_interrupt_from_plugin_functions_is_their_error(plugins, tmp_path, capsys):
    """A migrate, summary or fingerprint function that raises KeyboardInterrupt doesn't stop the run."""
    path = _plugin_project(tmp_path, "demo.titled", "demo.old")
    project = Project.load(path)
    project.add_step(project.add_table("Other"), "demo.source", {})
    project.save(path)
    assert main(["--plugins", str(plugins), "run", str(path)]) == 1
    output = capsys.readouterr()
    assert "  ✓ 2. Titled   1 row × 1 column" in output.out
    assert "  ✗ 3. Old\n" in output.out
    assert "Could not read the step settings: The plugin 'failing' tried to end the program (KeyboardInterrupt)" in output.out
    assert "  ✓ 1. Source   1 row × 1 column" in output.out
    assert "Failed in" in output.out and "Stopped" not in output.err


def test_a_failed_step_shows_how_long_it_ran(plugins, tmp_path, capsys):
    path = _plugin_project(tmp_path, "demo.slow_failure")
    assert main(["--plugins", str(plugins), "run", str(path)]) == 1
    assert re.search(r"✗ 2\. Slow failure   0\.[2-9]\ds\n +The server did not answer", capsys.readouterr().out)


def test_plain_messages_for_a_project_that_isnt_there(tmp_path, capsys):
    assert main(["run", str(tmp_path / "missing.tafl")]) == 2
    assert capsys.readouterr().err == f"Error: There is no project file {tmp_path / 'missing.tafl'}\n"
    assert main(["show", str(tmp_path), "--table", "Orders"]) == 2
    assert capsys.readouterr().err == f"Error: {tmp_path} is a folder, not a project file\n"


def test_plugin_folders_that_dont_exist_get_a_warning(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.delenv("TAFL_PLUGINS", raising=False)
    assert main(["--plugins", str(tmp_path / "missing"), "plugins"]) == 0
    assert f"Warning: The plugin folder {tmp_path / 'missing'} does not exist" in capsys.readouterr().err


@pytest.fixture
def no_plugins(tmp_path, monkeypatch):
    """No plugins of this computer: none from %APPDATA%\\Tafl\\plugins or TAFL_PLUGINS."""
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.delenv("TAFL_PLUGINS", raising=False)


def test_the_catalog_as_json(no_plugins, registry, capsysbinary):
    """Nothing but the JSON on stdout, in ASCII: an arrow of a help text is an escape."""
    assert main(["catalog", "--json"]) == 0
    output = capsysbinary.readouterr()
    assert output.err == b"" and output.out.isascii() and output.out.endswith(b"}\n")
    data = json.loads(output.out)
    assert (data["format"], data["format_version"]) == ("tafl-catalog", "1.0")
    assert [action["id"] for action in data["actions"]] == sorted(registry.actions)
    assert all(plugin["builtin"] and plugin["path"] is None and not plugin["errors"] for plugin in data["plugins"])
    assert "\\u2192" in output.out.decode("ascii") and "→" in json.dumps(data, ensure_ascii=False)


def test_the_catalog_as_a_readable_list(no_plugins, registry, capsys):
    assert main(["catalog"]) == 0
    output = capsys.readouterr()
    assert output.out.startswith(f"{len(registry.actions)} actions\n\nCalculate\n") and output.err == ""
    assert '\n    file: file, "File", required, default "", shown when source is "file"\n' in output.out
    assert output.out.endswith(" formula functions: 'tafl catalog --json' describes them, with all of the above\n")


def test_the_catalog_with_a_command_line_that_cant_be_used(no_plugins, capsys):
    with pytest.raises(SystemExit) as stopped:
        main(["catalog", "--jsn"])
    assert stopped.value.code == 2 and "unrecognized arguments: --jsn" in capsys.readouterr().err


OWN_KIND = '''
from dataclasses import dataclass
from typing import ClassVar

from tafl.api import AddedColumn, P, action


@dataclass(frozen=True, kw_only=True)
class Color(P.Param):
    kind: ClassVar[str] = "color"


@action("demo.paint", "Paint", kind="source", params=[Color("color", "Color", default=(255, 0, 0))],
        adds_columns=[AddedColumn("Painted", "boolean")])
def paint(df, p, ctx):
    """Paints → red."""
'''


def test_the_catalog_with_plugins_and_one_that_fails_to_load(plugins, capsysbinary):
    """A plugin with its own kind of setting is in the catalog with the common fields; a plugin
    that fails to load is in it with its error, and the exit code is 1. The JSON is complete."""
    (plugins / "paint.py").write_text(OWN_KIND, encoding="utf-8")
    assert main(["--plugins", str(plugins), "catalog", "--json"]) == 1
    output = capsysbinary.readouterr()
    assert output.err.decode() == "Warning: Plugin 'quits' failed to load: SystemExit: plugin says bye\n"
    assert output.out.isascii()
    data = json.loads(output.out)
    entries = {plugin["name"]: plugin for plugin in data["plugins"]}
    assert list(entries)[-3:] == ["failing", "paint", "quits"]  # after the built-in ones
    assert entries["quits"]["errors"][0].splitlines()[-1] == "SystemExit: plugin says bye"
    assert (entries["quits"]["builtin"], entries["quits"]["path"], entries["quits"]["actions"]) == (False, str(plugins / "quits.py"), [])
    assert entries["failing"]["actions"][0] == "demo.interrupt" and entries["failing"]["errors"] == []
    paint = next(action for action in data["actions"] if action["id"] == "demo.paint")
    assert paint["settings"] == [{"key": "color", "kind": "color", "label": "Color", "required": False, "default": [255, 0, 0], "help": "", "visible_if": None}]
    assert paint["settings_schema"]["properties"] == {"color": {}} and paint["plugin"] == "paint"
    assert paint["adds_columns"] == [{"name": "Painted", "type": "boolean", "when": None}]
    assert paint["help"] == "Paints → red."
    assert len(data["functions"]) > 400 and len(data["connection_types"]) == 2 and len(data["actions"]) > 40

    assert main(["--plugins", str(plugins), "catalog"]) == 1  # readable: the same exit code and warning
    output = capsysbinary.readouterr()
    assert b"\n  demo.paint  Paint  (source, version 1, plugin paint)\n    color: color, \"Color\", default [255, 0, 0]\n" in output.out
    assert output.err.decode() == "Warning: Plugin 'quits' failed to load: SystemExit: plugin says bye\n"


def test_the_json_reaches_a_pipe_as_it_is(registry, tmp_path):
    """The bytes go past the text layer: a pipe in the Windows code page would write ? for a
    character such as → without a message. The escapes come back as the characters."""
    environment = {**os.environ, "APPDATA": str(tmp_path / "appdata"), "PYTHONIOENCODING": "cp1252"}
    for name in ("TAFL_PLUGINS", "PYTHONUTF8"):
        environment.pop(name, None)
    done = subprocess.run([sys.executable, "-m", "tafl", "catalog", "--json"], capture_output=True, env=environment, timeout=120)
    assert (done.returncode, done.stderr) == (0, b"")
    assert done.stdout.isascii() and b"\r" not in done.stdout
    assert json.loads(done.stdout) == catalog.build(registry)  # every character as it is


NOISY = '''
import ctypes
import os
import subprocess
import sys
from dataclasses import dataclass

from tafl.api import P, action

print("print while loading → ü")
sys.stdout.write("sys.stdout while loading\\n")
sys.__stdout__.write("sys.__stdout__ while loading\\n")  # kept in its buffer for a while
os.write(1, b"descriptor 1 while loading\\n")
subprocess.run([sys.executable, "-c", "print('a program that a plugin starts while loading')"])
if sys.platform == "win32":
    ctypes.CDLL("ucrtbase").puts(b"C code while loading")  # kept in the buffer of C
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetStdHandle.restype = ctypes.c_void_p
    text = b"the standard output handle while loading\\n"
    kernel32.WriteFile(ctypes.c_void_p(kernel32.GetStdHandle(-11)), text, len(text), ctypes.byref(ctypes.c_uint32()), None)


@dataclass(frozen=True, kw_only=True)
class Loud(P.Text):
    def initial(self):
        print("print while the catalog is built")
        return super().initial()


@action("demo.loud", "Loud", params=[Loud("text", "Text")])
def loud(df, p, ctx):
    return df
'''
WRITTEN = [
    "print while loading",
    "sys.stdout while loading",
    "sys.__stdout__ while loading",
    "descriptor 1 while loading",
    "a program that a plugin starts while loading",
    "print while the catalog is built",
]
ON_WINDOWS = ["C code while loading", "the standard output handle while loading"]


def test_the_json_is_all_that_stdout_gets(registry, tmp_path):
    """What a plugin writes to stdout while it loads, and while the catalog is built, goes to
    stderr, in the ways docs/catalog.md names: print, sys.__stdout__, descriptor 1, a program it
    starts, C code, the standard output handle. A program that reads the JSON gets the JSON and
    nothing else; the readable list stays as it was."""
    folder = tmp_path / "plugins"
    folder.mkdir()
    (folder / "noisy.py").write_text(NOISY, encoding="utf-8")
    environment = {**os.environ, "APPDATA": str(tmp_path / "appdata"), "PYTHONIOENCODING": "cp1252"}
    for name in ("TAFL_PLUGINS", "PYTHONUTF8"):
        environment.pop(name, None)
    command = [sys.executable, "-m", "tafl", "--plugins", str(folder), "catalog"]
    done = subprocess.run([*command, "--json"], capture_output=True, env=environment, timeout=120)
    assert done.returncode == 0 and done.stdout.isascii() and done.stdout.endswith(b"}\n")
    data = json.loads(done.stdout)
    assert [action["id"] for action in data["actions"]] == sorted([*registry.actions, "demo.loud"])
    errors = done.stderr.decode("cp1252")
    assert all(text in errors for text in WRITTEN), errors
    assert all((text in errors) == (sys.platform == "win32") for text in ON_WINDOWS), errors
    readable = subprocess.run(command, capture_output=True, env=environment, timeout=120)
    assert readable.returncode == 0 and b"print while loading" in readable.stdout and b"demo.loud  Loud" in readable.stdout


DETACH = 'import io\nimport sys\n\nsys.stdout = io.TextIOWrapper(sys.stdout.detach(), encoding="utf-8")\n'
FAILS = 'raise RuntimeError("Fehler → ü")\n'
FAILED = b"Warning: Plugin 'b_fails' failed to load: RuntimeError: Fehler \\u2192 \xfc"  # stderr in cp1252, escapes


def _catalog_in_a_pipe(tmp_path, plugins: dict[str, str], *before: str) -> subprocess.CompletedProcess:
    """tafl ... catalog --json with these plugins, in a pipe in the Windows code page."""
    folder = tmp_path / "plugins"
    folder.mkdir(parents=True)
    for name, code in plugins.items():
        (folder / name).write_text(code, encoding="utf-8")
    environment = {**os.environ, "APPDATA": str(tmp_path / "appdata"), "PYTHONIOENCODING": "cp1252"}
    for name in ("TAFL_PLUGINS", "PYTHONUTF8"):
        environment.pop(name, None)
    command = [sys.executable, "-m", "tafl", *before, "--plugins", str(folder), "catalog", "--json"]
    done = subprocess.run(command, capture_output=True, env=environment, timeout=120)
    assert done.stdout.isascii() and json.loads(done.stdout)["format"] == "tafl-catalog", (done.returncode, done.stderr[-500:])
    return done


@pytest.mark.parametrize(
    ("with_it", "code", "said"),
    [
        ({}, 0, b""),
        ({"b_fails.py": FAILS}, 1, FAILED),
        ({"b_vague.py": 'from tafl.api import Action\n\nmade = Action("demo.made", "Made", print, description=None)\n'}, 1, b"Action 'demo.made' can't be described"),
    ],
)
def test_a_plugin_that_wraps_its_stdout_anew(tmp_path, with_it, code, said):
    """The common line of a plugin that wants UTF-8: it detaches "its" stdout. That is a stream
    of its own while the plugins load, not Tafl's stderr: the JSON, the messages and the exit
    code stay as they are."""
    done = _catalog_in_a_pipe(tmp_path, {"a_detach.py": DETACH, **with_it})
    assert done.returncode == code and said in done.stderr, done.stderr[-500:]
    assert b"detached" not in done.stderr and b"lost sys.stderr" not in done.stderr


TALKS = """
import os
import threading
import time


def talk():
    while threading.main_thread().is_alive():  # before, while and after the JSON is written
        print("thread line")
        os.write(1, b"thread line on descriptor 1\\n")
        time.sleep(0.001)
    for _ in range(10):  # and at the end of the program, which waits for this thread
        print("thread line at the end")
        os.write(1, b"thread line at the end on descriptor 1\\n")


def keep_talking():
    while True:  # also while Python ends
        print("daemon thread line")
        time.sleep(0.001)


threading.Thread(target=talk).start()
threading.Thread(target=keep_talking, daemon=True).start()
"""


def test_a_plugin_thread_that_prints_while_the_json_is_written(tmp_path):
    """The program keeps stdout for the JSON alone up to its end: a plugin's thread that prints
    in a loop, also to descriptor 1, before, while and after the JSON is written, reaches stderr."""
    done = _catalog_in_a_pipe(tmp_path, {"talks.py": TALKS})
    assert done.returncode == 0 and b"thread line" not in done.stdout and done.stdout.endswith(b"}\n")
    end = os.linesep.encode()
    assert b"thread line at the end" + end in done.stderr and b"thread line at the end on descriptor 1\n" in done.stderr
    assert b"daemon thread line" + end in done.stderr


WAITS = """
import os
import threading
import time


def wait():
    end = time.perf_counter() + 20
    while not os.path.exists(SIGNAL) and time.perf_counter() < end:
        time.sleep(0.01)


threading.Thread(target=wait).start()  # not a daemon: the program waits for it at its end
"""


def test_the_program_keeps_no_copy_of_stdout_after_the_json(tmp_path):
    """Also when a plugin keeps the program running, its reader gets the end of stdout with the
    end of the JSON. (Run by the interpreter itself: a launcher, such as the python.exe of a
    virtual environment, keeps a copy of stdout until the program ends.)"""
    folder, signal_file = tmp_path / "plugins", tmp_path / "go"
    folder.mkdir()
    (folder / "waits.py").write_text(WAITS.replace("SIGNAL", repr(str(signal_file))), encoding="utf-8")
    environment = {**os.environ, "APPDATA": str(tmp_path / "appdata"), "PYTHONPATH": os.pathsep.join(filter(None, sys.path))}
    environment.pop("TAFL_PLUGINS", None)
    interpreter = getattr(sys, "_base_executable", sys.executable)
    started = time.perf_counter()
    child = subprocess.Popen(
        [interpreter, "-m", "tafl", "--plugins", str(folder), "catalog", "--json"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=environment
    )
    try:
        written = child.stdout.read()  # up to the end of stdout
        seconds, running = time.perf_counter() - started, child.poll() is None
    finally:
        signal_file.write_text("go", encoding="utf-8")
        child.wait(timeout=120)
    assert json.loads(written)["format"] == "tafl-catalog" and child.returncode == 0
    assert running and seconds < 15, seconds  # the plugin's thread waits 20 seconds for the signal


def test_a_plugin_that_detaches_sys_dunder_stdout(tmp_path):
    """sys.__stdout__ is a stream of its own too while the plugins load: the real stdout, which
    the JSON goes to, stays whole."""
    done = _catalog_in_a_pipe(tmp_path, {"a_dunder.py": "import sys\n\nsys.__stdout__.detach()\n"})
    assert done.returncode == 0 and done.stderr == b""


def test_a_plugin_that_wraps_its_stdout_anew_with_a_folder_that_isnt_there(tmp_path):
    done = _catalog_in_a_pipe(tmp_path, {"a_detach.py": DETACH}, "--plugins", str(tmp_path / "missing"))
    assert done.returncode == 0 and b"Warning: The plugin folder " in done.stderr and b"does not exist" in done.stderr


def test_a_plugin_that_reconfigures_or_closes_its_stdout(tmp_path):
    """Tafl's stderr keeps its encoding (here the Windows code page, with escapes), and its messages."""
    reconfigures = _catalog_in_a_pipe(tmp_path / "a", {"a_utf8.py": 'import sys\nsys.stdout.reconfigure(encoding="utf-8")\n', "b_fails.py": FAILS})
    assert reconfigures.returncode == 1 and FAILED in reconfigures.stderr
    closes = _catalog_in_a_pipe(tmp_path / "b", {"a_closes.py": "import sys\nsys.stdout.close()\n", "b_fails.py": FAILS})
    assert closes.returncode == 1 and FAILED in closes.stderr
    descriptor = _catalog_in_a_pipe(tmp_path / "c", {"a_closes.py": "import os, sys\nos.close(sys.stdout.fileno())\n", "b_fails.py": FAILS})
    assert descriptor.returncode == 1 and FAILED in descriptor.stderr  # Tafl's own descriptor 2 is still there


def test_without_descriptors_stdout_goes_to_stderr_all_the_same(plugins, monkeypatch, capsys):
    """A program started without descriptors 1 and 2 (here: they can't be copied): what plugins
    print goes to sys.stderr, and a plugin that closes its stdout doesn't close sys.stderr."""
    (plugins / "quits.py").unlink()
    (plugins / "a_prints.py").write_text('import sys\n\nprint("printed while loading")\nsys.stdout.close()\n', encoding="utf-8")
    (plugins / "b_fails.py").write_text(FAILS, encoding="utf-8")

    def no_copy(descriptor):
        raise OSError(9, "Bad file descriptor")

    monkeypatch.setattr(cli.os, "dup", no_copy)
    assert main(["--plugins", str(plugins), "catalog", "--json"]) == 1
    output = capsys.readouterr()
    assert json.loads(output.out)["format"] == "tafl-catalog"
    assert "printed while loading" in output.err and "Plugin 'b_fails' failed to load: RuntimeError: Fehler" in output.err


def test_without_a_stdout_the_json_goes_nowhere(no_plugins, capsys, monkeypatch):
    """A program started without stdout (sys.stdout is None): not to stderr either."""

    def no_copy(descriptor):
        raise OSError(9, "Bad file descriptor")

    monkeypatch.setattr(cli.os, "dup", no_copy)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "__stdout__", None)
    assert main(["catalog", "--json"]) == 0
    assert capsys.readouterr().err == ""


IN_A_CONSOLE = r'''
import io, json, os, sys

errors = open(sys.argv[1], "wb", buffering=0)  # stderr a file (2> errors.txt), stdout the console
os.dup2(errors.fileno(), 2)
sys.stderr = io.TextIOWrapper(open(2, "wb", closefd=False), encoding="utf-8", errors="backslashreplace", line_buffering=True)
console = type(getattr(sys.stdout, "buffer", sys.stdout).raw).__name__ == "_WindowsConsoleIO"
from tafl.cli import main

code = main(["--plugins", sys.argv[2], "catalog", "--json"])
with open(sys.argv[3], "w", encoding="utf-8") as report:
    json.dump({"console": console, "exit": code}, report)
'''


@pytest.mark.skipif(sys.platform != "win32", reason="a console of Windows")
def test_a_plugin_that_writes_to_its_console_while_stderr_is_a_file(tmp_path):
    """stdout a console, stderr a file: a plugin that writes to sys.__stdout__ while it loads
    loads, and its text goes to the file. (The console's own stream can't write to a file.)"""
    folder = tmp_path / "plugins"
    folder.mkdir()
    (folder / "writes.py").write_text('import sys\n\nprint("P print")\nsys.__stdout__.write("Q dunder\\n")\nsys.__stdout__.flush()\n', encoding="utf-8")
    (tmp_path / "child.py").write_text(IN_A_CONSOLE, encoding="utf-8")
    environment = {**os.environ, "APPDATA": str(tmp_path / "appdata")}
    environment.pop("TAFL_PLUGINS", None)
    hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0)
    errors, report = tmp_path / "errors.txt", tmp_path / "report.json"
    subprocess.run(
        [sys.executable, str(tmp_path / "child.py"), str(errors), str(folder), str(report)],
        env=environment, creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=hidden, timeout=120,
    )
    found = json.loads(report.read_text(encoding="utf-8"))
    if not found["console"]:
        pytest.skip("no console for stdout here")
    written = errors.read_text(encoding="utf-8")
    assert found["exit"] == 0 and "P print" in written and "Q dunder" in written and "failed to load" not in written, written


def test_stdout_is_as_before_once_the_catalog_is_written(plugins, capfd):
    """In the same process: afterwards descriptor 1 and sys.stdout are stdout again."""
    (plugins / "quits.py").unlink()
    (plugins / "noisy.py").write_text(NOISY.replace("demo.loud", "demo.loud_here"), encoding="utf-8")
    assert main(["--plugins", str(plugins), "catalog", "--json"]) == 0
    print("after the catalog")
    os.write(1, b"descriptor 1 after the catalog\n")
    output = capfd.readouterr()
    assert output.out.startswith("{\n") and output.out.endswith("}\nafter the catalog\ndescriptor 1 after the catalog\n")
    assert all(text in output.err for text in WRITTEN), output.err


MALFORMED = {  # they load, but their declarations break a description
    "visible_list": (
        "from tafl.api import P, action\n\n\n"
        '@action("demo.vis", "Vis", params=[P.Choice("mode", "Mode", ["a", "b"]), P.Text("x", "X", visible_if=[("mode", "a")])])\n'
        "def vis(df, p, ctx):\n    return df\n\n\n"
        '@action("demo.fine", "Fine")\n'
        "def fine(df, p, ctx):\n    return df\n"
    ),
    "no_description": (
        "from tafl.api import Action\n\n\n"
        "def run(df, p, ctx):\n    return df\n\n\n"
        'made = Action("demo.made", "Made", run, description=None)\n'
    ),
}


def test_an_action_that_cant_be_described_gives_exit_code_1(no_plugins, registry, tmp_path, capsysbinary):
    """The JSON is complete and valid without it; the warning names the plugin and the action."""
    for name, code in MALFORMED.items():
        (tmp_path / f"{name}.py").write_text(code, encoding="utf-8")
    assert main(["--plugins", str(tmp_path), "catalog", "--json"]) == 1
    output = capsysbinary.readouterr()
    data = json.loads(output.out)
    assert output.out.isascii() and len(data["actions"]) == len(registry.actions) + 1  # demo.fine
    assert output.err.decode().splitlines() == [
        "Warning: Plugin 'no_description': Action 'demo.made' can't be described: AttributeError: 'NoneType' object has no attribute 'splitlines'",
        "Warning: Plugin 'visible_list': Action 'demo.vis' can't be described: AttributeError: 'list' object has no attribute 'items'",
    ]
    assert main(["--plugins", str(tmp_path), "catalog"]) == 1  # the readable list too
    assert b"demo.fine  Fine" in capsysbinary.readouterr().out


@pytest.mark.parametrize("failing_plugin", [False, True])
def test_a_reader_that_closes_the_pipe_early(tmp_path, failing_plugin):
    """E.g. a program that needs only the start: no traceback, and the exit code that the command
    has anyway (1 for a plugin that failed to load). The JSON is far bigger than the pipe holds."""
    folder = tmp_path / "plugins"
    folder.mkdir()
    if failing_plugin:
        (folder / "quits.py").write_text("raise RuntimeError('broken plugin')\n", encoding="utf-8")
    environment = {**os.environ, "APPDATA": str(tmp_path / "appdata")}
    environment.pop("TAFL_PLUGINS", None)
    for arguments in (["catalog", "--json"], ["catalog"]):
        child = subprocess.Popen(
            [sys.executable, "-m", "tafl", "--plugins", str(folder), *arguments], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment
        )
        assert len(child.stdout.read(100)) == 100
        child.stdout.close()
        errors = child.stderr.read().decode("utf-8", "replace").replace("\r\n", "\n")
        assert child.wait(timeout=120) == (1 if failing_plugin else 0), (arguments, errors)
        assert "Traceback" not in errors and "Exception ignored" not in errors, (arguments, errors)
        assert errors == ("Warning: Plugin 'quits' failed to load: RuntimeError: broken plugin\n" if failing_plugin else ""), errors


def test_a_plugin_that_writes_at_the_end_after_the_reader_closed_the_pipe(tmp_path):
    """Its text goes to stderr all the same, and the command ends as it would."""
    folder = tmp_path / "plugins"
    folder.mkdir()
    (folder / "ends.py").write_text('import atexit\n\natexit.register(print, "a plugin at the end")\n', encoding="utf-8")
    environment = {**os.environ, "APPDATA": str(tmp_path / "appdata")}
    environment.pop("TAFL_PLUGINS", None)
    child = subprocess.Popen(
        [sys.executable, "-m", "tafl", "--plugins", str(folder), "catalog", "--json"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment
    )
    assert len(child.stdout.read(100)) == 100
    child.stdout.close()
    errors = child.stderr.read()
    assert child.wait(timeout=120) == 0 and errors.replace(b"\r\n", b"\n") == b"a plugin at the end\n", errors


def test_run_says_which_setting_isnt_known(no_plugins, tmp_path, capsys):
    """A key that no setting has: the run goes on as before (exit code 0), with the warning."""
    path = _one_table(tmp_path)
    project = Project.load(path)
    project.tables[0].steps[0].params["delimeter"] = ","
    project.tables[0].steps[1].params["encodng"] = "utf-8"
    project.save(path)
    assert main(["run", str(path)]) == 0
    output = capsys.readouterr().out
    assert "          ! Setting 'delimeter' is not known (did you mean 'delimiter'?): it has no effect\n" in output
    assert "          ! Setting 'encodng' is not known (did you mean 'encoding'?): it has no effect\n" in output
    assert (tmp_path / "out.csv").read_text(encoding="utf-8-sig") == "Id\n1\n" and "Done in" in output


def _build_tool():
    spec = importlib.util.spec_from_file_location("tafl_build", Path(__file__).resolve().parents[1] / "tools" / "build.py")
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    return build


def test_the_build_checks_the_catalog_of_the_download(registry):
    """tools/build.py runs tafl.exe catalog --json and checks what it wrote."""
    build = _build_tool()
    written = catalog.to_json(catalog.build(registry)).decode("ascii")
    assert build._check_catalog(written) == len(registry.actions)
    with pytest.raises(SystemExit, match="not the catalog in ASCII"):
        build._check_catalog(written.replace("\\u2192", "→"))
    data = json.loads(written)
    data["actions"].pop()
    with pytest.raises(SystemExit, match=f"{len(registry.actions) - 1} actions, the built-in plugins have {len(registry.actions)}"):
        build._check_catalog(json.dumps(data))
    with pytest.raises(SystemExit, match="didn't write JSON"):
        build._check_catalog(written[:-5])
    assert build._without({"A": "1", "PYTHONIOENCODING": "utf-8"}, "PYTHONIOENCODING") == {"A": "1"}


FAKE_PROGRAM = r'''
import json
import sys

how, source = sys.argv[1], sys.argv[2]
data = json.loads(open(source, encoding="utf-8").read())
if how == "right":
    sys.stdout.buffer.write((json.dumps(data, indent=1, ensure_ascii=True) + "\n").encode())
elif how == "question-marks":  # each character that the pipe's code page lacks became "?": all ASCII
    sys.stdout.buffer.write(json.dumps(data, ensure_ascii=False).encode("ascii", "replace"))
elif how == "text-layer":
    sys.stdout.reconfigure(encoding="cp1252", errors="replace")
    print(json.dumps(data, ensure_ascii=False))
elif how in ("list", "null", "text"):
    print({"list": "[]", "null": "null", "text": '"tafl-catalog"'}[how])
elif how == "missing-action":
    data["actions"].pop()
    print(json.dumps(data))
elif how == "other-help":
    data["actions"][0]["help"] += " More."
    print(json.dumps(data))
elif how == "noise":
    print("Warning: something")
    print(json.dumps(data))
elif how == "exit1":
    print(json.dumps(data))
    sys.exit(1)
'''


def test_the_build_check_with_programs_that_write_something_else(registry, tmp_path):
    """Programs in place of tafl.exe, run as _check runs it: only the right catalog passes. Also
    an output in ASCII with ? in place of characters (a pipe in another code page), and JSON that
    is no object, get the check's own message."""
    build = _build_tool()
    source = tmp_path / "catalog.json"
    source.write_text(json.dumps(catalog.build(registry)), encoding="utf-8")
    (tmp_path / "fake.py").write_text(FAKE_PROGRAM, encoding="utf-8")
    environment = {key: value for key, value in os.environ.items() if key != "PYTHONIOENCODING"}

    def check(how: str) -> int:
        return build._check_catalog(build._run(Path(sys.executable), tmp_path / "fake.py", how, source, env=environment))

    assert check("right") == len(registry.actions)
    for how, message in [
        ("question-marks", "not the catalog of this build: .actions["),
        ("other-help", "not the catalog of this build: .actions[0].help: "),
        ("text-layer", "not the catalog in ASCII"),
        ("list", "not the catalog in ASCII"),
        ("null", "not the catalog in ASCII"),
        ("text", "not the catalog in ASCII"),
        ("missing-action", "actions, the built-in plugins have"),
        ("noise", "didn't write JSON"),
        ("exit1", "ended with exit code 1"),
    ]:
        with pytest.raises(SystemExit, match=re.escape(message)):
            check(how)


@pytest.mark.parametrize("rows", ["0", "-1", "x"])
def test_rows_needs_at_least_one(demo, rows, capsys):
    with pytest.raises(SystemExit) as stopped:
        main(["show", str(demo), "--table", "Customers", "--rows", rows])
    assert stopped.value.code == 2
    assert "argument --rows: " in capsys.readouterr().err


def test_the_help_names_the_exit_codes(capsys):
    for command in ([], ["run"], ["show"], ["plugins"], ["catalog"]):
        with pytest.raises(SystemExit):
            main([*command, "--help"])
        output = capsys.readouterr().out
        assert "exit codes:\n  0    " in output
    with pytest.raises(SystemExit):
        main(["show", "--help"])
    output = capsys.readouterr().out
    assert "project           the project file (*.tafl)" in output and "the table to show" in output
    assert "  130  stopped with Ctrl+C" in output


def test_tables_that_are_off_are_skipped(demo, capsys):
    data = json.loads(demo.read_text(encoding="utf-8"))
    data["tables"][0]["enabled"] = False  # Customers: Orders uses it, and Revenue uses Orders
    demo.write_text(json.dumps(data), encoding="utf-8")
    assert main(["run", str(demo)]) == 0  # skipped tables are not errors
    output = capsys.readouterr().out
    assert "skipped: turned off" in output
    assert "skipped: uses “Customers”, which is turned off" in output
    assert "skipped: uses “Orders”, which is skipped" in output
    assert not (demo.parent / "output").exists()

    assert main(["show", str(demo), "--table", "Orders"]) == 0
    output = capsys.readouterr().out
    assert "Orders\n  ○ skipped: uses “Customers”, which is turned off\n        1. Import orders.csv\n" in output


def test_one_row(tmp_path, capsys):
    (tmp_path / "one.csv").write_text("Id\n1\n", encoding="utf-8")
    project = Project(name="One")
    project.add_step(project.add_table("One"), "csv.import", {"file": "one.csv"})
    path = project.save(tmp_path / "one.tafl")
    assert main(["show", str(path), "--table", "One"]) == 0
    output = capsys.readouterr().out
    assert "1. Import one.csv   1 row × 1 column   " in output and "\n1 row × 1 column\n" in output


def test_a_name_that_cant_be_used_but_nothing_uses_only_gets_a_warning(tmp_path, capsys):
    (tmp_path / "one.csv").write_text("Id\n1\n", encoding="utf-8")
    project = Project(name="Names", parameters=[Parameter("Größe", "5")])
    step = project.add_step(project.add_table("One"), "csv.import", {"file": "one.csv"})
    path = project.save(tmp_path / "names.tafl")
    assert main(["run", str(path)]) == 0
    assert "Warning: The parameter name 'Größe' can't be used: only letters A-Z" in capsys.readouterr().err

    step.params["file"] = "{Größe}.csv"
    project.save()
    assert main(["run", str(path)]) == 2
    assert "Error: The parameter name 'Größe' can't be used: only letters A-Z" in capsys.readouterr().err


def test_a_formula_that_fails_with_a_set_value_names_it(tmp_path, capsys):
    project = Project(name="Months", parameters=[Parameter("Day", "=TODAY() - 1"), Parameter("Month", "=STRFTIME({Day}, '%Y-%m')")])
    (tmp_path / "one.csv").write_text("Id\n1\n", encoding="utf-8")
    project.add_step(project.add_table("Months"), "csv.import", {"file": "one.csv"})
    path = project.save(tmp_path / "months.tafl")
    main(["run", str(path), "--preview", "--set", "Day=yesterday"])
    assert "({Day} was given as 'yesterday', a text, but the project's value is a date)" in capsys.readouterr().out


def test_parameters_and_set(tmp_path, capsys):
    (tmp_path / "orders_2026-10-01.csv").write_text("Id\n1\n2\n", encoding="utf-8")
    (tmp_path / "orders_2026-10-02.csv").write_text("Id\n1\n2\n3\n", encoding="utf-8")
    project = Project(name="Daily", parameters=[Parameter("Day", "2026-10-01"), Parameter("Next", "={Day} + 1")])
    table = project.add_table("Orders")
    project.add_step(table, "csv.import", {"file": "orders_{Day}.csv"})
    project.add_step(table, "csv.export", {"file": "out_{Next}.csv"})
    path = project.save(tmp_path / "daily.tafl")

    assert main(["run", str(path)]) == 0
    output = capsys.readouterr().out
    assert "Parameters\n  {Day} = 2026-10-01\n  {Next} = 2026-10-02\n" in output
    assert (tmp_path / "out_2026-10-02.csv").read_text(encoding="utf-8-sig").splitlines() == ["Id", "1", "2"]

    assert main(["run", str(path), "--set", "day=2026-10-02"]) == 0
    assert "{Day} = 2026-10-02" in capsys.readouterr().out
    assert (tmp_path / "out_2026-10-03.csv").read_text(encoding="utf-8-sig").splitlines() == ["Id", "1", "2", "3"]

    assert main(["show", str(path), "--table", "Orders", "--set", "Day=2026-10-02", "--set", "Next==1 +"]) == 1
    output = capsys.readouterr().out
    assert "{Next} = error: the formula ends too early" in output
    assert "The parameter {Next} has an error" in output  # the export uses it: an error even in a preview

    assert main(["run", str(path), "--set", "Month=10"]) == 2
    assert "The project has no parameter 'Month' (its parameters: Day, Next)" in capsys.readouterr().err
    assert main(["run", str(path), "--set", "Day"]) == 2
    assert "--set needs NAME=VALUE, not 'Day'" in capsys.readouterr().err
    assert main(["run", str(path), "--set", "Day=2026-09-30"]) == 1  # no such file


def test_the_listed_values_are_those_the_run_used(tmp_path, capsys):
    (tmp_path / "orders.csv").write_text("Id\n1\n", encoding="utf-8")
    project = Project(name="Random", parameters=[Parameter("Version", "1.0"), Parameter("R", "=CAST(RANDOM() * 1e9 AS BIGINT)")])
    table = project.add_table("Orders")
    project.add_step(table, "csv.import", {"file": "orders.csv"})
    project.add_step(table, "csv.export", {"file": "out_v{Version}_{R}.csv"})
    path = project.save(tmp_path / "random.tafl")

    assert main(["run", str(path)]) == 0
    output = capsys.readouterr().out
    listed = re.search(r"Parameters\n  \{Version\} = 1\.0\n  \{R\} = (\d+)\n", output)
    assert listed and output.index("Parameters") < output.index("Orders")
    assert [p.name for p in tmp_path.glob("out_*.csv")] == [f"out_v1.0_{listed[1]}.csv"]

    assert main(["show", str(path), "--table", "Orders"]) == 0
    output = capsys.readouterr().out
    assert output.index("Parameters") < output.index("Orders") < output.index(" row × ")


@pytest.mark.parametrize("command", ["run", "show"])
@pytest.mark.parametrize("kind", ["step", "table"])
def test_a_step_or_table_stored_neither_on_nor_off_stops_with_the_value(no_plugins, tmp_path, capsys, command, kind):
    """E.g. "enabled": "maybe" in a project file written by a program: no guess, exit code 1. The
    message comes once: a table's on its line, a step's below the step (before, a table's came on
    step 1 too)."""
    path = _one_table(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    (data["tables"][0] if kind == "table" else data["tables"][0]["steps"][0]).update(enabled="maybe")
    path.write_text(json.dumps(data), encoding="utf-8")
    arguments = [command, str(path)] + (["--table", "Orders"] if command == "show" else [])
    assert main(arguments) == 1
    label = "Table is on" if kind == "table" else "Step is on"
    output = capsys.readouterr().out
    assert output.count(f'{label}: "maybe" is not true or false') == 1
    lines = output.splitlines()
    below = lines[lines.index("Orders") + 1:]  # the lines below the table's name
    if kind == "table":
        assert '"maybe"' in below[0] and "1. " in below[1] and '"maybe"' not in below[2]
    else:
        assert "1. " in below[0] and '"maybe"' in below[1]
    assert not (tmp_path / "out.csv").exists()


def test_a_run_follows_the_choice_to_cut_values_outside_tafls_ranges(tmp_path, capsys):
    """The setting of an import that cuts dates beyond the years 1 to 9999 holds for tafl run too:
    the run goes on, and says how many values were cut; without it, the run stops at them."""
    days = pl.Series("Due", [0, 2_932_897], dtype=pl.Int32).cast(pl.Date)  # 1970-01-01, 10000-01-01
    pl.DataFrame([days]).write_parquet(tmp_path / "far.parquet")
    project = Project(name="Far")
    table = project.add_table("Due dates")
    project.add_step(table, "parquet.import", {"file": "far.parquet"}, version=3)
    path = project.save(tmp_path / "far.tafl")
    assert main(["run", str(path)]) == 1
    assert "Column “Due”: 1 value is outside the dates that Tafl takes in, the years 1 to 9999" in capsys.readouterr().out
    project.tables[0].steps[0].params["outside"] = "cut"
    project.save(path)
    assert main(["run", str(path)]) == 0
    assert "1 value of [Due] was cut to 9999-12-31" in capsys.readouterr().out


CONSOLE_STEPS = '''
from tafl.api import ActionError, action


@action("demo.fails", "Fails")
def fails(df, p, ctx):
    raise ActionError("The server did not answer\\nIt was asked twice")


@action("demo.warns_then_fails", "Warns, then fails")
def warns_then_fails(df, p, ctx):
    ctx.log("Read 1 row")
    ctx.warn("Row 2 was empty\\nso was row 3")
    raise ActionError("Column 'x' is missing")
'''


def _read_as_a_program(lines: list[str], symbol: str) -> list[tuple[str | None, str, str | None]]:
    """What a program that runs tafl takes from its console: for each line whose first word is the
    symbol of an error, the table (the last line before it at column 0), the rest of the line
    without the seconds, and the error (the next line, when it is indented by at least 6 spaces;
    else None)."""
    found, table = [], None
    for k, line in enumerate(lines):
        if line[:1] not in ("", " "):
            table = line
            continue
        words = line.split(maxsplit=1)
        if words[:1] == [symbol]:
            following = lines[k + 1] if k + 1 < len(lines) else ""
            error = following.strip() if following.startswith(" " * 6) and following.strip() else None
            found.append((table, re.sub(r"   \d+\.\d\ds$", "", words[1]), error))
    return found


@pytest.mark.parametrize(("encoding", "symbol"), [("utf-8", "✗"), ("cp1252", "ERR")])
def test_the_console_lines_that_programs_read(tmp_path, encoding, symbol):
    """Programs that run projects with tafl run read its console (stdout and stderr in one stream,
    without a console window) to show why a run failed: the table's name at column 0; the failed
    step's line, indented, whose first word is ✗ (ERR where the console can't show Unicode, as in a
    pipe in the Windows code page); the error on the next line, indented by at least 6 spaces (each
    of its lines by 10; the step's notes and warnings come after it, each of their lines indented).
    Before the first table, the line "Parameters" with a line for each parameter, indented. A line
    break in a table's name, in a step's line (a column's name from a CSV header, a formula over two
    lines) or in a parameter's value shows as ⏎ (\\n without Unicode), so no other line starts at
    column 0 than a table's name, "Parameters", a warning before them and the last line. Its layout
    changes only together with this test."""
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    (plugins / "steps.py").write_text(CONSOLE_STEPS, encoding="utf-8")
    (plugins / "quits.py").write_text("import sys\nsys.exit('plugin says bye')\n", encoding="utf-8")  # a warning first
    (tmp_path / "orders.csv").write_text("Id\n1\n", encoding="utf-8")
    project = Project(name="Console", parameters=[Parameter("Note", "first line\nsecond line")])
    for name, actions in (("Works", []), ("Fails at step 2", ["demo.fails", "csv.export"]), ("Warns, then fails", ["demo.warns_then_fails"])):
        table = project.add_table(name)
        project.add_step(table, "csv.import", {"file": "orders.csv"})
        for action_id in actions:
            project.add_step(table, action_id, {"file": "out.csv"} if action_id == "csv.export" else {})
    (tmp_path / "names.csv").write_text('"Customer\nName";Id\nA;1\n', encoding="utf-8", newline="\n")
    names = project.add_table("Customer\u2028names")  # a line separator, one of the line breaks of str.splitlines
    project.add_step(names, "csv.import", {"file": "names.csv"})
    project.add_step(names, "columns.select", {"mode": "keep", "columns": ["Customer\nName"]})
    project.add_step(names, "demo.fails")
    formula = project.add_table("Formula")
    project.add_step(formula, "csv.import", {"file": "orders.csv"})
    project.add_step(formula, "rows.filter_formula", {"condition": "[Id] > 0\nAND [Nope] <> 1"})
    project.add_table("Empty")
    project.add_step(project.add_table("Maybe"), "csv.import", {"file": "orders.csv"})
    off = project.add_table("Off")
    project.add_step(off, "csv.import", {"file": "orders.csv"})
    off.enabled = False
    path = project.save(tmp_path / "console.tafl")
    data = json.loads(path.read_text(encoding="utf-8"))
    next(table for table in data["tables"] if table["name"] == "Maybe")["enabled"] = "maybe"  # neither on nor off
    path.write_text(json.dumps(data), encoding="utf-8")
    environment = {**os.environ, "APPDATA": str(tmp_path / "appdata"), "PYTHONIOENCODING": encoding}
    for name in ("TAFL_PLUGINS", "PYTHONUTF8"):
        environment.pop(name, None)
    done = subprocess.run(
        [sys.executable, "-m", "tafl", "--plugins", str(plugins), "run", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=environment,
        timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    lines = done.stdout.decode(encoding).splitlines()
    assert done.returncode == 1, lines
    shown = "⏎" if symbol == "✗" else "\\n"  # a line break
    assert [line for line in lines if line[:1] not in ("", " ")][:-1] == [
        "Warning: Plugin 'quits' failed to load: SystemExit: plugin says bye",
        "Parameters",
        "Works",
        "Fails at step 2",
        "Warns, then fails",
        f"Customer{shown}names",
        "Formula",
        "Empty",
        "Maybe",
        "Off",
    ]
    assert re.fullmatch(r"Failed in \d+\.\d\ds", lines[-1])
    assert lines[lines.index("Parameters") + 1] == f"  {{Note}} = first line{shown}second line"
    assert _read_as_a_program(lines, symbol) == [
        ("Fails at step 2", "2. Fails", "The server did not answer"),
        ("Warns, then fails", "2. Warns, then fails", "Column 'x' is missing"),
        (f"Customer{shown}names", "3. Fails", "The server did not answer"),
        ("Formula", f"2. Keep rows where [Id] > 0{shown}AND [Nope] <> 1", "Formula error: column [Nope] not found"),
        # A table's own error is on the line of the symbol, and no error line follows (the next line
        # is the next table's name, or "Failed in"): the table and the rest of that line are a right
        # summary without an error line
        ("Empty", "The table has no steps yet", None),
        # So here: a table whose "on" value is neither true nor false has its own error on the line of
        # the symbol, and its first step's line follows, with the symbol, without the same error again
        ("Maybe", 'Table is on: "maybe" is not true or false', None),
        ("Maybe", "1. Import orders.csv", None),
    ]
    failed = lines.index("Fails at step 2") + 3  # the table's name, step 1 and its note, step 2
    assert lines[failed + 1 : failed + 3] == ["          The server did not answer", "          It was asked twice"]
    warned = lines.index("Warns, then fails") + 3
    assert lines[warned + 1 : warned + 5] == [
        "          Column 'x' is missing",
        "          i Read 1 row",
        "          ! Row 2 was empty",
        "            so was row 3",
    ]
    kept = lines.index(f"Customer{shown}names") + 3  # the table's name, step 1 and its note, step 2
    assert re.fullmatch(rf"  \S+ +2\. Keep Customer{re.escape(shown)}Name   1 row .+", lines[kept]), lines[kept]
    assert lines[lines.index("Off") + 1] == ("  ○ skipped: turned off" if symbol == "✗" else "  OFF  skipped: turned off")


@pytest.mark.parametrize(("encoding", "shown"), [("utf-8", "⏎"), ("cp1252", "\\n")])
def test_a_parameter_name_with_a_line_break_stays_on_its_lines(tmp_path, encoding, shown):
    """A project file edited by hand (the app's dialog makes no such name): the warning that Tafl
    ignores the parameter, its line in the list of parameters and an error that lists it show the
    break as the other lines do (see test_the_console_lines_that_programs_read; warnings and errors
    go to stderr, which writes ⏎ as an escape where the console can't show it, as other symbols).
    Before, the rest of the name started a line of its own."""
    (tmp_path / "orders.csv").write_text("Id\n1\n", encoding="utf-8")
    project = Project(name="Lines")
    table = project.add_table("Orders")
    project.add_step(table, "csv.import", {"file": "orders.csv"})
    path = project.save(tmp_path / "lines.tafl")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["parameters"] = [{"name": "No\nte", "value": "x"}]
    path.write_text(json.dumps(data), encoding="utf-8")
    environment = {**os.environ, "APPDATA": str(tmp_path / "appdata"), "PYTHONIOENCODING": encoding}
    for name in ("TAFL_PLUGINS", "PYTHONUTF8"):
        environment.pop(name, None)

    def run(*options: str) -> list[str]:
        done = subprocess.run(
            [sys.executable, "-m", "tafl", "run", str(path), *options],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=environment,
            timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return done.stdout.decode(encoding).splitlines()

    lines, escaped = run(), "⏎" if encoding == "utf-8" else "\\u23ce"
    assert [line.split(" ", 1)[0] for line in lines if line[:1] not in ("", " ")][:-1] == ["Warning:", "Parameters", "Orders"], lines
    assert f"No{escaped}te" in lines[0] and lines[lines.index("Parameters") + 1] == f"  {{No{shown}te}} = x", lines
    assert run("--set", "Other=1") == [f"Error: The project has no parameter 'Other' (its parameters: No{escaped}te)"]


@pytest.mark.parametrize(("encoding", "escaped"), [("utf-8", "⏎"), ("cp1252", "\\u23ce")])
@pytest.mark.parametrize("item", ["a\nb", "\n=1", "a\r\nb"], ids=["line feed", "line feed before =", "line break of Windows"])
def test_a_set_item_without_a_name_and_value_stays_on_its_line(tmp_path, encoding, escaped, item):
    """An item without "=" (or without a name before it) that a program or a script passes with a
    line break: the error shows the break as the other errors about parameters do (see
    test_a_parameter_name_with_a_line_break_stays_on_its_lines). Before (0.7.1), the rest of the
    item started a line of its own."""
    (tmp_path / "orders.csv").write_text("Id\n1\n", encoding="utf-8")
    project = Project(name="Lines")
    table = project.add_table("Orders")
    project.add_step(table, "csv.import", {"file": "orders.csv"})
    path = project.save(tmp_path / "lines.tafl")
    environment = {**os.environ, "APPDATA": str(tmp_path / "appdata"), "PYTHONIOENCODING": encoding}
    for name in ("TAFL_PLUGINS", "PYTHONUTF8"):
        environment.pop(name, None)
    done = subprocess.run(
        [sys.executable, "-m", "tafl", "run", str(path), "--set", item],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=environment,
        timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    shown = item.replace("\r\n", escaped).replace("\n", escaped)
    assert done.returncode == 2
    assert done.stdout.decode(encoding).splitlines() == [f"Error: --set needs NAME=VALUE, not '{shown}'"]


@pytest.mark.parametrize(("encoding", "shown"), [("utf-8", "⏎"), ("cp1252", "\\n")])
def test_the_reason_a_table_was_skipped_stays_on_its_line(tmp_path, encoding, shown):
    """The name of a table that is turned off, in the reason why a table that uses it was skipped:
    a line break in it shows as in the table's own name (see
    test_the_console_lines_that_programs_read)."""
    (tmp_path / "orders.csv").write_text("Id\n1\n", encoding="utf-8")
    project = Project(name="Lines")
    source = project.add_table("Sou\nrce")
    project.add_step(source, "csv.import", {"file": "orders.csv"})
    source.enabled = False
    uses = project.add_table("Uses it")  # skipped: it uses “Sou⏎rce”, which is turned off
    project.add_step(uses, "table.derive", {"table": source.id})
    path = project.save(tmp_path / "lines.tafl")
    environment = {**os.environ, "APPDATA": str(tmp_path / "appdata"), "PYTHONIOENCODING": encoding}
    for name in ("TAFL_PLUGINS", "PYTHONUTF8"):
        environment.pop(name, None)
    done = subprocess.run(
        [sys.executable, "-m", "tafl", "run", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=environment,
        timeout=120,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    lines = done.stdout.decode(encoding).splitlines()
    assert [line for line in lines if line[:1] not in ("", " ")][:-1] == [f"Sou{shown}rce", "Uses it"], lines
    skipped = lines[lines.index("Uses it") + 1]
    assert f"Sou{shown}rce" in skipped and "turned off" in skipped, lines
