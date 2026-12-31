#!/usr/bin/env python3
"""Thin PEP 517 entry point.

setuptools' `build_meta` backend execs whatever file is literally named
`setup.py` on every build hook call, so this file has to exist and has to
route to the real build, `_native_build.setuptools_build.main()`: that is where
`data_files` (desktop entries, icons, man pages, the appdata.xml and
copyright templates, ...) is actually assembled, pyproject.toml has no
declarative equivalent for it that can depend on the platform.

The packaging commands (`appdata`, `inno`, `manifest`, `py2app`, ...) are
only reachable by invoking `native_build.py` directly. The only other job
of this file is making sure the couple of `dist/` files that the
`data_files` unconditionally references (`dist/copyright` and the
appdata.xml) exist before the real build runs.
"""

import sys
from pathlib import Path

pydir = Path(__file__).resolve().parent

sys.path.insert(0, str(pydir / "src"))
sys.path.insert(1, str(pydir))


def setup() -> None:
    """Ensure the dist/ template files exist, then run the real build."""
    import native_build
    from _native_build.templates import get_build_time

    argv = sys.argv
    try:
        sys.argv = [argv[0], "appdata"]
        native_build.setup()
    finally:
        sys.argv = argv

    # native_build.setup() just populated NAME/DOMAIN/AUTHOR/... as module
    # globals (used by replace_placeholders()'s template mapping), so this
    # has to run after it, not before.
    native_build.replace_placeholders(
        pydir / "misc" / "debian.copyright",
        pydir / "dist" / "copyright",
        get_build_time(),
    )

    from _native_build.setuptools_build import main

    main()


if __name__ == "__main__":
    setup()
