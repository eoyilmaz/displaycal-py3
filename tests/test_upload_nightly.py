"""Tests for `misc/upload_nightly.sh`."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "misc" / "upload_nightly.sh"

# Stands in for the GitHub CLI, the assets are the lines of a text file
FAKE_GH = """#!/bin/bash
set -e
case "$2" in
  upload) basename "$4" >> "$ASSETS" ;;
  view) sort -u "$ASSETS" ;;
  delete-asset) grep -vxF "$4" "$ASSETS" > "$ASSETS.new"; mv "$ASSETS.new" "$ASSETS" ;;
esac
"""

ASSETS = {
    "DisplayCAL-3.10.2.dev13-nightly-Linux-amd64.deb",
    "DisplayCAL-3.10.2.dev13-nightly-macOS-arm64.dmg",
    "DisplayCAL-4.0.0.dev1-nightly-Linux-amd64.deb",
    "DisplayCAL-4.0.0.dev1-nightly-macOS-arm64.dmg",
}


@pytest.mark.skipif(sys.platform == "win32", reason="Needs a POSIX shell")
@pytest.mark.parametrize(
    ("version", "replaced"),
    [
        ("3.10.2.dev14", "3.10.2.dev13"),
        ("3.11.0.dev1", "3.10.2.dev13"),
        ("4.0.0.dev2", "4.0.0.dev1"),
        # The same version is uploaded again
        ("4.0.0.dev1", "4.0.0.dev1"),
        # Not the same major version as 4
        ("40.0.0", None),
    ],
)
def test_only_the_same_major_version_is_replaced(tmp_path, version, replaced):
    """The nightly builds of 3.x and 4.x are kept next to each other."""
    script = tmp_path / "misc" / SCRIPT.name
    script.parent.mkdir()
    shutil.copy(SCRIPT, script)
    version_file = tmp_path / "src" / "displaycal" / "VERSION"
    version_file.parent.mkdir(parents=True)
    version_file.write_text(version)
    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    assets = tmp_path / "assets"
    assets.write_text("\n".join(sorted(ASSETS)) + "\n")
    build = tmp_path / "displaycal.deb"
    build.touch()

    subprocess.run(
        ["bash", str(script), str(build), "Linux-amd64.deb"],
        check=True,
        env={
            **os.environ,
            "ASSETS": str(assets),
            "GITHUB_REPOSITORY": "owner/repo",
            "PATH": f"{gh.parent}{os.pathsep}{os.environ['PATH']}",
        },
    )

    expected = ASSETS | {f"DisplayCAL-{version}-nightly-Linux-amd64.deb"}
    if replaced != version:
        expected -= {f"DisplayCAL-{replaced}-nightly-Linux-amd64.deb"}
    assert set(assets.read_text().split()) == expected
