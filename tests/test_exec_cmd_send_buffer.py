"""Tests for the keystroke hand-off in the ``Worker.exec_cmd()`` read loop.

Issue #1156: a keystroke that couldn't be delivered to an Argyll measurement
command (e.g. wexpect failing to attach to the child console on Windows 11) was
dropped silently, leaving ``dispread`` waiting at its "hit a key" prompt
forever. The abort keystrokes ``quit_terminate_cmd()`` queues were never
delivered to such a silent subprocess either, because the loop only sent the
buffer after a pattern match.
"""

from __future__ import annotations

import os
import sys
import threading
import time

import pytest

from DisplayCAL import wexpect
from DisplayCAL import worker as worker_module
from DisplayCAL.worker import Worker

KEYHIT_PROMPT = " or Q to "


class _FakeMeasureProcess:
    """Stand-in for a ``wexpect.spawn`` handle of a measurement command.

    Each ``expect()`` call consumes the next scripted step: either the value
    to expose as ``after`` (a pattern string, ``wexpect.TIMEOUT`` or
    ``wexpect.EOF``) or a callable returning it, to act at that point.
    """

    def __init__(self, script):
        self._script = list(script)
        self.after = None
        self.before = ""
        self.exitstatus = 0
        self.logfile_read = None
        self.pid = os.getpid()
        self.sent = []
        self._alive = True

    def expect(self, patterns, timeout=None):  # noqa: ARG002
        step = self._script.pop(0)
        if callable(step) and not isinstance(step, type):
            step = step()
        self.after = step
        if step is wexpect.EOF:
            self._alive = False
        return 0

    def isalive(self):
        return self._alive

    def send(self, data):
        self.sent.append(data)

    def interact(self):
        pass


@pytest.fixture
def measure_worker(tmp_path, monkeypatch):
    """A Worker set up to run a fake ``dispread`` through the wexpect path.

    ``exec_cmd`` sets and removes Argyll environment variables for real, so
    the environment is restored afterwards.
    """
    saved_environ = dict(os.environ)
    monkeypatch.setattr(worker_module, "dbus_session", None, raising=False)
    # No caffeinate on macOS, it would wait on the fake PID.
    monkeypatch.setattr(worker_module, "which", lambda *args, **kwargs: None)
    exe = tmp_path / ("dispread.exe" if sys.platform == "win32" else "dispread")
    exe.write_text("")
    worker = Worker()
    worker.argyll_version = [3, 5, 0]
    yield worker, str(exe)
    os.environ.clear()
    os.environ.update(saved_environ)


def _run(worker, exe, fake_process, monkeypatch):
    monkeypatch.setattr(wexpect, "spawn", lambda *args, **kwargs: fake_process)
    return worker.exec_cmd(exe, ["-v", "name"], skip_scripts=True, silent=True)


def test_failed_keystroke_is_retried_on_timeout(measure_worker, monkeypatch):
    """A keystroke that failed to send is retried, not dropped (issue #1156)."""
    worker, exe = measure_worker
    original_safe_send = worker._safe_send
    failures = [True]

    def flaky_safe_send(data, retry=3, obfuscate=False, quiet=False):
        if failures:
            failures.pop()
            return False
        return original_safe_send(data, retry=retry, obfuscate=obfuscate, quiet=quiet)

    monkeypatch.setattr(worker, "_safe_send", flaky_safe_send)

    def prompt():
        worker.send_buffer = " "
        return KEYHIT_PROMPT

    fake_process = _FakeMeasureProcess(
        [prompt, wexpect.TIMEOUT, wexpect.TIMEOUT, wexpect.EOF]
    )

    assert _run(worker, exe, fake_process, monkeypatch) is True
    assert fake_process.sent in ([b" "], [" "])
    assert worker.send_buffer is None


def test_abort_keystroke_is_sent_to_silent_subprocess(measure_worker, monkeypatch):
    """Abort keys reach a subprocess that prints nothing (issue #1156)."""
    worker, exe = measure_worker

    def abort():
        # What abort_subprocess() / quit_terminate_cmd() do from other threads
        worker.subprocess_abort = True
        worker.safe_send("\x1b")
        return wexpect.TIMEOUT

    fake_process = _FakeMeasureProcess([abort, wexpect.EOF])

    _run(worker, exe, fake_process, monkeypatch)

    assert fake_process.sent in ([b"\x1b"], ["\x1b"])
    assert worker.send_buffer is None


