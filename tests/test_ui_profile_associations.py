"""Tests for the Qt profile-associations dialog (issue #888).

Drives ``DisplayCAL.ui.tools.profile_associations.ProfileAssociationsDialog``
headless via the shared offscreen ``QApplication`` fixture, the same pattern
as ``tests/test_ui_profile_finish_dialog.py``.

The dialog's real behaviour (add/remove/set-default/use-my-settings) drives
Windows-only WCS/registry APIs (``_winreg_get_display_profiles`` et al, only
imported under ``sys.platform == "win32"``) against a ``monitors`` list that
in practice is only ever non-empty on Windows (``ProfileLoader.monitors`` is
populated exclusively by the win32-only ``_enumerate_monitors``). These tests
therefore exercise the dialog with an empty ``monitors`` list -- the only
state reachable on non-Windows -- plus the platform-independent scaffolding
(button enable states, the disabled "fix" checkbox, timer teardown).
"""

import os
import sys
import threading

import pytest

from DisplayCAL import config

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

pytest.importorskip("qtpy")

from qtpy.QtWidgets import QWidget  # noqa: E402

from DisplayCAL.ui.tools import profile_associations as pa  # noqa: E402
from DisplayCAL.ui.tools import profile_info  # noqa: E402
from DisplayCAL.ui.tools.apply_profiles import QtProfileLoader  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    """Provide a singleton offscreen QApplication for the test session."""
    from qtpy.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _init_config():
    config.initcfg()
    yield


class _StubPL:
    """Minimal stand-in for ``QtProfileLoader`` (avoids spawning a real tray)."""

    def __init__(self, monitors=()):
        self.monitors = list(monitors)
        self.lock = threading.Lock()
        self._next = False
        self.child_devices_count = {}
        self.profile_info_window = None

    def _can_fix_profile_associations(self):
        return False

    def get_title(self):
        return "DisplayCAL Apply Profiles"

    def elevate(self):
        return False


def _make_dialog(qapp, pl=None):
    return pa.ProfileAssociationsDialog(pl or _StubPL())


def test_construct_with_no_monitors(qapp):
    """No displays enumerated (the only state reachable off Windows)."""
    dialog = _make_dialog(qapp)
    try:
        assert dialog.display_combo.count() == 0
        assert not dialog.display_combo.isEnabled()
        assert not dialog.identify_btn.isEnabled()
        assert not dialog.add_btn.isEnabled()
        assert not dialog.remove_btn.isEnabled()
        assert not dialog.profile_info_btn.isEnabled()
        assert not dialog.set_as_default_btn.isEnabled()
        assert dialog.profiles_table.rowCount() == 0
    finally:
        dialog.close()


def test_fix_profile_associations_checkbox_disabled_when_unavailable(qapp):
    """``_StubPL._can_fix_profile_associations()`` is False off Windows."""
    dialog = _make_dialog(qapp)
    try:
        assert not dialog.fix_profile_associations_cb.isEnabled()
    finally:
        dialog.close()


def test_fix_profile_associations_checkbox_toggle_wired_up(qapp):
    """Toggling the (enabled) checkbox drives ``pl._toggle_fix_profile_associations``."""

    class _FixablePL(_StubPL):
        def _can_fix_profile_associations(self):
            return True

        def _toggle_fix_profile_associations(self, event, parent=None):
            calls.append((event.IsChecked(), parent))
            return event.IsChecked()

    calls = []
    config.setcfg("profile_loader.fix_profile_associations", 0)
    dialog = _make_dialog(qapp, pl=_FixablePL())
    try:
        assert dialog.fix_profile_associations_cb.isEnabled()
        assert not dialog.fix_profile_associations_cb.isChecked()
        dialog.fix_profile_associations_cb.setChecked(True)
        assert calls == [(True, dialog)]
        assert dialog.fix_profile_associations_cb.isChecked()
    finally:
        dialog.close()


def test_fix_profile_associations_checkbox_reverts_on_cancel(qapp):
    """A cancelled confirmation dialog reverts the checkbox's visual state."""

    class _CancelledPL(_StubPL):
        def _can_fix_profile_associations(self):
            return True

        def _toggle_fix_profile_associations(self, event, parent=None):
            return False

    config.setcfg("profile_loader.fix_profile_associations", 0)
    dialog = _make_dialog(qapp, pl=_CancelledPL())
    try:
        dialog.fix_profile_associations_cb.setChecked(True)
        assert not dialog.fix_profile_associations_cb.isChecked()
    finally:
        dialog.close()


def test_win32_only_widgets_gated_by_platform(qapp):
    dialog = _make_dialog(qapp)
    try:
        if sys.platform == "win32":
            assert dialog.use_my_settings_cb is not None
            assert dialog.warn_icon is not None
            assert dialog.warn_label is not None
        else:
            assert dialog.use_my_settings_cb is None
            assert dialog.warn_icon is None
            assert dialog.warn_label is None
    finally:
        dialog.close()


