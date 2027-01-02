"""Finding the ArgyllCMS installed with MacPorts."""

import pytest

from displaycal.argyll import tools as argyll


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
