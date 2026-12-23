"""Tests for ``DisplayCAL.ui.garbage_collection`` (#1140)."""

import gc
import os
import subprocess
import sys
import threading

import pytest

pytest.importorskip("qtpy")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qtpy.QtWidgets import QApplication  # noqa: E402

from DisplayCAL.ui import garbage_collection  # noqa: E402
from DisplayCAL.ui.garbage_collection import GuiThreadGarbageCollector  # noqa: E402
from DisplayCAL.ui.tools import visual_whitepoint_editor as vwe  # noqa: E402

# A window in a reference cycle must outlive any number of allocations on a
# background thread, and be destroyed on the GUI thread afterwards.
_SCRIPT = """
import threading, weakref
from qtpy.QtWidgets import QWidget
from DisplayCAL.ui.application import Application

app = Application([], install_sigint=False)
destroyed_on = []
window = QWidget()
window.cycle = window
ref = weakref.ref(
    window, lambda _: destroyed_on.append(threading.current_thread().name)
)
del window

def allocate():
    garbage = [[] for _ in range(200000)]

thread = threading.Thread(target=allocate, name="background")
thread.start()
thread.join()
assert destroyed_on == [], destroyed_on
keep = [[] for _ in range(10000)]
app._garbage_collector.check()
assert destroyed_on == ["MainThread"], destroyed_on
"""


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


def test_application_destroys_windows_on_the_gui_thread():
    result = subprocess.run(
        [sys.executable, "-c", _SCRIPT],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_check_escalates_generations(qapp, monkeypatch):
    collected = []
    collector = GuiThreadGarbageCollector()
    monkeypatch.setattr(garbage_collection.gc, "get_count", lambda: (10**6, 0, 0))
    monkeypatch.setattr(
        garbage_collection.gc, "collect", lambda gen=2: collected.append(gen)
    )
    for _ in range(100):
        collector.check()
    assert collected.count(0) == 90
    assert collected.count(1) == 9
    assert collected[-1] == 2


def test_check_does_nothing_below_the_threshold(qapp, monkeypatch):
    collector = GuiThreadGarbageCollector()
    monkeypatch.setattr(garbage_collection.gc, "get_count", lambda: (0, 0, 0))
    monkeypatch.setattr(
        garbage_collection.gc, "collect", lambda *_: pytest.fail("collected")
    )
    collector.check()


def test_automatic_collection_is_off():
    assert not gc.isenabled()


def test_whitepoint_streamer_sends_the_queued_colours():
    sent = threading.Event()
    calls = []

    class PatternGenerator:
        def send(self, *args, **kwargs):
            calls.append((args, kwargs))
            sent.set()

    streamer = vwe._PatternGeneratorStreamer(PatternGenerator().send)
    try:
        streamer.update((1.0, 0.5, 0.0), (0.2, 0.1, 0.0), 0.25, 0.75, 0.5)
        assert sent.wait(5)
    finally:
        streamer.stop()
    assert calls == [
        (
            ((1.0, 0.5, 0.0), (0.2, 0.1, 0.0)),
            {"x": 0.25, "y": 0.75, "w": 0.5, "h": 0.5},
        )
    ]
    streamer._thread.join(5)
    assert not streamer._thread.is_alive()
