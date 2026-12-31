"""Run a command connected through pipes and interact with it while it runs.

Used for the ArgyllCMS tools and ``sudo``. The ArgyllCMS tools can be driven
without a terminal if ``ARGYLL_NOT_INTERACTIVE`` is set, reliably so on Windows
since ArgyllCMS 3.2.0: they read the keys from stdin then, and end progress
lines with a line feed instead of a carriage return.
"""

from __future__ import annotations

import codecs
import contextlib
import re
import signal
import subprocess as sp
import sys
import threading
import time
from typing import Any

# Output that doesn't end with a line feed is complete, for example a prompt,
# if nothing follows it for this time (seconds). Under Windows, the output of
# a tool may arrive one character at a time.
QUIET_TIME = 0.03

READ_SIZE = 4096


class EOF(Exception):  # noqa: N818
    """The command closed its output, usually because it exited."""


class TIMEOUT(Exception):  # noqa: N818
    """None of the patterns were found in time."""


class PipeProcess:
    r"""A running command, its output and input connected through pipes.

    ``stderr`` is merged into the output.

    Attributes:
        after (None | str | type): What the last :meth:`expect` found: the
            matching text, :class:`EOF` or :class:`TIMEOUT`.
        before (str): The output before :attr:`after`.
        exitstatus (None | int): The exit status, set by :meth:`isalive`.
        logfile_read: A file-like object all output is written to as text, with
            ``\r\n`` line endings. Written to by the thread that calls
            :meth:`expect`.

    Args:
        cmdline (list[str]): The command and its arguments.
        cwd (None | str): The working directory of the command.
        encoding (str): The encoding of the output and the input.
    """

    def __init__(
        self, cmdline: list[str], cwd: None | str = None, encoding: str = "utf-8"
    ) -> None:
        self.after: None | str | type = None
        self.before = ""
        self.exitstatus: None | int = None
        self.logfile_read: Any = None
        self.encoding = encoding
        kwargs = {}
        if sys.platform == "win32":
            # Not STARTUPINFO with SW_HIDE, it can hide the window that shows
            # the test patches as well
            kwargs["creationflags"] = sp.CREATE_NO_WINDOW
        else:
            # Don't pass on a Ctrl+C in the terminal DisplayCAL runs in, and
            # don't let sudo find that terminal
            kwargs["start_new_session"] = True
        self._process = sp.Popen(
            cmdline,
            stdin=sp.PIPE,
            stdout=sp.PIPE,
            stderr=sp.STDOUT,
            bufsize=0,
            cwd=cwd,
            **kwargs,
        )
        self.pid = self._process.pid
        self._buffer = ""
        self._decoder = codecs.getincrementaldecoder(encoding)("replace")
        self._pending = b""
        self._eof = False
        self._changed = threading.Condition()
        self._reader = threading.Thread(
            target=self._read_output, name=f"PipeProcess-{self.pid}", daemon=True
        )
        self._reader.start()

    def _read_output(self) -> None:
        """Collect the output (reader thread)."""
        with contextlib.suppress(OSError, ValueError):
            while data := self._process.stdout.read(READ_SIZE):
                with self._changed:
                    self._pending += data
                    self._changed.notify_all()
        with self._changed:
            self._eof = True
            self._changed.notify_all()
        self._process.stdout.close()

    def _read_text(self, timeout: float) -> str:
        """Wait for output and return it.

        Args:
            timeout (float): How long to wait for output, in seconds.

        Raises:
            EOF: If there is no more output.
            TIMEOUT: If there was no output in time.

        Returns:
            str: The new output.
        """
        with self._changed:
            self._changed.wait_for(lambda: self._pending or self._eof, timeout)
            if not self._pending:
                if self._eof:
                    raise EOF
                raise TIMEOUT
            while not self._eof and not self._pending.endswith(b"\n"):
                size = len(self._pending)
                if not self._changed.wait_for(
                    lambda size=size: len(self._pending) > size or self._eof,
                    QUIET_TIME,
                ):
                    break
            data = self._pending
            self._pending = b""
        text = self._decoder.decode(data)
        return text.replace("\r\n", "\n").replace("\n", "\r\n")

    def expect(self, patterns: list[str | type], timeout: float = 30) -> int:
        """Read the output until one of the patterns is found.

        Args:
            patterns (list[str | type]): Regular expressions, and optionally
                :class:`EOF` and :class:`TIMEOUT`.
            timeout (float): How long to wait, in seconds.

        Raises:
            EOF: If the output ended and ``EOF`` isn't in ``patterns``.
            TIMEOUT: If no pattern was found in time and ``TIMEOUT`` isn't in
                ``patterns``.

        Returns:
            int: The index of the pattern that was found first in the output.
        """
        end = time.monotonic() + timeout
        while True:
            matches = [
                (match.start(), index, match)
                for index, pattern in enumerate(patterns)
                if isinstance(pattern, str)
                and (match := re.search(pattern, self._buffer))
            ]
            if matches:
                _start, index, match = min(matches, key=lambda item: item[:2])
                self.before = self._buffer[: match.start()]
                self.after = match.group()
                self._buffer = self._buffer[match.end() :]
                return index
            try:
                text = self._read_text(max(end - time.monotonic(), 0))
            except (EOF, TIMEOUT) as exception:
                self.before = self._buffer
                self.after = type(exception)
                if self.after is EOF:
                    self._buffer = ""
                if self.after not in patterns:
                    raise
                return patterns.index(self.after)
            self._buffer += text
            if self.logfile_read is not None:
                self.logfile_read.write(text)
                self.logfile_read.flush()

    def send(self, text: str) -> None:
        """Write text to the input of the command.

        Args:
            text (str): The text.
        """
        self._process.stdin.write(text.encode(self.encoding, "replace"))

    def send_key(self, key: str) -> None:
        """Send a keystroke to an ArgyllCMS tool.

        Under Windows, the tools wait for a line feed after the key. Elsewhere
        they don't need one, and could mistake it for another key.

        Args:
            key (str): The key.
        """
        self.send(f"{key}\n" if sys.platform == "win32" else key)

    def isalive(self) -> bool:
        """Return whether the command is still running."""
        self.exitstatus = self._process.poll()
        return self.exitstatus is None

    def _signal(self, sig: int) -> None:
        """Send a signal, or close the input if that isn't permitted.

        ``sudo`` runs as root, so it can't be signalled, but it gives up if it
        can't read a password.

        Args:
            sig (int): The signal.
        """
        try:
            self._process.send_signal(sig)
        except PermissionError:
            self.close_input()

    def close_input(self) -> None:
        """Close the input of the command, there is nothing more to read."""
        with contextlib.suppress(OSError):
            self._process.stdin.close()

    def sendintr(self) -> None:
        """Interrupt the command, like Ctrl+C in a terminal."""
        if sys.platform == "win32":
            # There is no console a Ctrl+C could be sent to
            self._process.terminate()
        else:
            self._signal(signal.SIGINT)

    def terminate(self, force: bool = False) -> bool:
        """Terminate the command.

        Args:
            force (bool): Whether to kill it if it doesn't exit by itself.

        Returns:
            bool: True if the command is no longer running.
        """
        self._signal(signal.SIGTERM)
        with contextlib.suppress(sp.TimeoutExpired):
            self._process.wait(0.5)
        if force and self.isalive() and sys.platform != "win32":
            self._signal(signal.SIGKILL)
            with contextlib.suppress(sp.TimeoutExpired):
                self._process.wait(0.5)
        return not self.isalive()
