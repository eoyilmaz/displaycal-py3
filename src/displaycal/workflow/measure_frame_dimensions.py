"""Conversion of the measure frame's dimensions to the ones Argyll expects."""

from __future__ import annotations

import os
import sys
import warnings
from typing import TYPE_CHECKING

from displaycal.config import DEFAULTS, getcfg

if TYPE_CHECKING:
    from qtpy.QtGui import QGuiApplication

try:
    from displaycal.system import real_display_size_mm
except ImportError as exception:
    real_display_size_mm = None
    warnings.warn(str(exception), Warning, stacklevel=2)


def _get_qt_app() -> QGuiApplication | None:
    """Return the running Qt application, or None if there is none.

    Returns:
        QGuiApplication | None: The application, or None.
    """
    if "qtpy" not in sys.modules:
        return None
    from qtpy.QtGui import QGuiApplication

    return QGuiApplication.instance()


def _get_ui_screen_size() -> tuple[int, int] | None:
    """Return the size of the union of all screens, in UI (logical) pixels.

    Returns:
        tuple[int, int] | None: Width and height, or None if there is no
        running UI to ask.
    """
    qt_app = _get_qt_app()
    if qt_app is None:
        return None
    rects = [screen.geometry() for screen in qt_app.screens()]
    if not rects:
        return None
    left = min(rect.x() for rect in rects)
    top = min(rect.y() for rect in rects)
    right = max(rect.x() + rect.width() for rect in rects)
    bottom = max(rect.y() + rect.height() for rect in rects)
    return right - left, bottom - top


def get_ui_to_x_scale_factor() -> float:
    """Return how many X screen pixels one UI (logical) pixel spans.

    UI toolkits size top-level windows in logical pixels, which the desktop
    scales up (HiDPI / fractional scaling) before they reach the X screen,
    while Argyll's X11 test window is sized in raw X screen pixels. The ratio
    of the X screen's pixel size to the UI screen size converts between the
    two.

    Returns:
        float: X screen pixels per UI pixel, or 1.0 if it cannot be
        determined (macOS, Windows, or no X display or running UI).
    """
    if sys.platform in ("darwin", "win32") or not os.getenv("DISPLAY"):
        # UI pixels map 1:1 to screen pixels
        return 1.0
    x_screen = (
        real_display_size_mm.get_x_screen_size() if real_display_size_mm else None
    )
    if not x_screen or not x_screen[0]:
        return 1.0
    ui_screen = _get_ui_screen_size()
    if not ui_screen or not (ui_screen[0] and ui_screen[1]):
        return 1.0
    # Match the axis of the larger density, like
    # default_measureframe_size_for_display()
    return max(x_screen[0] / ui_screen[0], x_screen[1] / ui_screen[1])


def get_measureframe_base_size() -> float:
    """Return the size the measure frame's scale is relative to, in UI pixels.

    That is 100 mm at the measured display's density. The measure frame
    computes it per screen; on Linux it runs as a subprocess, so the value it
    stores in ``DEFAULTS["size.measureframe"]`` is not available here and is
    computed the same way instead. Without a running Qt application there are
    no screens to ask, so the default is used as is.

    Returns:
        float: The measure frame's default (scale 1.0) edge length.
    """
    if _get_qt_app() is not None:
        from displaycal.ui.measure_frame import default_measureframe_size_for_display

        return default_measureframe_size_for_display(getcfg("display.number") - 1)
    return float(DEFAULTS["size.measureframe"])


def get_argyll_measureframe_dimensions(dimensions_measureframe: str) -> str:
    """Convert measure frame dimensions to the scale units Argyll expects.

    The scale stored in ``dimensions.measureframe`` is relative to the
    measure frame's own default size (100 x 100 mm according to the measured
    display's density, in UI pixels), while Argyll's X11 test window is sized
    from the X screen's density in raw X screen pixels, which can differ from
    the display's density (XWayland reports 96 DPI) and from the UI pixel
    size (HiDPI scaling). Convert the scale so the test window is drawn at
    the same size the measure frame had; the relative position is passed
    through unchanged as it is unit-independent. The fullscreen scale of 50
    (Argyll's maximum) is passed through unconverted.

    Args:
        dimensions_measureframe (str): The measure frame dimensions as
            ``"x,y,scale"`` with x and y in the range 0.0...1.0.

    Returns:
        str: The dimensions as ``"x,y,scale"`` with the scale in Argyll
        ``-P`` units.
    """
    x, y, scale = [float(v) for v in dimensions_measureframe.split(",")]
    if scale >= 50.0:
        # Fullscreen
        scale = 50.0
    elif real_display_size_mm and (
        px_per_mm := real_display_size_mm.get_x_screen_px_per_mm()
    ):
        base_argyll = 100.0 * max(px_per_mm)
        scale = min(
            scale
            * get_measureframe_base_size()
            * get_ui_to_x_scale_factor()
            / base_argyll,
            50.0,
        )
    return ",".join(str(n) for n in (x, y, scale))
