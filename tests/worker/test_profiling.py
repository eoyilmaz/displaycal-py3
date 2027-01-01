"""Tests for the displaycal.worker.profiling module."""

from __future__ import annotations

import os
import pathlib
import shutil
from unittest.mock import MagicMock

import pytest

from displaycal import config
from displaycal import localization as lang
from displaycal.color.cgats import CGATS
from displaycal.config import initcfg, setcfg
from displaycal.dev.mocks import check_call_str
from displaycal.icc_profile import (
    ICCProfile,
    ICCProfileTag,
    LUT16Type,
    MakeAndModelType,
)
from displaycal.utils.debughelpers import Error, Info, UnloggedError
from displaycal.worker import Worker
from tests.data.display_data import DisplayData


def test_apply_black_offset_signature_uses_logfile() -> None:
    """ICCProfile/LUT16Type.apply_black_offset keep the ``logfile`` parameter.

    Guards the contract the caller relies on (see the functional test below).
    """
    import inspect

    for cls in (ICCProfile, LUT16Type):
        params = inspect.signature(cls.apply_black_offset).parameters
        assert "logfile" in params, (
            f"{cls.__name__}.apply_black_offset lost its 'logfile' parameter"
        )
        assert "logfiles" not in params, (
            f"{cls.__name__}.apply_black_offset must not use 'logfiles'"
        )


def test_blend_profile_blackpoint_calls_apply_black_offset_with_logfile(
    data_files, monkeypatch
) -> None:
    """blend_profile_blackpoint must call apply_black_offset with ``logfile=``.

    Regression: it used ``logfiles=``, which raised
    ``apply_black_offset() got an unexpected keyword argument 'logfiles'`` and
    aborted 3D LUT creation whenever a black offset was applied. profile1's
    apply_black_offset is replaced with a strict-signature stub (mirroring
    ICCProfile.apply_black_offset) so that a ``logfiles=`` call would raise
    TypeError here, exactly as it did in production.
    """
    icc_path = data_files[
        "UP2516D #1 2022-03-20 02-08 D6500 2.2 F-S XYZLUT+MTX.icc"
    ].absolute()
    profile1 = ICCProfile(profile=icc_path)
    profile2 = ICCProfile(profile=icc_path)

    received = {}

    def strict_apply_black_offset(
        XYZbp,
        power=40.0,
        include_A2B=True,
        set_blackpoint=True,
        logfile=None,
        thread_abort=None,
        abortmessage="Aborted",
        include_trc=True,
    ):
        received["logfile"] = logfile

    profile1.apply_black_offset = strict_apply_black_offset

    worker = Worker()
    monkeypatch.setattr(
        worker, "xicclu", lambda profile, idata, **kwargs: [[0.0, 0.0, 0.0]]
    )
    # apply_trc=False forces the branch that applies the black offset.
    worker.blend_profile_blackpoint(profile1, profile2, apply_trc=False)

    assert "logfile" in received, "apply_black_offset was not called"
    assert received["logfile"] is not None


def test_create_rgb_xyz_clut_fwd_profile_rgb_in_within_device_range(
    data_files, monkeypatch
) -> None:
    """The upsampled cLUT lookup grid must stay within device 0..100%.

    Regression for the stale ``step`` bug in create_RGB_XYZ_cLUT_fwd_profile:
    RGB_in was built with the previous low-resolution iclutres step, so its
    coordinates ran far past device 100% (e.g. iclutres=5 -> 32 * 25 = 800).
    xicclu(scale=100) then clamped those out-of-range inputs to the white
    corner, filling most of the A2B cLUT with the white point.
    """
    setcfg("profile.quality", "h")
    worker = Worker()
    ti3 = CGATS(
        str(
            data_files[
                "UP2516D #1 2022-03-20 02-08 D6500 2.2 F-S XYZLUT+MTX.ti3"
            ].absolute()
        )
    )

    captured = {}

    def fake_xicclu(prof, idata, *args, **kwargs):
        # Capture the first lookup (the upsampling grid) and return in-gamut XYZ
        captured.setdefault("rgb_in", [list(row) for row in idata])
        return [[50.0, 50.0, 50.0] for _ in idata]

    monkeypatch.setattr(worker, "xicclu", fake_xicclu)
    worker.create_RGB_XYZ_cLUT_fwd_profile(ti3, "test", "", "", "")

    assert "rgb_in" in captured, "the cLUT upsampling lookup was never reached"
    max_value = max(max(row) for row in captured["rgb_in"])
    assert max_value <= 100.0 + 1e-6, (
        f"RGB_in grid overshoots device 100% (max={max_value:.2f}) - "
        "stale-step regression in create_RGB_XYZ_cLUT_fwd_profile"
    )


