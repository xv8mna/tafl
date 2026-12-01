"""Reference cycles are collected on the window's thread only: see ``tafl.ui.collector``."""

import gc
import threading

import pytest

from tafl.ui import app as app_module
from tafl.ui import collector as collector_module
from tafl.ui.collector import Collector


def collections(call) -> list[dict]:
    """The generation and the thread of each collection during ``call``."""
    seen = []

    def note(phase, info):
        if phase == "start":
            seen.append({"generation": info["generation"], "thread": threading.get_ident()})

    gc.callbacks.append(note)
    try:
        call()
    finally:
        gc.callbacks.remove(note)
    return seen


def cycles(count: int) -> None:
    for _ in range(count):
        cycle = []
        cycle.append(cycle)


def test_a_thread_at_work_leaves_the_collecting_to_the_window_thread(qtbot):
    def work():
        worker = threading.Thread(target=cycles, args=(300_000,))
        worker.start()
        qtbot.waitUntil(lambda: not worker.is_alive(), timeout=10_000)
        worker.join()
        qtbot.waitUntil(lambda: gc.get_count()[0] < gc.get_threshold()[0], timeout=5_000)  # the next tick

    seen = collections(work)
    assert seen
    assert {entry["thread"] for entry in seen} == {threading.get_ident()}


def generations(collector: Collector, rounds: int, until_full: bool = False) -> list[int]:
    """The collections of up to ``rounds`` ticks of the timer, each after new objects; or up to the
    first full collection."""
    seen = []
    for _ in range(rounds):
        cycles(2 * gc.get_threshold()[0])
        seen += [entry["generation"] for entry in collections(collector.collect)]
        if until_full and 2 in seen:
            break
    return seen


def enough() -> int:
    """Ticks after which Python's counts allow a full collection, from any counts."""
    _, older, oldest = gc.get_threshold()
    return (older + 1) * (oldest + 1) + 1


@pytest.fixture
def blocks(monkeypatch):
    """Python's memory blocks in use, as the collector sees them: [count]."""
    count = [1000]
    monkeypatch.setattr(collector_module, "_blocks", lambda: count[0])
    return count


def test_it_collects_by_python_s_limits(qapp, blocks):
    """The new objects when there are enough of them, the older ones after some collections of the
    new ones, and all objects only after some collections of the older ones, and only when the
    memory has grown by a quarter since the last full collection, as Python's own rule. Before, a
    full collection came every tenth time: with big lists of the filter pane, a pause of 0.2-0.7 s
    about every 10 s while the window worked."""
    collector = Collector()
    try:
        gc.collect()
        assert collections(collector.collect) == []  # nothing new: no pause
        cycles(gc.get_threshold()[0] + 10)
        assert [entry["generation"] for entry in collections(collector.collect)] == [0]
        assert gc.get_count()[0] < 100
        seen = generations(collector, 2 * enough())
        assert seen.count(1) > gc.get_threshold()[2] and 2 not in seen  # the memory didn't grow: no full collection
        blocks[0] = 1250  # a quarter more: not yet
        assert 2 not in generations(collector, enough())
        blocks[0] = 1251
        assert generations(collector, enough(), until_full=True).count(2) == 1
    finally:
        collector.stop()


def test_a_full_collection_waits_for_growth_from_the_lowest_count(qapp, blocks):
    """The growth counts from the lowest count of blocks since the last full collection (a closed
    project gives memory back), also seen on a tick without a collection; the share is a quarter
    of the count after that full collection."""
    collector = Collector()
    try:
        gc.collect()
        blocks[0] = 300
        assert collections(collector.collect) == []  # nothing new to collect, but the count is noted
        blocks[0] = 300 + 1000 // 4
        assert 2 not in generations(collector, 2 * enough())
        blocks[0] += 1
        assert generations(collector, enough(), until_full=True).count(2) == 1
        after = blocks[0]
        assert 2 not in generations(collector, 2 * enough())  # a full collection starts the count anew
        blocks[0] = after + after // 4 + 1
        assert generations(collector, enough(), until_full=True).count(2) == 1
    finally:
        collector.stop()


def test_stop_leaves_the_automatic_collector_as_it_was(qapp):
    assert not gc.isenabled()  # the fixture of these tests, as in the app
    Collector().stop()
    assert not gc.isenabled()
    gc.enable()
    try:
        collector = Collector()
        assert not gc.isenabled()
        collector.stop()
        assert gc.isenabled()
    finally:
        gc.disable()


def test_the_app_collects_on_its_own_thread(qapp, monkeypatch, tmp_path):
    made = []

    class Noted(Collector):
        def __init__(self) -> None:
            super().__init__()
            made.append(self)

        def stop(self) -> None:
            made.append("stopped")
            super().stop()

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.delenv("TAFL_PLUGINS", raising=False)
    monkeypatch.setattr(app_module, "Collector", Noted)
    monkeypatch.setattr(type(qapp), "exec", lambda self: 0)
    monkeypatch.setattr(app_module.sys, "excepthook", app_module.sys.excepthook)
    assert app_module.main(["tafl-app"]) == 0
    assert len(made) == 2 and made[1] == "stopped"
    window = [w for w in type(qapp).topLevelWidgets() if isinstance(w, app_module.MainWindow) and w.isVisible()][-1]
    window.session._set_dirty(False)
    window.close()
    window.session.wait()
