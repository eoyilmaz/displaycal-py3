"""Tests for the displaycal.worker.b2a module."""

from __future__ import annotations

import io

import pytest

from displaycal import config
from displaycal.color.cgats import CGATS
from displaycal.icc_profile import ICCProfile
from displaycal.utils.debughelpers import Error
from displaycal.worker import Worker


# @pytest.mark.skip(reason="Test segfaults with python 3.12 - further investigation required.")
def test_generate_b2a_from_inverse_table(data_files, setup_argyll):
    """Test Worker.generate_B2A_from_inverse_table() method"""
    from displaycal.argyll.tools import ARGYLL_UTILS
    from displaycal.config import setcfg, writecfg

    # Other tests in this module call initcfg() which re-reads DisplayCAL.ini
    # from disk. Under xdist, a concurrent worker may have overwritten that
    # file with its own (now-deleted) temp Argyll path, poisoning our
    # in-process config. Re-assert the path from the session fixture and
    # flush the utility-lookup cache so get_argyll_util() searches fresh.
    setcfg("argyll.dir", str(setup_argyll))
    ARGYLL_UTILS.clear()
    writecfg()  # pool workers (SpawnPoolWorker-*) read config from disk

    worker = Worker()
    icc_profile1 = ICCProfile(
        profile=data_files[
            "Monitor 1 #1 2022-03-09 16-13 D6500 2.2 F-S XYZLUT+MTX.icc"
        ].absolute()
    )
    logfile = io.StringIO()
    result = worker.generate_B2A_from_inverse_table(icc_profile1, logfile=logfile)
    assert result is True


def test_generate_b2a_whitepoint_check_tolerance(data_files, monkeypatch) -> None:
    """The whitepoint sanity check accepts near-D50 and rejects grossly wrong.

    Regression: the check required the normalised white to round to exactly
    D50 (0.964, 1.0, 0.825), so a real profile whose adapted white was off D50
    by ~0.001 (chromatic adaptation / measurement / 16-bit encoding) was
    wrongly rejected with "Invalid white XYZ". It now uses a 0.01 tolerance,
    which still catches a grossly wrong white from a failed inverse lookup.
    """
    worker = Worker()
    profile = ICCProfile(
        profile=data_files[
            "Monitor 1 #1 2022-03-09 16-13 D6500 2.2 F-S XYZLUT+MTX.icc"
        ].absolute()
    )
    # xicclu returns [black, white, R, G, B] in XYZ for idata
    # [[0,0,0],[1,1,1],[1,0,0],[0,1,0],[0,0,1]].
    primaries = [[0.43, 0.22, 0.02], [0.38, 0.71, 0.10], [0.18, 0.07, 0.72]]

    # White ~0.001 off D50 (normalises to ~0.965/1.0/0.824) - must be accepted.
    def xicclu_near_d50(prof, idata, *args, **kwargs):
        return [[0.001, 0.001, 0.001], [0.9647, 0.9995, 0.8240], *primaries]

    monkeypatch.setattr(worker, "xicclu", xicclu_near_d50)
    try:
        worker.generate_B2A_from_inverse_table(profile, logfile=io.StringIO())
    except Exception as exc:  # may still fail later for unrelated reasons
        assert "Invalid white" not in str(exc), (
            "a near-D50 white was wrongly rejected by the sanity check"
        )

    # Grossly wrong white (normalises far from D50) - must still be rejected.
    def xicclu_bad_white(prof, idata, *args, **kwargs):
        return [[0.0, 0.0, 0.0], [0.5, 0.5, 0.4], *primaries]

    monkeypatch.setattr(worker, "xicclu", xicclu_bad_white)
    with pytest.raises(Error, match="Invalid white"):
        worker.generate_B2A_from_inverse_table(profile, logfile=io.StringIO())


