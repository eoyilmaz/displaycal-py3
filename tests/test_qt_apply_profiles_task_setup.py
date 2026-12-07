"""Tests for the Qt apply-profiles entry point creating the scheduled task.

Issue #1114, the wx profile loader's ``main()`` calls
``setup_profile_loader_task()`` on Windows so an elevated loader creates the
"Profile Loader Launcher" scheduled task. The Qt ``main()`` must do the same.
"""

import os
import sys
import types
from unittest import mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

pytest.importorskip("qtpy")

from DisplayCAL import profile_loader  # noqa: E402
from DisplayCAL.ui.tools import apply_profiles  # noqa: E402


@pytest.fixture
def patched_main(monkeypatch):
    """Stub everything ``main()`` does after the task setup."""
    calls = []
    monkeypatch.setattr(sys, "argv", ["DisplayCAL-apply-profiles", "--force"])
    # ``taskscheduler`` needs pywin32, so it can't be imported off Windows,
    # stand in a module that records the call instead.
    fake_taskscheduler = types.ModuleType("DisplayCAL.taskscheduler")
    fake_taskscheduler.setup_profile_loader_task = lambda *args: calls.append(
        ("setup_task", args)
    )
    monkeypatch.setitem(sys.modules, "DisplayCAL.taskscheduler", fake_taskscheduler)
    monkeypatch.setattr(
        apply_profiles.config,
        "initcfg",
        lambda *args, **kwargs: calls.append(("initcfg", args)),
    )
    monkeypatch.setattr(apply_profiles.lang, "init", lambda *args, **kwargs: None)
    # main() binds profile_loader.lang, restore it afterwards.
    monkeypatch.setattr(profile_loader, "lang", None, raising=False)
    app = mock.MagicMock()
    app.get_or_create.return_value.exec.return_value = 0
    monkeypatch.setattr(apply_profiles, "Application", app)
    monkeypatch.setattr(apply_profiles, "QtProfileLoader", mock.MagicMock())
    return calls


def test_main_sets_up_profile_loader_task_on_windows(patched_main, monkeypatch):
    """On Windows the task setup runs, before the config is initialized."""
    monkeypatch.setattr(sys, "platform", "win32")

    assert apply_profiles.main() == 0

    assert patched_main[0] == (
        "setup_task",
        (profile_loader.EXE, profile_loader.EXEDIR, profile_loader.PYDIR),
    )
    assert patched_main[1] == ("initcfg", ("apply-profiles",))


@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_main_skips_profile_loader_task_elsewhere(patched_main, monkeypatch, platform):
    """Off Windows there is no scheduled task to set up."""
    monkeypatch.setattr(sys, "platform", platform)

    assert apply_profiles.main() == 0

    assert [name for name, _ in patched_main] == ["initcfg"]
