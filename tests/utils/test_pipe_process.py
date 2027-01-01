"""Tests for running commands connected through pipes (issue #1160)."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

from displaycal.worker import process as worker_module
from displaycal.system.sudo import Sudo
from displaycal.utils.pipe_process import EOF, TIMEOUT, PipeProcess
from displaycal.utils.strings import split_command_line
from displaycal.worker import Worker
from displaycal.worker.output import ProgressFilter


class _Log:
    def __init__(self):
        self.chunks = []

    def write(self, text):
        self.chunks.append(text)

    def flush(self):
        pass

    @property
    def text(self):
        return "".join(self.chunks)


@pytest.fixture
def run():
    """Return a function that runs Python code in a :class:`PipeProcess`."""
    processes = []

    def _run(code, **kwargs):
        code = "import os, sys, time, signal\n" + code
        process = PipeProcess([sys.executable, "-u", "-c", code], **kwargs)
        process.logfile_read = _Log()
        processes.append(process)
        return process

    yield _run
    for process in processes:
        process.terminate(force=True)


def _wait_for_exit(process):
    deadline = time.monotonic() + 10
    while process.isalive():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_expect_finds_the_first_pattern_in_the_output(run):
    process = run("print('one two'); print('three'); sys.exit(3)")
    assert process.expect(["three", "t.o", EOF]) == 1
    assert process.after == "two"
    assert process.before == "one "
    assert process.expect(["three", EOF]) == 0
    assert process.expect(["three", EOF]) == 1
    assert process.after is EOF
    _wait_for_exit(process)
    assert process.exitstatus == 3
    assert process.logfile_read.text == "one two\r\nthree\r\n"


def test_expect_times_out_and_keeps_the_output(run):
    process = run("print('silent', end=''); sys.stdin.read()")
    start = time.monotonic()
    assert process.expect(["nothing", EOF, TIMEOUT], timeout=1.0) == 2
    assert time.monotonic() - start < 5
    assert process.after is TIMEOUT
    assert process.isalive()
    # Not lost for the next call
    assert process.expect(["silent"]) == 0


def test_expect_raises_what_is_not_expected(run):
    process = run("sys.stdin.read(1)")
    with pytest.raises(TIMEOUT):
        process.expect(["nothing"], timeout=0.1)
    process.send("x")
    with pytest.raises(EOF):
        process.expect(["nothing"])


def test_output_written_in_pieces_is_joined(run):
    """Under Windows, unbuffered output may arrive character by character."""
    process = run(
        "for c in 'Result is XYZ: 1.0 2.0 3.0\\n':\n"
        "    os.write(1, c.encode()); time.sleep(0.001)"
    )
    process.expect([EOF])
    assert process.logfile_read.chunks == ["Result is XYZ: 1.0 2.0 3.0\r\n"]


def test_stderr_and_undecodable_output_are_included(run):
    process = run("os.write(2, b'caf\\xc3\\xa9 \\xff\\n')")
    process.expect([EOF])
    assert process.before == "café \ufffd\r\n"


def test_keys_are_sent(run):
    process = run("print('Hit Esc or Q to abort: ', end=''); print(os.read(0, 10))")
    process.expect([" or Q to "])
    process.send_key(" ")
    process.expect([EOF])
    # Only the ArgyllCMS tools for Windows need, and discard, the line feed
    assert process.before.strip().endswith(
        r"b' \n'" if sys.platform == "win32" else "b' '"
    )


@pytest.mark.skipif(sys.platform == "win32", reason="Signals are for POSIX only")
def test_terminate(run):
    process = run(
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready'); time.sleep(60)"
    )
    process.expect(["ready"])
    assert process.terminate() is False
    assert process.terminate(force=True) is True
    assert process.exitstatus == -9


def test_sendintr(run):
    # It's ignored in a child of a shell's background job by default
    process = run(
        "signal.signal(signal.SIGINT, signal.default_int_handler)\n"
        "print('ready'); time.sleep(60)"
    )
    process.expect(["ready"])
    process.sendintr()
    process.expect([EOF])
    _wait_for_exit(process)
    assert process.exitstatus != 0


def test_arguments_arrive_unchanged():
    """Paths with spaces and special characters need no quoting."""
    args = ["C:\\Program Files\\linear.cal", "-P0.5,0.5,1", "a & b (c)", "d\\ e\\"]
    code = "import sys; print(ascii(sys.argv[1:]))"
    process = PipeProcess([sys.executable, "-u", "-c", code, *args])
    process.expect([EOF], timeout=30)
    assert process.before.strip() == ascii(args)


def test_missing_command_raises():
    with pytest.raises(OSError):
        PipeProcess(["/nonexistent/command"])


def test_progress_filter_keeps_the_last_progress_line():
    log = _Log()
    progress_filter = ProgressFilter(log)
    for line in (
        "Setting up the instrument",
        "patch 1 of 3",
        "patch 2 of 3",
        "patch 3 of 3",
        "Done",
        "/ Current Br 1.0",
        "\\ Current Br 2.0",
    ):
        progress_filter.write(line)
    progress_filter.finish()
    progress_filter.finish()
    assert log.chunks == [
        "Setting up the instrument",
        "patch 3 of 3",
        "Done",
        "\\ Current Br 2.0",
    ]


# --- exec_cmd() with a stand-in for dispread ---------------------------------

DISPREAD = """#!{python} -u
import os, sys
assert os.environ["ARGYLL_NOT_INTERACTIVE"] == "1"
print("Setting up the instrument")
print("Hit Esc or Q to give up, any other key to continue:", end="")
key = os.read(0, 3)
if key[:1] == b"\\x1b":
    print("\\nUser Aborted")
    sys.exit(1)
