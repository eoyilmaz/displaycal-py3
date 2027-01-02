"""Tests for the displaycal.worker.instruments module."""

from __future__ import annotations

import os
import sys

import pytest

from displaycal import config
from displaycal import localization as lang
from displaycal.argyll.tools import get_argyll_latest_version
from displaycal.config import getcfg, setcfg
from displaycal.utils.debughelpers import Error
from displaycal.worker import Worker


def test_worker_get_instrument_name_1():
    """Worker.get_instrument_name() is working properly."""
    worker = Worker()
    result = worker.get_instrument_name()
    expected_result = ""
    assert result == expected_result


def test_worker_get_instrument_features():
    """Worker.get_instrument_features() is working properly."""
    worker = Worker()
    result = worker.get_instrument_features()
    assert result == {}


def test_worker_instrument_supports_css_1():
    """Testing if Worker.instrument_supports_ccss is working properly"""
    worker = Worker()
    result = worker.instrument_supports_ccss()
    expected_result = None
    assert result == expected_result


@pytest.mark.parametrize("measurement_mode", ["-yo", "-ym"])
@pytest.mark.parametrize("argyll_version", [[3, 4, 1], [3, 5, 0]])
def test_check_spyder2024_measurement_mode_rejects_broken_modes(
    measurement_mode, argyll_version
):
    """OLED/Mini-LED on a Spyder 2024 is rejected with ArgyllCMS <= 3.5.0."""
    lang.init()
    worker = Worker()
    worker.argyll_version = argyll_version
    worker.argyll_version_string = ".".join(str(n) for n in argyll_version)
    result = worker.check_spyder2024_measurement_mode(
        ["-v", measurement_mode], "Spyder 2024"
    )
    assert isinstance(result, Error)
    assert worker.argyll_version_string in str(result)


@pytest.mark.parametrize(
    "instrument_name,measurement_mode,argyll_version",
    [
        ("Spyder 2024", "-ye", [3, 5, 0]),
        ("Spyder 2024", "-yl", [3, 5, 0]),
        ("Spyder 2024", "-yo", [3, 5, 1]),
        ("Spyder 2024", "-ym", [3, 6, 0]),
        ("SpyderX2", "-yo", [3, 5, 0]),
        ("i1 DisplayPro, ColorMunki Display, Spyder4", "-ym", [3, 5, 0]),
    ],
)
def test_check_spyder2024_measurement_mode_allows_other_cases(
    instrument_name, measurement_mode, argyll_version
):
    """Other modes, instruments and newer ArgyllCMS versions pass the check."""
    worker = Worker()
    worker.argyll_version = argyll_version
    result = worker.check_spyder2024_measurement_mode(
        ["-v", measurement_mode], instrument_name
    )
    assert result is None


def test_check_spyder2024_measurement_mode_without_mode_arg():
    """No ``-y`` argument (e.g. ambient measurement) passes the check."""
    worker = Worker()
    worker.argyll_version = [3, 5, 0]
    assert worker.check_spyder2024_measurement_mode(["-v", "-a"], "Spyder 2024") is None


def test_add_measurement_features_rejects_spyder2024_oled(monkeypatch):
    """add_measurement_features() returns the Spyder 2024 OLED error."""
    worker = Worker()
    worker.argyll_version = [3, 5, 0]
    worker.argyll_version_string = "3.5.0"
    monkeypatch.setattr(worker, "get_instrument_name", lambda: "Spyder 2024")
    measurement_mode = getcfg("measurement_mode")
    setcfg("measurement_mode", "o")
    try:
        result = worker.add_measurement_features(["-v"], display=False)
    finally:
        setcfg("measurement_mode", measurement_mode)
    assert isinstance(result, Error)


@pytest.mark.parametrize(
    "native_wayland, expected",
    [(False, "-P0.1,0.9,4.711"), (True, "-P0.5,0.5,4.711")],
)
def test_add_measurement_features_measureframe(monkeypatch, native_wayland, expected):
    """The measure frame position is passed on unless the UI is native Wayland.

    On native Wayland only the user's scale is kept and the patch is centered.
    The stored scale is converted to Argyll ``-P`` units either way.
    """
    worker = Worker()
    worker.argyll_version = [3, 5, 0]
    worker.argyll_version_string = "3.5.0"
    monkeypatch.setattr(worker, "get_instrument_name", lambda: "i1 DisplayPro")
    monkeypatch.setattr(config, "get_display_name", lambda *args: "Monitor 1")
    monkeypatch.setattr(config, "is_ui_native_wayland", lambda: native_wayland)

    def fake_convert(dimensions_measureframe):
        x, y, _scale = dimensions_measureframe.split(",")
        return f"{x},{y},4.711"

    monkeypatch.setattr(
        "displaycal.worker.instruments.get_argyll_measureframe_dimensions", fake_convert
    )
    measureframe = getcfg("dimensions.measureframe")
    setcfg("dimensions.measureframe", "0.1,0.9,2.5")
    args = ["-v"]
    try:
        result = worker.add_measurement_features(args, display=True)
    finally:
        setcfg("dimensions.measureframe", measureframe)
    assert result is True
    assert expected in args


