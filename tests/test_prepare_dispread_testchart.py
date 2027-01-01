"""Tests for Worker.prepare_dispread() testchart-to-TI1 conversion (issue #1152)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from displaycal import config
from displaycal import localization as lang
from displaycal.utils.debughelpers import Error
from displaycal.worker import Worker

MINIMAL_TI3 = (
    b"CTI3   \n"
    b'DESCRIPTOR "Argyll Calibration Target chart information 3"\n'
    b'ORIGINATOR "Argyll dispread"\n'
    b'DEVICE_CLASS "DISPLAY"\n'
    b'COLOR_REP "RGB_XYZ"\n'
    b"NUMBER_OF_FIELDS 7\n"
    b"BEGIN_DATA_FORMAT\n"
    b"SAMPLE_ID RGB_R RGB_G RGB_B XYZ_X XYZ_Y XYZ_Z\n"
    b"END_DATA_FORMAT\n"
    b"NUMBER_OF_SETS 1\n"
    b"BEGIN_DATA\n"
    b"1 100.0 100.0 100.0 95.04 100.00 108.88\n"
    b"END_DATA\n"
)

MINIMAL_TI1 = (
    b"CTI1   \n"
    b'DESCRIPTOR "Argyll Calibration Target chart information 1"\n'
    b'ORIGINATOR "Argyll targen"\n'
    b'COLOR_REP "RGB"\n'
    b"NUMBER_OF_FIELDS 7\n"
    b"BEGIN_DATA_FORMAT\n"
    b"SAMPLE_ID RGB_R RGB_G RGB_B XYZ_X XYZ_Y XYZ_Z\n"
    b"END_DATA_FORMAT\n"
    b"NUMBER_OF_SETS 1\n"
    b"BEGIN_DATA\n"
    b"1 100.0 100.0 100.0 95.04 100.00 108.88\n"
    b"END_DATA\n"
)


class _FakeProfile:
    """Minimal ICCProfile stand-in exposing only ``tags``."""

    def __init__(self, tags: dict[str, bytes]) -> None:
        self.tags = tags


# Config keys these tests change, put back after each test so they don't leak
# into later tests on the same worker (``config.initcfg()`` doesn't reset the
# in-memory config)
CHANGED_CFG_KEYS = (
    "extra_args.dispread",
    "profile.name.expanded",
    "testchart.file",
    "testchart.patch_sequence",
)


@pytest.fixture()
def prepared_worker(tmp_path, monkeypatch):
    """Return a Worker wired to an isolated temp directory and stubbed Argyll."""
    saved_cfg = {key: config.getcfg(key) for key in CHANGED_CFG_KEYS}
    config.initcfg()
    lang.init()
    lang.update_defaults()
    config.setcfg("profile.name.expanded", "test_1152")
    config.setcfg("testchart.patch_sequence", "optimize_display_response_delay")
    config.setcfg("extra_args.dispread", "")

    worker = Worker()
    worker.argyll_version = [3, 5, 0]
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    monkeypatch.setattr(worker, "create_tempdir", lambda: str(work_dir))
    monkeypatch.setattr(worker, "get_instrument_features", lambda: {})
    monkeypatch.setattr(
        "displaycal.worker.measurement.get_argyll_util",
        lambda name: f"/fake/bin/{name}",
    )
    monkeypatch.setattr(
        worker,
        "add_measurement_features",
        lambda args, *a, **kw: True,
    )
    yield worker, work_dir
    for key, value in saved_cfg.items():
        config.setcfg(key, value)


@pytest.mark.parametrize("ext", [".icc", ".icm"])
@pytest.mark.parametrize("tag_name", ["targ", "CIED"])
def test_prepare_dispread_writes_ti1_from_icc_profile(
    prepared_worker, tmp_path, monkeypatch, ext, tag_name
):
    """An .icc/.icm testchart with embedded CTI3 data must write <inoutfile>.ti1 (#1152)."""
    worker, _work_dir = prepared_worker
    profile_file = tmp_path / f"source{ext}"
    profile_file.write_bytes(b"fake icc")
    config.setcfg("testchart.file", str(profile_file))
    monkeypatch.setattr(
        "displaycal.worker.measurement.ICCProfile",
        lambda _path: _FakeProfile({tag_name: MINIMAL_TI3}),
    )

    cmd, args = worker.prepare_dispread(apply_calibration=False)

    assert not isinstance(cmd, Exception), cmd
    ti1_path = f"{args[-1]}.ti1"
    assert os.path.isfile(ti1_path)
    content = Path(ti1_path).read_bytes()
    assert b"CTI1" in content
    assert b"BEGIN_DATA" in content


def test_prepare_dispread_rejects_icc_profile_without_cti3(
    prepared_worker, tmp_path, monkeypatch
):
    """An .icc/.icm testchart lacking embedded CTI3 must return Error (#1152)."""
    worker, _work_dir = prepared_worker
    profile_file = tmp_path / "no_targ.icc"
    profile_file.write_bytes(b"fake icc")
    config.setcfg("testchart.file", str(profile_file))
    monkeypatch.setattr(
        "displaycal.worker.measurement.ICCProfile",
        lambda _path: _FakeProfile({}),
    )

    cmd, args = worker.prepare_dispread(apply_calibration=False)

    assert isinstance(cmd, Error)
    assert args is None


def test_prepare_dispread_writes_ti1_from_ti3_file(prepared_worker, tmp_path):
    """A .ti3 testchart is converted to <inoutfile>.ti1."""
    worker, _work_dir = prepared_worker
    ti3_file = tmp_path / "source.ti3"
    ti3_file.write_bytes(MINIMAL_TI3)
    config.setcfg("testchart.file", str(ti3_file))

    cmd, args = worker.prepare_dispread(apply_calibration=False)

    assert not isinstance(cmd, Exception), cmd
    ti1_path = f"{args[-1]}.ti1"
    assert os.path.isfile(ti1_path)
    assert b"CTI1" in Path(ti1_path).read_bytes()


def test_prepare_dispread_copies_ti1_file(prepared_worker, tmp_path):
    """A .ti1 testchart is copied directly to <inoutfile>.ti1."""
    worker, _work_dir = prepared_worker
    ti1_file = tmp_path / "source.ti1"
    ti1_file.write_bytes(MINIMAL_TI1)
    config.setcfg("testchart.file", str(ti1_file))

    cmd, args = worker.prepare_dispread(apply_calibration=False)

    assert not isinstance(cmd, Exception), cmd
    ti1_path = f"{args[-1]}.ti1"
    assert os.path.isfile(ti1_path)
    assert Path(ti1_path).read_bytes() == MINIMAL_TI1