def test_ti3_lookup_to_ti1_1(data_files, setup_argyll):
    """Test Worker.ti3_lookup_to_ti1() function for #129"""
    ti3_path = data_files["0_16_from_issue_129.ti3"].absolute()
    profile_path = data_files[
        "UP2516D #1 2022-03-23 16-06 D6500 2.2 F-S XYZLUT+MTX.icc"
    ].absolute()

    ti3_cgat = CGATS(ti3_path)
    icc_profile = ICCProfile(profile_path)
    config.initcfg()
    worker = Worker()
    ti1, ti3v = worker.ti3_lookup_to_ti1(ti3_cgat, icc_profile)
    assert isinstance(ti1, CGATS)
    assert isinstance(ti3v, CGATS)
    assert ti1 == {
        0: {
            "COLOR_REP": b"RGB",
            "DATA": {
                0: {
                    "RGB_B": 99.9959,
                    "RGB_G": 100.0,
                    "RGB_R": 97.1526,
                    "SAMPLE_ID": 1,
                    "XYZ_X": 95.0104,
                    "XYZ_Y": 100.0,
                    "XYZ_Z": 92.7202,
                },
                1: {
                    "RGB_B": 9.1428,
                    "RGB_G": 5.8338,
                    "RGB_R": 5.842,
                    "SAMPLE_ID": 2,
                    "XYZ_X": 0.277593,
                    "XYZ_Y": 0.255279,
                    "XYZ_Z": 0.423145,
                },
                2: {
                    "RGB_B": 11.6181,
                    "RGB_G": 9.1081,
                    "RGB_R": 8.0801,
                    "SAMPLE_ID": 3,
                    "XYZ_X": 0.51238,
                    "XYZ_Y": 0.536117,
                    "XYZ_Z": 0.705578,
                },
            },
            "DATA_FORMAT": {
                0: b"SAMPLE_ID",
                1: b"RGB_R",
                2: b"RGB_G",
                3: b"RGB_B",
                4: b"XYZ_X",
                5: b"XYZ_Y",
                6: b"XYZ_Z",
            },
            "DESCRIPTOR": b"Argyll Calibration Target chart information 1",
            "KEYWORDS": {0: b"COLOR_REP"},
            "NUMBER_OF_FIELDS": None,
            "NUMBER_OF_SETS": None,
        }
    }

    assert ti3v == {
        "COLOR_REP": b"RGB_XYZ",
        "CREATED": b"Sun Jun  5 13:08:54 2022",
        "DATA": {
            0: {
                "RGB_B": 99.9959,
                "RGB_G": 100.0,
                "RGB_R": 97.1526,
                "SAMPLE_ID": 1,
                "XYZ_X": 95.0104,
                "XYZ_Y": 100.0,
                "XYZ_Z": 92.7202,
            },
            1: {
                "RGB_B": 9.1428,
                "RGB_G": 5.8338,
                "RGB_R": 5.842,
                "SAMPLE_ID": 2,
                "XYZ_X": 0.277593,
                "XYZ_Y": 0.255279,
                "XYZ_Z": 0.423145,
            },
            2: {
                "RGB_B": 11.6181,
                "RGB_G": 9.1081,
                "RGB_R": 8.0801,
                "SAMPLE_ID": 3,
                "XYZ_X": 0.51238,
                "XYZ_Y": 0.536117,
                "XYZ_Z": 0.705578,
            },
        },
        "DATA_FORMAT": {
            0: b"SAMPLE_ID",
            1: b"RGB_R",
            2: b"RGB_G",
            3: b"RGB_B",
            4: b"XYZ_X",
            5: b"XYZ_Y",
            6: b"XYZ_Z",
        },
        "DESCRIPTOR": b"Argyll Calibration Target chart information 3",
        "DEVICE_CLASS": b"DISPLAY",
        "DISPLAY_TYPE_BASE_ID": 1,
        "DISPLAY_TYPE_REFRESH": b"NO",
        "INSTRUMENT_TYPE_SPECTRAL": b"NO",
        "LUMINANCE_XYZ_CDM2": b"42.204124 44.420532 41.186805",
        "NORMALIZED_TO_Y_100": b"YES",
        "NUMBER_OF_FIELDS": None,
        "NUMBER_OF_SETS": None,
        "ORIGINATOR": b"Argyll dispread",
        "TARGET_INSTRUMENT": b"Datacolor Spyder3",
        "VIDEO_LUT_CALIBRATION_POSSIBLE": b"YES",
    }
