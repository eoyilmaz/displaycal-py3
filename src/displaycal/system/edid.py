"""Retrieve and parse EDID (Extended Display Identification Data) from various OSes.

It includes methods for fetching EDID data from Windows, macOS, and other
platforms, as well as parsing the EDID data into a structured format.
"""

from __future__ import annotations

import binascii
import contextlib
import json
import math
import os
import re
import string
import struct
import subprocess
import sys
from hashlib import md5

if sys.platform == "win32":
    import threading

    # Use registry as fallback for Win2k/XP/2003
    import winreg

    from DisplayCAL import util_win

    wmi = None
    if sys.getwindowsversion() >= (6,):
        # Use WMI for Vista/Win7
        import pythoncom

        with contextlib.suppress(ImportError):
            import wmi
    else:
        # Use registry as fallback for Win2k/XP/2003
        import winreg

from DisplayCAL import config, real_display_size_mm
from DisplayCAL.util_os import which
from DisplayCAL.util_str import safe_str

HEADER = (0, 8)
MANUFACTURER_ID = (8, 10)
PRODUCT_ID = (10, 12)
SERIAL_32 = (12, 16)
WEEK_OF_MANUFACTURE = 16
YEAR_OF_MANUFACTURE = 17
EDID_VERSION = 18
EDID_REVISION = 19
MAX_H_SIZE_CM = 21
MAX_V_SIZE_CM = 22
GAMMA = 23
FEATURES = 24
LO_RG_XY = 25
LO_BW_XY = 26
HI_R_X = 27
HI_R_Y = 28
HI_G_X = 29
HI_G_Y = 30
HI_B_X = 31
HI_B_Y = 32
HI_W_X = 33
HI_W_Y = 34
BLOCKS = ((54, 72), (72, 90), (90, 108), (108, 126))
BLOCK_TYPE = 3
BLOCK_CONTENTS = (5, 18)
BLOCK_TYPE_SERIAL_ASCII = b"\xff"
BLOCK_TYPE_ASCII = b"\xfe"
BLOCK_TYPE_MONITOR_NAME = b"\xfc"
BLOCK_TYPE_COLOR_POINT = b"\xfb"
BLOCK_TYPE_COLOR_MANAGEMENT_DATA = b"\xf9"
EXTENSION_FLAG = 126
CHECKSUM = 127
BLOCK_DI_EXT = b"\x40"
TRC = (81, 127)

PNP_ID_CACHE = {}


def combine_hi_8lo(hi: int, lo: int) -> int:
    """Combine two 8-bit values into a single 16-bit value.

    Args:
        hi (int): The high byte.
        lo (int): The low byte.

    Returns:
        int: The combined 16-bit value.
    """
    return hi << 8 | lo


def get_edid(
    display_no: int = 0,
    display_name: None | str = None,
    device: None | str = None,
    identity: tuple[int, ...] = (),
) -> dict:
    """Get and parse EDID. Return dict.

    On all platforms, display_no (zero-based) is used for index-based lookup.
    On Mac OS X, the EDID is matched by identity and display_name instead, see
    ``get_edid_darwin()``.

    Args:
        display_no (int): The display number (zero-based).
        display_name (None | str): The display name (preferred match on macOS).
        device (None | str): The device identifier.
        identity (tuple[int, ...]): The display's EDID ``(vendor_id,
            product_id, serial_number)`` as CoreGraphics reports them (macOS
            only).

    Returns:
        dict: Parsed EDID data.
    """
    edid = None
    if sys.platform == "win32":
        edid = get_edid_windows(display_no, device)
    elif sys.platform == "darwin":
        edid = get_edid_darwin(display_name, display_no, identity)
    else:
        edid = get_edid_from_xrandr(display_no)

    if edid and len(edid) >= 128:
        return parse_edid(edid)

    return {}


