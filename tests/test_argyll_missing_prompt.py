"""check_set_argyll_bin() never opens the wx dialogs inside a Qt application.

The Qt UI calls argyll.check_set_argyll_bin() from 22 places (calibrate,
profile, 3D LUT, testchart editor, ...). When Argyll was missing it opened
the wx dialogs of argyll.set_argyll_bin(), creating a wx.App inside the Qt
application; wx and Qt in one process crash with an access violation on
Windows (seen in the test suite on 2026-11-11).
"""

import gc
import os
import threading

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

pytest.importorskip("qtpy")

from DisplayCAL import argyll, config  # noqa: E402
from DisplayCAL import localization as lang  # noqa: E402
from DisplayCAL.ui import argyll_prompt  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    """Provide a singleton offscreen QApplication for the test session."""
    from qtpy.QtWidgets import QApplication

    config.initcfg()
    lang.init()
    app = QApplication.instance() or QApplication([])
    yield app


class FakeApp:
    """Stands for the running QApplication."""


@pytest.fixture
def argyll_missing(monkeypatch):
    """Argyll is not found until a prompt "installs" it, Qt is running."""
    state = {"found": False, "wx_dialog": 0, "fallback": 0}
    monkeypatch.setattr(argyll, "check_argyll_bin", lambda paths=None: state["found"])

    def wx_set_argyll_bin(*args, **kwargs):
        state["wx_dialog"] += 1
        return False

    def fallback_prompt():
        state["fallback"] += 1

    monkeypatch.setattr(argyll, "set_argyll_bin", wx_set_argyll_bin)
    monkeypatch.setattr(argyll_prompt, "prompt_missing_argyll", fallback_prompt)
    monkeypatch.setattr(argyll, "running_qt_application", FakeApp)
    monkeypatch.setattr(argyll, "is_gui_thread", lambda app: True)
    yield state
    argyll.set_missing_argyll_prompt(None)


class Window:
    def __init__(self, state):
        self.state = state
        self.prompts = 0

    def prompt(self):
        self.prompts += 1
        self.state["found"] = True


def test_registered_prompt_is_used_when_running_qt(argyll_missing):
    window = Window(argyll_missing)
    argyll.set_missing_argyll_prompt(window.prompt)

    assert argyll.check_set_argyll_bin() is True
    assert window.prompts == 1
    assert argyll_missing["wx_dialog"] == 0
    assert argyll_missing["fallback"] == 0


def test_result_is_false_when_the_prompt_was_cancelled(argyll_missing):
    cancelled = []
    argyll.set_missing_argyll_prompt(lambda: cancelled.append(True))

    assert argyll.check_set_argyll_bin() is False
    assert cancelled == [True]
    assert argyll_missing["wx_dialog"] == 0


def test_wx_dialog_is_kept_without_a_qt_application(argyll_missing, monkeypatch):
    monkeypatch.setattr(argyll, "running_qt_application", lambda: None)
    window = Window(argyll_missing)
    argyll.set_missing_argyll_prompt(window.prompt)

    assert argyll.check_set_argyll_bin() is False
    assert window.prompts == 0
    assert argyll_missing["wx_dialog"] == 1


def test_ui_toolkit_setting_switched_to_wx_still_uses_qt(argyll_missing, monkeypatch):
    """Unticking "Use Qt user interface" without restarting keeps Qt running."""
    monkeypatch.setattr(config, "get_ui_toolkit", lambda: "wx")
    window = Window(argyll_missing)
    argyll.set_missing_argyll_prompt(window.prompt)

    assert argyll.check_set_argyll_bin() is True
    assert window.prompts == 1
    assert argyll_missing["wx_dialog"] == 0


def test_closed_window_falls_back_to_the_standalone_qt_prompt(argyll_missing):
    window = Window(argyll_missing)
    argyll.set_missing_argyll_prompt(window.prompt)
    del window
    gc.collect()

    assert argyll.check_set_argyll_bin() is False
    assert argyll_missing["fallback"] == 1
    assert argyll_missing["wx_dialog"] == 0


def test_without_main_window_the_standalone_qt_prompt_is_used(argyll_missing):
    assert argyll.check_set_argyll_bin() is False
    assert argyll_missing["fallback"] == 1
    assert argyll_missing["wx_dialog"] == 0


def test_no_prompt_outside_the_gui_thread(argyll_missing, monkeypatch):
    monkeypatch.setattr(argyll, "is_gui_thread", lambda app: False)
    window = Window(argyll_missing)
    argyll.set_missing_argyll_prompt(window.prompt)

    assert argyll.check_set_argyll_bin() is False
    assert window.prompts == 0
    assert argyll_missing["fallback"] == 0
    assert argyll_missing["wx_dialog"] == 0


