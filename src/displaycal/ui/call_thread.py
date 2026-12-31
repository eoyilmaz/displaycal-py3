"""Run a callable on a background thread and report back on the GUI thread."""

from __future__ import annotations

from collections.abc import Callable

from qtpy.QtCore import QObject, Signal, Slot

from DisplayCAL.ui.background_thread import BackgroundThread


class CallThread(BackgroundThread):
    """Run a zero-argument callable off the GUI thread.

    Pass a ``parent`` unless the creator blocks on :meth:`QThread.wait`. A
    ``QThread`` destroyed while it is still running aborts the whole
    application, and without a parent that happens as soon as the last Python
    reference is dropped (#1062).

    Args:
        func (Callable[[], object]): Callable returning a result (or raising,
            in which case the exception is delivered via :attr:`done` instead
            of propagating).
        parent (QObject | None): Optional Qt parent.
    """

    #: Delivers the return value or exception on the owning thread after completion.
    done = Signal(object)

    def __init__(
        self, func: Callable[[], object], parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self._func = func
        #: Set directly (not just carried by :attr:`done`) so a caller that
        #: blocks on :meth:`QThread.wait` instead of pumping the event loop
        #: can read the outcome without needing a delivered signal.
        self.result: object = None
        self.finished.connect(self._deliver_result)

    def run(self) -> None:
        """Call the function and store its result or raised exception."""
        try:
            result = self._func()
        except Exception as exception:  # noqa: BLE001  (reported on GUI thread)
            result = exception
        self.result = result

    @Slot()
    def _deliver_result(self) -> None:
        # Receivers may release the last reference to this QThread. Deliver
        # on its owning GUI thread only after native thread cleanup is done.
        self.wait()
        self.done.emit(self.result)
