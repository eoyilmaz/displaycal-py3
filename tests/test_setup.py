import os
import sys
import tomllib
from pathlib import Path

import pytest

from DisplayCAL import _setup
from DisplayCAL._setup import (
    _build_base_attrs,
    _collect_data_files,
    get_data,
    get_scripts,
)


@pytest.mark.parametrize(
    "tgt_dir, key, pkgname, excludes",
    [["DisplayCAL", "doc", None, ["LICENSE.txt"]]],
)
def test_get_data_returns_relative_paths(tgt_dir, key, pkgname, excludes):
    """DisplayCAL._setup.get_data() returns relative paths."""
    result = get_data(tgt_dir, key, pkgname, excludes)
    all_paths = []
    for r in result:
        all_paths += r[1]
    assert all([not os.path.isabs(path) for path in all_paths])


def test_scripts_do_not_duplicate_gui_scripts() -> None:
    """Launchers in pyproject.toml gui-scripts aren't installed from scripts/ too.

    Every launcher in scripts/ must still be installed exactly one way.
    """
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    gui_scripts = set(
        tomllib.loads(pyproject.read_text("utf-8"))["project"]["gui-scripts"]
    )
    scripts = get_scripts()

    attrs = _build_base_attrs(
        do_py2app=False,
        scripts=scripts,
        package_data={},
        data_files=[],
    )

    installed = {os.path.basename(s) for s in attrs["scripts"]}
    assert installed.isdisjoint(gui_scripts)
    expected = {script for script, _desc in scripts}
    if sys.platform == "darwin":
        expected.discard("displaycal-apply-profiles")
    assert expected <= installed | gui_scripts


@pytest.mark.skipif(sys.platform == "win32", reason="needs os.geteuid()")
def test_linux_app_data_is_only_installed_in_the_package(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """App data isn't duplicated in share/DisplayCAL on Linux (#1175)."""
    monkeypatch.setattr(_setup.sys, "platform", "linux")
    # These are None when the tests run on macOS
    monkeypatch.setattr(_setup, "AUTOSTART", "/etc/xdg/autostart")
    monkeypatch.setattr(_setup, "AUTOSTART_HOME", "/home/user/.config/autostart")

    package_data, _scripts, data_files = _collect_data_files(
        do_py2app=False, sdist=False, doc_layout="deb"
    )

    data = os.path.join("share", "DisplayCAL")
    in_share = {
        target
        for target, files in data_files
        if files and (target == data or target.startswith(data + os.path.sep))
    }
    assert in_share == set()
    # `native_build.py manifest` picks the app data up from here
    assert "lang/*.yaml" in package_data["DisplayCAL"]
    # The files which do belong in share/ are still installed
    targets = {target for target, files in data_files if files}
    assert os.path.join("share", "applications") in targets
    assert os.path.join("share", "metainfo") in targets
    assert os.path.join("share", "man", "man1") in targets
    assert os.path.join("share", "icons", "hicolor", "256x256", "apps") in targets
