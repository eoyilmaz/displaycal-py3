"""Tests for DisplayCAL.util_os."""

import os
import pathlib
import sys

import pytest

from DisplayCAL.util_os import make_win32_compatible_long_path

PREFIX = "\\\\?\\"
UNC_PREFIX = "\\\\?\\UNC\\"
LONG_TAIL = "x" * 120 + "\\" + "y" * 140 + "\\profile.icm"


@pytest.fixture
def win32(monkeypatch):
    """Pretend to run on Windows, the function is a no-op elsewhere."""
    monkeypatch.setattr(sys, "platform", "win32")


def test_make_win32_compatible_long_path_is_noop_on_other_platforms(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    path = "C:\\" + LONG_TAIL

    assert make_win32_compatible_long_path(path) is path


def test_make_win32_compatible_long_path_long_str_path_gets_prefix(win32):
    path = "C:\\" + LONG_TAIL

    assert make_win32_compatible_long_path(path) == PREFIX + path


def test_make_win32_compatible_long_path_long_pathlike_path_gets_prefix(win32):
    path = "C:\\" + LONG_TAIL

    result = make_win32_compatible_long_path(pathlib.PureWindowsPath(path))

    assert result == PREFIX + path


def test_make_win32_compatible_long_path_long_bytes_path_gets_bytes_prefix(win32):
    path = "C:\\" + LONG_TAIL

    result = make_win32_compatible_long_path(os.fsencode(path))

    assert result == os.fsencode(PREFIX + path)


def test_make_win32_compatible_long_path_long_unc_path_gets_unc_prefix(win32):
    path = "\\\\server\\share\\" + LONG_TAIL

    result = make_win32_compatible_long_path(path)

    assert result == UNC_PREFIX + "server\\share\\" + LONG_TAIL


def test_make_win32_compatible_long_path_forward_slashes_are_normalized(win32):
    path = "C:/" + LONG_TAIL.replace("\\", "/")

    assert make_win32_compatible_long_path(path) == PREFIX + "C:\\" + LONG_TAIL


def test_make_win32_compatible_long_path_forward_slash_unc_path(win32):
    path = "//server/share/" + LONG_TAIL.replace("\\", "/")

    result = make_win32_compatible_long_path(path)

    assert result == UNC_PREFIX + "server\\share\\" + LONG_TAIL


def test_make_win32_compatible_long_path_dot_components_are_resolved(win32):
    path = "C:\\" + "x" * 120 + "\\.\\z\\..\\" + "y" * 140 + "\\profile.icm"

    assert make_win32_compatible_long_path(path) == PREFIX + "C:\\" + LONG_TAIL


def test_make_win32_compatible_long_path_length_is_checked_after_normalizing(win32):
    path = "C:\\" + "x" * 100 + "\\" + "\\".join([".."] * 100) + "\\profile.icm"

    assert make_win32_compatible_long_path(path) is path


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("C:\\short\\profile.icm", id="short"),
        pytest.param("C:/short/profile.icm", id="short forward slashes"),
        pytest.param(PREFIX + "C:\\" + LONG_TAIL, id="already prefixed"),
        pytest.param(UNC_PREFIX + "server\\share\\" + LONG_TAIL, id="prefixed UNC"),
        pytest.param("\\\\.\\" + LONG_TAIL, id="device"),
        pytest.param(LONG_TAIL, id="relative"),
        pytest.param("C:" + LONG_TAIL, id="drive-relative"),
        pytest.param("\\" + LONG_TAIL, id="rooted without drive"),
    ],
)
def test_make_win32_compatible_long_path_returns_path_unchanged(win32, path):
    assert make_win32_compatible_long_path(path) is path


def test_make_win32_compatible_long_path_short_pathlike_is_unchanged(win32):
    path = pathlib.PureWindowsPath("C:\\short\\profile.icm")

    assert make_win32_compatible_long_path(path) is path


def test_make_win32_compatible_long_path_file_descriptor_is_unchanged(win32):
    assert make_win32_compatible_long_path(3) == 3


def test_make_win32_compatible_long_path_maxpath(win32):
    path = "C:\\" + "x" * 250

    assert make_win32_compatible_long_path(path) is path
    assert make_win32_compatible_long_path(path, 247) == PREFIX + path


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_pathlib_is_file_on_long_missing_path_does_not_raise_type_error(tmp_path):
    """The call that aborted opening the main window, see #1058.

    util_os wraps os.stat() on Windows, pathlib passes Path objects to it.
    """
    # A profile path whose "²" was mis-encoded over and over, as found in a
    # DisplayCAL.ini written by 3.9.17
    name = "S2721QS #1 2024-12-16 80cdm" + "Ãƒâ€šÃ‚" * 60 + "² D6500 2.4.icm"
    path = pathlib.Path(tmp_path, name)

    try:
        assert not path.is_file()
    except OSError:
        pass  # a file name this long may be rejected, which callers handle