def test_pending_keystroke_waits_for_prompt_on_timeout(measure_worker, monkeypatch):
    """Without a failed send or an abort, a timeout doesn't send the buffer.

    A keystroke queued ahead of its prompt (e.g. by the delayed
    ``instrument_on_screen_continue``) must still wait for the prompt, so
    Argyll's ``empty_con_chars()`` before the prompt doesn't swallow it.
    """
    worker, exe = measure_worker

    def queue_key():
        worker.safe_send(" ")
        return wexpect.TIMEOUT

    fake_process = _FakeMeasureProcess([queue_key, wexpect.TIMEOUT, KEYHIT_PROMPT, wexpect.EOF])

    sent_at_prompt = []
    original_safe_send = worker._safe_send

    def recording_safe_send(data, retry=3, obfuscate=False, quiet=False):
        sent_at_prompt.append(fake_process.after)
        return original_safe_send(data, retry=retry, obfuscate=obfuscate, quiet=quiet)

    monkeypatch.setattr(worker, "_safe_send", recording_safe_send)

    _run(worker, exe, fake_process, monkeypatch)

    assert sent_at_prompt == [KEYHIT_PROMPT]
    assert fake_process.sent in ([b" "], [" "])


def test_send_pending_buffer_keeps_buffer_on_failure(monkeypatch):
    """A failed send keeps the buffer and logs a warning."""
    worker = Worker()
    worker.send_buffer = " "
    monkeypatch.setattr(worker, "_safe_send", lambda data, quiet=False: False)
    logged = []
    monkeypatch.setattr(worker, "log", lambda *args, **kwargs: logged.append(args))

    assert worker._send_pending_buffer("dispread") is False
    assert worker.send_buffer == " "
    assert any("couldn't send key(s) ' ' to dispread" in str(args) for args in logged)


def test_send_pending_buffer_keeps_newer_keystroke(monkeypatch):
    """A keystroke queued by another thread during the send is not discarded."""
    worker = Worker()
    worker.send_buffer = " "

    def safe_send(data, quiet=False):
        worker.send_buffer = "\x1b"
        return True

    monkeypatch.setattr(worker, "_safe_send", safe_send)

    assert worker._send_pending_buffer("dispread") is True
    assert worker.send_buffer == "\x1b"


def test_send_pending_buffer_limits_failure_logging(monkeypatch):
    """A send that keeps failing is only logged in full every Nth attempt."""
    worker = Worker()
    worker.send_buffer = " "
    quiet_flags = []

    def failing_safe_send(data, quiet=False):
        quiet_flags.append(quiet)
        return False

    monkeypatch.setattr(worker, "_safe_send", failing_safe_send)
    logged = []
    monkeypatch.setattr(worker, "log", lambda *args, **kwargs: logged.append(args))

    attempts = worker_module.SEND_FAILURE_LOG_INTERVAL * 2 + 1
    for _ in range(attempts):
        assert worker._send_pending_buffer("dispread") is False

    # Attempts 1, N + 1 and 2N + 1 are logged in full, the rest quietly
    assert quiet_flags.count(False) == 3
    assert quiet_flags[0] is False
    assert quiet_flags[worker_module.SEND_FAILURE_LOG_INTERVAL] is False
    warnings = [args for args in logged if "couldn't send key(s)" in str(args)]
    assert len(warnings) == 3
    assert worker._send_failures == attempts

    monkeypatch.setattr(worker, "_safe_send", lambda data, quiet=False: True)
    assert worker._send_pending_buffer("dispread") is True
    assert worker._send_failures == 0
    assert worker.send_buffer is None
    assert any(f"after {attempts:d} failed attempt(s)" in str(args) for args in logged)


def _make_wtty(monkeypatch, written, switch_back):
    """Return a ``wexpect.Wtty`` whose console calls are stubbed out."""

    class _ConsoleInput:
        def WriteConsoleInput(self, records):  # noqa: N802
            written.extend(records)
            return len(records)

    wtty = object.__new__(wexpect.Wtty)
    wtty._Wtty__consin = _ConsoleInput()
    monkeypatch.setattr(wtty, "createKeyEvent", lambda char: char, raising=False)
    monkeypatch.setattr(wtty, "switchTo", lambda *args, **kwargs: None, raising=False)
    monkeypatch.setattr(wtty, "switchBack", switch_back, raising=False)
    monkeypatch.setattr(wexpect, "log", lambda *args, **kwargs: None)
    return wtty


def test_wtty_write_succeeds_when_switch_back_fails(monkeypatch):
    """Keys already written aren't reported as failed (issue #1156).

    Otherwise ``Worker._send_pending_buffer`` keeps the keystroke and sends it
    to the child a second time.
    """
    written = []

    def failing_switch_back():
        raise OSError("AttachConsole failed")

    wtty = _make_wtty(monkeypatch, written, failing_switch_back)

    assert wtty.write(" ") == 1
    assert written == [" "]


def test_wtty_write_raises_when_write_fails(monkeypatch):
    """A failed ``WriteConsoleInput`` is still reported to the caller."""
    switched_back = []
    wtty = _make_wtty(monkeypatch, [], lambda: switched_back.append(True))

    class _BrokenConsoleInput:
        def WriteConsoleInput(self, records):  # noqa: N802
            raise OSError("write failed")

    wtty._Wtty__consin = _BrokenConsoleInput()

    with pytest.raises(OSError, match="write failed"):
        wtty.write(" ")
    assert switched_back == [True]


