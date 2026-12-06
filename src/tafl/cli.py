"""Command line: run projects, look at tables, list plugins, describe what Tafl can run.

    tafl run PROJECT [--table NAME ...] [--preview] [--set NAME=VALUE ...]
    tafl show PROJECT --table NAME [--step N] [--rows 20] [--set NAME=VALUE ...]
    tafl plugins
    tafl catalog [--json]

Exit codes: 0 done, 1 a table has an error (plugins, catalog: a plugin failed to load), 2 the
project or the command line can't be used, 3 a run ended without an error message (see crash.py),
130 stopped with Ctrl+C.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import errno
import io
import os
import re
import signal
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import TextIO

import polars as pl

from tafl import APP_NAME, COMMAND, __version__
from tafl.api import Cancelled, Mode
from tafl.api.parameters import Failed, as_text
from tafl.core import (
    EXTENSION,
    Engine,
    Project,
    ProjectError,
    Registry,
    Status,
    StepResult,
    Table,
    TableResult,
    catalog,
    parameters,
)
from tafl.core.cancel import CancelEvent, stopping_queries
from tafl.crash import CRASHED

STOPPED = 130  # Ctrl+C
_SUMMARY = 300  # characters of a step's summary that are printed at most, as in the window
# What ends a line for str.splitlines, as programs that read the console split it (see _print_table),
# and as core/project.py shows it in messages: a table's name, its own error and a step's line show ⏎
_LINE_BREAK = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")


def _codes(*codes: tuple[int, str]) -> str:
    """The exit codes, for the end of a help text."""
    return "exit codes:\n" + "\n".join(f"  {code:<5}{meaning}" for code, meaning in codes)


_USAGE = ((2, "the project or the command line can't be used"), (STOPPED, "stopped with Ctrl+C"))
_STOPPED_EARLY = (CRASHED, "the run stopped before its end, usually because the computer ran out of memory")
_RUN_CODES = _codes(
    (0, "done (tables that are turned off are skipped)"),
    (1, "a table has an error"),
    _USAGE[0],
    _STOPPED_EARLY,
    _USAGE[1],
)
_SHOW_CODES = _codes((0, "done (also for a table that is turned off)"), (1, "the table has an error"), *_USAGE)
_PLUGIN_CODES = _codes((0, "all plugins loaded"), (1, "a plugin failed to load"))
_CATALOG_CODES = _codes(
    (0, "done"),
    (1, "a plugin failed to load, or an action of a plugin can't be described (the catalog is printed all the same)"),
    (2, "the command line can't be used"),
)
_CODES = (
    _codes(
        (0, "done"),
        (1, "a table has an error (plugins, catalog: a plugin failed to load)"),
        _USAGE[0],
        _STOPPED_EARLY,
        _USAGE[1],
    )
    + f"\n\n'{COMMAND} COMMAND --help' tells more about a command."
)


def main(argv: list[str] | None = None, *, ctrl_c: threading.Event | None = None) -> int:
    """Runs the command line ``argv`` (default: the program's own). ``ctrl_c`` is set by a Ctrl+C
    that came before, while the program started (see packaging/tafl_cli.py): then it stops at
    once. As the program (no ``argv``), Ctrl+C is ignored once the work is over, up to the end:
    a Ctrl+C while Python ends can make the program hang."""
    args = _parser().parse_args(argv)
    console = Console()
    stop = CancelEvent()  # setting it also stops a formula that runs, e.g. of a parameter
    code: int | None = None
    try:
        with stopping_queries(stop), _ctrl_c(stop, ctrl_c, program=argv is None):
            code = _main(args, console, stop, program=argv is None)
    except (KeyboardInterrupt, Cancelled):
        if code is None:  # a Ctrl+C after the work is over doesn't change its result
            console.error("Stopped")
            code = STOPPED
    return code


def _parser() -> argparse.ArgumentParser:
    lines = argparse.RawDescriptionHelpFormatter
    parser = argparse.ArgumentParser(
        prog=COMMAND, description=f"{APP_NAME}: run and inspect projects.", epilog=_CODES, formatter_class=lines
    )
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument("--plugins", action="append", default=[], metavar="FOLDER", help="load plugins from FOLDER too")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    project = f"the project file (*{EXTENSION})"
    values = "a value for the project's parameter NAME (a fixed value, or =formula)"

    run = commands.add_parser(
        "run", help="calculate all tables and execute exports and commands", epilog=_RUN_CODES, formatter_class=lines
    )
    run.add_argument("project", help=project)
    run.add_argument("--table", action="append", metavar="NAME", help="only this table (and the tables it uses)")
    run.add_argument("--preview", action="store_true", help="calculate only; skip exports and commands")
    run.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", dest="values", help=values)

    show = commands.add_parser(
        "show", help="show the steps of a table and its data", epilog=_SHOW_CODES, formatter_class=lines
    )
    show.add_argument("project", help=project)
    show.add_argument("--table", required=True, metavar="NAME", help="the table to show")
    show.add_argument("--step", type=int, metavar="N", help="show the data after step N (default: the last step)")
    show.add_argument("--rows", type=_at_least_one, default=20, metavar="N", help="rows to show (default 20)")
    show.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", dest="values", help=values)

    commands.add_parser(
        "plugins", help="list plugins, their actions and load errors", epilog=_PLUGIN_CODES, formatter_class=lines
    )

    described = commands.add_parser(
        "catalog",
        help="describe every action, setting, connection type and formula function",
        description="Describes every action with its settings, the connection types and the formula functions, "
        "with the plugins that are loaded: as a readable list, or with --json for programs that write or check "
        "project files.",
        epilog=_CATALOG_CODES,
        formatter_class=lines,
    )
    described.add_argument(
        "--json",
        action="store_true",
        help="the catalog as JSON on stdout, in ASCII only; messages go to stderr, also what plugins print",
    )
    return parser


def _at_least_one(text: str) -> int:
    try:
        number = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{text}' is not a whole number") from None
    if number < 1:
        raise argparse.ArgumentTypeError(f"needs at least 1, not {number}")
    return number


@contextlib.contextmanager
def _ctrl_c(stop: threading.Event, before: threading.Event | None = None, *, program: bool = False) -> Iterator[None]:
    """Ctrl+C sets ``stop`` before it interrupts: the engine then stops the calculation, instead
    of taking the interruption for an error of the step it came in. The interruption comes when
    the program runs Python code again, which a query in DuckDB may not let it do until the query
    is over: so ``stop`` is also set at once by another thread, which stops the query. ``before``
    set: Ctrl+C came before the block. Afterwards Ctrl+C has its previous handling again, or with
    ``program`` it is ignored."""
    if threading.current_thread() is not threading.main_thread():  # signals reach only the main thread
        yield
        return
    over = False
    watching = False

    def interrupt(signum: int, frame: object) -> None:
        if over:  # a Ctrl+C that came while the block ended: the end goes on
            return
        # The handler may have interrupted the stop event's own code while it held its lock:
        # then only the flag is set here, and the watching thread does the rest of set()
        if watching and isinstance(stop, CancelEvent):
            stop.set_from_signal()
        else:
            stop.set()
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGINT, interrupt)
    end_watching = _watch_for_ctrl_c(stop)
    watching = end_watching is not _NOT_WATCHING
    try:
        if before is not None and before.is_set():
            interrupt(signal.SIGINT, None)
        yield
    finally:
        over = True  # first: a Ctrl+C from here on doesn't interrupt the end
        if program:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        else:
            signal.signal(signal.SIGINT, previous if previous is not None else signal.default_int_handler)
        end_watching()


def _not_watching() -> None:
    pass


_NOT_WATCHING = _not_watching  # what _watch_for_ctrl_c gives when it can't watch


def _watch_for_ctrl_c(stop: threading.Event) -> Callable[[], None]:
    """Sets ``stop`` from another thread when Ctrl+C comes: Python writes the number of each
    signal into a socket (``signal.set_wakeup_fd``). Returns the function that ends it."""
    try:
        reader, writer = socket.socketpair()
    except OSError:  # no sockets: Ctrl+C still stops the run, a query only when it is over
        return _NOT_WATCHING
    writer.setblocking(False)
    try:
        previous = signal.set_wakeup_fd(writer.fileno(), warn_on_full_buffer=False)
    except (OSError, ValueError):
        reader.close()
        writer.close()
        return _NOT_WATCHING

    def watch() -> None:
        with contextlib.suppress(OSError):
            while data := reader.recv(64):  # empty when the writer is closed
                if signal.SIGINT in data:
                    stop.set()

    thread = threading.Thread(target=watch, name="ctrl-c", daemon=True)
    thread.start()

    def end() -> None:
        signal.set_wakeup_fd(previous)
        writer.close()
        thread.join(1)
        reader.close()

    return end


def _main(args: argparse.Namespace, console: Console, stop: threading.Event, *, program: bool = False) -> int:
    """``program``: the command line is the program's own (main() without argv), which ends after it."""
    if args.command == "catalog":
        return _catalog(args, console, stop, program=program)
    registry = _registry(args, console, stop)
    if args.command == "plugins":
        return _plugins(registry, console)
    try:
        engine = Engine(_load(args.project), registry)
        engine.cancel = stop  # with it set, a KeyboardInterrupt is Ctrl+C, not a plugin's error
        for name, error in registry.errors:
            console.warn(f"Plugin '{name}' failed to load: {error.splitlines()[-1]}")
        if (code := _parameters(engine, args.values, console)) is not None:
            return code
        if args.command == "run":
            return _run(engine, args, console, stop)
        return _show(engine, args, console, stop)
    except ProjectError as e:
        console.error(str(e))
        return 2
    except OSError as e:
        console.error(f"{e.strerror or e}: {e.filename}" if e.filename else str(e))
        return 2


def _registry(args: argparse.Namespace, console: Console, stop: threading.Event) -> Registry:
    """The built-in plugins and those of the plugin folders; a folder that isn't there gets a warning."""
    registry = Registry.default(args.plugins)
    if stop.is_set():  # Ctrl+C while a plugin was loading: that plugin has it as its error
        raise Cancelled()
    for warning in registry.warnings:
        console.warn(warning)
    return registry


def _load(name: str) -> Project:
    path = Path(name).resolve()
    if path.is_dir():
        raise ProjectError(f"{path} is a folder, not a project file")
    if not path.exists():
        raise ProjectError(f"There is no project file {path}")
    try:
        return Project.load(path)
    except OSError as e:  # e.g. no permission
        raise ProjectError(f"The project file {path} can't be read: {e.strerror or e}") from e


def _parameters(engine: Engine, given: list[str], console: Console) -> int | None:
    """Takes the --set values. 2 if a value is given for no parameter, or a name can't be used
    (a name that nothing uses only gets a warning)."""
    overrides = {}
    for item in given:
        name, sign, value = item.partition("=")
        if not sign or not name.strip():
            console.error(_one_line(f"--set needs NAME=VALUE, not '{item}'"))  # an item with a line break too
            return 2
        overrides[name.strip()] = value
    found = parameters.problems(engine.project, overrides, ignore_unused=True)
    for problem in found:
        console.error(_one_line(problem))  # a parameter's name with a line break stays on its line too
    if found:
        return 2
    for warning in parameters.ignored(engine.project):
        console.warn(_one_line(warning))
    engine.parameter_overrides = overrides
    return None


def _list_parameters(engine: Engine, console: Console) -> None:
    """The parameters with the values the calculation used (a run works them out anew). A line break
    in a value shows as in the lines of the tables (see ``_print_table``)."""
    if engine.project.parameters:
        console.print("Parameters")
        for name, value in engine.parameter_values().items():
            shown = f"error: {value.message}" if isinstance(value, Failed) else as_text(value)
            console.print(f"  {{{_one_line(name)}}} = {_one_line(shown)}")  # a name or value with a line break stays on its line


def _run(engine: Engine, args: argparse.Namespace, console: Console, stop: threading.Event) -> int:
    """Prints each table as soon as it is calculated. After Ctrl+C, what ran before the stop is
    printed too: the tables that were done, and the steps of the table that was stopped."""
    started = time.perf_counter()
    failed = listed = False

    def done(table_id: str, result: TableResult) -> None:
        nonlocal failed, listed
        if not listed:  # the values the run uses (a run works them out anew)
            _list_parameters(engine, console)
            listed = True
        failed |= _print_table(engine, engine.project.table(table_id), result, console)

    try:
        mode = Mode.PREVIEW if args.preview else Mode.RUN
        engine.run(args.table, mode=mode, cancel=stop, done=done, keep_results=False)  # printed: nothing here needs them
    except (KeyboardInterrupt, Cancelled):
        console.print(f"Stopped after {time.perf_counter() - started:.2f}s")
        raise
    if not listed:  # a project without tables
        _list_parameters(engine, console)
    console.print(f"{'Failed' if failed else 'Done'} in {time.perf_counter() - started:.2f}s")
    return 1 if failed else 0


def _print_table(engine: Engine, table: Table, result: TableResult, console: Console) -> bool:
    """Prints a table's steps with their results; True if it has an error. Programs that run
    projects read these lines (the table's name at column 0, a failed step's line with the symbol
    first, its error on the next lines, indented by 10 spaces, see ``Console.step``): change their
    layout only together with test_the_console_lines_that_programs_read in tests/test_cli.py. So a
    line break in a table's name, its own error or a step's line shows as ⏎ (see ``_one_line``)."""
    console.print(_one_line(table.name))
    if result.skipped:
        console.print(f"  {console.symbol(Status.DISABLED)} skipped: {_one_line(result.skipped)}")
        return False
    failed = result.error is not None
    if result.error:
        console.print(f"  {console.symbol(Status.ERROR)} {_one_line(result.error)}")
    for number, (step, step_result) in enumerate(zip(table.steps, result.steps), start=1):
        console.step(number, engine.describe(step), step_result, shown=result.error)
        failed |= step_result.status == Status.ERROR
    if result.stopped:
        for number, step in enumerate(table.steps[len(result.steps) :], start=len(result.steps) + 1):
            running = number == len(result.steps) + 1
            console.step(number, engine.describe(step), None, stopped=running)
            if running:  # e.g. how many files it had moved
                console.notes(result.stopped_messages)
    return failed


def _one_line(text: str) -> str:
    """``text`` on one line of the console: ⏎ for each line break (``_LINE_BREAK``), \\n where the
    console can't show Unicode."""
    return _LINE_BREAK.sub("⏎", text)


def _show(engine: Engine, args: argparse.Namespace, console: Console, stop: threading.Event) -> int:
    table = engine.project.table(args.table)
    if args.step is not None and not 1 <= args.step <= len(table.steps):
        console.error(f"Table '{table.name}' has steps 1 to {len(table.steps)}")
        return 2
    result = engine.evaluate(table.id, until=None if args.step is None else args.step - 1, cancel=stop)
    _list_parameters(engine, console)
    console.print(_one_line(table.name))
    if result.skipped:
        console.print(f"  {console.symbol(Status.DISABLED)} skipped: {_one_line(result.skipped)}")
    if result.error:
        console.print(f"  {console.symbol(Status.ERROR)} {_one_line(result.error)}")
    for number, step in enumerate(table.steps, start=1):
        step_result = result.steps[number - 1] if number <= len(result.steps) else None
        console.step(number, engine.describe(step), step_result, selected=number == len(result.steps), shown=result.error)
    if result.skipped:
        return 0
    shown = result.steps[-1] if result.steps else None
    if shown is None or shown.df is None:
        return 1
    console.print(f"\n{_size(*shown.df.shape)}")
    console.table(shown.df, args.rows)
    return 0 if result.ok else 1


def _plugins(registry: Registry, console: Console) -> int:
    for info in registry.plugins:
        origin = "built-in" if info.builtin else info.path
        console.print(f"{info.name}  ({origin})")
        for action_id in info.actions:
            action = registry.actions[action_id]
            console.print(f"    {action.id:<24} {action.name}  [{action.category}]")
        for connector_id in info.connectors:
            console.print(f"    {connector_id:<24} {registry.connectors[connector_id].name}  [connection type]")
        for error in info.errors:
            console.print("    ERROR: " + error.replace("\n", "\n           "))
    return 1 if registry.errors else 0


def _catalog(args: argparse.Namespace, console: Console, stop: threading.Event, *, program: bool = False) -> int:
    """The catalog on stdout: readable, or as JSON for programs. A plugin that failed to load, and
    an action or connection type that can't be described, are named on stderr; in the JSON the
    plugin's entry has the error. With --json, stdout gets the JSON and nothing else: what
    plugins write to stdout goes to stderr, while they load, while the JSON is written and, for
    the ``program`` itself, until it ends (a plugin's thread may still print)."""
    if not args.json:
        registry, data, failures = _described(args, console, stop)
        try:
            for line in catalog.lines(data):
                console.print(line)
        except OSError as e:  # the reader closed the pipe, e.g. it needed only the start: no traceback
            if not _pipe_closed(e):
                raise
            _discard_stdout()
        return 1 if registry.errors or failures else 0
    closed = False
    with _stdout_to_stderr(keep=program) as write_stdout:
        registry, data, failures = _described(args, console, stop)
        try:
            write_stdout(catalog.to_json(data))
        except OSError as e:  # as above
            if not _pipe_closed(e):
                raise
            closed = True
    if closed and not program:  # in-process: stdout is the closed pipe again
        _discard_stdout()
    return 1 if registry.errors or failures else 0


def _described(args: argparse.Namespace, console: Console, stop: threading.Event) -> tuple[Registry, dict, list[tuple[str, str]]]:
    """The registry and its catalog; what failed is named on stderr."""
    registry = _registry(args, console, stop)
    for name, error in registry.errors:
        console.warn(f"Plugin '{name}' failed to load: {error.splitlines()[-1]}")
    data, failures = catalog.describe(registry)
    for name, text in failures:
        console.warn(f"Plugin '{name}': {text}")
    return registry, data, failures


def _pipe_closed(error: OSError) -> bool:
    """Whether writing to stdout failed because its reader closed the pipe: EPIPE, or on Windows
    EINVAL, which the text layer gets there."""
    return isinstance(error, BrokenPipeError) or error.errno == errno.EINVAL


def _discard_stdout() -> None:
    """What Python still holds for stdout goes nowhere: its flush at the end would fail again (the
    advice of the Python docs for a BrokenPipeError)."""
    with contextlib.suppress(OSError, ValueError):
        nowhere = os.open(os.devnull, os.O_WRONLY)
        os.dup2(nowhere, sys.stdout.fileno())
        os.close(nowhere)


@contextlib.contextmanager
def _stdout_to_stderr(*, keep: bool = False) -> Iterator[Callable[[bytes], None]]:
    """While the block runs, what is written to stdout goes to stderr: print() and sys.stdout,
    sys.__stdout__, and file descriptor 1, also from C code (on Windows the standard output
    handle follows descriptor 1). sys.stdout and sys.__stdout__ get a stream of their own: what a
    plugin does to "its stdout" (detach, reconfigure, close) must not happen to sys.stderr, which
    Tafl's messages need. The block gets a function that writes bytes to the real stdout.

    Afterwards stdout is as before. With ``keep`` (the program, which ends after the block) all
    this stays until the process ends, also after an error, as a plugin's thread may still print;
    and the copy of the real stdout is closed, so no descriptor of this process is stdout any
    more. (A launcher that started the program, such as the python.exe of a virtual environment,
    can keep stdout open until the program ends.) Without the descriptors (a program started
    without them), only sys.stdout and sys.__stdout__ go to stderr."""
    stdout, dunder = sys.stdout, sys.__stdout__
    streams = [stream for stream in (stdout, dunder) if stream is not None]
    _flush(streams)
    try:
        saved: int | None = os.dup(1)
    except OSError:
        saved = None
    if saved is not None:
        try:
            os.dup2(2, 1)
        except OSError:
            os.close(saved)
            saved = None
    # The JSON goes to the saved descriptor, unless sys.stdout isn't descriptor 1 (e.g. captured)
    real = saved if saved is not None and _descriptor(stdout) == 1 else None
    # On descriptor 1, which is stderr now: a plugin that closes "its" descriptor doesn't close 2
    own = _own_stream(1 if saved is not None else _descriptor(sys.stderr))
    target = own if own is not None else _ToStderr()
    sys.stdout = sys.__stdout__ = target  # also a console's own stream can't write where stderr goes

    def write(data: bytes) -> None:
        if real is not None:
            view = memoryview(data)
            while view:
                view = view[os.write(real, view) :]
        elif stdout is not None:  # a program started without stdout: the data goes nowhere
            _write_bytes(data, stdout)

    try:
        yield write
    finally:
        _flush([*streams, sys.stdout, target, sys.stderr])  # what is still held in them goes to stderr too
        _flush_c_streams()
        if keep:
            # To the end, a stream without a buffer: a plugin may have detached or closed the one it
            # had, and a thread of a plugin that writes when the program ends must hold no lock
            # that Python needs then (it stops the program with a fatal error)
            descriptor = 1 if saved is not None else _descriptor(sys.stderr)
            encoding = getattr(target, "encoding", None) or getattr(sys.stderr, "encoding", None) or "utf-8"
            sys.stdout = sys.__stdout__ = _Unbuffered(descriptor, encoding) if descriptor is not None else _ToStderr()
            if saved is not None:
                os.close(saved)
        else:
            sys.stdout, sys.__stdout__ = stdout, dunder
            with contextlib.suppress(OSError, ValueError):
                target.close()  # not the descriptor (closefd=False)
            if saved is not None:
                os.dup2(saved, 1)
                os.close(saved)


def _descriptor(stream: object) -> int | None:
    try:
        return stream.fileno()  # type: ignore[attr-defined]
    except (AttributeError, OSError, ValueError):
        return None


def _own_stream(descriptor: int | None) -> TextIO | None:
    """A text stream of its own on ``descriptor`` that doesn't close it, in the encoding of
    stderr; what it can't encode is written as a backslash escape. None without a descriptor."""
    if descriptor is None:
        return None
    encoding = getattr(sys.stderr, "encoding", None) or "utf-8"
    try:
        return open(descriptor, "w", encoding=encoding, errors="backslashreplace", closefd=False, buffering=1)
    except (OSError, ValueError, LookupError):
        return None


class _Unbuffered(io.TextIOBase):
    """Text straight to a descriptor, line ends as the system writes them, without a buffer and
    so without a lock."""

    def __init__(self, descriptor: int, encoding: str) -> None:
        super().__init__()
        self._descriptor, self._encoding = descriptor, encoding

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return self._encoding

    def writable(self) -> bool:
        return True

    def fileno(self) -> int:
        return self._descriptor

    def write(self, text: str) -> int:
        view = memoryview(text.replace("\n", os.linesep).encode(self._encoding, "backslashreplace"))
        while view:
            view = view[os.write(self._descriptor, view) :]
        return len(text)


class _ToStderr(io.TextIOBase):
    """Where stdout goes without descriptors: to sys.stderr, but closing it closes nothing else."""

    def writable(self) -> bool:
        return True

    def write(self, text: str) -> int:
        if sys.stderr is not None:
            sys.stderr.write(text)
        return len(text)

    def flush(self) -> None:
        _flush([sys.stderr])


def _flush(streams: Iterable[object]) -> None:
    for stream in streams:
        with contextlib.suppress(AttributeError, OSError, ValueError):
            stream.flush()


def _flush_c_streams() -> None:
    """Writes out what C code holds for its streams (printf, puts), while descriptor 1 is stderr."""
    with contextlib.suppress(Exception):
        library = ctypes.CDLL("ucrtbase") if sys.platform == "win32" else ctypes.CDLL(None)
        library.fflush(None)


def _write_bytes(data: bytes, stream: TextIO | None = None) -> None:
    """Writes ``data`` to stdout (or ``stream``) as it is, past the text layer, which could change
    characters that the console's or the pipe's encoding doesn't have."""
    stream = sys.stdout if stream is None else stream
    stream.flush()
    buffer = getattr(stream, "buffer", None)
    if buffer is None:  # a stdout without bytes (e.g. replaced by a program that runs this one)
        stream.write(data.decode("utf-8"))
        stream.flush()
        return
    buffer.write(data)
    buffer.flush()


def _size(rows: int, columns: int) -> str:
    """"1 row × 3 columns"."""
    return f"{_count(rows, 'row')} × {_count(columns, 'column')}"


def _count(number: int, word: str) -> str:
    return f"{number:,} {word}{'' if number == 1 else 's'}"


class Console:
    """Prints with Unicode symbols when the terminal can show them, plain ASCII otherwise."""

    _SYMBOLS = {
        Status.OK: ("✓", "OK  "),
        Status.ERROR: ("✗", "ERR "),
        Status.SKIPPED: ("–", "SKIP"),
        Status.DISABLED: ("○", "OFF "),
        Status.BLOCKED: ("·", "--  "),
    }
    _WORDS = {"×": "x", "→": "->", "↓": "desc", "…": "...", "–": "-", "⏎": "\\n"}  # without Unicode

    def __init__(self) -> None:
        encoding = getattr(sys.stdout, "encoding", None) or "ascii"
        try:
            "✓✗–○·─│×→".encode(encoding)
            self.unicode = True
        except (UnicodeEncodeError, LookupError):
            self.unicode = False
        try:
            sys.stdout.reconfigure(errors="replace")
        except AttributeError:
            pass

    def symbol(self, status: Status) -> str:
        unicode, ascii_ = self._SYMBOLS[status]
        return unicode if self.unicode else ascii_

    def plain(self, text: str) -> str:
        """``text`` as it is printed: without Unicode, the symbols as words."""
        if not self.unicode:
            for symbol, word in self._WORDS.items():
                text = text.replace(symbol, word)
        return text

    def print(self, text: str = "") -> None:
        print(self.plain(text), flush=True)  # in a log file too, even if the run is ended

    def table(self, df: pl.DataFrame, rows: int) -> None:
        """The first ``rows`` rows of ``df``. Without Unicode the symbols in the data become words
        before Polars lines up the columns."""
        shown = df.head(rows)
        if not self.unicode:
            symbols, words = list(self._WORDS), list(self._WORDS.values())
            shown = shown.with_columns(pl.col(pl.String).str.replace_many(symbols, words))
            names = [self.plain(name) for name in shown.columns]
            if len(set(names)) == len(names):
                shown.columns = names
        with pl.Config(
            tbl_rows=rows,
            tbl_cols=-1,
            tbl_width_chars=250,
            fmt_str_lengths=40,
            tbl_hide_dataframe_shape=True,
            tbl_formatting="UTF8_FULL_CONDENSED" if self.unicode else "ASCII_FULL_CONDENSED",
        ):
            self.print(str(shown))

    def warn(self, text: str) -> None:
        print(f"Warning: {text}", file=sys.stderr)

    def error(self, text: str) -> None:
        print(f"Error: {text}", file=sys.stderr)

    def step(
        self,
        number: int,
        description: str,
        result: StepResult | None,
        selected: bool = False,
        stopped: bool = False,
        shown: str | None = None,
    ) -> None:
        """``result`` None: the step didn't run; ``stopped``: it was running when the run was stopped;
        ``shown``: an error that is printed above already (the table's: a first step that stops with
        the table's message doesn't say it again)."""
        marker = ">" if selected else " "
        description = _one_line(description)  # e.g. a column name with a line break, a formula over two lines
        if len(description) > _SUMMARY:  # e.g. a filter with thousands of values
            description = description[: _SUMMARY - 1].rstrip() + "…"
        if stopped:
            self.print(f" {marker}{self.symbol(Status.BLOCKED)} {number}. {description}   (stopped)")
            return
        if result is None:
            self.print(f" {marker}      {number}. {description}")
            return
        details = ""
        if result.status == Status.OK and result.shape is not None:
            details = f"   {_size(*result.shape)}"
            details += "   (cached)" if result.cached else f"   {result.seconds:.2f}s"
        elif result.status == Status.ERROR and result.seconds:  # it ran, then failed
            details = f"   {result.seconds:.2f}s"
        elif result.status == Status.SKIPPED:
            details = f"   (skipped: {_one_line(result.skip_reason)})" if result.skip_rest else "   (runs only when the project is run)"
        self.print(f" {marker}{self.symbol(result.status)} {number}. {description}{details}")
        if result.error and result.status == Status.ERROR and result.error != shown:
            for line in result.error.splitlines():  # programs read it here, below the step (see _print_table)
                self.print(f"          {line}")
        self.notes((level, text) for level, text in result.messages if level == "warning" or result.status != Status.SKIPPED)

    def notes(self, messages: Iterable[tuple[str, str]]) -> None:
        """A step's messages, below it, each of their lines indented: programs read the lines (see
        _print_table), and to them a line at column 0 is a table's name."""
        for level, message in messages:
            first, *rest = message.splitlines() or [""]
            self.print(f"          {'!' if level == 'warning' else 'i'} {first}")
            for line in rest:
                self.print(f"            {line}")


if __name__ == "__main__":
    raise SystemExit(main())
