"""Regression tests for the package discovery config in pyproject.toml.

See issue #993: namespace package discovery only had an exclude list, so any
other top-level directory became a package. Debian builds once per supported
Python and the second build picked up the first one's install tree under
`debian/`, which dh_python3 rejects.
"""

import tomllib
from glob import glob
from pathlib import Path

from setuptools import find_namespace_packages

from _native_build import layout

ROOT = Path(__file__).resolve().parent.parent


def _find_config():
    with open(ROOT / "pyproject.toml", "rb") as f:
        return tomllib.load(f)["tool"]["setuptools"]["packages"]["find"]


def test_only_displaycal_packages_are_discovered(tmp_path):
    """Stray top-level dirs with .py files must not be picked up as packages."""
    config = _find_config()
    (tmp_path / "src" / "displaycal" / "sub").mkdir(parents=True)
    (tmp_path / "src" / "displaycal" / "__init__.py").touch()
    (tmp_path / "src" / "displaycal" / "sub" / "mod.py").touch()
    stray = tmp_path / "debian" / "displaycal" / "usr" / "lib" / "displaycal"
    stray.mkdir(parents=True)
    (stray / "__init__.py").touch()
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "conf.py").touch()

    packages = find_namespace_packages(
        str(tmp_path / config["where"][0]),
        include=config.get("include", ("*",)),
        exclude=config.get("exclude", ()),
    )

    assert sorted(packages) == ["displaycal", "displaycal.sub"]


def test_real_tree_discovers_only_displaycal_packages():
    """The repo checkout itself must only yield displaycal packages."""
    config = _find_config()

    packages = find_namespace_packages(
        str(ROOT / config["where"][0]),
        include=config.get("include", ("*",)),
        exclude=config.get("exclude", ()),
    )

    assert "displaycal" in packages
    assert all(p == "displaycal" or p.startswith("displaycal.") for p in packages)


def test_bundled_files_are_package_data():
    """Every file of the data folders is in the wheel, not only the code."""
    with open(ROOT / "pyproject.toml", "rb") as f:
        patterns = tomllib.load(f)["tool"]["setuptools"]["package-data"]["displaycal"]
    package = Path(layout.PACKAGE_DIR)
    included = {
        Path(path)
        for pattern in patterns
        for path in glob(str(package / pattern), recursive=True)
    }
    for folder in ("data", "ui/resources"):
        files = {p for p in (package / folder).rglob("[!.]*") if p.is_file()}
        assert files
        assert files <= included
