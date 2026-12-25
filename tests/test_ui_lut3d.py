"""Headless tests for the black point lookup of the Qt 3D LUT maker (issue #1250)."""

import os

import pytest

# Run headless: pick the offscreen platform before any Qt import.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

pytest.importorskip("qtpy")

from DisplayCAL import config  # noqa: E402
from DisplayCAL import localization as lang  # noqa: E402
from DisplayCAL.ui.tools import lut3d  # noqa: E402
from DisplayCAL.worker import Worker  # noqa: E402

ICC_DIR = os.path.join(os.path.dirname(__file__), "data", "icc")
INPUT_PROFILE = os.path.join(ICC_DIR, "vcgt_cm_test_blueish_yellowish.icc")
OUTPUT_PROFILE = os.path.join(ICC_DIR, "vcgt_cm_test_cyanish_reddish.icc")


@pytest.fixture(scope="session")
def qapp():
    """Provide a singleton offscreen QApplication for the test session."""
    from qtpy.QtWidgets import QApplication

    config.initcfg()
    lang.init()
    lang.update_defaults()
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def errors(monkeypatch):
    """Record the error dialogs."""
    errors = []
    monkeypatch.setattr(
        lut3d.LUT3DWindow, "_error", lambda self, message: errors.append(message)
    )
    return errors


def _missing(self, *args, **kwargs):
    raise RuntimeError("xicclu not found")


@pytest.fixture
def window(qapp, monkeypatch, errors):
    """A 3D LUT maker that was opened without ArgyllCMS."""
    monkeypatch.setattr(Worker, "set_argyll_version", lambda self, *a, **k: None)
    monkeypatch.setattr(Worker, "xicclu", _missing)
    monkeypatch.setattr(lut3d, "get_current_profile_path", lambda *a, **k: None)
    saved = dict(config.CFG["Default"])
    config.setcfg("3dlut.input.profile", INPUT_PROFILE)
    config.setcfg("3dlut.output.profile", OUTPUT_PROFILE)
    win = lut3d.LUT3DWindow()
    monkeypatch.setattr(win, "write_tool_config", lambda *a, **k: None)
    try:
        yield win
    finally:
        win.close()
        config.CFG["Default"] = saved


def test_construction_logs_the_error(window, errors):
    assert errors == []
    assert window.input_profile is None


def test_user_choice_shows_the_error(window, errors):
    window.input_profile_ctrl_handler()
    assert errors == ["xicclu not found"]


def test_retry_does_nothing_without_argyll(window, monkeypatch):
    monkeypatch.setattr(lut3d, "check_argyll_bin", lambda: False)
    monkeypatch.setattr(
        Worker, "set_argyll_version", lambda *a, **k: pytest.fail("would prompt")
    )
    window.retry_profile_lookup()
    assert window.input_profile is None


def test_retry_applies_the_profiles(window, monkeypatch, errors):
    monkeypatch.setattr(lut3d, "check_argyll_bin", lambda: True)
    monkeypatch.setattr(Worker, "xicclu", lambda self, *a, **k: [[0.1, 0.2, 0.3]])
    window.show()
    window.retry_profile_lookup()
    assert window.input_profile.filename == INPUT_PROFILE
    assert window.output_profile.filename == OUTPUT_PROFILE
    assert window.XYZbpout == [0.1, 0.2, 0.3]
    assert window.lut3d_create_btn.isEnabled()
    assert errors == []