def get_edid_windows(display_no: int, device: str) -> bytes:
    """Get EDID for a Windows display.

    Tries WMI first (Vista+), falls back to the registry on all versions.

    Args:
        display_no (int): The display number (zero-based).
        device (str): The device identifier.

    Raises:
        WMIError: If WMI is available but the query fails.

    Returns:
        bytes: The EDID data.
    """
    if not device:
        # The ordering will work as long as Argyll continues using EnumDisplayMonitors
        monitors = util_win.get_real_display_devices_info()
        moninfo = monitors[display_no]
        device = util_win.get_active_display_device(moninfo["Device"])

    if not device:
        return None

    device_id = device.DeviceID.split("\\")[1]
    wmi_connection = None
    not_main_thread = threading.current_thread() is not threading.main_thread()

    if wmi:
        if not_main_thread:
            pythoncom.CoInitialize()
        wmi_connection = wmi.WMI(namespace="WMI")

    if wmi_connection:
        return get_edid_windows_wmi(device_id, wmi_connection, not_main_thread)
    return get_edid_windows_registry(device_id, device)


def get_edid_windows_wmi(
    device_id: str, wmi_connection: wmi.WMI, not_main_thread: bool
) -> bytes:
    """Get EDID using WMI for Windows Vista/Win7.

    Args:
        device_id (str): The device ID.
        wmi_connection (wmi.WMI): The WMI connection.
        not_main_thread (bool): Whether the current thread is not the main thread.

    Raises:
        WMIError: If there is an error with WMI.

    Returns:
        bytes: The EDID data.
    """
    edid = None

    # http://msdn.microsoft.com/en-us/library/Aa392707
    try:
        msmonitors = wmi_connection.WmiMonitorDescriptorMethods()
    except Exception as exception:
        if not_main_thread:
            pythoncom.CoUninitialize()
        raise WMIError(safe_str(exception)) from exception

    for msmonitor in msmonitors:
        if msmonitor.InstanceName.split("\\")[1] == device_id:
            try:
                edid = msmonitor.WmiGetMonitorRawEEdidV1Block(0)
            except Exception:
                # No EDID entry
                pass
            else:
                edid = bytes(edid[0])
                break

    if not_main_thread:
        pythoncom.CoUninitialize()

    return edid


def get_edid_windows_registry(id_: str, device: str) -> bytes:
    """Get EDID using the Windows registry for Win2k/XP/2003.

    Args:
        id_ (str): The device ID.
        device (str): The device identifier.

    Returns:
        bytes: The EDID data.
    """
    edid = None

    # http://msdn.microsoft.com/en-us/library/ff546173%28VS.85%29.aspx
    # "The Enum tree is reserved for use by operating system components,
    #  and its layout is subject to change. (...)
    #  Drivers and Windows applications must not access the Enum tree directly."
    # But do we care?
    # Probably not, as older Windows' API isn't likely gonna change.
    driver = "\\".join(device.DeviceID.split("\\")[-2:])
    subkey = f"SYSTEM\\CurrentControlSet\\Enum\\DISPLAY\\{id_}"

    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey)
    except OSError:
        # Registry error
        print(
            "Windows registry error: Key",
            f"HKEY_LOCAL_MACHINE\\{subkey}",
            "does not exist.",
        )
        return None

    numsubkeys, numvalues, mtime = winreg.QueryInfoKey(key)

    for i in range(numsubkeys):
        hkname = winreg.EnumKey(key, i)
        hk = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f"{subkey}\\{hkname}")

        try:
            test = winreg.QueryValueEx(hk, "Driver")[0]
        except OSError:
            # No Driver entry
            continue

        if test != driver:
            continue

        # Found our display device
        try:
            devparms = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                f"{subkey}\\{hkname}\\Device Parameters",
            )
        except OSError:
            # No Device Parameters (registry error?)
            print(
                "Windows registry error: Key",
                f"HKEY_LOCAL_MACHINE\\{subkey}\\{hkname}Device Parameters",
                "does not exist.",
            )
            continue

        try:
            edid = winreg.QueryValueEx(devparms, "EDID")[0]
        except OSError:
            # No EDID entry
            pass
        else:
            return edid

    return edid


