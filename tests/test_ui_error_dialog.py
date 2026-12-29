"""Errors never open the wx dialog in a process that runs Qt (#1141, #1144)."""

import os
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

pytest.importorskip("qtpy")

from qtpy.QtCore import QEventLoop, Qt, QTimer  # noqa: E402
from qtpy.QtWidgets import QApplication, QMessageBox  # noqa: E402

from DisplayCAL import debughelpers  # noqa: E402
from DisplayCAL import worker as worker_module  # noqa: E402
from DisplayCAL.ui import error_dialog, message_box  # noqa: E402
from DisplayCAL.ui.application import Application  # noqa: E402

# Uncaught errors in a slot, a Python thread and a QThread, with no other
# window open. The app has to survive closing the boxes, without any wx.App.
_SCRIPT = """
import sys, threading
import wx

created = []
def init(self, *args, **kwargs):
    # Never a real one, its dialog would wait for a click
    created.append(self)
    raise RuntimeError("wx.App created")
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

# Errors before the Qt main() has created the application: the data directory
# can't be created (with the Qt UI selected), and no language files are found.
# The windows have to open normally afterwards, without any wx.App.
_STARTUP_SCRIPT = """
import os, sys
import wx

created = []
def init(self, *args, **kwargs):
    # Never a real one, its dialog would wait for a click
    created.append(self)
    raise RuntimeError("wx.App created")
wx.App.__init__ = init

from qtpy.QtCore import QTimer
from qtpy.QtWidgets import QApplication
from DisplayCAL import localization, main
from DisplayCAL.ui import message_box
from DisplayCAL.ui.tools import log_window

shown = []
def exec_box(box):
    shown.append(box.text())
    QTimer.singleShot(0, box.accept)
    box.exec()
message_box.exec_box = exec_box

assert QApplication.instance() is None
if sys.argv[1] == "data_dir":
    main.DATA_HOME = os.path.join(__import__("DisplayCAL").__file__, "data")
    main.create_main_data_dir()
    assert len(shown) == 1, shown
    assert QApplication.instance() is not None
    expected = "could not create directory"
else:
    localization.DATA_DIRS[:] = []
    localization.LDICT.clear()
    expected = "No language files found"

windows = []
def check():
    app = QApplication.instance()
    windows.append(app.top_window.isVisible())
    app.exit(42)

show = log_window.LogWindow.show
def show_and_check(self):
    show(self)
    QTimer.singleShot(100, check)
log_window.LogWindow.show = show_and_check

result = log_window.main()
assert result == 42, result
assert windows == [True], windows
assert len(shown) == 1 and expected in shown[0], shown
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


@pytest.mark.parametrize("error, toolkit", [("data_dir", "qt"), ("lang", "wx")])
def test_startup_errors_show_a_qt_box_and_startup_continues(error, toolkit):
    # A Qt window can also be started directly, with the setting still on wx
    result = subprocess.run(
        [sys.executable, "-c", _STARTUP_SCRIPT, error],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
        env={**os.environ, "DISPLAYCAL_UI": toolkit},
    )
    assert result.returncode == 0, result.stderr


@pytest.fixture
def no_app(monkeypatch):
    """Neither a Qt nor a wx application, with the Qt UI selected."""
    created = []
    monkeypatch.setenv("DISPLAYCAL_UI", "qt")
    monkeypatch.setattr(sys, "argv", ["displaycal"])
    monkeypatch.setitem(sys.modules, "wx", SimpleNamespace(GetApp=lambda: None))
    monkeypatch.setattr(
        Application, "get_or_create", lambda: created.append("qt")
    )
    return created


def test_qt_application_is_created_for_the_qt_ui(no_app):
    assert debughelpers._start_qt_application()
    assert no_app == ["qt"]


def test_no_qt_application_for_the_wx_ui(no_app, monkeypatch):
    monkeypatch.setenv("DISPLAYCAL_UI", "wx")
    assert not debughelpers._start_qt_application()
    assert no_app == []


def test_no_qt_application_while_wx_is_running(no_app, monkeypatch):
    monkeypatch.setitem(sys.modules, "wx", SimpleNamespace(GetApp=object))
    assert not debughelpers._start_qt_application()
    assert no_app == []


