"""Tests for the data files of the Windows (py2exe) build."""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from _native_build.layout import DATA_DIR, ICONS_DIR


@pytest.fixture
def freeze(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Import _native_build.freeze without py2exe, which only exists under Windows."""
    monkeypatch.setitem(sys.modules, "py2exe", SimpleNamespace(freeze=None))
    monkeypatch.setitem(sys.modules, "certifi", SimpleNamespace(where=lambda: None))
    monkeypatch.setenv("PATH", os.environ["PATH"])
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delitem(sys.modules, "_native_build.freeze", raising=False)
    module = importlib.import_module("_native_build.freeze")
    yield module
    sys.modules.pop("_native_build.freeze", None)


@pytest.mark.parametrize(
    "source, folder, pattern",
    [
        (Path(ICONS_DIR, "flags"), "theme/icons/flags", "*.png"),
        (Path(DATA_DIR, "ref"), "ref", "*.icc"),
    ],
    ids=["flags", "ref"],
)
def test_windows_build_includes_all_files_of_folder(
    freeze: ModuleType, source: Path, folder: str, pattern: str
) -> None:
    """The flags and the ICC profiles in `ref` are in the Windows build (#1293)."""
    _scripts, data_files = freeze._collect_data_files(
        use_sdl=False, doc="doc", data="data"
    )

    included = {
        os.path.basename(path)
        for target, paths in data_files
        if os.path.normpath(target) == os.path.normpath(f"data/{folder}")
        for path in paths
    }
    expected = {path.name for path in source.glob(pattern)}
    assert expected
    assert expected <= included
