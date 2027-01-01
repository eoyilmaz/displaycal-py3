"""Instrument prompts of the ArgyllCMS tools."""

from __future__ import annotations

import os
import re
import struct
import sys
import threading

from displaycal import config, defaultpaths
from displaycal import localization as lang
from displaycal.argyll.tools import get_argyll_util, get_argyll_utilname
from displaycal.config import PYNAME, getcfg
from displaycal.meta import NAME as APPNAME
from displaycal.utils.debughelpers import Error
from displaycal.utils.strings import safe_str

if sys.platform == "darwin":
    from _thread import start_new_thread

    from displaycal.system.macos.util import mac_app_activate

INST_CAL_MSGS = [
    "Do a reflective white calibration",
    "Do a transmissive white calibration",
    "Do a transmissive dark calibration",
    "Place the instrument on its reflective white reference",
    "Click the instrument on its reflective white reference",
    "Place the instrument in the dark",
    "Place cap on the instrument",  # i1 Pro/SpyderX
    "Place ambient adapter and cap on the instrument",
    "Set instrument sensor to calibration position",  # ColorMunki
    "Place the instrument on its transmissive white source",
    "Use the appropriate tramissive blocking",
    "Change filter on instrument to",
]


class InteractionMixin:
    """Guide the user through the instrument prompts."""

    def calibrate_instrument_producer(self):
        """Calibrate the instrument using spotread.

        Returns:
            str or Error: The result of the calibration command, or an error if
                the command could not be executed or the instrument is not
                found.
        """
        cmd, args = get_argyll_util("spotread"), ["-v", "-e"]
        if cmd:
            self.spotread_just_do_instrument_calibration = True
            result = self.add_measurement_features(args, display=False)
            if isinstance(result, Exception):
                self.spotread_just_do_instrument_calibration = False
                return result
            result = self.exec_cmd(cmd, args, skip_scripts=True)
            self.spotread_just_do_instrument_calibration = False
            return result
        return Error(lang.getstr("argyll.util.not_found", "spotread"))

    def check_is_single_measurement(self, txt):
        """Check if we are doing a single measurement."""
        if (
            "ambient light measuring" in txt.lower()
            or "Will use emissive mode instead" in txt
        ) and not getattr(self, "is_ambient_measurement", False):
            self.is_ambient_measurement = True
            self.is_single_measurement = True
        if (
            getattr(self, "is_single_measurement", False)
            and self.instrument_place_on_spot_msg
        ):
            self.is_single_measurement = False
            self.do_single_measurement()
            self.is_ambient_measurement = False

    def _prompt_confirm(self, msg, ok=None, cancel=None, icon="dialog-information"):
        """Ask the user for confirmation and return whether they confirmed.

        Shown by the progress window's ``confirm()`` method, which blocks the
        measurement thread until the user has answered.

        Args:
            msg (str): The message to show.
            ok (str): The confirm button label. Defaults to the localized "ok".
            cancel (str): The cancel button label. Defaults to localized
                "cancel".
            icon (str): The name of the icon to show.

        Returns:
            bool: True if the user confirmed, False otherwise.
        """
        if ok is None:
            ok = lang.getstr("ok")
        if cancel is None:
            cancel = lang.getstr("cancel")
        return self.progress_wnd.confirm(msg, ok, cancel, icon)

    def do_single_measurement(self):
        """Perform a single measurement, e.g. ambient light measurement."""
        if getattr(self, "subprocess_abort", False) or getattr(
            self, "thread_abort", False
        ):
            # If we are aborting, ignore request
            return None
        self.progress_wnd.Pulse(" " * 4)
        if self.is_ambient_measurement:
            self.is_ambient_measurement = False
            confirmed = self._prompt_confirm(lang.getstr("instrument.measure_ambient"))
            if self.finished:
                return None
            if not confirmed:
                self.abort_subprocess()
                return False
        if self.safe_send(" "):
            self.progress_wnd.Pulse(lang.getstr("please_wait"))
        return None

    def check_instrument_calibration(self, txt):
        """Check if instrument needs calibration from Argyll CMS output.

        Args:
            txt (str): The output text from Argyll CMS to check for calibration
                messages.
        """
        if self.instrument_calibration_complete:
            return
        if "calibration complete" in txt.lower():
            self.log(f"{APPNAME}: Detected instrument calibration complete message")
            self.instrument_calibration_complete = True
            self._last_calibration_msg = None
        else:
            for calmsg in INST_CAL_MSGS:
                if calmsg not in txt and "calibration failed" not in txt.lower():
                    continue
                failed = "calibration failed" in txt.lower()
                if failed:
                    self._last_calibration_msg = None
                if calmsg == self._last_calibration_msg and not failed:
                    # Same calibration prompt seen again after already sending a
                    # keypress (e.g. ArgyllCMS 3.4.1 race condition with ColorMunki
                    # where the prompt echoes before the device completes its single
                    # calibration step). Auto-retry silently to avoid an infinite
                    # dialog loop.
                    self.log(
                        f"{APPNAME}: Duplicate calibration prompt detected, "
                        "auto-retrying without dialog"
                    )
                    self.safe_send(" ")
                else:
                    self.log(f"{APPNAME}: Detected instrument calibration message")
                    self._last_calibration_msg = calmsg
                    self.do_instrument_calibration(failed)
                break

    def check_instrument_calibration_file(self):
        """Check if the instrument calibration file is valid.

        This is done by checking the SpyderX calibration file for black
        calibration offsets, which should not be higher than 15. If the offsets
        are higher, we assume that the user has left the instrument on screen,
        which is not allowed, and we remove the calibration file and return
        False.

        If the file is not present, we return True, as this means that the
        instrument calibration is not done yet, or that the user has removed
        the instrument from the screen.

        If the instrument is not a SpyderX, we return True, as we don't have to
        check the calibration file.

        Returns:
            bool: True if the calibration file is valid or not present,
                  False if the calibration file is present but invalid.
        """
        # XXX: Check instrument calibration for SpyderX. For some reason,
        # users tend to leave the instrument on screen despite being told
        # otherwise...
        if not self._detected_instrument or "SpyderX" not in self._detected_instrument:
            return True
        if sys.platform == "win32":
            cachepath = os.path.join(defaultpaths.APPDATA, "Cache")
        else:
            cachepath = defaultpaths.CACHE
        spydx_cal_fn = os.path.join(
            cachepath,
            "ArgyllCMS",
            f".spydX_{self._detected_instrument_serial}.cal",
        )
        if not os.path.isfile(spydx_cal_fn):
            return True
        # Argyll sensor cal file format offsets and lengths depend on
        # the size of various C data types as seen by Argyll.
        # We can determine the needed offset and length of the cal info
        # (C 'int') by subtracting the length of the NULL-terminated
        # serial string and size of time_t from the file size, then
        # dividing by the number of C 'int's in the file.
        # File structure for SpyderX cal:
        # Argyll version (C 'int')
        # Size of spydX (2x C 'int')
        # NULL-terminated serial string (variable length)
        # Black cal done (C 'int')
        # Date & time (time_t)
        # Calibration info (3x C 'int')
        # Checksum (C 'int')
        serial0 = self._detected_instrument_serial + "\0"
        numints = 8
        spydx_cal_size = os.stat(spydx_cal_fn).st_size
        spydx_cal_int_bytes = 4  # C 'int'
        # time_t might be 8 or 4 bytes, 0 is sentinel
        for time_t_size in (8, 4, 0):
            if (
                spydx_cal_size - len(serial0) - time_t_size
            ) == spydx_cal_int_bytes * numints:
                break
        if not time_t_size:
            self.log(
                f"{APPNAME}: Warning - could not determine SpyderX "
                "sensor cal file format"
            )
            self.exec_cmd_returnvalue = Error(
                "Could not determine SpyderX sensor cal file format"
            )
            self.abort_subprocess()
            return False
        self.log(f"{APPNAME}: SpyderX cal time_t size =", time_t_size)
        try:
            with open(spydx_cal_fn, "rb") as spydx_cal:
                # Seek to cal entries offset
                spydx_cal.seek(spydx_cal_int_bytes * 4 + len(serial0) + time_t_size)
                # Read three entries black cal
                spydx_bcal = spydx_cal.read(spydx_cal_int_bytes * 3)
        except OSError as exception:
            self.log(
                f"{APPNAME}: Warning - could not read SpyderX sensor cal:",
                exception,
            )
            self.exec_cmd_returnvalue = Error(
                f"Could not read SpyderX sensor cal: {safe_str(exception)}"
            )
            self.abort_subprocess()
            return False
        else:
            if len(spydx_bcal) < spydx_cal_int_bytes * 3:
                self.log(
                    f"{APPNAME}: Warning - SpyderX "
                    "sensor cal has unexpected length: "
                    f"{len(spydx_bcal)} != {spydx_cal_int_bytes * 3:d}"
                )
                self.exec_cmd_returnvalue = Error(
                    "SpyderX sensor cal "
                    "has unexpected "
                    f"length: {len(spydx_bcal)} != {spydx_cal_int_bytes * 3:d}"
                )
                self.abort_subprocess()
                return False
            fmt = {2: "<HHH", 4: "<III", 8: "<QQQ"}[spydx_cal_int_bytes]
            spydx_bcal = struct.unpack(fmt, spydx_bcal)
            self.log(
                f"{APPNAME}: SpyderX sensor cal "
                f"{spydx_bcal[0]:d} {spydx_bcal[1]:d} {spydx_bcal[2]:d}"
            )
            if max(spydx_bcal) > 15:
                # Black cal offsets too high - user error?
                self.exec_cmd_returnvalue = Error(
                    lang.getstr("error.spyderx.black_cal_offsets_too_high")
                )
                self.abort_subprocess()
                # Nuke the cal file
                try:
                    os.remove(spydx_cal_fn)
                except OSError:
                    self.log(
                        f"{APPNAME}: Warning - Could not remove "
                        "SpyderX sensor cal file",
                        spydx_cal_fn,
                    )
                return False
        return True

    def check_instrument_place_on_screen(self, txt):
        """Check if instrument should be placed on screen.

        This is done by looking at Argyll CMS command output.

        Args:
            txt (str): The output text from the Argyll CMS command.
        """
        self.instrument_place_on_spot_msg = False
        if "place instrument on test window" in txt.lower():
            self.instrument_place_on_screen_msg = True
        elif "place instrument on spot" in txt.lower():
            self.instrument_place_on_spot_msg = True
        if (
            self.instrument_place_on_screen_msg or self.instrument_place_on_spot_msg
        ) and not self.check_instrument_calibration_file():
            return
        if (
            self.instrument_place_on_screen_msg and "key to continue" in txt.lower()
        ) or (
            self.instrument_calibration_complete
            and self.instrument_place_on_spot_msg
            and self.progress_wnd is getattr(self, "terminal", None)
        ):
            self.log(f"{APPNAME}: Detected instrument placement (screen/spot) message")
            self.instrument_place_on_screen_msg = False
            if (
                self.cmdname == get_argyll_utilname("dispcal")
                and sys.platform == "darwin"
            ):
                # On the Mac dispcal's test window
                # hides the cursor and steals focus
                start_new_thread(mac_app_activate, (1, PYNAME))
            # IMPORTANT: When making changes to the instrument on screen
            # detection, also apply them to appropriate part in Worker.exec_cmd
            if self.instrument_calibration_complete or (
                (
                    config.is_untethered_display()
                    or getcfg("measure.darken_background")
                    or self.madtpg_fullscreen is False
                )
                and (
                    not self.dispread_after_dispcal
                    or self.cmdname == get_argyll_utilname("dispcal")
                    or self._detecting_video_levels
                )
                and not self.instrument_on_screen
            ):
                # Show a dialog asking user to place the instrument on the
                # screen if the instrument calibration was completed,
                # or if we measure a remote ("Web") display,
                # or if we use a black background during measurements,
                # but in case of the latter two only if dispread is not
                # run directly after dispcal
                self.instrument_calibration_complete = False
                self.instrument_place_on_screen()
            elif self.isalive():
                # Delay to work-around a problem with i1D2 and Argyll 1.7
                # to 1.8.3 under Mac OS X 10.11 El Capitan where skipping
                # interactive display adjustment would botch the first
                # reading (black).
                # This runs on the measurement thread, so it must not block
                timer = threading.Timer(1.5, self.instrument_on_screen_continue)
                timer.daemon = True
                timer.start()
        elif self.instrument_place_on_spot_msg:
            self.log(f"{APPNAME}: Assuming instrument on screen")
            self.instrument_on_screen = True

    def instrument_on_screen_continue(self):
        """Continue after instrument on screen message."""
        self.log(f"{APPNAME}: Skipping place instrument on screen message...")
        self.safe_send(" ")
        self.pauseable_now = True
        self.instrument_on_screen = True

    def check_instrument_sensor_position(self, txt):
        """Check instrument sensor position by looking at Argyll CMS command output.

        Args:
            txt (str): The output text from the Argyll CMS command.
        """
        if "read failed due to the sensor being in the wrong position" in txt.lower():
            self.instrument_sensor_position_msg = True
        if self.instrument_sensor_position_msg and " or q to " in txt.lower():
            self.log(f"{APPNAME}: Detected read failed due to wrong sensor position")
            self.instrument_sensor_position_msg = False
            self.instrument_reposition_sensor()

    def check_retry_measurement(self, txt):
        """Check if measurement should be retried based on Argyll CMS output.

        Args:
            txt (str): The output text from the Argyll CMS command.
        """
        if (
            "key to retry:" in txt
            and "read stopped at user request!" not in self.recent.read()
            and (
                "Sample read failed due to misread" in self.recent.read()
                or "Sample read failed due to communication problem"
                in self.recent.read()
            )
            and not self.subprocess_abort
        ):
            self.retrycount += 1
            self.log(f"{APPNAME}: Retrying ({self.retrycount})...")
            self.recent.write(f"\r\n{APPNAME}: Retrying ({self.retrycount})...")
            self.safe_send(" ")

    def check_spotread_result(self, txt):
        """Check if spotread returned a result.

        Args:
            txt (str): The output text from the Argyll CMS command.
        """
        if (
            self.cmdname == get_argyll_utilname("spotread")
            and self.progress_wnd is not getattr(self, "terminal", None)
            and (
                "Result is XYZ:" in txt
                or "Result is Y:" in txt
                or (
                    self.instrument_calibration_complete
                    and self.spotread_just_do_instrument_calibration
                )
            )
        ):
            # Single spotread reading, we are done
            timer = threading.Timer(1.0, self.quit_terminate_cmd)
            timer.daemon = True
            timer.start()

    def do_instrument_calibration(self, failed=False):
        """Ask user to initiate sensor calibration and execute.

        Give an option to cancel.

        Args:
            failed (bool): If True, the calibration failed and the user should
                be informed about it. If False, the calibration was successful
                and the user should be prompted to calibrate the instrument.

        Returns:
            None | bool: None if the calibration was initiated, False if the
                user canceled
        """
        if getattr(self, "subprocess_abort", False) or getattr(
            self, "thread_abort", False
        ):
            # If we are aborting, ignore request
            return None
        self.instrument_on_screen = False
        self.log(f"{APPNAME}: Prompting to calibrate instrument")
        self.progress_wnd.Pulse(" " * 4)
        if failed:
            msg = lang.getstr("failure")
        elif self.get_instrument_name() == "ColorMunki":
            msg = lang.getstr("instrument.calibrate.colormunki")
        else:
            # Detect type of calibration (emissive dark or reflective)
            # by looking for serial number of calibration tile
            # Argyll up to 1.8.3: 'Serial no.'
            # Argyll 1.9.x: 'S/N'
            serial = re.search(r"(?:Serial no.|S/N) (\S+)", self.recent.read(), re.I)
            if serial:
                # Reflective calibration, white reference tile required
                # (e.g. i1 Pro hires mode)
                msg = lang.getstr("instrument.calibrate.reflective", serial.group(1))
            elif self._detected_instrument and "SpyderX" in self._detected_instrument:
                msg = lang.getstr("instrument.calibrate.spyderx")
            else:
                # Emissive dark calibration
                msg = lang.getstr("instrument.calibrate")
        if self.use_madvr:
            fullscreen = self.madtpg.is_fullscreen()
            self.madtpg_show_osd(
                msg, sys.platform == "win32" and self.single_real_display()
            )
        confirmed = self._prompt_confirm(
            "{}\n\n{}".format(
                msg,
                (
                    (
                        self._detected_instrument
                        and "{}{}".format(
                            self._detected_instrument,
                            (
                                self._detected_instrument_serial
                                and " ({} {})".format(
                                    lang.getstr("serial_number"),
                                    self._detected_instrument_serial,
                                )
                            )
                            or "",
                        )
                    )
                    or self.get_instrument_name()
                ),
            ),
            icon="dialog-information",
        )
        if self.finished:
            self.log(
                f"{APPNAME}: Ignoring instrument calibration prompt (worker "
                "thread finished)"
            )
            return None
        if not confirmed:
            self.log(f"{APPNAME}: Canceled instrument calibration prompt")
            self._last_calibration_msg = None
            self.abort_subprocess()
            return False
        self.log(f"{APPNAME}: About to calibrate instrument")
        self.progress_wnd.Pulse(lang.getstr("please_wait"))
        if self.safe_send(" "):
            self.progress_wnd.Pulse(lang.getstr("instrument.calibrating"))
        if self.use_madvr:
            if sys.platform == "win32":
                self.madtpg.set_osd_text("\u25b6")  # "Play" symbol
            self.madtpg_restore_settings(False, fullscreen)
        return None

    def instrument_place_on_screen(self) -> None | bool:
        """Prompt user to place the instrument on the screen.

        Returns:
            None: if the user canceled the dialog.
            bool: True if the user confirmed the dialog.
        """
        if getattr(self, "subprocess_abort", False) or getattr(
            self, "thread_abort", False
        ):
            # If we are aborting, ignore request
            return None
        self.log(f"{APPNAME}: Prompting to place instrument on screen")
        self.progress_wnd.Pulse(" " * 4)
        if self.use_madvr:
            fullscreen = self.madtpg.is_fullscreen()
            self.madtpg_show_osd(
                lang.getstr("instrument.place_on_screen"),
                sys.platform == "win32" and self.single_real_display(),
            )
        confirmed = self._prompt_confirm(
            "{}\n\n{}".format(
                lang.getstr("instrument.place_on_screen"),
                (
                    (
                        self._detected_instrument
                        and "{}{}".format(
                            self._detected_instrument,
                            (
                                self._detected_instrument_serial
                                and " ({} {})".format(
                                    lang.getstr("serial_number"),
                                    self._detected_instrument_serial,
                                )
                            )
                            or "",
                        )
                    )
                    or self.get_instrument_name()
                ),
            ),
            icon="dialog-information",
        )
        if self.finished:
            self.log(
                f"{APPNAME}: Ignoring instrument placement prompt (worker thread "
                "finished)"
            )
            return None
        if not confirmed:
            self.log(f"{APPNAME}: Canceled instrument placement prompt")
            self.abort_subprocess()
            return False
        self.instrument_on_screen = True
        self.log(f"{APPNAME}: Instrument on screen")
        if not (
            getattr(self.progress_wnd, "is_untethered_terminal", False)
            or getattr(self.progress_wnd, "is_uniformity_terminal", False)
        ):
            self.safe_send(" ")
            self.pauseable_now = True
        if self.use_madvr:
            if sys.platform == "win32":
                self.madtpg.set_osd_text("\u25b6")  # "Play" symbol
            self.madtpg_restore_settings(False, fullscreen)
        return None

    def instrument_reposition_sensor(self):
        """Show a dialog asking user to reposition the instrument sensor.

        Returns:
            None: if the user canceled the dialog.
            bool: True if the user confirmed the dialog.
        """
        if getattr(self, "subprocess_abort", False) or getattr(
            self, "thread_abort", False
        ):
            # If we are aborting, ignore request
            return None
        self.log(f"{APPNAME}: Prompting to reposition instrument sensor")
        self.progress_wnd.Pulse(" " * 4)
        fullscreen = False
        if self.use_madvr:
            fullscreen = self.madtpg.is_fullscreen()
            self.madtpg_show_osd(
                lang.getstr("instrument.reposition_sensor"),
                sys.platform == "win32" and self.single_real_display(),
            )
        confirmed = self._prompt_confirm(
            lang.getstr("instrument.reposition_sensor"),
            icon="dialog-warning",
        )
        if self.finished:
            self.log(
                f"{APPNAME}: Ignoring instrument sensor repositioning prompt (worker "
                "thread finished)"
            )
            return None
        if not confirmed:
            self.log(f"{APPNAME}: Canceled instrument sensor repositioning prompt")
            self.abort_subprocess()
            return False
        self.safe_send(" ")
        if self.use_madvr:
            if sys.platform == "win32":
                self.madtpg.set_osd_text("\u25b6")  # "Play" symbol
            self.madtpg_restore_settings(False, fullscreen)
        return None
