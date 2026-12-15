import os
import sys
import tomllib
from pathlib import Path

import pytest

from DisplayCAL._setup import _build_base_attrs, get_data, get_scripts


@pytest.mark.parametrize(
    "tgt_dir, key, pkgname, subkey, excludes",
    [["DisplayCAL", "doc", None, None, ["LICENSE.txt"]]],
)
def test_get_data_returns_relative_paths(tgt_dir, key, pkgname, subkey, excludes):
    """DisplayCAL._setup.get_data() returns relative paths."""
    result = get_data(tgt_dir, key, pkgname, subkey, excludes)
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
        setuptools_flag=False,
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
