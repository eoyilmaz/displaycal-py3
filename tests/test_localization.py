import pytest

from DisplayCAL import localization


def test_init_1():
    """Test DisplayCAL.localization.init() function."""
    localization.init()
    assert localization.LDICT != {}

    result = localization.getstr("comparison_profile")
    expected_result = "Comparison profile"
    assert result == expected_result

    result = localization.getstr("show_advanced_options")
    expected_result = "Show advanced options"
    assert result == expected_result


@pytest.mark.parametrize(
    "lcode",
    ("de", "en", "es", "fr", "it", "ko", "pt_br", "ru", "ukr", "zh_cn", "zh_hk"),
)
def test_qt_offer_tells_that_wx_is_removed_in_4_0(lcode):
    """The startup offer names 4.0 and the menu path in every language."""
    localization.init()
    assert "ui.use_qt.offer" in localization.LDICT[lcode]

    result = localization.getstr("ui.use_qt.offer", ("Menu", "Sub", "Item"), lcode)
    assert "DisplayCAL 4.0" in result
    assert "3.11" not in result
    assert "%s" not in result
    assert result.index("Menu") < result.index("Sub") < result.index("Item")
