"""Displays, their names and their calibration."""

from __future__ import annotations

import atexit
import contextlib
import os
import platform
import re
import shutil
import socket
import sys
import tempfile
import traceback
import warnings

from displaycal import config, defaultpaths
from displaycal import localization as lang
from displaycal.argyll.cgats import add_options_to_ti3
from displaycal.argyll.instruments import get_canonical_instrument_name
from displaycal.argyll.instruments import instruments as all_instruments
from displaycal.argyll.names import OBSERVERS
from displaycal.argyll.options import get_options_from_ti3
from displaycal.argyll.tools import (
    check_argyll_bin,
    check_set_argyll_bin,
    get_argyll_util,
    get_argyll_version_string,
    parse_argyll_version_string,
)
from displaycal.color import colormath
from displaycal.color.cgats import (
    CGATS,
    CGATSInvalidError,
    CGATSInvalidOperationError,
    CGATSKeyError,
    CGATSTypeError,
    CGATSValueError,
)
from displaycal.config import (
    DEFAULTS,
    ENC,
    FS_ENC,
    PROFILE_EXT,
    get_data_path,
    getcfg,
    is_ccxx_testchart,
    setcfg,
    split_display_name,
    writecfg,
)
from displaycal.icc_profile import (
    ICCProfile,
    ICCProfileInvalidError,
    get_display_profile,
)
from displaycal.meta import NAME as APPNAME
from displaycal.meta import VERSION_STRING
from displaycal.options import TEST, VERBOSE
from displaycal.system.edid import (
    WMIError,
    get_display_name_from_system_profiler,
    get_edid,
)
from displaycal.system.linux import colord
from displaycal.system.macos.videolut import get_macos_display_identity
from displaycal.utils.debughelpers import Error, UnloggedInfo
from displaycal.utils.file_checks import (
    check_cal_isfile,
    check_create_dir,
    check_profile_isfile,
)
from displaycal.utils.lists import intlist, natsort
from displaycal.utils.os_util import which
from displaycal.utils.rect import Rect
from displaycal.utils.strings import make_filename_safe, safe_asciize, safe_str

if sys.platform == "win32":
    import pywintypes

    from displaycal.system.windows import util as util_win

if sys.platform == "darwin":
    from displaycal.system.macos.util import get_model_id

real_display_size_mm = None
if sys.platform not in ("darwin", "win32"):
    try:
        from displaycal.system import real_display_size_mm
    except ImportError as exception:
        warnings.warn(str(exception), ImportWarning, stacklevel=2)


