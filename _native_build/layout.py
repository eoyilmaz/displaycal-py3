"""Where things are in the source tree."""

import os
from glob import glob

SOURCE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PACKAGE_NAME = "displaycal"
"""str: The import name, the application itself is still named DisplayCAL."""
SRC_DIR = os.path.join(SOURCE_DIR, "src")
PACKAGE_DIR = os.path.join(SRC_DIR, PACKAGE_NAME)
DATA_DIR = os.path.join(PACKAGE_DIR, "data")
RESOURCES_DIR = os.path.join(PACKAGE_DIR, "ui", "resources")
ICONS_DIR = os.path.join(RESOURCES_DIR, "theme", "icons")
VERSION_FILE = os.path.join(PACKAGE_DIR, "VERSION")

DATA_ROOTS = ("", "data", "ui/resources")
"""tuple[str]: Folders of the package that hold data files.

The frozen applications have the contents of all of them in a single folder, so
``lang/en.yaml`` is ``data/lang/en.yaml`` in the package but
``Contents/Resources/lang/en.yaml`` in the macOS application.
"""


def to_package_patterns(pattern: str) -> list[str]:
    """Return a data file pattern relative to the package.

    Args:
        pattern (str): The pattern relative to one of the ``DATA_ROOTS``.

    Returns:
        list[str]: The matching patterns relative to the package.
    """
    patterns = [f"{root}/{pattern}".lstrip("/") for root in DATA_ROOTS]
    return [p for p in patterns if glob(os.path.join(PACKAGE_DIR, p))]
