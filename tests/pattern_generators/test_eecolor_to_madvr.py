"""Tests for the eeColor to madVR 3D LUT converter (#1299)."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from displaycal.pattern_generators import eecolor_to_madvr
from displaycal.icc_profile import ICCProfile

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def eecolor_lut(tmp_path: Path) -> Path:
    """Write a small eeColor 3D LUT that inverts red."""
    path = tmp_path / "tést.BT709.txt"
    steps = (0.0, 0.5, 1.0)
    path.write_text(
        "".join(
            f"{r} {g} {b} {1 - r} {g} {b}\n"
            for b in steps
            for r in steps
            for g in steps
        )
    )
    return path


def run_main(monkeypatch: pytest.MonkeyPatch, *args: str) -> int:
    """Run the command line tool and return its exit code."""
    monkeypatch.setattr(sys, "argv", ["converter", "--batch", *args])
    monkeypatch.setattr(eecolor_to_madvr.signal, "signal", lambda *_: None)
    monkeypatch.setattr(eecolor_to_madvr.config, "initcfg", lambda: None)
    with pytest.raises(SystemExit) as exit_info:
        eecolor_to_madvr.main()
    return exit_info.value.code


def test_eecolor_to_icc_devicelink(eecolor_lut: Path) -> None:
    """The device link is complete and can be read back."""
    link = ICCProfile(eecolor_to_madvr.eecolor_to_icc_devicelink(str(eecolor_lut)))

    assert link.profileClass == b"link"
    assert link.getDescription() == "tést.BT709"
    clut = link.tags.A2B0.clut
    assert (len(clut), len(clut[0])) == (9, 3)
    assert clut[0][0] == [65535, 0, 0]
    assert clut[-1][-1] == [0, 65535, 65535]


def test_errors_are_not_reported_as_success(
    monkeypatch: pytest.MonkeyPatch, eecolor_lut: Path
) -> None:
    """DisplayCAL relies on the exit code to tell if the 3D LUT is complete."""

    def fail(*_args, **_kwargs) -> bool:
        raise OSError("disk full")

    monkeypatch.setattr(eecolor_to_madvr, "eecolor_to_madvr", fail)
    assert run_main(monkeypatch, str(eecolor_lut)) == 1

    monkeypatch.setattr(eecolor_to_madvr, "eecolor_to_madvr", lambda *_, **__: True)
    assert run_main(monkeypatch, str(eecolor_lut)) == 0


def test_worker_processes_do_not_run_the_conversion(
    monkeypatch: pytest.MonkeyPatch, eecolor_lut: Path
) -> None:
    """The launcher script calls main() again in every worker process."""
    monkeypatch.setattr(
        eecolor_to_madvr.mp,
        "current_process",
        lambda: SimpleNamespace(name="SpawnPoolWorker-1"),
    )
    monkeypatch.setattr(sys, "argv", ["converter", "--batch", str(eecolor_lut)])
    monkeypatch.setattr(
        eecolor_to_madvr, "eecolor_to_madvr", lambda *_, **__: pytest.fail("converted")
    )
    eecolor_to_madvr.main()
