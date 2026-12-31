"""Base top-level window for the Qt UI.

Successor to the essentials of :class:`DisplayCAL.wx_windows.BaseFrame`. The
huge wx base class also carried the scripting/IPC socket server and a pile of
layout workarounds; those are intentionally *not* reproduced here. The IPC
server is binding-agnostic and will move to its own mixin when a window that
needs it is ported (see ``DisplayCAL/ui/README.md``).

What this provides:

* themed window icon loading,
* optional window position and size persistence via :mod:`DisplayCAL.config`,
  matching the legacy ``position.<name>.x`` / ``position.<name>.y`` and
  ``size.<name>.w`` / ``size.<name>.h`` keys,
* a minimal File menu (with a Quit item except on macOS, where Qt moves it to
  the application menu automatically).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qtpy.QtCore import QPoint
from qtpy.QtWidgets import QApplication, QMainWindow, QWidget

from DisplayCAL import config
from DisplayCAL import localization as lang
from DisplayCAL.ui.assets import get_theme_icon
from DisplayCAL.ui.scripting import ScriptingHostMixin

if TYPE_CHECKING:
    from qtpy.QtGui import QCloseEvent


class BaseWindow(ScriptingHostMixin, QMainWindow):
    """Common base class for DisplayCAL's Qt top-level windows.

    Args:
        parent (QWidget | None): Optional parent widget.
        name (str): Object name, also used as the ``position.<name>`` config
            prefix for geometry persistence. Empty disables persistence.
        title (str): Window title.
        icon_name (str): Themed icon base name (under ``theme/icons``) for the
            window and taskbar icon.
    """

    def __init__(
        self,
        parent: QWidget | None = None,
        name: str = "",
        title: str = "",
        icon_name: str = "",
    ) -> None:
        super().__init__(parent)
        # Force explicit painting of the palette ``Window`` colour. On macOS,
        # the native style otherwise fills top-level windows with the OS's own
        # (light) window background material instead of our themed palette,
        # which is how the dark scheme ends up visibly lighter than wx's
        # actual native window background (see ``DisplayCAL.ui.theme``).
        self.setAutoFillBackground(True)
        if name:
            self.setObjectName(name)
        if title:
            self.setWindowTitle(title)
        if icon_name:
            icon = get_theme_icon(icon_name)
            if not icon.isNull():
                self.setWindowIcon(icon)
        self._config_name = name

    # -- geometry persistence ----------------------------------------------

    @property
    def _pos_prefix(self) -> str:
        """Config key prefix for this window's saved position.

        Returns:
            str: The ``position.<name>`` (or bare ``position``) config key
            prefix.
        """
        return f"position.{self._config_name}" if self._config_name else "position"

    def restore_position(self) -> bool:
        """Restore the window position from config if one is stored.

        A position that isn't on a screen any more, e.g. because the display
        was disconnected, is ignored.

        Returns:
            bool: True if a stored position was applied, False if there is none
            or if the title bar would be out of reach there.
        """
        x = config.getcfg(f"{self._pos_prefix}.x", False)
        y = config.getcfg(f"{self._pos_prefix}.y", False)
        if x is None or y is None:
            return False
        pos = QPoint(int(x), int(y))
        title_bar = pos + QPoint(self.width() // 2, 10)
        if QApplication.screenAt(title_bar) is None:
            return False
        self.move(pos)
        return True

    def _has_normal_geometry(self) -> bool:
        """Return whether the current geometry is one the user chose.

        Returns:
            bool: False while minimized, maximized or full screen.
        """
        return not (self.isMinimized() or self.isMaximized() or self.isFullScreen())

    def save_position(self) -> None:
        """Persist the current window position to config."""
        if not self._config_name or not self._has_normal_geometry():
            return
        pos = self.pos()
        config.setcfg(f"{self._pos_prefix}.x", pos.x())
        config.setcfg(f"{self._pos_prefix}.y", pos.y())

    @property
    def _size_prefix(self) -> str:
        """Config key prefix for this window's saved size.

        Returns:
            str: The ``size.<name>`` config key prefix (only meaningful when
            ``name`` was given; there is no bare ``size`` fallback, unlike
            :attr:`_pos_prefix`, since no legacy window used one).
        """
        return f"size.{self._config_name}"

    def restore_size(self) -> bool:
        """Restore the window size from config if one is stored.

        Opt-in (unlike :meth:`restore_position`, which some callers invoke
        unconditionally): subclasses that want size persistence must call
        this themselves, matching wx's per-window ``size.<name>.w``/``.h``
        usage rather than making it implicit for every window.

        Returns:
            bool: True if a stored size was applied, False otherwise.
        """
        if not self._config_name:
            return False
        width = config.getcfg(f"{self._size_prefix}.w", False)
        height = config.getcfg(f"{self._size_prefix}.h", False)
        if width is None or height is None:
            return False
        self.resize(int(width), int(height))
        return True

    def save_size(self) -> None:
        """Persist the current window size to config."""
        if not self._config_name or not self._has_normal_geometry():
            return
        size = self.size()
        config.setcfg(f"{self._size_prefix}.w", size.width())
        config.setcfg(f"{self._size_prefix}.h", size.height())

    def restore_geometry(self) -> bool:
        """Restore the stored size and position, keeping the window on screen.

        Returns:
            bool: True if a stored position was applied, False otherwise.
        """
        size_restored = self.restore_size()
        # After the size, which tells where the title bar is
        position_restored = self.restore_position()
        if not size_restored:
            return position_restored
        screen = QApplication.primaryScreen()
        if position_restored:
            title_bar = self.pos() + QPoint(self.width() // 2, 10)
            screen = QApplication.screenAt(title_bar) or screen
        if screen is not None:
            # It may have been stored on a larger screen
            self.resize(self.size().boundedTo(screen.availableSize()))
        return position_restored

    def save_geometry(self) -> None:
        """Persist the current window size and position to config."""
        self.save_size()
        self.save_position()

    def write_tool_config(self, module: str, options: tuple[str, ...]) -> None:
        """Write the config of a tool window that is being closed.

        Args:
            module (str): The config module of the standalone tool.
            options (tuple[str, ...]): Prefixes of the options to write to the
                config file of the standalone tool.
        """
        config.writecfg(module=module, options=options)
        top_window = getattr(QApplication.instance(), "top_window", None)
        if top_window not in (None, self):
            # Opened from the main window, which doesn't read the file above and
            # may have been closed already
            config.writecfg()

    # -- menu --------------------------------------------------------------

    def init_menubar(self) -> None:
        """Create a minimal File menu with a Quit action.

        Subclasses that need their own File-menu items (see
        ``MainWindow._build_file_menu``) should insert them before
        :attr:`_file_menu_end_separator`, keeping "Quit" pinned to the bottom.
        """
        self._file_menu = self.menuBar().addMenu(f"&{lang.getstr('menu.file')}")
        self._file_menu_end_separator = self._file_menu.addSeparator()
        quit_action = self._file_menu.addAction(lang.getstr("menuitem.quit"))
        quit_action.setShortcut("Ctrl+Q")
        quit_action.triggered.connect(self.close)

    # -- lifecycle ---------------------------------------------------------

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        """Persist position before closing.

        Args:
            event (QCloseEvent): The Qt close event.
        """
        self.stop_listening()
        self.save_position()
        super().closeEvent(event)
