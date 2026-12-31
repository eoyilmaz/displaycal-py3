"""Tests for the Windows installer steps of ``DisplayCAL-apply-profiles.exe``.

The installer runs the profile loader hidden and elevated with
``--setup-task``, ``--disable-calibration-management`` or
``--enable-calibration-management``. Those must run before the app lock, the
running instance handling and the UI toolkit dispatch, otherwise the installer
can hang waiting on a loader that never exits (PR #1096).
"""

import sys
import types

import pytest

from displaycal import main as main_module
from displaycal.utils import os_util as util_os


@pytest.fixture
def windows(monkeypatch):
    """Pretend to run on Windows, with fake pywin32 dependent modules."""
    calls = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(util_os, "is_superuser", lambda: True)

    taskscheduler = types.ModuleType("displaycal.system.windows.taskscheduler")
    taskscheduler.setup_profile_loader_task = lambda *args: calls.append(
        ("setup_task", args)
    )
    monkeypatch.setitem(sys.modules, "displaycal.system.windows.taskscheduler", taskscheduler)

    util_win = types.ModuleType("displaycal.system.windows.util")
    util_win.state = True
    util_win.calibration_management_isenabled = lambda: util_win.state
    util_win.enable_calibration_management = lambda enable=True: calls.append(
        ("enable_calibration_management", enable)
    )
    monkeypatch.setitem(sys.modules, "displaycal.system.windows.util", util_win)
    return types.SimpleNamespace(calls=calls, util_win=util_win)


def _argv(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["DisplayCAL-apply-profiles.exe", *args])


def test_setup_task_creates_the_task(windows, monkeypatch):
    """--setup-task runs setup_profile_loader_task() with the exe paths."""
    from displaycal.config import EXE, EXEDIR, PYDIR

    _argv(monkeypatch, "--setup-task")

    assert main_module.run_installer_step("apply-profiles") is True
    assert windows.calls == [("setup_task", (EXE, EXEDIR, PYDIR))]


@pytest.mark.parametrize(
    ("arg", "state", "expected"),
    [
        ("--disable-calibration-management", True, [False]),
        ("--disable-calibration-management", False, []),
        ("--enable-calibration-management", False, [True]),
        ("--enable-calibration-management", True, []),
    ],
)
def test_calibration_management_is_only_changed_when_needed(
    windows, monkeypatch, arg, state, expected
):
    """The calibration management toggles only write a state that differs."""
    windows.util_win.state = state
    _argv(monkeypatch, arg)

    assert main_module.run_installer_step("apply-profiles") is True
    assert windows.calls == [
        ("enable_calibration_management", enable) for enable in expected
    ]


def test_not_elevated_does_nothing(windows, monkeypatch, capsys):
    """Without admin rights the step is skipped with a clear message."""
    monkeypatch.setattr(util_os, "is_superuser", lambda: False)
    _argv(monkeypatch, "--setup-task")

    assert main_module.run_installer_step("apply-profiles") is True
    assert windows.calls == []
    assert "needs administrator rights" in capsys.readouterr().out


def test_failure_is_reported_not_raised(windows, monkeypatch, capsys):
    """A failing step prints a warning instead of a fatal error dialog."""

    def fail(*args):
        raise RuntimeError("access denied")

    sys.modules["displaycal.system.windows.taskscheduler"].setup_profile_loader_task = fail
    _argv(monkeypatch, "--setup-task")

    assert main_module.run_installer_step("apply-profiles") is True
    assert "--setup-task failed: access denied" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("module", "platform", "args"),
    [
        ("apply-profiles", "win32", []),
        ("apply-profiles", "win32", ["--oneshot"]),
        ("apply-profiles", "darwin", ["--setup-task"]),
        ("apply-profiles", "linux", ["--setup-task"]),
        (None, "win32", ["--setup-task"]),
    ],
)
def test_no_installer_step(windows, monkeypatch, module, platform, args):
    """Only the Windows profile loader with an installer flag runs a step."""
    monkeypatch.setattr(sys, "platform", platform)
    _argv(monkeypatch, *args)

    assert main_module.run_installer_step(module) is False
    assert windows.calls == []


def test_main_runs_installer_step_before_the_app_lock(windows, monkeypatch):
    """main() returns after the step, without taking the lock or starting a UI."""

    def no_lock(*args, **kwargs):
        raise AssertionError("_main() (app lock, toolkit dispatch) must not run")

    monkeypatch.setattr(main_module, "_main", no_lock)
    _argv(monkeypatch, "--setup-task")

    main_module.main("apply-profiles")

    assert [name for name, _ in windows.calls] == ["setup_task"]