def test_close_stops_refresh_timer(qapp):
    dialog = _make_dialog(qapp)
    assert dialog.update_profiles_timer.isActive()
    dialog.close()
    assert not dialog.update_profiles_timer.isActive()


@pytest.mark.parametrize("how", ["accept", "reject", "close"])
def test_every_way_of_closing_stops_the_refresh_timer(qapp, how):
    """``accept()`` and ``reject()`` don't send a close event."""
    dialog = _make_dialog(qapp)
    dialog.show()
    getattr(dialog, how)()
    assert not dialog.update_profiles_timer.isActive()


@pytest.fixture
def loader(qapp, monkeypatch):
    """A ``QtProfileLoader`` without its tray, IPC host and threads."""
    pl = QtProfileLoader.__new__(QtProfileLoader)
    pl.monitors = []
    pl.lock = threading.Lock()
    monkeypatch.setattr(pl, "_can_fix_profile_associations", lambda: False)
    yield pl
    if pl.profile_associations_dlg is not None:
        pl.profile_associations_dlg.close()


def test_dialog_does_not_block_other_windows(qapp, loader):
    """A modal dialog blocks the profile information window (#1176)."""
    loader._set_profile_associations()
    assert loader.profile_associations_dlg.isVisible()
    assert not loader.profile_associations_dlg.isModal()
    assert qapp.activeModalWidget() is None


def test_dialog_is_opened_only_once(loader):
    loader._set_profile_associations()
    dialog = loader.profile_associations_dlg
    loader._set_profile_associations()
    assert loader.profile_associations_dlg is dialog

    dialog.accept()
    assert loader.profile_associations_dlg is None
    loader._set_profile_associations()
    assert loader.profile_associations_dlg is not dialog


def test_hotplug_refresh_updates_the_open_dialog(loader):
    """The inherited hot-plug handling calls ``update(True)``."""
    loader._set_profile_associations()
    loader.monitors = [("Display 1", {}, {}, None)]
    loader.profile_associations_dlg.update(True)
    assert loader.profile_associations_dlg.display_combo.count() == 1


def test_profile_info_window_outlives_the_dialog(loader, monkeypatch):
    class _InfoWindow(QWidget):
        def load_profile(self, path):
            self.path = path

    monkeypatch.setattr(pa, "ICCProfile", lambda path: None)
    monkeypatch.setattr(profile_info, "ProfileInfoWindow", _InfoWindow)
    loader._set_profile_associations()
    dialog = loader.profile_associations_dlg
    dialog.profiles = ["test.icc"]
    dialog.profiles_table.setRowCount(1)
    dialog.profiles_table.setCurrentCell(0, 0)
    dialog.show_profile_info()
    window = loader.profile_info_window
    try:
        assert window.path == "test.icc"
        dialog.accept()
        assert window.isVisible()
        assert loader.profile_info_window is window
    finally:
        window.close()


def test_identify_displays_with_no_monitors_is_a_noop(qapp):
    dialog = _make_dialog(qapp)
    try:
        dialog.identify_displays()
        assert dialog._identification_overlays == {}
    finally:
        dialog.close()


def test_add_remove_set_default_beep_when_nothing_selected(qapp, monkeypatch):
    """With no row selected, the mutating actions must not touch set_profile."""
    dialog = _make_dialog(qapp, pl=_StubPL(monitors=[("Display 1", None, {}, None)]))
    try:
        called = []
        monkeypatch.setattr(dialog, "set_profile", lambda *a, **k: called.append(a))
        dialog.remove_profile()
        dialog.set_as_default()
        assert called == []
    finally:
        dialog.close()


class _FakeDevice:
    def __init__(self, device_key: str) -> None:
        self.DeviceKey = device_key


def _patch_associations(monkeypatch, advanced_color, sdr, ac, color_mode=None):
    """Patch the Advanced Color state and the registry association lists."""
    from DisplayCAL.icc_profile.display_profile import windows as dp_windows

    monkeypatch.setattr(
        pa, "uses_advanced_color_associations", lambda gdi: advanced_color
    )
    monkeypatch.setattr(
        pa, "get_advanced_color_state", lambda gdi: (advanced_color, color_mode)
    )
    monkeypatch.setattr(
        dp_windows,
        "_winreg_get_display_profiles_by_slot",
        lambda monkey, current_user=False: {
            "ICMProfile": list(sdr),
            "ICMProfileAC": list(ac),
        },
    )


