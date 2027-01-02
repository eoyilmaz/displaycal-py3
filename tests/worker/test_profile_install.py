"""Tests for the displaycal.worker.profile_install module."""

from __future__ import annotations

import pytest

from displaycal.worker import Worker


@pytest.mark.parametrize(
    "error_name, logged",
    [("CDObjectNotFoundError", False), ("CDObjectQueryError", True)],
)
def test_install_profile_gcm_logs_colord_query_errors(monkeypatch, error_name, logged):
    """Only a profile missing in colord is silently ignored before gcm-import."""
    from types import SimpleNamespace

    from displaycal.worker import profile_install as worker_module

    error = getattr(worker_module.colord, error_name)("message")
    log = []
    commands = []

    def raise_error(*_args):
        raise error

    monkeypatch.setattr(worker_module, "which", lambda name: name)
    monkeypatch.setattr(worker_module.colord, "get_object_path", raise_error)
    monkeypatch.setattr(
        worker_module.defaultpaths, "ICCPROFILES_HOME", [], raising=False
    )
    fake_worker = SimpleNamespace(
        log=log.append,
        progress_wnd=None,
        exec_cmd=lambda cmd, args, **_kwargs: commands.append((cmd, args)),
    )
    profile = SimpleNamespace(ID=b"\x01" * 16, filename="/tmp/test.icc")

    Worker._install_profile_gcm(fake_worker, profile)

    assert log == ([error] if logged else [])
    assert commands == [("gcm-import", ["/tmp/test.icc"])]
