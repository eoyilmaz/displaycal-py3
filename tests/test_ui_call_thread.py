"""Headless tests for ``DisplayCAL.ui.call_thread``."""

import os
import threading
import time

import pytest

# Run headless: pick the offscreen platform before any Qt import.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

pytest.importorskip("qtpy")

from qtpy.QtCore import QCoreApplication, QEvent, Qt  # noqa: E402

from DisplayCAL.ui.call_thread import CallThread  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    """Provide a singleton offscreen QApplication for the test session."""
    from qtpy.QtWidgets import QApplication

    yield QApplication.instance() or QApplication([])


def _spin_until(qapp, predicate, timeout_s=30.0):
    deadline = time.time() + timeout_s
    while not predicate() and time.time() < deadline:
        qapp.processEvents()
        time.sleep(0.005)
    return predicate()


@pytest.mark.parametrize("fails", [False, True])
def test_call_thread_notifies_after_native_thread_finishes(qapp, fails):
    """Check that done is emitted on the owning thread after run returns."""
    unwinding = threading.Event()
    release = threading.Event()
    error = ValueError("connection failed")

    def call():
        if fails:
            raise error
        return 42

    class FinishingThread(CallThread):
        def run(self):
            super().run()
            unwinding.set()
            release.wait(5)

    thread = FinishingThread(call)
    results = []
    owner = threading.get_ident()
    thread.done.connect(
        lambda value: results.append(
            (value, thread.isFinished(), threading.get_ident())
        ),
        Qt.DirectConnection,
    )
    try:
        thread.start()
        assert unwinding.wait(5)
        QCoreApplication.sendPostedEvents(None, QEvent.MetaCall)
        assert results == []
        release.set()
        assert _spin_until(qapp, lambda: results)
        assert results == [(error if fails else 42, True, owner)]
    finally:
        release.set()
        assert thread.wait(5000)


def test_result_is_readable_after_wait_without_event_loop(qapp):
    """Check that a caller blocking on wait() can read the result directly."""
    thread = CallThread(lambda: 42)
    thread.start()
    assert thread.wait(5000)
    assert thread.result == 42
