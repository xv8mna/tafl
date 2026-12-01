"""Python's collector of reference cycles runs on whichever thread happens to make new objects. On a
calculation thread it can delete an object of the window, and Qt allows that only on the object's own
thread: the delete holds a lock of Qt and waits for Python, the window's thread holds Python and
waits for that lock, and the program hangs. So the automatic collector stays off, and the window's
thread collects, from a timer. No widgets here."""

from __future__ import annotations

import gc
import sys

from PySide6.QtCore import QObject, QTimer

_EVERY_MS = 1000
_SHARE = 4  # a full collection waits until the memory grew by a quarter (1/4) since the last one, as Python's rule

_blocks = sys.getallocatedblocks  # Python's memory blocks in use: about 1 ms for 30 million


class Collector(QObject):
    """Collects on the thread that makes it, by the rules Python would use, until ``stop``: the
    new objects when there are enough of them, the older ones after some collections of the new
    ones, and all objects (a full collection, which looks at every object: with the lists of big
    filter cards it paused the window for 0.2-0.7 s, about every 10 s while it worked) only after
    some collections of the older ones, and only when the memory has grown by a quarter since the
    last full collection. Python counts the objects that became old for that; here the growth of
    its memory blocks since their lowest count stands for them."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._was_on = gc.isenabled()
        gc.disable()
        self._after_full = self._lowest = _blocks()  # after the last full collection, and the lowest count since
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.collect)
        self._timer.start(_EVERY_MS)

    def collect(self) -> None:
        blocks = _blocks()
        self._lowest = min(self._lowest, blocks)
        new, younger, older = gc.get_count()
        limits = gc.get_threshold()
        if new < limits[0]:
            return
        if younger < limits[1]:
            gc.collect(0)
        elif older < limits[2] or blocks - self._lowest <= self._after_full // _SHARE:
            gc.collect(1)
        else:
            gc.collect(2)
            self._after_full = self._lowest = _blocks()

    def stop(self) -> None:
        self._timer.stop()
        if self._was_on:
            gc.enable()
