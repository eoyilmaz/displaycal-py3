"""Quitting while a background thread is running doesn't crash (#1245).

The crash happens at interpreter exit, so these tests run small scripts.
"""

import os
import subprocess
import sys

import pytest

pytest.importorskip("qtpy")

SETUP = """
import atexit, sys, time
from qtpy.QtCore import QTimer
from qtpy.QtWidgets import QApplication, QMainWindow
from DisplayCAL.ui import call_thread, update_check_window

app = QApplication([])
window = QMainWindow()
"""

QUIT = """
QTimer.singleShot(100, app.quit)
app.exec_()
print("quit", flush=True)
"""


def run_script(body: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    return subprocess.run(
        [sys.executable, "-c", SETUP + body + QUIT],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )


def test_quitting_during_the_update_check_does_not_crash():
    """The check can wait more than a minute between its retries."""
    result = run_script(
        """
uc = update_check_window.uc
uc.check_app_update = lambda *args: None
uc.check_argyll_update = lambda *args: time.sleep(60)
controller = update_check_window.UpdateCheckController(None, window)
controller.run(silent=True)
"""
    )

    assert "quit" in result.stdout
    assert "Destroyed while thread" not in result.stderr
    assert result.returncode == 0, result.stderr


def test_quitting_gives_other_threads_time_to_finish():
    """A thread that ends in time isn't cut off, and the exit is a normal one."""
    result = run_script(
        """
thread = call_thread.CallThread(
    lambda: (time.sleep(1), print("finished", flush=True)), parent=window
)
thread.start()
"""
    )

    assert "finished" in result.stdout
    assert result.returncode == 0, result.stderr


def test_a_thread_that_does_not_finish_in_time_is_cut_off():
    """The process ends without the crash, with the output written."""
    result = run_script(
        """
thread = call_thread.CallThread(lambda: time.sleep(60), parent=window)
thread.exit_timeout_ms = 200
thread.start()
atexit.register(sys.stdout.write, "exit functions ran")
"""
    )

    assert "exit functions ran" in result.stdout
    assert result.returncode == 0, result.stderr
