"""Tests for the Qt port of the apply-profiles hot-plug monitoring thread (issue #891).

``QtProfileLoader`` inherits
:meth:`DisplayCAL.profile_loader.ProfileLoader._check_display_conf` (the
Windows display/process hot-plug poller) unchanged; only the toolkit hooks it
calls to touch UI state from its background thread
(``_post_to_gui_thread``/``_post_to_gui_thread_delayed``,
``_animate_busy_icon``, ``_enumerate_own_top_level_windows``,
``_request_forced_shutdown``) are overridden here, plus ``exit()``'s
confirmation gate. These tests exercise those seams directly rather than the
inherited Windows-only polling logic itself (which needs a real win32
environment to run meaningfully and is unchanged/already covered by the wx
build's production usage).
"""

import os
import sys
import threading
import types
from unittest import mock

import pytest

from DisplayCAL import config

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_API", "pyside6")

pytest.importorskip("qtpy")

from qtpy.QtWidgets import QDialog, QWidget  # noqa: E402

from DisplayCAL.ui.tools import display_change_window  # noqa: E402
from DisplayCAL.ui.tools.apply_profiles import (  # noqa: E402
    QtProfileLoader,
    _CallBridge,
)
from DisplayCAL.ui.tools.display_change_window import (  # noqa: E402
    WM_DISPLAYCHANGE,
    DisplayChangeWindow,
)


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


def _make_pl(monkeypatch):
    """Build a ``QtProfileLoader`` without running ``__init__``'s Qt bootstrap."""
    pl = QtProfileLoader.__new__(QtProfileLoader)
    monkeypatch.setattr(pl, "get_title", lambda: "DisplayCAL Apply Profiles")
    return pl


class _FakeApp:
    def __init__(self):
        self.quit_calls = 0

    def quit(self):
        self.quit_calls += 1


def _stub_windows_setup(pl, monkeypatch):
    """Stub the win32-only calls ``_setup_ui()`` makes on Windows."""
    monkeypatch.setattr(pl, "_setup_madvr", mock.Mock())
    monkeypatch.setattr(pl, "_listen_for_display_changes", mock.Mock())
    monkeypatch.setattr(pl, "_log_own_native_windows", mock.Mock())
    monkeypatch.setattr(pl, "_check_keep_running", mock.Mock(return_value=True))


def test_enumerate_own_top_level_windows_ignores_qt_widgets(qapp, monkeypatch):
    """Qt widgets come and go with menus and popups, they mustn't count (#1016)."""
    monkeypatch.setattr("DisplayCAL.ui.tools.apply_profiles.sys.platform", "win32")
    pl = _make_pl(monkeypatch)
    pl._tid = 1234
    monkeypatch.setattr(
        pl, "_enumerate_own_native_windows", lambda: ["Qt6113TrayIconMessageWindowClass"]
    )
    widget = QWidget()
    dialog = QDialog()
    try:
        windows = pl._enumerate_own_top_level_windows()
        assert windows == ["Qt6113TrayIconMessageWindowClass"]
    finally:
        widget.deleteLater()
        dialog.deleteLater()
        qapp.processEvents()


def test_enumerate_own_top_level_windows_is_empty_off_windows(qapp, monkeypatch):
    monkeypatch.setattr("DisplayCAL.ui.tools.apply_profiles.sys.platform", "darwin")
    pl = _make_pl(monkeypatch)
    pl._tid = 1234
    native = mock.Mock()
    monkeypatch.setattr(pl, "_enumerate_own_native_windows", native)

    assert pl._enumerate_own_top_level_windows() == []
    native.assert_not_called()


def test_check_keep_running_survives_menu_churn(qapp, monkeypatch):
    """Rebuilding the tray menu doesn't look like an external close (#1016)."""
    from qtpy.QtWidgets import QMenu

    monkeypatch.setattr("DisplayCAL.ui.tools.apply_profiles.sys.platform", "win32")
    pl = _make_pl(monkeypatch)
    pl._tid = 1234
    pl.numwindows = 0
    monkeypatch.setattr(pl, "_enumerate_own_native_windows", lambda: ["tray"])
    assert pl._check_keep_running()
    menus = [QMenu() for _ in range(3)]
    assert pl._check_keep_running()
    for menu in menus:
        menu.deleteLater()
    qapp.processEvents()
    assert pl._check_keep_running()


