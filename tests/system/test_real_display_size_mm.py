from __future__ import annotations

import sys
from unittest import mock

import pytest
from _pytest.monkeypatch import MonkeyPatch

from displaycal import config
from displaycal.argyll import tools as argyll
from displaycal.dev.mocks import check_call
from displaycal.system import linux, real_display_size_mm
from tests.data.display_data import DisplayData

try:
    from tests.data.fake_dbus import FakeDBusObject
except ImportError:
    pass


@pytest.fixture(scope="function")
def patch_subprocess_on_rdsmm(monkeypatch, patch_subprocess):
    """Patch displaycal.system.real_display_size_mm.subprocess to return whatever we want."""
    monkeypatch.setattr("displaycal.system.real_display_size_mm.subprocess", patch_subprocess)
    yield patch_subprocess


def test_real_display_size_mm(clear_displays):
    """Test real_display_size_mm() function."""
    with (
        check_call(
            real_display_size_mm,
            "_enumerate_displays",
            DisplayData.enumerate_displays(),
        ),
        check_call(config, "getcfg", DisplayData.CFG_DATA, call_count=2),
    ):
        display_size = real_display_size_mm.real_display_size_mm(0)
    assert display_size != (0, 0)
    assert display_size[0] > 1
    assert display_size[1] > 1


def test_xrandr_output_x_id_1(clear_displays):
    """Test GetXRandROutputXID() function."""
    with (
        check_call(
            real_display_size_mm,
            "_enumerate_displays",
            DisplayData.enumerate_displays(),
        ),
        check_call(config, "getcfg", DisplayData.CFG_DATA, call_count=2),
    ):
        result = real_display_size_mm.get_xrandr_output_xid(0)
    assert result != 0


def test_enumerate_displays(clear_displays):
    """Test enumerate_displays() function."""
    with check_call(
        real_display_size_mm, "_enumerate_displays", DisplayData.enumerate_displays()
    ):
        result = real_display_size_mm.enumerate_displays()
    assert result[0]["description"] != ""
    assert result[0]["edid"] != ""
    assert result[0]["icc_profile_atom_id"] != ""
    assert result[0]["icc_profile_output_atom_id"] != ""
    assert result[0]["name"] != ""
    assert result[0]["output"] != ""
    assert result[0]["pos"] != ""
    assert result[0]["ramdac_screen"] != ""
    assert result[0]["screen"] != ""
    assert result[0]["size"] != ""
    assert isinstance(result[0]["size"][0], int)
    assert isinstance(result[0]["size"][1], int)
    assert result[0]["size_mm"] != ""
    assert isinstance(result[0]["size_mm"][0], int)
    assert isinstance(result[0]["size_mm"][1], int)
    assert result[0]["x11_screen"] != ""
    # assert result[0]["xrandr_name"] != ""
    assert real_display_size_mm._displays is not None


def test__enumerate_displays_dispwin_path_is_none(monkeypatch, clear_displays):
    """_enumerate_displays() dispwin path is None returns empty list."""
    monkeypatch.setattr(
        "displaycal.system.real_display_size_mm.argyll.get_argyll_util", lambda x: None
    )
    result = real_display_size_mm._enumerate_displays()
    assert result == []


def test__enumerate_displays_uses_argyll_dispwin(
    patch_subprocess_on_rdsmm, patch_argyll_util
):
    """_enumerate_displays() uses dispwin."""
    PatchedSubprocess = patch_subprocess_on_rdsmm
    PatchedSubprocess.output["dispwin-v-d0"] = DisplayData.DISPWIN_OUTPUT_1
    PatchedArgyll = patch_argyll_util
    assert PatchedSubprocess.passed_args == []
    assert PatchedSubprocess.passed_kwargs == {}
    result = real_display_size_mm._enumerate_displays()
    # assert result == DisplayData.DISPWIN_OUTPUT_1
    assert PatchedSubprocess.passed_args != []
    assert "dispwin" in PatchedSubprocess.passed_args[0][0]
    assert PatchedSubprocess.passed_args[0][1] == "-v"
    assert PatchedSubprocess.passed_args[0][2] == "-d0"


