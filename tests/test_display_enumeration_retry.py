"""Tests for display enumeration retry and bounded recovery under Windows."""

import errno
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="requires Windows")
pywintypes = pytest.importorskip("pywintypes")


class FakeDisplayDevice:
    def __init__(self, name="\\\\.\\DISPLAY1\\Monitor0", flags=1):
        self.DeviceName = name
        self.DeviceString = "Generic Monitor"
        self.StateFlags = flags
        self.DeviceID = "MONITOR\\GSM5B14"
        self.DeviceKey = (
            "\\Registry\\Machine\\System\\CurrentControlSet\\Control\\Class\\0001"
        )


def test_get_display_devices_no_retry_by_default(monkeypatch):
    """get_display_devices should not retry by default (max_retries=1)."""
    from displaycal.system.windows import util as util_win

    attempts = 0

    def mock_enum(devicename, n):
        nonlocal attempts
        attempts += 1
        raise pywintypes.error(0, "EnumDisplayDevices", "No error")

    monkeypatch.setattr(util_win.win32api, "EnumDisplayDevices", mock_enum)
    monkeypatch.setattr(util_win.time, "sleep", lambda s: None)

    devices = util_win.get_display_devices("\\\\.\\DISPLAY1")
    assert devices == []
    assert attempts == 1


def test_get_display_devices_retries_regardless_of_error_code(monkeypatch):
    """get_display_devices should retry index 0 regardless of stale GetLastError."""
    from displaycal.system.windows import util as util_win

    attempts = 0
    fake_device = FakeDisplayDevice()

    def mock_enum(devicename, n):
        nonlocal attempts
        if devicename == "\\\\.\\DISPLAY1" and n == 0:
            attempts += 1
            if attempts < 3:
                # EnumDisplayDevicesW leaves GetLastError untouched; retry must
                # not depend on specific error codes like 6 or 87.
                raise pywintypes.error(12345, "EnumDisplayDevices", "Stale error")
            return fake_device
        raise pywintypes.error(0, "EnumDisplayDevices", "No more items.")

    monkeypatch.setattr(util_win.win32api, "EnumDisplayDevices", mock_enum)
    monkeypatch.setattr(util_win.time, "sleep", lambda s: None)

    devices = util_win.get_display_devices(
        "\\\\.\\DISPLAY1", max_retries=4, retry_delay=0
    )
    assert len(devices) == 1
    assert devices[0] is fake_device
    assert attempts == 3


def test_get_display_devices_exhausts_retries_gracefully(monkeypatch):
    """get_display_devices should return empty list when retries are exhausted."""
    from displaycal.system.windows import util as util_win

    attempts = 0

    def mock_enum(devicename, n):
        nonlocal attempts
        attempts += 1
        raise pywintypes.error(0, "EnumDisplayDevices", "No monitor")

    monkeypatch.setattr(util_win.win32api, "EnumDisplayDevices", mock_enum)
    monkeypatch.setattr(util_win.time, "sleep", lambda s: None)

    devices = util_win.get_display_devices(
        "\\\\.\\DISPLAY1", max_retries=3, retry_delay=0
    )
    assert devices == []
    assert attempts == 3


def test_get_first_display_device_retries_and_succeeds(monkeypatch):
    """get_first_display_device should retry when max_retries > 1."""
    from displaycal.system.windows import util as util_win

    attempts = 0
    fake_device = FakeDisplayDevice()

    def mock_enum(devicename, n):
        nonlocal attempts
        attempts += 1
        if attempts < 2:
            raise pywintypes.error(0, "EnumDisplayDevices", "Transient failure")
        return fake_device

    monkeypatch.setattr(util_win.win32api, "EnumDisplayDevices", mock_enum)
    monkeypatch.setattr(util_win.time, "sleep", lambda s: None)

    dev = util_win.get_first_display_device(
        "\\\\.\\DISPLAY1", max_retries=3, retry_delay=0
    )
    assert dev is fake_device
    assert attempts == 2


def test_get_active_display_device_forwards_retries(monkeypatch):
    """get_active_display_device should pass max_retries to get_display_devices."""
    from displaycal.system.windows import util as util_win

    attempts = 0
    fake_device = FakeDisplayDevice(flags=util_win.DISPLAY_DEVICE_ACTIVE)

    def mock_enum(devicename, n):
        nonlocal attempts
        if n == 0:
            attempts += 1
            if attempts < 3:
                raise pywintypes.error(0, "EnumDisplayDevices", "Transient failure")
            return fake_device
        raise pywintypes.error(0, "EnumDisplayDevices", "End")

    monkeypatch.setattr(util_win.win32api, "EnumDisplayDevices", mock_enum)
    monkeypatch.setattr(util_win.time, "sleep", lambda s: None)

    dev = util_win.get_active_display_device(
        "\\\\.\\DISPLAY1", max_retries=4, retry_delay=0
    )
    assert dev is fake_device
    assert attempts == 3


