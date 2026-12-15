"""Qt helpers for modules shared by the wx and the Qt UI.

Nothing here imports Qt unless the process already runs a ``QApplication``.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from qtpy.QtWidgets import QApplication


def running_qt_application() -> None | QApplication:
    """Return the running ``QApplication``, or None.

    Looks at the running process rather than the ``ui.toolkit`` setting, which
    the Qt UI can change before it restarts. Doesn't import Qt.
    """
    qt_widgets = sys.modules.get("qtpy.QtWidgets")
    if qt_widgets is None:
        return None
    return qt_widgets.QApplication.instance()


def is_gui_thread(app: QApplication) -> bool:
    """Return True if called on the GUI thread of app."""
    from qtpy.QtCore import QThread

    return QThread.currentThread() == app.thread()
