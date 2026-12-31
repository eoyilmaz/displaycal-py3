"""Qt "ArgyllCMS not found" prompt, also shown if the found version is too old.

Qt port of :func:`displaycal.argyll.tools.set_argyll_bin`, the wx chooser that
offers to download ArgyllCMS, browse for it or use the Homebrew or MacPorts
install, plus its directory picker.
:class:`~displaycal.ui.main_window.MainWindow` builds its own prompt from
:func:`ask_missing_argyll_action` and :func:`choose_argyll_bin_dir` (its
"Download" runs the in-app download);
:func:`prompt_missing_argyll` is what
:func:`~displaycal.argyll.tools.check_set_argyll_bin` shows when no main window is
running, for example in a standalone tool.
"""

from __future__ import annotations

import os

from qtpy.QtCore import Qt, QUrl
from qtpy.QtGui import QDesktopServices
from qtpy.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QVBoxLayout,
    QWidget,
)

from displaycal import localization as lang
from displaycal.argyll.names import ALTNAMES as ARGYLL_ALTNAMES
from displaycal.argyll.names import NAMES as ARGYLL_NAMES
from displaycal.argyll.names import OPTIONAL as ARGYLL_OPTIONAL
from displaycal.argyll.tools import (
    MIN_ARGYLL_VERSION,
    check_argyll_bin,
    get_argyll_util,
    get_homebrew_argyll_bin,
    get_macports_argyll_bin,
    get_outdated_argyll_version,
)
from displaycal.config import EXE_EXT, get_verified_path, getcfg, setcfg, writecfg
from displaycal.meta import NAME as APPNAME
from displaycal.ui import file_dialog, message_box
from displaycal.ui.assets import get_theme_pixmap

DOWNLOAD = "download"
BROWSE = "browse"
HOMEBREW = "homebrew"
MACPORTS = "macports"


