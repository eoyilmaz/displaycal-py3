"""Tests for the displaycal.system.sudo module."""

from __future__ import annotations

import pytest

from displaycal.system.sudo import Sudo


def test_sudo_class_initialization():
    """Test worker.Sudo class initialization"""
    sudo = Sudo()
    assert sudo is not None


def test_is_allowed_1():
    """Test Sudo.is_allowed() function for issue #76"""
    sudo = Sudo()
    result = sudo.is_allowed()
    assert result != ""


class _FakeSudoProcess:
    """Stand-in for a ``PipeProcess``, driven by a scripted sequence.

    Each ``.expect()`` call consumes the next ``(after, before, exitstatus,
    alive)`` tuple, mirroring how ``Sudo.authenticate``
    read ``.after``/``.before``/``.exitstatus``/``.isalive()`` after a real
    ``expect()`` call.
    """

    def __init__(self, script):
        self._script = list(script)
        self.after = None
        self.before = ""
        self.exitstatus = None
        self._alive = True
        self.sent = []

    def expect(self, patterns, timeout=None):  # noqa: ARG002
        self.after, self.before, self.exitstatus, self._alive = self._script.pop(0)
        return 0

    def isalive(self):
        return self._alive

    def send(self, data):
        self.sent.append(data)

    def close_input(self):
        pass

    def terminate(self, force=False):  # noqa: ARG002
        return True


def test_sudo_authenticate_uses_prompt_seam(monkeypatch):
    """Sudo.authenticate() calls a given prompt callable to ask for the password."""
    from displaycal.system import sudo as sudo_module
    from displaycal.utils.pipe_process import EOF

    sudo = Sudo()
    sudo.sudo = "/usr/bin/sudo"
    monkeypatch.setattr(Sudo, "kill", lambda self: None)
    monkeypatch.setattr(Sudo, "is_allowed", lambda self, args=None, pwd="": "allowed")

    fake_process = _FakeSudoProcess(
        [
            ("Password:", "", None, True),
            (EOF, "", 0, False),
        ]
    )
    monkeypatch.setattr(
        sudo_module, "PipeProcess", lambda *args, **kwargs: fake_process
    )

    prompts = []

    def fake_prompt(msg):
        prompts.append(msg)
        return "hunter2"

    result, pwd = sudo.authenticate(["true"], prompt=fake_prompt)

    assert result == "allowed"
    assert pwd == "hunter2"
    assert len(prompts) == 1
    assert fake_process.sent == ["hunter2\n"]


def test_sudo_authenticate_prompt_cancel_returns_false(monkeypatch):
    """Cancelling the prompt (returning None) aborts authentication."""
    from displaycal.system import sudo as sudo_module

    sudo = Sudo()
    sudo.sudo = "/usr/bin/sudo"
    monkeypatch.setattr(Sudo, "kill", lambda self: None)
    monkeypatch.setattr(Sudo, "_terminate", lambda self: None)

    fake_process = _FakeSudoProcess([("Password:", "", None, True)])
    monkeypatch.setattr(
        sudo_module, "PipeProcess", lambda *args, **kwargs: fake_process
    )

    result, pwd = sudo.authenticate(["true"], prompt=lambda msg: None)

    assert result is False
    assert pwd == ""
    assert fake_process.sent == []


def test_sudo_authenticate_prompt_retries_on_rejected_password(monkeypatch):
    """A rejected password re-prompts with the sudo error prepended."""
    from displaycal.system import sudo as sudo_module
    from displaycal.utils.pipe_process import EOF

    sudo = Sudo()
    sudo.sudo = "/usr/bin/sudo"
    monkeypatch.setattr(Sudo, "kill", lambda self: None)
    monkeypatch.setattr(Sudo, "is_allowed", lambda self, args=None, pwd="": "allowed")

    fake_process = _FakeSudoProcess(
        [
            ("Password:", "", None, True),
            ("Password:", "Sorry, try again.", None, True),
            (EOF, "", 0, False),
        ]
    )
    monkeypatch.setattr(
        sudo_module, "PipeProcess", lambda *args, **kwargs: fake_process
    )

    prompts = []

    def fake_prompt(msg):
        prompts.append(msg)
        return "wrong" if len(prompts) == 1 else "right"

    result, pwd = sudo.authenticate(["true"], prompt=fake_prompt)

    assert result == "allowed"
    assert pwd == "right"
    assert len(prompts) == 2
    assert "Sorry, try again." in prompts[1]


def test_sudo_authenticate_without_prompt_fails(monkeypatch):
    """Sudo.authenticate() fails without starting sudo if there is no prompt."""
    from displaycal.system import sudo as sudo_module

    sudo = Sudo()
    monkeypatch.setattr(
        sudo_module, "PipeProcess",
        lambda *args, **kwargs: pytest.fail("sudo must not be started"),
    )
    result, pwd = sudo.authenticate(["true"], None)
    assert not result
    assert str(result) == "No way to ask for the password"
    assert pwd == ""