def test__enumerate_displays_uses_argyll_dispwin_output_1(
    clear_displays, patch_subprocess_on_rdsmm, patch_argyll_util
):
    """_enumerate_displays() uses dispwin."""
    patch_subprocess_on_rdsmm.output["dispwin-v-d0"] = DisplayData.DISPWIN_OUTPUT_1
    result = real_display_size_mm._enumerate_displays()
    assert isinstance(result, list)
    assert len(result) == 1
    assert (
        result[0]["description"]
        == b"Built-in Retina Display, at 0, 0, width 1728, height 1117 (Primary Display)"
    )
    assert result[0]["name"] == b"Built-in Retina Display"
    assert result[0]["size"] == (1728, 1117)
    assert result[0]["pos"] == (0, 0)


def test__enumerate_displays_uses_argyll_dispwin_output_2(
    patch_subprocess_on_rdsmm, patch_argyll_util
):
    """_enumerate_displays() uses dispwin."""
    patch_subprocess_on_rdsmm.output["dispwin-v-d0"] = DisplayData.DISPWIN_OUTPUT_2
    result = real_display_size_mm._enumerate_displays()
    assert isinstance(result, list)
    assert len(result) == 2
    assert (
        result[0]["description"]
        == b"Built-in Retina Display, at 0, 0, width 1728, height 1117 (Primary Display)"
    )
    assert result[0]["name"] == b"Built-in Retina Display"
    assert result[0]["size"] == (1728, 1117)
    assert result[0]["pos"] == (0, 0)
    assert (
        result[1]["description"]
        == b"DELL U2720Q, at 1728, -575, width 3008, height 1692"
    )
    assert result[1]["name"] == b"DELL U2720Q"
    assert result[1]["size"] == (3008, 1692)
    assert result[1]["pos"] == (1728, -575)


def test__enumerate_displays_uses_argyll_dispwin_output_6(
    patch_subprocess_on_rdsmm, patch_argyll_util
):
    """_enumerate_displays() uses dispwin."""
    patch_subprocess_on_rdsmm.output["dispwin-v-d0"] = DisplayData.DISPWIN_OUTPUT_7
    result = real_display_size_mm._enumerate_displays()
    assert isinstance(result, list)
    assert len(result) == 2
    assert (
        result[0]["description"]
        == b"Built-in Retina Display, at 0, 0, width 1728, height 1117 (Primary Display)"
    )
    assert result[0]["name"] == b"Built-in Retina Display"
    assert result[0]["size"] == (1728, 1117)
    assert result[0]["pos"] == (0, 0)
    assert (
        result[1]["description"]
        == b"DELL UP2516D, at -2560, -323, width 2560, height 1440"
    )
    assert result[1]["name"] == b"DELL UP2516D"
    assert result[1]["size"] == (2560, 1440)
    assert result[1]["pos"] == (-2560, -323)


def test__enumerate_displays_without_a_proper_dispwin_output_missing_lines(
    patch_subprocess_on_rdsmm, patch_argyll_util
):
    """_enumerate_displays() return empty list when dispwin returns no usable data."""
    patch_subprocess_on_rdsmm.output["dispwin-v-d0"] = DisplayData.DISPWIN_OUTPUT_3
    result = real_display_size_mm._enumerate_displays()
    assert isinstance(result, list)
    assert len(result) == 0


def test__enumerate_displays_with_argyll_3_1_style_output(
    patch_subprocess_on_rdsmm, patch_argyll_util
):
    """_enumerate_displays() can enumerate ArgyllCMS 3.1.0 dispwin output format."""
    from displaycal import localization as lang

    lang.init()
    patch_subprocess_on_rdsmm.output["dispwin-v-d0"] = DisplayData.DISPWIN_OUTPUT_6
    result = real_display_size_mm._enumerate_displays()
    assert result[0]["name"] == b"Monitor 1, Output Virtual-1"
    assert (
        result[0]["description"]
        == b"Monitor 1, Output Virtual-1 at 0, 0, width 1920, height 1080"
    )
    assert result[0]["size"] == (1920, 1080)
    assert result[0]["pos"] == (0, 0)


