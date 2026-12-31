"""Argyll utilities situated here.

The utilities that were previously spread around are gathered here.
"""

# Standard Library Imports
from __future__ import annotations

import contextlib
import json
import os
import re
import string
import subprocess as sp
import sys
import time
import urllib.error
import urllib.request
import weakref
from collections.abc import Callable
from functools import cache
from typing import overload

# Local Imports
from displaycal import config, options
from displaycal.argyll.names import ALTNAMES as ARGYLL_ALTNAMES
from displaycal.argyll.names import NAMES as ARGYLL_NAMES
from displaycal.argyll.names import OPTIONAL as ARGYLL_OPTIONAL
from displaycal.config import (
    EXE_EXT,
    FS_ENC,
    get_data_path,
    getcfg,
)
from displaycal.utils.os_util import getenvu, safe_glob, which
from displaycal.utils.qt import is_gui_thread, running_qt_application
from displaycal.utils.strings import make_filename_safe

ARGYLL_UTILS = {}

#: The oldest ArgyllCMS version DisplayCAL works with. An older install is
#: treated like a missing one, see :func:`check_argyll_bin`.
MIN_ARGYLL_VERSION = "3.2.0"


def debug_print(*args, **kwargs) -> None:
    """Prints messages if DEBUG is set to 1 or higher."""
    if kwargs.pop("debug_level", 1) <= options.DEBUG:
        print(*args, **kwargs)


def verbose_print(*args, **kwargs) -> None:
    """Prints messages if VERBOSE is set to 1 or higher."""
    if kwargs.pop("verbose_level", 1) <= options.VERBOSE:
        print(*args, **kwargs)


def get_path_from_env() -> list[str]:
    """Parse environment paths into a list.

    Returns:
        list[str]: A list of paths.
    """
    return getenvu("PATH", os.defpath).split(os.pathsep)


def find_argyll_bin_dir(paths: None | list[str] = None) -> None | str:
    """Find the directory of the Argyll binaries, whatever their version is.

    Args:
        paths (None | list[str]): The paths to look for.

    Returns:
        None | str: The directory, or None if a required binary is missing or
            isn't in the same directory as the others.
    """
    prev_dir = None
    cur_dir = os.curdir
    for name in ARGYLL_NAMES:
        exe = get_argyll_util(name, paths)
        if not exe:
            if name in ARGYLL_OPTIONAL:
                continue
            return None
        cur_dir = os.path.dirname(exe)
        if not prev_dir:
            prev_dir = cur_dir
            continue
        if cur_dir == prev_dir:
            continue
        if name in ARGYLL_OPTIONAL:
            verbose_print(
                f"Warning: Optional Argyll executable {exe} is not "
                "in the same directory as the main executables "
                f"({prev_dir})."
            )
        else:
            verbose_print(
                f"Error: Main Argyll executable {exe} is not in the "
                f"same directory as the other executables ({prev_dir})."
            )
            return None
    return cur_dir


@cache
def _read_argyll_util_version(exe: str, _mtime_ns: int) -> None | str:
    """Return the version an Argyll executable prints in its usage text.

    Args:
        exe (str): The path of the executable.
        _mtime_ns (int): The modification time, so that an updated executable
            is asked again.

    Returns:
        None | str: The version, or None if it couldn't be determined.
    """
    startupinfo = None
    if sys.platform == "win32":
        startupinfo = sp.STARTUPINFO()
        startupinfo.dwFlags |= sp.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = sp.SW_HIDE
    try:
        output = sp.run(
            [exe, "-?"],
            check=False,
            stdin=sp.DEVNULL,
            stdout=sp.PIPE,
            stderr=sp.STDOUT,
            startupinfo=startupinfo,
            timeout=30,
        ).stdout
    except (OSError, sp.SubprocessError) as exception:
        print(f"Warning: Couldn't get the version of {exe}: {exception}")
        return None
    match = re.search(rb"Version (\d+(?:\.\d+)+\S*)", output or b"")
    return match.group(1).decode("utf-8", "replace") if match else None


def get_outdated_argyll_version(paths: None | list[str] = None) -> None | str:
    """Return the version of the found ArgyllCMS if it's too old.

    Args:
        paths (None | list[str]): The paths to look for.

    Returns:
        None | str: The version if it's older than :data:`MIN_ARGYLL_VERSION`.
            None if it's new enough, can't be determined, or if ArgyllCMS
            isn't found at all.
    """
    if not find_argyll_bin_dir(paths):
        return None
    # xicclu, as dispcal and the like look for displays and instruments first,
    # and icclu doesn't print the ArgyllCMS version
    exe = get_argyll_util("xicclu", paths)
    try:
        version = _read_argyll_util_version(exe, os.stat(exe).st_mtime_ns)
    except OSError:
        return None
    if version and not argyll_version_at_least(version, MIN_ARGYLL_VERSION):
        return version
    return None