def test_found_argyll_needs_no_prompt(argyll_missing):
    argyll_missing["found"] = True
    argyll.set_missing_argyll_prompt(lambda: pytest.fail("no prompt needed"))

    assert argyll.check_set_argyll_bin() is True


def test_running_qt_application_is_detected(qapp):
    assert argyll.running_qt_application() is qapp


def test_gui_thread_is_detected(qapp):
    assert argyll.is_gui_thread(qapp) is True
    result = []
    thread = threading.Thread(target=lambda: result.append(argyll.is_gui_thread(qapp)))
    thread.start()
    thread.join()
    assert result == [False]


# --- Standalone Qt prompt (no main window) ----------------------------------


def test_missing_argyll_dialog_accepts_on_double_click(qapp):
    dialog = argyll_prompt.MissingArgyllDialog(None, ["Download", "Browse..."])
    accepted = []
    dialog.accepted.connect(lambda: accepted.append(dialog.choices_ctrl.currentRow()))
    assert dialog.choices_ctrl.currentRow() == 0
    dialog.choices_ctrl.setCurrentRow(1)
    dialog.choices_ctrl.itemDoubleClicked.emit(dialog.choices_ctrl.item(1))
    assert accepted == [1]


def test_standalone_prompt_download_opens_the_releases_page(qapp, monkeypatch):
    monkeypatch.setattr(
        argyll_prompt, "ask_missing_argyll_action", lambda parent: "download"
    )
    urls = []
    monkeypatch.setattr(
        argyll_prompt.QDesktopServices, "openUrl", lambda url: urls.append(url)
    )
    argyll_prompt.prompt_missing_argyll()
    assert [url.toString() for url in urls] == [
        f"{config.getcfg('argyll.domain')}/releases/latest"
    ]


def test_standalone_prompt_browse_picks_a_directory(qapp, monkeypatch):
    monkeypatch.setattr(
        argyll_prompt, "ask_missing_argyll_action", lambda parent: "browse"
    )
    calls = []
    monkeypatch.setattr(
        argyll_prompt, "choose_argyll_bin_dir", lambda parent: calls.append(parent)
    )
    argyll_prompt.prompt_missing_argyll()
    assert len(calls) == 1


def test_standalone_prompt_cancel_does_nothing(qapp, monkeypatch):
    monkeypatch.setattr(argyll_prompt, "ask_missing_argyll_action", lambda parent: None)
    monkeypatch.setattr(
        argyll_prompt, "choose_argyll_bin_dir", lambda parent: pytest.fail("browse")
    )
    monkeypatch.setattr(
        argyll_prompt.QDesktopServices, "openUrl", lambda url: pytest.fail("download")
    )
    argyll_prompt.prompt_missing_argyll()


def test_choose_argyll_bin_dir_retries_after_an_invalid_directory(
    qapp, monkeypatch, tmp_path
):
    invalid = tmp_path / "invalid"
    valid = tmp_path / "Argyll"
    picks = iter([str(invalid), str(valid)])
    monkeypatch.setattr(
        argyll_prompt.file_dialog,
        "get_existing_directory",
        lambda parent, title, default_dir: next(picks),
    )
    monkeypatch.setattr(
        argyll_prompt,
        "check_argyll_bin",
        lambda paths: paths == [os.path.join(str(valid), "bin")],
    )
    monkeypatch.setattr(argyll_prompt, "get_argyll_util", lambda name, paths: None)
    errors = []
    monkeypatch.setattr(
        argyll_prompt.message_box,
        "critical",
        lambda parent, title, text: errors.append(text),
    )
    saved = {}
    monkeypatch.setattr(
        argyll_prompt, "setcfg", lambda key, value: saved.__setitem__(key, value)
    )
    monkeypatch.setattr(argyll_prompt, "writecfg", lambda: None)

    assert argyll_prompt.choose_argyll_bin_dir(None) is True
    assert len(errors) == 1
    assert errors[0].startswith(os.path.join(str(invalid), "bin"))
    assert saved == {"argyll.dir": os.path.join(str(valid), "bin")}


def test_choose_argyll_bin_dir_cancelled(qapp, monkeypatch):
    monkeypatch.setattr(
        argyll_prompt.file_dialog,
        "get_existing_directory",
        lambda parent, title, default_dir: "",
    )
    assert argyll_prompt.choose_argyll_bin_dir(None) is False
