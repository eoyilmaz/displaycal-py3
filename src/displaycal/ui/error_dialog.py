"""Qt error dialog, the counterpart of the wx one in ``debughelpers``.

:func:`~displaycal.utils.debughelpers.show_error_dialog` uses it whenever a
``QApplication`` is running, and creates one if the Qt UI is still starting: a
``wx.App`` in the same process can crash Qt on Windows (#1141, #1144).
"""

from __future__ import annotations

from qtpy.QtCore import QObject, Qt, QTimer, Signal
from qtpy.QtWidgets import QApplication, QMessageBox, QWidget

from displaycal.meta import NAME as APPNAME
from displaycal.ui import message_box
from displaycal.utils.debughelpers import Info
from displaycal.utils.qt import is_gui_thread

#: Messages of the dialogs that are open right now
_open_messages: set[str] = set()

#: Requests from other threads, kept alive until the GUI thread handled them
_pending_requests: set[_Request] = set()


class _Request(QObject):
    """An error dialog requested by another thread, shown on the GUI thread."""

    _posted = Signal()

    def __init__(self, error: Exception | str, msg: str) -> None:
        super().__init__()
        self._error = error
        self._msg = msg
        self._posted.connect(self._show, Qt.QueuedConnection)

    def post(self, app: QApplication) -> None:
        """Hand the request over to the GUI thread, without waiting for it."""
        _pending_requests.add(self)
        self.moveToThread(app.thread())
        self._posted.emit()

    def _show(self) -> None:
        try:
            _exec_error_box(self._error, self._msg)
        finally:
            # Not right here, that could delete self while Qt still delivers
            # the event that called this
            QTimer.singleShot(0, lambda: _pending_requests.discard(self))


def show_error_dialog(
    error: Exception | str, msg: str, parent: QWidget | None = None
) -> None:
    """Show an error dialog.

    Blocks until the dialog is closed, except when called from another thread
    than the GUI thread. The GUI thread may be waiting for that thread, so the
    dialog is only posted then.

    Args:
        error (Exception | str): The error to display.
        msg (str): The full message, including the traceback if there is one.
        parent (QWidget | None): The parent of the dialog. Default is the
            active window.
    """
    app = QApplication.instance()
    if is_gui_thread(app):
        _exec_error_box(error, msg, parent)
    else:
        _Request(error, msg).post(app)


def _icon(error: Exception | str) -> QMessageBox.Icon:
    """Return the icon for error, the same as in the wx dialog."""
    if not isinstance(error, Exception) or isinstance(error, Info):
        return QMessageBox.Information
    if isinstance(error, Warning):
        return QMessageBox.Warning
    return QMessageBox.Critical


def _exec_error_box(
    error: Exception | str, msg: str, parent: QWidget | None = None
) -> None:
    """Show the message box and wait until it is closed. GUI thread only."""
    if msg in _open_messages:
        # For example a timer that keeps failing while the dialog is open.
        # handle_error() has logged it.
        return
    if not isinstance(parent, QWidget) or not parent.isVisible():
        parent = QApplication.activeModalWidget() or QApplication.activeWindow()
    text = str(error) or type(error).__name__
    box = QMessageBox(parent)
    box.setWindowTitle(APPNAME)
    box.setIcon(_icon(error))
    box.setTextFormat(Qt.PlainText)
    box.setText(text)
    if msg != str(error):
        # A long traceback would make the box taller than the screen
        box.setDetailedText(msg)
    # The main window may be hidden, closing the box must not quit the app
    box.setAttribute(Qt.WA_QuitOnClose, False)
    _open_messages.add(msg)
    try:
        message_box.exec_box(box)
    finally:
        _open_messages.discard(msg)