def test_check_keep_running_stops_when_the_tray_window_is_closed(qapp, monkeypatch):
    """``taskkill /im`` destroys the tray's message window, so exit."""
    monkeypatch.setattr("DisplayCAL.ui.tools.apply_profiles.sys.platform", "win32")
    pl = _make_pl(monkeypatch)
    pl._tid = 1234
    pl.numwindows = 0
    windows = ["Qt6113TrayIconMessageWindowClass"]
    monkeypatch.setattr(pl, "_enumerate_own_native_windows", lambda: list(windows))
    assert pl._check_keep_running()
    windows.clear()
    assert not pl._check_keep_running()


@pytest.mark.parametrize(
    "cls, counted",
    [
        ("Qt6113TrayIconMessageWindowClass", True),
        ("Qt5150TrayIconMessageWindowClass", True),
        ("Qt6113QWindowIcon", False),
        ("Qt6113QWindowToolTipSaveBits", False),
        ("madHcNetQueueWindow", True),
        ("madToolsMsgHandlerWindow1", True),
    ],
)
def test_enumerate_own_windows_callback_counts_the_qt_tray_window(
    monkeypatch, cls, counted
):
    win32gui = types.SimpleNamespace(GetClassName=lambda hwnd: cls)
    monkeypatch.setitem(sys.modules, "win32gui", win32gui)
    monkeypatch.setattr(
        "DisplayCAL.profile_loader.win32gui", win32gui, raising=False
    )
    pl = _make_pl(monkeypatch)
    windows = []

    pl._enumerate_own_windows_callback(1, windows)

    assert windows == ([cls] if counted else [])


def test_post_to_gui_thread_runs_the_callable(qapp, monkeypatch):
    pl = _make_pl(monkeypatch)
    pl._call_bridge = _CallBridge()
    pl._call_bridge.requested.connect(pl._dispatch_call)

    calls = []
    pl._post_to_gui_thread(calls.append, "from-background")
    # A direct (non-queued) connection above runs synchronously; assert the
    # callable is actually invoked with the given args rather than swallowed.
    assert calls == ["from-background"]


def test_post_to_gui_thread_delayed_schedules_with_qtimer(qapp, monkeypatch):
    pl = _make_pl(monkeypatch)
    pl._call_bridge = _CallBridge()
    pl._call_bridge.requested.connect(pl._dispatch_call)

    with mock.patch(
        "DisplayCAL.ui.tools.apply_profiles.QTimer.singleShot"
    ) as single_shot:
        pl._post_to_gui_thread_delayed(1000, lambda: None)
    assert single_shot.call_count == 1
    assert single_shot.call_args[0][0] == 1000


def test_animate_busy_icon_steps_the_tray_animation(qapp, monkeypatch):
    pl = _make_pl(monkeypatch)
    pl.tray = mock.Mock()
    pl._animate_busy_icon()
    pl.tray.animate.assert_called_once_with()


def test_animate_busy_icon_without_a_tray_is_a_noop(qapp, monkeypatch):
    pl = _make_pl(monkeypatch)
    pl.tray = None
    assert pl._animate_busy_icon() is None


def test_request_forced_shutdown_quits_without_confirmation(qapp, monkeypatch):
    pl = _make_pl(monkeypatch)
    fake_app = _FakeApp()
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.QApplication.instance",
        staticmethod(lambda: fake_app),
    )
    pl._request_forced_shutdown()
    assert fake_app.quit_calls == 1


def test_exit_with_no_event_skips_confirmation(qapp, monkeypatch):
    """Automated callers (oneshot exit, fatal error) pass no event -- must not block on a prompt."""
    pl = _make_pl(monkeypatch)
    fake_app = _FakeApp()
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.calibration_management_isenabled",
        lambda: False,
    )
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.QApplication.instance",
        staticmethod(lambda: fake_app),
    )
    question = mock.Mock(side_effect=AssertionError("should not prompt"))
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.QMessageBox.question", question
    )

    pl.exit()

    question.assert_not_called()
    assert fake_app.quit_calls == 1


def test_exit_from_tray_menu_confirms_and_quits_on_yes(qapp, monkeypatch):
    from qtpy.QtWidgets import QMessageBox

    pl = _make_pl(monkeypatch)
    fake_app = _FakeApp()
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.calibration_management_isenabled",
        lambda: False,
    )
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.QApplication.instance",
        staticmethod(lambda: fake_app),
    )
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.QMessageBox.question",
        lambda *a, **k: QMessageBox.StandardButton.Yes,
    )

    # Qt's QAction.triggered(bool) passes checked=False, not None.
    pl.exit(False)

    assert fake_app.quit_calls == 1


