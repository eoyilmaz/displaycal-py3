"""Tests for how ``MainFrame.load_cal_handler`` applies the loaded settings."""

from unittest.mock import MagicMock

import pytest

from DisplayCAL import config, display_cal, main_settings
from DisplayCAL.config import getcfg, setcfg

PREVIOUS = "/somewhere/previous.ccmx"


@pytest.fixture(autouse=True)
def _init_config():
    """Give each test a clean config and put the previous one back after it."""
    # Take the snapshot before initcfg(), which loads the ini file from disk.
    previous = dict(config.CFG["Default"])
    config.CFG["Default"].clear()
    config.initcfg()
    yield
    config.CFG["Default"].clear()
    for name, value in previous.items():
        setcfg(name, value)


def load(
    tmp_path,
    monkeypatch,
    options_dispcal,
    extension=".cal",
    correction_exists=True,
):
    """Run the real handler on a file, with the window mocked out."""
    path = tmp_path / f"test{extension}"
    path.write_text("CAL")
    if correction_exists:
        (tmp_path / "from_file.ccmx").write_text("CCMX")
    monkeypatch.setattr(display_cal, "check_set_argyll_bin", lambda: True)
    monkeypatch.setattr(display_cal, "writecfg", lambda: None)
    monkeypatch.setattr(
        display_cal, "get_options_from_cal", lambda p: (options_dispcal, [])
    )
    frame = MagicMock()
    frame.presets = []
    profile = MagicMock()
    profile.getDeviceModelDescription.return_value = ""
    profile.tags = {}
    frame.parse_calibration_file.return_value = (profile, [b"CAL"])
    # Use the real logic for the parts under test
    frame.set_ccss_config_with_option = main_settings.set_ccss_config_with_option
    frame.update_ccmx_items_from_path = main_settings.update_ccmx_items_from_path
    frame.set_black_point_correction_config_with_option = (
        main_settings.set_black_point_correction_config_with_option
    )
    frame.set_tristimulus_observer_config_with_option = (
        main_settings.set_tristimulus_observer_config_with_option
    )
    display_cal.MainFrame.load_cal_handler(frame, None, str(path))
    return frame


@pytest.mark.parametrize("previous", [f":{PREVIOUS}", f"AUTO:{PREVIOUS}", "AUTO:", ":"])
def test_correction_named_by_the_file_is_restored(tmp_path, monkeypatch, previous):
    setcfg("colorimeter_correction_matrix_file", previous)
    load(tmp_path, monkeypatch, ['X "from_file.ccmx"'])
    assert getcfg("colorimeter_correction_matrix_file") == (
        f":{tmp_path / 'from_file.ccmx'}"
    )


def test_file_without_correction_keeps_the_selection(tmp_path, monkeypatch):
    setcfg("colorimeter_correction_matrix_file", f"AUTO:{PREVIOUS}")
    load(tmp_path, monkeypatch, ["qm"], correction_exists=False)
    assert getcfg("colorimeter_correction_matrix_file") == f"AUTO:{PREVIOUS}"


def test_black_point_correction_from_file_is_not_replaced_by_auto(
    tmp_path, monkeypatch
):
    load(tmp_path, monkeypatch, ["g2.2", "k0.5"])
    assert not getcfg("calibration.black_point_correction.auto")
    assert float(getcfg("calibration.black_point_correction")) == 0.5


def test_observer_option_requests_a_correction_list_update(tmp_path, monkeypatch):
    frame = load(tmp_path, monkeypatch, ["Q1931_2"])
    assert frame.update_controls.call_args.kwargs["update_ccmx_items"] is True


@pytest.mark.parametrize("extension", [".icc", ".icm"])
def test_correction_named_by_a_profile_is_restored(tmp_path, monkeypatch, extension):
    setcfg("colorimeter_correction_matrix_file", f":{PREVIOUS}")
    monkeypatch.setattr(
        display_cal,
        "get_options_from_profile",
        lambda p: (['X "from_file.ccmx"'], []),
    )
    load(tmp_path, monkeypatch, [], extension)
    assert getcfg("colorimeter_correction_matrix_file") == (
        f":{tmp_path / 'from_file.ccmx'}"
    )


@pytest.mark.parametrize("option", ['X "from_file.ccmx"', "X1", "X 2"])
def test_option_without_a_usable_file_keeps_the_selection(
    tmp_path, monkeypatch, option
):
    """A missing file or a numeric -X must not be stored as the correction."""
    setcfg("colorimeter_correction_matrix_file", f"AUTO:{PREVIOUS}")
    load(tmp_path, monkeypatch, [option], correction_exists=False)
    assert getcfg("colorimeter_correction_matrix_file") == f"AUTO:{PREVIOUS}"
    
                                               