class _StuckProcess(_FakeMeasureProcess):
    """A subprocess that never prints anything and ignores all keystrokes."""

    def __init__(self, killable=True, before=""):
        super().__init__([])
        self.before = before
        self.killable = killable
        self.terminate_calls = 0

    def expect(self, patterns, timeout=None):  # noqa: ARG002
        time.sleep(0.01)
        self.after = wexpect.TIMEOUT if self._alive else wexpect.EOF
        return 0

    def terminate(self, force=False):  # noqa: ARG002
        self.terminate_calls += 1
        if self.killable:
            self._alive = False
            self.exitstatus = 1
        return self.killable


def _run_in_thread(worker, exe, spawn, monkeypatch):
    """Run ``exec_cmd()`` in a thread standing in for the producer."""
    monkeypatch.setattr(wexpect, "spawn", spawn)
    results = []
    thread = threading.Thread(
        target=lambda: results.append(
            worker.exec_cmd(exe, ["-v", "name"], skip_scripts=True, silent=True)
        ),
        daemon=True,
    )
    worker.thread = thread
    thread.start()
    return thread, results


@pytest.fixture
def short_waits(monkeypatch):
    """Don't wait for real, and run the termination without a ``wx.App``."""
    monkeypatch.setattr(worker_module, "ABORT_TIMEOUT", 0)
    monkeypatch.setattr(worker_module, "ABORT_TIMEOUT_INSTRUMENT_SETUP", 0)
    monkeypatch.setattr(Worker, "_wait_for_exit", lambda *args: None)
    monkeypatch.setattr(worker_module.wx, "GetApp", lambda: None)


@pytest.mark.usefixtures("short_waits")
def test_abort_while_subprocess_is_starting(measure_worker, monkeypatch):
    """An abort before the subprocess exists still ends it (issue #1178)."""
    worker, exe = measure_worker
    process = _StuckProcess()
    spawning = threading.Event()
    proceed = threading.Event()

    def slow_spawn(*args, **kwargs):  # noqa: ARG001
        spawning.set()
        proceed.wait(10)
        return process

    thread, results = _run_in_thread(worker, exe, slow_spawn, monkeypatch)
    assert spawning.wait(10)
    # What abort_subprocess() does, but waiting for it to complete
    worker.abort_requested = worker.subprocess_abort = worker.thread_abort = True
    worker.quit_terminate_consumer(
        worker_module._DirectResult(worker.quit_terminate_cmd())
    )
    assert worker.subprocess_abort is True
    proceed.set()
    thread.join(10)

    assert not thread.is_alive()
    assert results == [False]
    assert process.terminate_calls == 1


@pytest.mark.usefixtures("short_waits")
def test_unkillable_subprocess_does_not_block_forever(measure_worker, monkeypatch):
    """``exec_cmd()`` gives up on a process that can't be ended (issue #1178)."""
    worker, exe = measure_worker
    process = _StuckProcess(killable=False)
    thread, results = _run_in_thread(
        worker, exe, lambda *args, **kwargs: process, monkeypatch
    )
    deadline = time.time() + 10
    while getattr(worker, "subprocess", None) is not process:
        assert time.time() < deadline
        time.sleep(0.01)
    worker.abort_subprocess()
    thread.join(10)

    assert not thread.is_alive()
    assert isinstance(results[0], Exception)
    assert "Couldn't terminate" in str(results[0])
    assert worker.subprocess is None


def test_skipped_command_after_abort_is_not_successful(measure_worker, monkeypatch):
    """A command skipped due to an abort doesn't report a stale success."""
    worker, exe = measure_worker
    worker.retcode = 0
    worker.subprocess_abort = True

    def spawn(*args, **kwargs):
        raise AssertionError("must not be started")

    monkeypatch.setattr(wexpect, "spawn", spawn)
    assert worker.exec_cmd(exe, ["-v", "x"], skip_scripts=True, silent=True) is False


def test_abort_flag_is_cleared_without_running_producer(measure_worker):
    """Without a running producer, a completed abort doesn't affect later commands."""
    worker, _exe = measure_worker
    worker.thread = None
    worker.subprocess_abort = True
    worker.quit_terminate_consumer(worker_module._DirectResult(True))
    assert worker.subprocess_abort is False


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("Setting up the instrument", 10),
        ("Setting up the instrument\r\n^[^[", 10),
        (b"Setting up the instrument\r\n", 10),
        ("Setting up the instrument\r\nPlace instrument on test window", 20),
        ("Patch 1 of 10", 20),
        ("", 20),
        (None, 20),
        (wexpect.TIMEOUT, 20),
    ],
)
def test_abort_timeout_is_short_only_during_instrument_setup(
    measure_worker, output, expected
):
    """Only a process stuck in the instrument setup is terminated early."""
    worker, _exe = measure_worker
    assert worker._get_abort_timeout(_StuckProcess(before=output)) == expected
