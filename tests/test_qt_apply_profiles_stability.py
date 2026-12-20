"""Tests for the Qt apply-profiles daemon problems found on Windows (#1016).

- closing any dialog quit the daemon (Qt's quit-on-last-window-closed)
- a tray left-click didn't show the status popup
- every right-click leaked a bitdepth submenu
- "DisplayCAL detected" was logged every ~3 seconds, because the monitoring
  loop never kept the new state (shared with wx)
- ``elevate()`` and madVR still called wx directly
"""

import os
import sys
import types
from unittest import mock

import pytest

from DisplayCAL import config, profile_loader
from DisplayCAL.profile_loader import ProfileLoader

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

pytest.importorskip("qtpy")

from qtpy.QtCore import QEvent, QRect, QTimer  # noqa: E402
from qtpy.QtWidgets import QApplication, QDialog, QMenu, QWidget  # noqa: E402

from DisplayCAL.ui.tools import apply_profiles  # noqa: E402
from DisplayCAL.ui.tools.apply_profiles import (  # noqa: E402
    ApplyProfilesTrayIcon,
    QtProfileLoader,
)
from DisplayCAL.ui.tools.tray_notification import TrayNotification  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    """Provide a singleton offscreen QApplication for the test session."""
    app = QApplication.instance() or QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _init_config():
    config.initcfg()
    yield


@pytest.fixture
def fake_lang(monkeypatch):
    """Bind ``profile_loader.lang``, which only its ``main()`` normally does."""
    lang = types.SimpleNamespace(getstr=lambda key, *args: key)
    monkeypatch.setattr(profile_loader, "lang", lang, raising=False)
    return lang


def _drain(qapp):
    """Run deferred deletes and queued events."""
    qapp.processEvents()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def _pretend_windows(monkeypatch):
    """Make ``apply_profiles`` alone see Windows, not the rest of DisplayCAL."""
    monkeypatch.setattr(
        apply_profiles, "sys", types.SimpleNamespace(platform="win32", argv=sys.argv)
    )


# -- quit on last window closed ------------------------------------------------


def test_closing_a_dialog_does_not_quit_the_daemon(qapp):
    """With the setting off, closing the only visible window keeps it running."""
    previous = qapp.quitOnLastWindowClosed()
    qapp.setQuitOnLastWindowClosed(False)
    host = QWidget()  # never shown, like the IPC host
    results = []

    def open_and_close_dialog():
        dialog = QDialog()
        QTimer.singleShot(50, dialog.reject)
        dialog.exec()
        QTimer.singleShot(300, lambda: qapp.exit(7))

    try:
        QTimer.singleShot(0, open_and_close_dialog)
        results.append(qapp.exec())
    finally:
        qapp.setQuitOnLastWindowClosed(previous)
        host.deleteLater()
        _drain(qapp)

    # 7 is our own exit(), 0 would be the quit after the dialog closed
    assert results == [7]


@pytest.fixture
def patched_main(monkeypatch):
    """Stub everything ``main()`` does around creating the application."""
    monkeypatch.setattr(sys, "argv", ["DisplayCAL-apply-profiles", "--force"])
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(apply_profiles.config, "initcfg", lambda *a, **k: None)
    monkeypatch.setattr(apply_profiles.lang, "init", lambda *a, **k: None)
    monkeypatch.setattr(profile_loader, "lang", None, raising=False)
    app = mock.MagicMock()
    app.get_or_create.return_value.exec.return_value = 0
    monkeypatch.setattr(apply_profiles, "Application", app)
    monkeypatch.setattr(apply_profiles, "QtProfileLoader", mock.MagicMock())
    return app.get_or_create.return_value


def test_main_turns_off_quit_on_last_window_closed(patched_main):
    assert apply_profiles.main() == 0

    patched_main.setQuitOnLastWindowClosed.assert_called_once_with(False)


# -- tray menu -------------------------------------------------------------------


def _tray(monkeypatch):
    """A tray icon whose menu can be rebuilt without a real daemon."""
    pl = mock.Mock()
    pl.get_title.return_value = "DisplayCAL Profile Loader"
    pl.get_notification_text.return_value = "Calibration loaded 3 times"
    pl._is_displaycal_running.return_value = False
    pl._is_other_running.return_value = False
    pl._can_fix_profile_associations.return_value = False
    pl._reset_gamma_ramps = False
    pl.monitoring = True
    pl.setgammaramp_success = {}
    pl.monitors = []
    monkeypatch.setattr(
        apply_profiles, "calibration_management_isenabled", lambda: False
    )
    return ApplyProfilesTrayIcon(pl)


def test_rebuilding_the_menu_does_not_leak_submenus(qapp, monkeypatch):
    tray = _tray(monkeypatch)
    try:
        for _ in range(5):
            tray._rebuild_menu()
            _drain(qapp)

        assert len(tray._menu.findChildren(QMenu)) == 1
    finally:
        tray.deleteLater()
        _drain(qapp)