def _make_loader_stub(monitors, active_displays=None):
    """Create a minimal ProfileLoader instance without starting wx."""
    from displaycal.profile_loader import ProfileLoader

    loader = object.__new__(ProfileLoader)
    loader.monitors = list(monitors)
    loader._active_displays = list(active_displays or [])
    loader._display_changed_event = False
    loader._has_display_changed = False
    loader._unresolved_display_retries = 0
    loader._current_display = None
    loader._current_timestamp = 0
    loader._is_displaycal_running = lambda: False
    loader._reset_display_profile_associations = lambda: None
    loader._set_display_profiles = lambda: None
    return loader


def test_check_display_changed_recovers_unresolved_device(monkeypatch):
    """_check_display_changed should re-enumerate when a monitor has device=None."""
    from displaycal import profile_loader

    fake_device = FakeDisplayDevice()
    loader = _make_loader_stub(
        monitors=[("1. Unknown @ 0, 0, 3840x2160 (Primary)", None, {}, None)],
        active_displays=[],
    )

    enum_calls = 0

    def fake_enumerate():
        nonlocal enum_calls
        enum_calls += 1
        loader.monitors = [
            ("1. 32R84 @ 0, 0, 3840x2160 (Primary)", None, {}, fake_device)
        ]
        loader._active_displays = [fake_device.DeviceKey]

    loader._enumerate_monitors = fake_enumerate

    def deny_reg(*_args, **_kwargs):
        raise OSError(errno.EACCES, "Access denied")

    monkeypatch.setattr(profile_loader.winreg, "OpenKey", deny_reg)
    monkeypatch.setattr(
        profile_loader,
        "get_active_display_devices",
        lambda *_args, **_kwargs: [fake_device.DeviceKey],
    )
    monkeypatch.setattr(profile_loader, "getcfg", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        profile_loader,
        "lang",
        type("FakeLang", (), {"getstr": staticmethod(lambda key: key)})(),
        raising=False,
    )

    # First tick recovers the unresolved monitor and resets retry count
    assert loader._check_display_changed(first_run=False) is True
    assert enum_calls == 1
    assert loader._unresolved_display_retries == 0

    # Subsequent tick sees all devices resolved and returns False immediately
    assert loader._check_display_changed(first_run=False) is False
    assert enum_calls == 1


def test_check_display_changed_stops_retrying_after_limit(monkeypatch):
    """_check_display_changed should stop retrying permanently unresolved displays."""
    from displaycal import profile_loader

    active_device = FakeDisplayDevice()
    loader = _make_loader_stub(
        monitors=[
            ("1. Real @ 0, 0, 3840x2160 (Primary)", None, {}, active_device),
            ("2. Virtual @ 3840, 0, 1920x1080", None, {}, None),
        ],
        active_displays=[active_device.DeviceKey],
    )

    enum_calls = 0

    def fake_enumerate():
        nonlocal enum_calls
        enum_calls += 1

    loader._enumerate_monitors = fake_enumerate

    def deny_reg(*_args, **_kwargs):
        raise OSError(errno.EACCES, "Access denied")

    monkeypatch.setattr(profile_loader.winreg, "OpenKey", deny_reg)
    monkeypatch.setattr(
        profile_loader,
        "get_active_display_devices",
        lambda *_args, **_kwargs: [active_device.DeviceKey],
    )
    monkeypatch.setattr(profile_loader, "getcfg", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        profile_loader,
        "lang",
        type("FakeLang", (), {"getstr": staticmethod(lambda key: key)})(),
        raising=False,
    )

    for _ in range(loader.UNRESOLVED_DISPLAY_RETRIES):
        assert loader._check_display_changed(first_run=False) is False

    assert enum_calls == loader.UNRESOLVED_DISPLAY_RETRIES
    assert loader._unresolved_display_retries == loader.UNRESOLVED_DISPLAY_RETRIES

    # After exhausting retries, _check_display_changed stops re-enumerating
    assert loader._check_display_changed(first_run=False) is False
    assert enum_calls == loader.UNRESOLVED_DISPLAY_RETRIES


def test_check_display_changed_ignores_unknown_in_display_name(monkeypatch):
    """Retry logic must key on device is None, not on 'Unknown' in display name."""
    from displaycal import profile_loader

    fake_device = FakeDisplayDevice()
    loader = _make_loader_stub(
        monitors=[
            ("1. Unknown Brand @ 0, 0, 3840x2160 (Primary)", None, {}, fake_device)
        ],
        active_displays=[fake_device.DeviceKey],
    )

    enum_calls = 0

    def fake_enumerate():
        nonlocal enum_calls
        enum_calls += 1

    loader._enumerate_monitors = fake_enumerate
    monkeypatch.setattr(profile_loader, "getcfg", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        profile_loader,
        "lang",
        type("FakeLang", (), {"getstr": staticmethod(lambda key: key)})(),
        raising=False,
    )

    assert loader._check_display_changed(first_run=False) is False
    assert enum_calls == 0