def check_argyll_bin(paths: None | list[str] = None) -> bool:
    """Check if the Argyll binaries can be found and are new enough.

    Args:
        paths (None | list[str]): The paths to look for.

    Returns:
        bool: True if all required Argyll binaries are found and aren't older
            than :data:`MIN_ARGYLL_VERSION`, False otherwise.
    """
    cur_dir = find_argyll_bin_dir(paths)
    if not cur_dir:
        return False
    if version := get_outdated_argyll_version(paths):
        verbose_print(
            f"Error: ArgyllCMS {version} in {cur_dir} is too old, DisplayCAL "
            f"needs {MIN_ARGYLL_VERSION} or newer."
        )
        return False

    verbose_print("Argyll binary directory:", cur_dir, verbose_level=3)
    debug_print("[D] check_argyll_bin OK")
    if options.DEBUG >= 2:
        if not paths:
            paths = get_path_from_env()
            argyll_dir = (getcfg("argyll.dir") or "").rstrip(os.path.sep)
            if argyll_dir:
                if argyll_dir in paths:
                    paths.remove(argyll_dir)
                paths = [argyll_dir, *paths]
        print("[D] Search path:\n  ", "\n  ".join(paths))
    # Fedora doesn't ship Rec709.icm
    config.DEFAULTS["3dlut.input.profile"] = (
        get_data_path(os.path.join("ref", "Rec709.icm"))
        or get_data_path(os.path.join("ref", "sRGB.icm"))
        or ""
    )
    config.DEFAULTS["testchart.reference"] = (
        get_data_path(os.path.join("ref", "ColorChecker.cie")) or ""
    )
    config.DEFAULTS["gamap_profile"] = (
        get_data_path(os.path.join("ref", "sRGB.icm")) or ""
    )
    return True


def get_homebrew_argyll_bin() -> None | str:
    """Return Homebrew ArgyllCMS bin directory on macOS if available."""
    if sys.platform != "darwin":
        return None
    brew = which("brew") or which("brew", ["/opt/homebrew/bin", "/usr/local/bin"])
    if not brew:
        return None
    for formula in ("argyll-cms", "argyllcms"):
        try:
            result = sp.run(
                [brew, "--prefix", formula],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, ValueError, sp.SubprocessError):
            continue
        if result.returncode != 0:
            continue
        prefix = (result.stdout or "").strip()
        if not prefix:
            continue
        bin_dir = os.path.join(prefix, "bin")
        if check_argyll_bin([bin_dir]):
            return bin_dir
    return None


def get_macports_argyll_bin() -> None | str:
    """Return MacPorts ArgyllCMS bin directory on macOS if available.

    Apps started from the Finder don't have the MacPorts folder on their
    ``PATH``, so the default prefix is searched as well.

    Returns:
        None | str: The bin directory, or None if the ``argyll`` port isn't
            installed.
    """
    if sys.platform != "darwin":
        return None
    port = which("port") or which("port", ["/opt/local/bin"])
    if not port:
        return None
    bin_dir = os.path.dirname(port)
    return bin_dir if check_argyll_bin([bin_dir]) else None


def _no_missing_argyll_prompt() -> None:
    """Stand for "no prompt registered" in :data:`_missing_argyll_prompt`."""


#: Returns the prompt registered with :func:`set_missing_argyll_prompt`, or
#: None if there is none or its window is gone (a method is kept weakly, so a
#: closed window isn't kept alive).
_missing_argyll_prompt: Callable[[], None | Callable[[], None]] = (
    _no_missing_argyll_prompt
)


def set_missing_argyll_prompt(prompt: None | Callable[[], None]) -> None:
    """Register the Qt main window's "ArgyllCMS not found" prompt.

    :func:`check_set_argyll_bin` shows it if ArgyllCMS isn't found.

    The prompt runs on the GUI thread. It may return before ArgyllCMS is
    installed (the main window's "Download" runs in the background), in which
    case :func:`check_set_argyll_bin` returns False and the user retries the
    action once the download is done.

    Args:
        prompt (None | Callable[[], None]): Shows the prompt, or None to
            unregister. A bound method is kept as a weak reference.
    """
    global _missing_argyll_prompt
    if prompt is None:
        _missing_argyll_prompt = _no_missing_argyll_prompt
    elif hasattr(prompt, "__self__"):
        _missing_argyll_prompt = weakref.WeakMethod(prompt)
    else:

        def registered_prompt() -> Callable[[], None]:
            return prompt

        _missing_argyll_prompt = registered_prompt


