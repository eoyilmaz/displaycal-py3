"""Toast-style popup shown next to the tray, Qt port of wx ``TaskBarNotification``.

The Qt apply-profiles daemon shows its status (reload count, the profile of
each display, "calibration loading disabled" and so on) in this popup on
Windows, the same way the wx daemon does, instead of a native balloon:
``QSystemTrayIcon.showMessage()`` becomes a Windows toast, which can't be
dismissed again by a second click, is silenced by Focus Assist and lands in
the notification center instead of next to the tray.
"""

from __future__ import annotations

from qtpy.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QPoint,
    QPropertyAnimation,
    QRect,
    Qt,
    QTimer,
    Signal,
)
from qtpy.QtGui import QCursor, QGuiApplication, QIcon, QMouseEvent, QPixmap
from qtpy.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from DisplayCAL import config

#: How long the popup stays up, in milliseconds (same as wx)
TIMEOUT_MS = 6250

#: Fade in/out duration, in milliseconds
FADE_MS = 200

#: Distance from the screen's work area edges, in pixels (same as wx)
MARGIN = 12

_STYLESHEET = """
#TrayNotificationBorder {
    background-color: #484848;
}
#TrayNotificationPanel {
    background-color: #1F1F1F;
}
#TrayNotificationTitle {
    color: #FFFFFF;
    font-weight: bold;
}
#TrayNotificationText {
    color: #A5A5A5;
}
#TrayNotificationClose {
    background-color: transparent;
    border: none;
}
"""


class TrayNotification(QWidget):
    """A frameless popup in the style of a Windows 10 toast notification.

    It fades in next to the tray, fades out after :data:`TIMEOUT_MS` or when
    clicked, then emits :attr:`dismissed`. It never takes the keyboard focus.

    Args:
        icon (QPixmap | None): Shown left of the text.
        title (str): Bold first line.
        text (str): The message, may span several lines.
        anchor (QRect | None): The tray icon's screen geometry, if known.
            Picks the screen, and the corner when the task bar auto-hides.
        timeout (int): Milliseconds before it fades out by itself, 0 for
            never.
    """

    #: Emitted once it has faded out.
    dismissed = Signal()

    def __init__(
        self,
        icon: QPixmap | None,
        title: str,
        text: str,
        anchor: QRect | None = None,
        timeout: int = TIMEOUT_MS,
    ) -> None:
        super().__init__(
            None,
            Qt.Tool
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.WindowDoesNotAcceptFocus,
        )
        self.setObjectName("TrayNotification")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        # Closing it must not quit the daemon, which has no other window
        self.setAttribute(Qt.WA_QuitOnClose, False)
        self.setStyleSheet(_STYLESHEET)

        border = QFrame(self)
        border.setObjectName("TrayNotificationBorder")
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(border)
        border_layout = QHBoxLayout(border)
        border_layout.setContentsMargins(1, 1, 1, 1)

        panel = QFrame(border)
        panel.setObjectName("TrayNotificationPanel")
        border_layout.addWidget(panel)
        row = QHBoxLayout(panel)
        row.setContentsMargins(MARGIN, MARGIN, MARGIN, MARGIN)
        row.setSpacing(MARGIN)

        if icon is not None and not icon.isNull():
            icon_label = QLabel(panel)
            icon_label.setPixmap(icon)
            row.addWidget(icon_label, 0, Qt.AlignTop)

        column = QVBoxLayout()
        column.setSpacing(0)
        self.title_label = QLabel(title, panel)
        self.title_label.setObjectName("TrayNotificationTitle")
        column.addWidget(self.title_label)
        self.text_label = QLabel(text, panel)
        self.text_label.setObjectName("TrayNotificationText")
        self.text_label.setTextFormat(Qt.PlainText)
        column.addWidget(self.text_label)
        row.addLayout(column, 1)

        self.close_button = QToolButton(panel)
        self.close_button.setObjectName("TrayNotificationClose")
        self.close_button.setFocusPolicy(Qt.NoFocus)
        close_icon = config.get_data_path("theme/x-2px-12x12-999.png")
        if close_icon:
            self.close_button.setIcon(QIcon(close_icon))
        self.close_button.clicked.connect(self.fade_out)
        row.addWidget(self.close_button, 0, Qt.AlignTop)

        self._fading_out = False
        self._animation = QPropertyAnimation(self, b"windowOpacity", self)
        self._animation.setDuration(FADE_MS)
        self._animation.setEasingCurve(QEasingCurve.InOutQuad)
        self._animation.finished.connect(self._on_animation_finished)

        self._timeout_timer = QTimer(self)
        self._timeout_timer.setSingleShot(True)
        self._timeout_timer.timeout.connect(self.fade_out)

        self.adjustSize()
        self.move(self._position(anchor))
        self.setWindowOpacity(0.0)
        self.show()
        self._fade(1.0)
        if timeout:
            self._timeout_timer.start(timeout)

    def _position(self, anchor: QRect | None) -> QPoint:
        """Find the top left corner that puts the popup next to the tray.

        Same rules as wx: the side of the work area the task bar takes away
        tells where the tray is. With an auto-hiding task bar the work area
        is the whole screen, so the tray icon (or the mouse) position decides.

        Args:
            anchor (QRect | None): The tray icon's screen geometry, if known.

        Returns:
            QPoint: The popup's position.
        """
        if anchor is not None and anchor.isValid() and not anchor.isEmpty():
            point = anchor.center()
        else:
            point = QCursor.pos()
        screen = QGuiApplication.screenAt(point) or QGuiApplication.primaryScreen()
        geometry = screen.geometry()
        area = screen.availableGeometry()
        if area.left() > geometry.left():
            left = True
            top = False
        elif area.width() < geometry.width():
            left = False
            top = False
        elif area.top() > geometry.top():
            left = False
            top = True
        elif area.height() < geometry.height():
            left = False
            top = False
        else:
            left = point.x() < geometry.center().x()
            top = not left and point.y() < geometry.center().y()
        size = self.size()
        x = area.left() + MARGIN if left else area.right() - size.width() - MARGIN
        y = area.top() + MARGIN if top else area.bottom() - size.height() - MARGIN
        return QPoint(x, y)

    def _fade(self, opacity: float) -> None:
        """Animate the window opacity from where it is now to ``opacity``.

        Args:
            opacity (float): The target opacity.
        """
        self._animation.stop()
        self._animation.setStartValue(self.windowOpacity())
        self._animation.setEndValue(opacity)
        self._animation.start()

    def fade_out(self) -> None:
        """Fade out, then hide and emit :attr:`dismissed`."""
        if self._fading_out:
            return
        self._fading_out = True
        self._timeout_timer.stop()
        self._fade(0.0)

    @property
    def fading_out(self) -> bool:
        """bool: Whether it is fading out or already gone."""
        return self._fading_out

    def _on_animation_finished(self) -> None:
        """Hide once faded out."""
        if (
            self._fading_out
            and self._animation.state() == QAbstractAnimation.State.Stopped
        ):
            self.hide()
            self.dismissed.emit()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        """Fade out on any click, like wx.

        Args:
            event (QMouseEvent): The mouse event.
        """
        self.fade_out()
        event.accept()
