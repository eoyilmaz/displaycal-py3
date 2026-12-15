"""Qt "ArgyllCMS not found" prompt.

Qt port of :func:`DisplayCAL.argyll.set_argyll_bin`, the wx chooser that
offers to download ArgyllCMS, browse for it or use the Homebrew install, plus
its directory picker. :class:`~DisplayCAL.ui.main_window.MainWindow` builds
its own prompt from :func:`ask_missing_argyll_action` and
:func:`choose_argyll_bin_dir` (its "Download" runs the in-app download);
:func:`prompt_missing_argyll` is what
:func:`~DisplayCAL.argyll.check_set_argyll_bin` shows when no main window is
running, for example in a standalone tool.
"""

from __future__ import annotations

import os

from qtpy.QtCore import QUrl
from qtpy.QtGui import QDesktopServices
from qtpy.QtWidgets import QApplication, QMessageBox, QWidget

from DisplayCAL import localization as lang
from DisplayCAL.argyll import (
    check_argyll_bin,
    get_argyll_util,
    get_homebrew_argyll_bin,
)
from DisplayCAL.argyll_names import ALTNAMES as ARGYLL_ALTNAMES
from DisplayCAL.argyll_names import NAMES as ARGYLL_NAMES
from DisplayCAL.argyll_names import OPTIONAL as ARGYLL_OPTIONAL
from DisplayCAL.config import EXE_EXT, get_verified_path, getcfg, setcfg, writecfg
from DisplayCAL.meta import NAME as APPNAME
from DisplayCAL.ui import file_dialog, message_box

DOWNLOAD = "download"
BROWSE = "browse"
HOMEBREW = "homebrew"


def ask_missing_argyll_action(parent: QWidget | None) -> None | str:
    """Ask the user how to get ArgyllCMS.

    Choosing the Homebrew install configures ``argyll.dir`` right away.

    Args:
        parent (QWidget | None): The parent of the message box.

    Returns:
        None | str: :data:`DOWNLOAD`, :data:`BROWSE` or :data:`HOMEBREW`, or
            None if the user cancelled.
    """
    box = QMessageBox(parent)
    box.setWindowTitle(APPNAME)
    box.setIcon(QMessageBox.Warning)
    box.setText(lang.getstr("dialog.argyll.notfound.choice"))
    download_button = box.addButton(lang.getstr("download"), QMessageBox.AcceptRole)
    browse_button = box.addButton(lang.getstr("browse"), QMessageBox.ActionRole)
    brew_argyll_bin = get_homebrew_argyll_bin()
    homebrew_button = None
    if brew_argyll_bin:
        homebrew_button = box.addButton(
            lang.getstr("argyll.use_homebrew", brew_argyll_bin),
            QMessageBox.ActionRole,
        )
    box.addButton(lang.getstr("cancel"), QMessageBox.RejectRole)
    message_box.exec_box(box)
    clicked = box.clickedButton()
    if clicked is download_button:
        return DOWNLOAD
    if clicked is browse_button:
        return BROWSE
    if homebrew_button is not None and clicked is homebrew_button:
        setcfg("argyll.dir", brew_argyll_bin)
        writecfg()
        return HOMEBREW
    return None


def choose_argyll_bin_dir(parent: QWidget | None) -> bool:
    """Let the user pick the ArgyllCMS executables directory.

    Qt port of the directory-picker half of
    :func:`DisplayCAL.argyll.set_argyll_bin`: an invalid choice shows the
    missing executables and asks again.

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

    Used by :func:`~DisplayCAL.argyll.check_set_argyll_bin` when no
    :class:`~DisplayCAL.ui.main_window.MainWindow` registered its own prompt.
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