def test_exit_from_tray_menu_cancelled_does_not_quit(qapp, monkeypatch):
    from qtpy.QtWidgets import QMessageBox

    pl = _make_pl(monkeypatch)
    fake_app = _FakeApp()
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.calibration_management_isenabled",
        lambda: False,
    )
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.QApplication.instance",
        staticmethod(lambda: fake_app),
    )
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.QMessageBox.question",
        lambda *a, **k: QMessageBox.StandardButton.No,
    )

    pl.exit(False)

    assert fake_app.quit_calls == 0


def test_setup_ui_starts_hotplug_thread_on_windows(qapp, monkeypatch):
    monkeypatch.setattr("DisplayCAL.ui.tools.apply_profiles.sys.platform", "win32")
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.QSystemTrayIcon.isSystemTrayAvailable",
        staticmethod(lambda: False),
    )
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles._ScriptingHost",
        lambda pl: mock.Mock(),
    )
    started = {}

    class _FakeThread:
        def __init__(self, target=None, name=None):
            started["target"] = target
            started["name"] = name

        def start(self):
            started["started"] = True

    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.threading.Thread", _FakeThread
    )
    windll = mock.Mock()
    monkeypatch.setattr(
        "DisplayCAL.profile_loader.ctypes.windll", windll, raising=False
    )

    pl = _make_pl(monkeypatch)
    pl._skip = False
    _stub_windows_setup(pl, monkeypatch)

    pl._setup_ui()

    assert started == {
        "target": pl._check_display_conf_wrapper,
        "name": "DisplayConfigurationMonitoring",
        "started": True,
    }
    assert pl._pid == os.getpid()
    assert pl._tid == threading.current_thread().ident
    pl._setup_madvr.assert_called_once()
    pl._listen_for_display_changes.assert_called_once_with()
    # The tray window count is taken before the monitoring thread starts
    pl._check_keep_running.assert_called_once_with()
    # Inherited apply_profiles()/_check_display_conf() need gdi32 for the
    # gamma ramps (AttributeError on QtProfileLoader missing gdi32).
    assert pl.gdi32 is windll.gdi32


def test_setup_ui_notifies_when_gdi32_fails_to_load(qapp, monkeypatch):
    monkeypatch.setattr("DisplayCAL.ui.tools.apply_profiles.sys.platform", "win32")
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.QSystemTrayIcon.isSystemTrayAvailable",
        staticmethod(lambda: False),
    )
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles._ScriptingHost",
        lambda pl: mock.Mock(),
    )
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.threading.Thread",
        lambda *a, **k: mock.Mock(),
    )

    class _BrokenWindll:
        @property
        def gdi32(self):
            raise OSError("gdi32 not found")

    monkeypatch.setattr(
        "DisplayCAL.profile_loader.ctypes.windll", _BrokenWindll(), raising=False
    )

    pl = _make_pl(monkeypatch)
    pl._skip = False
    _stub_windows_setup(pl, monkeypatch)
    monkeypatch.setattr(pl, "notify", mock.Mock())

    pl._setup_ui()

    assert pl.gdi32 is None
    pl.notify.assert_called_once_with([], ["gdi32 not found"], show_notification=True)


def test_setup_ui_does_not_start_hotplug_thread_off_windows(qapp, monkeypatch):
    monkeypatch.setattr("DisplayCAL.ui.tools.apply_profiles.sys.platform", "linux")
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.QSystemTrayIcon.isSystemTrayAvailable",
        staticmethod(lambda: False),
    )
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles._ScriptingHost",
        lambda pl: mock.Mock(),
    )
    threads = []
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.threading.Thread",
        lambda *a, **k: threads.append((a, k)) or mock.Mock(),
    )

    pl = _make_pl(monkeypatch)
    pl._skip = False
    config.setcfg("profile_loader.macos_reapply_watch", 0)

    pl._setup_ui()

    assert threads == []
    assert not hasattr(pl, "_pid")


