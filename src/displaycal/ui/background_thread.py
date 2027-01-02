"""Base class for the background threads of the Qt UI."""

from __future__ import annotations

import atexit
import contextlib
import logging
import os
import sys
import weakref
from typing import ClassVar

from qtpy.QtCore import QThread


class BackgroundThread(QThread):
    """A ``QThread`` that may still be running when the application exits.

    At interpreter exit PySide destroys all Qt objects, and Qt aborts the
    process if one of them is a running ``QThread`` (#1245). See
    :func:`exit_if_threads_are_running`.
    """

    #: How long to wait for the thread at exit. Set it to 0 if nothing is lost
    #: when the thread is cut off.
    exit_timeout_ms: int = 3000

    _started: ClassVar[weakref.WeakSet[BackgroundThread]] = weakref.WeakSet()

    def start(self, *args) -> None:
        """Start the thread and keep track of it.

        Args:
            *args: The optional priority of ``QThread.start``.
        """
        BackgroundThread._started.add(self)
        super().start(*args)

    def finish_for_exit(self) -> bool:
        """Give the thread its time to finish.

        Returns:
            bool: True if the thread is not running anymore.
        """
        try:
            return not self.isRunning() or self.wait(self.exit_timeout_ms)
        except RuntimeError:  # The C++ object is already gone
            return True


def exit_if_threads_are_running() -> None:
    """End the process right away if a background thread doesn't finish.

    A running thread can't be stopped from outside, for example while it waits
    for the network. Ending the process here skips the destruction of the Qt
    objects, which would crash.
    """
    threads = list(BackgroundThread._started)
    unfinished = [thread for thread in threads if not thread.finish_for_exit()]
    if not unfinished:
        return
    # os._exit() skips the exit functions that were registered before this one
    if "multiprocessing.util" in sys.modules:
        sys.modules["multiprocessing.util"]._exit_function()
    logging.shutdown()
    for stream in (sys.stdout, sys.stderr):
        # The stream can be None or closed
        with contextlib.suppress(AttributeError, OSError, ValueError):
            stream.flush()
    os._exit(0)


# Exit functions run in reverse order. PySide registered its own when QtCore was
# imported above, so this one always runs before it.
atexit.register(exit_if_threads_are_running)