def check_set_argyll_bin(paths: None | list[str] = None) -> bool:
    """Check if usable Argyll binaries can be found, otherwise let the user choose.

    Args:
        paths (list[str]): The paths to look for.
    """
    if check_argyll_bin(paths):
        return True
    app = running_qt_application()
    if app is None:
        # Nothing to show a prompt with, e.g. in a script
        return False
    if not is_gui_thread(app):
        # Qt widgets can't be shown from another thread
        print(
            "Warning: ArgyllCMS not found or too old, can't prompt outside the "
            "GUI thread."
        )
        return False
    prompt = _missing_argyll_prompt()
    if prompt is None:
        from displaycal.ui.argyll_prompt import prompt_missing_argyll

        prompt = prompt_missing_argyll
    prompt()
    return check_argyll_bin(paths)


def validate_search_paths(paths: None | list[str] = None) -> list[str]:
    """Validate the paths to look for Argyll utilities.

    Args:
        paths (None | list[str]): The paths to look for.

    Returns:
        list[str]: A list of paths to look for Argyll utilities.
    """
    cfg_argyll_dir = getcfg("argyll.dir")
    if not paths:
        paths = get_path_from_env()
        if argyll_dir := (cfg_argyll_dir or "").rstrip(os.path.sep):
            with contextlib.suppress(ValueError):
                paths.remove(argyll_dir)
            paths = [argyll_dir, *paths]
    return paths


def get_argyll_util(name: str, paths: None | list[str] = None) -> None | str:
    """Find a single Argyll utility. Return the full path.

    Args:
        name (str): The name of the utility.
        paths (None | list[str]): The paths to look for.

    Returns:
        None | str: None if not found or the path of the utility.
    """
    paths = validate_search_paths(paths)
    cache_key = os.pathsep.join(paths)
    if exe := ARGYLL_UTILS.get(cache_key, {}).get(name, None):
        return exe
    verbose_print(
        "Info: Searching for", name, "in", os.pathsep.join(paths), verbose_level=4
    )
    for path in paths:
        for altname in ARGYLL_ALTNAMES.get(name, []):
            if exe := which(f"{altname}{EXE_EXT}", [path]):
                break
        if exe:
            break

    verbose_print(
        *(
            ["Info:", name, "=", exe]
            if exe
            else [
                "Info:",
                "|".join(ARGYLL_ALTNAMES[name]),
                "not found in",
                os.pathsep.join(paths),
            ]
        ),
        verbose_level=4,
    )
    if exe:
        if cache_key not in ARGYLL_UTILS:
            ARGYLL_UTILS[cache_key] = {}
        ARGYLL_UTILS[cache_key][name] = exe
    return exe


def get_argyll_utilname(name: str, paths: None | list[str] = None) -> str:
    """Find a single Argyll utility.

    Args:
        name (str): The name of the utility.
        paths (None | list[str]): The paths to look for.

    Returns:
        str: The basename of the utility without extension, or an empty string
            if not found.
    """
    exe = get_argyll_util(name, paths)
    if exe:
        exe = os.path.basename(os.path.splitext(exe)[0])
    return exe


def get_argyll_version(
    name: str, silent: bool = False, paths: None | list[str] = None
) -> str:
    """Determine version of a certain Argyll utility.

    Args:
        name (str): The name of the Argyll utility.
        silent (bool): Silently check Argyll version. Default is False.
        paths (None | list[str]): Paths to look for Argyll executables.

    Returns:
        str: The Argyll utility version.
    """
    argyll_version_string = get_argyll_version_string(name, silent, paths)
    return parse_argyll_version_string(argyll_version_string)


