"""Tests for the X11/XRandR ctypes interface."""

from __future__ import annotations

from ctypes import c_ubyte
from types import SimpleNamespace

import pytest

try:
    from displaycal.system.linux import xrandr
except ImportError:
    pytest.skip("requires libX11 and libXrandr", allow_module_level=True)


@pytest.mark.parametrize(
    "library, function, method",
    [
        ("libx11", "XGetWindowProperty", "get_window_property"),
        ("libxrandr", "XRRGetOutputProperty", "get_output_property"),
    ],
)
@pytest.mark.parametrize(
    "data, length, expected, free_count",
    [
        (b"\x00\x7f\x80\xff", 4, [0, 127, 128, 255], 1),
        # Xlib also allocates a buffer for an empty property
        (b"\x00", 0, None, 1),
        # The property doesn't exist
        (None, 0, None, 0),
    ],
    ids=["data", "empty", "missing"],
)
def test_property_data_is_freed(
    monkeypatch: pytest.MonkeyPatch,
    library: str,
    function: str,
    method: str,
    data: bytes | None,
    length: int,
    expected: list[int] | None,
    free_count: int,
) -> None:
    """The data allocated by Xlib is copied and then freed exactly once."""
    freed = []
    buffer = (c_ubyte * len(data)).from_buffer_copy(data) if data else None

    def get_property(*args) -> int:
        ret_len, _, atomv = args[-3:]
        ret_len.value = length
        if buffer is not None:
            atomv.contents = c_ubyte.from_buffer(buffer)
        return 0

    monkeypatch.setattr(xrandr, "libxrandr", SimpleNamespace())
    monkeypatch.setattr(xrandr, "libx11", SimpleNamespace(XFree=freed.append))
    setattr(getattr(xrandr, library), function, get_property)
    display = xrandr.XDisplay(":0")
    display.display = None

    assert getattr(display, method)(1, 2) == expected
    assert len(freed) == free_count
