"""Tests for the displaycal.worker.measurement module."""

from __future__ import annotations

import tempfile
from types import SimpleNamespace

import pytest

from displaycal import config
from displaycal import localization as lang
from displaycal.argyll.tools import get_argyll_util
from displaycal.config import initcfg, setcfg
from displaycal.utils.debughelpers import Error
from displaycal.worker import Worker


def test_detected_levels_issue_confirm_uses_progress_wnd_confirm3():
    """The detected levels question is asked through progress_wnd.confirm3()."""
    worker = Worker()
    seen = {}

    class FakeProgressWnd:
        def confirm3(self, msg, retry, alt, cancel):
            seen["msg"] = msg
            seen["retry"] = retry
            seen["alt"] = alt
            seen["cancel"] = cancel
            return "alt"

    worker.progress_wnd = FakeProgressWnd()
    worker.detected_levels_issue_confirm()
    assert seen
    assert worker._use_detected_video_levels is True


def test_detect_video_levels_msvc_nan_readings_report_invalid_luminance(
    monkeypatch, tmp_path
):
    """MSVC "-nan(ind)" readings give the invalid luminance error (#978).

    Argyll's Windows builds write NaN readings as "-nan(ind)", which the
    CGATS parser used to reject with "Invalid data type for b'XYZ_X'
    (expected float, got bytes)" before the NaN luminance check was reached.
    """
    initcfg()
    lang.init()
    worker = Worker()
    monkeypatch.setattr(worker, "create_tempdir", lambda: str(tmp_path))

    def fake_measure_ti1(ti1_path, *args, **kwargs):
        (tmp_path / "0_16.ti3").write_bytes(
            b"""CTI3

DESCRIPTOR "Argyll Calibration Target chart information 3"
ORIGINATOR "Argyll dispread"
DEVICE_CLASS "DISPLAY"
COLOR_REP "RGB_XYZ"
LUMINANCE_XYZ_CDM2 "-nan(ind) -nan(ind) -nan(ind)"

NUMBER_OF_FIELDS 7
BEGIN_DATA_FORMAT
SAMPLE_ID RGB_R RGB_G RGB_B XYZ_X XYZ_Y XYZ_Z
END_DATA_FORMAT

NUMBER_OF_SETS 3
BEGIN_DATA
1 100.00 100.00 100.00 -nan(ind) -nan(ind) -nan(ind)
2 0.0000 0.0000 0.0000 -nan(ind) -nan(ind) -nan(ind)
3 6.2500 6.2500 6.2500 -nan(ind) -nan(ind) -nan(ind)
END_DATA
"""
        )
        return True

    monkeypatch.setattr(worker, "measure_ti1", fake_measure_ti1)

    result = worker._detect_video_levels()

    assert isinstance(result, Error)
    assert str(result) == lang.getstr("error.luminance.invalid")


def test_prepare_dispcal_1(monkeypatch: pytest.MonkeyPatch):
    """Worker.prepare_dispcal() return value should be quoted properly."""
    # prepare_dispcal() builds its arg list from many getcfg() calls, which
    # only fall back to config.DEFAULTS for options that were never set.
    # Other tests (in this module and others) call setcfg()/writecfg() and
    # leave options set for the rest of the pytest-xdist worker process;
    # initcfg() alone does not clear them, it only merges whatever is on
    # disk into the same in-memory CFG. Under xdist, which tests ran earlier
    # on this worker is nondeterministic, so leftover options made the
    # hardcoded expected_result below flaky (e.g. a stray
    # "calibration.black_point_correction.auto" left truthy silently drops
    # the "-k0.0" arg, shifting every index after it).
    #
    # Snapshot and clear every option currently set in config.CFG's
    # "Default" section (the config module monkeypatches
    # configparser.DEFAULTSECT to "Default", so that's the real section
    # setcfg()/getcfg() read and write) so this test starts from a
    # guaranteed config.DEFAULTS state, then restore the snapshot afterwards
    # so we don't clobber session-scoped state other tests depend on (e.g.
    # the setup_argyll fixture's "argyll.dir"/"argyll.version").
    original_cfg = dict(config.CFG["Default"])
    for name in list(config.CFG["Default"]):
        setcfg(name, None)
    # The -P scale is converted to Argyll units where there is an X screen to
    # ask; not relevant for this test, keep the pass-through behavior
    monkeypatch.setattr(
        "displaycal.worker.instruments.get_argyll_measureframe_dimensions", lambda dims: dims
    )
    try:
        worker = Worker()
        return_val = worker.prepare_dispcal()
        expected_result = [
            "-v2",
            "-d0",
            "-c1",
            return_val[1][3],  # '-yl',
            return_val[1][4],  # '-P0.5,0.5,1.0',
            "-ql",
            return_val[1][6],  # '-t',
            "-g2.2",
            "-f1.0",
            return_val[1][9],  # '-k0.0',
            "-A4.0",
            "-b",
            "/var/folders/8l/xy1__ym94nn35x86xyg56xq80000gn/T/DisplayCAL-2fdjtyql/",
        ]
        assert return_val[0] == get_argyll_util("dispcal")
        assert isinstance(return_val[1], list)
        assert return_val[1][:-1] == expected_result[:-1]  # don't check the final part
        assert tempfile.gettempdir() in return_val[1][-1]  # in a temp path
    finally:
        for name in list(config.CFG["Default"]):
            setcfg(name, None)
        for name, value in original_cfg.items():
            setcfg(name, value)


@pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
def test_measure_ti1_does_not_quote_the_arguments(monkeypatch, tmp_path, platform):
    """The paths reach dispread as they are, `subprocess` quotes them if needed.

    Quoted under Windows, dispread failed with "Unable to open file
    '"C:\\Program Files\\DisplayCAL\\linear.cal"' for reading".
    """
    from displaycal.worker import measurement as worker_module

    initcfg()
    worker = Worker()
    executed = []
    monkeypatch.setattr(worker_module.config, "get_display_name", lambda *a: "Test")
    monkeypatch.setattr(worker_module, "get_argyll_util", lambda name: name)
    monkeypatch.setattr(worker, "has_lut_access", lambda: True)
    monkeypatch.setattr(worker, "add_measurement_features", lambda *a, **k: True)
    monkeypatch.setattr(
        worker, "exec_cmd", lambda cmd, args, **k: executed.append(args) or True
    )
    cal_path = str(tmp_path / "Program Files" / "linear.cal")
    ti1_path = str(tmp_path / "with space" / "0_16.ti1")

    # Only for the worker module, the configuration needs the real platform
    monkeypatch.setattr(worker_module, "sys", SimpleNamespace(platform=platform))
    worker.measure_ti1(ti1_path, cal_path, allow_video_levels=False)

    assert executed[0][-2:] == [cal_path, ti1_path[:-4]]