def get_edid_darwin(
    display_name: str, display_no: int = 0, identity: tuple[int, ...] = ()
) -> None | bytes:
    """Get EDID via ioreg on macOS.

    ioreg lists the EDIDs in its own order and leaves out displays that don't
    expose one (e.g. the built-in display of an iMac), so its order can't be
    relied on to match the ArgyllCMS/CoreGraphics display order (issue #1151).
    The EDID is matched in order of decreasing reliability:

    1. ``identity``: the EDID vendor id, product id and serial number that
       CoreGraphics reports for the display (``CGDisplayVendorNumber()``,
       ``CGDisplayModelNumber()``, ``CGDisplaySerialNumber()``). The serial
       number tells apart two displays of the same model.
    2. ``display_name``: the EDID monitor name.
    3. ``display_no``: the EDID at this position in the ioreg list. Only used
       if the identity is unknown, e.g. because ArgyllCMS returns a generic
       name such as "Display #1" on macOS Tahoe / Apple Silicon (issue #773).
       With a known identity that matched no EDID, the display has none in
       ioreg and None is returned, rather than another display's EDID.

    Args:
        display_name (str): The display name reported by ArgyllCMS.
        display_no (int): Zero-based display index used as a fallback.
        identity (tuple[int, ...]): The ``(vendor_id, product_id,
            serial_number)`` of the display, if known.

    Returns:
        None | bytes: Raw EDID bytes or None.
    """
    # Get EDID via ioreg
    p = subprocess.Popen(
        ["ioreg", "-c", "IODisplay", "-S", "-w0"],  # noqa: S607
        stdout=subprocess.PIPE,  # noqa: S607
    )
    stdout, _ = p.communicate()
    if not stdout:
        return None
    all_edids = [
        edid
        for edid in [
            binascii.unhexlify(edid_hex)
            for edid_hex in re.findall(
                r'"IODisplayEDID"\s*=\s*<([0-9A-Fa-f]*)>', stdout.decode()
            )
        ]
        if edid and len(edid) >= 128
    ]
    if len(identity) >= 2:
        vendor_id, product_id = identity[:2]
        serial = identity[2] if len(identity) > 2 else None
        same_model = [
            edid
            for edid in all_edids
            if _edid_vendor_product(edid) == (vendor_id, product_id)
        ]
        for edid in same_model:
            if serial is not None and _edid_serial(edid) == serial:
                return edid
        if same_model:
            return same_model[0]
    for edid in all_edids:
        parsed_edid = parse_edid(edid)
        if parsed_edid.get("monitor_name", parsed_edid.get("ascii")) == display_name:
            return edid
    if identity:
        # The display has no EDID in ioreg, don't return another display's
        return None
    # Name-based match failed (ArgyllCMS gave a generic name like "Display #1").
    # Fall back to the display at the given index so that the EDID monitor name
    # can still be used for profile naming and display identification.
    if 0 <= display_no < len(all_edids):
        return all_edids[display_no]
    return None


def _edid_vendor_product(edid: bytes) -> tuple[int, int]:
    """Return the vendor and product ids of a raw EDID.

    The values are in the form CoreGraphics reports them:
    ``CGDisplayVendorNumber()`` is the big-endian manufacturer id and
    ``CGDisplayModelNumber()`` the little-endian product code.

    Args:
        edid (bytes): The raw EDID data.

    Returns:
        tuple[int, int]: The ``(vendor_id, product_id)``.
    """
    return (
        struct.unpack(">H", edid[MANUFACTURER_ID[0] : MANUFACTURER_ID[1]])[0],
        struct.unpack("<H", edid[PRODUCT_ID[0] : PRODUCT_ID[1]])[0],
    )


def _edid_serial(edid: bytes) -> int:
    """Return the 32-bit serial number of a raw EDID.

    Args:
        edid (bytes): The raw EDID data.

    Returns:
        int: The serial number, as ``CGDisplaySerialNumber()`` reports it.
    """
    return struct.unpack("<I", edid[SERIAL_32[0] : SERIAL_32[1]])[0]