for i in range(1, 6):
    print(f"\\npatch {{i}} of 5", end="")
print("\\nThe instrument can be removed from the screen.")
"""


@pytest.fixture
def dispread(tmp_path, monkeypatch):
    """Return a worker and the path of a script that acts like ``dispread``."""
    if sys.platform == "win32":
        pytest.skip("Scripts can't be run like an executable")
    environ = dict(os.environ)
    monkeypatch.setattr(worker_module, "dbus_session", None, raising=False)
    monkeypatch.setattr(worker_module, "which", lambda *args, **kwargs: None)
    exe = tmp_path / "dispread"
    exe.write_text(DISPREAD.format(python=sys.executable))
    exe.chmod(0o755)
    worker = Worker()
    worker.argyll_version = [3, 5, 0]
    yield worker, str(exe)
    os.environ.clear()
    os.environ.update(environ)


@pytest.mark.parametrize("key, result", [(" ", True), ("\x1b", False)])
def test_exec_cmd_answers_a_prompt(dispread, monkeypatch, key, result):
    worker, exe = dispread
    logged = []
    monkeypatch.setattr(worker_module, "LOG", logged.append)
    monkeypatch.setattr(sys, "stdout", None)

    def press_key():
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            process = getattr(worker, "subprocess", None)
            if getattr(process, "after", None) == " or Q to ":
                worker.safe_send(key)
                return
            time.sleep(0.01)

    threading.Thread(target=press_key, daemon=True).start()
    returned = worker.exec_cmd(exe, ["-v", "name"], skip_scripts=True, silent=True)
    assert returned is result or (not result and returned is not True)
    assert worker.retcode == (0 if result else 1)
    if result:
        assert "patch 5 of 5" in worker.output
        lines = "\n".join(logged)
        assert "Patch 5 of 5" in lines
        assert "Patch 4 of 5" not in lines


# --- Sudo with a stand-in ----------------------------------------------------

SUDO = """#!{python} -u
import sys
args = sys.argv[1:]
if args[0] == "-K":
    sys.exit(0)
assert args[:3] == ["-S", "-p", "Password:"], args
for i in range(3):
    print("Password:", end="", file=sys.stderr)
    line = sys.stdin.readline()
    if not line:
        sys.exit("sudo: no password was provided")
    if line == "secret\\n":
        if args[3] == "-l":
            print("/usr/bin/thing")
        sys.exit(0)
    print("Sorry, try again.", file=sys.stderr)
sys.exit("sudo: 3 incorrect password attempts")
"""


@pytest.fixture
def sudo(tmp_path):
    if sys.platform == "win32":
        pytest.skip("There is no sudo")
    exe = tmp_path / "sudo"
    exe.write_text(SUDO.format(python=sys.executable))
    exe.chmod(0o755)
    sudo = Sudo()
    sudo.sudo = str(exe)
    sudo.availoptions = {"K": True, "l [command]": True}
    return sudo


def test_sudo_accepts_the_password_after_a_wrong_one(sudo):
    answers = iter(["wrong", "secret"])
    messages = []

    def prompt(message):
        messages.append(message)
        return next(answers)

    result, pwd = sudo.authenticate(["thing"], prompt)
    assert result == "/usr/bin/thing"
    assert pwd == "secret"
    assert "Sorry, try again." in messages[1]


def test_sudo_gives_up_after_too_many_wrong_passwords(sudo):
    result, _pwd = sudo.authenticate(["thing"], lambda message: "wrong")
    assert not result
    assert "3 incorrect password attempts" in str(result)


def test_sudo_is_ended_if_the_user_cancels(sudo):
    assert sudo.authenticate(["thing"], lambda message: None)[0] is False
    assert not sudo.subprocess.isalive()


def test_sudo_is_ended_if_it_exits_after_closing_its_output(sudo):
    exe = Path(sudo.sudo)
    exe.write_text(
        exe.read_text().replace(
            'sys.exit("sudo: no password was provided")',
            "import os, time; os.close(1); os.close(2); time.sleep(0.5); os._exit(1)",
        )
    )
    assert sudo.authenticate(["thing"], lambda message: None)[0] is False
    assert not sudo.subprocess.isalive()


def test_sudo_does_not_allow_with_a_wrong_password(sudo):
    assert not sudo.is_allowed(["thing"], "wrong")
    assert sudo.is_allowed(["thing"], "secret") == "/usr/bin/thing"


@pytest.mark.parametrize(
    "line, expected",
    [
        ("a b  c", ["a", "b", "c"]),
        ('load "my file.icc"', ["load", "my file.icc"]),
        ("load 'my file.icc' now", ["load", "my file.icc", "now"]),
        (r"my\ file", ["my file"]),
        ("", []),
    ],
)
def test_split_command_line(line, expected):
    assert split_command_line(line) == expected