class _FakeWin32gui:
    """Stands in for the few ``win32gui`` calls ``DisplayChangeWindow`` makes."""

    class error(Exception):  # noqa: N801
        pass

    WNDCLASS = types.SimpleNamespace

    def __init__(self):
        self.classes = {}
        self.windows = {}

    def RegisterClass(self, window_class):  # noqa: N802
        self.classes[window_class.lpszClassName] = window_class.lpfnWndProc

    def UnregisterClass(self, name, _hinstance):  # noqa: N802
        del self.classes[name]

    def CreateWindow(self, name, *args):  # noqa: N802
        # Message-only windows (parent HWND_MESSAGE) don't get broadcasts
        assert args[6] == 0
        self.windows[42] = self.classes[name]
        return 42

    def DestroyWindow(self, hwnd):  # noqa: N802
        if hwnd not in self.windows:
            raise self.error("Invalid window handle.")
        del self.windows[hwnd]

    def SendMessage(self, hwnd, message, wparam, lparam):  # noqa: N802
        return self.windows[hwnd][message](hwnd, message, wparam, lparam)


@pytest.fixture
def win32gui(monkeypatch):
    """Provide ``win32gui``: the real one on Windows, a fake elsewhere."""
    monkeypatch.setattr(display_change_window, "DEBOUNCE_MS", 50)
    if sys.platform == "win32":
        import win32gui

        return win32gui
    fake = _FakeWin32gui()
    monkeypatch.setitem(sys.modules, "win32gui", fake)
    monkeypatch.setitem(
        sys.modules, "win32api", types.SimpleNamespace(GetModuleHandle=lambda _name: 1)
    )
    return fake


def _process_events(msecs):
    from qtpy.QtTest import QTest

    QTest.qWait(msecs)


def test_display_change_window_reports_a_burst_once(qapp, win32gui):
    """Several ``WM_DISPLAYCHANGE`` for a single change are combined (#1271)."""
    callback = mock.Mock()
    window = DisplayChangeWindow(callback)
    try:
        for _ in range(3):
            win32gui.SendMessage(window.hwnd, WM_DISPLAYCHANGE, 32, 0)
        callback.assert_not_called()
        _process_events(300)
        assert callback.call_count == 1

        win32gui.SendMessage(window.hwnd, WM_DISPLAYCHANGE, 32, 0)
        _process_events(300)
        assert callback.call_count == 2
    finally:
        window.destroy()


def test_display_change_window_destroy_drops_a_pending_report(qapp, win32gui):
    callback = mock.Mock()
    window = DisplayChangeWindow(callback)
    win32gui.SendMessage(window.hwnd, WM_DISPLAYCHANGE, 32, 0)
    window.destroy()
    _process_events(300)
    callback.assert_not_called()

    # The window class is unregistered, so a new window can be created
    DisplayChangeWindow(callback).destroy()


def test_display_change_window_destroy_after_an_external_close(qapp, win32gui):
    """``taskkill`` may have destroyed the window already."""
    window = DisplayChangeWindow(mock.Mock())
    win32gui.DestroyWindow(window.hwnd)
    window.destroy()


def test_display_change_makes_the_monitoring_thread_check_again(
    qapp, win32gui, monkeypatch
):
    """The message sets the flag ``_check_display_changed()`` waits for (#1271)."""
    monkeypatch.setattr("DisplayCAL.profile_loader.time.sleep", lambda _secs: None)
    pl = _make_pl(monkeypatch)
    pl.tray = None
    pl.lock = threading.Lock()
    pl._display_changed_event = False
    pl._unresolved_display_retries = 3

    pl._listen_for_display_changes()
    window = pl._display_change_window
    try:
        win32gui.SendMessage(window.hwnd, WM_DISPLAYCHANGE, 32, 0)
        _process_events(300)
        for thread in threading.enumerate():
            if thread.name == "ProcessDisplayChangedEvent":
                thread.join(5)
        assert pl._display_changed_event is True
        assert pl._unresolved_display_retries == 0
        assert pl._next is True
    finally:
        pl._teardown_ui()
    assert pl._display_change_window is None


def test_listen_for_display_changes_failure_is_not_fatal(qapp, monkeypatch):
    monkeypatch.setattr(
        "DisplayCAL.ui.tools.apply_profiles.DisplayChangeWindow",
        mock.Mock(side_effect=OSError("no window")),
    )
    pl = _make_pl(monkeypatch)

    pl._listen_for_display_changes()

    assert pl._display_change_window is None
