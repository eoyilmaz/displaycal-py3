"""The wx "ArgyllCMS not found" choice dialog: wrapped message, MacPorts.

wx.SingleChoiceDialog doesn't wrap its message, so the one long sentence
made a very wide, flat dialog.
"""

import pytest

from DisplayCAL import argyll
from DisplayCAL import localization as lang


def test_argyll_notfound_choice_message_is_wrapped():
    lang.init()
    message = argyll.get_argyll_notfound_choice_message()

    assert " ".join(message.split()) == " ".join(
        lang.getstr("dialog.argyll.notfound.choice").split()
    )
    assert "\n" in message
    assert max(len(line) for line in message.splitlines()) <= 70


def test_argyll_notfound_choice_message_honors_width():
    lang.init()
    message = argyll.get_argyll_notfound_choice_message(40)

    assert max(len(line) for line in message.splitlines()) <= 40


@pytest.fixture
def macports(monkeypatch):
    """The ``argyll`` port is installed, ``port`` isn't on the PATH."""

    def which(name, paths=None):
        return "/opt/local/bin/port" if paths == ["/opt/local/bin"] else None

    monkeypatch.setattr(argyll.sys, "platform", "darwin")
    monkeypatch.setattr(argyll, "which", which)
    monkeypatch.setattr(
        argyll, "check_argyll_bin", lambda paths=None: paths == ["/opt/local/bin"]
    )


def test_macports_argyll_bin_is_found_without_path(macports):
    assert argyll.get_macports_argyll_bin() == "/opt/local/bin"


def test_macports_argyll_bin_without_the_argyll_port(macports, monkeypatch):
    monkeypatch.setattr(argyll, "check_argyll_bin", lambda paths=None: False)
    assert argyll.get_macports_argyll_bin() is None


def test_macports_argyll_bin_without_macports(macports, monkeypatch):
    monkeypatch.setattr(argyll, "which", lambda name, paths=None: None)
    assert argyll.get_macports_argyll_bin() is None


def test_macports_argyll_bin_is_macos_only(macports, monkeypatch):
    monkeypatch.setattr(argyll.sys, "platform", "linux")
    assert argyll.get_macports_argyll_bin() is None


def test_wx_dialog_offers_the_macports_install(monkeypatch):
    """Choosing it configures ``argyll.dir`` right away."""
    pytest.importorskip("wx")
    from DisplayCAL.wx_addons import wx

    lang.init()
    label = lang.getstr("argyll.use_macports", "/opt/local/bin")

    class Parent:
        def IsShownOnScreen(self):
            return True

    class ChoiceDialog:
        def __init__(self, parent, message, caption, choices, style=0):
            self.choices = choices

        def SetSelection(self, index):
            pass

        def ShowModal(self):
            return wx.ID_OK

        def GetSelection(self):
            return self.choices.index(label)

        def Destroy(self):
            pass

    calls = []
    monkeypatch.setattr(wx, "GetApp", lambda: object())
    monkeypatch.setattr(wx, "SingleChoiceDialog", ChoiceDialog)
    monkeypatch.setattr(
        wx, "DirDialog", lambda *args, **kwargs: pytest.fail("asked for a folder")
    )
    monkeypatch.setattr(argyll, "prompt_argyll_dir", lambda *args: "")
    monkeypatch.setattr(argyll, "check_argyll_bin", lambda paths=None: False)
    monkeypatch.setattr(argyll, "get_homebrew_argyll_bin", lambda: None)
    monkeypatch.setattr(argyll, "get_macports_argyll_bin", lambda: "/opt/local/bin")
    monkeypatch.setattr(argyll, "setcfg", lambda *args: calls.append(args))
    monkeypatch.setattr(argyll, "writecfg", lambda: calls.append("written"))

    assert argyll.set_argyll_bin(Parent()) is True
    assert calls == [("argyll.dir", "/opt/local/bin"), "written"]