class DisplaysMixin:
    """Enumerate the displays and handle their video LUTs."""

    def check_display_conf_oy_compat(self, display_no):
        """Check the screen configuration for oyranos-monitor compatibility.

        oyranos-monitor works off screen coordinates, so it will not handle
        overlapping screens (like separate X screens, which will usually
        have the same x, y coordinates)!
        So, oyranos-monitor can only be used if:
        - There is more than one screen OR we use the 1st screen
        - The screens don't overlap

        """
        if len(self.display_rects) <= 1 and display_no != 1:
            return False
        oyranos = True
        for display_rect_1 in self.display_rects:
            for display_rect_2 in self.display_rects:
                if display_rect_1 is not display_rect_2 and display_rect_1.intersects(
                    display_rect_2
                ):
                    oyranos = False
                    break
            if not oyranos:
                break
        return oyranos

    def clear_argyll_info(self):
        """Clear Argyll CMS version, detected displays and instruments."""
        self.argyll_bin_dir = None
        self.argyll_version = [0, 0, 0]
        self.argyll_version_string = "0.0.0"
        self._displays = []
        self.display_edid = []
        self.display_manufacturers = []
        self.display_names = []
        self.display_generic_names = []
        self.display_rects = []
        self.displays = []
        self.instruments = []
        self.lut_access = []
        self.reset_argyll_enum()

    def reset_argyll_enum(self):
        """Reset auto-detected (during display/instrument enumeration) properties."""
        self.measurement_modes = {}
        self.argyll_virtual_display = None

    def enumerate_displays_and_ports(
        self,
        silent=False,
        check_lut_access=True,
        enumerate_ports=True,
        include_network_devices=True,
    ):
        """Enumerate the available displays and ports.

        Also sets Argyll version number, availability of certain options
        like black point rate, and checks LUT access for each display.

        """
        if (silent and check_argyll_bin()) or (not silent and check_set_argyll_bin()):
            displays = []
            xrandr_names = {}
            lut_access = []
            if VERBOSE >= 1:
                print(lang.getstr("enumerating_displays_and_comports"))
            instruments = []
            current_display_name = config.get_display_name()
            cfg_instruments = getcfg("instruments")
            current_instrument = config.get_instrument_name()
            if enumerate_ports:
                cmd = get_argyll_util("dispcal")
            else:
                cmd = get_argyll_util("dispwin")
                for instrument in cfg_instruments:
                    # Names are canonical from 1.1.4.7 onwards, but we may have
                    # verbose names from an old configuration
                    instrument = get_canonical_instrument_name(instrument)
                    if instrument.strip():
                        instruments.append(instrument)
            args = []
            if include_network_devices:
                args.append("-dcc:?")
            args.append("-?")
            argyll_bin_dir = os.path.dirname(cmd)
            if argyll_bin_dir != self.argyll_bin_dir:
                self.argyll_bin_dir = argyll_bin_dir
                print(self.argyll_bin_dir)
            result = self.exec_cmd(
                cmd,
                args,
                capture_output=True,
                skip_scripts=True,
                silent=True,
                log_output=False,
            )
            if isinstance(result, Exception):
                print(result)
            arg = None
            DEFAULTS["patterngenerator.prisma.argyll"] = 0
            n = -1
            self.display_rects = []
            non_standard_display_args = ("-dweb[:port]", "-dmadvr")
            if TEST:
                # Add dummy Chromecasts
                self.output.append(" -dcc[:n]")
                self.output.append("    100 = '\xd4\xc7\xf3 Test A'")
                self.output.append("    101 = '\xd4\xc7\xf3 Test B'")
            argyll_version_string = None
            self.reset_argyll_enum()
            for line in self.output:
                if not isinstance(line, str):
                    continue
                n += 1
                line = line.strip()
                if argyll_version_string is None and "version" in line.lower():
                    argyll_version_string = line[line.lower().find("version") + 8 :]
                    if argyll_version_string != self.argyll_version_string:
                        self.set_argyll_version_from_string(argyll_version_string)
                    print(f"ArgyllCMS {self.argyll_version_string}")
                    DEFAULTS["copyright"] = (
                        f"No copyright. Created with {APPNAME} {VERSION_STRING} and "
                        f"Argyll CMS {argyll_version_string}"
                    )

                    # TODO: OBSERVERS should include 2012_2 and 2012_10 already.
                    if self.argyll_version < [3, 4, 0]:
                        # Add CIE 2012 observers
                        valid_observers = natsort([*OBSERVERS, "2012_2", "2012_10"])
                    else:
                        # Add CIE 2015 observers (renamed from "2012_*" in
                        # ArgyllCMS 3.4.0; migrate any stored "2012_*" values
                        # so they don't silently fall back to the default
                        # "1931_2" observer and produce wrong results).
                        valid_observers = natsort([*OBSERVERS, "2015_2", "2015_10"])
                        observer_rename = {"2012_2": "2015_2", "2012_10": "2015_10"}
                    for key in [
                        "{}",
                        "colorimeter_correction.{}",
                        "colorimeter_correction.{}.reference",
                    ]:
                        key = key.format("observer")
                        config.VALID_VALUES[key] = valid_observers
                        if self.argyll_version >= [3, 4, 0]:
                            stored = getcfg(key, fallback=False, raw=True)
                            if stored in observer_rename:
                                setcfg(key, observer_rename[stored])
                    continue
                line = line.split(None, 1)
                if len(line) and line[0][0] == "-":
                    arg = line[0]
                    value = line[-1].split(None, 1)[0]
                    if arg == "-d" and not value.startswith("n"):
                        # Argyll lists -d madvr and -d dummy
                        # Use the non-space-delimited as the canonical form
                        arg += value
                    if arg in non_standard_display_args:
                        displays.append(arg)
                    elif arg == "-dprisma[:host]":
                        DEFAULTS["patterngenerator.prisma.argyll"] = 1
                    elif arg in ("-dvirtual", "-ddummy"):
                        # Custom modified Argyll V2.0.2 (-dvirtual)
                        # or Argyll (-d dummy)
                        self.argyll_virtual_display = arg[2:]
                        print("Argyll has virtual display support")
                elif len(line) > 1 and line[1][0] == "=":
                    value = line[1].strip(" ='")
                    if arg == "-d":
                        # Standard displays
                        match = re.findall(
                            r"(.+?),? at (-?\d+), (-?\d+), width (\d+), height (\d+)",
                            value,
                        )
                        if len(match):
                            xrandr_name = re.search(r", Output (.+)", match[0][0])
                            if xrandr_name:
                                xrandr_names[len(displays)] = xrandr_name.group(1)
                            display = "{} @ {}, {}, {}x{}".format(*match[0])
                            if " ".join(value.split()[-2:]) == "(Primary Display)":
                                display += " [PRIMARY]"
                            displays.append(display)
                            self.display_rects.append(
                                Rect(*[int(item) for item in match[0][1:]])
                            )
                    elif arg == "-dcc[:n]":
                        # Chromecast
                        if value:
                            # Note the Chromecast name may be mangled due
                            # to being UTF-8 encoded, but commandline output
                            # will always be decoded to Unicode using the
                            # stdout encoding, which may not be UTF-8
                            # (e.g. under Windows). We can recover characters
                            # valid in both UTF-8 and stdout encoding
                            # by a re-encode/decode step
                            displays.append(
                                f"Chromecast {line[0]}: {safe_str(value, ENC)}"
                            )
                    elif arg == "-dprisma[:host]":
                        # Prisma (via Argyll CMS)
                        # <serial no>: <name> @ <ip>
                        # 141550000000: prisma-0000 @ 172.31.31.162
                        match = re.findall(r".+?: (.+) @ (.+)", value)
                        if len(match):
                            displays.append(
                                f"Prisma {line[0]}: {safe_str(match[0][0], ENC)} "
                                f"@ {match[0][1]}"
                            )
                    elif arg == "-c" and enumerate_ports:
                        if (
                            re.match(r"/dev(?:/[\w.\-]+)*$", value)
                            or re.match(r"COM\d+$", value)
                        ) and getcfg("skip_legacy_serial_ports"):
                            # Skip all legacy serial ports (this means we
                            # deliberately don't support DTP92 and
                            # Spectrolino, although they may work when
                            # used with a serial to USB adaptor)
                            continue
                        value = value.split(None, 1)
                        if len(value) > 1:
                            value = value[1].split("'", 1)[0].strip("()")
                        else:
                            value = value[0]
                        value = get_canonical_instrument_name(value)
                        instruments.append(value)
            if TEST:
                inames = list(all_instruments.keys())
                inames.sort()
                for iname in inames:
                    iname = get_canonical_instrument_name(iname)
                    if iname not in instruments:
                        instruments.append(iname)
            if VERBOSE >= 1:
                print(lang.getstr("success"))
            if instruments != self.instruments:
                self.instruments = instruments
                setcfg("instruments", instruments)
                if (
                    current_instrument != self.get_instrument_name()
                    and current_instrument in instruments
                ):
                    setcfg("comport.number", instruments.index(current_instrument) + 1)
            if displays != self._displays:
                self._displays = list(displays)
                setcfg("displays", displays)
                if real_display_size_mm:
                    # Sync with Argyll - needed under Linux to map EDID
                    real_display_size_mm.enumerate_displays()
                displays = [
                    display
                    for display in displays
                    if display not in non_standard_display_args
                ]
                self.display_edid = []
                self.display_manufacturers = []
                self.display_names = []
                self.display_generic_names = []
                if sys.platform == "win32":
                    # The ordering will work as long
                    # as Argyll continues using
                    # EnumDisplayMonitors
                    try:
                        monitors = util_win.get_real_display_devices_info()
                    except Exception as exception:
                        if not isinstance(exception, pywintypes.error):
                            print(traceback.format_exc())
                        monitors = []
                for i, display in enumerate(displays):
                    if display.startswith(("Chromecast ", "Prisma ")):
                        self.display_edid.append({})
                        if display.startswith("Prisma "):
                            display_manufacturer = "Q, Inc"
                        else:
                            display_manufacturer = "Google"
                        self.display_manufacturers.append(display_manufacturer)
                        self.display_names.append(display.split(":", 1)[1].strip())
                        self.display_generic_names.append(
                            display.split(":", 1)[1].strip()
                        )
                        continue
                    display_name = split_display_name(display)
                    # Make sure we have nice descriptions
                    desc = []
                    # Generic (non-model-id-overridden) description, e.g. for
                    # matching against the online colorimeter correction
                    # database, which is keyed by generic monitor names
                    # ("Color LCD") rather than the machine model id
                    # ("MacBookPro18,1").
                    generic_desc = []
                    if sys.platform == "win32" and i < len(monitors):
                        # Get monitor description using win32api
                        device = util_win.get_active_display_device(
                            monitors[i]["Device"]
                        )
                        if device:
                            desc.append(device.DeviceString)
                        # Deal with HiDPI - update monitor rect
                        m_left, m_top, m_right, m_bottom = monitors[i]["Monitor"]
                        m_width = m_right - m_left
                        m_height = m_bottom - m_top
                        self.display_rects[i] = Rect(m_left, m_top, m_width, m_height)
                        is_primary = " [PRIMARY]" in display
                        display = " @ ".join(
                            [
                                display_name,
                                f"{m_left:d}, {m_top:d}, {m_width:d}x{m_height:d}",
                            ]
                        )
                        if is_primary:
                            display += " [PRIMARY]"
                    original_display = display
                    # Get monitor descriptions from EDID
                    identity = ()
                    if sys.platform == "darwin":
                        # The CoreGraphics id and EDID vendor/product/serial
                        # of the display, to match it to its EDID and its
                        # system_profiler entry (issues #991, #1151)
                        identity = get_macos_display_identity(i) or ()
                    try:
                        # Important: display_name must be given for get_edid
                        # under Mac OS X, but it doesn't hurt to always
                        # include it
                        edid = get_edid(i, display_name, identity=identity[1:])
                    except Exception as exception:
                        suppress_errors = (SystemError, TypeError, ValueError, WMIError)
                        if sys.platform == "win32":
                            suppress_errors += (pywintypes.error,)
                        if isinstance(exception, EnvironmentError):
                            print(exception)
                        elif not isinstance(exception, suppress_errors):
                            print(traceback.format_exc())
                        edid = {}
                    self.display_edid.append(edid)
                    if edid:
                        manufacturer = edid.get("manufacturer", "").split()
                        monitor = edid.get(
                            "monitor_name",
                            edid.get("ascii", str(edid["product_id"] or "")),
                        )
                        generic_monitor = monitor
                        if (
                            monitor in ("Color LCD", "iMac")
                            and edid["manufacturer_id"] == "APP"
                            and sys.platform == "darwin"
                        ):
                            # Get mac model if internal display
                            model_id = get_model_id()
                            if model_id:
                                # Override monitor name
                                monitor = model_id
                                # Override EDID
                                edid["monitor_name"] = monitor
                        if monitor and monitor not in "".join(desc):
                            desc = [monitor]
                        if generic_monitor and generic_monitor not in "".join(
                            generic_desc
                        ):
                            generic_desc = [generic_monitor]
                    else:
                        manufacturer = []
                        if sys.platform == "darwin" and i < len(self.display_rects):
                            rect = self.display_rects[i]
                            # Identify the display by CoreGraphics id and
                            # vendor/product so that two displays with the
                            # same resolution aren't both given the first
                            # one's name (issue #991)
                            sp_name = get_display_name_from_system_profiler(
                                rect.width, rect.height, *identity[:3]
                            )
                            if sp_name:
                                generic_desc = [sp_name]
                                if sp_name in ("Color LCD", "iMac"):
                                    model_id = get_model_id()
                                    if model_id:
                                        sp_name = model_id
                                desc = [sp_name]
                    if desc and desc[-1] not in display:
                        # Only replace the description if it not already
                        # contains the monitor model
                        display = " @".join([" ".join(desc), display.split("@")[-1]])
                    if generic_desc and generic_desc[-1] not in original_display:
                        generic_display = " @".join(
                            [" ".join(generic_desc), original_display.split("@")[-1]]
                        )
                    else:
                        generic_display = original_display
                    displays[i] = display
                    self.display_manufacturers.append(" ".join(manufacturer))
                    self.display_names.append(split_display_name(display))
                    self.display_generic_names.append(
                        split_display_name(generic_display)
                    )
                displays.append("Web @ localhost")
                self.display_edid.append({})
                self.display_manufacturers.append("")
                self.display_names.append("Web")
                self.display_generic_names.append("Web")
                displays.append("madVR")
                self.display_edid.append({})
                self.display_manufacturers.append("")
                self.display_names.append("madVR")
                self.display_generic_names.append("madVR")
                # Prisma (via DisplayCAL)
                displays.append("Prisma")
                self.display_edid.append({})
                self.display_manufacturers.append("Q, Inc")
                self.display_names.append("Prisma")
                self.display_generic_names.append("Prisma")
                # Resolve
                displays.append("Resolve")
                self.display_edid.append({})
                self.display_manufacturers.append("DaVinci")
                self.display_names.append("Resolve")
                self.display_generic_names.append("Resolve")
                # Untethered
                displays.append("Untethered")
                self.display_edid.append({})
                self.display_manufacturers.append("")
                self.display_names.append("Untethered")
                self.display_generic_names.append("Untethered")
                # -
                self.displays = displays
                setcfg("displays", displays)
                if (
                    current_display_name != config.get_display_name()
                    and current_display_name in self.display_names
                ):
                    setcfg(
                        "display.number",
                        self.display_names.index(current_display_name) + 1,
                    )
                # Filter out Prisma (via DisplayCAL), Resolve and Untethered
                # IMPORTANT: Also make changes to display filtering in
                # worker.Worker.has_separate_lut_access
                displays = displays[:-3]
                # Filter out madVR
                displays = displays[:-1]
                # Filter out Web @ localhost
                displays = displays[:-1]
                if check_lut_access:
                    dispwin = get_argyll_util("dispwin")
                    test_cal = get_data_path("test.cal")
                    if not test_cal:
                        print(lang.getstr("file.missing", "test.cal"))
                    tmp = self.create_tempdir()
                    if isinstance(tmp, Exception):
                        print(tmp)
                        tmp = None
                    for i, disp in enumerate(displays):
                        if disp.startswith(("Chromecast ", "Prisma ")) or not test_cal:
                            lut_access.append(None)
                            continue
                        if sys.platform == "darwin":
                            # There's no easy way to check LUT access under
                            # Mac OS X because loading a LUT isn't persistent
                            # unless you run as root. Just assume we have
                            # access to all displays.
                            lut_access.append(True)
                            continue
                        if VERBOSE >= 1:
                            print(lang.getstr("checking_lut_access", (i + 1)))
                        # Save current calibration?
                        if tmp:
                            current_cal = os.path.join(tmp, "current.cal")
                            tmp_cal = current_cal
                            result = self.save_current_video_lut(
                                i + 1, current_cal, silent=True
                            )
                        # Load test.cal
                        result = self.exec_cmd(
                            dispwin,
                            [f"-d{i + 1}", "-c", test_cal],
                            capture_output=True,
                            skip_scripts=True,
                            silent=True,
                        )
                        if isinstance(result, Exception):
                            print(result)
                        elif result is None:
                            lut_access.append(None)
                            continue
                        # Check if LUT == test.cal
                        result = self.exec_cmd(
                            dispwin,
                            [f"-d{(i + 1)}", "-V", test_cal],
                            capture_output=True,
                            skip_scripts=True,
                            silent=True,
                        )
                        if isinstance(result, Exception):
                            print(result)
                        elif result is None:
                            lut_access.append(None)
                            continue
                        retcode = -1
                        for line in self.output:
                            if line.find("IS loaded") >= 0:
                                retcode = 0
                                break
                        # Reset LUT & (re-)load previous cal (if any)
                        if not tmp or not os.path.isfile(current_cal):
                            current_cal = self.get_dispwin_display_profile_argument(i)
                        result = self.exec_cmd(
                            dispwin,
                            [f"-d{i + 1}", "-c", current_cal],
                            capture_output=True,
                            skip_scripts=True,
                            silent=True,
                        )
                        if isinstance(result, Exception):
                            print(result)
                        if tmp and os.path.isfile(tmp_cal):
                            try:
                                os.remove(tmp_cal)
                            except OSError as exception:
                                print(exception)
                        lut_access.append(retcode == 0)
                        if VERBOSE >= 1:
                            if retcode == 0:
                                print(lang.getstr("success"))
                            else:
                                print(lang.getstr("failure"))
                else:
                    lut_access.extend([None] * len(displays))
                # Web @ localhost
                lut_access.append(False)
                # madVR
                lut_access.append(True)
                # Prisma (via DisplayCAL)
                lut_access.append(False)
                # Resolve
                lut_access.append(False)
                # Untethered
                lut_access.append(False)
                self.lut_access = lut_access
        elif silent or not check_argyll_bin():
            self.clear_argyll_info()

    def get_device_id(
        self,
        quirk=False,
        use_serial_32=True,
        truncate_edid_strings=False,
        omit_manufacturer=False,
        query=False,
    ):
        """Get org.freedesktop.ColorManager device key.

        Args:
            quirk (bool): If True, use quirked EDID.
            use_serial_32 (bool): If True, use 32-bit serial number.
            truncate_edid_strings (bool): If True, truncate EDID strings.
            omit_manufacturer (bool): If True, omit manufacturer from EDID.
            query (bool): If True, query the device ID instead of returning
                the EDID.

        Returns:
            str or None: The device ID for the display, or None if no
                display is configured or the EDID is not available.
        """
        if not self.display_edid or config.is_virtual_display():
            return None
        display_no = max(0, min(len(self.displays) - 1, getcfg("display.number") - 1))
        edid = self.display_edid[display_no]
        if not edid:
            # Fall back to XrandR name
            if not (
                not quirk
                and use_serial_32
                and not truncate_edid_strings
                and not omit_manufacturer
            ):
                return None
            if real_display_size_mm:
                display = real_display_size_mm.get_display(display_no)
                if display:
                    if xrandr_name := display.get("xrandr_name"):
                        if isinstance(xrandr_name, bytes):
                            xrandr_name = xrandr_name.decode("utf-8", "replace")
                        edid = {"monitor_name": xrandr_name}
                    elif os.getenv("XDG_SESSION_TYPE") == "wayland":
                        # Preliminary Wayland support under non-GNOME desktops.
                        # This still needs a lot of work.
                        device_ids = colord.get_display_device_ids()
                        if device_ids and display_no < len(device_ids):
                            return device_ids[display_no]
        return colord.device_id_from_edid(
            edid,
            quirk=quirk,
            use_serial_32=use_serial_32,
            truncate_edid_strings=truncate_edid_strings,
            omit_manufacturer=omit_manufacturer,
            query=query,
        )

    def get_display(self):
        """Get the currently configured display.

        Returned is the Argyll CMS dispcal/dispread -d argument.

        Returns:
            str: The display identifier for Argyll CMS.
        """
        display_name = config.get_display_name(None, True)
        if display_name == "Web @ localhost":
            return "web:{:d}".format(getcfg("webserver.portnumber"))
        if display_name == "madVR":
            return "madvr"
        if display_name == "Untethered":
            return "0"
        if display_name == "Resolve":
            if (
                self.argyll_virtual_display
                # and os.getenv("XDG_SESSION_TYPE") == "wayland"
            ):
                return self.argyll_virtual_display
            return "1"
        if display_name == "Prisma" and not DEFAULTS["patterngenerator.prisma.argyll"]:
            if self.argyll_virtual_display:
                return self.argyll_virtual_display
            return "1"
        if display_name == "Prisma":
            host = getcfg("patterngenerator.prisma.host")
            with contextlib.suppress(OSError):
                host = socket.gethostbyname(host)
            return f"prisma:{host}"
        if display_name.startswith("Chromecast "):
            return "cc:{}".format(display_name.split(":")[0].split(None, 1)[1].strip())
        if display_name.startswith("Prisma "):
            return "prisma:{}".format(display_name.split("@")[-1].strip())
        if self._use_patternwindow:
            # Preliminary Wayland support. This still needs a lot
            # of work as Argyll doesn't support Wayland natively,
            # so we use virtual display to drive our own patch window.
            return self.argyll_virtual_display
        display_no = min(len(self.displays), getcfg("display.number")) - 1
        display = str(display_no + 1)
        if (
            (sys.platform not in ("darwin", "win32") or TEST)
            and (self.has_separate_lut_access() or getcfg("use_separate_lut_access"))
            and (
                not getcfg("display_lut.link")
                or (display_no > -1 and not self.lut_access[display_no])
            )
        ):
            display_lut_no = min(len(self.displays), getcfg("display_lut.number")) - 1
            if display_lut_no > -1 and not self.lut_access[display_lut_no]:
                for i, disp in enumerate(self.lut_access):
                    if disp:
                        display_lut_no = i
                        break
            display = f"{display},{display_lut_no + 1}"
        return display

    def get_display_edid(self):
        """Return EDID of currently configured display.

        Returns:
            dict: The EDID of the display, or an empty dict if no EDID is
                available.
        """
        n = getcfg("display.number") - 1
        if 0 <= n < len(self.display_edid):
            return self.display_edid[n]
        return {}

    def get_display_name(
        self, prepend_manufacturer=False, prefer_edid=False, remove_manufacturer=True
    ):
        """Return name of currently configured display.

        Args:
            prepend_manufacturer (bool): If True, prepend the manufacturer
                to the display name.
            prefer_edid (bool): If True, prefer the EDID name over the
                configured display name.
            remove_manufacturer (bool): If True, remove the manufacturer
                from the display name if it is already present.

        Returns:
            str: The display name.
        """
        n = getcfg("display.number") - 1
        if 0 <= n < len(self.display_names):
            display = []
            manufacturer = None
            display_name = None
            if prefer_edid:
                edid = self.get_display_edid()
                manufacturer = edid.get("manufacturer")
                display_name = edid.get(
                    "monitor_name", edid.get("ascii", str(edid.get("product_id") or ""))
                )
            if not manufacturer:
                manufacturer = self.display_manufacturers[n]
            if not display_name:
                display_name = self.display_names[n]
            if manufacturer:
                manufacturer = colord.quirk_manufacturer(manufacturer)
                if prepend_manufacturer:
                    if manufacturer.lower() not in display_name.lower():
                        display.append(manufacturer)
                elif remove_manufacturer:
                    start = display_name.lower().find(manufacturer.lower())
                    if start > -1:
                        display_name = (
                            display_name[:start]
                            + display_name[start + len(manufacturer) :]
                        ).lstrip()
                        display_name = re.sub(r"^[^([{\w]+", "", display_name)
            display.append(display_name)
            return " ".join(display)
        return ""

    def get_display_generic_name(self):
        """Return the generic (non-model-id-overridden) name of the current display.

        Unlike :meth:`get_display_name`, this never substitutes an Apple
        machine model id (e.g. "MacBookPro18,1") for a built-in display's
        generic monitor name (e.g. "Color LCD"), which makes it suitable for
        matching against the online colorimeter correction database (see
        :func:`displaycal.color.colorimeter_correction.build_web_check_params`) -
        that database is keyed by generic monitor/model names, not by the
        machine-specific model id.

        Returns:
            str: The display's generic name, or "" if unavailable.
        """
        n = getcfg("display.number") - 1
        if 0 <= n < len(self.display_generic_names):
            return self.display_generic_names[n]
        return ""

    def get_display_name_short(self, prepend_manufacturer=False, prefer_edid=False):
        """Return shortened name of configured display (if possible).

        If name can't be shortened (e.g. because it's already 10 characters
        or less), return full string.

        Args:
            prepend_manufacturer (bool): If True, prepend the manufacturer
                to the display name.
            prefer_edid (bool): If True, prefer the EDID name over the
                configured display name.

        Returns:
            str: The shortened display name.
        """
        display_name = self.get_display_name(prepend_manufacturer, prefer_edid)
        if len(display_name) > 10:
            maxweight = 0
            for part in re.findall(
                r"[^\s_]+(?:\s*\d+)?", re.sub(r"\([^)]+\)", "", display_name)
            ):
                digits = re.search(r"\d+", part)
                if digits:
                    # Weigh parts with digits higher than those without
                    chars = re.sub(r"\d+", "", part)
                    weight = len(chars) + len(digits.group()) * 5
                else:
                    # Weigh parts with uppercase letters higher than those without
                    chars = ""
                    for char in part:
                        if char.lower() != char:
                            chars += char
                    weight = len(chars)
                if chars and weight >= maxweight:
                    # Weigh parts further to the right higher
                    display_name = re.sub(r"^[^([{\w]+", "", part)
                    maxweight = weight

        # Shortname should not contain any spaces.
        return re.sub(r"[\s]+", "_", display_name)

    def get_dispwin_display_profile_argument(self, display_no=0):
        """Return argument corresponding to the display profile for use with dispwin.

        Will either return '-L' (use current profile) or a filename.

        Args:
            display_no (int): The display number to get the profile for.

        Returns:
            str: The argument for dispwin, either '-L' or a profile filename.
        """
        arg = "-L"
        try:
            profile = get_display_profile(display_no)
        except Exception as exception:
            print(exception)
            return arg
        else:
            if not profile:
                return arg
            if profile.filename:
                prefix = os.path.basename(profile.filename)
            else:
                prefix = (
                    make_filename_safe(profile.getDescription(), concat=False)
                    + PROFILE_EXT
                )
            prefix += "-"
        if profile.version >= 4 and not profile.convert_iccv4_tags_to_iccv2():
            print(
                "\n".join(
                    [lang.getstr("profile.iccv4.unsupported"), profile.getDescription()]
                )
            )
        elif not profile.filename:
            fd, profile.filename = tempfile.mkstemp("", prefix)
            stream = os.fdopen(fd, "wb")
            profile.write(stream)
            stream.close()
            atexit.register(os.remove, profile.filename)
        return profile.filename or arg

    def get_calibration_load_discrepancy(self, dispwin, display_no, profile_arg):
        """Return how much a display's loaded calibration differs from a profile.

        Runs ``dispwin -d{N} -V <profile>`` which compares the VideoLUT contents
        currently loaded in the hardware against the given profile's calibration
        and reports the discrepancy as a percentage. A verify-only run does not
        open a window nor alter the VideoLUT, so this is safe to call freely.
        Used to detect the macOS "black screen" condition where the OS clobbers
        the VideoLUT after it was loaded (issue #694): a clobbered/black VideoLUT
        yields a very large discrepancy (close to 100%), whereas a correctly
        loaded calibration is at most a few percent off due to quantization.

        Args:
            dispwin (str): Path to the dispwin executable.
            display_no (int): Zero-based display index.
            profile_arg (str): Profile path to verify against. ``-L`` is not a
                valid argument here (pass a real profile path).

        Returns:
            None | float: The discrepancy in percent (0.0 - 100.0), or None if
                it could not be determined (e.g. no VideoLUT access).
        """
        self.exec_cmd(
            dispwin,
            ["-v", f"-d{display_no + 1:d}", "-V", profile_arg],
            capture_output=True,
            skip_scripts=True,
            silent=True,
        )
        # The 'Verify: ... (discrepancy X%)' message goes to stdout,
        # other errors go to stderr.
        output = "\n".join(self.errors + self.output)
        if "We don't have access to the VideoLUT" in output:
            return None
        match = re.search(r"discrepancy\s+([0-9]+(?:\.[0-9]+)?)%", output)
        if match:
            return float(match.group(1))
        return None

    def calibration_is_clobbered(self, dispwin, display_no, profile_arg):
        """Return True if a display's loaded calibration looks clobbered/black.

        See :meth:`get_calibration_load_discrepancy`. Only a discrepancy above
        ``profile_loader.clobbered_discrepancy_threshold`` is treated as
        clobbered, so benign quantization differences don't trigger needless
        re-loads (which could themselves re-trigger the macOS bug).

        Args:
            dispwin (str): Path to the dispwin executable.
            display_no (int): Zero-based display index.
            profile_arg (str): Profile path to verify against.

        Returns:
            bool: True if the loaded calibration is considered clobbered.
        """
        discrepancy = self.get_calibration_load_discrepancy(
            dispwin, display_no, profile_arg
        )
        if discrepancy is None:
            return False
        threshold = float(getcfg("profile_loader.clobbered_discrepancy_threshold"))
        return discrepancy > threshold

    def update_display_name_manufacturer(
        self, ti3, display_name=None, display_manufacturer=None, write=True
    ):
        """Update display name and manufacturer in 'ARGYLL_COLPROF_ARGS' section of a TI3 file.

        Args:
            ti3 (CGATS): The CGATS object representing the TI3 file.
            display_name (str): The display name to set.
            display_manufacturer (str): The display manufacturer to set.
            write (bool): If True, write the updated TI3 file back to disk.

        Returns:
            list: List of options for colprof command.
        """  # noqa: E501
        options_colprof = []
        if not display_name and not display_manufacturer:
            # Note: Do not mix'n'match display name and manufacturer from
            # different sources
            try:
                ti3_options_colprof = get_options_from_ti3(ti3)[1]
            except (
                OSError,
                CGATSInvalidError,
                CGATSInvalidOperationError,
                CGATSKeyError,
                CGATSTypeError,
                CGATSValueError,
            ) as exception:
                print(exception)
                ti3_options_colprof = []
            for option in ti3_options_colprof:
                if option[0] == "M":
                    display_name = option.split(None, 1)[-1][1:-1]
                elif option[0] == "A":
                    display_manufacturer = option.split(None, 1)[-1][1:-1]
        if not display_name and not display_manufacturer:
            # Note: Do not mix'n'match display name and manufacturer from
            # different sources
            edid = self.display_edid[
                max(0, min(len(self.displays), getcfg("display.number")) - 1)
            ]
            display_name = edid.get(
                "monitor_name", edid.get("ascii", str(edid.get("product_id") or ""))
            )
            display_manufacturer = edid.get("manufacturer")
        if not display_name and not display_manufacturer:
            # Note: Do not mix'n'match display name and manufacturer from
            # different sources
            display_name = self.get_display_name()
        if display_name:
            options_colprof.append("-M")
            options_colprof.append(display_name)
        if display_manufacturer:
            options_colprof.append("-A")
            options_colprof.append(display_manufacturer)
        if write:
            # Add dispcal and colprof arguments to ti3
            options_dispcal = [] if is_ccxx_testchart() else self.options_dispcal
            ti3 = add_options_to_ti3(ti3, options_dispcal, options_colprof)
            if ti3:
                ti3.write()
        return options_colprof

    def get_real_displays(self) -> list[int]:
        """Return real (nonvirtual) displays.

        Return:
            list[int]: List of display numbers (0-indexed) of real displays.
        """
        return [
            display_no
            for display_no in range(len(self.displays))
            if not config.is_virtual_display(display_no)
        ]

    def has_lut_access(self):
        """Return True if the current display has LUT access.

        Returns:
            bool: True if the current display has LUT access, False otherwise.
        """
        display_no = min(len(self.lut_access), getcfg("display.number")) - 1
        return display_no > -1 and bool(self.lut_access[display_no])

    def has_separate_lut_access(self):
        """Return True if separate LUT access is possible and needed.

        Returns:
            bool: True if separate LUT access is available and needed,
                False otherwise.
        """
        # Filter out Prisma, Resolve and Untethered
        # IMPORTANT: Also make changes to display filtering in
        # worker.Worker.enumerate_displays_and_ports
        lut_access = self.lut_access[:-3]
        # Filter out madVR
        lut_access = lut_access[:-1]
        # Filter out Web @ localhost
        lut_access = lut_access[:-1]
        return len(self.displays) > 1 and False in lut_access and True in lut_access

    def prepare_dispwin(self, cal=None, profile_path=None, install=True):
        """Prepare a dispwin commandline.

        All options are read from the user configuration.
        If you pass in cal as True, it will try to load the current
        display profile's calibration. If cal is a path, it'll use
        that instead. If cal is False, it'll clear the current calibration.
        If cal is None, it'll try to load the calibration from a profile
        specified by profile_path.

        """
        cmd = get_argyll_util("dispwin")
        args = []
        args.append("-v")
        if getcfg("argyll.debug"):
            args.append("-D8")
        args.append("-d" + self.get_display())
        if sys.platform != "darwin" or cal is False:
            # Mac OS X 10.7 Lion needs root privileges when clearing
            # calibration
            args.append("-c")
        if cal is True:
            args.append(
                self.get_dispwin_display_profile_argument(
                    max(0, min(len(self.displays), getcfg("display.number")) - 1)
                )
            )
        elif cal:
            result = check_cal_isfile(cal)
            if isinstance(result, Exception):
                return result, None
            if not result:
                return None, None
            args.append(cal)
        elif cal is None:
            if not profile_path:
                profile_save_path = os.path.join(
                    getcfg("profile.save_path"), getcfg("profile.name.expanded")
                )
                profile_path = os.path.join(
                    profile_save_path, getcfg("profile.name.expanded") + PROFILE_EXT
                )
            result = check_profile_isfile(profile_path)
            if isinstance(result, Exception):
                return result, None
            if not result:
                return None, None
            try:
                profile = ICCProfile(profile_path)
            except (OSError, ICCProfileInvalidError):
                return (
                    Error(lang.getstr("profile.invalid") + "\n" + profile_path),
                    None,
                )
            if profile.profileClass != b"mntr" or profile.colorSpace != b"RGB":
                return (
                    Error(
                        lang.getstr(
                            "profile.unsupported",
                            (
                                profile.profileClass.decode("utf-8"),
                                profile.colorSpace.decode("utf-8"),
                            ),
                        )
                        + "\n"
                        + profile_path
                    ),
                    None,
                )
            if install:
                if getcfg("profile.install_scope") != "u" and (
                    (sys.platform != "win32" and (os.geteuid() == 0 or which("sudo")))
                    or (sys.platform == "win32" and sys.getwindowsversion() >= (6,))
                ):
                    # -S option is broken on Linux with current Argyll
                    # releases
                    args.append("-S" + getcfg("profile.install_scope"))
                else:
                    # Make sure user profile dir exists
                    # (e.g. on Mac OS X 10.9 Mavericks, it does not by
                    # default)
                    for profile_dir in reversed(defaultpaths.ICCPROFILES_HOME):
                        if os.path.isdir(profile_dir):
                            break
                    if not os.path.isdir(profile_dir):
                        try:
                            os.makedirs(profile_dir)
                        except OSError as exception:
                            return exception, None
                args.append("-I")
                # Always copy to temp dir so if a user accidentally tries
                # to install a profile from the location where it's already
                # installed (e.g. system32/spool/drivers/color) it doesn't
                # get nuked by dispwin
                tmp_dir = self.create_tempdir()
                if not tmp_dir or isinstance(tmp_dir, Exception):
                    return tmp_dir, None
                # Check directory and in/output file(s)
                result = check_create_dir(tmp_dir)
                if isinstance(result, Exception):
                    return result, None
                profile_name = os.path.basename(profile_path)
                if (
                    sys.platform in ("win32", "darwin")
                    or FS_ENC.upper() not in ("UTF8", "UTF-8")
                ) and re.search(r"[^\x20-\x7e]", profile_name):
                    # Copy to temp dir and give ASCII-only name to
                    # avoid profile install issues
                    profile_tmp_path = os.path.join(
                        tmp_dir,
                        safe_asciize(profile_name).decode("utf-8", "ignore"),
                    )
                else:
                    profile_tmp_path = os.path.join(tmp_dir, profile_name)
                shutil.copyfile(profile_path, profile_tmp_path)
                profile_path = profile_tmp_path
            args.append(profile_path)
        return cmd, args

    def reset_cal(self):
        """Reset the current display calibration.

        Returns:
            None | Exception: None if successful, or an Exception if an error
                occurs.
        """
        cmd, args = self.prepare_dispwin(False)
        return self.exec_cmd(
            cmd, args, capture_output=True, skip_scripts=True, silent=False
        )

    def save_current_video_lut(
        self, display_no, outfilename, interpolate_to_256=True, silent=False
    ):
        """Save current videoLUT, optionally interpolating to n entries.

        Args:
            display_no (int): Display number to save the videoLUT for.
            outfilename (str): Output filename to save the videoLUT to.
            interpolate_to_256 (bool): If True, interpolate the videoLUT to 256
                entries.
            silent (bool): If True, do not print any messages.

        Returns:
            None | Exception: None if successful, or an Exception if an error
                occurs.
        """
        cmd, args = (
            get_argyll_util("dispwin"),
            [f"-d{display_no}", "-s", outfilename],
        )
        result = self.exec_cmd(
            cmd, args, capture_output=True, skip_scripts=True, silent=silent
        )
        if isinstance(result, Exception) and not isinstance(result, UnloggedInfo):
            return result
        if not result:
            return Error(lang.getstr("calibration.load_error"))
        # Make sure there are 256 entries in the .cal file, otherwise dispwin
        # will complain and not be able to load it back in.
        # Under Windows, the GetDeviceGammaRamp API seems to enforce 256 entries
        # regardless of graphics card, but under Linux and Mac OS X there may be
        # more than 256 entries if the graphics card has greater than 8 bit
        # videoLUTs (e.g. Quadro and newer consumer cards)
        cgats = CGATS(outfilename)
        data = cgats.queryv1("DATA")
        if data and len(data) != 256:
            print(f"VideoLUT has {len(data):d} entries, interpolating to 256")
            rgb = {"I": [], "R": [], "G": [], "B": []}
            for entry in data.values():
                for column in ("I", "R", "G", "B"):
                    rgb[column].append(entry["RGB_" + column])
            interp = {}
            for column in ("R", "G", "B"):
                interp[column] = colormath.Interp(rgb["I"], rgb[column])
            resized = CGATS()
            data.parent.DATA = resized
            resized.key = "DATA"
            resized.parent = data.parent
            resized.root = cgats
            resized.type = b"DATA"
            for i in range(256):
                entry = {"RGB_I": i / 255.0}
                for column in ("R", "G", "B"):
                    entry["RGB_" + column] = interp[column](entry["RGB_I"])
                resized.add_data(entry)
            cgats.write()
        return result

    def set_argyll_version(self, name, silent=False, cfg=False):
        """Set the Argyll CMS version from a name.

        Args:
            name (str): Name of the Argyll CMS version to set.
            silent (bool): If True, do not print the version string.
            cfg (bool): If True, write the version to the configuration.
        """
        self.set_argyll_version_from_string(
            get_argyll_version_string(name, silent), cfg
        )

    def set_argyll_version_from_string(self, argyll_version_string, cfg=True):
        """Set the Argyll CMS version from a version string.

        Args:
            argyll_version_string (str): The version string to set.
            cfg (bool): If True, write the version to the configuration.
        """
        self.argyll_version_string = argyll_version_string
        if cfg:
            setcfg("argyll.version", argyll_version_string)
            # Always write cfg directly after setting Argyll version so
            # subprocesses that read the configuration will use the right
            # version
            writecfg()
        self.argyll_version = parse_argyll_version_string(argyll_version_string)

    def single_real_display(self):
        """Check if there is only one real display connected.

        Returns:
            bool: True if there is only one real display, False otherwise.
        """
        return len(self.get_real_displays()) == 1

    @property
    def calibration_loading_generally_supported(self):
        """Check if loading/clearing calibration is generally supported.

        Returns:
            bool: True if loading/clearing calibration is generally supported,
                False otherwise.
        """
        # Loading/clearing calibration seems to have undesirable side-effects
        # on Mac OS X 10.6 and newer
        # Wayland does not support videoLUT access (only by installing a
        # profile via colord)
        return (
            sys.platform != "darwin"
            or intlist(platform.mac_ver()[0].split(".")) < [10, 6]
        ) and os.getenv("XDG_SESSION_TYPE") != "wayland"

    @property
    def calibration_loading_supported(self):
        """Check if loading/clearing calibration is supported.

        Returns:
            bool: True if loading/clearing calibration is supported, False
                otherwise.
        """
        # Loading/clearing calibration seems to have undesirable side-effects
        # on Mac OS X 10.6 and newer
        return (
            self.calibration_loading_generally_supported
            and not config.is_virtual_display()
        )
