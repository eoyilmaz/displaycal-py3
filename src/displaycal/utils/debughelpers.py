"""Utility functions and exceptions for debugging and error handling in DisplayCAL.

It includes functionality for handling errors with optional logging and user
notifications, and printing call stacks for debugging purposes.
"""

from __future__ import annotations

import sys
import threading
import traceback
from typing import TYPE_CHECKING

from displaycal.options import DEBUG
from displaycal.utils.qt import running_qt_application
from displaycal.utils.strings import box

if TYPE_CHECKING:
    from types import TracebackType


def print_safe(text: str) -> None:
    """Print text, tolerating terminals/pipes that can't encode all of it.

    On Windows, stdout is sometimes attached to a non-UTF-8 pipe or console
    codepage (e.g. cp1252 under Git Bash or when output is redirected), which
    can't represent the box-drawing characters used by ``box()``. Falling
    back to a lossy encode/decode keeps error reporting from crashing itself.
    """
    try:
        print(text)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "ascii"
        print(text.encode(encoding, errors="replace").decode(encoding))


def handle_error(
    error: tuple[type, str, TracebackType] | Exception,
    parent: object = None,
    silent: bool = False,
    tb: bool = True,
) -> None:
    """Log an error string and show an error dialog.

    Args:
        error (tuple[type, str, TracebackType] | Exception): The error to handle,
            which can be a tuple containing the exception type, value, and
            traceback, or an Exception instance.
        parent (object): The parent window for the error dialog.
        silent (bool): If True, suppresses the dialog display.
        tb (bool): If True, includes the traceback in the error message.
    """
    traceback.print_exc()
    msg = ""
    if isinstance(error, tuple):
        # We got a tuple. Assume (etype, value, tb)
        tbstr = "".join(traceback.format_exception(*error))
        error = error[1]
    else:
        tbstr = traceback.format_exc()

    if (
        tb
        and tbstr.strip() != "None"
        and isinstance(error, Exception)
        and (
            DEBUG
            or not isinstance(error, OSError)
            or not getattr(error, "filename", None)
        )
    ):
        # Print a traceback if in debug mode, for non OS errors,
        # and for OS errors not related to files
        errstr, tbstr = (str(v) for v in (error, tbstr))
        msg = f"{errstr}\n\n{tbstr}"
        if msg.startswith(errstr):
            print_safe(box(tbstr))
        else:
            print_safe(box(msg))
    else:
        msg = str(error)
        print_safe(box(msg))

    if silent:
        return

    try:
        show_error_dialog(error, msg, parent)
    except Exception as exception:
        traceback.print_exc()
        print("Warning: handle_error():", str(exception))


def _start_qt_application() -> bool:
    """Create the Qt application if needed, for an error during the startup.

    The Qt ``main()`` functions reuse the application created here.

    Returns:
        bool: True if the application was created, False if Qt can't be
            imported, or this isn't the main thread.
    """
    if threading.current_thread() is not threading.main_thread():
        # The thread that creates the application becomes the GUI thread
        return False
    try:
        from displaycal.ui.application import Application
    except ImportError as exception:
        print("Warning - could not import Qt, no error dialog:", exception)
        return False
    Application.get_or_create()
    return True


def show_error_dialog(error: Exception, msg: str, parent: object = None) -> None:
    """Show an error dialog, if there is a Qt application or one can be created.

    Args:
        error (Exception): The error to display.
        msg (str): The message to display in the dialog.
        parent (object): The parent window for the dialog.
    """
    if running_qt_application() is None and not _start_qt_application():
        return
    from displaycal.ui.error_dialog import show_error_dialog as show_qt_dialog

    show_qt_dialog(error, msg, parent)


def print_callstack() -> None:
    """Print call stack."""
    import inspect

    stack = inspect.stack()
    indent = ""
    for _frame, filename, linenum, funcname, line, _exc in reversed(stack[1:]):
        print(indent, funcname, filename, linenum, repr("".join(line).strip()))
        indent += " "


class ResourceError(Exception):
    """Error class for resource errors."""


class Error(Exception):
    """Error class for fatal errors."""


class Info(UserWarning):
    """Info class for non-fatal errors."""


class UnloggedError(Error):
    """Error class for non-fatal errors that should not be logged."""


class UnloggedInfo(Info):
    """Info class for non-fatal errors that should not be logged."""


class UnloggedWarning(UserWarning):
    """Warning class for non-fatal errors that should not be logged."""


class DownloadError(Error):
    """Error class for download errors."""

    def __init__(self, *args) -> None:
        Error.__init__(self, *args[:-1])
        self.url = args[1]


class UntracedError(Error):
    """Error class for errors that should not be logged."""


class Warn(UserWarning):
    """Warning class for non-fatal errors."""