def test_add_measurement_features_chromecast_skips_measureframe_conversion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Chromecast sizing is percentage-based and must not use X-pixel units."""
    worker = Worker()
    worker.argyll_version = [3, 5, 0]
    worker.argyll_version_string = "3.5.0"
    monkeypatch.setattr(worker, "get_instrument_name", lambda: "i1 DisplayPro")
    monkeypatch.setattr(config, "get_display_name", lambda *args: "Monitor 1")
    monkeypatch.setattr(config, "is_ui_native_wayland", lambda: False)
    monkeypatch.setattr(
        config, "get_measureframe_dimensions", lambda dimensions, percent: "0.5,0.5,2.0"
    )
    monkeypatch.setattr(
        "displaycal.worker.instruments.get_argyll_measureframe_dimensions",
        lambda dimensions: pytest.fail("Chromecast dimensions must not be converted"),
    )
    args = ["-v", "-dcc"]
    assert worker.add_measurement_features(args, display=True) is True
    assert "-P0.5,0.5,2.0" in args


@pytest.mark.skipif(
    os.getenv("GITHUB_ACTIONS") == "true" and sys.platform == "linux",
    reason="Not working properly on GitHub on Linux machines.",
)
def test_get_technology_strings_returns_dict(setup_argyll):
    """Test get_technology_strings() returns a dict."""
    worker = Worker()
    result = worker.get_technology_strings()
    assert isinstance(result, dict)


def test_get_technology_strings_without_argyll(monkeypatch):
    """Test get_technology_strings() if ArgyllCMS isn't installed."""
    monkeypatch.setattr("displaycal.worker.instruments.get_argyll_util", lambda name: None)
    assert Worker().get_technology_strings() == {}


@pytest.mark.skipif(
    os.getenv("GITHUB_ACTIONS") == "true" and sys.platform in ("linux", "win32"),
    reason="Not working properly on GitHub on Linux and Windows machines: the "
    "real (unmocked) get_argyll_version_string() subprocess call doesn't "
    "reliably report a version on hosted CI runners, same underlying issue as "
    "test_get_argyll_version_string_returns_a_proper_value's unconditional skip.",
)
def test_get_technology_strings_with_argyll_returns_expected_data(setup_argyll):
    """Test get_technology_strings() returns a dict with correct data."""
    get_argyll_latest_version.cache_clear()
    worker = Worker()
    assert worker.argyll_version != [0, 0, 0]
    result = worker.get_technology_strings()
    expected = {
        "c": "CRT",
        "m": "Plasma",
        "l": "LCD",
        "1": "LCD CCFL",
        "2": "LCD CCFL IPS",
        "3": "LCD CCFL PVA",
        "4": "LCD CCFL TFT",
        "L": "LCD CCFL Wide Gamut",
        "5": "LCD CCFL Wide Gamut IPS",
        "6": "LCD CCFL Wide Gamut PVA",
        "7": "LCD CCFL Wide Gamut TFT",
        "e": "LCD White LED",
        "8": "LCD White LED IPS",
        "9": "LCD White LED PVA",
        "d": "LCD White LED TFT",
        "b": "LCD RGB LED",
        "f": "LCD RGB LED IPS",
        "g": "LCD RGB LED PVA",
        "j": "LCD RGB LED TFT",
        "h": "LCD RG Phosphor",
        "k": "LCD RG Phosphor IPS",
        "n": "LCD RG Phosphor PVA",
        "q": "LCD RG Phosphor TFT",
        "r": "LCD PFS Phosphor",
        "s": "LCD PFS Phosphor IPS",
        "t": "LCD PFS Phosphor PVA",
        "v": "LCD PFS Phosphor TFT",
        "i": "LCD GB-R Phosphor",
        "x": "LCD GB-R Phosphor IPS",
        "y": "LCD GB-R Phosphor PVA",
        "z": "LCD GB-R Phosphor TFT",
        "o": "LED OLED",
        "a": "LED AMOLED",
        "w": "LED WOLED",
        "p": "DLP Projector",
        "A": "DLP Projector RGB Filter Wheel",
        "B": "DLP Projector RGBW Filter Wheel",
        "C": "DLP Projector RGBCMY Filter Wheel",
        "u": "Unknown",
    }
    assert result == expected


def test_get_technology_strings_parses_ccxxmake_output(monkeypatch):
    """Technology parser should extract -t entries from ccxxmake output."""
    worker = Worker()
    worker.argyll_version = [3, 5, 0]

    def patched_exec_cmd(*args, **kwargs):
        worker.output = [
            "-t c CRT",
            "-t q LCD PFS Phosphor TFT",
            "-t o LED OLED",
            "-Y ignored option section",
        ]
        return True

    monkeypatch.setattr(worker, "exec_cmd", patched_exec_cmd)
    result = worker.get_technology_strings()
    assert result == {
        "c": "CRT",
        "q": "LCD PFS Phosphor TFT",
        "o": "LED OLED",
    }
