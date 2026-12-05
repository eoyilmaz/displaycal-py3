"""Tests for the Linux display profile lookup through colord."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from DisplayCAL.icc_profile.display_profile import linux


@pytest.mark.parametrize("xrandr_name", [b"DP-1", "DP-1"], ids=["bytes", "str"])
def test_colord_xrandr_name_fallback_accepts_bytes_and_str(
    monkeypatch: pytest.MonkeyPatch, xrandr_name: bytes | str
) -> None:
    """The xrandr name fallback queries ``xrandr-DP-1`` for X11 and Wayland names.

    X11 gives the name as ``bytes``, the Mutter DBus API on Wayland as ``str``.
    """
    queried = []

    def get_default_profile(device_id):
        queried.append(device_id)
        return SimpleNamespace(properties={"Filename": "/tmp/DP-1.icc"})

    monkeypatch.setattr(linux, "get_edid", lambda display_no: {})
    monkeypatch.setattr(
        "DisplayCAL.real_display_size_mm.get_display",
        lambda display_no: {"xrandr_name": xrandr_name},
    )
    monkeypatch.setattr(linux.colord, "get_default_profile", get_default_profile)

    path = linux._colord_get_display_profile(0, path_only=True)

    assert path == "/tmp/DP-1.icc"
    assert queried == ["xrandr-DP-1"]