def test_update_profile_1(monkeypatch, random_icc_profile):
    """Testing Worker.update_profile() method."""
    monkeypatch.setattr("displaycal.worker.process.dbus_session", None, raising=False)
    monkeypatch.setattr("displaycal.worker.profiling.dbus_session", None, raising=False)
    initcfg()
    worker = Worker()

    icc_profile, icc_profile_path = random_icc_profile
    with check_call_str(
        "displaycal.worker.Worker.get_display_edid", DisplayData.DISPLAY_DATA_2
    ):
        worker.update_profile(icc_profile_path, tags=True)


def test_update_profile_custom_mmod_tag_sets_device_header(
    monkeypatch, random_icc_profile
):
    """Worker.update_profile() copies a preserved mmod tag to the header.

    "Create profile from measurement data" with a profile source preserves its
    mmod tag. Indexing the tag's 2-byte manufacturer/model values gave ints and
    crashed with "can't concat int to bytes" (issue 972).
    """
    monkeypatch.setattr("displaycal.worker.process.dbus_session", None, raising=False)
    monkeypatch.setattr("displaycal.worker.profiling.dbus_session", None, raising=False)
    initcfg()

    icc_profile, icc_profile_path = random_icc_profile
    # Laid out like Worker.update_profile(tags=True) writes it from an EDID
    # with manufacturer bytes 0x10 0xAC and product code bytes 0xD0 0xA0
    mmod = ICCProfileTag(
        b"mmod" + b"\0" * 6 + b"\x10\xac" + b"\0" * 2 + b"\xa0\xd0" + b"\0" * 24,
        "mmod",
    )
    icc_profile.tags.mmod = mmod
    icc_profile.write(icc_profile_path)
    source = ICCProfile(icc_profile_path)
    assert isinstance(source.tags.mmod, MakeAndModelType)

    result = Worker().update_profile(
        ICCProfile(icc_profile_path), tags={"mmod": source.tags.mmod}
    )

    assert result is True
    updated = ICCProfile(icc_profile_path)
    assert updated.device["manufacturer"] == b"\0\0\xac\x10"
    assert updated.device["model"] == b"\0\0\xa0\xd0"


def test_prepare_colprof_for_271(monkeypatch, data_path):
    """Bug report 271."""
    assert isinstance(data_path, pathlib.Path)

    def patched_getcfg(key):
        """Patched getcfg()"""
        cfg = {
            "argyll.version": "2.3.1",
            "profile.name.expanded": "test_profile",
            "profile.quality": "m",
            "profile.type": "l",
            "gamap_saturation": False,
            "gamap_perceptual": False,
            "profile.quality.b2a": "h",
            "profile.b2a.hires": True,
            "copyright": "",
            "extra_args.colprof": "",
            "profile.black_point_compensation": False,
            "profile.black_point_correction": False,
            "profile.b2a.hires.size": 17,
            "profile.b2a.hires.smooth": True,
            "measure.override_min_display_update_delay_ms": False,
            "measure.override_display_settle_time_mult": False,
            "patterngenerator.ffp_insertion": False,
            "testchart.patch_sequence": "",
            "3dlut.create": False,
        }
        return cfg[key]

    for module in ("worker", "worker.process", "worker.profiling"):
        monkeypatch.setattr(f"displaycal.{module}.getcfg", patched_getcfg)

    def patched_os_path_exists(filepath):
        return True

    monkeypatch.setattr("os.path.exists", patched_os_path_exists)

    def patched_os_path_isfile(filepath):
        return True

    monkeypatch.setattr("os.path.isfile", patched_os_path_isfile)

    worker = Worker()
    in_out_file = pathlib.Path(worker.setup_inout("test_profile")).with_suffix(".ti3")

    # copy the test file to the target path
    test_file_path = data_path / "sample" / "issue271" / "test_profile.ti3"
    os.makedirs(in_out_file.parent, exist_ok=True)
    shutil.copy(test_file_path, in_out_file)

    # This should not raise the:
    # TypeError: startswith first arg must be bytes or a tuple of bytes, not str
    worker.prepare_colprof()


