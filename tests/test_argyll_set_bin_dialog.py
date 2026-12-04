"""The "ArgyllCMS not found" choice dialog shows a wrapped message.

wx.SingleChoiceDialog doesn't wrap its message, so the one long sentence
made a very wide, flat dialog.
"""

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
