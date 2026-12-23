"""Tests for issue #1186: don't fix associations while Advanced Color is active."""

from types import SimpleNamespace

import pytest

from DisplayCAL import profile_loader

OUTPUT = r"\\.\DISPLAY1"
FIRST = r"\Registry\Machine\System\Class\{guid}\0001"
ACTIVE = r"\Registry\Machine\System\Class\{guid}\0002"


class FakeWindows:
    """The SDR and Advanced Color profiles of an output with two child devices."""

    def __init__(self):
        # None means the state can't be determined
        self.advanced_color = False
        self.sdr = {FIRST: "first.icc", ACTIVE: "active.icc"}
        self.ac = {ACTIVE: "hdr.icc"}
        self.fix_enabled = 1
        self.calls = []

    def get_display_profile(self, path_only=True, devicekey=None):
        # Only the output of the active device can be resolved, so the first
        # one always reports its SDR profile
        if self.advanced_color and devicekey == ACTIVE:
            return self.ac[devicekey]
        return self.sdr[devicekey]

    def set_display_profile(self, profile, devicekey=None):
        self.calls.append(("set", profile, devicekey))
        self.sdr[devicekey] = profile

    def unset_display_profile(self, profile, devicekey=None):
        self.calls.append(("unset", profile, devicekey))


@pytest.fixture
def windows(monkeypatch):
    fake = FakeWindows()
    devices = [
        SimpleNamespace(
            DeviceKey=key, DeviceID=key, DeviceName=key, DeviceString=key, StateFlags=0
        )
        for key in (FIRST, ACTIVE)
    ]
    for name, value in {
        "get_display_devices": lambda output: devices,
        "get_active_display_device": lambda output, devices=None: devices[1],
        "get_display_name_edid": lambda device, moninfo=None: (device.DeviceKey, {}),
        "get_profile_desc": lambda profile: profile,
        "get_display_profile": fake.get_display_profile,
        "set_display_profile": fake.set_display_profile,
        "unset_display_profile": fake.unset_display_profile,
        "uses_advanced_color_associations": lambda output: (
            output == OUTPUT and bool(fake.advanced_color)
        ),
        "get_advanced_color_state": lambda output: (fake.advanced_color, None),
        "is_superuser": lambda: False,
        "per_user_profiles_isenabled": lambda devicekey=None: True,
        "getcfg": lambda name: fake.fix_enabled,
    }.items():
        monkeypatch.setattr(profile_loader, name, value, raising=False)
    return fake


@pytest.fixture
def loader(windows):
    loader = profile_loader.ProfileLoader.__new__(profile_loader.ProfileLoader)
    loader.monitors = [("Display", {}, {"Device": OUTPUT}, None)]
    loader.child_devices_count = {}
    loader.devices2profiles = {}
    loader._fixed_profile_associations = {}
    loader._deferred_profile_associations = set()
    return loader


def test_fix_and_reset_in_sdr_mode(loader, windows):
    """The first child device gets the active profile and is reset later."""
    loader._set_display_profiles()
    assert windows.calls == [("set", "active.icc", FIRST)]

    windows.calls.clear()
    loader._reset_display_profile_associations()
    assert windows.calls == [
        ("set", "first.icc", FIRST),
        ("unset", "active.icc", FIRST),
    ]
    assert not loader._fixed_profile_associations


def test_fix_is_deferred_in_advanced_color_mode(loader, windows):
    """Nothing is changed until the display is known to be in SDR mode."""
    windows.advanced_color = True
    loader._set_display_profiles()
    loader._process_deferred_profile_associations()
    windows.advanced_color = None
    loader._process_deferred_profile_associations()
    assert windows.calls == []

    windows.advanced_color = False
    loader._process_deferred_profile_associations()
    assert windows.calls == [("set", "active.icc", FIRST)]

    loader._process_deferred_profile_associations()
    assert len(windows.calls) == 1


def test_reset_is_deferred_and_keeps_the_original_profile(loader, windows):
    """A display change in Advanced Color mode doesn't lose the original."""
    loader._set_display_profiles()
    windows.calls.clear()

    windows.advanced_color = True
    # What a display configuration change does
    loader._reset_display_profile_associations()
    loader._set_display_profiles()
    assert windows.calls == []

    windows.advanced_color = False
    loader._reset_display_profile_associations()
    assert windows.sdr[FIRST] == "first.icc"


def test_deferred_reset_after_disabling_the_fix(loader, windows):
    """Disabling the fix in Advanced Color mode resets once back in SDR mode."""
    loader._set_display_profiles()
    windows.calls.clear()

    windows.advanced_color = True
    windows.fix_enabled = 0
    loader._reset_display_profile_associations()
    assert windows.calls == []

    windows.advanced_color = False
    loader._process_deferred_profile_associations()
    assert windows.calls == [
        ("set", "first.icc", FIRST),
        ("unset", "active.icc", FIRST),
    ]
    assert not loader._deferred_profile_associations


def test_deferred_fix_is_dropped_after_disabling_the_fix(loader, windows):
    """A pending fix isn't applied, or checked forever, if disabled meanwhile."""
    windows.advanced_color = True
    loader._set_display_profiles()
    assert loader._deferred_profile_associations

    windows.fix_enabled = 0
    windows.advanced_color = False
    loader._process_deferred_profile_associations()
    assert windows.calls == []
    assert not loader._deferred_profile_associations


def test_dry_run_changes_nothing(loader, windows):
    """The confirmation dialog's dry run neither fixes nor defers."""
    for windows.advanced_color in (False, True):
        loader._set_display_profiles(dry_run=True)
    assert windows.calls == []
    assert not loader._deferred_profile_associations


def test_failed_reset_is_kept_for_the_next_attempt(loader, windows, monkeypatch):
    """The original profile isn't forgotten if Windows refuses the reset."""
    loader._set_display_profiles()

    def refuse(profile, devicekey=None):
        raise OSError("Access denied")

    with monkeypatch.context() as context:
        context.setattr(profile_loader, "set_display_profile", refuse)
        loader._reset_display_profile_associations()
    loader._reset_display_profile_associations()
    assert windows.sdr[FIRST] == "first.icc"