def get_display_name_from_system_profiler(
    width: int,
    height: int,
    display_id: int | None = None,
    vendor_id: int | None = None,
    product_id: int | None = None,
) -> str | None:
    """Return the display model name from system_profiler on macOS.

    Used as a last-resort fallback when ioreg does not expose IODisplayEDID
    (e.g. Apple Silicon Macs running macOS Tahoe with external displays).

    Displays are matched in order of decreasing reliability:

    1. ``display_id``: the CoreGraphics ``CGDirectDisplayID``, which
       system_profiler reports as ``_spdisplays_displayID``.
    2. ``vendor_id`` and ``product_id``: the EDID vendor/product numbers
       (``CGDisplayVendorNumber()``/``CGDisplayModelNumber()``), which
       system_profiler reports as hex strings. Two displays with the same
       vendor/product ids are the same model, so the name is correct either
       way.
    3. Resolution, because system_profiler and ArgyllCMS may enumerate
       displays in different orders. When multiple displays share the same
       resolution the first match is returned, so this alone can't tell two
       different displays of the same resolution apart.

    Resolution strings like "1920 x 1080 (3840 x 2160 HiDPI)" contain multiple
    pairs; all pairs are tried so that both logical and physical resolutions match.
    Multiple resolution keys are checked in case macOS changes the key name.

    Args:
        width (int): Display width in pixels as reported by ArgyllCMS.
        height (int): Display height in pixels as reported by ArgyllCMS.
        display_id (None | int): CoreGraphics display id, if known.
        vendor_id (None | int): EDID vendor number, if known.
        product_id (None | int): EDID product number, if known.

    Returns:
        str | None: Display model name, or None if not determinable.
    """
    displays = _get_system_profiler_displays()

    if display_id is not None:
        for name, display in displays:
            if _parse_int(display.get("_spdisplays_displayID")) == display_id:
                return name

    if vendor_id is not None and product_id is not None:
        for name, display in displays:
            if (
                _parse_int(display.get("_spdisplays_display-vendor-id"), 16)
                == vendor_id
                and _parse_int(display.get("_spdisplays_display-product-id"), 16)
                == product_id
            ):
                return name

    for name, display in displays:
        if _system_profiler_display_has_resolution(display, width, height):
            return name
    return None