@pytest.mark.parametrize(
    "viewgam_output,expected_coverage",
    [
        # Unix-style paths (forward slash)
        (
            [
                "Intersecting volume = 1198577.5 cubic units",
                "'/usr/share/DisplayCAL/ref/ClayRGB1998.gam' volume = 1209985.9 cubic units, intersect = 99.06%",
                "'/home/user/profile.gam' volume = 1411797.2 cubic units, intersect = 84.90%",
            ],
            0.9906,
        ),
        # Windows-style paths (backslash) -- issue #693
        (
            [
                "Intersecting volume = 1198577.5 cubic units",
                r"'C:\Program Files\DisplayCAL\ref\ClayRGB1998.gam' volume = 1209985.9 cubic units, intersect = 99.06%",
                r"'C:\Users\user\profile.gam' volume = 1411797.2 cubic units, intersect = 84.90%",
            ],
            0.9906,
        ),
    ],
)
def test_create_gamut_view_worker_parses_coverage(viewgam_output, expected_coverage):
    """Coverage percentage is parsed from both Unix and Windows viewgam output paths.

    Regression test for issue #693: on Windows, viewgam outputs backslash paths
    which the old regex only matched forward slashes and missed Windows paths.
    """
    mock_worker = MagicMock()
    mock_worker.exec_cmd.return_value = True
    mock_worker.output = viewgam_output

    gamut_coverage = {}
    Worker.create_gamut_view_worker(
        mock_worker,
        viewgam="viewgam",
        args=[],
        key="adobe-rgb",
        src="ClayRGB1998",
        gamut_coverage=gamut_coverage,
    )

    assert "adobe-rgb" in gamut_coverage
    assert gamut_coverage["adobe-rgb"] == pytest.approx(expected_coverage, rel=1e-4)


def test_create_profile_raising_keeps_measurements_as_incomplete_run(
    tmp_path, monkeypatch
):
    """Measurements survive a profile creation step that raises.

    ``create_profile`` moves the files of a failed run to the "incomplete"
    folder only when it *returns* an error. When something inside it raises
    instead (e.g. issue #1040's "concurrent send_bytes() calls are not
    supported"), the wx ``profile_finish`` consumer shows the error and calls
    ``start_timers(True)``, whose ``worker.wrapup(False)`` deletes the
    temporary directory, and with it the measurements of the whole run.
    """
    data_home = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_HOME", str(data_home))
    name = "Test Display #1 2026-11-11 D6500 2.2 F-S XYZLUT+MTX"
    dst_path = tmp_path / "out" / name / f"{name}.icc"
    worker = Worker()
    worker.create_tempdir()
    ti3_path = pathlib.Path(worker.tempdir) / f"{name}.ti3"
    ti3_path.write_text("CTI3\n")

    def raise_during_profiling(*args, **kwargs):
        raise ValueError("concurrent send_bytes() calls are not supported")

    monkeypatch.setattr(worker, "prepare_colprof", raise_during_profiling)

    with pytest.raises(Error, match="concurrent send_bytes"):
        worker.create_profile(dst_path=str(dst_path))
    # What the wx profile_finish consumer does after showing the error
    worker.wrapup(False)

    kept = data_home / "incomplete" / name / f"{name}.ti3"
    assert kept.read_text() == "CTI3\n"


def test_create_profile_raised_error_tells_where_measurements_were_kept(
    tmp_path, monkeypatch
):
    """The error shown to the user names the folder the run was moved to.

    Without it the measurements are safe but nobody knows where to find them.
    The original exception stays attached as the cause, so the logged
    traceback still shows where it came from.
    """
    lang.init()
    data_home = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_HOME", str(data_home))
    name = "Test Display #1 2026-11-11 D6500 2.2 F-S XYZLUT+MTX"
    dst_path = tmp_path / "out" / name / f"{name}.icc"
    worker = Worker()
    worker.create_tempdir()
    (pathlib.Path(worker.tempdir) / f"{name}.ti3").write_text("CTI3\n")
    original = ValueError("concurrent send_bytes() calls are not supported")

    def raise_during_profiling(*args, **kwargs):
        raise original

    monkeypatch.setattr(worker, "prepare_colprof", raise_during_profiling)

    with pytest.raises(Error) as cm:
        worker.create_profile(dst_path=str(dst_path))
    worker.wrapup(False)

    message = str(cm.value)
    assert message.startswith("concurrent send_bytes() calls are not supported")
    assert str(data_home / "incomplete" / name) in message
    assert lang.getstr("create_profile") in message
    assert "profiling.incomplete.files_kept" not in message
    assert cm.value.__cause__ is original