def test_no_qt_application_if_qt_cannot_be_imported(no_app, monkeypatch):
    monkeypatch.setitem(sys.modules, "DisplayCAL.ui.application", None)
    assert not debughelpers._start_qt_application()
    assert no_app == []


def test_no_qt_application_on_another_thread(no_app):
    results = []
    thread = threading.Thread(
        target=lambda: results.append(debughelpers._start_qt_application())
    )
    thread.start()
    thread.join(10)
    assert results == [False]
    assert no_app == []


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


@pytest.fixture
def stuck_worker(monkeypatch):
    """A worker with a subprocess that can't be terminated."""
    monkeypatch.setattr(worker_module, "ABORT_TIMEOUT", 0)
    monkeypatch.setattr(worker_module.Worker, "_wait_for_exit", lambda *args: None)
    monkeypatch.setattr(worker_module.wx, "GetApp", lambda: None)
    worker = worker_module.Worker()
    worker.cmd = "spotread"
    worker.measure_cmd = False
    worker.subprocess = SimpleNamespace(
        isalive=lambda: True, terminate=lambda force=False: False
    )
    return worker


def _abort(worker):
    """Abort like the Qt windows do, and wait until that is done."""
    worker.abort_subprocess()
    for thread in threading.enumerate():
        if thread.name == "quit_terminate_cmd":
            thread.join(10)
            assert not thread.is_alive()
    QApplication.processEvents()


@pytest.mark.parametrize("producer_finished", [False, True])
def test_unkillable_subprocess_is_shown(boxes, stuck_worker, producer_finished):
    """The abort runs on a background thread, the box on the GUI thread (#1275)."""
    if producer_finished:
        stuck_worker.thread = threading.Thread(target=int)
        stuck_worker.thread.start()
        stuck_worker.thread.join(10)
    _abort(stuck_worker)
    assert [(box.text(), box.icon()) for box in boxes] == [
        (stuck_worker._get_unkillable_message(), QMessageBox.Warning)
    ]


def test_unkillable_subprocess_is_left_to_a_running_producer(boxes, stuck_worker):
    """``exec_cmd()`` returns the message as error then, don't show it twice."""
    done = threading.Event()
    stuck_worker.thread = threading.Thread(target=done.wait, args=(10,))
    stuck_worker.thread.start()
    try:
        _abort(stuck_worker)
    finally:
        done.set()
        stuck_worker.thread.join(10)
    assert boxes == []


def test_unkillable_subprocess_is_not_shown_again(boxes, stuck_worker, monkeypatch):
    """``exec_cmd()`` may have returned the message before the abort looks."""
    terminate = stuck_worker._terminate_subprocess
    returned = []

    def terminate_and_return(*args):
        terminate(*args)
        try:
            stuck_worker._raise_if_unkillable()
        except worker_module.Error as error:
            returned.append(str(error))

    monkeypatch.setattr(stuck_worker, "_terminate_subprocess", terminate_and_return)
    _abort(stuck_worker)
    assert returned == [stuck_worker._get_unkillable_message()]
    assert boxes == []


def test_unexpected_error_while_aborting_is_shown(boxes, stuck_worker, monkeypatch):
    monkeypatch.setattr(stuck_worker, "quit_terminate_cmd", lambda: 1 / 0)
    _abort(stuck_worker)
    assert len(boxes) == 1
    assert "division by zero" in boxes[0].text()
    assert boxes[0].detailedText() == ""
    assert not stuck_worker.abort_requested


@pytest.mark.parametrize("unexpected_error", [False, True])
def test_aborting_without_qt_only_logs(monkeypatch, stuck_worker, unexpected_error):
    """``show_error_dialog()`` would create a ``wx.App`` then."""
    monkeypatch.setattr(worker_module, "running_qt_application", lambda: None)
    shown = []
    monkeypatch.setattr(worker_module, "show_error_dialog", lambda *a: shown.append(a))
    logged = []
    monkeypatch.setattr(stuck_worker, "log", lambda *a, **kw: logged.append(str(a[0])))
    message = stuck_worker._get_unkillable_message()
    if unexpected_error:
        monkeypatch.setattr(stuck_worker, "quit_terminate_cmd", lambda: 1 / 0)
        message = "division by zero"
    _abort(stuck_worker)
    assert shown == []
    assert message in "\n".join(logged)