# -- status popup ----------------------------------------------------------------


def test_left_click_on_windows_shows_the_status_popup(qapp, monkeypatch):
    tray = _tray(monkeypatch)
    _pretend_windows(monkeypatch)
    try:
        tray._on_activated(tray.ActivationReason.Trigger)

        popup = tray._notification
        assert isinstance(popup, TrayNotification)
        assert popup.isVisible()
        assert popup.text_label.text() == "Calibration loaded 3 times"
        assert popup.title_label.text() == "DisplayCAL Profile Loader"
    finally:
        tray.dismiss_popup()
        tray.deleteLater()
        _drain(qapp)


def test_second_left_click_hides_the_status_popup(qapp, monkeypatch):
    tray = _tray(monkeypatch)
    _pretend_windows(monkeypatch)
    try:
        tray._on_activated(tray.ActivationReason.Trigger)
        first = tray._notification

        tray._on_activated(tray.ActivationReason.Trigger)

        assert first.fading_out
        assert tray._notification is first

        # A third click shows it again
        tray._on_activated(tray.ActivationReason.Trigger)
        assert tray._notification is not first
        assert not tray._notification.fading_out
    finally:
        tray.dismiss_popup()
        tray.deleteLater()
        _drain(qapp)


def test_a_new_notification_replaces_the_one_showing(qapp, monkeypatch):
    config.setcfg("profile_loader.show_notifications", 1)
    tray = _tray(monkeypatch)
    _pretend_windows(monkeypatch)
    try:
        tray.show_status("first")
        first = tray._notification

        tray.show_status("second")

        assert first.fading_out
        assert tray._notification.text_label.text() == "second"
    finally:
        tray.dismiss_popup()
        tray.deleteLater()
        _drain(qapp)


def test_status_off_windows_still_uses_show_message(qapp, monkeypatch):
    tray = _tray(monkeypatch)
    monkeypatch.setattr(
        apply_profiles, "sys", types.SimpleNamespace(platform="darwin", argv=sys.argv)
    )
    monkeypatch.setattr(tray, "showMessage", mock.Mock())
    try:
        tray._on_activated(tray.ActivationReason.Trigger)

        tray.showMessage.assert_called_once()
        assert tray._notification is None
    finally:
        tray.deleteLater()
        _drain(qapp)


def test_tray_notification_fades_out_and_reports_it(qapp, monkeypatch):
    monkeypatch.setattr("DisplayCAL.ui.tools.tray_notification.FADE_MS", 1)
    popup = TrayNotification(None, "Title", "Text", timeout=0)
    dismissed = []
    popup.dismissed.connect(lambda: dismissed.append(True))
    try:
        popup.fade_out()
        popup.fade_out()  # a second request is ignored
        for _ in range(50):
            if dismissed:
                break
            qapp.processEvents()
            QTimer.singleShot(5, lambda: None)
            qapp.processEvents()
            import time

            time.sleep(0.005)

        assert dismissed == [True]
        assert not popup.isVisible()
    finally:
        popup.deleteLater()
        _drain(qapp)


def test_tray_notification_does_not_quit_on_close(qapp):
    from qtpy.QtCore import Qt

    popup = TrayNotification(None, "Title", "Text", timeout=0)
    try:
        assert not popup.testAttribute(Qt.WA_QuitOnClose)
        assert popup.testAttribute(Qt.WA_ShowWithoutActivating)
    finally:
        popup.deleteLater()
        _drain(qapp)


@pytest.mark.parametrize(
    "available, expected_corner",
    [
        # Task bar at the bottom: bottom right
        (QRect(0, 0, 1920, 1040), "bottom-right"),
        # Task bar on the left: bottom left
        (QRect(60, 0, 1860, 1080), "bottom-left"),
        # Task bar at the top: top right
        (QRect(0, 40, 1920, 1040), "top-right"),
        # Task bar on the right: bottom right
        (QRect(0, 0, 1860, 1080), "bottom-right"),
    ],
)
def test_tray_notification_sits_next_to_the_task_bar(
    qapp, monkeypatch, available, expected_corner
):
    geometry = QRect(0, 0, 1920, 1080)
    screen = mock.Mock()
    screen.geometry.return_value = geometry
    screen.availableGeometry.return_value = available
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.tray_notification.QGuiApplication.screenAt",
        staticmethod(lambda point: screen),
    )
    popup = TrayNotification(None, "Title", "Text", timeout=0)
    try:
        pos = popup._position(None)
        size = popup.size()
        left = pos.x() == available.left() + 12
        right = pos.x() == available.right() - size.width() - 12
        top = pos.y() == available.top() + 12
        bottom = pos.y() == available.bottom() - size.height() - 12
        corner = {
            (False, True, False, True): "bottom-right",
            (True, False, False, True): "bottom-left",
            (False, True, True, False): "top-right",
        }[(left, right, top, bottom)]
        assert corner == expected_corner
    finally:
        popup.deleteLater()
        _drain(qapp)


