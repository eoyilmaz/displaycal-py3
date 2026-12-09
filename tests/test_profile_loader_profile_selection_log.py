"""Tests for issue #1149: log the Advanced Color state and association slot."""

from DisplayCAL import profile_loader
from DisplayCAL.icc_profile.display_profile.windows import DisplayProfileSelection


def make_loader():
    loader = profile_loader.ProfileLoader.__new__(profile_loader.ProfileLoader)
    loader._profile_selections = {}
    return loader


def make_selection(**kwargs):
    values = {
        "advanced_color_active": True,
        "color_mode": "HDR",
        "current_user": False,
        "slot": "ICMProfileAC",
        "filename": "hdr.icm",
        "sdr_filenames": ("sdr.icm",),
        "ac_filenames": ("hdr.icm",),
    }
    values.update(kwargs)
    return DisplayProfileSelection(**values)


def test_selection_is_logged_once_until_it_changes(monkeypatch, capsys):
    """The selection is logged on the first check and on changes only."""
    selections = {"key": make_selection()}
    monkeypatch.setattr(
        profile_loader,
        "get_last_display_profile_selection",
        selections.get,
        raising=False,
    )
    loader = make_loader()

    loader._log_profile_selection("Display 1", "key", "key")
    out = capsys.readouterr().out
    assert (
        "Display 1: Advanced Color on (HDR), profile from ICMProfileAC "
        "(system scope): hdr.icm" in out
    )
    assert (
        "Display 1: Associations (system scope): ICMProfile=[sdr.icm], "
        "ICMProfileAC=[hdr.icm]" in out
    )

    loader._log_profile_selection("Display 1", "key", "key")
    assert capsys.readouterr().out == ""

    selections["key"] = make_selection(
        advanced_color_active=False,
        color_mode="SDR",
        slot="ICMProfile",
        filename="sdr.icm",
    )
    loader._log_profile_selection("Display 1", "key", "key")
    assert "Advanced Color off (SDR), profile from ICMProfile" in (
        capsys.readouterr().out
    )


def test_selection_is_logged_again_after_reset(monkeypatch, capsys):
    """Clearing the logged selections (display change) logs them again."""
    monkeypatch.setattr(
        profile_loader,
        "get_last_display_profile_selection",
        lambda devicekey: make_selection(),
        raising=False,
    )
    loader = make_loader()
    loader._log_profile_selection("Display 1", "key", "key")
    capsys.readouterr()
    loader._profile_selections = {}
    loader._log_profile_selection("Display 1", "key", "key")
    assert "Advanced Color on (HDR)" in capsys.readouterr().out


def test_unknown_selection_is_not_logged(monkeypatch, capsys):
    """Nothing is logged if no selection was recorded for the display."""
    monkeypatch.setattr(
        profile_loader,
        "get_last_display_profile_selection",
        lambda devicekey: None,
        raising=False,
    )
    loader = make_loader()
    loader._log_profile_selection("Display 1", "key", "key")
    assert capsys.readouterr().out == ""
    assert loader._profile_selections == {}
