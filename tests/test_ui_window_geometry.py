"""Tests for the stored position and size of the Qt tool windows (#1206).

The stored values are read from the config files instead of with ``getcfg()``,
because unknown options are only dropped when the config is written.
"""

import configparser
import os
import pathlib

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

pytest.importorskip("qtpy")

from qtpy.QtWidgets import QApplication  # noqa: E402

from DisplayCAL import config  # noqa: E402
from DisplayCAL import localization as lang  # noqa: E402
from DisplayCAL.config import setcfg  # noqa: E402
from DisplayCAL.ui.base_window import BaseWindow  # noqa: E402
from DisplayCAL.ui.tools.curve_viewer import CurveViewerWindow  # noqa: E402
from DisplayCAL.ui.tools.log_window import LogWindow  # noqa: E402
from DisplayCAL.ui.tools.lut3d import LUT3DWindow  # noqa: E402
from DisplayCAL.ui.tools.profile_info import ProfileInfoWindow  # noqa: E402
from DisplayCAL.ui.tools.scripting_client import ScriptingClientWindow  # noqa: E402
from DisplayCAL.ui.tools.synth_profile import SynthICCWindow  # noqa: E402
from DisplayCAL.ui.tools.testchart_editor import TestchartEditorWindow  # noqa: E402

#: Window class, config module, position prefix, width and height option
WINDOWS = [
    pytest.param(cls, module, f"position.{name}", width, f"size.{name}.h", id=module)
    for cls, module, name, width in (
        (CurveViewerWindow, "curve-viewer", "lut_viewer", "size.lut_viewer.w"),
        (
            ProfileInfoWindow,
            "profile-info",
            "profile_info",
            "size.profile_info.split.w",
        ),
        (TestchartEditorWindow, "testchart-editor", "tcgen", "size.tcgen.w"),
        (LUT3DWindow, "3DLUT-maker", "lut3dframe", "size.lut3dframe.w"),
        (SynthICCWindow, "synthprofile", "synthiccframe", "size.synthiccframe.w"),
        (ScriptingClientWindow, "scripting-client", "scripting", "size.scripting.w"),
        (LogWindow, "log-window", "info", "size.info.w"),
    )
]


@pytest.fixture(scope="session")
def qapp():
    config.initcfg()
    lang.init()
    lang.update_defaults()
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _isolated_config(qapp, monkeypatch, tmp_path):
    """Write the config files to a temporary folder and restore all options."""
    config.initcfg()
    saved = dict(config.CFG.items(configparser.DEFAULTSECT))
    monkeypatch.setattr(config, "CONFIG_HOME", str(tmp_path))
    for option in saved:
        if option.startswith(("position.", "size.")):
            setcfg(option, None)
    monkeypatch.setattr(ScriptingClientWindow, "get_scripting_hosts", lambda self: [])
    monkeypatch.setattr(ScriptingClientWindow, "_save_history", lambda self: None)
    yield
    for option in dict(config.CFG.items(configparser.DEFAULTSECT)):
        if option not in saved:
            config.CFG.remove_option(configparser.DEFAULTSECT, option)
    for option, value in saved.items():
        config.CFG.set(configparser.DEFAULTSECT, option, value)


def _stored(module=None):
    """Return the options in a config file, as the next start reads them."""
    name = f"{config.APPBASENAME}-{module}" if module else config.APPBASENAME
    parser = configparser.RawConfigParser()
    parser.optionxform = str
    parser.read(pathlib.Path(config.CONFIG_HOME, f"{name}.ini"), encoding="utf-8")
    return dict(parser["Default"]) if parser.has_section("Default") else {}


def _move_and_close(window):
    """Move and resize a window, close it, and return its geometry."""
    window.show()
    window.move(37, 41)
    # Smaller than the default sizes and the 800x800 offscreen display
    window.resize(700, 600)
    geometry = window.x(), window.y(), window.width(), window.height()
    window.close()
    return geometry


@pytest.mark.parametrize("cls,module,position,width,height", WINDOWS)
def test_geometry_is_restored_by_the_next_start(cls, module, position, width, height):
    geometry = _move_and_close(cls())

    stored = _stored(module)
    options = (f"{position}.x", f"{position}.y", width, height)
    assert tuple(int(stored[option]) for option in options) == geometry
    # Start again with only what is in the file
    for option in options:
        setcfg(option, None)
    for option in options:
        setcfg(option, stored[option])
    window = cls()
    window.show()
    assert (window.x(), window.y(), window.width(), window.height()) == geometry
    window.close()


@pytest.mark.parametrize("cls,module,position,width,height", WINDOWS)
def test_geometry_is_saved_when_opened_from_the_main_window(
    qapp, monkeypatch, cls, module, position, width, height
):
    """The main window doesn't read the file of the standalone tool."""
    monkeypatch.setattr(qapp, "top_window", object(), raising=False)

    geometry = _move_and_close(cls())

    stored = _stored()
    options = (f"{position}.x", f"{position}.y", width, height)
    assert tuple(int(stored[option]) for option in options) == geometry


def test_standalone_tool_does_not_write_the_main_config(qapp, monkeypatch):
    window = CurveViewerWindow()
    monkeypatch.setattr(qapp, "top_window", window, raising=False)

    _move_and_close(window)

    assert _stored("curve-viewer")
    assert not _stored()


@pytest.fixture
def base_window(qapp):
    window = BaseWindow(name="info")
    window.resize(300, 200)
    yield window
    window.close()


def test_position_off_screen_is_not_restored(base_window):
    """The display the window was on may be disconnected."""
    base_window.move(5, 6)
    setcfg("position.info.x", 20000)
    setcfg("position.info.y", 20000)

    assert not base_window.restore_position()

    assert (base_window.x(), base_window.y()) == (5, 6)


def test_size_is_limited_to_the_screen(base_window):
    """The size may have been stored on a larger display."""
    setcfg("size.info.w", 20000)
    setcfg("size.info.h", 20000)

    base_window.restore_geometry()

    available = QApplication.primaryScreen().availableSize()
    assert base_window.size() == available


@pytest.mark.parametrize("state", ("isMinimized", "isMaximized", "isFullScreen"))
@pytest.mark.parametrize("cls", (LogWindow, ProfileInfoWindow))
def test_geometry_is_not_saved_in_other_window_states(monkeypatch, cls, state):
    window = cls()
    before = dict(config.CFG.items(configparser.DEFAULTSECT))
    window.move(5, 6)
    window.resize(window.width() - 10, window.height() - 20)
    monkeypatch.setattr(window, state, lambda: True)

    window.save_geometry()

    assert dict(config.CFG.items(configparser.DEFAULTSECT)) == before
