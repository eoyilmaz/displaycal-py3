"""Qt helpers for modules that also run without a UI.

Nothing here imports Qt unless the process already runs a ``QApplication``.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from qtpy.QtWidgets import QApplication


def running_qt_application() -> None | QApplication:
    """Return the running ``QApplication``, or None.

    Doesn't import Qt.
    """
    qt_widgets = sys.modules.get("qtpy.QtWidgets")
    if qt_widgets is None:
        return None
    return qt_widgets.QApplication.instance()


def is_gui_thread(app: QApplication) -> bool:
    """Return True if called on the GUI thread of app."""
    from qtpy.QtCore import QThread

    return QThread.currentThread() == app.thread()
