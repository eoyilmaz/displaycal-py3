"""Tests for the Linux display profile lookup."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from displaycal.icc_profile import ICCProfile
from displaycal.icc_profile.display_profile import linux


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
        "displaycal.system.real_display_size_mm.get_display",
        lambda display_no: {"xrandr_name": xrandr_name},
    )
    monkeypatch.setattr(linux.colord, "get_default_profile", get_default_profile)

    path = linux._colord_get_display_profile(0, path_only=True)

    assert path == "/tmp/DP-1.icc"
    assert queried == ["xrandr-DP-1"]


def test_x_root_window_profile_uses_display_env(
    monkeypatch: pytest.MonkeyPatch, data_files
) -> None:
    """The ``_ICC_PROFILE`` atom is read from the root window of ``DISPLAY``.

    The display name from dispwin is a description like ``Monitor 1, Output
    DP-2``, which isn't an X display name.
    """
    path = data_files["vcgt_cm_test_yellowish_blueish.icc"]
    calls = []

    class FakeXDisplay:
        def __init__(self, name):
            calls.append(name)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def intern_atom(self, atom_name):
            calls.append(atom_name)
            return 1

        def root_window(self, screen_no=0):
            return 2

        def get_window_property(self, window, atom_id):
            calls.append((window, atom_id))
            return list(path.read_bytes())

    monkeypatch.setenv("DISPLAY", ":1.0")
    monkeypatch.setattr(linux.colord, "which", lambda executable: None)
    monkeypatch.setattr(
        "displaycal.system.real_display_size_mm.get_display",
        lambda display_no: {"name": b"Monitor 1, Output DP-2"},
    )
    monkeypatch.setattr(linux, "xrandr", SimpleNamespace(XDisplay=FakeXDisplay))

    profile = linux.get_display_profile_linux(0)

    assert calls == [":1.0", b"_ICC_PROFILE", (2, 1)]
    assert profile.getDescription() == ICCProfile(path).getDescription()


def _patch_lookup(monkeypatch: pytest.MonkeyPatch, error: Exception) -> list[str]:
    """Let the first device ID fail with ``error``, return the queried IDs."""
    queried = []
    device_ids = iter(["first", "second"])

    def get_default_profile(device_id):
        queried.append(device_id)
        if device_id == "first":
            raise error
        return SimpleNamespace(properties={"Filename": "/tmp/second.icc"})

    monkeypatch.setattr(linux, "get_edid", lambda display_no: {"monitor_name": "x"})
    monkeypatch.setattr(
        linux.colord,
        "device_id_from_edid",
        lambda *args, **kwargs: next(device_ids, None),
    )
    monkeypatch.setattr(linux.colord, "get_default_profile", get_default_profile)
    return queried


def test_colord_lookup_tries_next_device_id_if_not_found(
    monkeypatch: pytest.MonkeyPatch, recwarn: pytest.WarningsRecorder
) -> None:
    """A device ID unknown to colord is skipped without a warning."""
    queried = _patch_lookup(monkeypatch, linux.colord.CDObjectNotFoundError("unknown"))

    path = linux._colord_get_display_profile(0, path_only=True)

    assert path == "/tmp/second.icc"
    assert queried == ["first", "second"]
    assert not recwarn.list


def test_colord_lookup_warns_if_query_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """Other query errors, e.g. colord not running, are not hidden."""
    queried = _patch_lookup(monkeypatch, linux.colord.CDObjectQueryError("no reply"))

    with pytest.warns(Warning, match="no reply"):
        assert linux._colord_get_display_profile(0, path_only=True) is None

    assert queried == ["first"]
