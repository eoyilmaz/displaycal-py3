"""Conversion of the measure frame's dimensions to Argyll's units."""

from __future__ import annotations

import sys
from unittest import mock

import pytest

from displaycal.system import real_display_size_mm
from displaycal.workflow import measure_frame_dimensions
from displaycal.workflow.measure_frame_dimensions import (
    get_argyll_measureframe_dimensions,
    get_ui_to_x_scale_factor,
)


def test_get_ui_to_x_scale_factor_no_x_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The UI to X scale factor falls back to 1.0 without an X screen."""
    monkeypatch.setattr(real_display_size_mm, "get_x_screen_size", lambda: None)
    assert get_ui_to_x_scale_factor() == 1.0


def test_get_ui_to_x_scale_factor_qt(monkeypatch: pytest.MonkeyPatch) -> None:
    """In a Qt UI the union of the Qt screens is the UI screen size."""
    monkeypatch.setattr(measure_frame_dimensions.sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(
        real_display_size_mm, "get_x_screen_size", lambda: (6720, 2160, 1778, 572)
    )

    def screen(x: int, y: int, w: int, h: int) -> mock.Mock:
        rect = mock.Mock()
        rect.x.return_value, rect.y.return_value = x, y
        rect.width.return_value, rect.height.return_value = w, h
        qscreen = mock.Mock()
        qscreen.geometry.return_value = rect
        return qscreen

    qt_app = mock.Mock()
    # 1.5x scaled: 2560x1440 + 1920x1080 logical, 4480x1440 union
    qt_app.screens.return_value = [
        screen(0, 0, 2560, 1440),
        screen(2560, 0, 1920, 1080),
    ]
    monkeypatch.setattr(measure_frame_dimensions, "_get_qt_app", lambda: qt_app)
    assert get_ui_to_x_scale_factor() == 1.5


def test_get_argyll_measureframe_dimensions(monkeypatch: pytest.MonkeyPatch) -> None:
    """The measure frame scale is converted to Argyll -P units.

    With HiDPI scaling, one UI pixel spans several X screen pixels, and
    Argyll's test window base (100 mm at the X screen's density) differs from
    the measure frame's base (100 mm at the display's own density).
    """
    # X screen reports 96 DPI (XWayland), display 0 is 2560 px wide over
    # 600 mm, so the measure frame base is round(100 * 2560 / 600) = 427
    monkeypatch.setattr(
        real_display_size_mm, "get_x_screen_px_per_mm", lambda: (3.78, 3.77)
    )
    monkeypatch.setattr(
        measure_frame_dimensions, "get_ui_to_x_scale_factor", lambda: 2.0
    )
    monkeypatch.setattr(
        measure_frame_dimensions, "get_measureframe_base_size", lambda: 427
    )
    result = get_argyll_measureframe_dimensions("0.25,0.5,1.5")
    x, y, scale = [float(v) for v in result.split(",")]
    assert (x, y) == (0.25, 0.5)
    # 1.5 * 427 * 2 / 378 -- the patch is drawn at 1.5 * 427 * 2 X screen px,
    # i.e. the same size the 640 px (HiDPI-scaled) measure frame had
    assert scale == pytest.approx(1.5 * 427 * 2 / 378)


def test_get_argyll_measureframe_dimensions_without_x_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without an X screen, the scale is passed through unchanged."""
    monkeypatch.setattr(real_display_size_mm, "get_x_screen_px_per_mm", lambda: None)
    assert get_argyll_measureframe_dimensions("0.25,0.5,1.5") == "0.25,0.5,1.5"


def test_get_argyll_measureframe_dimensions_clamps_scale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The converted Argyll scale does not exceed its maximum of 50."""
    monkeypatch.setattr(
        real_display_size_mm, "get_x_screen_px_per_mm", lambda: (3.78, 3.77)
    )
    monkeypatch.setattr(
        measure_frame_dimensions, "get_measureframe_base_size", lambda: 427
    )
    monkeypatch.setattr(
        measure_frame_dimensions, "get_ui_to_x_scale_factor", lambda: 2.0
    )
    result = get_argyll_measureframe_dimensions("0.25,0.5,40")
    assert result == "0.25,0.5,50.0"


@pytest.mark.parametrize("px_per_mm", [(3.78, 3.77), None])
def test_get_argyll_measureframe_dimensions_fullscreen_unconverted(
    monkeypatch: pytest.MonkeyPatch, px_per_mm: None | tuple[float, float]
) -> None:
    """The fullscreen scale of 50 is passed through unconverted.

    Converted, it would shrink below 50 on a display less dense than the X
    screen.
    """
    monkeypatch.setattr(
        real_display_size_mm, "get_x_screen_px_per_mm", lambda: px_per_mm
    )
    # 1920 px over 531 mm, less dense than the 96 DPI X screen
    monkeypatch.setattr(
        measure_frame_dimensions, "get_measureframe_base_size", lambda: 362
    )
    monkeypatch.setattr(
        measure_frame_dimensions, "get_ui_to_x_scale_factor", lambda: 1.0
    )
    assert get_argyll_measureframe_dimensions("0.5,0.5,50.0") == "0.5,0.5,50.0"
    assert get_argyll_measureframe_dimensions("0.5,0.5,60") == "0.5,0.5,50.0"


def test_get_measureframe_base_size_qt_computes_per_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In a Qt UI the base is computed for the selected display.

    On Linux the Qt measure frame runs as a subprocess, the
    ``size.measureframe`` it sets never reaches this process.
    """
    from displaycal.ui import measure_frame as qt_measure_frame

    monkeypatch.setattr(measure_frame_dimensions, "_get_qt_app", lambda: object())
    monkeypatch.setitem(measure_frame_dimensions.DEFAULTS, "size.measureframe", 300)
    monkeypatch.setattr(measure_frame_dimensions, "getcfg", lambda name: 2)
    calls = []

    def fake_size_for_display(display_index: int) -> float:
        calls.append(display_index)
        return 427.0

    monkeypatch.setattr(
        qt_measure_frame,
        "default_measureframe_size_for_display",
        fake_size_for_display,
    )
    assert measure_frame_dimensions.get_measureframe_base_size() == 427.0
    assert calls == [1]


def test_get_measureframe_base_size_without_qt_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a Qt application, the default size is the base."""
    monkeypatch.setattr(measure_frame_dimensions, "_get_qt_app", lambda: None)
    monkeypatch.setitem(measure_frame_dimensions.DEFAULTS, "size.measureframe", 300)
    assert measure_frame_dimensions.get_measureframe_base_size() == 300.0


@pytest.mark.parametrize("qtpy_imported", [False, True])
def test_get_ui_to_x_scale_factor_without_qt_app(
    monkeypatch: pytest.MonkeyPatch, qtpy_imported: bool
) -> None:
    """Without a running Qt application, there are no screens to compare with."""
    monkeypatch.setattr(measure_frame_dimensions.sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(
        real_display_size_mm, "get_x_screen_size", lambda: (5120, 2880, 1355, 762)
    )
    if qtpy_imported:
        qt_gui = mock.Mock()
        qt_gui.QGuiApplication.instance.return_value = None
        monkeypatch.setitem(sys.modules, "qtpy", mock.Mock())
        monkeypatch.setitem(sys.modules, "qtpy.QtGui", qt_gui)
    else:
        monkeypatch.delitem(sys.modules, "qtpy", raising=False)
    assert get_ui_to_x_scale_factor() == 1.0
