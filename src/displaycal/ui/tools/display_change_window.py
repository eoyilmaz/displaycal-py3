r"""Hidden native window that listens for display changes (Windows only).

The Qt counterpart of ``wx.EVT_DISPLAY_CHANGED``, which wx sends when a top
level window gets ``WM_DISPLAYCHANGE``. Qt has no complete equivalent:

* The ``QGuiApplication``/``QScreen`` signals come from comparing the screens
  by device name (``\\.\DISPLAY1``), so replacing a display with another one
  on the same output and with the same geometry doesn't emit any of them.
* A native event filter doesn't see the message. Windows sends it to top level
  windows, and the only ones the profile loader has are internal to Qt (the
  tray icon's message window and the screen change observer), which don't pass
  it on to event filters.
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

from qtpy.QtCore import QTimer

if TYPE_CHECKING:
    from collections.abc import Callable

WM_DISPLAYCHANGE = 0x007E

#: Windows can send several messages for a single change (e.g. one per
#: display), so wait until none arrived for this long
DEBOUNCE_MS = 250


class DisplayChangeWindow:
    """A never shown top level window that reports ``WM_DISPLAYCHANGE``.

    It has to be a real top level window, message-only windows
    (``HWND_MESSAGE``) don't get broadcast messages. Create and destroy it on
    the GUI thread: Windows delivers the messages of a window to the thread
    that created it, and Qt's event loop dispatches them there.

    Args:
        callback (Callable[[], object]): Called on the GUI thread, once per
            burst of messages.
    """

    CLASS_NAME = "DisplayCALDisplayChangeWindow"

    def __init__(self, callback: Callable[[], object]) -> None:
        import win32api
        import win32gui

        self._timer = QTimer()
        self._timer.setSingleShot(True)
        self._timer.setInterval(DEBOUNCE_MS)
        self._timer.timeout.connect(callback)

        window_class = win32gui.WNDCLASS()
        self._hinstance = window_class.hInstance = win32api.GetModuleHandle(None)
        window_class.lpszClassName = self.CLASS_NAME
        window_class.lpfnWndProc = {WM_DISPLAYCHANGE: self._on_display_change}
        win32gui.RegisterClass(window_class)
        self.hwnd = win32gui.CreateWindow(
            self.CLASS_NAME, self.CLASS_NAME, 0, 0, 0, 0, 0, 0, 0, self._hinstance, None
        )

    def _on_display_change(
        self, _hwnd: int, _message: int, _wparam: int, _lparam: int
    ) -> int:
        """Handle ``WM_DISPLAYCHANGE``, (re)starting the debounce timer.

        Returns:
            int: 0, the message has been handled.
        """
        self._timer.start()
        return 0

    def destroy(self) -> None:
        """Destroy the window and drop a pending callback."""
        import win32gui

        self._timer.stop()
        # The window is already gone if something external closed it
        with contextlib.suppress(win32gui.error):
            win32gui.DestroyWindow(self.hwnd)
        with contextlib.suppress(win32gui.error):
            win32gui.UnregisterClass(self.CLASS_NAME, self._hinstance)
