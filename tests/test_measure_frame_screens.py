"""Tests for finding the Qt screen of an Argyll display (measurement area moves there)."""

from types import SimpleNamespace

import pytest

pytest.importorskip("qtpy")

from DisplayCAL.ui.measure_frame import (  # noqa: E402
    argyll_display_for_screen,
    screen_for_argyll_display,
)


def screen(name, x, y, w, h):
    rect = SimpleNamespace(x=lambda: x, y=lambda: y, width=lambda: w, height=lambda: h)
    return SimpleNamespace(name=lambda: name, geometry=lambda: rect)


DELL = screen("DELL S2721QS", 0, 0, 2560, 1440)  # 3840x2160 at 150 %
MI = screen("Mi Monitor", 3840, 718, 2560, 1440)


def test_matches_by_model_name_despite_scaling():
    found = screen_for_argyll_display("DELL S2721QS @ 0, 0, 3840x2160", [MI, DELL])

    assert found is DELL


def test_two_displays_of_the_same_model_are_told_apart_by_position():
    left = screen("DELL S2721QS", 0, 0, 2560, 1440)
    right = screen("DELL S2721QS", 3840, 0, 2560, 1440)

    found = screen_for_argyll_display("DELL S2721QS @ 3840, 0, 3840x2160", [left, right])

    assert found is right


def test_no_screen_for_a_virtual_display():
    assert screen_for_argyll_display("Web @ localhost", [DELL, MI]) is None


def test_no_screen_for_an_entry_without_a_position():
    assert screen_for_argyll_display("madVR", [DELL, MI]) is None


def test_position_wins_over_a_differing_name():
    """Argyll names a Mac's built-in display by model id, Qt doesn't."""
    builtin = screen("Built-in Retina Display", 0, 0, 1680, 1050)
    external = screen("TYPE-C", 1680, 0, 1920, 1080)

    found = screen_for_argyll_display(
        "MacBookPro17,1 @ 0, 0, 1680x1050 [PRIMARY]", [external, builtin]
    )

    assert found is builtin


def test_position_wins_over_another_screen_of_the_same_name():
    """A name shared with a screen elsewhere doesn't pull the match there."""
    elsewhere = screen("Mi Monitor", 0, 0, 2560, 1440)
    here = screen("Other Name", 3840, 718, 2560, 1440)

    found = screen_for_argyll_display("Mi Monitor @ 3840, 718, 2560x1440", [elsewhere, here])

    assert found is here


def test_name_breaks_a_tie_at_the_same_position():
    mirror = screen("Projector", 0, 0, 1920, 1080)

    found = screen_for_argyll_display("DELL S2721QS @ 0, 0, 3840x2160", [mirror, DELL])

    assert found is DELL


def test_name_stands_in_when_no_position_matches():
    found = screen_for_argyll_display("Mi Monitor @ 5000, 0, 2560x1440", [DELL, MI])

    assert found is MI


def test_nothing_when_neither_position_nor_name_matches():
    assert screen_for_argyll_display("Unknown @ 5000, 0, 2560x1440", [DELL, MI]) is None


def test_display_index_of_a_scaled_screen():
    """Qt's scaled size doesn't match Argyll's, the corner does."""
    displays = [
        "DELL S2721QS @ 0, 0, 3840x2160 [PRIMARY]",
        "Mi Monitor @ 3840, 718, 2560x1440",
        "Web @ localhost",
    ]

    assert argyll_display_for_screen(DELL, displays, [DELL, MI]) == 0
    assert argyll_display_for_screen(MI, displays, [DELL, MI]) == 1


def test_no_display_index_without_a_screen_or_a_match():
    unknown = screen("Unknown", 9000, 0, 800, 600)
    displays = ["DELL S2721QS @ 0, 0, 3840x2160", "Web @ localhost"]

    assert argyll_display_for_screen(None, displays, [DELL]) is None
    assert argyll_display_for_screen(unknown, displays, [DELL, unknown]) is None
