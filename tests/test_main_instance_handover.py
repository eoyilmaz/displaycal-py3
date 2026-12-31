"""Tests for handing over to an already running instance in displaycal.main.

Starting ``displaycal-apply-profiles`` while another instance runs should
close that instance and start, not refuse to start (#1166).
"""

import sys
import types

import pytest

from displaycal import main


class _FakeSocket:
    """Stand-in for ``AppSocket`` that answers with canned replies."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []

    def __bool__(self):
        return True

    def connect(self, host, port):
        return True

    def send(self, data):
        self.sent.append(data)
        return True

    def read(self):
        return self.replies.pop(0) + "\4"

    def close(self):
        pass


class _FakeLock:
    def unlock(self):
        pass


def _connect(monkeypatch, replies, pyname="displaycal-apply-profiles"):
    sock = _FakeSocket(replies)
    monkeypatch.setattr(main, "AppSocket", lambda: sock)
    monkeypatch.setattr(main, "PYNAME", pyname)
    incoming = main.connect_and_notify_running_instance(
        "apply-profiles", _FakeLock(), "127.0.0.1", [(1234, 15411)]
    )
    return incoming, sock


@pytest.mark.parametrize(
    "reply", ["displaycal-apply-profiles", "DisplayCAL-apply-profiles"]
)
def test_app_name_reply_is_matched_case_insensitively(monkeypatch, reply):
    """The installed exe and the source script differ only in case."""
    incoming, sock = _connect(monkeypatch, [reply, ""])

    assert incoming == "ok"
    assert sock.sent == ["getappname", "exit"]


def test_reply_from_another_app_does_not_block_the_start(monkeypatch):
    """Another app on the port isn't an instance of ours."""
    incoming, sock = _connect(monkeypatch, ["SomethingElse"])

    assert incoming is None
    assert sock.sent == ["getappname"]


def test_empty_reply_is_a_busy_instance(monkeypatch):
    """An empty reply still counts as an instance that didn't answer."""
    incoming, _ = _connect(monkeypatch, [""])

    assert incoming is False


@pytest.fixture
def fake_win32(monkeypatch, tmp_path):
    """Run terminate_conflicting_instance as if on Windows."""
    win32ts = types.SimpleNamespace(
        ProcessIdToSessionId=lambda pid: 1, WTSEnumerateProcesses=lambda: []
    )
    util_win = types.SimpleNamespace(get_ancestor_pids=lambda pid=None: set())
    monkeypatch.setitem(sys.modules, "pywintypes", types.SimpleNamespace(error=OSError))
    monkeypatch.setitem(sys.modules, "win32ts", win32ts)
    monkeypatch.setitem(sys.modules, "displaycal.system.windows.util", util_win)
    from displaycal.system import windows

    monkeypatch.setattr(windows, "util", util_win, raising=False)
    monkeypatch.setattr(main.sys, "platform", "win32")
    if not hasattr(main.sp, "STARTUPINFO"):

        class _StartupInfo:
            dwFlags = 0
            wShowWindow = 0

        monkeypatch.setattr(main.sp, "STARTUPINFO", _StartupInfo, raising=False)
        monkeypatch.setattr(main.sp, "STARTF_USESHOWWINDOW", 1, raising=False)
        monkeypatch.setattr(main.sp, "SW_HIDE", 0, raising=False)
    lockfile = tmp_path / "DisplayCAL-apply-profiles.lock"
    lockfile.write_text("")
    return win32ts, str(lockfile)


def _terminate(monkeypatch, fake_win32, results):
    win32ts, lockfile = fake_win32
    pids = list(results)
    exe = f"{main.APPNAME.lower()}-apply-profiles{main.EXE_EXT}"
    win32ts.WTSEnumerateProcesses = lambda: [(1, pid, exe, None) for pid in pids]
    killed = []

    def fake_terminate(incoming, pid, startupinfo):
        killed.append(pid)
        return "ok" if results[pid] else incoming

    monkeypatch.setattr(main, "terminate_running_instance", fake_terminate)
    incoming = main.terminate_conflicting_instance(
        "apply-profiles", lockfile, _FakeLock(), None, None
    )
    return incoming, killed


@pytest.mark.parametrize(
    "results",
    [{100: True, 200: False}, {100: False, 200: True}],
    ids=["success-then-failure", "failure-then-success"],
)
def test_one_closed_instance_is_enough(monkeypatch, fake_win32, results):
    """A failed taskkill after (or before) a successful one doesn't undo it."""
    incoming, killed = _terminate(monkeypatch, fake_win32, results)

    assert killed == [100, 200]
    assert incoming == "ok"


def test_no_instance_closed_refuses_to_start(monkeypatch, fake_win32):
    """If every taskkill failed the running instance is still there."""
    incoming, _ = _terminate(monkeypatch, fake_win32, {100: False, 200: False})

    assert incoming is False
