"""Tests for the displaycal.pattern_generators.control module."""

from __future__ import annotations

import pytest

from displaycal import config
from displaycal.config import getcfg, setcfg
from displaycal.pattern_generators.control import get_pattern_geometry
from displaycal.worker import Worker


@pytest.mark.parametrize("native_wayland", [False, True])
def test_get_pattern_geometry_position(monkeypatch, native_wayland):
    """The pattern is only forced to the center on native Wayland."""
    monkeypatch.setattr(config, "get_display_name", lambda *args: "Monitor 1")
    monkeypatch.setattr(config, "is_ui_native_wayland", lambda: native_wayland)
    measureframe = getcfg("dimensions.measureframe")
    setcfg("dimensions.measureframe", "0,0,1.0")
    try:
        x, y, _w, _h, _size = get_pattern_geometry()
    finally:
        setcfg("dimensions.measureframe", measureframe)
    assert (x > 0 and y > 0) is native_wayland


def test_patterngenerator_send_waits_for_pattern_window(monkeypatch):
    """The RGB color goes to show_pattern(), and is waited for."""
    worker = Worker()
    monkeypatch.setattr(Worker, "_use_patternwindow", True)
    shown = []

    def show_pattern(rgb):
        shown.append(rgb)
        assert worker._patterngenerator_wait is True
        worker.pattern_shown()

    worker.show_pattern = show_pattern
    worker.patterngenerator_send((0.25, 0.5, 0.75))
    assert shown == [(0.25, 0.5, 0.75)]
    assert worker._patterngenerator_wait is False


def test_patterngenerator_send_without_pattern_window_returns(monkeypatch):
    """Without anything to show the color it must not wait forever."""
    worker = Worker()
    monkeypatch.setattr(Worker, "_use_patternwindow", True)
    worker._patterngenerator_wait = False
    worker.patterngenerator_send((0.25, 0.5, 0.75))
    assert worker._patterngenerator_wait is False