# -- "DisplayCAL detected" state (shared with wx) ---------------------------------


def _loader_for_profile_updates(monkeypatch, running):
    pl = ProfileLoader.__new__(ProfileLoader)
    pl.reload_count = 0
    pl._reset_gamma_ramps = False
    pl._app_detection_msg = None
    pl._ProfileLoader__apply_profiles = True
    pl._ProfileLoader__other_component = (None, None, 0)
    pl.notify = mock.Mock()
    pl._post_to_gui_thread = mock.Mock()
    monkeypatch.setattr(pl, "_is_displaycal_running", lambda: running["value"])
    return pl


def _run_cycle(pl, displaycal_running):
    return pl._handle_profile_updates(
        first_run=False,
        apply_profiles=True,
        displaycal_running=displaycal_running,
        results=[],
        errors=[],
        idle=True,
        profile_associations_changed=False,
    )


def test_displaycal_detection_is_reported_once(monkeypatch, fake_lang):
    """The monitoring loop keeps the new state, so it isn't reported again."""
    running = {"value": True}
    pl = _loader_for_profile_updates(monkeypatch, running)

    state = False
    for _ in range(5):
        state = _run_cycle(pl, state)

    assert state is True
    pl.notify.assert_called_once_with(
        ["app.detected.calibration_loading_disabled"],
        [],
        True,
        show_notification=False,
    )

    running["value"] = False
    for _ in range(5):
        state = _run_cycle(pl, state)

    assert state is False
    assert pl.notify.call_count == 2
    assert pl.notify.call_args.args[0] == [
        "app.detection_lost.calibration_loading_enabled"
    ]


# -- wx calls left in shared code ------------------------------------------------


def test_madvr_connection_schedules_the_reset_check_through_the_hook(
    monkeypatch, fake_lang
):
    """Must not call ``wx.CallAfter``, the Qt daemon has no ``wx.App``."""
    import threading

    pl = ProfileLoader.__new__(ProfileLoader)
    pl.lock = threading.Lock()
    pl._madvr_instances = []
    pl._ProfileLoader__other_component = (None, None, 0)
    pl._should_apply_profiles = mock.Mock(return_value=False)
    pl._post_to_gui_thread_delayed = mock.Mock()
    pl.notify = mock.Mock()
    monkeypatch.setattr(
        profile_loader, "get_process_filename", lambda pid: "madHcCtrl.exe", raising=False
    )
    monkeypatch.setattr(
        profile_loader.wx, "CallAfter", mock.Mock(side_effect=AssertionError("wx"))
    )
    args = (None, "connection", "127.0.0.1", 1234, "madVR", "madVR", 0)

    pl._madvr_connection_callback(*args, True)

    pl._post_to_gui_thread_delayed.assert_called_once_with(
        1500, pl._check_madvr_reset_cal, args
    )


def test_qt_show_error_dialog_uses_a_qt_message_box(monkeypatch):
    pl = QtProfileLoader.__new__(QtProfileLoader)
    monkeypatch.setattr(pl, "get_title", lambda: "Profile Loader")
    critical = mock.Mock()
    monkeypatch.setattr(apply_profiles.QMessageBox, "critical", critical)

    pl._show_error_dialog(OSError("access denied"))

    critical.assert_called_once_with(None, "Profile Loader", "access denied")


def test_setup_madvr_reports_errors_other_than_not_found(monkeypatch, fake_lang):
    pl = ProfileLoader.__new__(ProfileLoader)
    pl.use_madhcnet = True
    fake_madvr = types.SimpleNamespace(
        MadTPG=mock.Mock(side_effect=RuntimeError("madHcNet32.dll is broken"))
    )
    monkeypatch.setattr(profile_loader, "madvr", fake_madvr, raising=False)
    show_error = mock.Mock()

    pl._setup_madvr(show_error)

    show_error.assert_called_once_with("madHcNet32.dll is broken")


def test_setup_madvr_listens_for_connections(monkeypatch, fake_lang):
    pl = ProfileLoader.__new__(ProfileLoader)
    pl.use_madhcnet = True
    tpg = mock.Mock()
    fake_madvr = types.SimpleNamespace(MadTPG=mock.Mock(return_value=tpg))
    monkeypatch.setattr(profile_loader, "madvr", fake_madvr, raising=False)

    pl._setup_madvr(mock.Mock())

    assert pl.madvr is tpg
    assert tpg.add_connection_callback.call_count == 2
    tpg.listen.assert_called_once_with()
    tpg.announce.assert_called_once_with()


def test_setup_madvr_does_nothing_when_disabled(monkeypatch):
    pl = ProfileLoader.__new__(ProfileLoader)
    pl.use_madhcnet = False
    fake_madvr = types.SimpleNamespace(MadTPG=mock.Mock())
    monkeypatch.setattr(profile_loader, "madvr", fake_madvr, raising=False)

    pl._setup_madvr(mock.Mock())

    fake_madvr.MadTPG.assert_not_called()
