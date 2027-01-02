"""Measurement instruments and their corrections."""

from __future__ import annotations

import getpass
import os
import re
import shutil
import string
import sys
import traceback
import zipfile
import zlib
from threading import current_thread, main_thread
from time import strftime

from displaycal import config, defaultpaths
from displaycal import localization as lang
from displaycal.argyll.instruments import get_canonical_instrument_name
from displaycal.argyll.instruments import instruments as all_instruments
from displaycal.argyll.options import get_arg
from displaycal.argyll.tools import get_argyll_instrument_config, get_argyll_util
from displaycal.color.cgats import CGATS, CGATSError
from displaycal.config import DEFAULTS, getcfg, is_ccxx_testchart
from displaycal.meta import DOMAIN
from displaycal.options import TEST, TEST_REQUIRE_SENSOR_CAL
from displaycal.utils.debughelpers import Error
from displaycal.utils.file_checks import check_file_isfile
from displaycal.utils.http_util import http_request
from displaycal.utils.os_util import getenvu, is_superuser, which
from displaycal.utils.strings import universal_newlines
from displaycal.workflow.measure_frame_dimensions import (
    get_argyll_measureframe_dimensions,
)

if sys.platform == "win32":
    import pythoncom

    from displaycal.utils.os_util import win64_disable_file_system_redirection

    try:
        import wmi
    except Exception as exception:
        print("Error - could not import WMI:", exception)
        wmi = None

if sys.platform not in ("darwin", "win32"):
    import grp

    from displaycal.utils.os_util import getgroups

INSTRUMENT_MEASUREMENT_MODES_TEST_OUTPUT = """Measure spot values, Version 1.7.0_beta
Author: Graeme W. Gill, licensed under the GPL Version 2 or later
Diagnostic: Usage requested
usage: spotread [-options] [logfile]
 -v                   Verbose mode
 -s                   Print spectrum for each reading
 -S                   Plot spectrum for each reading
 -c listno            Set communication port from the following list (default 1)
    1 = 'COM13 (Klein K-10)'
    2 = 'COM1'
    3 = 'COM3'
    4 = 'COM4'
 -t                   Use transmission measurement mode
 -e                   Use emissive measurement mode (absolute results)
 -eb                  Use display white brightness relative measurement mode
 -ew                  Use display white point relative chromatically adjusted mode
 -p                   Use telephoto measurement mode (absolute results)
 -pb                  Use projector white brightness relative measurement mode
 -pw                  Use projector white point relative chromatically adjusted mode
 -a                   Use ambient measurement mode (absolute results)
 -f                   Use ambient flash measurement mode (absolute results)
 -y F                  K-10: Factory Default [Default,CB1]
    c                  K-10: Default CRT File
    P                  K-10: Klein DLP Lux
    E                  K-10: Klein SMPTE C
    b                  K-10: TVL XVM245
    d                  K-10: Klein LED Bk LCD
    m                  K-10: Klein Plasma
    p                  K-10: DLP Screen
    o                  K-10: TVL LEM150
    O                  K-10: Sony EL OLED
    z                  K-10: Eizo CG LCD
    L                  K-10: FSI 2461W
    h                  K-10: HP DreamColor 2
    1                  K-10: LCD CCFL Wide Gamut IPS (LCD2690WUXi)
    l|c                Other: l = LCD, c = CRT
 -I illum             Set simulated instrument illumination using FWA (def -i illum):
                       M0, M1, M2, A, C, D50, D50M2, D65, F5, F8, F10 or file.sp]
 -i illum             Choose illuminant for computation of CIE XYZ from spectral data & FWA:
                       A, C, D50 (def.), D50M2, D65, F5, F8, F10 or file.sp
 -Q observ            Choose CIE Observer for spectral data or CCSS instrument:
                      1931_2 (def), 1964_10, S&B 1955_2, shaw, J&V 1978_2
                      (Choose FWA during operation)
 -F filter            Set filter configuration (if aplicable):
    n                  None
    p                  Polarising filter
    6                  D65
    u                  U.V. Cut
 -E extrafilterfile   Apply extra filter compensation file
 -x                   Display Yxy instead of Lab
 -h                   Display LCh instead of Lab
 -V                   Show running average and std. devation from ref.
 -T                   Display correlated color temperatures and CRI
 -N                   Disable auto calibration of instrument
 -O                   Do one cal. or measure and exit
 -H                   Start in high resolution spectrum mode (if available)
 -X file.ccmx         Apply Colorimeter Correction Matrix
 -Y r|n               Override refresh, non-refresh display mode
 -Y R:rate            Override measured refresh rate with rate Hz
 -Y A                 Use non-adaptive integration time mode (if available).
 -W n|h|x             Override serial port flow control: n = none, h = HW, x = Xon/Xoff
 -D [level]           Print debug diagnostics to stderr
 logfile              Optional file to save reading results as text"""  # noqa: E501