def test_create_profile_returned_error_tells_where_measurements_were_kept(
    tmp_path, monkeypatch
):
    """A returned error keeps its type and gains the folder of the kept run.

    The measurements are kept even if nothing changed since the snapshot
    ``exec_cmd`` takes before each command, e.g. when colprof fails without
    writing anything.
    """
    lang.init()
    data_home = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_HOME", str(data_home))
    name = "Test Display #1 2026-11-11 D6500 2.2 F-S XYZLUT+MTX"
    dst_path = tmp_path / "out" / name / f"{name}.icc"
    worker = Worker()
    worker.create_tempdir()
    ti3_path = pathlib.Path(worker.tempdir) / f"{name}.ti3"
    ti3_path.write_text("CTI3\n")
    # What exec_cmd records before running colprof
    worker.tmpfiles[ti3_path.name] = os.stat(ti3_path).st_mtime

    def fail_preparing_colprof(*args, **kwargs):
        return UnloggedError("colprof could not be prepared"), None

    monkeypatch.setattr(worker, "prepare_colprof", fail_preparing_colprof)

    result = worker.create_profile(dst_path=str(dst_path))
    worker.wrapup(False)

    assert type(result) is UnloggedError
    message = str(result)
    assert message.startswith("colprof could not be prepared")
    kept_dir = data_home / "incomplete" / name
    assert str(kept_dir) in message
    assert (kept_dir / f"{name}.ti3").read_text() == "CTI3\n"


def test_create_profile_error_without_kept_run_is_unchanged(tmp_path, monkeypatch):
    """No folder is mentioned when nothing was kept."""
    data_home = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_HOME", str(data_home))
    worker = Worker()
    worker.create_tempdir()
    original = UnloggedError("colprof could not be prepared")

    def fail_preparing_colprof(*args, **kwargs):
        return original, None

    monkeypatch.setattr(worker, "prepare_colprof", fail_preparing_colprof)

    result = worker.create_profile(dst_path=str(tmp_path / "out" / "x" / "x.icc"))
    worker.wrapup(False)

    assert result is original
    assert not (data_home / "incomplete").exists()


def test_create_profile_raising_keeps_measurements_unchanged_since_snapshot(
    tmp_path, monkeypatch
):
    """Measurements are kept even if no file changed since the last command.

    ``exec_cmd`` snapshots the temporary directory before every Argyll command,
    and ``wrapup`` only keeps the files of a failed run if something changed
    since that snapshot. An error raised after the last command, before any
    new file was written, must still keep the measurements.
    """
    data_home = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_HOME", str(data_home))
    name = "Test Display #1 2026-11-11 D6500 2.2 F-S XYZLUT+MTX"
    dst_path = tmp_path / "out" / name / f"{name}.icc"
    worker = Worker()
    worker.create_tempdir()
    ti3_path = pathlib.Path(worker.tempdir) / f"{name}.ti3"
    ti3_path.write_text("CTI3\n")
    # What exec_cmd records before running colprof
    worker.tmpfiles[ti3_path.name] = os.stat(ti3_path).st_mtime

    def raise_during_profiling(*args, **kwargs):
        raise ValueError("concurrent send_bytes() calls are not supported")

    monkeypatch.setattr(worker, "prepare_colprof", raise_during_profiling)

    with pytest.raises(Error, match="concurrent send_bytes"):
        worker.create_profile(dst_path=str(dst_path))
    worker.wrapup(False)

    kept = data_home / "incomplete" / name / f"{name}.ti3"
    assert kept.read_text() == "CTI3\n"


@pytest.mark.parametrize(
    "abort",
    [Info("aborted"), Exception("aborted")],
    ids=["Info", "Exception"],
)
def test_create_profile_raised_abort_is_not_kept_as_incomplete_run(
    tmp_path, monkeypatch, abort
):
    """A run the user cancelled is discarded, like a returned abort is."""
    data_home = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_HOME", str(data_home))
    name = "Test Display #1 2026-11-11 D6500 2.2 F-S XYZLUT+MTX"
    dst_path = tmp_path / "out" / name / f"{name}.icc"
    worker = Worker()
    worker.create_tempdir()
    (pathlib.Path(worker.tempdir) / f"{name}.ti3").write_text("CTI3\n")

    def raise_abort(*args, **kwargs):
        raise abort

    monkeypatch.setattr(worker, "prepare_colprof", raise_abort)

    with pytest.raises(type(abort)):
        worker.create_profile(dst_path=str(dst_path))
    worker.wrapup(False)

    assert not (data_home / "incomplete").exists()
