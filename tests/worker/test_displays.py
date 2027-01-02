"""Tests for the displaycal.worker.displays module."""

from __future__ import annotations

import configparser
from types import SimpleNamespace

import pytest

from displaycal.config import getcfg, initcfg, setcfg
from displaycal.utils.rect import Rect
from displaycal.worker import Worker


def test_get_display_name_1():
    """Testing Worker.get_display_name() method."""
    initcfg()
    setcfg("display.number", 1)
    worker = Worker()
    result = worker.get_display_name(False, True, False)
    assert result == ""


@pytest.mark.parametrize(
    "old_value, expected",
    [
        ("2012_2", "2015_2"),
        ("2012_10", "2015_10"),
    ],
    ids=["2012_2->2015_2", "2012_10->2015_10"],
)
def test_enumerate_displays_migrates_cie2012_observer_names_for_argyll_34(
    monkeypatch, request, old_value, expected
):
    """ArgyllCMS 3.4.0 renamed the "2012_*" observers to "2015_*".

    Stored config values must be migrated automatically on first run with the new
    ArgyllCMS so they don't silently revert to the default "1931_2" observer.
    Without migration, getcfg("observer") sees "2012_2" as invalid (not in
    VALID_VALUES) and returns the default "1931_2", which means the -Q flag is never
    passed to dispcal/dispread, producing wrong calibration and measurement results
    (issue #623).
    """
    from displaycal import config as _config

    observer_keys = [
        "observer",
        "colorimeter_correction.observer",
        "colorimeter_correction.observer.reference",
    ]

    # Save existing CFG values so the test doesn't pollute global config state.
    originals = {
        k: _config.CFG.get(configparser.DEFAULTSECT, k, fallback=None)
        for k in observer_keys
    }

    def restore_cfg():
        for key, val in originals.items():
            if val is None:
                _config.CFG.remove_option(configparser.DEFAULTSECT, key)
            else:
                _config.CFG.set(configparser.DEFAULTSECT, key, val)

    request.addfinalizer(restore_cfg)

    # Preserve VALID_VALUES entries so monkeypatch restores them after the test.
    for key in observer_keys:
        monkeypatch.setitem(
            _config.VALID_VALUES, key, list(_config.VALID_VALUES.get(key, []))
        )

    # Write old-style names directly to CFG, bypassing VALID_VALUES validation,
    # to simulate a config saved with ArgyllCMS < 3.4.0.
    for key in observer_keys:
        _config.CFG.set(configparser.DEFAULTSECT, key, old_value)

    worker = Worker()
    monkeypatch.setattr("displaycal.worker.displays.check_argyll_bin", lambda: True)
    monkeypatch.setattr("displaycal.worker.displays.writecfg", lambda *a, **kw: None)

    def fake_exec_cmd(*args, **kwargs):
        worker.output = ["dispcal  - Display calibration  Version 3.4.0"]
        return True

    monkeypatch.setattr(worker, "exec_cmd", fake_exec_cmd)

    worker.enumerate_displays_and_ports(
        silent=True, check_lut_access=False, enumerate_ports=False
    )

    for key in observer_keys:
        result = getcfg(key)
        assert result == expected, (
            f"{key!r} should have been migrated from {old_value!r} "
            f"to {expected!r}, got {result!r}"
        )


@pytest.mark.parametrize("xrandr_name", [b"DP-2", "DP-2"], ids=["bytes", "str"])
def test_get_device_id_decodes_xrandr_name_fallback(
    monkeypatch: pytest.MonkeyPatch, xrandr_name: bytes | str
) -> None:
    """get_device_id() decodes bytes xrandr_name instead of producing b'...'."""
    worker = Worker()
    worker.displays = ["Monitor 1 @ 0, 0, 1920x1080"]
    worker.display_edid = [{}]
    monkeypatch.setattr("displaycal.config.is_virtual_display", lambda: False)
    monkeypatch.setattr(
        "displaycal.worker.displays.getcfg",
        lambda key: 1 if key == "display.number" else None,
    )
    # worker only imports real_display_size_mm on Linux, stub it everywhere
    monkeypatch.setattr(
        "displaycal.worker.displays.real_display_size_mm",
        SimpleNamespace(get_display=lambda n: {"xrandr_name": xrandr_name}),
    )

    assert worker.get_device_id() == "xrandr-DP-2"


@pytest.mark.parametrize(
    "rects, display_no, expected",
    [
        ([(0, 0, 1920, 1080)], 1, True),
        ([(0, 0, 1920, 1080)], 2, False),
        ([(0, 0, 1920, 1080), (1920, 0, 1920, 1080)], 2, True),
        # Separate X screens
        ([(0, 0, 1920, 1080), (0, 0, 1920, 1080)], 1, False),
        ([(0, 0, 1920, 1080), (1919, 0, 1920, 1080)], 2, False),
    ],
)
def test_check_display_conf_oy_compat(rects, display_no, expected):
    """oyranos-monitor can only be used if the displays don't overlap."""
    worker = Worker()
    worker.display_rects = [Rect(*rect) for rect in rects]
    assert worker.check_display_conf_oy_compat(display_no) is expected