def test__enumerate_displays_without_a_proper_dispwin_output_with_partial_match(
    patch_subprocess_on_rdsmm, patch_argyll_util
):
    """_enumerate_displays() return empty list when dispwin returns no usable data."""
    from displaycal import localization as lang

    lang.init()
    patch_subprocess_on_rdsmm.output["dispwin-v-d0"] = DisplayData.DISPWIN_OUTPUT_5
    with pytest.raises(ValueError) as cm:
        result = real_display_size_mm._enumerate_displays()
    assert str(cm.value) == (
        "An internal error occurred.\n\n"
        "Error code: -1\n"
        "Error message: dispwin returns no usable data while enumerating displays."
    )


def test_get_display(clear_displays):
    """Test displaycal.system.real_display_size_mm.get_display() function."""
    with (
        check_call(
            real_display_size_mm,
            "_enumerate_displays",
            DisplayData.enumerate_displays(),
        ),
        check_call(config, "getcfg", DisplayData.CFG_DATA, call_count=2),
    ):
        display = real_display_size_mm.get_display()
    assert real_display_size_mm._displays is not None
    assert isinstance(display, dict)


@pytest.mark.parametrize(
    "display_no", [-1, len(DisplayData.CFG_DATA("displays"))]
)
def test_get_display_out_of_bounds_returns_none(
    clear_displays, display_no: int
) -> None:
    """get_display() returns None for negative or len(displays) indices."""
    with (
        check_call(
            real_display_size_mm,
            "_enumerate_displays",
            DisplayData.enumerate_displays(),
        ),
        check_call(config, "getcfg", DisplayData.CFG_DATA, call_count=2),
    ):
        assert real_display_size_mm.get_display(display_no) is None


def test_get_x_display(clear_displays):
    """Test displaycal.system.real_display_size_mm.get_x_display() function."""
    with (
        check_call(
            real_display_size_mm,
            "_enumerate_displays",
            DisplayData.enumerate_displays(),
        ),
        check_call(config, "getcfg", DisplayData.CFG_DATA, call_count=2),
    ):
        display = real_display_size_mm.get_x_display(0)
    assert isinstance(display, tuple)
    assert len(display) == 3


@pytest.mark.parametrize(
    "function",
    (
        real_display_size_mm.get_x_icc_profile_atom_id,
        real_display_size_mm.get_x_icc_profile_output_atom_id,
    ),
)
def test_get_x_icc_profile_atom_id(clear_displays, function) -> None:
    """Test displaycal.system.real_display_size_mm.get_x_icc_profile_atom_id() function."""
    with (
        check_call(
            real_display_size_mm,
            "_enumerate_displays",
            DisplayData.enumerate_displays(),
        ),
        check_call(config, "getcfg", DisplayData.CFG_DATA, call_count=2),
    ):
        result = function(0)
    assert result is not None
    assert isinstance(result, int)


@pytest.mark.skipif("fake_dbus" not in sys.modules, reason="requires the DBus library")
def test_get_wayland_display(monkeypatch: MonkeyPatch) -> None:
    """Test if wayland display is returned."""
    with mock.patch.object(real_display_size_mm, "DBusObject", new=FakeDBusObject):
        display = real_display_size_mm.get_wayland_display(0, 0, 0, 0)
    assert display["xrandr_name"] == "DP-2"
    assert display["size_mm"] == (597, 336)


def test_get_dispwin_output_dispwin_path_is_none_returns_empty_bytes(
    clear_displays, monkeypatch
):
    """get_dispwin_output() argyll.get_argyll_util("dispwin") returns None."""

    def patched_get_argyll_util(*args):
        return None

    monkeypatch.setattr(
        "displaycal.system.real_display_size_mm.argyll.get_argyll_util",
        patched_get_argyll_util,
    )
    assert real_display_size_mm.get_dispwin_output() == b""


