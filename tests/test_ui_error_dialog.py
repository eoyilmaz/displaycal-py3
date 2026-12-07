"""Errors never open the wx dialog inside a Qt application (#1141)."""

import os
import subprocess
import sys
import threading

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

pytest.importorskip("qtpy")

from qtpy.QtCore import QEventLoop, Qt, QTimer  # noqa: E402
from qtpy.QtWidgets import QApplication, QMessageBox  # noqa: E402

from DisplayCAL import debughelpers  # noqa: E402
from DisplayCAL.ui import error_dialog, message_box  # noqa: E402

# Uncaught errors in a slot, a Python thread and a QThread, with no other
# window open. The app has to survive closing the boxes, without any wx.App.
_SCRIPT = """
import sys, threading
import wx

created = []
wx_init = wx.App.__init__
def init(self, *args, **kwargs):
    created.append(self)
    wx_init(self, *args, **kwargs)
wx.App.__init__ = init

from qtpy.QtCore import QThread, QTimer
from qtpy.QtWidgets import QMessageBox
from DisplayCAL import main
from DisplayCAL.ui.application import Application

app = Application([], install_sigint=False)
shown = []

def close_box():
    box = app.activeModalWidget()
    if isinstance(box, QMessageBox):
        assert QThread.currentThread() == app.thread()
        shown.append(box.text())
        box.accept()

def fail_in_slot():
    raise ValueError("slot")

class Thread(QThread):
    def run(self):
        raise ValueError("qthread")

def handle_in_thread():
    main.handle_error(ValueError("thread"))

def start_threads():
    qthread.start()
    threading.Thread(target=handle_in_thread).start()

def check():
    if len(shown) == 3:
        app.exit(42)

qthread = Thread()
closer = QTimer()
closer.timeout.connect(close_box)
closer.start(20)
checker = QTimer()
checker.timeout.connect(check)
checker.start(100)
QTimer.singleShot(0, fail_in_slot)
QTimer.singleShot(300, start_threads)
QTimer.singleShot(30000, lambda: app.exit(1))
result = app.exec()
qthread.wait()
assert result == 42, (result, shown)
assert sorted(shown) == ["qthread", "slot", "thread"], shown
assert created == [], created
"""


@pytest.fixture
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def boxes(qapp, monkeypatch):
    """Collect the message boxes instead of showing them."""
    shown = []
    monkeypatch.setattr(message_box, "exec_box", shown.append)
    return shown


def test_uncaught_errors_show_a_qt_box_and_keep_the_app_running():
    result = subprocess.run(
        [sys.executable, "-c", _SCRIPT],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "error, icon",
    [
        ("text", QMessageBox.Information),
        (debughelpers.Info("text"), QMessageBox.Information),
        (UserWarning("text"), QMessageBox.Warning),
        (ValueError("text"), QMessageBox.Critical),
    ],
)
def test_icon_matches_the_error(boxes, error, icon):
    debughelpers.show_error_dialog(error, "text")
    assert [box.icon() for box in boxes] == [icon]
    assert boxes[0].text() == "text"
    assert boxes[0].detailedText() == ""


def test_traceback_goes_into_the_details(boxes):
    try:
        raise ValueError("<b>text</b>")
    except ValueError as exception:
        debughelpers.handle_error(exception)
    (box,) = boxes
    assert box.text() == "<b>text</b>"
    assert box.textFormat() == Qt.PlainText
    assert "Traceback" in box.detailedText()


def test_error_without_a_message_shows_its_type(boxes):
    debughelpers.show_error_dialog(AssertionError(), "\n\nTraceback")
    assert boxes[0].text() == "AssertionError"


def test_same_error_is_not_stacked_while_its_box_is_open(qapp, monkeypatch):
    shown = []

    def exec_box(box):
        shown.append(box.text())
        if len(shown) < 5:
            debughelpers.show_error_dialog(ValueError("first"), "first")
            debughelpers.show_error_dialog(ValueError("second"), "second")

    monkeypatch.setattr(message_box, "exec_box", exec_box)
    debughelpers.show_error_dialog(ValueError("first"), "first")
    assert shown == ["first", "second"]
    # Closed by now, so the next one is shown again
    monkeypatch.setattr(message_box, "exec_box", lambda box: shown.append(box.text()))
    debughelpers.show_error_dialog(ValueError("first"), "first")
    assert shown == ["first", "second", "first"]


def test_other_threads_do_not_wait_for_the_dialog(qapp, monkeypatch):
    shown_on = []
    loop = QEventLoop()

    def exec_box(box):
        shown_on.append(threading.current_thread())
        # After the request has been released
        QTimer.singleShot(50, loop.quit)

    monkeypatch.setattr(message_box, "exec_box", exec_box)
    thread = threading.Thread(
        target=debughelpers.show_error_dialog, args=(ValueError("text"), "text")
    )
    thread.start()
    thread.join(10)
    assert not thread.is_alive()
    assert shown_on == []
    QTimer.singleShot(10000, loop.quit)
    loop.exec()
    assert shown_on == [threading.main_thread()]
    assert not error_dialog._pending_requests