def get_argyll_version_string(
    name: str, silent: bool = False, paths: None | str = None
) -> str:
    """Return the version of the requested Argyll utility.

    Args:
        name (str): The name of the Argyll utility.
        silent (bool): Silently check Argyll version. Default is False.
        paths (None | str): Paths to look for Argyll executables.

    Returns:
        str: The Argyll utility version.
    """
    argyll_version_string = "0.0.0"
    if (not silent or not check_argyll_bin(paths)) and (
        silent or not check_set_argyll_bin(paths)
    ):
        return argyll_version_string

    # Try getting the version from the log.txt file first
    argyll_dir = getcfg("argyll.dir")
    if argyll_dir:
        log_path = os.path.join(argyll_dir, "log.txt")
        if os.path.isfile(log_path):
            try:
                with open(log_path, "rb") as f:
                    log_data = f.read(150)
                match = re.search(rb"(?<=Version )\d+\.\d+\.\d+(_\w+)?", log_data)
                if match:
                    return match.group().decode("utf-8")
            except Exception as e:
                print(f"Error reading {log_path}: {e}")
    else:
        print("Warning: Argyll directory not set in config.")

    # If the log.txt file is not available or doesn't contain the version,
    # fall back to using the utility itself
    # to get the version

    cmd = get_argyll_util(name, paths)
    if sys.platform == "win32":
        startupinfo = sp.STARTUPINFO()
        startupinfo.dwFlags |= sp.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = sp.SW_HIDE
    else:
        startupinfo = None
    try:
        p = sp.Popen(
            [cmd.encode(FS_ENC), "-?"],
            stdin=sp.PIPE,
            stdout=sp.PIPE,
            stderr=sp.STDOUT,
            startupinfo=startupinfo,
        )
    except Exception as exception:
        print(exception)
        return argyll_version_string

    for line in (p.communicate(timeout=30)[0] or b"").splitlines():
        line = line.strip()
        if b"version" in line.lower():
            argyll_version_string = line[line.lower().find(b"version") + 8 :].decode(
                "utf-8"
            )
            break

    return argyll_version_string


def parse_argyll_version_string(argyll_version_string: str) -> list[int | str]:
    """Parse the Argyll version string.

    Args:
        argyll_version_string (str): The version string to parse.

    Returns:
        list[int | str]: A list of version components.
    """
    if isinstance(argyll_version_string, bytes):
        argyll_version_string = argyll_version_string.decode()
    argyll_version = re.findall(r"(\d+|[^.\d]+)", argyll_version_string)
    for i, v in enumerate(argyll_version):
        with contextlib.suppress(ValueError):
            argyll_version[i] = int(v)
    return argyll_version


def argyll_version_at_least(argyll_version_string: str, min_version: str) -> bool:
    """Return whether ``argyll_version_string`` is at least ``min_version``.

    Compares parsed, numeric version components instead of the raw strings,
    so double-digit components (e.g. ``"1.10.0"``) sort correctly instead of
    lexicographically (where ``"1.10.0" < "1.3.3"``).

    Args:
        argyll_version_string (str): E.g. ``getcfg("argyll.version")``.
        min_version (str): A dotted, purely numeric version, e.g. ``"1.6"``.

    Returns:
        bool: Whether ``argyll_version_string >= min_version``.
    """
    parsed = [
        v
        for v in parse_argyll_version_string(argyll_version_string)
        if isinstance(v, int)
    ]
    return parsed >= [int(v) for v in min_version.split(".")]


ARGYLLCMS_BINARIES_API_URL = (
    "https://api.github.com/repos/eoyilmaz/argyllcms-binaries/releases/latest"
)


@cache
def get_argyll_latest_version() -> str:
    """Return the latest ArgyllCMS version from the argyllcms-binaries releases.

    Returns:
        str: The latest version number.
    """
    default_version = config.DEFAULTS.get("argyll.version")
    max_retries = 5
    base_delay = 5
    request = urllib.request.Request(ARGYLLCMS_BINARIES_API_URL)  # noqa: S310, constant https URL
    # Authenticated GitHub API requests get a 5000/hour rate limit instead of
    # the 60/hour applied per-IP to anonymous requests, which CI runners can
    # exhaust quickly since they share IP pools. GITHUB_TOKEN is provided for
    # free by GitHub Actions when explicitly passed through to the job env.
    github_token = os.environ.get("GITHUB_TOKEN")
    if github_token:
        request.add_header("Authorization", f"Bearer {github_token}")
    for attempt in range(max_retries):
        try:
            response = urllib.request.urlopen(request, timeout=20)  # noqa: S310
            data = json.loads(response.read())
            break
        except urllib.error.HTTPError as exception:
            delay = base_delay * (2**attempt)
            if attempt < max_retries - 1:
                print(
                    f"HTTP {exception.code} fetching ArgyllCMS latest version: "
                    f"{exception}. Waiting {delay}s before retry..."
                )
                time.sleep(delay)
            else:
                print(f"Could not fetch ArgyllCMS latest version: {exception}")
                return default_version
        except (urllib.error.URLError, OSError, TimeoutError) as exception:
            delay = base_delay * (2**attempt)
            if attempt < max_retries - 1:
                print(
                    f"Error fetching ArgyllCMS latest version: {exception}. "
                    f"Waiting {delay}s before retry..."
                )
                time.sleep(delay)
            else:
                print(f"Could not fetch ArgyllCMS latest version: {exception}")
                return default_version
    else:
        return default_version
    tag_name = data.get("tag_name", "")
    if not re.match(r"^\d+\.\d+", tag_name):
        print(
            f"Could not parse ArgyllCMS latest version from "
            f"{ARGYLLCMS_BINARIES_API_URL}, falling back to {default_version}"
        )
        return default_version
    print(f"Latest ArgyllCMS version: {tag_name}")
    return tag_name