class MissingArgyllDialog(QDialog):
    """List the ways to get ArgyllCMS, like wx's ``SingleChoiceDialog``.

    A list and not a button per choice: the labels of the package manager
    installs hold a path, which made for a very wide row of buttons.

    Args:
        parent (QWidget | None): The parent of the dialog.
        labels (list[str]): The choices, the first one is preselected.
        outdated_version (None | str): The version of the found ArgyllCMS if
            it's too old, None if there is none.
    """

    def __init__(
        self,
        parent: QWidget | None,
        labels: list[str],
        outdated_version: None | str = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(APPNAME)
        icon = QLabel()
        icon.setPixmap(get_theme_pixmap(32, "dialog-warning"))
        if outdated_version:
            text = lang.getstr(
                "dialog.argyll.outdated.choice",
                (outdated_version, APPNAME, MIN_ARGYLL_VERSION),
            )
        else:
            text = lang.getstr("dialog.argyll.notfound.choice")
        message = QLabel(text)
        message.setWordWrap(True)
        message.setMinimumWidth(400)
        self.choices_ctrl = QListWidget()
        self.choices_ctrl.addItems(labels)
        self.choices_ctrl.setCurrentRow(0)
        # Room for every choice, without empty rows below them
        self.choices_ctrl.setFixedHeight(
            self.choices_ctrl.sizeHintForRow(0) * len(labels)
            + 2 * self.choices_ctrl.frameWidth()
            + 4
        )
        # Not a lambda: it would keep the dialog alive in a reference cycle, and
        # PySide can crash if such a dialog is still around when Python exits
        self.choices_ctrl.itemDoubleClicked.connect(self.accept)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText(lang.getstr("ok"))
        buttons.button(QDialogButtonBox.Cancel).setText(lang.getstr("cancel"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        content = QVBoxLayout()
        content.setSpacing(12)
        content.addWidget(message)
        content.addWidget(self.choices_ctrl)
        content.addWidget(buttons)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(16)
        layout.addWidget(icon, 0, Qt.AlignTop)
        layout.addLayout(content, 1)
        self.choices_ctrl.setFocus()


def ask_missing_argyll_action(parent: QWidget | None) -> None | str:
    """Ask the user how to get ArgyllCMS.

    Choosing the Homebrew or MacPorts install configures ``argyll.dir`` right away.

    Args:
        parent (QWidget | None): The parent of the dialog.

    Returns:
        None | str: :data:`DOWNLOAD`, :data:`BROWSE`, :data:`HOMEBREW` or
            :data:`MACPORTS`, or None if the user cancelled.
    """
    choices = [
        (DOWNLOAD, lang.getstr("download"), None),
        (BROWSE, lang.getstr("browse"), None),
    ]
    if bin_dir := get_homebrew_argyll_bin():
        choices.append((HOMEBREW, lang.getstr("argyll.use_homebrew", bin_dir), bin_dir))
    if bin_dir := get_macports_argyll_bin():
        choices.append((MACPORTS, lang.getstr("argyll.use_macports", bin_dir), bin_dir))
    dialog = MissingArgyllDialog(
        parent, [label for _, label, _ in choices], get_outdated_argyll_version()
    )
    if dialog.exec_() != QDialog.Accepted:
        return None
    action, _label, bin_dir = choices[dialog.choices_ctrl.currentRow()]
    if bin_dir:
        setcfg("argyll.dir", bin_dir)
        writecfg()
    return action


def choose_argyll_bin_dir(parent: QWidget | None) -> bool:
    """Let the user pick the ArgyllCMS executables directory.

    Qt port of the directory-picker half of
    :func:`displaycal.argyll.tools.set_argyll_bin`: an invalid choice shows the
    missing executables, or the version if it's too old, and asks again.

    Args:
        parent (QWidget | None): The parent of the dialogs.

    Returns:
        bool: True if ``argyll.dir`` was set, False if the user cancelled.
    """
    default_dir = os.path.join(*get_verified_path("argyll.dir"))
    while True:
        path = file_dialog.get_existing_directory(
            parent, lang.getstr("dialog.set_argyll_bin"), default_dir
        )
        if not path:
            return False
        path = path.rstrip(os.path.sep)
        if os.path.basename(path) != "bin":
            path = os.path.join(path, "bin")
        if check_argyll_bin([path]):
            setcfg("argyll.dir", path)
            writecfg()
            return True
        if version := get_outdated_argyll_version([path]):
            message = lang.getstr("argyll.dir.outdated", (version, MIN_ARGYLL_VERSION))
            message_box.critical(parent, APPNAME, f"{path}\n\n{message}")
            default_dir = path
            continue
        missing = [
            f" {lang.getstr('or')} ".join(
                altname + EXE_EXT
                for altname in ARGYLL_ALTNAMES.get(name, [])
                if "argyll" not in altname
            )
            for name in ARGYLL_NAMES
            if not get_argyll_util(name, [path]) and name not in ARGYLL_OPTIONAL
        ]
        message_box.critical(
            parent,
            APPNAME,
            f"{path}\n\n{lang.getstr('argyll.dir.invalid', ', '.join(missing))}",
        )
        default_dir = path


def prompt_missing_argyll() -> None:
    """Show the "ArgyllCMS not found" prompt without a main window.

    Used by :func:`~displaycal.argyll.tools.check_set_argyll_bin` when no
    :class:`~displaycal.ui.main_window.MainWindow` registered its own prompt.
    The in-app download needs the main window's worker and progress
    handling, so "Download" opens the ArgyllCMS releases page in the browser
    instead.
    """
    parent = QApplication.activeWindow()
    action = ask_missing_argyll_action(parent)
    if action == DOWNLOAD:
        QDesktopServices.openUrl(QUrl(f"{getcfg('argyll.domain')}/releases/latest"))
    elif action == BROWSE:
        choose_argyll_bin_dir(parent)
