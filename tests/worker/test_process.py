"""Tests for the displaycal.worker.process module."""

from __future__ import annotations

import logging
import sys
from unittest.mock import MagicMock

import pytest

from displaycal.config import getcfg, initcfg
from displaycal.system.sudo import Sudo
from displaycal.worker import Worker


def test_clear_cmd_output_tolerates_cleared_thread_attribute():
    """``clear_cmd_output`` must not crash when ``worker.thread`` is ``None``.

    The Qt ``WorkerRunController`` sets ``worker.thread = None`` right before
    calling its consumer (``ui/worker_runner.py``'s ``_ProducerThread``), so a
    consumer that itself calls ``exec_cmd`` (and thus ``clear_cmd_output``)
    hits this exact state -- confirmed via a live crash where
    ``ui/main_window.py``'s ``_on_profile_build_finished`` called
    ``self._load_cal(...)`` -> ``worker.exec_cmd`` ->
    ``clear_cmd_output`` with ``self.thread`` already ``None``.
    ``hasattr(self, "thread")`` is True in that state (the attribute exists,
    just set to ``None``), so the old ``hasattr(...) and
    self.thread.is_alive()`` guard still called ``.is_alive()`` on ``None``.
    """
    worker = Worker()
    worker.thread = None
    worker.interactive = True
    # Must not raise AttributeError: 'NoneType' object has no attribute 'is_alive'.
    worker.clear_cmd_output()


def test_write_frame_insertion_logs_float_config_values(monkeypatch, tmp_path):
    """Frame insertion must not crash on its float config values (issue 984).

    ``patterngenerator.ffp_insertion.duration`` and ``.level`` are floats
    (defaults 5.0 and 0.15), so formatting them with ``:d`` in the log line
    raised ``ValueError: Unknown format code 'd' for object of type 'float'``
    as soon as the first frame insertion was due.
    """
    cfg = {
        "patterngenerator.ffp_insertion": 1,
        "patterngenerator.ffp_insertion.interval": 0.0,
        "patterngenerator.ffp_insertion.duration": 2.5,
        "patterngenerator.ffp_insertion.level": 0.15,
        "measure.override_min_display_update_delay_ms": 0,
    }
    worker = Worker()
    monkeypatch.setattr(
        "displaycal.worker.process.getcfg",
        lambda name, *args, **kwargs: (
            cfg[name] if name in cfg else getcfg(name, *args, **kwargs)
        ),
    )
    monkeypatch.setattr(Worker, "_use_patternwindow", True)
    worker.use_madnet_tpg = False
    worker.patterngenerator_sent_count = 2
    worker.tempdir = str(tmp_path)
    # Skip the frame insertion and settle delays.
    worker.thread_abort = True
    sent = []
    monkeypatch.setattr(
        worker, "patterngenerator_send", lambda rgb, *args, **kwargs: sent.append(rgb)
    )
    monkeypatch.setattr(worker, "audio_visual_feedback", lambda txt: None)
    monkeypatch.setattr(worker, "parse", lambda txt: None)
    logged = []
    monkeypatch.setattr(worker, "log", lambda *args, **kwargs: logged.append(args))

    worker._write("Current RGB 0 0 0 0.5000 0.5000 0.5000\n")

    assert any(
        "Frame insertion duration 2.5s, level = 15%" in str(args[0]) for args in logged
    )
    assert sent == [(0.15, 0.15, 0.15), [0.5, 0.5, 0.5]]


def test_get_pwd():
    """Testing Worker.get_display_name() method."""
    initcfg()
    worker = Worker()
    test_value = "test_value"
    worker.pwd = test_value
    assert worker.pwd == test_value


def test_worker_password_prompt_defaults_to_none():
    """A fresh Worker has no password-prompt seam until the UI sets it."""
    worker = Worker()
    assert worker.password_prompt is None


def test_abort_subprocess_confirm_uses_progress_wnd_confirm():
    """confirm=True asks through progress_wnd.confirm()."""
    from displaycal import localization as lang

    worker = Worker()
    seen = {}

    class FakeProgressWnd:
        def confirm(self, msg, ok, cancel, icon):
            seen["msg"] = msg
            seen["ok"] = ok
            seen["cancel"] = cancel
            seen["icon"] = icon
            return False

    worker.progress_wnd = FakeProgressWnd()

    worker.abort_subprocess(confirm=True)

    assert seen
    assert seen["msg"] == lang.getstr("dialog.confirm_cancel")
    # Declining leaves the abort request cleared rather than proceeding.
    assert worker.abort_requested is False


def test_abort_subprocess_confirm_true_proceeds_past_guard(monkeypatch):
    """Confirming via progress_wnd.confirm() proceeds to the actual abort."""
    started = []

    def _fake_thread(*args, **kwargs):
        started.append((args, kwargs))
        return MagicMock()

    monkeypatch.setattr("threading.Thread", _fake_thread)

    worker = Worker()
    worker.use_patterngenerator = False
    worker.use_madnet_tpg = False
    worker.progress_wnd = type(
        "FakeProgressWnd", (), {"confirm": lambda self, *a, **k: True}
    )()

    worker.abort_subprocess(confirm=True)

    assert worker.subprocess_abort is True
    assert started


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Worker.authenticate() returns None on Windows without touching "
    "Sudo at all (sudo/password-prompt auth is POSIX-only).",
)
def test_worker_authenticate_threads_password_prompt(monkeypatch):
    """Worker.authenticate() passes Worker.password_prompt to Sudo.authenticate()."""
    worker = Worker()
    prompt_seam = object()
    worker.password_prompt = prompt_seam
    seen = {}

    def fake_sudo_authenticate(self, args, prompt):
        seen["prompt"] = prompt
        return "allowed", "s3cr3t"

    monkeypatch.setattr(Sudo, "authenticate", fake_sudo_authenticate)

    result = worker.authenticate(sys.executable)

    assert seen["prompt"] is prompt_seam
    assert result is True
    assert worker.pwd == "s3cr3t"


def test_exec_cmd_1():
    """Test worker.exec_cmd() function for issue #73"""
    # Command line:
    cmd = "/home/eoyilmaz/.local/bin/Argyll_V2.3.0/bin/colprof"
    args = [
        "-v",
        "-qh",
        "-ax",
        "-bn",
        "-C",
        b"No copyright. Created with DisplayCAL 3.8.9.3 and Argyll CMS 2.3.0",
        "-A",
        "Dell, Inc.",
        "-D",
        "UP2516D_#1_2022-04-01_00-26_2.2_F-S_XYZLUT+MTX",
        "/tmp/DisplayCAL-i91d9z8_/UP2516D_#1_2022-04-01_00-26_2.2_F-S_XYZLUT+MTX",
    ]
    cwd = "/tmp/DisplayCAL-i91d9z8_"
    worker = Worker()
    worker.exec_cmd(cmd=cmd, args=args)


@pytest.mark.parametrize("log_interaction", [False, True])
def test_clear_cmd_output_interact_logger(monkeypatch, log_interaction):
    """The interaction is only logged to a file if log_interaction is set."""
    from displaycal.worker import process as worker_module

    names = []

    def fake_get_file_logger(name, *args, **kwargs):
        names.append(name)
        return logging.getLogger("test_interact")

    monkeypatch.setattr(worker_module, "get_file_logger", fake_get_file_logger)
    worker = Worker()
    names.clear()
    worker.log_interaction = log_interaction
    worker.clear_cmd_output()
    assert names == (["interact"] if log_interaction else [])