@pytest.mark.parametrize(
    "dispwin_data_file_name",
    [
        "dispwin_output_1.txt",
        "dispwin_output_2.txt",
        "dispwin_output_3.txt",
        "dispwin_output_4.txt",
    ],
)
def test_get_dispwin_output_returns_dispwin_output_as_bytes(
    clear_displays, data_files, patch_subprocess_on_rdsmm, dispwin_data_file_name
):
    """get_dispwin_output() returns bytes."""
    # patch dispwin
    with open(data_files[dispwin_data_file_name], "rb") as dispwin_data_file:
        dispwin_data = dispwin_data_file.read()
    dispwin_path = argyll.get_argyll_util("dispwin")
    patch_subprocess_on_rdsmm.output[f"{dispwin_path}-v-d0"] = dispwin_data

    result = real_display_size_mm.get_dispwin_output()
    assert isinstance(result, bytes)


@pytest.mark.parametrize(
    "platform,display", [("win32", ":0"), ("darwin", ":0"), ("linux", None)]
)
def test_get_x_screen_px_per_mm_without_x_screen(
    monkeypatch: MonkeyPatch, platform: str, display: None | str
) -> None:
    """get_x_screen_px_per_mm() returns None if there is no X screen to ask."""
    monkeypatch.setattr(real_display_size_mm.sys, "platform", platform)
    if display is None:
        monkeypatch.delenv("DISPLAY", raising=False)
    else:
        monkeypatch.setenv("DISPLAY", display)
    assert real_display_size_mm.get_x_screen_px_per_mm() is None


@pytest.mark.parametrize(
    "screen_size,expected",
    [((3840, 1200, 1016, 318), (3840 / 1016, 1200 / 318)), ((3840, 1200, 0, 0), None)],
)
def test_get_x_screen_px_per_mm(
    monkeypatch: MonkeyPatch, screen_size: tuple, expected: None | tuple
) -> None:
    """get_x_screen_px_per_mm() returns the X screen's pixels per mm."""
    monkeypatch.setattr(real_display_size_mm.sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":0.0")
    x_display = mock.MagicMock()
    x_display.__enter__.return_value.screen_size.return_value = screen_size
    # A fake xrandr module, the real one can't be imported without libX11
    xrandr = mock.MagicMock()
    xrandr.XDisplay.return_value = x_display
    monkeypatch.setitem(sys.modules, "displaycal.system.linux.xrandr", xrandr)
    monkeypatch.setattr(linux, "xrandr", xrandr, raising=False)
    assert real_display_size_mm.get_x_screen_px_per_mm() == expected
    x_display.__enter__.return_value.screen_size.assert_called_once_with(0)


@pytest.mark.parametrize(
    "platform,display", [("win32", ":0"), ("darwin", ":0"), ("linux", None)]
)
def test_get_x_screen_size_without_x_screen(
    monkeypatch: MonkeyPatch, platform: str, display: None | str
) -> None:
    """get_x_screen_size() returns None if there is no X screen to ask."""
    monkeypatch.setattr(real_display_size_mm.sys, "platform", platform)
    if display is None:
        monkeypatch.delenv("DISPLAY", raising=False)
    else:
        monkeypatch.setenv("DISPLAY", display)
    assert real_display_size_mm.get_x_screen_size() is None


@pytest.mark.parametrize(
    "screen_size,expected",
    [
        ((3840, 1200, 1016, 318), (3840, 1200, 1016, 318)),
        ((3840, 1200, 0, 0), (3840, 1200, 0, 0)),
    ],
)
def test_get_x_screen_size(
    monkeypatch: MonkeyPatch, screen_size: tuple, expected: None | tuple
) -> None:
    """get_x_screen_size() returns the X screen's size in pixels and mm."""
    monkeypatch.setattr(real_display_size_mm.sys, "platform", "linux")
    monkeypatch.setenv("DISPLAY", ":0.0")
    x_display = mock.MagicMock()
    x_display.__enter__.return_value.screen_size.return_value = screen_size
    # A fake xrandr module, the real one can't be imported without libX11
    xrandr = mock.MagicMock()
    xrandr.XDisplay.return_value = x_display
    monkeypatch.setitem(sys.modules, "displaycal.system.linux.xrandr", xrandr)
    monkeypatch.setattr(linux, "xrandr", xrandr, raising=False)
    assert real_display_size_mm.get_x_screen_size() == expected
    x_display.__enter__.return_value.screen_size.assert_called_once_with(0)