@pytest.mark.skipif(sys.platform != "win32", reason="Windows profile slot tests")
def test_update_profiles_lists_only_sdr_slot_when_advanced_color_off(qapp, monkeypatch):
    """In SDR mode, ICMProfileAC entries must not appear or steal (Default) (#1119)."""
    dev = _FakeDevice(
        r"\Registry\Machine\System\CurrentControlSet\Control\Class\{guid}\0001"
    )
    mon = ("Display 1", None, {"Device": r"\\.\DISPLAY1"}, dev)
    monkeypatch.setattr(pa, "per_user_profiles_isenabled", lambda devicekey=None: True)
    _patch_associations(
        monkeypatch,
        False,
        sdr=["sdr_older.icc", "sdr_default.icc"],
        ac=["hdr_profile.icc"],
    )
    monkeypatch.setattr(pa, "get_profile_desc", lambda p, *_a: p)

    dialog = _make_dialog(qapp, pl=_StubPL(monitors=[mon]))
    try:
        assert dialog.profiles == ["sdr_default.icc", "sdr_older.icc"]
        assert dialog.profiles_table.rowCount() == 2
        assert dialog.profiles_table.item(0, 0).text().startswith("sdr_default.icc (")
        assert dialog.profiles_table.item(1, 0).text() == "sdr_older.icc"
        assert not dialog.fallback_mode
        assert dialog.fallback_icon.isHidden()
        assert dialog.fallback_label.isHidden()
        assert dialog.remove_btn.toolTip() == ""
        assert dialog.set_as_default_btn.toolTip() == ""
    finally:
        dialog.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows profile slot tests")
def test_update_profiles_and_actions_use_ac_slot_when_advanced_color_on(
    qapp, monkeypatch
):
    """In Advanced Color mode, dialog lists ICMProfileAC and routes actions to it (#1119)."""
    dev = _FakeDevice(
        r"\Registry\Machine\System\CurrentControlSet\Control\Class\{guid}\0001"
    )
    mon = ("Display 1", None, {"Device": r"\\.\DISPLAY1"}, dev)
    monkeypatch.setattr(pa, "per_user_profiles_isenabled", lambda devicekey=None: True)
    monkeypatch.setattr(pa, "get_first_display_device", lambda gdi: dev)
    _patch_associations(
        monkeypatch,
        True,
        sdr=["sdr_default.icc"],
        ac=["hdr_older.icc", "hdr_default.icc"],
    )
    monkeypatch.setattr(pa, "get_profile_desc", lambda p, *_a: p)

    set_calls = []
    unset_calls = []
    monkeypatch.setattr(
        pa, "set_display_profile", lambda *a, **kw: set_calls.append((a, kw))
    )
    monkeypatch.setattr(
        pa, "unset_display_profile", lambda *a, **kw: unset_calls.append((a, kw))
    )

    dialog = _make_dialog(qapp, pl=_StubPL(monitors=[mon]))
    try:
        assert dialog.profiles == ["hdr_default.icc", "hdr_older.icc"]
        assert dialog.profiles_table.item(0, 0).text().startswith("hdr_default.icc (")
        assert not dialog.fallback_mode
        assert dialog.fallback_icon.isHidden()
        assert dialog.fallback_label.isHidden()
        assert dialog.remove_btn.toolTip() == ""
        assert dialog.set_as_default_btn.toolTip() == ""

        dialog.profiles_table.selectRow(1)
        dialog.set_as_default()
        assert set_calls == [
            (
                ("hdr_older.icc",),
                {
                    "devicekey": dev.DeviceKey,
                    "advanced_color": True,
                    "gdi_device_name": r"\\.\DISPLAY1",
                },
            )
        ]

        dialog.profiles_table.selectRow(0)
        dialog.remove_profile()
        assert unset_calls == [
            (
                ("hdr_default.icc",),
                {
                    "devicekey": dev.DeviceKey,
                    "advanced_color": True,
                    "gdi_device_name": r"\\.\DISPLAY1",
                },
            )
        ]
    finally:
        dialog.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows profile slot tests")
