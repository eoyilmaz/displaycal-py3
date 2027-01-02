"""check_set_argyll_bin() prompts for ArgyllCMS in the Qt application."""

import gc
import os
import threading
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

pytest.importorskip("qtpy")

from displaycal import config  # noqa: E402
from displaycal import localization as lang  # noqa: E402
from displaycal.argyll import tools as argyll  # noqa: E402
from displaycal.ui import argyll_prompt  # noqa: E402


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
    state = {"found": False, "fallback": 0}
    monkeypatch.setattr(argyll, "check_argyll_bin", lambda paths=None: state["found"])

    def fallback_prompt():
        state["fallback"] += 1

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
    assert argyll_missing["fallback"] == 0


def test_result_is_false_when_the_prompt_was_cancelled(argyll_missing):
    cancelled = []
    argyll.set_missing_argyll_prompt(lambda: cancelled.append(True))

    assert argyll.check_set_argyll_bin() is False
    assert cancelled == [True]


def test_no_prompt_without_a_qt_application(argyll_missing, monkeypatch):
    monkeypatch.setattr(argyll, "running_qt_application", lambda: None)
    window = Window(argyll_missing)
    argyll.set_missing_argyll_prompt(window.prompt)

    assert argyll.check_set_argyll_bin() is False
    assert window.prompts == 0
    assert argyll_missing["fallback"] == 0


def test_closed_window_falls_back_to_the_standalone_qt_prompt(argyll_missing):
    window = Window(argyll_missing)
    argyll.set_missing_argyll_prompt(window.prompt)
    del window
    gc.collect()

    assert argyll.check_set_argyll_bin() is False
    assert argyll_missing["fallback"] == 1


def test_without_main_window_the_standalone_qt_prompt_is_used(argyll_missing):
    assert argyll.check_set_argyll_bin() is False
    assert argyll_missing["fallback"] == 1


def test_no_prompt_outside_the_gui_thread(argyll_missing, monkeypatch):
    monkeypatch.setattr(argyll, "is_gui_thread", lambda app: False)
    window = Window(argyll_missing)
    argyll.set_missing_argyll_prompt(window.prompt)

    assert argyll.check_set_argyll_bin() is False
    assert window.prompts == 0
    assert argyll_missing["fallback"] == 0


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


# --- ArgyllCMS is too old ----------------------------------------------------

LANGUAGES = sorted(path.stem for path in Path(lang.__file__).parent.glob("data/lang/*.yaml"))


@pytest.fixture
def argyll_install(monkeypatch, tmp_path):
    """Return a function that installs a fake ArgyllCMS of the given version."""
    outputs = {}
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        output = outputs[os.path.dirname(cmd[0])]
        if isinstance(output, Exception):
            raise output
        return argyll.sp.CompletedProcess(cmd, 1, stdout=output)

    monkeypatch.setattr(argyll.sp, "run", run)

    def install(output, name="Argyll"):
        bin_dir = tmp_path / name / "bin"
        bin_dir.mkdir(parents=True)
        for tool in argyll.ARGYLL_NAMES:
            exe = bin_dir / f"{tool}{config.EXE_EXT}"
            exe.touch()
            exe.chmod(0o755)
        if isinstance(output, str):
            output = f"Lookup ICC or CAL colors, Version {output}\nAuthor: ...".encode()
        outputs[str(bin_dir)] = output
        return str(bin_dir)

    install.calls = calls
    return install


@pytest.mark.parametrize(
    "version,outdated",
    [
        ("1.9.2", True),
        ("2.3.1", True),
        ("3.1.0", True),
        ("3.2.0_beta", False),
        ("3.2.0", False),
        ("3.5.0", False),
        ("3.10.0", False),
        ("10.0.0", False),
    ],
)
def test_too_old_argyll_is_like_a_missing_one(argyll_install, version, outdated):
    paths = [argyll_install(version)]
    assert argyll.get_outdated_argyll_version(paths) == (version if outdated else None)
    assert argyll.check_argyll_bin(paths) is not outdated


@pytest.mark.parametrize(
    "output", [b"", b"Segmentation fault", OSError("exec format error")]
)
def test_argyll_of_unknown_version_is_accepted(argyll_install, output):
    paths = [argyll_install(output)]
    assert argyll.get_outdated_argyll_version(paths) is None
    assert argyll.check_argyll_bin(paths) is True


def test_missing_argyll_is_not_outdated(tmp_path):
    assert argyll.get_outdated_argyll_version([str(tmp_path)]) is None
    assert argyll.check_argyll_bin([str(tmp_path)]) is False


def test_argyll_version_is_read_once_per_executable(argyll_install):
    paths = [argyll_install("3.5.0")]
    argyll.check_argyll_bin(paths)
    argyll.check_argyll_bin(paths)
    assert len(argyll_install.calls) == 1
    # An update in the same folder is noticed
    os.utime(argyll.get_argyll_util("xicclu", paths), ns=(1, 1))
    argyll.check_argyll_bin(paths)
    assert len(argyll_install.calls) == 2


def test_installed_argyll_is_new_enough(setup_argyll):
    assert argyll.get_outdated_argyll_version([str(setup_argyll)]) is None


def test_prompt_names_the_found_and_the_needed_version(qapp, monkeypatch):
    texts = []

    def exec_(self):
        texts.extend(label.text() for label in self.findChildren(argyll_prompt.QLabel))
        return argyll_prompt.QDialog.Rejected

    monkeypatch.setattr(argyll_prompt.MissingArgyllDialog, "exec_", exec_)
    monkeypatch.setattr(argyll_prompt, "get_homebrew_argyll_bin", lambda: None)
    monkeypatch.setattr(argyll_prompt, "get_macports_argyll_bin", lambda: None)
    monkeypatch.setattr(argyll_prompt, "get_outdated_argyll_version", lambda: "3.1.0")

    assert argyll_prompt.ask_missing_argyll_action(None) is None
    message = " ".join(texts)
    assert "3.1.0" in message
    assert argyll.MIN_ARGYLL_VERSION in message


def test_choose_argyll_bin_dir_rejects_an_old_version(
    qapp, monkeypatch, argyll_install
):
    old = argyll_install("2.3.1", "old")
    new = argyll_install("3.5.0", "new")
    picks = iter([old, new])
    monkeypatch.setattr(
        argyll_prompt.file_dialog,
        "get_existing_directory",
        lambda parent, title, default_dir: next(picks),
    )
    errors = []
    monkeypatch.setattr(
        argyll_prompt.message_box,
        "critical",
        lambda parent, title, text: errors.append(text),
    )
    saved = {}
    monkeypatch.setattr(argyll_prompt, "setcfg", saved.__setitem__)
    monkeypatch.setattr(argyll_prompt, "writecfg", lambda: None)

    assert argyll_prompt.choose_argyll_bin_dir(None) is True
    assert len(errors) == 1
    assert "2.3.1" in errors[0]
    assert argyll.MIN_ARGYLL_VERSION in errors[0]
    assert saved == {"argyll.dir": new}


@pytest.mark.parametrize("lcode", LANGUAGES)
def test_outdated_texts_have_all_the_placeholders(qapp, lcode):
    for key, values in (
        ("argyll.dir.outdated", ("3.1.0", "3.2.0")),
        ("dialog.argyll.outdated.choice", ("3.1.0", "DisplayCAL", "3.2.0")),
    ):
        text = lang.getstr(key, values, lcode)
        assert all(value in text for value in values)