class InstrumentsMixin:
    """Instrument features, colorimeter corrections and drivers."""

    def add_measurement_features(
        self,
        args,
        display=True,
        ignore_display_name=False,
        allow_nondefault_observer=False,
        ambient=False,
        allow_video_levels=True,
        quantize=False,
        cmd=None,
    ):
        """Add common options and to dispcal, dispread and spotread arguments.

        Args:
            args (list): The list of arguments to modify.
            display (bool): Whether to add display-related arguments.
            ignore_display_name (bool): Whether to ignore the display name
                when adding display-related arguments.
            allow_nondefault_observer (bool): Whether to allow non-default
                observer settings.
            ambient (bool): Whether to add ambient light measurement options.
            allow_video_levels (bool): Whether to allow video levels
                (e.g. for dispread).
            quantize (bool): Whether to add quantization options.
            cmd (str, optional): The command being run (e.g. "dispcal",
                "dispread", "spotread"). If provided, it can be used to tailor
                the arguments added based on the command type.

        Returns:
            None: The function modifies the args list in place.
        """
        if display and not get_arg("-d", args):
            args.append("-d" + self.get_display())
        if display and allow_video_levels:
            self.add_video_levels_arg(args)
        if (
            display
            and quantize
            and not get_arg("-Z", args)
            and getcfg("patterngenerator.quantize_bits")
        ):
            # dispread only
            args.append("-Z{:d}".format(getcfg("patterngenerator.quantize_bits")))
        if not get_arg("-c", args):
            args.append("-c{}".format(getcfg("comport.number")))
        instrument_name = self.get_instrument_name()
        measurement_mode = getcfg("measurement_mode")
        if measurement_mode == "auto":
            # Make changes in DisplayCAL.MainFrame.set_ccxx_measurement_mode too!
            if instrument_name == "ColorHug":
                measurement_mode = "R"
            elif instrument_name == "ColorHug2":
                measurement_mode = "F"
            else:
                measurement_mode = "l"
        instrument_features = self.get_instrument_features()
        if (
            not ambient
            and measurement_mode
            and not get_arg("-y", args)
            and instrument_name != "specbos 1201"
        ):
            # Always specify -y for colorimeters (won't be read from cal
            # when updating)
            # The specbos 1201 (unlike 1211) doesn't support measurement
            # mode selection
            measurement_mode_map = instrument_features.get("measurement_mode_map", {})
            measurement_mode = measurement_mode_map.get(
                measurement_mode[0], measurement_mode
            )
            args.append("-y" + measurement_mode[0])
        result = self.check_spyder2024_measurement_mode(args, instrument_name)
        if isinstance(result, Exception):
            return result
        if (
            getcfg("measurement_mode.projector")
            and instrument_features.get("projector_mode")
            and not get_arg("-p", args)
        ):
            # Projector mode
            args.append("-p")
        if instrument_features.get("adaptive_mode") and not getcfg(
            "measurement_mode.adaptive"
        ):
            # Disable adaptive measurement mode
            args.append("-YA")
        non_argyll_prisma = (
            config.get_display_name() == "Prisma"
            and not DEFAULTS["patterngenerator.prisma.argyll"]
        )
        if display and not (get_arg("-dweb", args) or get_arg("-dmadvr", args)):
            if (
                not get_arg("-P", args)
                and f"-d{self.argyll_virtual_display}" not in args
            ):
                if (
                    config.get_display_name() == "Resolve" or non_argyll_prisma
                ) and not ignore_display_name:
                    # Move Argyll test window to lower right corner and make it
                    # very small
                    dimensions_measureframe = "1,1,0.01"
                else:
                    dimensions_measureframe = getcfg("dimensions.measureframe")
                    if config.is_ui_native_wayland():
                        # Native Wayland doesn't expose the absolute screen
                        # position of a window, so center the patch but keep
                        # the user's scale
                        scale = dimensions_measureframe.split(",")[-1]
                        dimensions_measureframe = f"0.5,0.5,{scale}"
                    if get_arg("-dcc", args):
                        # Rescale for Chromecast default patch size of 10%
                        dimensions_measureframe = config.get_measureframe_dimensions(
                            dimensions_measureframe, 10
                        )
                    else:
                        # The stored scale is in measure frame (UI pixel) units,
                        # Argyll's test window is sized in X screen pixels
                        dimensions_measureframe = get_argyll_measureframe_dimensions(
                            dimensions_measureframe
                        )
                args.append(f"-P{dimensions_measureframe}")
            farg = get_arg("-F", args, True)
            if (
                config.get_display_name() == "Resolve" or non_argyll_prisma
            ) and not ignore_display_name:
                if farg:
                    # Remove -F (darken background) as we relay colors to
                    # pattern generator
                    args = args[: farg[0]] + args[farg[0] + 1 :]
            elif getcfg("measure.darken_background") and not farg:
                args.append("-F")
        if (
            getcfg("measurement_mode.highres")
            and instrument_features.get("highres_mode")
            and not get_arg("-H", args, True)
        ):
            args.append("-H")
        if (
            allow_nondefault_observer
            and self.instrument_can_use_nondefault_observer()
            and getcfg("observer") != DEFAULTS["observer"]
            and not get_arg("-Q", args)
        ):
            args.append("-Q" + getcfg("observer"))
        if (
            not ambient
            and self.instrument_can_use_ccxx()
            and not is_ccxx_testchart()
            and not get_arg("-X", args)
        ):
            # Use colorimeter correction?
            ccmx = getcfg("colorimeter_correction_matrix_file").split(":", 1)
            ccmx = ccmx[1] if len(ccmx) > 1 and ccmx[1] else None
            if ccmx and (
                not ccmx.lower().endswith(".ccss") or self.instrument_supports_ccss()
            ):
                result = check_file_isfile(ccmx)
                if isinstance(result, Exception):
                    return result
                try:
                    cgats = CGATS(ccmx)
                except (OSError, CGATSError) as exception:
                    return exception
                else:
                    ccxx_instrument_from_cgats = cgats.queryv1("INSTRUMENT") or b""
                    ccxx_instrument = get_canonical_instrument_name(
                        ccxx_instrument_from_cgats,
                        {
                            "DTP94-LCD mode": "DTP94",
                            "eye-one display": "i1 Display",
                            "Spyder 2 LCD": "Spyder2",
                            "Spyder 3": "Spyder3",
                        },
                    )
                    if isinstance(ccxx_instrument, bytes):
                        ccxx_instrument = ccxx_instrument.decode("utf-8")
                if (
                    ccxx_instrument
                    and instrument_name.lower().replace(" ", "")
                    in ccxx_instrument.lower().replace(" ", "")
                ) or ccmx.lower().endswith(".ccss"):
                    tempdir = self.create_tempdir()
                    if isinstance(tempdir, Exception):
                        return tempdir
                    ccmxcopy = os.path.join(tempdir, os.path.basename(ccmx))
                    if not os.path.isfile(ccmxcopy):
                        if 0 in cgats and cgats[0].type.strip() == b"CCMX":
                            # Add display base ID if missing
                            cbid_added = self.check_add_display_type_base_id(cgats)
                        else:
                            cbid_added = False
                        try:
                            # Copy ccmx to profile dir
                            if cbid_added:
                                # Write updated CCMX
                                cgats.write(ccmxcopy)
                            else:
                                # Copy original
                                shutil.copyfile(ccmx, ccmxcopy)
                        except Exception as exception:
                            return Error(
                                lang.getstr("error.copy_failed", (ccmx, ccmxcopy))
                                + "\n\n"
                                + str(exception)
                            )
                        result = check_file_isfile(ccmxcopy)
                        if isinstance(result, Exception):
                            return result
                    args.append("-X")
                    args.append(os.path.basename(ccmxcopy))
        if (
            display
            and (
                getcfg("drift_compensation.blacklevel")
                or getcfg("drift_compensation.whitelevel")
            )
            and not get_arg("-I", args)
        ):
            args.append("-I")
            if getcfg("drift_compensation.blacklevel"):
                args[-1] += "b"
            if getcfg("drift_compensation.whitelevel"):
                args[-1] += "w"
        # TTBD/FIXME: Skipping of sensor calibration can't be done in
        # emissive mode (see Argyll source spectro/ss.c, around line 40)
        # (is this still the case though?)
        # Note we implicitly skip sensor calibration if already done during
        # output levels detection or if using spotread, but only for colorimeters
        if (
            (
                getcfg("allow_skip_sensor_cal")
                or (
                    not instrument_features.get("spectral")
                    and (
                        self._detected_output_levels
                        or (self.dispread_after_dispcal and self.resume)
                        or cmd == get_argyll_util("spotread")
                    )
                    and not self._detecting_video_levels
                )
            )
            and instrument_features.get("skip_sensor_cal")
            and not get_arg("-N", args, True)
            and not self.spotread_just_do_instrument_calibration
        ):
            args.append("-N")
        return True

    def check_spyder2024_measurement_mode(
        self, args: list[str], instrument_name: None | str = None
    ) -> None | Error:
        """Check for a Spyder 2024 measurement mode broken in ArgyllCMS.

        ArgyllCMS up to and including 3.5.0 sizes the Spyder 2024 calibration
        table for the 5 Spyder X2 display types, but the Spyder 2024 has 7.
        The OLED and Mini-LED modes (native index 5 and 6) write past the end of
        that table. For OLED this overwrites the gain value sent to the
        measurement setup command, so every reading fails with a checksum error.
        Mini-LED writes outside the driver object entirely, so its readings
        can't be trusted either.

        Args:
            args (list): The Argyll utility arguments to check.
            instrument_name (str, optional): The name of the instrument.

        Returns:
            None | Error: An Error if the selected mode is affected, None
                otherwise.
        """
        if not instrument_name:
            instrument_name = self.get_instrument_name()
        if instrument_name != "Spyder 2024" or self.argyll_version[0:3] > [3, 5, 0]:
            return None
        measurement_mode_arg = get_arg("-y", args)
        if not measurement_mode_arg:
            return None
        measurement_mode = measurement_mode_arg[1][2:3]
        mode_names = {
            "o": lang.getstr("measurement_mode.lcd.oled", "OLED"),
            "m": lang.getstr("measurement_mode.lcd.mini_led", "Mini-LED"),
        }
        if measurement_mode not in mode_names:
            return None
        return Error(
            lang.getstr(
                "instrument.spyder2024.measurement_mode.unsupported",
                (mode_names[measurement_mode], self.argyll_version_string),
            )
        )

    def instrument_can_use_ccxx(
        self, check_measurement_mode=True, instrument_name=None
    ):
        """Check if the instrument can use CCMX/CCSS in the current measurement mode.

        Args:
            check_measurement_mode (bool): If True, check the current measurement mode.
            instrument_name (str, optional): The name of the instrument to check.

        Returns:
            bool: True if the instrument can use a CCMX or CCSS correction,
                False otherwise.
        """
        # Special cases:
        # Spectrometer (not needed),
        # ColorHug (only sensible in factory or raw measurement mode),
        # ColorMunki Smile (only generic LCD CCFL measurement mode),
        # Colorimétre HCFR (only raw measurement mode),
        # DTP94 (only LCD, refresh and generic measurement modes)
        # Spyder4/5 (only generic LCD and refresh measurement modes)
        # K-10 (only factory measurement mode)

        # IMPORTANT: Make changes aswell in the following locations:
        # - DisplayCAL.MainFrame.create_colorimeter_correction_handler
        # - DisplayCAL.MainFrame.get_ccxx_measurement_modes
        # - DisplayCAL.MainFrame.set_ccxx_measurement_mode
        # - DisplayCAL.MainFrame.update_colorimeter_correction_matrix_ctrl_items
        # - worker.Worker.check_add_display_type_base_id
        if not instrument_name:
            instrument_name = self.get_instrument_name()
        return (
            bool(instrument_name)
            and not self.get_instrument_features(instrument_name).get("spectral")
            and (
                not check_measurement_mode
                or getcfg("measurement_mode") == "auto"
                or (
                    (
                        instrument_name not in ("ColorHug", "ColorHug2")
                        or getcfg("measurement_mode") in ("F", "R")
                    )
                    and (
                        instrument_name != "ColorMunki Smile"
                        or getcfg("measurement_mode") == "f"
                    )
                    and (
                        instrument_name != "Colorimtre HCFR"
                        or getcfg("measurement_mode") == "R"  # Missing é is NOT a typo
                    )
                    and (
                        instrument_name != "DTP94"
                        or getcfg("measurement_mode") in ("l", "c", "g")
                    )
                    and (
                        instrument_name not in ("Spyder4", "Spyder5")
                        or getcfg("measurement_mode") in ("l", "c")
                    )
                    and (
                        instrument_name not in ("SpyderX", "SpyderX2", "Spyder 2024")
                        or getcfg("measurement_mode") == "l"
                    )
                    and (instrument_name != "K-10" or getcfg("measurement_mode") == "F")
                )
            )
        )

    def instrument_can_use_nondefault_observer(self, instrument_name=None):
        """Return boolean whether the instrument can use a non-default observer.

        Args:
            instrument_name (str, optional): The name of the instrument to check.

        Returns:
            bool: True if the instrument can use a non-default observer, False
                otherwise.
        """
        if not instrument_name:
            instrument_name = self.get_instrument_name()
        return bool(
            self.get_instrument_features(instrument_name).get("spectral")
            or self.instrument_supports_ccss(instrument_name)
        )

    def check_add_display_type_base_id(self, cgats, cfgname="measurement_mode"):
        """Add DISPLAY_TYPE_BASE_ID to CCMX.

        Args:
            cgats (CGATS): The CGATS object to modify.
            cfgname (str): The configuration name to check for the display type.

        Returns:
            bool: True if DISPLAY_TYPE_BASE_ID was added, False if it was
                already present. If the DISPLAY_TYPE_BASE_ID is not present, it
                will be added based on the display type from the configuration.
        """
        if cgats.queryv1("DISPLAY_TYPE_BASE_ID"):
            return False
        # c, l (most colorimeters)
        # R (ColorHug and Colorimétre HCFR)
        # F (ColorHug)
        # f (ColorMunki Smile)
        # g (DTP94)

        # IMPORTANT: Make changes aswell in the following locations:
        # - DisplayCAL.MainFrame.create_colorimeter_correction_handler
        # - DisplayCAL.MainFrame.get_ccxx_measurement_modes
        # - DisplayCAL.MainFrame.set_ccxx_measurement_modes
        # - DisplayCAL.MainFrame.update_colorimeter_correction_matrix_ctrl_items
        # - worker.Worker.instrument_can_use_ccxx
        cgats[0].add_keyword(
            "DISPLAY_TYPE_BASE_ID",
            {"c": 2, "l": 1, "R": 2, "F": 1, "f": 1, "g": 3}.get(getcfg(cfgname), 1),
        )
        print(f"Added DISPLAY_TYPE_BASE_ID {cgats[0].DISPLAY_TYPE_BASE_ID!r}")
        return True

    def get_instrument_features(self, instrument_name=None):
        """Return features of currently configured instrument.

        Args:
            instrument_name (str): Name of the instrument to get features for.

        Returns:
            dict: Mapping of feature names to their values.
        """
        features = all_instruments.get(
            instrument_name or self.get_instrument_name(), {}
        )
        if TEST_REQUIRE_SENSOR_CAL:
            features["sensor_cal"] = True
            features["skip_sensor_cal"] = False
        return features

    def get_instrument_measurement_modes(
        self, instrument_id=None, skip_ccxx_modes=True
    ):
        """Enumerate measurement modes supported by the instrument.

        Args:
            instrument_id (str): ID of the instrument to get measurement modes
                for.
            skip_ccxx_modes (bool): If True, skip modes supplied via CCMX/CCSS.

        Returns:
            dict: Mapping of measurement mode selectors to their descriptions.
        """
        if not instrument_id:
            features = self.get_instrument_features()
            instrument_id = features.get("id", self.get_instrument_name())
        if not instrument_id:
            return {}
        measurement_modes = self.measurement_modes.get(instrument_id, {})
        if measurement_modes:
            return measurement_modes
        result = self.exec_cmd(
            get_argyll_util("spotread"),
            ["-?"],
            capture_output=True,
            skip_scripts=True,
            silent=True,
            log_output=False,
        )
        if isinstance(result, Exception):
            print(result)
        # Need to get and remember output of spotread because calling
        # self.get_technology_strings() will overwrite self.output
        output = self.output
        if TEST:
            output.extend(INSTRUMENT_MEASUREMENT_MODES_TEST_OUTPUT.splitlines())
        measurement_modes_follow = False
        technology_strings = self.get_technology_strings()
        for line in output:
            line = line.strip()
            if line.startswith("-y "):
                line = line.lstrip("-y ")
                measurement_modes_follow = True
            elif line.startswith("-"):
                measurement_modes_follow = False
            parts = [v.strip() for v in line.split(None, 1)]
            if not measurement_modes_follow or len(parts) != 2:
                continue
            measurement_mode, desc = parts
            if measurement_mode not in (string.digits[1:] + string.ascii_letters):
                # Ran out of selectors
                continue
            measurement_mode_instrument_id, desc = desc.split(":", 1)
            desc = desc.strip()
            if measurement_mode_instrument_id != instrument_id:
                continue
            # Found a mode for our instrument
            if (
                re.sub(r"\s*\(.*?\)?$", "", desc) in [*technology_strings.values(), ""]
                and skip_ccxx_modes
            ):
                # This mode is supplied via CCMX/CCSS, skip
                continue
            desc = re.sub(r"\s*(?:File|\[[^\]]*\])", "", desc)
            measurement_modes[measurement_mode] = desc
        self.measurement_modes[instrument_id] = measurement_modes
        return measurement_modes

    def get_instrument_name(self):
        """Return name of currently configured instrument.

        Returns:
            str: Name of the instrument, or an empty string if not found.
        """
        try:
            return self.instruments[getcfg("comport.number") - 1]
        except IndexError:
            return ""

    def get_technology_strings(self):
        """Return technology strings mapping (from ccxxmake -??).

        Returns:
            dict: Mapping of technology strings to their descriptions.
        """
        ccxxmake = get_argyll_util("ccxxmake")
        if not ccxxmake:
            return {}
        result = self.exec_cmd(
            ccxxmake,
            ["-??"],
            capture_output=True,
            skip_scripts=True,
            silent=True,
            log_output=False,
        )
        if isinstance(result, Exception):
            traceback.print_exc()
            print(result)
            return {}
        technology_strings = {}
        in_tech = False
        for line in self.output:
            if not (parts := line.strip().split(None, 1)):
                continue
            if (arg := parts.pop(0)) == "-t":
                parts = parts[0].split(None, 1)
                if len(parts) == 2:
                    arg = parts.pop(0)
                    in_tech = True
            elif arg.startswith("-"):
                in_tech = False
            if in_tech and parts:
                technology_strings[arg] = parts[0]
        return technology_strings

    def import_colorimeter_corrections(self, cmd, args=None, asroot=False):
        """Import colorimeter corrections.

        Args:
            cmd (str): The command to execute for importing corrections. Can be
                'i1d3ccss', 'spyd4en' or 'oeminst'.
            args (list, optional): Additional arguments to pass to the command.
            asroot (bool, optional): Whether to run the command as root.

        Returns:
            Exception: If an error occurs during the import.
        """
        if not args:
            args = []
        if (is_superuser() or asroot) and "-Sl" not in args:
            # If we are root or need root privs anyway, install to local
            # system scope
            args.insert(0, "-Sl")
        return self.exec_cmd(
            cmd,
            ["-v", *args],
            capture_output=True,
            skip_scripts=True,
            silent=False,
            asroot=asroot,
        )

    def import_edr(self, args=None, asroot=False):
        """Import X-Rite .edr files.

        Args:
            args (list, optional): Additional arguments to pass to the command.
            asroot (bool, optional): Whether to run the command as root.

        Returns:
            Exception: If an error occurs during the import.
        """
        return self.import_colorimeter_corrections(
            get_argyll_util("i1d3ccss"), args, asroot
        )

    def import_spyd4cal(self, args=None, asroot=False):
        """Import Spyder4/5 calibrations to spy4cal.bin.

        Args:
            args (list, optional): Additional arguments to pass to the command.
            asroot (bool, optional): Whether to run the command as root.

        Returns:
            Exception: If an error occurs during the import.
        """
        return self.import_colorimeter_corrections(
            get_argyll_util("spyd4en"), args, asroot
        )

    def install_argyll_instrument_conf(self, uninstall=False, filenames=None):
        """(Un-)install Argyll CMS instrument configuration under Linux.

        Args:
            uninstall (bool): If True, uninstall the configuration.
            filenames (list[str]): List of filenames to install or uninstall.
                If None, use the default Argyll instrument configuration files
                (e.g. 'colord.conf', 'colord.rules', etc.) or uninstall all
                installed files.

        Returns:
            Error, Info, or None: Returns an Error if something went wrong,
                Info if the operation was successful, or None if no files were
                installed or uninstalled.
        """
        udevrules = "/etc/udev/rules.d"
        hotplug = "/etc/hotplug"
        if not os.path.isdir(udevrules) and not os.path.isdir(hotplug):
            return Error(lang.getstr("udev_hotplug.unavailable"))
        if not filenames:
            filenames = get_argyll_instrument_config("installed" if uninstall else None)
        if not filenames:
            return Error(
                "\n".join(
                    lang.getstr("file.missing", filename)
                    for filename in get_argyll_instrument_config("expected")
                )
            )
        if uninstall:
            backupbase = os.path.join(
                config.DATA_HOME, "backup", strftime("%Y%m%dT%H%M%S")
            )
        for filename in filenames:
            dst = udevrules if filename.endswith(".rules") else hotplug
            if uninstall:
                # Move file to backup location
                backupdir = "".join([backupbase, os.path.dirname(filename)])
                if not os.path.isdir(backupdir):
                    os.makedirs(backupdir)
                cmd, args = "mv", [filename, f"{backupbase}{filename}"]
            else:
                cmd, args = "cp", ["--remove-destination", filename]
                args.append(os.path.join(dst, os.path.basename(filename)))
            result = self.exec_cmd(
                cmd, args, capture_output=True, skip_scripts=True, asroot=True
            )
            if result is not True:
                break
            if not uninstall:
                self.exec_cmd(
                    "chmod",
                    ["0644", args[-1]],
                    capture_output=True,
                    skip_scripts=True,
                    asroot=True,
                )
        install_result = result
        paths = ["/sbin", "/usr/sbin"]
        paths.extend(getenvu("PATH", os.defpath).split(os.pathsep))
        if not uninstall:
            if (
                not isinstance(result, Exception)
                and result
                and ("colord" not in [g.gr_name for g in grp.getgrall()])
                and (groupadd := which("groupadd", paths))
            ):
                # Add colord group if it does not exist
                result = self.exec_cmd(
                    groupadd,
                    ["colord"],
                    capture_output=True,
                    skip_scripts=True,
                    asroot=True,
                )
            if (
                not isinstance(result, Exception)
                and result
                and "colord" not in getgroups(getpass.getuser(), True)
                and (usermod := which("usermod", paths))
            ):
                # Add user to colord group if not yet a member
                result = self.exec_cmd(
                    usermod,
                    ["-a", "-G", "colord", getpass.getuser()],
                    capture_output=True,
                    skip_scripts=True,
                    asroot=True,
                )
        if (
            install_result is True
            and dst == udevrules
            and (udevadm := which("udevadm", paths))
        ):
            # Reload udev rules
            result = self.exec_cmd(
                udevadm,
                ["control", "--reload-rules"],
                capture_output=True,
                skip_scripts=True,
                asroot=True,
            )
        return result

    def install_argyll_instrument_drivers(self, uninstall=False, launch_devman=False):
        """(Un-)install the Argyll CMS instrument drivers under Windows.

        Args:
            uninstall (bool): If True, uninstall the drivers.
            launch_devman (bool): If True, launch Device Manager after
                installing or uninstalling the drivers.

        Returns:
            Error, Info, or None: Returns an Error if something went wrong,
                Info if the operation was successful, or None if no drivers
                were installed or uninstalled.
        """
        winxp = sys.getwindowsversion() < (6,)
        if launch_devman:
            if winxp:
                cmd = "start"
                args = ["mmc", "devmgmt.msc"]
            else:
                cmd = "mmc"
                args = ["devmgmt.msc"]
            self.exec_cmd(
                cmd,
                args,
                capture_output=True,
                skip_scripts=True,
                asroot=not winxp,
                shell=winxp,
                working_dir=False,
            )
        if uninstall:
            if not winxp:
                # Windows Vista and newer
                with win64_disable_file_system_redirection():
                    pnputil = which("PnPutil.exe")
                    if not pnputil:
                        return Error(lang.getstr("file.missing", "PnPutil.exe"))
                    result = self.exec_cmd(
                        pnputil,
                        ["-e"],
                        capture_output=True,
                        log_output=False,
                        silent=True,
                        skip_scripts=True,
                    )
                    if not result:
                        return Error(
                            lang.getstr("argyll.instrument.drivers.uninstall.failure")
                        )
                    if isinstance(result, Exception):
                        return result
                    output = universal_newlines("".join(self.output))
                    for entry in output.split("\n\n"):
                        entry = [
                            line.split(":", 1)[-1].strip() for line in entry.split("\n")
                        ]
                        for value in entry:
                            if value == "ArgyllCMS":
                                result = self.exec_cmd(
                                    pnputil,
                                    ["-f", "-d", entry[0]],
                                    capture_output=True,
                                    skip_scripts=True,
                                    asroot=True,
                                )
            else:
                # Windows XP
                # Uninstallation not supported
                pass
        else:
            # Install driver using modified 'zadic' command line tool from
            # https://github.com/fhoech/libwdi

            result = None

            # Get Argyll version
            argyll_version_string = self.argyll_version_string
            if argyll_version_string == "0.0.0":
                # Download version info
                resp = http_request(
                    DOMAIN,
                    "GET",
                    "/Argyll/VERSION",
                    failure_msg=lang.getstr("update_check.fail"),
                )
                if resp:
                    argyll_version_string = resp.read().strip()

            installer_basename = "ArgyllCMS_install_USB.exe"
            download_dir = os.path.join(config.DATA_HOME, "dl")
            installer = os.path.join(
                download_dir,
                f"Argyll_V{argyll_version_string}",
                "usb",
                installer_basename,
            )
            if not os.path.isfile(installer):
                # Update installer_basename to the one that is used in DisplayCAL.net
                installer_basename = (
                    f"Argyll_V{argyll_version_string}_USB_driver_installer.exe"
                )
                installer_zip = self.download(
                    f"https://{DOMAIN}/Argyll/{installer_basename}.zip"
                )
                if isinstance(installer_zip, Exception):
                    return installer_zip
                if not installer_zip:
                    # Cancelled
                    return None

                installer = os.path.splitext(installer_zip)[0]
                # Open installer ZIP archive
                try:
                    with zipfile.ZipFile(installer_zip) as z:
                        # Extract installer if it does not exist or if the existing
                        # file is different from the one in the archive
                        if os.path.isfile(installer):
                            with open(installer, "rb") as f:
                                crc = zlib.crc32(f.read())
                        else:
                            crc = None
                        if (
                            not os.path.isfile(installer)
                            or crc != z.getinfo(installer_basename).CRC
                        ):
                            z.extract(
                                installer_basename, os.path.dirname(installer_zip)
                            )
                except Exception as exception:
                    return exception

            # Get supported instruments USB device IDs
            usb_ids = {}
            for instrument_name in all_instruments:
                instrument = all_instruments[instrument_name]
                if instrument.get("usb_ids"):
                    for entry in instrument.get("usb_ids"):
                        usb_id = (entry["vid"], entry["pid"])
                        if entry.get("hid"):
                            # Skip HID devices
                            continue
                        usb_ids[usb_id] = usb_ids.get(usb_id, [instrument_name])
                        usb_ids[usb_id].append(instrument_name)

            # Check connected USB devices for supported instruments
            not_main_thread = current_thread() != main_thread()
            if not_main_thread:
                # If running in a thread, need to call pythoncom.CoInitialize
                pythoncom.CoInitialize()
            try:
                if not wmi:
                    raise NotImplementedError("WMI not available")
                wmi_connection = wmi.WMI()
                query = "Select * From Win32_USBControllerDevice"
                for item in wmi_connection.query(query):
                    try:
                        device_id = item.Dependent.DeviceID
                    except wmi.x_wmi as exception:
                        self.log(exception)
                        continue
                    for usb_id in usb_ids:
                        instrument_names = usb_ids[usb_id]
                        hardware_id = r"USB\VID_{:04X}&PID_{:04X}".format(*usb_id)
                        if device_id.startswith(hardware_id):
                            # Found supported instrument
                            try:
                                self.log(item.Dependent.Caption)
                            except wmi.x_wmi:
                                self.log(", ".join(instrument_names))
                            # Install driver for specific device
                            result = self.exec_cmd(
                                installer,
                                [
                                    "--noprompt",
                                    "--usealldevices",
                                    "--vid",
                                    hex(usb_id[0]),
                                    "--pid",
                                    hex(usb_id[1]),
                                ],
                                capture_output=True,
                                skip_scripts=True,
                                asroot=True,
                            )
                            output = universal_newlines("".join(self.output))
                            if isinstance(result, Exception):
                                return result
                            if not result or "Failed to install driver" in output:
                                return Error(
                                    lang.getstr(
                                        "argyll.instrument.drivers.install.failure"
                                    )
                                )
            except Exception as exception:
                self.log(exception)
            finally:
                if not_main_thread:
                    # If running in a thread, need to call pythoncom.CoUninitialize
                    pythoncom.CoUninitialize()

            if not result:
                # No matching device found. Install driver anyway, doesn't
                # matter for which specific device as the .inf contains entries
                # for all supported ones, thus instruments that are connected
                # later should be recognized
                usb_id, instrument_names = usb_ids.popitem()
                result = self.exec_cmd(
                    installer,
                    [
                        "--noprompt",
                        "--vid",
                        hex(usb_id[0]),
                        "--pid",
                        hex(usb_id[1]),
                        "--create",
                        f"{instrument_names[-1]} (Argyll)",
                    ],
                    capture_output=True,
                    skip_scripts=True,
                    asroot=True,
                )
                output = universal_newlines("".join(self.output))
                if not result or "Failed to install driver" in output:
                    return Error(
                        lang.getstr("argyll.instrument.drivers.install.failure")
                    )

        return result

    def instrument_supports_ccss(self, instrument_name=None):
        """Return whether instrument supports CCSS files or not.

        Args:
            instrument_name (str): Optional name of the instrument to check.

        Returns:
            bool: True if the instrument supports CCSS, False otherwise.
        """
        if not instrument_name:
            instrument_name = self.get_instrument_name()
        return self.get_instrument_features(instrument_name).get("spectral_cal")

    def create_ccxx(self, args=None, working_dir=None):
        """Create CCMX or CCSS.

        Args:
            args (list): Additional arguments to pass to `ccxxmake`.
            working_dir (str): Directory to run the command in.

        Returns:
            subprocess.CompletedProcess: The result of the command execution.
        """
        if not args:
            args = []
        cmd = get_argyll_util("ccxxmake")
        if "-I" not in args:
            # Display manufacturer & name
            name = self.get_display_name(True)
            if name:
                args.insert(0, "-I")
                args.insert(1, name)
            elif "-T" not in args:
                # Display technology
                args.insert(0, "-T")
                displaytech = ["LCD" if getcfg("measurement_mode") == "l" else "CRT"]
                if self.get_instrument_features().get("projector_mode") and getcfg(
                    "measurement_mode.projector"
                ):
                    displaytech.append("Projector")
                args.insert(1, " ".join(displaytech))
        if not getcfg("ccmx.use_four_color_matrix_method"):
            args.insert(0, "-v")
        return self.exec_cmd(
            cmd,
            args,
            capture_output=True,
            skip_scripts=True,
            silent=False,
            working_dir=working_dir,
        )

    def argyll_support_file_exists(self, name, scope=None):
        """Check if file exists in Argyll support locations for current version.

        Args:
            name (str): Name of the file to check for.
            scope (None | str): Scope can be 'u' (user), 'l' (local system) or
                None (both)

        Returns:
            bool: True if the file exists, False otherwise.
        """
        paths = []
        if sys.platform != "darwin":
            if not scope or scope == "u":
                paths.append(defaultpaths.APPDATA)
            if not scope or scope == "l":
                paths += defaultpaths.COMMONAPPDATA
        else:
            if not scope or scope == "u":
                paths.append(defaultpaths.LIBRARY_HOME)
            if not scope or scope == "l":
                paths.append(defaultpaths.LIBRARY)
        searchpaths = []
        if sys.platform != "darwin":
            searchpaths.extend(os.path.join(dir_, "ArgyllCMS", name) for dir_ in paths)
        else:
            paths2 = []
            if not scope or scope == "u":
                paths2.append(defaultpaths.APPDATA)
            if not scope or scope == "l":
                paths2.append(defaultpaths.LIBRARY)
            searchpaths.extend(os.path.join(dir_, "ArgyllCMS", name) for dir_ in paths2)
        searchpaths.extend(os.path.join(dir_, "color", name) for dir_ in paths)
        return any(os.path.isfile(searchpath) for searchpath in searchpaths)

    def spyder2_firmware_exists(self, scope=None):
        """Check if the Spyder 2 firmware file exists.

        Args:
            scope (None | str): Scope can be 'u' (user), 'l' (local system) or
                None (both).

        Returns:
            bool: True if the Spyder 2 firmware file exists, False otherwise.
        """
        return self.argyll_support_file_exists("spyd2PLD.bin", scope=scope)

    def spyder4_cal_exists(self):
        """Check if the Spyder4/5 calibration file exists.

        Returns:
            bool: True if the Spyder4/5 calibration file exists, False
                otherwise.
        """
        return self.argyll_support_file_exists("spyd4cal.bin")
