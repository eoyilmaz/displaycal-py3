"""The command line VRML converter."""

import sys

import pytest

from displaycal.vrml import vrml_to_x3d


@pytest.fixture
def converted(monkeypatch):
    """Collect the conversions instead of running them."""
    calls = []
    monkeypatch.setattr(
        vrml_to_x3d.x3dom, "vrmlfile2x3dfile", lambda *args: calls.append(args) or True
    )
    return calls


def test_converts_the_given_files(converted, monkeypatch, tmp_path):
    path = tmp_path / "gamut.wrl"
    path.write_text("#VRML V2.0 utf8")
    monkeypatch.setattr(sys, "argv", ["x", "--batch", "--embed", str(path)])
    with pytest.raises(SystemExit) as exc_info:
        vrml_to_x3d.main()
    assert exc_info.value.code == 0
    [(source, target, html, embed, force, cache, worker)] = converted
    assert source.endswith("gamut.wrl")
    assert target.endswith("gamut.x3d")
    assert (html, embed, force, cache, worker) == (True, True, False, True, None)


def test_file_in_the_current_directory(converted, monkeypatch, tmp_path):
    (tmp_path / "gamut.wrl").write_text("#VRML V2.0 utf8")
    monkeypatch.chdir(tmp_path)
    assert vrml_to_x3d.vrmlfile2x3dfile("gamut.wrl")
    assert len(converted) == 1


def test_missing_file_fails(converted, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["x", "--batch", str(tmp_path / "none.wrl")])
    with pytest.raises(SystemExit) as exc_info:
        vrml_to_x3d.main()
    assert exc_info.value.code == 1
    assert converted == []


def test_help_only_prints(converted, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["x", "--help"])
    vrml_to_x3d.main()
    assert "Usage:" in capsys.readouterr().out
    assert converted == []
