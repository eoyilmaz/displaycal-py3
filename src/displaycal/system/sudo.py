"""Run commands with elevated privileges through ``sudo``."""

from __future__ import annotations

import re
import subprocess as sp
from collections import UserString
from time import sleep, time

from displaycal import localization as lang
from displaycal.config import ENC
from displaycal.options import DEBUG
from displaycal.utils.os_util import which
from displaycal.utils.pipe_process import EOF, TIMEOUT, PipeProcess
from displaycal.utils.strings import safe_str


class StringWithLengthOverride(UserString):
    """Allow defined behavior in comparisons and when evaluating length."""

    def __init__(self, seq, length=None):
        UserString.__init__(self, seq)
        if length is None:
            length = len(seq)
        self.length = length

    def __len__(self) -> int:
        """Return the length of the string.

        Returns:
            int: The length of the string.
        """
        return self.length


class Sudo:
    """Determine if a command can be run via sudo."""

    def __init__(self):
        self.availoptions = {}
        self.sudo = which("sudo")
        if self.sudo:
            # Determine available sudo options
            man = which("man")
            if man:
                manproc = sp.Popen([man, "sudo"], stdout=sp.PIPE, stderr=sp.PIPE)
                # Strip formatting
                stdout = re.sub(b".\x08", b"", manproc.communicate()[0])
                self.availoptions = {
                    "E": bool(re.search(rb"-E\W", stdout)),
                    "l [command]": bool(re.search(rb"-l\W(?:.*?\W)?command\W", stdout)),
                    "K": bool(re.search(rb"-K\W", stdout)),
                    "k": bool(re.search(rb"-k\W", stdout)),
                }
            if DEBUG:
                print(
                    "[D] Available sudo options:",
                    ", ".join(
                        [
                            option
                            for option in list(self.availoptions.keys())
                            if self.availoptions[option]
                        ]
                    ),
                )

    def __len__(self) -> int:
        """Return 1 if sudo is available, otherwise 0.

        Returns:
            int: 1 if sudo is available, otherwise 0.
        """
        return int(bool(self.sudo))

    def __str__(self) -> str:
        """Return the sudo command with options.

        Returns:
            str: The sudo command with options.
        """
        return str(self.sudo or "")

    def _spawn(self, args):
        """Run sudo, it asks for the password with ``Password:``.

        Args:
            args (list[str]): The arguments for sudo.

        Returns:
            PipeProcess: The running sudo.
        """
        self.subprocess = PipeProcess(
            [safe_str(self.sudo), "-S", "-p", "Password:", *args], encoding=ENC
        )
        return self.subprocess

    def _wait(self):
        """Wait until sudo asks for the password, exits, or 10 seconds passed."""
        self.subprocess.expect(["Password:", EOF, TIMEOUT], timeout=10)
        if self.subprocess.after is EOF:
            self._wait_for_exit()

    def _wait_for_exit(self):
        """Wait until sudo exits after it closed its output, or 10 seconds passed."""
        ts = time()
        while self.subprocess.isalive() and time() - ts < 10:
            sleep(0.01)

    def _terminate(self):
        """Terminate running sudo subprocess."""
        # It gives up if it can't read a password
        self.subprocess.close_input()
        self.subprocess.expect([EOF, TIMEOUT], timeout=10)
        if self.subprocess.after is TIMEOUT:
            print("Warning: sudo timed out")
            if not self.subprocess.terminate(force=True):
                print("Warning: Couldn't terminate timed-out sudo subprocess")
        else:
            print(self.subprocess.before.strip())
            self._wait_for_exit()

    def authenticate(self, args, prompt):
        """Authenticate for a given command.

        The return value will be a tuple (auth_successful, password).

        auth_successful will be a custom class that will always have length 0 if
        authentication was not successful or the command is not allowed (even
        if the actual string length is non-zero), thus allowing for easy
        boolean comparisons.

        Args:
            args (list): The command and its arguments to authenticate for.
            prompt (Callable[[str], str | None] | None): Called with the prompt
                message, returns the entered password, or None if the user
                cancelled (``displaycal.ui.worker_runner.PasswordPromptAdapter``).
                Without one, authentication fails.

        """
        # Authentication using sudo is pretty convoluted if dealing with
        # platform and configuration differences. Ask for a password by first
        # clearing any cached credentials (sudo -K) so that sudo is guaranteed
        # to ask for a password if a command is run through it, then we spawn
        # sudo true (with true being the standard GNU utility that always
        # has an exit status of 0) and expect the password prompt. The user
        # is then given the opportunity to enter a password, which is then fed
        # to sudo. If sudo exits with a status of 0, the password must have
        # been accepted, but we still don't know for sure if our command is
        # allowed, so we run sudo -l <command> to determine if it is
        # indeed allowed.
        pwd = ""
        if prompt is None:
            return (
                StringWithLengthOverride("No way to ask for the password", 0),
                pwd,
            )
        # Remove cached credentials
        self.kill()
        sudo_args = ["true"]
        try:
            p = self._spawn(sudo_args)
        except Exception as exception:
            return (
                StringWithLengthOverride(
                    "Could not run {} {}: {}".format(
                        self.sudo, " ".join(sudo_args), exception
                    ),
                    0,
                ),
                pwd,
            )
        self._wait()
        # We need to call isalive() to set the exitstatus
        msg = lang.getstr("dialog.enter_password")
        while p.isalive() and p.after == "Password:":
            # Ask for password
            entered = prompt(msg)
            pwd = entered or ""
            if entered is None:
                self._terminate()
                return False, pwd
            p.send(f"{pwd}\n")
            self._wait()
            if p.after == "Password:":
                msg = lang.getstr("dialog.enter_password")
                errstr = p.before.strip()
                if errstr:
                    print(errstr)
                    msg = f"{errstr}\n\n{msg}"
        if p.after is TIMEOUT:
            print("Error: sudo timed out")
            if not p.terminate(force=True):
                print("Warning: Couldn't terminate timed-out sudo subprocess")
            return StringWithLengthOverride("sudo timed out", 0), pwd
        if p.exitstatus != 0:
            return (
                StringWithLengthOverride(
                    p.before.strip()
                    or (f"sudo exited prematurely with status {p.exitstatus}"),
                    0,
                ),
                pwd,
            )
        # Password was accepted, check if command is allowed
        return self.is_allowed(args, pwd), pwd

    def is_allowed(self, args=None, pwd=""):
        """Check if a command is allowed via sudo.

        Return either a string listing allowed and forbidden commands, or the
        fully-qualified path of the command along with any arguments, or an error
        message in case the command is not allowed, or False if the password was not
        accepted.

        The returned error is a custom class that will always have length 0
        if the command is not allowed (even if the actual string length is
        non-zero), thus allowing for easy boolean comparisons.
        """
        sudo_args = ["-l"]
        # Set sudo args based on available options
        if self.availoptions.get("l [command]") and args:
            sudo_args += args
        try:
            p = self._spawn(sudo_args)
        except Exception as exception:
            return StringWithLengthOverride(
                "Could not run {} {}: {}".format(
                    self.sudo, " ".join(sudo_args), exception
                ),
                0,
            )
        self._wait()
        # We need to call isalive() to set the exitstatus
        while p.isalive() and p.after == "Password:":
            p.send(f"{pwd}\n")
            self._wait()
            if p.after == "Password:":
                # Password was not accepted
                self._terminate()
                return StringWithLengthOverride(p.before.strip(), 0)
        if p.after is TIMEOUT:
            print("Error: sudo timed out")
            if not p.terminate(force=True):
                print("Warning: Couldn't terminate timed-out sudo subprocess")
            return StringWithLengthOverride("sudo timed out", 0)
        if p.exitstatus != 0:
            return StringWithLengthOverride(
                p.before.strip()
                or (f"sudo exited prematurely with status {p.exitstatus}"),
                0,
            )
        return p.before.strip()

    def kill(self):
        """Remove cached credentials."""
        kill_arg = None
        if self.availoptions.get("K"):
            kill_arg = "-K"
        elif self.availoptions.get("k"):
            kill_arg = "-k"
        if kill_arg:
            sp.call([safe_str(self.sudo), kill_arg])
