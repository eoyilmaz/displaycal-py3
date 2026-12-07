"""Run Python's cyclic garbage collector on the GUI thread only.

Python runs an automatic collection on whichever thread happens to allocate the
object that crosses the threshold. A closed window is usually part of a
reference cycle, so a background thread can end up running its C++ destructor.
Qt only allows that on the GUI thread, anywhere else it corrupts memory or
deadlocks, and the crash often comes much later in unrelated code (#1140).
"""

from __future__ import annotations

import gc

from qtpy.QtCore import QObject, QTimer


class GuiThreadGarbageCollector(QObject):
    """Replaces automatic garbage collection with a timer on the GUI thread.

    Must be created on the GUI thread. Creating it turns the automatic
    collector off for the whole process.

    Args:
        parent (QObject | None): Optional parent object, usually the
            application.
    """

    #: Milliseconds between two checks.
    INTERVAL = 1000
    #: Every n-th young collection also covers the middle generation, and
    #: every n-th of those is a full collection (CPython's own default ratio).
    RATIO = 10

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._collections = 0
        gc.disable()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.check)
        self._timer.start(self.INTERVAL)

    def check(self) -> None:
        """Collect garbage if enough objects were allocated since last time."""
        if gc.get_count()[0] <= gc.get_threshold()[0]:
            return
        self._collections += 1
        if self._collections % self.RATIO**2 == 0:
            gc.collect()
        elif self._collections % self.RATIO == 0:
            gc.collect(1)
        else:
            gc.collect(0)
