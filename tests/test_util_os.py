"""Tests for displaycal.utils.os_util."""

import os
import pathlib
import subprocess as sp
import sys
import threading

import pytest

from displaycal.utils import os_util as util_os
from displaycal.utils.os_util import make_win32_compatible_long_path, waccess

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


@pytest.fixture
def no_tempfile(monkeypatch):
    """Fail if tempfile is used, it retries 10000 names on Windows, see #1060."""

    def fail(*args, **kwargs):
        raise AssertionError("waccess() must not use tempfile")

    for name in ("TemporaryFile", "NamedTemporaryFile", "mkstemp"):
        monkeypatch.setattr(util_os.tempfile, name, fail)


def test_waccess_on_folder_refusing_files_gives_up_after_one_try(
    tmp_path, monkeypatch, no_tempfile
):
    """A folder refusing new files is reported at once, see #1060."""
    calls = []
    real_open = os.open

    def refusing_open(path, flags, *args, **kwargs):
        if os.path.dirname(path) == str(tmp_path):
            calls.append(path)
            raise PermissionError(13, "Access is denied", path)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(util_os.os, "open", refusing_open)

    assert waccess(str(tmp_path), os.W_OK) is False
    assert len(calls) == 1


def test_waccess_on_writable_folder_leaves_nothing_behind(tmp_path, no_tempfile):
    """The probe file is removed again."""
    assert waccess(str(tmp_path), os.W_OK) is True
    assert list(tmp_path.iterdir()) == []


def test_waccess_on_missing_folder_is_false(tmp_path, no_tempfile):
    """A folder that doesn't exist is not writable."""
    assert waccess(str(tmp_path / "missing" / "deeper"), os.W_OK) is False


def test_waccess_probe_uses_o_temporary_when_available(tmp_path, monkeypatch):
    """On Windows the probe is deleted on close, even if removing is refused."""
    fake_o_temporary = 0x40000000
    monkeypatch.setattr(os, "O_TEMPORARY", fake_o_temporary, raising=False)
    seen_flags = []
    real_open = os.open

    def recording_open(path, flags, *args, **kwargs):
        if os.path.dirname(path) == str(tmp_path):
            seen_flags.append(flags)
            flags &= ~fake_o_temporary
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(util_os.os, "open", recording_open)

    assert waccess(str(tmp_path), os.W_OK) is True
    assert len(seen_flags) == 1
    assert seen_flags[0] & fake_o_temporary
    assert seen_flags[0] & os.O_EXCL


def test_launch_file_uses_nonblocking_xdg_open_on_linux(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, real_launch_file
) -> None:
    """launch_file() spawns xdg-open detached and reaps it in a thread."""
    report_path = str(tmp_path / "report.html")
    popen_calls: list[tuple[list[str], dict]] = []
    wait_called = threading.Event()

    class _FakeProc:
        def wait(self) -> int:
            wait_called.set()
            return 0

    def fake_popen(cmd: list[str], **kwargs) -> _FakeProc:
        popen_calls.append((cmd, kwargs))
        return _FakeProc()

    monkeypatch.setattr(util_os.sys, "platform", "linux")
    monkeypatch.setattr(util_os, "which", lambda name: "/usr/bin/xdg-open")
    monkeypatch.setattr(util_os.sp, "Popen", fake_popen)

    assert real_launch_file(report_path) == 0
    assert wait_called.wait(timeout=1)
    assert popen_calls == [
        (
            ["/usr/bin/xdg-open", report_path],
            {
                "stdin": sp.DEVNULL,
                "stdout": sp.DEVNULL,
                "stderr": sp.DEVNULL,
                "start_new_session": True,
            },
        )
    ]


def test_launch_file_returns_none_without_xdg_open(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, real_launch_file
) -> None:
    """launch_file() returns None on Linux when xdg-open is unavailable."""
    monkeypatch.setattr(util_os.sys, "platform", "linux")
    monkeypatch.setattr(util_os, "which", lambda name: None)

    assert real_launch_file(str(tmp_path / "report.html")) is None


def test_launch_file_uses_open_with_devnull_on_macos(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, real_launch_file
) -> None:
    """launch_file() runs macOS's open without piping its output."""
    report_path = str(tmp_path / "report.html")
    call_args: list[tuple[list[str], dict]] = []

    def fake_call(cmd: list[str], **kwargs) -> int:
        call_args.append((cmd, kwargs))
        return 0

    monkeypatch.setattr(util_os.sys, "platform", "darwin")
    monkeypatch.setattr(util_os.sp, "call", fake_call)

    assert real_launch_file(report_path) == 0
    assert call_args == [
        (
            ["open", report_path],
            {"stdin": sp.DEVNULL, "stdout": sp.DEVNULL, "stderr": sp.DEVNULL},
        )
    ]