def test_update_profiles_shows_sdr_fallback_when_ac_slot_empty(qapp, monkeypatch):
    """An empty ICMProfileAC shows the SDR list read-only, with a warning (#1119).

    Remove and Set as default stay disabled so legacy WCS APIs are not called
    while Advanced Color is active, while Profile information and Add still
    work (Add associates into ICMProfileAC).
    """
    dev = _FakeDevice(
        r"\Registry\Machine\System\CurrentControlSet\Control\Class\{guid}\0001"
    )
    mon = ("Display 1", None, {"Device": r"\\.\DISPLAY1"}, dev)
    monkeypatch.setattr(pa, "per_user_profiles_isenabled", lambda devicekey=None: True)
    monkeypatch.setattr(pa, "get_first_display_device", lambda gdi: dev)
    _patch_associations(
        monkeypatch, True, sdr=["sdr_older.icc", "sdr_default.icc"], ac=[]
    )
    monkeypatch.setattr(pa, "get_profile_desc", lambda p, *_a: p)

    set_calls = []
    unset_calls = []
    monkeypatch.setattr(
        pa, "set_display_profile", lambda *a, **kw: set_calls.append((a, kw))
    )
    monkeypatch.setattr(
        pa, "unset_display_profile", lambda *a, **kw: unset_calls.append((a, kw))
    )

    dialog = _make_dialog(qapp, pl=_StubPL(monitors=[mon]))
    try:
        assert dialog.profiles == ["sdr_default.icc", "sdr_older.icc"]
        assert dialog.fallback_mode
        assert not dialog.fallback_icon.isHidden()
        assert not dialog.fallback_label.isHidden()
        expected_tooltip = pa.lang.getstr(
            "profile_associations.advanced_color_fallback.tooltip"
        )
        assert dialog.remove_btn.toolTip() == expected_tooltip
        assert dialog.set_as_default_btn.toolTip() == expected_tooltip

        dialog.profiles_table.selectRow(1)
        assert dialog.profile_info_btn.isEnabled()
        assert not dialog.remove_btn.isEnabled()
        assert not dialog.set_as_default_btn.isEnabled()

        dialog.set_as_default()
        dialog.remove_profile()
        assert set_calls == []
        assert unset_calls == []

        # What add_profile() does once a profile was picked.
        dialog.set_profile("new_hdr.icc")
        assert set_calls == [
            (
                ("new_hdr.icc",),
                {
                    "devicekey": dev.DeviceKey,
                    "advanced_color": True,
                    "gdi_device_name": r"\\.\DISPLAY1",
                },
            )
        ]
    finally:
        dialog.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows profile slot tests")
@pytest.mark.parametrize(
    ("color_mode", "expected_key"),
    [
        ("HDR", "profile_associations.advanced_color_fallback.hdr"),
        ("WCG", "profile_associations.advanced_color_fallback.wcg"),
        (None, "profile_associations.advanced_color_fallback"),
    ],
)
def test_update_profiles_fallback_warning_is_mode_specific(
    qapp, monkeypatch, color_mode, expected_key
):
    """Fallback warning names HDR vs Auto Color Management (WCG) (#1119)."""
    dev = _FakeDevice(
        r"\Registry\Machine\System\CurrentControlSet\Control\Class\{guid}\0001"
    )
    mon = ("Display 1", None, {"Device": r"\\.\DISPLAY1"}, dev)
    monkeypatch.setattr(pa, "per_user_profiles_isenabled", lambda devicekey=None: True)
    _patch_associations(
        monkeypatch, True, sdr=["sdr_default.icc"], ac=[], color_mode=color_mode
    )
    monkeypatch.setattr(pa, "get_profile_desc", lambda p, *_a: p)

    dialog = _make_dialog(qapp, pl=_StubPL(monitors=[mon]))
    try:
        assert not dialog.fallback_icon.isHidden()
        assert not dialog.fallback_label.isHidden()
        assert dialog.fallback_label.text() == pa.lang.getstr(expected_key)
    finally:
        dialog.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows profile slot tests")
def test_enable_per_user_profiles_reassociates_only_sdr_entries(qapp, monkeypatch):
    """Enabling 'Use my settings' must not copy ICMProfileAC entries into SDR (#1119)."""
    dev_key = r"\Registry\Machine\System\CurrentControlSet\Control\Class\{guid}\0001"
    monkeypatch.setattr(pa, "USE_REGISTRY", False)
    monkeypatch.setattr(pa, "per_user_profiles_isenabled", lambda devicekey=None: False)

    winreg_calls = []

    def _fake_winreg(monkey, current_user=False, exclude_advanced_color=False):
        winreg_calls.append((monkey, current_user, exclude_advanced_color))
        return (
            ["sdr_only.icc"] if exclude_advanced_color else ["sdr_only.icc", "hdr.icc"]
        )

    monkeypatch.setattr(pa, "_winreg_get_display_profiles", _fake_winreg)
    enabled_calls = []
    monkeypatch.setattr(
        pa,
        "enable_per_user_profiles",
        lambda val, devicekey=None: enabled_calls.append(val),
    )
    reassoc_calls = []
    monkeypatch.setattr(
        pa,
        "set_display_profile",
        lambda name, devicekey=None: reassoc_calls.append((name, devicekey)),
    )

    dialog = _make_dialog(qapp)
    try:
        dialog._update_device(pa.enable_per_user_profiles, True, dev_key)
        assert winreg_calls == [(["{guid}", "0001"], True, True)]
        assert enabled_calls == [True]
        assert reassoc_calls == [("sdr_only.icc", dev_key)]
    finally:
        dialog.close()
