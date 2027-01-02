"""The real reason is shown when the Qt bindings can't be imported.

qtpy hides it behind "No Qt bindings could be found", which looks like PySide6
is missing when it is there but can't be loaded, e.g. on an old macOS.
"""

import subprocess as sp
import sys

import pytest

from DisplayCAL import main

pytest.importorskip("qtpy")

OLD_MACOS_ERROR = (
    "dlopen(PySide6/QtCore.abi3.so, 0x0002): Symbol not found: "
    "_os_sync_wait_on_address (built for macOS 14.4 which is newer than running OS)"
)


def test_error_hidden_by_qtpy_is_shown():
    """Run with the real qtpy, in a new process as Qt is already imported here."""
    script = f"""
import sys

class Finder:
    def find_spec(self, name, path=None, target=None):
        if name == "PySide6.QtCore":
            raise ImportError({OLD_MACOS_ERROR!r})

sys.meta_path.insert(0, Finder())
from DisplayCAL.main import initialize_qt_module
initialize_qt_module()
"""
    result = sp.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 1
    assert OLD_MACOS_ERROR in result.stderr
    assert "No Qt bindings could be found" not in result.stderr
    assert "pip install" not in result.stderr
    assert "--wx" in result.stderr


def test_other_bindings_are_not_used_if_pyside6_is_broken(tmp_path):
    """qtpy >= 2.5 would continue with PyQt5 if it's installed."""
    package = tmp_path / "PyQt5"
    package.mkdir()
    (package / "__init__.py").touch()
    (package / "QtCore.py").write_text(
        "PYQT_VERSION_STR = QT_VERSION_STR = __version__ = '5.15.2'\n"
    )
    script = f"""
import sys

class Finder:
    def find_spec(self, name, path=None, target=None):
        if name == "PySide6.QtCore":
            raise ImportError({OLD_MACOS_ERROR!r})

sys.meta_path.insert(0, Finder())
sys.path.insert(0, {str(tmp_path)!r})
from DisplayCAL.main import initialize_qt_module
initialize_qt_module()
"""
    result = sp.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 1
    assert OLD_MACOS_ERROR in result.stderr


@pytest.mark.parametrize(
    "error, hint",
    [
        (ModuleNotFoundError("No module named 'qtpy'", name="qtpy"), "install qtpy"),
        (
            ModuleNotFoundError("No module named 'PySide6'", name="PySide6"),
            "install PySide6-Essentials",
        ),
        (
            ImportError(
                "cannot import name '__version__' from 'PySide6' (unknown location)",
                name="PySide6",
            ),
            "--force-reinstall PySide6-Essentials",
        ),
        (ImportError("libEGL.so.1: cannot open shared object file"), "force-reinstall"),
    ],
)
def test_pip_hints_are_for_source_installs_only(error, hint, monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert hint in main._get_qt_import_error_message(error)

    monkeypatch.setattr(sys, "frozen", "macosx_app", raising=False)
    msg = main._get_qt_import_error_message(error)
    assert "pip install" not in msg
    assert str(error) in msg
    assert "--wx" in msg