@overload
def make_argyll_compatible_path(path: bytes, is_name: bool = ...) -> bytes: ...


@overload
def make_argyll_compatible_path(path: str, is_name: bool = ...) -> str: ...


def make_argyll_compatible_path(path, is_name=False):
    r"""Make the path compatible with the Argyll utilities.

    This is currently only effective under Windows to make sure that any
    unicode 'division' slashes in the profile name are replaced with
    underscores.

    Args:
        path (bytes | str): The path to be made compatible.
        is_name (bool): If True, treat ``path`` as a single filename/profile
            name component instead of a real filesystem path. All invalid
            filename characters (including path separators such as ``/`` and
            ``\``) are replaced instead of being preserved as directory
            boundaries. Use this whenever the string is not guaranteed to be
            an actual, already validated path (e.g. an ICC profile
            description or a user-editable profile name).

    Returns:
        bytes | str: The compatible path.
    """
    if is_name:
        pattern = r'[\\/:;*?"<>|]+'
        substitute = "_"
        if isinstance(path, bytes):
            pattern = pattern.encode("utf-8")
            substitute = substitute.encode("utf-8")
        return make_filename_safe(re.sub(pattern, substitute, path))
    skip = -1
    regex = r"\\\\\?\\"
    driver_letter_escape_char = ":"
    os_path_sep = os.path.sep
    string_ascii_uppercase = string.ascii_uppercase
    if isinstance(path, bytes):
        regex = regex.encode("utf-8")
        driver_letter_escape_char = driver_letter_escape_char.encode("utf-8")
        os_path_sep = os_path_sep.encode("utf-8")
        string_ascii_uppercase = string_ascii_uppercase.encode("utf-8")

    if re.match(regex, path, re.I):
        # Don't forget about UNC paths:
        # \\?\UNC\Server\Volume\File
        # \\?\C:\File
        skip = 2

    parts = path.split(os_path_sep)
    if sys.platform == "win32" and len(parts) > skip + 1:
        driveletterpart = parts[skip + 1]
        if (
            len(driveletterpart) == 2
            and driveletterpart[0:1].upper() in string_ascii_uppercase
            and driveletterpart[1:2] == driver_letter_escape_char
        ):
            skip += 1

    for i, part in enumerate(parts):
        if i > skip:
            parts[i] = make_filename_safe(part)
    return os_path_sep.join(parts)


def get_argyll_instrument_config(what: None | str = None) -> list[str]:
    """Check for Argyll CMS udev rules/hotplug scripts.

    Args:
        what (str): The type of files to look for. Can be "installed",
            "expected", or None.

    Returns:
        list[str]: A list of file paths that match the criteria.
    """
    filenames = []
    if what == "installed":
        argyll_rule_filepaths = (
            "/etc/udev/rules.d/55-Argyll.rules",
            "/etc/udev/rules.d/45-Argyll.rules",
            "/etc/hotplug/Argyll",
            "/etc/hotplug/Argyll.usermap",
            "/lib/udev/rules.d/55-Argyll.rules",
            "/lib/udev/rules.d/69-cd-sensors.rules",
        )
        filenames = [
            filename for filename in argyll_rule_filepaths if os.path.isfile(filename)
        ]
    else:
        if what == "expected":

            def fn(filename: bytes | str) -> bytes | str:
                """Return the full path to the Argyll utility."""
                return filename
        else:
            fn = get_data_path
        if os.path.isdir("/etc/udev/rules.d"):
            if safe_glob("/dev/bus/usb/*/*"):
                # USB and serial instruments using udev, where udev
                # already creates /dev/bus/usb/00X/00X devices
                filenames.append(fn("usb/55-Argyll.rules"))
            else:
                # USB using udev, where there are NOT /dev/bus/usb/00X/00X
                # devices
                filenames.append(fn("usb/45-Argyll.rules"))
        elif os.path.isdir("/etc/hotplug"):
            # USB using hotplug and Serial using udev
            # (older versions of Linux)
            filenames.extend(
                fn(filename) for filename in ("usb/Argyll", "usb/Argyll.usermap")
            )
    return [filename for filename in filenames if filename]
