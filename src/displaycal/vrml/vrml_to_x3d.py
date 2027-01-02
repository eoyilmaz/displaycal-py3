"""Convert VRML files to X3D from the command line.

The converter window is in :mod:`displaycal.ui.tools.vrml_to_x3d`.
"""

from __future__ import annotations

import os
import sys

from displaycal.utils.os_util import (
    launch_file,
    make_win32_compatible_long_path,
    waccess,
)
from displaycal.vrml import x3dom


def main() -> None:
    """Convert the files given on the command line."""
    args = sys.argv[1:]
    if "--help" in args or not args:
        display_help_message()
        if "--help" in args:
            return
    cache = "--no-cache" not in args
    embed = "--embed" in args
    force = "--force" in args
    html = "--no-html" not in args
    view = "--view" in args
    result = None
    for arg in args:
        if not arg.startswith("--"):
            result = vrmlfile2x3dfile(arg, html, embed, view, force, cache)
    if result is None:
        print("No filename given.")
    if (
        sys.stdout
        and hasattr(sys.stdout, "isatty")
        and sys.stdout.isatty()
        and "--batch" not in args
    ):
        input("Press RETURN to exit")
    sys.exit(int(not result))


def display_help_message() -> None:
    """Print the command line help."""
    print("Convert VRML file to X3D")
    print("Author: Florian Hoech, licensed under the GPL version 3")
    print(f"Usage: {os.path.basename(sys.argv[0])} [OPTION]... FILE...")
    print("The output is written to FILENAME.x3d(.html)")
    print("")
    print("  --embed      Embed viewer components in HTML instead of referencing them")
    print("  --force      Force fresh download of viewer components")
    print(
        "  --no-cache   Don't use viewer components cache (only uses existing cache if"
    )
    print("               embedding components, can be overridden with --force)")
    print("  --no-gui     Don't use GUI (console mode)")
    print("  --no-html    Don't generate HTML file")
    print("  --view       View the generated file (if no GUI)")
    print("  --batch      Don't pause after processing (if no GUI)")
    print("  FILE         Filename of VRML file to convert")


def vrmlfile2x3dfile(
    vrmlpath: str,
    html: bool = True,
    embed: bool = False,
    view: bool = False,
    force: bool = False,
    cache: bool = True,
) -> bool:
    """Convert a VRML file to X3D, next to the VRML file.

    Args:
        vrmlpath (str): Path to the VRML file to convert.
        html (bool): Whether to generate an HTML file with the X3D viewer.
        embed (bool): Whether to embed the X3D viewer components in the HTML.
        view (bool): Whether to view the generated file after conversion.
        force (bool): Whether to force a fresh download of viewer components.
        cache (bool): Whether to use the viewer components cache.

    Returns:
        bool: True if the conversion was successful, False otherwise.
    """
    if not os.path.isfile(vrmlpath):
        print(f"{vrmlpath!r} is not a file.")
        return False
    x3dpath = f"{os.path.splitext(vrmlpath)[0]}.x3d"
    dirname = os.path.dirname(x3dpath)
    if not waccess(dirname, os.W_OK):
        print(f"{dirname!r} is not writable.")
        return False
    finalpath = f"{x3dpath}.html" if html else x3dpath
    if sys.platform == "win32":
        vrmlpath = make_win32_compatible_long_path(vrmlpath)
        finalpath = make_win32_compatible_long_path(finalpath)
        x3dpath = finalpath[:-5] if html else finalpath
    result = x3dom.vrmlfile2x3dfile(vrmlpath, x3dpath, html, embed, force, cache, None)
    if isinstance(result, Exception) or not result:
        return False
    if view:
        launch_file(finalpath)
    return True


if __name__ == "__main__":
    main()