def _get_system_profiler_displays() -> list[tuple[str, dict]]:
    """Return the named display entries reported by system_profiler.

    Returns:
        list[tuple[str, dict]]: ``(name, entry)`` pairs, or [] if
            system_profiler couldn't be run or its output couldn't be parsed.
    """
    try:
        p = subprocess.Popen(
            ["system_profiler", "SPDisplaysDataType", "-json"],  # noqa: S607
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        stdout, _ = p.communicate()
        if not stdout:
            return []
        data = json.loads(stdout)
    except Exception:
        return []

    displays = []
    for gpu in data.get("SPDisplaysDataType", []):
        for display in gpu.get("spdisplays_ndrvs", []):
            name = display.get("_name", "").strip()
            if name:
                displays.append((name, display))
    return displays


def _parse_int(value: str | None, base: int = 10) -> int | None:
    """Parse a system_profiler id string as an integer.

    Args:
        value (None | str): The string value.
        base (int): The number base, system_profiler reports vendor and product
            ids as hex.

    Returns:
        None | int: The integer value, or None if it couldn't be parsed.
    """
    try:
        return int(str(value).strip(), base)
    except ValueError:
        return None


def _system_profiler_display_has_resolution(
    display: dict, width: int, height: int
) -> bool:
    """Return whether a system_profiler display entry has the given resolution.

    Args:
        display (dict): A system_profiler ``spdisplays_ndrvs`` entry.
        width (int): Display width in pixels.
        height (int): Display height in pixels.

    Returns:
        bool: True if any of the entry's resolutions matches.
    """
    for res_key in (
        "spdisplays_resolution",
        "_spdisplays_resolution",  # macOS Tahoe uses underscore prefix
        "spdisplays_native-resolution",
        "spdisplays_ui-resolution",
        "spdisplays_pixelresolution",
        "_spdisplays_pixels",  # macOS Tahoe physical pixel count
    ):
        resolution = display.get(res_key, "")
        if not resolution:
            continue
        # findall captures every (w, h) pair in strings like
        # "1920 x 1080 (3840 x 2160 HiDPI)" or "spdisplays_3840x2160"
        for w, h in re.findall(r"(\d+)\s*[xX×]\s*(\d+)", resolution):  # noqa: RUF001
            if int(w) == width and int(h) == height:
                return True
    return False


def _extract_xrandr_edid(section: bytes) -> tuple[bool, None | bytes]:
    """Return ``(has_edid_block, edid_bytes)`` for one ``xrandr`` output section."""
    match = re.search(rb"\n[ \t]*EDID(?:_DATA)?:[^\n]*\n((?:\t\t[^\n]*\n?)+)", section)
    if not match:
        return False, None
    hex_data = re.sub(rb"\s+", b"", match.group(1))
    if not hex_data:
        return False, None
    try:
        return True, binascii.unhexlify(hex_data)
    except (binascii.Error, ValueError):
        return True, None


def get_edid_from_xrandr(display_no: int) -> None | bytes:
    """Get EDID using `xrandr` utility.

    Tries to find the EDID by matching the xrandr output name stored in the
    display dict. When an output with that name exists, its EDID is returned,
    or None if it has no readable EDID, so another display's EDID is never
    used for it. Only when no output name matches (e.g. because ArgyllCMS
    reports a generic name such as "Monitor 1" or "Display #1" that does not
    appear in xrandr output, or because geometry-based display lookup returned
    nothing), falls back to collecting all EDID blocks from xrandr in output
    order and returning the block at position display_no.

    Args:
        display_no (int): The display number (zero-based).

    Returns:
        None | bytes: The EDID data.
    """
    display = real_display_size_mm.get_display(display_no)
    if display and (edid := display.get("edid")):
        # EDID already fetched (e.g. via Wayland DBus in get_wayland_display)
        return edid

    xrandr_bin = which("xrandr")
    if not xrandr_bin:
        return None

    stdout, _ = subprocess.Popen(  # noqa: S607
        [xrandr_bin, "--verbose"], stdout=subprocess.PIPE
    ).communicate()
    if not stdout:
        return None

    output_name = (display or {}).get("xrandr_name") or (display or {}).get("name")
    if isinstance(output_name, str):
        output_name = output_name.encode("utf-8")

    # ArgyllCMS >= 3.3.0 reports "Monitor 1, Output DP-2", which
    # real_display_size_mm parses into display["xrandr_name"] = b"DP-2".
    edids: list[None | bytes] = []
    for section in re.split(rb"(?m)^(?=\S)", stdout):
        header = section.partition(b"\n")[0].rstrip(b"\r")
        has_edid, edid = _extract_xrandr_edid(section)
        if output_name and (
            header.startswith(output_name + b" connected")
            or b", Output " + output_name + b" connected" in header
        ):
            return edid
        if has_edid:
            edids.append(edid)

    # Pass 2: index-based fallback for generic labels with no output name
    # (or when geometry lookup fails). Assumes single-display or matching order.
    return edids[display_no] if 0 <= display_no < len(edids) else None


def parse_manufacturer_id(block: bytes) -> str:
    """Parse the manufacturer id and return decoded string.

    The range is always ASCII charcode 64 to 95.

    Args:
        block (bytes): The block containing the manufacturer ID.

    Returns:
        str: The decoded manufacturer ID.
    """
    h = combine_hi_8lo(block[0], block[1])
    manufacturer_id = [
        chr(((h >> shift) & 0x1F) + ord("A") - 1) for shift in (10, 5, 0)
    ]
    return "".join(manufacturer_id).strip()


def get_manufacturer_name(manufacturer_id: str) -> str:
    """Try and get a nice descriptive string for our manufacturer id.

    This uses either hwdb or pnp.ids which will be looked for in several places.
    If it can't find the file, it returns None.

    Examples:
        SAM -> Samsung Electric Company
        NEC -> NEC Corporation

    hwdb/pnp.ids can be created from Excel data available from uefi.org:
        http://www.uefi.org/PNP_ACPI_Registry
        http://www.uefi.org/uefi-pnp-export
        http://www.uefi.org/uefi-acpi-export

    But it is probably a better idea to use HWDB as it contains various
    additions from other sources:
        https://github.com/systemd/systemd/blob/master/hwdb/20-acpi-vendor.hwdb

    Args:
        manufacturer_id (str): The manufacturer ID.

    Returns:
        str: The descriptive manufacturer name.
    """
    if not PNP_ID_CACHE:
        load_pnp_id_cache()

    return PNP_ID_CACHE.get(manufacturer_id)


def load_pnp_id_cache() -> None:
    """Load the `PNP_ID_CACHE` content from various possible locations."""
    for path in get_pnp_id_paths():
        if not os.path.isfile(path):
            continue

        try:
            with open(path, encoding="utf-8", errors="replace") as pnp_ids:
                lines = pnp_ids.readlines()
        except OSError:
            continue

        if path.endswith("hwdb"):
            parse_hwdb_data(lines)
        else:
            parse_pnpid_data(lines)


def get_pnp_id_paths() -> list:
    """Get the list of possible paths for the pnp.ids file.

    Returns:
        list: List of possible paths.
    """
    paths = [
        "/usr/lib/udev/hwdb.d/20-acpi-vendor.hwdb",  # systemd
        "/usr/share/hwdata/pnp.ids",  # hwdata, e.g. Red Hat
        "/usr/share/misc/pnp.ids",  # pnputils, e.g. Debian
        "/usr/share/libgnome-desktop/pnp.ids",
    ]  # fallback gnome-desktop
    # if sys.platform in ("darwin", "win32"):
    # fallback
    paths.append(os.path.join(config.PYDIR, "pnp.ids"))
    # fallback for tests
    paths.append(os.path.join(config.PYDIR, "DisplayCAL", "pnp.ids"))
    return paths


def parse_hwdb_data(lines: list[str]) -> None:
    """Parse a from the hwdb file data.

    Updates the `PNP_ID_CACHE` dictionary with the parsed data.

    Args:
        lines (list[str]): The line to parse.
    """
    id_, name = None, None
    for line in lines:
        if line.strip().startswith("acpi:"):
            id_ = line.split(":")[1][:3]
            continue
        if line.strip().startswith("ID_VENDOR_FROM_DATABASE"):
            name = line.split("=", 1)[1].strip()
        else:
            continue
        if id_ and name and id_ not in PNP_ID_CACHE:
            PNP_ID_CACHE[id_] = name


def parse_pnpid_data(lines: list[str]) -> None:
    """Parse data from the pnp.ids file content.

    Args:
        lines (list[str]): The data to parse.
    """
    id_, name = None, None
    for line in lines:
        try:
            # Strip leading/trailing whitespace
            # (non-breaking spaces too)
            id_, name = line.strip(string.whitespace + "\u00a0").split(None, 1)
        except ValueError:
            id_, name = None, None
        if id_ and name and id_ not in PNP_ID_CACHE:
            PNP_ID_CACHE[id_] = name


def edid_get_bit(value: int, bit: int) -> int:
    """Get the bit value at the specified position.

    Args:
        value (int): The value to extract the bit from.
        bit (int): The bit position.

    Returns:
        int: The bit value.
    """
    return (value & (1 << bit)) >> bit


def edid_get_bits(value: int, begin: int, end: int) -> int:
    """Get the bits from the specified range.

    Args:
        value (int): The value to extract the bits from.
        begin (int): The starting bit position.
        end (int): The ending bit position.

    Returns:
        int: The extracted bits.
    """
    mask = (1 << (end - begin + 1)) - 1
    return (value >> begin) & mask


def edid_decode_fraction(high: int, low: int) -> float:
    """Decode a fraction from high and low bits.

    Args:
        high (int): The high bits.
        low (int): The low bits.

    Returns:
        float: The decoded fraction.
    """
    result = 0.0
    high = (high << 2) | low
    for i in range(10):
        result += edid_get_bit(high, i) * math.pow(2, i - 10)
    return result


def edid_parse_string(desc: bytes) -> bytes:
    """Parse a string from EDID data.

    Args:
        desc (bytes): The description to parse.

    Returns:
        bytes: The parsed string.
    """
    # Return value should match colord's cd_edid_parse_string in cd-edid.c
    # Remember: In C, NULL terminates a string, so do the same here
    # Replace newline with NULL
    desc = desc[:13].replace(b"\n", b"\x00").replace(b"\r", b"\x00")

    # Strip anything after the first NULL byte (if any)
    null_index: int = desc.find(b"\x00")
    if null_index != -1:
        desc = desc[:null_index]

    # Strip trailing whitespace
    desc = desc.rstrip()

    # Replace all non-printable chars with NULL
    desc = bytearray(desc)
    non_printable_count = 0
    for i in range(len(desc)):
        if desc[i] < 32 or desc[i] > 126:
            desc[i] = 0
            non_printable_count += 1

    # Only use string if max 4 replaced chars
    if non_printable_count <= 4:
        # Replace any NULL chars with dashes to make a printable string
        desc = desc.replace(b"\x00", b"-")
        return bytes(desc)

    return None


def parse_edid(edid: bytes) -> dict:
    """Parse raw EDID data (binary string) and return dict.

    Args:
        edid (bytes): The raw EDID data.

    Returns:
        dict: The parsed EDID data.
    """
    if len(edid) not in [128, 256, 384]:
        edid = fix_edid_encoding(edid)

    result = parse_edid_header(edid)
    result.update(parse_edid_basic_display_parameters(edid))
    result.update(parse_edid_chromaticity_coordinates(edid))
    result.update(parse_edid_descriptor_blocks(edid))
    result.update(parse_edid_extension_blocks(edid))

    return result


def fix_edid_encoding(edid: bytes) -> bytes:
    """Fix the encoding of EDID data.

    Args:
        edid (bytes): The EDID data to fix.

    Returns:
        bytes: The fixed EDID data.
    """
    # this is probably encoded/decoded in a wrong way and contains 2-bytes characters
    #
    # b"\xc2" and b"\xc3" are codepoints
    # they can only appear if the byte data is decoded with latin-1 and encoded
    # back with utf-8.
    # This apparently is a wrong conversion.
    if b"\xc2" in edid or b"\xc3" in edid:
        edid = edid.decode("utf-8").encode("latin-1")
    return edid


def parse_edid_header(edid: bytes) -> dict:
    """Parse the EDID header.

    Args:
        edid (bytes): The raw EDID data.

    Returns:
        dict: The parsed EDID header.
    """
    result = {
        "edid": edid,
        "hash": md5(edid).hexdigest(),  # noqa: S324
        "header": edid[HEADER[0] : HEADER[1]],
        "manufacturer_id": parse_manufacturer_id(
            edid[MANUFACTURER_ID[0] : MANUFACTURER_ID[1]]
        ),
    }
    manufacturer = get_manufacturer_name(result["manufacturer_id"])
    if manufacturer:
        result["manufacturer"] = manufacturer
    return result


def parse_edid_basic_display_parameters(edid: bytes) -> dict:
    """Parse the basic display parameters from the EDID data.

    Args:
        edid (bytes): The raw EDID data.

    Returns:
        dict: The parsed basic display parameters.
    """
    result = {
        "product_id": struct.unpack("<H", edid[PRODUCT_ID[0] : PRODUCT_ID[1]])[0],
        "serial_32": struct.unpack("<I", edid[SERIAL_32[0] : SERIAL_32[1]])[0],
        "week_of_manufacture": edid[WEEK_OF_MANUFACTURE],
        "year_of_manufacture": edid[YEAR_OF_MANUFACTURE] + 1990,
        "edid_version": edid[EDID_VERSION],
        "edid_revision": edid[EDID_REVISION],
        "max_h_size_cm": edid[MAX_H_SIZE_CM],
        "max_v_size_cm": edid[MAX_V_SIZE_CM],
    }
    if edid[GAMMA] != 0xFF:
        result["gamma"] = edid[GAMMA] / 100.0 + 1
    result["features"] = edid[FEATURES]
    return result


def parse_edid_chromaticity_coordinates(edid: bytes) -> dict:
    """Parse the chromaticity coordinates from the EDID data.

    Args:
        edid (bytes): The raw EDID data.

    Returns:
        dict: The parsed chromaticity coordinates.
    """
    return {
        "red_x": edid_decode_fraction(
            edid[HI_R_X], edid_get_bits(edid[LO_RG_XY], 6, 7)
        ),
        "red_y": edid_decode_fraction(
            edid[HI_R_Y], edid_get_bits(edid[LO_RG_XY], 4, 5)
        ),
        "green_x": edid_decode_fraction(
            edid[HI_G_X], edid_get_bits(edid[LO_RG_XY], 2, 3)
        ),
        "green_y": edid_decode_fraction(
            edid[HI_G_Y], edid_get_bits(edid[LO_RG_XY], 0, 1)
        ),
        "blue_x": edid_decode_fraction(
            edid[HI_B_X], edid_get_bits(edid[LO_BW_XY], 6, 7)
        ),
        "blue_y": edid_decode_fraction(
            edid[HI_B_Y], edid_get_bits(edid[LO_BW_XY], 4, 5)
        ),
        "white_x": edid_decode_fraction(
            edid[HI_W_X], edid_get_bits(edid[LO_BW_XY], 2, 3)
        ),
        "white_y": edid_decode_fraction(
            edid[HI_W_Y], edid_get_bits(edid[LO_BW_XY], 0, 1)
        ),
    }


def parse_edid_descriptor_blocks(edid: bytes) -> dict:
    """Parse the descriptor blocks from the EDID data.

    Args:
        edid (bytes): The raw EDID data.

    Returns:
        dict: The parsed descriptor blocks.
    """
    text_types = {
        BLOCK_TYPE_SERIAL_ASCII: "serial_ascii",
        BLOCK_TYPE_ASCII: "ascii",
        BLOCK_TYPE_MONITOR_NAME: "monitor_name",
    }
    result = {}
    # Parse descriptor blocks
    for start, stop in BLOCKS:
        block = edid[start:stop]
        if block[:BLOCK_TYPE] != b"\x00\x00\x00":
            # Ignore pixel clock data
            continue
        text_type = text_types.get(block[BLOCK_TYPE : BLOCK_TYPE + 1])
        if text_type:
            desc = edid_parse_string(block[BLOCK_CONTENTS[0] : BLOCK_CONTENTS[1]])
            if desc is not None:
                result[text_type] = desc.decode("utf-8")
        elif block[BLOCK_TYPE] == BLOCK_TYPE_COLOR_POINT:
            result.update(parse_color_point_data(block))
        elif block[BLOCK_TYPE] == BLOCK_TYPE_COLOR_MANAGEMENT_DATA:
            # TODO: Implement? How could it be used?
            result["color_management_data"] = block[
                BLOCK_CONTENTS[0] : BLOCK_CONTENTS[1]
            ]
    return result


def parse_color_point_data(block: bytes) -> dict:
    """Parse the color point data from the EDID data.

    Args:
        block (bytes): The block containing the color point data.

    Returns:
        dict: The parsed color point data.
    """
    result = {}
    for i in (5, 10):
        # 2nd white point index in range 1...255
        # 3rd white point index in range 2...255
        # 0 = do not use
        if block[i] <= i / 5:
            continue

        white_x = edid_decode_fraction(block[i + 2], edid_get_bits(block[i + 1], 2, 3))
        result[f"white_x_{block[i]}"] = white_x
        if "white_x" not in result:
            result["white_x"] = white_x
        white_y = edid_decode_fraction(block[i + 3], edid_get_bits(block[i + 1], 0, 1))
        result[f"white_y_{block[i]}"] = white_y
        if "white_y" not in result:
            result["white_y"] = white_y
        if block[i + 4] != 0xFF:
            gamma = block[i + 4] / 100.0 + 1
            result[f"gamma_{block[i]}"] = gamma
            if "gamma" not in result:
                result["gamma"] = gamma
    return result


def parse_edid_extension_blocks(edid: bytes) -> dict:
    """Parse the extension blocks from the EDID data.

    Args:
        edid (bytes): The raw EDID data.

    Returns:
        dict: The parsed extension blocks.
    """
    result = {
        "ext_flag": edid[EXTENSION_FLAG],
        "checksum": edid[CHECKSUM],
        "checksum_valid": sum(char for char in edid) % 256 == 0,
    }
    if len(edid) > 128 and result["ext_flag"] > 0:
        # Parse extension blocks
        block = edid[128:]
        while block:
            if block[0] == BLOCK_DI_EXT and block[TRC[0]] != "\0":
                # TODO: Implement
                pass
            block = block[128:]
    return result


class WMIError(Exception):
    """Custom exception for WMI errors."""
