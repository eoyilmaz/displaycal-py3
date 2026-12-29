"""Set ICC profiles and load calibration curves for all configured display devices."""

# Standard Library Imports
from __future__ import annotations

import contextlib
import ctypes
import math
import os
import re
import sys
import threading
import time
import traceback
import warnings
from collections.abc import Callable
from typing import TYPE_CHECKING

# Local Imports
from DisplayCAL import config, madvr
from DisplayCAL import localization as lang
from DisplayCAL.colormath import smooth_avg
from DisplayCAL.config import (
    APPBASENAME,
    CONFIG_HOME,
    EXE,
    EXEDIR,
    PYDIR,
    get_data_path,
    getcfg,
    setcfg,
)
from DisplayCAL.debughelpers import handle_error
from DisplayCAL.edid import get_edid
from DisplayCAL.icc_profile import (
    ADict,
    ICCProfile,
    VideoCardGammaFormulaType,
    VideoCardGammaType,
    WcsProfilesTagType,
    get_display_profile,
    set_display_profile,
    unset_display_profile,
)
from DisplayCAL.meta import (
    DOMAIN,
    VERSION_STRING,
)
from DisplayCAL.meta import (
    NAME as APPNAME,
)
from DisplayCAL.options import DEBUG, VERBOSE
from DisplayCAL.util_mac import osascript
from DisplayCAL.util_os import (
    is_superuser,
    islink,
    readlink,
    which,
)
from DisplayCAL.util_str import safe_asciize

if sys.platform == "win32":
    import errno
    import winreg

    import pywintypes
    import win32gui
    import win32process
    import win32ts
    import winerror

    from DisplayCAL.icc_profile.display_profile.windows import (
        get_last_display_profile_selection,
        uses_advanced_color_associations,
    )
    from DisplayCAL.util_win import (
        DISPLAY_DEVICE_ACTIVE,
        MONITORINFOF_PRIMARY,
        calibration_management_isenabled,
        enable_per_user_profiles,
        get_active_display_device,
        get_active_display_devices,
        get_advanced_color_state,
        get_display_devices,
        get_file_info,
        get_first_display_device,
        get_process_filename,
        get_real_display_devices_info,
        per_user_profiles_isenabled,
        run_as_admin,
    )

    if islink(EXE):
        try:
            EXE = readlink(EXE)
        except Exception:
            pass
        else:
            EXEDIR = os.path.dirname(EXE)
else:

    def calibration_management_isenabled() -> bool:
        """Stub for non-Windows platforms."""
        return False


if TYPE_CHECKING:
    from _win32typing import PyDISPLAY_DEVICE

    from DisplayCAL.colord import Device
    from DisplayCAL.worker import Worker


def debug_print(*args, **kwargs) -> None:
    """Print debug messages."""
    if DEBUG or VERBOSE > 1:
        print(*args, **kwargs)


class ProfileLoader:
    """The UI independent part of the profile loader.

    The UI is added by
    :class:`DisplayCAL.ui.tools.apply_profiles.QtProfileLoader`, which implements
    the methods that raise ``NotImplementedError`` here.
    """

    # Consecutive failed reads of a display profile before its linear
    # fallback is cached instead of retried on every poll
    PROFILE_READ_RETRIES = 10
    UNRESOLVED_DISPLAY_RETRIES = 4

    def __init__(self) -> None:
        self.reload_count = 0
        self.lock = threading.Lock()
        self._is_other_running_lock = threading.Lock()
        self.monitoring = True
        # Whether a persistent tray icon is active, set by _setup_ui()
        self._tray_active = False
        self._active_displays = []
        self._display_changed_event = False
        self._unresolved_display_retries = 0
        self.monitors = []  # Display devices that can be represented as ON
        self.display_devices = {}  # All display devices
        self.child_devices_count = {}
        self._current_display_key = -1
        self.numwindows = 0
        self.profile_associations = {}
        # Last logged DisplayProfileSelection per display key (issue #1149)
        self._profile_selections = {}
        self.profiles = {}
        self.devices2profiles = {}
        self.ramps = {}
        # Profile association key -> (failed read attempts, last exception)
        self._profile_read_failures = {}
        self.linear_vcgt_values = ([], [], [])
        for j in range(3):
            for k in range(256):
                self.linear_vcgt_values[j].append([float(k), k * 257])
        self.setgammaramp_success = {}
        self.use_madhcnet = bool(config.getcfg("profile_loader.use_madhcnet"))
        self._has_display_changed = False
        self._last_exception_args = ()
        self._shutdown = False
        self._skip = "--skip" in sys.argv[1:]
        apply_profiles = bool(
            "--force" in sys.argv[1:] or config.getcfg("profile.load_on_login")
        )
        self._manual_restore = apply_profiles
        self._reset_gamma_ramps = bool(
            config.getcfg("profile_loader.reset_gamma_ramps")
        )
        self._known_apps = {
            known_app.lower()
            for known_app in config.DEFAULTS["profile_loader.known_apps"].split(";")
            + config.getcfg("profile_loader.known_apps").split(";")
        }
        self._known_window_classes = set(
            config.DEFAULTS["profile_loader.known_window_classes"].split(";")
            + config.getcfg("profile_loader.known_window_classes").split(";")
        )
        self._buggy_video_drivers = {
            buggy_video_driver.lower()
            for buggy_video_driver in config.getcfg(
                "profile_loader.buggy_video_drivers"
            ).split(";")
        }
        self._set_exceptions()
        self._madvr_instances = []
        self._madvr_reset_cal = {}
        self._quantize = 2 ** getcfg("profile_loader.quantize_bits") - 1.0
        self._timestamp = time.time()
        self._component_name = None
        self._app_detection_msg = None
        self._hwnds_pids = set()
        # Original profile of each 1st child device whose association we
        # changed: {devicekey: (display name, profile name or None)}
        self._fixed_profile_associations = {}
        # Keys of the 1st child devices whose association couldn't be fixed or
        # reset yet because their display is in an Advanced Color mode
        self._deferred_profile_associations = set()
        self.__other_component = None, None, 0
        self.__apply_profiles = None
        if (
            sys.platform == "win32"
            and "--force" not in sys.argv[1:]
            and sys.getwindowsversion() >= (6, 1)
            and calibration_management_isenabled()
        ):
            # Incase calibration loading is handled by Windows 7 and
            # isn't forced
            self._manual_restore = False

        if (
            sys.platform != "win32"
            and apply_profiles
            and not self._skip
            and not self._is_displaycal_running()
            and not self._is_other_running(True)
        ):
            self.apply_profiles_and_warn_on_error()

        self._setup_ui()

    def _setup_ui(self) -> None:
        """Set up the persistent UI, called once at the end of ``__init__``."""
        raise NotImplementedError

    def _setup_madvr(self, show_error: Callable[[str], object]) -> None:
        """Listen for madVR/madTPG instances (Windows only).

        madVR resets the video card gamma
        ramps itself, so calibration loading pauses while it is connected
        (see :meth:`_madvr_connection_callback`).

        Args:
            show_error (Callable[[str], object]): Shows an error message to
                the user, called on the GUI thread.
        """
        if not self.use_madhcnet:
            return
        try:
            self.madvr = madvr.MadTPG()
        except Exception as exception:
            print(exception)
            if str(exception) != lang.getstr("madvr.not_found"):
                show_error(str(exception))
        else:
            self.madvr.add_connection_callback(
                self._madvr_connection_callback, None, "madVR"
            )
            self.madvr.add_connection_callback(
                self._madvr_connection_callback, None, "madTPG"
            )
            self.madvr.listen()
            self.madvr.announce()

    def _init_gdi32(self) -> None | Exception:
        """Load gdi32 for direct video card gamma ramp access (Windows only).

        Sets ``self.gdi32`` to the loaded library, or to None on failure.
        The calibration-loading logic (``apply_profiles``,
        ``_check_display_conf``) relies on it.

        Returns:
            None | Exception: The exception if gdi32 couldn't be loaded.
        """
        try:
            self.gdi32 = ctypes.windll.gdi32
            self.gdi32.GetDeviceGammaRamp.restype = ctypes.c_bool
            self.gdi32.SetDeviceGammaRamp.restype = ctypes.c_bool
        except Exception as exception:
            self.gdi32 = None
            print(exception)
            return exception
        return None

    def apply_profiles(
        self, event: object = None, index: None | int = None
    ) -> None | list[str]:
        """Apply profiles to the displays.

        Args:
            event (object): The event that triggered the
                profile application.
            index (None | int, optional): The index of the display to apply the
                profile to. If None, applies to all displays.

        Returns:
            None | list[str]: A list of errors if any, None otherwise.
        """
        from DisplayCAL.util_os import dlopen, which
        from DisplayCAL.worker import Worker, get_argyll_util

        if self._tray_active:
            self.lock.acquire()

        worker = Worker()

        errors = []

        if sys.platform == "win32":
            separator = "-"
        else:
            separator = "="
        print(separator * 80)
        print(lang.getstr("calibration.loading_from_display_profile"))

        # dispwin sets the _ICC_PROFILE(_n) root window atom, per-output xrandr
        # _ICC_PROFILE property (if xrandr is working) and loads the vcgt for the
        # requested screen (ucmm backend using color.jcnf), and has to be called
        # multiple times to setup multiple screens.
        #
        # If there is no profile configured in ucmm for the requested screen (or
        # ucmm support has been removed, like in the Argyll CMS versions shipped by
        # recent Fedora releases), it falls back to a possibly existing per-output
        # xrandr _ICC_PROFILE property (if xrandr is working) or _ICC_PROFILE(_n)
        # root window atom.
        dispwin = get_argyll_util("dispwin")
        if dispwin:
            # Always enumerate so that worker.displays is populated, even when
            # applying to a single display by index (e.g. from the macOS
            # VideoLUT watch). Without this the per-display loop below would
            # have nothing to iterate over for an indexed call.
            worker.enumerate_displays_and_ports(
                silent=True,
                check_lut_access=False,
                enumerate_ports=False,
                include_network_devices=False,
            )
            if index is None:
                self.monitors = []
                if sys.platform == "win32" and worker.displays:
                    self._enumerate_monitors()
        elif index is None:
            errors.append(lang.getstr("argyll.util.not_found", "dispwin"))

        if sys.platform != "win32":
            # gcm-apply sets the _ICC_PROFILE root window atom for the first screen,
            # per-output xrandr _ICC_PROFILE properties (if xrandr is working) and
            # loads the vcgt for all configured screens (device-profiles.conf)
            # NOTE: gcm-apply is no longer part of GNOME Color Manager since the
            # introduction of colord as it's no longer needed
            gcm_apply = which("gcm-apply")
            if gcm_apply:
                worker.exec_cmd(
                    gcm_apply, capture_output=True, skip_scripts=True, silent=False
                )

            # oyranos-monitor sets _ICC_PROFILE(_n) root window atoms (oyranos
            # db backend) and loads the vcgt for all configured screens when
            # xcalib is installed
            oyranos_monitor = which("oyranos-monitor")
            xcalib = which("xcalib")

        argyll_use_colord = os.getenv("ARGYLL_USE_COLORD") and dlopen(
            "libcolordcompat.so"
        )

        results = []
        for i, display in enumerate(
            [
                display.replace("[PRIMARY]", lang.getstr("display.primary"))
                for display in worker.displays
            ]
        ):
            if config.is_virtual_display(i) or (index is not None and i != index):
                continue
            # Load profile and set vcgt
            if sys.platform != "win32" and oyranos_monitor:
                display_conf_oy_compat = worker.check_display_conf_oy_compat(i + 1)
                if display_conf_oy_compat:
                    worker.exec_cmd(
                        oyranos_monitor,
                        [
                            "-x",
                            str(worker.display_rects[i][0]),
                            "-y",
                            str(worker.display_rects[i][1]),
                        ],
                        capture_output=True,
                        skip_scripts=True,
                        silent=False,
                    )
            if dispwin:
                if not argyll_use_colord:
                    # Deal with colord ourself
                    profile_arg = worker.get_dispwin_display_profile_argument(i)
                else:
                    # Argyll deals with colord directly
                    profile_arg = "-L"
                if (
                    sys.platform == "win32"
                    or not oyranos_monitor
                    or not display_conf_oy_compat
                    or not xcalib
                    or profile_arg == "-L"
                ):
                    # Only need to run dispwin if under Windows, or if nothing else
                    # has already taken care of display profile and vcgt loading
                    # (e.g. oyranos-monitor with xcalib, or colord)
                    #
                    # On macOS the OS (WindowServer) may intermittently clobber
                    # the VideoLUT to all-black right after loading it, turning
                    # the display black (issue #694). We therefore verify that
                    # the calibration was actually loaded and re-try the load a
                    # few times if it wasn't. Verification is also done on other
                    # platforms when explicitly enabled.
                    verify_load = (
                        sys.platform == "darwin"
                        or config.getcfg("profile_loader.verify_calibration")
                        or "--verify" in sys.argv[1:]
                    ) and profile_arg != "-L"
                    max_attempts = max(
                        1, int(config.getcfg("profile_loader.load_retries"))
                    )
                    load_error = None
                    for attempt in range(max_attempts):
                        if worker.exec_cmd(
                            dispwin,
                            ["-v", f"-d{i + 1:d}", profile_arg],
                            capture_output=True,
                            skip_scripts=True,
                            silent=False,
                        ):
                            errortxt = ""
                        else:
                            errortxt = "\n".join(worker.errors).strip()
                        if errortxt and (
                            (
                                "using linear" not in errortxt
                                and "assuming linear" not in errortxt
                            )
                            or len(errortxt.split("\n")) > 1
                        ):
                            if (
                                "Failed to get the displays current ICC profile"
                                in errortxt
                            ):
                                # Maybe just not configured
                                load_error = "skip"
                                break
                            if (
                                sys.platform == "win32"
                                or "Failed to set VideoLUT" in errortxt
                                or "We don't have access to the VideoLUT" in errortxt
                            ):
                                errstr = lang.getstr("calibration.load_error")
                            else:
                                errstr = lang.getstr("profile.load_error")
                            load_error = f"{display}: {errstr}"
                            break
                        # The load command itself succeeded. Verify the
                        # calibration is actually loaded in the VideoLUT and
                        # re-try the load if it was clobbered (macOS black
                        # screen), see issue #694.
                        if not verify_load:
                            break
                        if not worker.calibration_is_clobbered(dispwin, i, profile_arg):
                            # Loaded OK (or could not be determined)
                            break
                        if attempt + 1 < max_attempts:
                            # Give the OS a moment to settle, then re-load
                            print(
                                f"VideoLUT for {display} not loaded "
                                f"(attempt {attempt + 1:d}/{max_attempts:d}), "
                                "re-loading calibration"
                            )
                            time.sleep(0.5)
                            continue
                        load_error = ": ".join(
                            [display, lang.getstr("calibration.load_error")]
                        )
                    if load_error == "skip":
                        continue
                    if load_error:
                        errors.append(load_error)
                        continue
                    results.append(display)

        if self._tray_active:
            self.lock.release()
            if event:
                self.notify(results, errors)

        return errors

    def _clobbered_displays(self, worker: Worker, dispwin: str) -> list[int]:
        """Return indices of displays whose VideoLUT looks clobbered (black).

        Reads each display's VideoLUT directly via CoreGraphics rather than
        running ``dispwin -V``. Spawning any dispwin subprocess - even a
        read-only verify - can itself trigger macOS to clobber a *different*
        display's VideoLUT (issue #824), since Argyll's dispwin always
        restores its own captured baseline gamma table on exit, and it is
        that restore-then-exit sequence that the OS mishandles. See
        :func:`DisplayCAL.worker.get_macos_videolut_maxima`.

        Args:
            worker (Worker): Worker with an up-to-date ``displays`` list.
            dispwin (str): Path to the dispwin executable. Unused now, kept
                for interface stability with callers/tests.

        Returns:
            list[int]: Zero-based indices of clobbered displays.
        """
        from DisplayCAL.worker import get_macos_videolut_maxima

        threshold = float(
            config.getcfg("profile_loader.macos_videolut_black_threshold")
        )
        maxima = get_macos_videolut_maxima()
        clobbered = []
        for i in range(len(worker.displays)):
            if config.is_virtual_display(i):
                continue
            if i >= len(maxima):
                continue
            maximum = maxima[i]
            if maximum is not None and maximum < threshold:
                clobbered.append(i)
        return clobbered

    def _reload_clobbered_displays(
        self,
        worker: Worker,
        dispwin: str,
        max_passes: None | int = None,
        settle: float = 0.5,
    ) -> bool:
        """Reload calibration for every clobbered display, all in one process.

        Re-loads every clobbered display's calibration
        (see :func:`DisplayCAL.worker.reload_macos_calibration`),
        back-to-back from this single still-running process. Re-loading one
        display's calibration by running (and exiting) a dispwin process is
        exactly the event that triggers macOS to clobber a *different*
        display's VideoLUT (issue #694/#824's root cause): macOS mishandles
        the cleanup of a just-exited process's transient VideoLUT claim.
        Reloading every clobbered display from a single process that never
        exits between them avoids that OS bug entirely, confirmed
        experimentally on real multi-display hardware - so a single pass is
        expected to converge immediately. The pass loop remains as a safety
        net in case a display's VideoLUT is disturbed again mid-reload (e.g.
        by an unrelated display reconfiguration).

        Args:
            worker (Worker): Worker with an up-to-date ``displays`` list.
            dispwin (str): Path to the dispwin executable. Unused now, kept
                for interface stability with callers/tests.
            max_passes (None | int): Maximum number of scan/reload passes.
                Defaults to ``profile_loader.macos_reapply_watch_max_passes``.
            settle (float): Seconds to wait between passes.

        Returns:
            bool: True if every display verified clean before the pass budget
                ran out, False if some display was still clobbered when it
                gave up.
        """
        from DisplayCAL.worker import reload_macos_calibration

        if max_passes is None:
            max_passes = int(
                config.getcfg("profile_loader.macos_reapply_watch_max_passes")
            )
        for _ in range(max(1, max_passes)):
            if self._shutdown:
                return True
            clobbered = self._clobbered_displays(worker, dispwin)
            if not clobbered:
                return True
            print(
                "VideoLUT for display(s) "
                f"{', '.join(str(i + 1) for i in clobbered)} was clobbered - "
                "re-loading calibration"
            )
            reload_macos_calibration(clobbered, log=print)
            if self._shutdown:
                return True
            time.sleep(settle)
        print(
            "Some displays' VideoLUTs are still clobbered after "
            f"{max_passes:d} re-load passes - will retry on the next watch tick"
        )
        return False

    def _notify_macos_watch_unstable(self) -> None:
        """Warn the user that automatic VideoLUT recovery is not converging.

        Some multi-display Macs exhibit a deterministic oscillation where
        reloading one display's calibration always clobbers another display's
        VideoLUT and vice-versa (issue #824): no amount of retrying can ever
        converge that case, since the last reload always evicts the previous
        one. Rather than keep hammering dispwin (and the displays) forever,
        this surfaces a one-time notification recommending a sleep/wake
        cycle, which reloads calibration through the OS's normal path
        (rather than Argyll's) and has been confirmed to recover cleanly.
        """
        message = (
            f"{APPNAME} could not automatically stabilize your displays' "
            "calibration. Try putting your Mac to sleep and waking it "
            "(or closing and re-opening the lid) to recover."
        )
        print(f"{APPNAME}: {message}")
        try:
            osascript(f'display notification "{message}" with title "{APPNAME}"')
        except Exception as exception:
            print(exception)

    def _macos_watch(self) -> None:
        """Keep re-loading calibration on macOS if the VideoLUT gets clobbered.

        macOS (WindowServer) intermittently resets the VideoLUT of a display to
        all-black some time after the calibration was loaded, turning the
        display black (issue #694). Unlike Windows, macOS has no persistent
        calibration loader by default, so this keeps the apply-profiles process
        running and periodically verifies that each display's calibration is
        still loaded, re-applying it for any display where it isn't.

        On some multi-display setups, a display's own reload deterministically
        clobbers another display's VideoLUT (issue #824), so recovery can fail
        to converge no matter how many times it's retried within a tick. After
        several consecutive ticks without converging, this backs off - stops
        touching the displays for a while and shows a one-time notification -
        instead of endlessly re-triggering the flicker.

        This blocks until ``self._shutdown`` is set, keeping the process alive.
        """
        from DisplayCAL.worker import Worker, get_argyll_util

        dispwin = get_argyll_util("dispwin")
        if not dispwin:
            return
        interval = max(
            1, int(config.getcfg("profile_loader.macos_reapply_watch_interval"))
        )
        unstable_threshold = max(
            1,
            int(config.getcfg("profile_loader.macos_reapply_watch_unstable_threshold")),
        )
        backoff_seconds = max(
            0,
            int(config.getcfg("profile_loader.macos_reapply_watch_backoff_seconds")),
        )
        unstable_ticks = 0
        backoff_until = 0.0
        worker = Worker()
        debug_print("Starting macOS VideoLUT watch (issue #694 mitigation)")
        while not self._shutdown:
            # Sleep in short slices so shutdown is responsive
            for _ in range(interval * 2):
                if self._shutdown:
                    return
                time.sleep(0.5)
            # Don't touch the VideoLUT while DisplayCAL itself is calibrating or
            # profiling - it owns the VideoLUT during that time.
            if self._is_displaycal_running():
                continue
            if time.time() < backoff_until:
                # Recovery hasn't been converging - leave the displays alone
                # for the backoff window instead of continuing to flicker them.
                continue
            try:
                worker.enumerate_displays_and_ports(
                    silent=True,
                    check_lut_access=False,
                    enumerate_ports=False,
                    include_network_devices=False,
                )
            except Exception as exception:
                print(exception)
                continue
            if self._reload_clobbered_displays(worker, dispwin):
                unstable_ticks = 0
                continue
            unstable_ticks += 1
            if unstable_ticks >= unstable_threshold:
                self._notify_macos_watch_unstable()
                unstable_ticks = 0
                backoff_until = time.time() + backoff_seconds

    def notify(
        self,
        results: list,
        errors: list,
        sticky: bool = False,
        show_notification: bool = False,
    ) -> None:
        """Notify the user about the results of profile application.

        May be called from any thread.

        Args:
            results (list): List of successful profile applications.
            errors (list): List of errors encountered during profile application.
            sticky (bool, optional): Whether the notification should be sticky.
                Defaults to False.
            show_notification (bool, optional): Whether to show the notification.
                Defaults to False.
        """
        raise NotImplementedError

    def apply_profiles_and_warn_on_error(
        self, event: object = None, index: None | int = None
    ) -> None | list:
        """Apply profiles and show a warning dialog if there are errors.

        Args:
            event (object, optional): Truthy if triggered by the user.
            index (None | int, optional): The index of the monitor to apply
                profiles to. If None, applies to all monitors.

        Returns:
            None | list: The errors returned by :meth:`apply_profiles`.
        """
        raise NotImplementedError

    def elevate(self) -> bool:
        """Elevate the process to run as administrator.

        Returns:
            bool: True if the process was elevated, False otherwise.
        """
        if sys.getwindowsversion() < (6,):
            return False

        loader_args = []
        if os.path.basename(EXE).lower() not in ("python.exe", "pythonw.exe"):
            cmd = os.path.join(PYDIR, f"{APPNAME}-apply-profiles.exe")
        else:
            # cmd = os.path.join(exedir, "pythonw.exe")
            cmd = EXE
            pyw = os.path.normpath(
                os.path.join(PYDIR, "..", f"{APPNAME}-apply-profiles.pyw")
            )
            if os.path.exists(pyw):
                # Running from source or 0install
                # Check if this is a 0install implementation, in which
                # case we want to call 0launch with the appropriate
                # command
                if re.match(
                    r"sha\d+(?:new)?", os.path.basename(os.path.dirname(PYDIR))
                ):
                    cmd = which("0install-win.exe") or "0install-win.exe"
                    loader_args.extend(
                        [
                            "run",
                            "--batch",
                            "--no-wait",
                            "--offline",
                            "--command=run-apply-profiles",
                            f"http://{DOMAIN}/0install/{APPNAME}.xml",
                        ]
                    )
                else:
                    # Running from source
                    loader_args.append(pyw)
            else:
                # Regular install
                loader_args.append(
                    get_data_path("/".join(["scripts", f"{APPNAME}-apply-profiles"]))
                )

        loader_args.append("--profile-associations")
        print(f"cmd: {cmd}")
        print(f"loader_args: {loader_args}")
        try:
            run_as_admin(cmd, loader_args)
        except pywintypes.error as exception:
            if exception.args[0] != winerror.ERROR_CANCELLED:
                self._show_error_dialog(exception)
        else:
            self.shutdown()
            self._post_to_gui_thread_delayed(50, self.exit)
            return True
        return False

    def _show_error_dialog(self, exception: Exception) -> None:
        """Show an error to the user in a dialog.

        Args:
            exception (Exception): The error to show.
        """
        raise NotImplementedError

    def exit(self, event: object = None) -> None:
        """Exit the application.

        Args:
            event (object, optional): Not None if triggered by the user, who may
                then be asked to confirm. Defaults to None.
        """
        raise NotImplementedError

    def get_title(self) -> str:
        """Get the title of the application.

        Returns:
            str: The title of the application.
        """
        title = "{} {} {}".format(
            APPNAME,
            lang.getstr("profile_loader").title(),
            VERSION_STRING,
        )
        if "--force" in sys.argv[1:]:
            title += " ({})".format(lang.getstr("forced"))
        return title

    def get_notification_text(self) -> str:
        """Build the default status notification text.

        Reload count plus one "``display: profile desc``" line per monitor.

        Returns:
            str: The notification body text.
        """
        if "--force" not in sys.argv[1:] and calibration_management_isenabled():
            text = lang.getstr("calibration.load.handled_by_os") + "\n"
        else:
            text = ""
        if self._component_name:
            text += lang.getstr("app.detected", self._component_name) + "\n"
        text += lang.getstr("profile_loader.info", self.reload_count)
        for i, (display, _edid, _moninfo, device) in enumerate(self.monitors):
            devicekey = device.DeviceKey if device else None
            key = devicekey or str(i)
            (
                profile_key,
                mtime,
                desc,
            ) = self.profile_associations.get(key, (False, 0, ""))
            if profile_key is False:
                desc = lang.getstr("unknown")
            elif not profile_key:
                desc = lang.getstr("unassigned").lower()
            if self.setgammaramp_success.get(i) and self._reset_gamma_ramps:
                desc = f"{lang.getstr('linear').capitalize()} / {desc}"
            elif not self.setgammaramp_success.get(i) or not profile_key:
                desc = f"{lang.getstr('unknown')} / {desc}"
            display = display.replace("[PRIMARY]", lang.getstr("display.primary"))
            text += f"\n{display}: {desc}"
        return text

    def _can_fix_profile_associations(self) -> bool:
        """Check whether we can 'fix' profile associations or not.

        'Fixing' means we assign the profile of the actual active child device
        to the 1st child device so that applications using GetICMProfile get
        the correct profile (GetICMProfile always returns the profile of the
        1st child device irrespective if this device is active or not. This is
        a Windows bug).

        This only works if a child device is not attached to several adapters
        (which is something that can happen due to the inexplicable mess that
        is the Windows display enumeration API).

        Returns:
            bool: True if we can fix profile associations, False otherwise.
        """
        if not self.child_devices_count:
            for _display, _edid, moninfo, _device in self.monitors:
                child_devices = get_display_devices(moninfo["Device"])
                for child_device in child_devices:
                    if child_device.DeviceKey not in self.child_devices_count:
                        self.child_devices_count[child_device.DeviceKey] = 0
                    self.child_devices_count[child_device.DeviceKey] += 1
        return (
            bool(self.child_devices_count)
            and max(self.child_devices_count.values()) == 1
        )

    def _check_keep_running(self) -> bool:
        """Check if the application should keep running."""
        numwindows = len(self._enumerate_own_top_level_windows())
        if numwindows < self.numwindows:
            # One of our windows has been closed by an external event
            # (i.e. WM_CLOSE). This is a hint that something external is trying
            # to get us to exit. Comply by closing our main top-level window to
            # initiate clean shutdown.
            print("Window count", self.numwindows, "->", numwindows)
            return False
        self.numwindows = numwindows
        return True

    def _enumerate_own_top_level_windows(self) -> list:
        """List this process's own top-level UI windows.

        Used by :meth:`_check_keep_running` to notice when something external
        (e.g. a Windows session shutdown/logoff sending ``WM_CLOSE``) has
        closed one of our windows, as a hint that we should comply and exit.

        Returns:
            list: The window handles/objects currently considered "ours".
        """
        return self._enumerate_own_native_windows()

    def _enumerate_own_native_windows(self) -> list[str]:
        """List the window classes of the GUI thread's own native windows.

        Only the classes in :attr:`_OWN_WINDOW_CLASSES` (and madTools' message
        windows) count. Safe to call from any thread: it asks Windows, not the
        UI toolkit.

        Returns:
            list[str]: One window class name per window.
        """
        windows = []
        with contextlib.suppress(pywintypes.error):
            win32gui.EnumThreadWindows(
                self._tid, self._enumerate_own_windows_callback, windows
            )
        return windows

    #: Window classes counted by :meth:`_enumerate_own_native_windows`
    _OWN_WINDOW_CLASSES: tuple[str, ...] = ("madHcNetQueueWindow",)

    def _enumerate_own_windows_callback(self, hwnd: int, windowlist: list) -> None:
        """Callback for enumerating own windows.

        Args:
            hwnd (int): The handle of the window.
            windowlist (list): The list to append the window class names to.
        """
        cls = win32gui.GetClassName(hwnd)
        if cls in self._OWN_WINDOW_CLASSES or cls.startswith(
            "madToolsMsgHandlerWindow"
        ):
            windowlist.append(cls)

    def _display_changed(self, event: object = None) -> None:
        """Handle a display changed event.

        Args:
            event (object): The event that triggered the display change.
        """
        threading.Thread(
            target=self._process_display_changed, name="ProcessDisplayChangedEvent"
        ).start()

    def _process_display_changed(self) -> None:
        """Process a display changed event."""
        # Allow Windows display subsystem and GPU driver to settle
        # (DPCD negotiation, EDID handshaking) after hot-plug / monitor power-on.
        time.sleep(0.5)
        if self.lock.locked():
            print("ProcessDisplayChangedEvent: Waiting to acquire lock...")
        with self.lock:
            print("ProcessDisplayChangedEvent: Acquired lock")
            self._display_changed_event = True
            self._unresolved_display_retries = 0
            self._next = True
            if getattr(self, "profile_associations_dlg", None):
                self._post_to_gui_thread_delayed(
                    1000,
                    lambda: (
                        self.profile_associations_dlg
                        and self.profile_associations_dlg.update(True)
                    ),
                )
            if getattr(self, "fix_profile_associations_dlg", None):
                self._post_to_gui_thread_delayed(
                    1000,
                    lambda: (
                        self.fix_profile_associations_dlg
                        and self.fix_profile_associations_dlg.update(True)
                    ),
                )
            print("ProcessDisplayChangedEvent: Releasing lock")

    def _check_display_changed(
        self,
        first_run: bool = False,
        dry_run: bool = False,
    ) -> bool:
        """Check if the display configuration has changed.

        Args:
            first_run (bool, optional): Whether this is the first run of the
                application. Defaults to False.
            dry_run (bool, optional): If True, do not update internal state,
                just check if display configuration has changed. Defaults to False.

        Returns:
            bool: True if the display configuration has changed, False otherwise.
        """
        # Check registry if display configuration changed (e.g. if a display
        # was added/removed, and not just the resolution changed)
        has_unresolved_device = any(
            device is None
            for _display, _edid, _moninfo, device in getattr(self, "monitors", [])
        )
        retry_unresolved = (
            has_unresolved_device
            and getattr(self, "_unresolved_display_retries", 0)
            < self.UNRESOLVED_DISPLAY_RETRIES
        )
        if not (first_run or self._display_changed_event or retry_unresolved):
            # Not first run and no prior display changed event
            return False
        if not dry_run:
            if first_run or self._display_changed_event:
                self._unresolved_display_retries = 0
            elif retry_unresolved:
                self._unresolved_display_retries += 1
        has_display_changed = False
        ts = time.time()
        key_name = r"SYSTEM\CurrentControlSet\Control\GraphicsDrivers\Configuration"
        try:
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_name)
            numsubkeys, numvalues, mtime = winreg.QueryInfoKey(key)
        except OSError as exception:
            # Windows XP or Win10 >= 1903 if not running elevated
            if exception.args[0] != errno.ENOENT or sys.getwindowsversion() >= (6,):
                warnings.warn(
                    rf"Registry access failed: {exception}: HKLM\{key_name}",
                    Warning,
                    stacklevel=2,
                )
            key = None
            numsubkeys = 0
            # get_active_display_devices takes around 3-10ms in contrast to
            # querying registry which takes 1-3ms
            if (
                not self._active_displays
                or self._active_displays != get_active_display_devices("DeviceKey")
            ):
                has_display_changed = True
        for i in range(numsubkeys):
            try:
                subkey_name = winreg.EnumKey(key, i)
                subkey = winreg.OpenKey(key, subkey_name)
            except OSError as exception:
                warnings.warn(
                    f"Registry access failed: {exception}: "
                    rf"HKLM\{key_name}\{subkey_name}",
                    Warning,
                    stacklevel=2,
                )
                continue
            value_name = "SetId"
            try:
                display = winreg.QueryValueEx(subkey, "SetId")[0]
                value_name = "Timestamp"
                # winreg.QueryValuesEx will directly return the int value,
                # so no need to convert the binary data as in Python2
                timestamp = winreg.QueryValueEx(subkey, "Timestamp")[0]
            except OSError as exception:
                warnings.warn(
                    f"Registry access failed: {exception}: {value_name} "
                    rf"(HKLM\{key_name}\{subkey_name})",
                    Warning,
                    stacklevel=2,
                )
                continue
            if timestamp > self._current_timestamp:
                if display != self._current_display:
                    has_display_changed = True
                if not dry_run:
                    self._current_display = display
                    self._current_timestamp = timestamp
            winreg.CloseKey(subkey)
        if key:
            winreg.CloseKey(key)
        print(
            "Display configuration change detection took {:.6f} ms".format(  # noqa: UP032
                (time.time() - ts) * 1000.0
            )
        )
        if not dry_run:
            # Display conf or resolution change
            self._enumerate_monitors()
            if not any(
                device is None
                for _display, _edid, _moninfo, device in getattr(self, "monitors", [])
            ):
                self._unresolved_display_retries = 0
                if retry_unresolved:
                    has_display_changed = True
        if has_display_changed:
            # First run or display conf change, not just resolution
            if not (first_run or dry_run):
                print(lang.getstr("display_detected"))
            if not dry_run and getcfg("profile_loader.fix_profile_associations"):
                # Work-around long-standing bug in applications
                # querying the monitor profile not making sure
                # to use the active display (this affects Windows
                # itself as well) when only one display is
                # active in a multi-monitor setup.
                if not first_run:
                    self._reset_display_profile_associations()
                self._set_display_profiles()
            if not (first_run or dry_run) and self._is_displaycal_running():
                # Normally calibration loading is disabled while
                # DisplayCAL is running. Override this when the
                # display has changed
                self._manual_restore = getcfg("profile.load_on_login") and 2
        if not dry_run:
            self._has_display_changed = has_display_changed
            self._display_changed_event = False
        return has_display_changed

    def _check_display_conf_wrapper(self) -> None:
        try:
            self._check_display_conf()
        except Exception as exception:
            if self.lock.locked():
                self.lock.release()
            self._post_to_gui_thread(self._handle_fatal_error, exception)

    def _handle_fatal_error(self, exception: Exception) -> None:
        handle_error(exception)
        self._post_to_gui_thread(self.exit)

    def _check_display_conf(self) -> None:
        """Thread to monitor display configuration changes."""
        self._current_display = None
        self._current_timestamp = 0
        self._next = False
        first_run = True
        apply_profiles = self._should_apply_profiles()
        displaycal_running = False
        previous_hwnds_pids = self._hwnds_pids
        while self and self.monitoring:
            result = None
            results = []
            errors = []
            idle = True
            locked = self.lock.locked()
            if locked:
                print(
                    "DisplayConfigurationMonitoringThread: Waiting to acquire lock..."
                )
            lock_acquired = self.lock.acquire()
            if lock_acquired:
                print("DisplayConfigurationMonitoringThread: Acquired lock")
            # Check if display configuration changed
            self._check_display_changed(first_run)
            self._process_deferred_profile_associations()
            profile_associations_changed, apply_profiles, idle, result = (
                self._check_profile_associations(
                    first_run, idle, previous_hwnds_pids, result, results, errors
                )
            )
            if self._next:
                # We only arrive here if a change in profile associations was
                # detected and we exited the loop early
                if locked:
                    print("DisplayConfigurationMonitoringThread: Releasing lock")
                self.lock.release()
                if locked:
                    print("DisplayConfigurationMonitoringThread: Released lock")
                continue
            previous_hwnds_pids = self._hwnds_pids
            timestamp = time.time()
            localtime = list(time.localtime(self._timestamp))
            localtime[3:6] = 23, 59, 59
            midnight = time.mktime(tuple(localtime)) + 1
            if timestamp >= midnight:
                self.reload_count = 0
                self._timestamp = timestamp
            displaycal_running = self._handle_profile_updates(
                first_run,
                apply_profiles,
                displaycal_running,
                results,
                errors,
                idle,
                profile_associations_changed,
            )
            if apply_profiles and not idle:
                self._post_to_gui_thread(self._animate_busy_icon)
            self.__apply_profiles = apply_profiles
            first_run = False
            if profile_associations_changed and not self._has_display_changed:
                if getattr(self, "profile_associations_dlg", None):
                    self._post_to_gui_thread(
                        lambda: (
                            self.profile_associations_dlg
                            and self.profile_associations_dlg.update_profiles()
                        )
                    )
                if getattr(self, "fix_profile_associations_dlg", None):
                    self._post_to_gui_thread(
                        lambda: (
                            self.fix_profile_associations_dlg
                            and self.fix_profile_associations_dlg.update()
                        )
                    )
            if result:
                self._has_display_changed = False
            self._manual_restore = False
            self._skip = False
            if locked:
                print("DisplayConfigurationMonitoringThread: Releasing lock")
            self.lock.release()
            if locked:
                print("DisplayConfigurationMonitoringThread: Released lock")
            if "--oneshot" in sys.argv[1:]:
                self._post_to_gui_thread(self.exit)
                break
            if "--profile-associations" in sys.argv[1:]:
                sys.argv.remove("--profile-associations")
                self._post_to_gui_thread(self._set_profile_associations, None)
            # Wait three seconds
            timeout = 0
            while (
                self
                and self.monitoring
                and timeout < 3
                and not self._manual_restore
                and not self._next
            ):
                if round(timeout * 100) % 25 == 0 and not self._check_keep_running():
                    self.monitoring = False
                    self._post_to_gui_thread(self._request_forced_shutdown)
                    break
                time.sleep(0.1)
                timeout += 0.1
        print("Display configuration monitoring thread finished")
        self.shutdown()

    def _log_profile_selection(
        self, display_desc: str, key: str, devicekey: str
    ) -> None:
        """Log how the profile of a display was picked, if that changed.

        Logs the Advanced Color (ACM/HDR) state of the display and which
        association list the profile was taken from, so ACM and HDR related
        reports can be diagnosed from the log (issue #1149). Only logs on the
        first check after (re)enumerating the displays and when the selection
        changes, not on every poll.

        Args:
            display_desc (str): The display description.
            key (str): The profile association key of the display.
            devicekey (str): The device key of the display.
        """
        selection = get_last_display_profile_selection(devicekey)
        if selection is None or self._profile_selections.get(key) == selection:
            return
        self._profile_selections[key] = selection
        for line in selection.describe():
            print(f"{display_desc}: {line}")

    def _check_profile_associations(
        self,
        first_run: bool,
        idle: bool,
        previous_hwnds_pids: dict,
        result: None | bool,
        results: list[str],
        errors: list[str],
    ) -> tuple[int, bool, bool, None | bool]:
        """Check profile associations and apply profiles if necessary.

        Args:
            first_run (bool): Whether this is the first run of the application.
            idle (bool): Whether the system is idle.
            previous_hwnds_pids (dict): Previous window handles and process IDs.
            result (None | bool): Result of the last profile application.
            results (list[str]): List to store results of profile applications.
            errors (list[str]): List to store errors encountered during profile
                applications.

        Returns:
            tuple[int, bool, bool, None | bool]: A tuple containing:
                - profile_associations_changed (int): Number of changed profile
                  associations.
                - apply_profiles (bool): Whether to apply profiles.
                - idle (bool): Whether the system is idle.
                - result (None | bool): Result of the last profile application.
        """
        # Check profile associations
        profile_associations_changed = 0
        apply_profiles = self._should_apply_profiles()
        for i, (display, _edid, moninfo, device) in enumerate(self.monitors):
            display_desc = display.replace("[PRIMARY]", lang.getstr("display.primary"))
            devicekey = device.DeviceKey if device else None
            key = devicekey or str(i)
            self._current_display_key = key
            exception = None
            profile_path = profile_name = None
            try:
                profile_path = get_display_profile(
                    i, path_only=True, devicekey=devicekey
                )
            except IndexError:
                debug_print(f"Display {key} ({display}) no longer present?")
                self._next = False
                break
            except Exception as exception:
                if (
                    exception.args[0] != errno.ENOENT
                    and exception.args != self._last_exception_args
                ) or DEBUG:
                    self._last_exception_args = exception.args
                    print(
                        f"Could not get display profile for display {key} ({display}):",
                        exception,
                    )
                if exception.args[0] == errno.ENOENT:
                    # Unassigned - don't show error icon
                    self.setgammaramp_success[i] = True
                    exception = None
                else:
                    self.setgammaramp_success[i] = None
            else:
                if profile_path:
                    profile_name = os.path.basename(profile_path)
                if devicekey:
                    self._log_profile_selection(display_desc, key, devicekey)
            profile_key = str(profile_name or exception or "")
            association = self.profile_associations.get(key, (False, 0, ""))
            if (
                getcfg("profile_loader.fix_profile_associations")
                and not first_run
                and not self._has_display_changed
                and not self._next
                and association[0] != profile_key
            ):
                # At this point we do not yet know if only the profile
                # association has changed or the display configuration.
                # One second delay to allow display configuration
                # to settle
                if not self._check_display_changed(dry_run=True):
                    debug_print("Delay 1s")
                    timeout = 0
                    while (
                        self
                        and self.monitoring
                        and timeout < 1
                        and self._manual_restore != 2
                        and not self._next
                    ):
                        time.sleep(0.1)
                        timeout += 0.1
                    self._next = True
                break
            mtime = (
                os.stat(profile_path).st_mtime
                if (profile_path and os.path.isfile(profile_path))
                else 0
            )
            profile_association_changed = False
            profile_associations_changed, profile_association_changed, desc = (
                self._update_profile_associations(
                    display,
                    first_run,
                    i,
                    moninfo,
                    key,
                    exception,
                    profile_name,
                    profile_key,
                    association,
                    mtime,
                    profile_association_changed,
                    profile_associations_changed,
                )
            )
            # Check video card gamma table and (re)load calibration if
            # necessary
            if not self.gdi32 or not (profile_name or self._reset_gamma_ramps):
                continue
            recheck = False
            apply_profiles, recheck, vcgt_ramp, vcgt_ramp_hack, vcgt_values = (
                self._generate_and_apply_profiles(
                    recheck,
                    results,
                    errors,
                    i,
                    display_desc,
                    key,
                    profile_name,
                    profile_association_changed,
                    desc,
                )
            )
            if (
                not apply_profiles
                and self.__other_component[1] != "madHcNetQueueWindow"
            ):
                # Important: Do not break here because we still want to
                # detect changed profile associations
                continue
            hwnds_pids_changed = self._track_process_changes(previous_hwnds_pids)
            idle = (
                (
                    not hwnds_pids_changed
                    and not self._manual_restore
                    and not profile_association_changed
                )
                if idle
                else idle
            )
            idle, do_continue = self._check_gamma_ramp_status(
                display,
                idle,
                i,
                moninfo,
                display_desc,
                key,
                profile_association_changed,
                apply_profiles,
                vcgt_values,
                hwnds_pids_changed,
            )
            if do_continue:
                continue
            is_buggy_video_driver = self._is_buggy_video_driver(moninfo)
            if recheck:
                # Try and prevent race condition with madVR
                # launching and resetting video card gamma table
                apply_profiles = self._should_apply_profiles()
            if not apply_profiles or idle:
                # Important: Do not break here because we still want to
                # detect changed profile associations
                continue
            self._log_profile_association_changes(
                profile_associations_changed,
                profile_association_changed,
                apply_profiles,
            )
            # Now actually reload or reset calibration
            self._reload_or_reset_calibration(
                display,
                display_desc,
                profile_association_changed,
                desc,
                hwnds_pids_changed,
            )
            try:
                hdc = win32gui.CreateDC(moninfo["Device"], None, None)
            except Exception as exception:
                if exception.args != self._last_exception_args or DEBUG:
                    self._last_exception_args = exception.args
                    print(
                        "Couldn't create DC for",
                        moninfo["Device"],
                        f"({display})",
                    )
                continue
            result = self._set_device_gamma_ramp(
                i, key, vcgt_ramp, vcgt_ramp_hack, is_buggy_video_driver, hdc
            )
            self._report_calibration_status(
                results,
                errors,
                display_desc,
                profile_association_changed,
                desc,
                hwnds_pids_changed,
                result,
            )
        else:
            # We only arrive here if the loop was completed
            self._next = False
        return profile_associations_changed, apply_profiles, idle, result

    def _generate_and_apply_profiles(
        self,
        recheck: bool,
        results: list[str],
        errors: list[str],
        i: int,
        display_desc: str,
        key: str,
        profile_name: str,
        profile_association_changed: bool,
        desc: str,
    ) -> tuple[
        bool,
        bool,
        ctypes.c_ushort_Array_256_Array_3,
        ctypes.c_ushort_Array_256_Array_3,
        list[tuple[int, int, int]],
    ]:
        """Generate and apply profiles.

        Args:
            recheck (bool): Whether to recheck the gamma ramp.
            results (list[str]): The list of results.
            errors (list[str]): The list of errors.
            i (int): The display index.
            display_desc (str): The description of the display.
            key (str): The profile association key.
            profile_name (str): The profile name.
            profile_association_changed (bool): Whether the profile association
                has changed.
            desc (str): The description of the profile.

        Returns:
            tuple[
                bool,
                bool,
                ctypes.c_ushort_Array_256_Array_3,
                ctypes.c_ushort_Array_256_Array_3,
                list[tuple[int, int, int]]
            ]: A tuple containing whether to apply profiles, whether to recheck,
                the VCGT ramp, the VCGT ramp hack, and the VCGT values.
        """
        apply_profiles = self._should_apply_profiles()
        recheck, vcgt_ramp, vcgt_ramp_hack, vcgt_values = self._generate_gamma_ramp(
            recheck,
            results,
            errors,
            display_desc,
            key,
            profile_name,
            profile_association_changed,
            desc,
        )
        if self._skip:
            self.setgammaramp_success[i] = True
        return apply_profiles, recheck, vcgt_ramp, vcgt_ramp_hack, vcgt_values

    def _log_profile_association_changes(
        self,
        profile_associations_changed: int,
        profile_association_changed: bool,
        apply_profiles: bool,
    ) -> None:
        """Log profile association changes for debugging.

        Args:
            profile_associations_changed (int): The number of profile
                associations changed.
            profile_association_changed (bool): Whether the profile association
                has changed.
            apply_profiles (bool): Whether to apply profiles.
        """
        if self._manual_restore:
            debug_print("Manual restore flag:", self._manual_restore)
        if profile_association_changed:
            debug_print(
                "Number of profile associations changed:",
                profile_associations_changed,
            )
        if apply_profiles:
            debug_print("Apply profiles:", apply_profiles)

    def _set_device_gamma_ramp(
        self,
        i: int,
        key: str,
        vcgt_ramp: ctypes.c_ushort_Array_256_Array_3,
        vcgt_ramp_hack: ctypes.c_ushort_Array_256_Array_3,
        is_buggy_video_driver: bool,
        hdc: int,
    ) -> None | bool | Exception:
        """Set the device gamma ramp.

        Args:
            i (int): The display index.
            key (str): The profile association key.
            vcgt_ramp (ctypes.c_ushort_Array_256_Array_3): The VCGT ramp.
            vcgt_ramp_hack (ctypes.c_ushort_Array_256_Array_3): The VCGT ramp
                hack for buggy video drivers.
            is_buggy_video_driver (bool): Whether the video driver is buggy.
            hdc (int): The device context handle.

        Returns:
            None | bool | Exception: The result of setting the device gamma
                ramp.
        """
        try:
            if is_buggy_video_driver:
                result = self.gdi32.SetDeviceGammaRamp(hdc, vcgt_ramp_hack)
            result = self.gdi32.SetDeviceGammaRamp(hdc, vcgt_ramp)
        except Exception as exception:
            result = exception
        finally:
            win32gui.DeleteDC(hdc)
        self.setgammaramp_success[i] = (
            result
            and not isinstance(result, Exception)
            and (self._reset_gamma_ramps or bool(self.profiles.get(key)))
        )

        return result

    def _report_calibration_status(
        self,
        results: list[str],
        errors: list[str],
        display_desc: str,
        profile_association_changed: bool,
        desc: str,
        hwnds_pids_changed: bool,
        result: None | bool | Exception,
    ) -> None:
        """Report the calibration status.

        Args:
            results (list[str]): The list of results.
            errors (list[str]): The list of errors.
            display_desc (str): The description of the display.
            profile_association_changed (bool): Whether the profile association
                has changed.
            desc (str): The description of the profile.
            hwnds_pids_changed (bool): Whether the HWNDs and PIDs have changed.
            result (None | bool | Exception): The result of setting the gamma
                ramp.
        """
        if (
            self._manual_restore
            or profile_association_changed
            or (not hwnds_pids_changed and getcfg("profile_loader.check_gamma_ramps"))
        ):
            if isinstance(result, Exception) or not result:
                if result:
                    print(result)
                print(lang.getstr("failure"))
            else:
                print(lang.getstr("success"))
        if self._manual_restore or (
            profile_association_changed
            and (isinstance(result, Exception) or not result)
        ):
            if isinstance(result, Exception) or not result:
                errstr = lang.getstr("calibration.load_error")
                errors.append(f"{display_desc}: {errstr}")
            else:
                text = display_desc + ": "
                if self._reset_gamma_ramps:
                    text += lang.getstr("linear").capitalize()
                else:
                    text += desc
                results.append(text)

    def _update_profile_associations(
        self,
        display: str,
        first_run: bool,
        i: int,
        moninfo: dict,
        key: str,
        exception: Exception,
        profile_name: str,
        profile_key: str,
        association: tuple[bool, float, str],
        mtime: float,
        profile_association_changed: bool,
        profile_associations_changed: int,
    ) -> tuple[int, bool, str]:
        """Update profile associations.

        Args:
            display (str): The display name.
            first_run (bool): Whether this is the first run.
            i (int): The display index.
            moninfo (dict): The monitor information.
            key (str): The profile association key.
            exception (Exception): The exception if any.
            profile_name (str): The profile name.
            profile_key (str): The profile key.
            association (tuple[bool, float, str]): The current association.
            mtime (float): The modification time of the profile.
            profile_association_changed (bool): Whether the profile association
                has changed.
            profile_associations_changed (int): The number of profile
                associations changed.

        Returns:
            tuple[int, bool, str]: The updated number of profile associations
                changed, whether the profile association changed, and the
                description.
        """
        if association[:2] == (profile_key, mtime):
            desc = association[2]
            return profile_associations_changed, profile_association_changed, desc

        if profile_name is None:
            desc = str(exception or "?")
        else:
            desc = get_profile_desc(profile_name)
        if not first_run:
            print("A profile change has been detected")
            print(display, "->", desc)
            device = get_active_display_device(moninfo["Device"])
            if device:
                display_edid = get_display_name_edid(device, moninfo, i)
                if self.monitoring:
                    self.devices2profiles[device.DeviceKey] = (
                        display_edid,
                        profile_name,
                        desc,
                    )
            if device:
                debug_print(
                    f"Monitor {moninfo['Device']} active display device name:",
                    device.DeviceName,
                )
                debug_print(
                    f"Monitor {moninfo['Device']} active display device string:",
                    device.DeviceString,
                )
                debug_print(
                    f"Monitor {moninfo['Device']} "
                    "active display device state flags: "
                    f"0x{device.StateFlags:x}"
                )
                debug_print(
                    f"Monitor {moninfo['Device']} active display device ID:",
                    device.DeviceID,
                )
                debug_print(
                    f"Monitor {moninfo['Device']} active display device key:",
                    device.DeviceKey,
                )
            else:
                debug_print(
                    f"WARNING: Monitor {moninfo['Device']} has no active display device"
                )
        self.profile_associations[key] = (profile_key, mtime, desc)
        self.profiles[key] = None
        self.ramps[key] = (None, None, None)
        self._profile_read_failures.pop(key, None)
        profile_association_changed = True
        profile_associations_changed += 1
        if not first_run and self._is_displaycal_running():
            # Normally calibration loading is disabled while
            # DisplayCAL is running. Override this when the
            # display has changed
            self._manual_restore = getcfg("profile.load_on_login") and 2

        return profile_associations_changed, profile_association_changed, desc

    def _generate_gamma_ramp(
        self,
        recheck: bool,
        results: list[str],
        errors: list[str],
        display_desc: str,
        key: str,
        profile_name: str,
        profile_association_changed: bool,
        desc: str,
    ) -> tuple[
        bool,
        ctypes.c_ushort_Array_256_Array_3,
        ctypes.c_ushort_Array_256_Array_3,
        tuple[list[float], list[float], list[float]],
    ]:
        """Generate the gamma ramp for the given profile.

        Args:
            recheck (bool): Whether to recheck the gamma ramp.
            results (list[str]): The list of results.
            errors (list[str]): The list of errors.
            display_desc (str): The description of the display.
            key (str): The key for the profile.
            profile_name (str): The name of the profile.
            profile_association_changed (bool): Whether the profile association
                has changed.
            desc (str): The description of the profile.

        Returns:
            tuple[
                bool,
                ctypes.c_ushort_Array_256_Array_3,
                ctypes.c_ushort_Array_256_Array_3,
                tuple[list[float], list[float], list[float]]
            ]: The recheck flag, the gamma ramp, the hack gamma ramp, and the
                VCGT values.
        """
        (vcgt_ramp, vcgt_ramp_hack, vcgt_values) = self._get_cached_gamma_ramp(key)
        recheck = False
        if vcgt_ramp:
            return recheck, vcgt_ramp, vcgt_ramp_hack, vcgt_values

        vcgt_values, profile = self._retrieve_profile_vcgt(key, profile_name)
        read_failed = not self._reset_gamma_ramps and profile is None
        failures = self._profile_read_failures[key][0] if read_failed else 0

        if read_failed and (self._manual_restore or profile_association_changed):
            errors.append(f"{display_desc}: {lang.getstr('profile.load_error')}")

        if len(vcgt_values[0]) != 256:
            # Hmm. Do we need to deal with this?
            # I've never seen table-based vcgt with != 256 entries
            if (
                not self._reset_gamma_ramps
                and (self._manual_restore or profile_association_changed)
                and profile is not None
                and profile.tags.get("vcgt")
            ):
                print(lang.getstr("calibration.loading_from_display_profile"))
                print(display_desc)
                print(
                    lang.getstr(
                        "vcgt.unknown_format",
                        os.path.basename(profile.filename),
                    )
                )
                print(lang.getstr("failure"))
                results.append(display_desc)
                errors.append(
                    lang.getstr(
                        "vcgt.unknown_format",
                        os.path.basename(profile.filename),
                    )
                )
                # Fall back to linear calibration
            tag_data = b"vcgt"
            tag_data += b"\0" * 4  # Reserved
            tag_data += b"\0\0\0\x01"  # Formula type
            for _channel in range(3):
                tag_data += b"\0\x01\0\0"  # Gamma 1.0
                tag_data += b"\0" * 4  # Min 0.0
                tag_data += b"\0\x01\0\0"  # Max 1.0
            vcgt = VideoCardGammaFormulaType(tag_data, "vcgt")
            vcgt_values = vcgt.get_values()[:3]
            self._log_linear_gamma_ramp(read_failed, failures, desc)
        else:
            print("Caching gamma ramps for profile", desc)
            # Convert vcgt to ushort_Array_256_Array_3
        vcgt_ramp = ((ctypes.c_ushort * 256) * 3)()
        vcgt_ramp_hack = ((ctypes.c_ushort * 256) * 3)()
        for j in range(len(vcgt_values[0])):
            for k in range(3):
                vcgt_value = vcgt_values[k][j][1]
                vcgt_ramp[k][j] = vcgt_value
                # Some video drivers won't reload gamma ramps if
                # the previously loaded calibration was the same.
                # Work-around by first loading a slightly changed
                # gamma ramp.
                if j == 0:
                    vcgt_value += 1
                vcgt_ramp_hack[k][j] = vcgt_value
        # A failed read must not turn the linear fallback into a cached
        # calibration right away. The file may become readable without its
        # association or modification time changing (e.g. after a sharing
        # violation). Only give up once it has kept failing.
        if not read_failed or failures >= self.PROFILE_READ_RETRIES:
            self.ramps[self._reset_gamma_ramps or key] = (
                vcgt_ramp,
                vcgt_ramp_hack,
                vcgt_values,
            )
        recheck = True
        return recheck, vcgt_ramp, vcgt_ramp_hack, vcgt_values

    def _log_linear_gamma_ramp(
        self, read_failed: bool, failures: int, desc: str
    ) -> None:
        """Log why a linear gamma ramp is used.

        Args:
            read_failed (bool): Whether reading the profile failed.
            failures (int): The number of consecutive failed reads.
            desc (str): The description of the profile.
        """
        if self._reset_gamma_ramps:
            print("Caching linear gamma ramps")
        elif read_failed and failures < self.PROFILE_READ_RETRIES:
            # Only log the first attempt, not every poll that retries it
            if failures == 1:
                print("Using temporary linear gamma ramps for profile", desc)
        elif read_failed:
            print("Caching linear gamma ramps for unreadable profile", desc)
        else:
            print("Caching implicit linear gamma ramps for profile", desc)

    def _get_cached_gamma_ramp(
        self, key: str
    ) -> tuple[
        None | ctypes.c_ushort_Array_256_Array_3,
        None | ctypes.c_ushort_Array_256_Array_3,
        None | tuple[list[float], list[float], list[float]],
    ]:
        """Return the cached gamma ramp for the given profile, if any.

        An explicit reload drops a linear fallback that was cached after
        repeated read failures, so that the profile is read again.

        Args:
            key (str): The key for the profile.

        Returns:
            tuple: The gamma ramp, the hack gamma ramp, and the VCGT values,
                or ``(None, None, None)`` if nothing is cached.
        """
        if (
            self._manual_restore
            and not self._reset_gamma_ramps
            and key in self._profile_read_failures
        ):
            del self._profile_read_failures[key]
            self.ramps[key] = (None, None, None)
        return self.ramps.get(self._reset_gamma_ramps or key, (None, None, None))

    def _retrieve_profile_vcgt(
        self,
        key: str,
        profile_name: str,
    ) -> tuple[tuple[list[float], list[float], list[float]], None | ICCProfile]:
        """Retrieve the VCGT values from the profile.

        Args:
            key (str): The key for the profile.
            profile_name (str): The name of the profile.
        """
        vcgt_values = ([], [], [])
        # in the pre-refactored code at this point the `profile` variable is
        # undefined, so we need to define it here to avoid UnboundLocalError.
        # and trust that it will be properly set later in the code.
        profile = None
        if self._reset_gamma_ramps:
            return vcgt_values, profile

        # Get display profile
        if not self.profiles.get(key):
            try:
                self.profiles[key] = ICCProfile(profile_name)
                if (
                    isinstance(
                        self.profiles[key].tags.get("MS00"),
                        WcsProfilesTagType,
                    )
                    and "vcgt" not in self.profiles[key].tags
                ):
                    self.profiles[key].tags["vcgt"] = (
                        self.profiles[key].tags["MS00"].get_vcgt()
                    )
                self.profiles[key].tags.get("vcgt")
            except Exception as exception:
                failures, last_exception = self._profile_read_failures.get(
                    key, (0, None)
                )
                # Don't repeat the same error on every poll
                if type(exception) is not type(last_exception) or (
                    exception.args != last_exception.args
                ):
                    print(exception)
                self._profile_read_failures[key] = (failures + 1, exception)
                self.profiles[key] = None
                return vcgt_values, None
            self._profile_read_failures.pop(key, None)
        profile = self.profiles[key]
        if isinstance(profile.tags.get("vcgt"), VideoCardGammaType):
            # Get display profile vcgt
            vcgt_values = profile.tags.vcgt.get_values()[:3]
            # Quantize to n bits
            # 8 bits can be encoded accurately in a 256-entry
            # 16 bit vcgt, but all other bitdepths need to be
            # quantized in such a way that the encoded 16-bit
            # values lie as close as possible to the ideal ones.
            # We assume the graphics subsystem quantizes using
            # integer truncating from the 16 bit encoded value
            if self._quantize < 65535.0:
                smooth = str(getcfg("profile_loader.quantize_bits")) in getcfg(
                    "profile_loader.smooth_bits"
                ).split(";")
                smooth_window = (0.5, 1, 1, 1, 0.5)
                for points in vcgt_values:
                    quantized = [
                        round(point[1] / 65535.0 * self._quantize) for point in points
                    ]
                    if smooth:
                        # Smooth and round to nearest again
                        quantized = [
                            round(v) for v in smooth_avg(quantized, 1, smooth_window)
                        ]
                    for k, point in enumerate(points):
                        point[1] = math.ceil(quantized[k] / self._quantize * 65535)

        return vcgt_values, profile

    def _track_process_changes(
        self,
        previous_hwnds_pids: set[tuple[int, int]],
    ) -> bool:
        """Track changes in running processes.

        Args:
            previous_hwnds_pids (set[tuple[int, int]]): Previous set of HWND
                and PID tuples.
        """
        if not getcfg("profile_loader.track_other_processes"):
            return getcfg("profile_loader.ignore_unchanged_gamma_ramps")

        hwnds_pids_changed = self._hwnds_pids != previous_hwnds_pids
        if hwnds_pids_changed and previous_hwnds_pids:
            debug_print("List of running processes changed")
            hwnds_pids_diff = previous_hwnds_pids.difference(self._hwnds_pids)
            if hwnds_pids_diff:
                debug_print("Gone processes:")
                for hwnd_pid in hwnds_pids_diff:
                    debug_print(*hwnd_pid)
            hwnds_pids_diff = self._hwnds_pids.difference(previous_hwnds_pids)
            if hwnds_pids_diff:
                debug_print("New processes:")
                for hwnd_pid in hwnds_pids_diff:
                    debug_print(*hwnd_pid)

        return hwnds_pids_changed

    def _check_gamma_ramp_status(
        self,
        display: str,
        idle: bool,
        i: int,
        moninfo: dict,
        display_desc: str,
        key: str,
        profile_association_changed: bool,
        apply_profiles: bool,
        vcgt_values: tuple[list[float], list[float], list[float]],
        hwnds_pids_changed: bool,
    ) -> tuple[bool, bool]:
        """Check the gamma ramp status.

        Args:
            display (str): Display identifier.
            idle (bool): Indicates if the system is idle.
            i (int): Monitor index.
            moninfo (dict): Monitor information.
            display_desc (str): Display description.
            key (str): Profile key.
            profile_association_changed (bool): Indicates if profile
                association changed.
            apply_profiles (bool): Indicates if profiles should be applied.
            vcgt_values (tuple[list[float], list[float], list[float]]): VCGT values.
            hwnds_pids_changed (bool): Indicates if HWNDs and PIDs have changed.

        Returns:
            tuple[bool, bool]: Updated idle status and a flag indicating
                whether to continue.
        """
        if (
            not self._manual_restore
            and not profile_association_changed
            and (idle or self.__other_component[1] == "madHcNetQueueWindow")
            and getcfg("profile_loader.check_gamma_ramps")
        ):
            # Get video card gamma ramp
            try:
                hdc = win32gui.CreateDC(moninfo["Device"], None, None)
            except Exception as exception:
                if exception.args != self._last_exception_args or DEBUG:
                    self._last_exception_args = exception.args
                    print(
                        "Couldn't create DC for",
                        moninfo["Device"],
                        f"({display})",
                    )
                # continue
                return idle, True

            ramp: ctypes.c_ushort_Array_256_Array_3 = ((ctypes.c_ushort * 256) * 3)()
            try:
                result = self.gdi32.GetDeviceGammaRamp(hdc, ramp)
            except Exception as e:
                print("Handled exception:", e)
                # continue
                return idle, True
            finally:
                win32gui.DeleteDC(hdc)

            if not result:
                # continue
                return idle, True

            ramp_values, do_return = self._get_ramp_values(
                ramp, key, display, i, vcgt_values
            )
            if do_return:
                return idle, True

            # Check if video card matches profile vcgt
            if (
                not hwnds_pids_changed
                and ramp_values == vcgt_values
                and i in self.setgammaramp_success
            ):
                idle = True
                # continue
                return idle, True

            idle = False
            if apply_profiles and not hwnds_pids_changed:
                print(lang.getstr("vcgt.mismatch", display_desc))
        return idle, False

    def _get_ramp_values(
        self,
        ramp: ctypes.c_ushort_Array_256_Array_3,
        key: str,
        display: str,
        i: int,
        vcgt_values: tuple[list[float], list[float], list[float]],
    ) -> tuple[list, bool]:
        # Get ramp values
        values = ([], [], [])
        for j, channel in enumerate(ramp):
            for k, v in enumerate(channel):
                values[j].append([float(k), v])
        if self.__other_component[1] == "madHcNetQueueWindow":
            madvr_reset_cal = self._madvr_reset_cal.get(key, True)
            if not madvr_reset_cal and values == self.linear_vcgt_values:
                # madVR has reset vcgt
                self._madvr_reset_cal[key] = True
                print(
                    f"madVR did reset gamma ramps for {display}, "
                    "do not preserve calibration state"
                )
            elif (
                madvr_reset_cal
                and values == vcgt_values
                and values != self.linear_vcgt_values
            ):
                # madVR did not reset vcgt
                self._madvr_reset_cal[key] = False
                print(
                    f"madVR did not reset gamma ramps for {display}, "
                    "preserve calibration state"
                )
                self.setgammaramp_success[i] = True
            if self._madvr_reset_cal.get(key, True) != madvr_reset_cal:
                if self._madvr_reset_cal.get(key, True):
                    msg = lang.getstr(
                        "app.detected.calibration_loading_disabled",
                        self._component_name,
                    )
                    self.notify([msg], [], True, False)
                    # continue
                    return None, True
                self.notify([], [], True, False)
        return values, False

    def _reload_or_reset_calibration(
        self,
        display: str,
        display_desc: str,
        profile_association_changed: bool,
        desc: str,
        hwnds_pids_changed: bool,
    ) -> None:
        """Reload or reset calibration.

        Args:
            display (str): Display identifier.
            display_desc (str): Display description.
            profile_association_changed (bool): Indicates if profile
                association changed.
            desc (str): Profile description.
            hwnds_pids_changed (bool): Indicates if the list of
                running processes changed.
        """
        if (
            self._manual_restore
            or profile_association_changed
            or (not hwnds_pids_changed and getcfg("profile_loader.check_gamma_ramps"))
        ):
            if self._reset_gamma_ramps:
                print(lang.getstr("calibration.resetting"))
                print(display_desc)
            else:
                print(lang.getstr("calibration.loading_from_display_profile"))
                print(f"{display_desc}:", desc)
        elif VERBOSE > 1 and getcfg("profile_loader.track_other_processes"):
            print("Preserving calibration state for display", display)

    def _handle_profile_updates(
        self,
        first_run: bool,
        apply_profiles: bool,
        displaycal_running: bool,
        results: list[str],
        errors: list[str],
        idle: bool,
        profile_associations_changed: bool,
    ) -> bool:
        """Handle profile updates and notify user.

        Args:
            first_run (bool): Indicates if this is the first run.
            apply_profiles (bool): Indicates if profiles should be applied.
            displaycal_running (bool): Indicates if DisplayCAL is running.
            results (list): List to store result messages.
            errors (list): List to store error messages.
            idle (bool): Indicates if the system is idle.
            profile_associations_changed (bool): Indicates if profile
                associations changed.

        Returns:
            bool: Whether DisplayCAL is running now. The caller must keep it
                and pass it back in on the next call, otherwise a change is
                reported again on every cycle.
        """
        if results or errors:
            if results:
                self.reload_count += 1
                lstr = (
                    "calibration.reset_success"
                    if self._reset_gamma_ramps
                    else "calibration.load_success"
                )
                results.insert(0, lang.getstr(lstr))
                if self._app_detection_msg:
                    results.insert(0, self._app_detection_msg)
                    self._app_detection_msg = None
            self.notify(
                results,
                errors,
                show_notification=bool(not first_run or errors)
                and self.__other_component[1] != "madHcNetQueueWindow",
            )
        else:
            # if (apply_profiles != self.__apply_profiles or
            # profile_associations_changed):
            if (
                not idle
                and apply_profiles
                and (not profile_associations_changed or not self._reset_gamma_ramps)
            ):
                self.reload_count += 1
            if displaycal_running != self._is_displaycal_running():
                msg = lang.getstr(
                    "app.detection_lost.calibration_loading_enabled"
                    if displaycal_running
                    else "app.detected.calibration_loading_disabled",
                    APPNAME,
                )
                displaycal_running = self._is_displaycal_running()
                print(msg)
                self.notify([msg], [], displaycal_running, show_notification=False)
            elif (
                apply_profiles != self.__apply_profiles or profile_associations_changed
            ):
                self._post_to_gui_thread(self._refresh_visual_state)
        return displaycal_running

    def shutdown(self) -> None:
        """Shut down the profile loader."""
        if self._shutdown:
            return
        self._shutdown = True
        print("Shutting down profile loader")
        if self.monitoring:
            print("Shutting down display configuration monitoring thread")
            self.monitoring = False
        if (
            getcfg("profile_loader.fix_profile_associations")
            or self._fixed_profile_associations
        ):
            # There may be associations left to reset even if the fix has been
            # disabled, see _process_deferred_profile_associations()
            self._reset_display_profile_associations()
        self.writecfg()
        self._teardown_ui()

    def _teardown_ui(self) -> None:
        """Tear down the persistent UI, called from :meth:`shutdown`."""
        raise NotImplementedError

    def _enumerate_monitors(self) -> None:
        """Enumerate display adapters and devices."""
        print("-" * 80)
        print("Enumerating display adapters and devices:")
        print("")
        self.adapters = {
            device.DeviceName: device for device in get_display_devices(None)
        }
        self.monitors = []
        self.display_devices = {}
        self.child_devices_count = {}
        # Log the Advanced Color state and association slot of each display
        # again after a display change
        self._profile_selections = {}
        # Enumerate per-adapter devices
        for adapter in self.adapters:
            for i, device in enumerate(get_display_devices(adapter)):
                if not i:
                    device0 = device
                if device.DeviceKey in self.display_devices:
                    continue
                display, edid = get_display_name_edid(device)
                self.display_devices[device.DeviceKey] = [
                    display,
                    edid,
                    device,
                    device0,
                ]
        # Enumerate monitors
        try:
            monitors = get_real_display_devices_info()
        except Exception:
            import traceback

            print(traceback.format_exc())
            monitors = []
            self.setgammaramp_success[0] = False
        self._active_displays = []
        self._process_monitor_info(monitors)
        self._print_display_device_info()

    def _process_monitor_info(self, monitors: list[dict]) -> None:
        """Process monitor information.

        Args:
            monitors (list[dict]): List of monitor information dictionaries.
        """
        for i, moninfo in enumerate(monitors):
            if moninfo["Device"] == "WinDisc":
                # If e.g. we physically disconnect the display device, we will
                # get a 'WinDisc' temporary monitor we cannot do anything with
                # (MS, why is this not documented?)
                print(f"Skipping 'WinDisc' temporary monitor {i:d}")
                continue
            moninfo["_adapter"] = self.adapters.get(
                moninfo["Device"], ADict({"DeviceString": moninfo["Device"][4:]})
            )
            if self._is_buggy_video_driver(moninfo):
                print(
                    "Buggy video driver detected: {}.".format(
                        moninfo["_adapter"].DeviceString
                    ),
                    "Gamma ramp hack activated.",
                )
            device = get_active_display_device(moninfo["Device"], max_retries=4)
            if device:
                self._active_displays.append(device.DeviceKey)
            debug_print(
                "Found monitor {:d} {} flags 0x{:x}".format(
                    i, moninfo["Device"], moninfo["Flags"]
                )
            )
            if device:
                debug_print(
                    f"Monitor {i:d} active display device name:", device.DeviceName
                )
                debug_print(
                    f"Monitor {i:d} active display device string:",
                    device.DeviceString,
                )
                debug_print(
                    f"Monitor {i:d} active display device state flags: "
                    f"0x{device.StateFlags:x}"
                )
                debug_print(f"Monitor {i:d} active display device ID:", device.DeviceID)
                debug_print(
                    f"Monitor {i:d} active display device key:", device.DeviceKey
                )
            else:
                debug_print(f"WARNING: Monitor {i:d} has no active display device")
            # Get monitor descriptive string
            display, edid = get_display_name_edid(device, moninfo, i)
            debug_print(f"Monitor {i:d} active display description:", display)
            debug_print(
                "Enumerating 1st display device for monitor {:d} {}".format(
                    i, moninfo["Device"]
                )
            )
            device0 = get_first_display_device(moninfo["Device"])
            if device0:
                debug_print(
                    f"Monitor {i:d} 1st display device name:", device0.DeviceName
                )
                debug_print(
                    f"Monitor {i:d} 1st display device string:", device0.DeviceString
                )
                debug_print(
                    f"Monitor {i:d} 1st display device state flags: "
                    f"0x{device0.StateFlags:x}"
                )
                debug_print(f"Monitor {i:d} 1st display device ID:", device0.DeviceID)
                debug_print(f"Monitor {i:d} 1st display device key:", device0.DeviceKey)
                display0, edid0 = get_display_name_edid(device0)
                debug_print(f"Monitor {i:d} 1st display description:", display0)
            if (
                device0
                and (not device or device0.DeviceKey != device.DeviceKey)
                and device0.DeviceKey not in self.display_devices
            ):
                # Key may not exist if device was added after enumerating
                # per-adapters devices
                self.display_devices[device0.DeviceKey] = [
                    display0,
                    edid0,
                    device0,
                    device0,
                ]
            if device:
                if device.DeviceKey in self.display_devices:
                    self.display_devices[device.DeviceKey][0] = display
                else:
                    # Key may not exist if device was added after enumerating
                    # per-adapters devices
                    self.display_devices[device.DeviceKey] = [
                        display,
                        edid,
                        device,
                        device0,
                    ]
            self.monitors.append((display, edid, moninfo, device))

    def _print_display_device_info(self) -> None:
        """Print information about display devices."""
        for display, _edid, device, device0 in self.display_devices.values():
            if device0 and device and device.DeviceKey == device0.DeviceKey:
                device_name = "\\".join(device.DeviceName.split("\\")[:-1])
                print(
                    self.adapters.get(
                        device_name, ADict({"DeviceString": device_name[4:]})
                    ).DeviceString
                )
            display_parts = display.split("@", 1)
            if len(display_parts) > 1:
                info = display_parts[1].split(" - ", 1)
                display_parts[1] = "@" + " ".join(info[:1])
            if device and not device.StateFlags & DISPLAY_DEVICE_ACTIVE:
                display_parts.append(" ({})".format(lang.getstr("deactivated")))
            print("  |-", "".join(display_parts))

    def _enumerate_windows_callback(self, hwnd: int, extra: object) -> None:
        """Callback for enumerating windows.

        Args:
            hwnd (int): Handle to the window.
            extra (object): Extra parameter (not used).
        """
        cls = win32gui.GetClassName(hwnd)
        if cls == "madHcNetQueueWindow" or self._is_known_window_class(cls):
            try:
                thread_id, pid = win32process.GetWindowThreadProcessId(hwnd)
                filename: str = get_process_filename(pid)
            except pywintypes.error:
                return
            self._hwnds_pids.add((filename, pid, thread_id, hwnd))
            basename = os.path.basename(filename)
            if basename.lower() != "madhcctrl.exe" and pid != self._pid:
                self.__other_component = filename, cls, 0

    def _is_known_window_class(self, cls: type) -> bool:
        """Check if the window class is known and should be monitored.

        Args:
            cls (type): The window class to check.

        Returns:
            bool: True if the window class is known, False otherwise.
        """
        return any(partial in cls for partial in self._known_window_classes)

    def _is_buggy_video_driver(self, moninfo: dict) -> bool:
        """Check if the video driver is buggy and requires a gamma ramp hack.

        Args:
            moninfo (dict): Monitor information dictionary containing adapter
                info.

        Returns:
            bool: True if the video driver is buggy, False otherwise.
        """
        # Intel video drivers won't reload gamma ramps if the
        # previously loaded calibration was the same.
        # Work-around by first loading a slightly changed
        # gamma ramp.
        adapter = moninfo["_adapter"].DeviceString.lower()
        for buggy_video_driver in self._buggy_video_drivers:
            if buggy_video_driver == "*" or buggy_video_driver in adapter:
                return True
        return False

    def _is_displaycal_running(self) -> bool:
        """Check if DisplayCAL is running by looking for its lock file.

        Returns:
            bool: True if DisplayCAL is running, False otherwise.
        """
        displaycal_lockfile = os.path.join(CONFIG_HOME, APPBASENAME + ".lock")
        return os.path.isfile(displaycal_lockfile)

    def _is_other_running(
        self,
        enumerate_windows_and_processes: bool = True,
    ) -> bool:
        """Determine if other software that may be using the videoLUT is in use.

        (e.g. madVR video playback, madTPG, other calibration software)

        Args:
            enumerate_windows_and_processes (bool): Whether to enumerate
                windows and processes to determine if other software is
                running. This should be True at launch, and False when called
                from the madVR callback.

        Returns:
            bool: True if other software is running, False otherwise.
        """
        if sys.platform != "win32":
            return None
        self._is_other_running_lock.acquire()
        if enumerate_windows_and_processes:
            # At launch, we won't be able to determine if madVR is running via
            # the callback API, and we can only determine if another
            # calibration solution is running by enumerating windows and
            # processes anyway.
            other_component = self.__other_component
            self.__other_component = None, None, 0
            # Look for known window classes
            # Performance on C2D 3.16 GHz (Win7 x64, ~ 90 processes): ~ 1ms
            self._hwnds_pids = set()
            try:
                win32gui.EnumWindows(self._enumerate_windows_callback, None)
            except pywintypes.error as exception:
                print("Enumerating windows failed:", exception)
            if (
                not self.__other_component[1]
                or self.__other_component[1] == "madHcNetQueueWindow"
            ):
                self._look_for_known_processes(other_component)
            if other_component != self.__other_component:
                self._handle_component_detection(other_component)
        result = (
            self.__other_component[0:2] != (None, None)
            and not self.__other_component[2]
        )
        self._is_other_running_lock.release()
        if self.__other_component[1] == "madHcNetQueueWindow":
            if enumerate_windows_and_processes:
                # Check if gamma ramps were reset for current display
                return self._madvr_reset_cal.get(self._current_display_key, True)
            # Check if gamma ramps were reset for any display
            return len(self._madvr_reset_cal) < len(self.monitors) or True in list(
                self._madvr_reset_cal.values()
            )
        return result

    def _look_for_known_processes(
        self, other_component: tuple[None | str, None | str, int]
    ) -> None:
        """Look for known processes that may be using the videoLUT.

        Args:
            other_component (tuple): A tuple containing the filename,
                window class, and reset flag of the other component.
        """
        # Look for known processes
        # Performance on C2D 3.16 GHz (Win7 x64, ~ 90 processes):
        # ~ 6-9ms (1ms to get PIDs)
        try:
            processes = win32ts.WTSEnumerateProcesses()
        except pywintypes.error as exception:
            print("Enumerating processes failed:", exception)
            return

        skip = False
        for _session_id, pid, basename, user_security_id in processes:
            name_lower = basename.lower()
            if name_lower != "madhcctrl.exe":
                # Add all processes except madVR Home Cinema Control
                self._hwnds_pids.add((basename, pid))
            if skip or not user_security_id:
                # Skip detection if other component already detected
                # or no user security ID (if no user SID, it's a
                # system process and we cannot get process filename
                # due to access restrictions)
                continue
            known_app = name_lower in self._known_apps
            has_exception = name_lower in self._exception_names
            if not (known_app or has_exception):
                continue
            try:
                filename = get_process_filename(pid)
            except (OSError, pywintypes.error) as exception:
                if exception.args[0] not in (
                    winerror.ERROR_ACCESS_DENIED,
                    winerror.ERROR_PARTIAL_COPY,
                    winerror.ERROR_INVALID_PARAMETER,
                    winerror.ERROR_GEN_FAILURE,
                ):
                    print(
                        f"Couldn't get filename of process {pid}:",
                        exception,
                    )
                continue
            enabled, reset, path = self._exceptions.get(filename.lower(), (0, 0, ""))
            if known_app or enabled:
                if known_app or not reset:
                    self.__other_component = filename, None, 0
                    skip = True
                elif other_component != (filename, None, reset):
                    self._reset_gamma_ramps = True
                self.__other_component = filename, None, reset

    def _handle_component_detection(
        self,
        other_component: tuple[None | str, None | str, int],
    ) -> None:
        """Handle detection of other software using the videoLUT.

        Args:
            other_component (tuple): A tuple containing the filename,
                window class, and reset flag of the other component.
        """
        if other_component[2] and not self.__other_component[2]:
            self._reset_gamma_ramps = bool(
                config.getcfg("profile_loader.reset_gamma_ramps")
            )
        check = (not other_component[2] and not self.__other_component[2]) or (
            other_component[2]
            and self.__other_component[0:2] != (None, None)
            and not self.__other_component[2]
        )
        if check:
            if self.__other_component[0:2] == (None, None):
                lstr = "app.detection_lost.calibration_loading_enabled"
                component = other_component
                sticky = False
            else:
                lstr = "app.detected.calibration_loading_disabled"
                component = self.__other_component
                sticky = True
        elif self.__other_component[0:2] != (None, None):
            lstr = "app.detected"
            component = self.__other_component
        else:
            lstr = "app.detection_lost"
            component = other_component
        if component[1] == "madHcNetQueueWindow":
            component_name = "madVR"
            self._madvr_reset_cal = {}
        elif component[0]:
            component_name = os.path.basename(component[0])
            try:
                info = list(get_file_info(component[0])["StringFileInfo"].values())
            except Exception:
                info = None
            if info:
                # Use FileDescription over ProductName (the former may
                # be more specific, e.g. Windows Display Color
                # Calibration, the latter more generic, e.g. Microsoft
                # Windows)
                component_name = info[0].get(
                    "FileDescription",
                    info[0].get("ProductName", component_name),
                )
        else:
            component_name = lang.getstr("unknown")
        if self.__other_component[0:2] != (None, None):
            self._component_name = component_name
        else:
            self._component_name = None
        msg = lang.getstr(lstr, component_name)
        print(msg)
        if check:
            self.notify([msg], [], sticky, show_notification=component_name != "madVR")
        else:
            self._app_detection_msg = msg
            self._manual_restore = getcfg("profile.load_on_login") and 2

    def _madvr_connection_callback(
        self,
        param: int,
        connection: object,
        ip: str,
        pid: int,
        module: str,
        component: str,
        instance: int,
        is_new_instance: bool,
    ) -> None:
        """Callback for madVR connection events.

        Args:
            param (int): Parameter passed to the callback.
            connection (object): Connection object.
            ip (str): IP address of the madVR instance.
            pid (int): Process ID of the madVR instance.
            module (str): Module name of the madVR instance.
            component (str): Component name of the madVR instance.
            instance (int): Instance number of the madVR instance.
            is_new_instance (bool): True if this is a new madVR instance, False
                if it is a disconnection.
        """
        if self.lock.locked():
            print("Waiting to acquire lock...")
        with self.lock:
            print("Acquired lock")
            if ip not in ("127.0.0.1", "localhost", "::1", "0:0:0:0:0:0:0:1"):
                print("Releasing lock")
                return
            args = (param, connection, ip, pid, module, component, instance)
            try:
                filename = get_process_filename(pid)
            except Exception:
                filename = lang.getstr("unknown")
            if is_new_instance:
                apply_profiles = self._should_apply_profiles(manual_override=None)
                self._madvr_instances.append(args)
                self.__other_component = filename, "madHcNetQueueWindow", 0
                print("madVR instance connected:", "PID", pid, filename)
                if apply_profiles:
                    msg = lang.getstr(
                        "app.detected.calibration_loading_disabled", component
                    )
                    print(msg)
                    self.notify([msg], [], True, show_notification=False)
                self._post_to_gui_thread_delayed(
                    1500, self._check_madvr_reset_cal, args
                )
            elif args in self._madvr_instances:
                self._madvr_instances.remove(args)
                print("madVR instance disconnected:", "PID", pid, filename)
                if not self._madvr_instances and self._should_apply_profiles(
                    manual_override=None
                ):
                    msg = lang.getstr(
                        "app.detection_lost.calibration_loading_enabled", component
                    )
                    print(msg)
                    self.notify([msg], [], show_notification=False)
            print("Releasing lock")

    def _check_madvr_reset_cal(self, madvr_instance: tuple) -> None:
        """Check if madVR reset the video card gamma tables.

        Args:
            madvr_instance (tuple): A tuple containing madVR instance details
                (param, connection, ip, pid, module, component, instance).
        """
        if madvr_instance not in self._madvr_instances:
            return
        # Check if madVR did reset the video card gamma tables.
        # If it didn't, assume we can keep preserving calibration state
        with self.lock:
            self._next = True

    def _get_output_of_device(self, devicekey: str) -> None | str:
        r"""Return the adapter output a display device is attached to.

        Unlike util_win.get_gdi_device_name_for_devicekey(), this also finds
        child devices that aren't active.

        Args:
            devicekey (str): The device key of the display device.

        Returns:
            None | str: The GDI device name of the output, e.g.
                ``'\\.\DISPLAY1'``, or None if the device isn't attached to any
                of the current monitors.
        """
        for _display, _edid, moninfo, _device in self.monitors:
            for device in get_display_devices(moninfo["Device"]):
                if device.DeviceKey == devicekey:
                    return moninfo["Device"]
        return None

    def _defer_profile_association(self, devicekey: str, display: str) -> bool:
        """Defer changing a profile association in Advanced Color mode.

        The associations of a 1st child device that isn't active can only be
        changed with the legacy WCS functions. While the display is in an
        Advanced Color mode (HDR or Auto Color Management), Windows 11 may
        apply those to the wrong association list and lose the SDR
        associations (#1186), so wait until the display is back in SDR mode.

        Args:
            devicekey (str): The device key of the 1st child device.
            display (str): The display name.

        Returns:
            bool: True if the association must not be changed now.
        """
        if not uses_advanced_color_associations(self._get_output_of_device(devicekey)):
            self._deferred_profile_associations.discard(devicekey)
            return False
        if devicekey not in self._deferred_profile_associations:
            print(
                f"Not changing the profile association of {display} while "
                "Advanced Color is active"
            )
            self._deferred_profile_associations.add(devicekey)
        return True

    def _process_deferred_profile_associations(self) -> None:
        """Catch up on deferred association changes once back in SDR mode.

        Switching the color mode isn't a display configuration change as far
        as _check_display_changed() is concerned, so this needs to be checked
        separately.
        """
        for devicekey in self._deferred_profile_associations:
            output = self._get_output_of_device(devicekey)
            # The state is None if it can't be determined, which may happen
            # while the mode is being switched. Keep waiting in that case.
            if output and get_advanced_color_state(output)[0] is False:
                break
        else:
            return
        print("Advanced Color is no longer active, updating profile associations")
        # Displays that are still in an Advanced Color mode are added again
        self._deferred_profile_associations.clear()
        self._reset_display_profile_associations()
        if getcfg("profile_loader.fix_profile_associations"):
            self._set_display_profiles()

    def _reset_display_profile_associations(self) -> None:
        """Reset display profile associations for all monitors."""
        if not self._can_fix_profile_associations():
            return
        for devicekey, (display, profile) in list(
            self._fixed_profile_associations.items()
        ):
            if not profile:
                # There was no profile, so there's nothing to go back to
                del self._fixed_profile_associations[devicekey]
                continue
            if self._defer_profile_association(devicekey, display):
                continue
            try:
                current_profile = get_display_profile(
                    path_only=True, devicekey=devicekey
                )
            except Exception as exception:
                print(
                    "Could not get display profile for display "
                    f"device {devicekey} ({display}):",
                    exception,
                )
                continue
            if not current_profile:
                continue
            current_profile = os.path.basename(current_profile)
            if not current_profile:
                continue
            if current_profile != profile:
                print(
                    f"Resetting profile association for {display}:",
                    current_profile,
                    "->",
                    profile,
                )
                try:
                    if not is_superuser() and not per_user_profiles_isenabled(
                        devicekey=devicekey
                    ):
                        # Can only associate profiles to the display if
                        # per-user-profiles are enabled or if running as admin
                        enable_per_user_profiles(devicekey=devicekey)
                    set_display_profile(profile, devicekey=devicekey)
                    unset_display_profile(current_profile, devicekey=devicekey)
                except OSError as exception:
                    print(exception)
                    continue
            del self._fixed_profile_associations[devicekey]

    def _set_display_profiles(self, dry_run: bool = False) -> None:
        """Set display profiles for all monitors.

        Args:
            dry_run (bool): If True, do not actually set the profiles.
        """
        if not self._can_fix_profile_associations():
            return
        debug_print("-" * 80)
        debug_print("Checking profile associations")
        debug_print("")
        self.devices2profiles = {}
        for i, (display, _edid, moninfo, _device) in enumerate(self.monitors):
            debug_print(
                f"Enumerating display devices for monitor {i:d} {moninfo['Device']}"
            )
            devices = get_display_devices(moninfo["Device"])
            if not devices:
                debug_print(f"WARNING: Monitor {i:d} has no display devices")
                continue
            active_device = get_active_display_device(None, devices=devices)
            self._log_active_device_info(i, active_device)
            self._map_device_to_profile(moninfo, devices, active_device)
            self._set_active_profile(active_device, display, devices, dry_run)

    def _log_active_device_info(self, i: int, active_device: PyDISPLAY_DEVICE) -> None:
        """Log information about the active display device.

        Args:
            i (int): Monitor index.
            active_device (PyDISPLAY_DEVICE): The active display device.
        """
        if active_device:
            debug_print(
                f"Monitor {i:d} active display device name:",
                active_device.DeviceName,
            )
            debug_print(
                f"Monitor {i:d} active display device string:",
                active_device.DeviceString,
            )
            debug_print(
                f"Monitor {i:d} active display device state flags: "
                f"0x{active_device.StateFlags:x}"
            )
            debug_print(
                f"Monitor {i:d} active display device ID:",
                active_device.DeviceID,
            )
            debug_print(
                f"Monitor {i:d} active display device key:",
                active_device.DeviceKey,
            )
        else:
            debug_print(f"WARNING: Monitor {i:d} has no active display device")

    def _map_device_to_profile(
        self,
        moninfo: PyDISPLAY_DEVICE,
        devices: list[PyDISPLAY_DEVICE],
        active_device: PyDISPLAY_DEVICE,
    ) -> None:
        """Map display devices to their profiles.

        Args:
            moninfo (PyDISPLAY_DEVICE): Monitor information.
            devices: List of display devices.
            active_device: The active display device.
        """
        for device in devices:
            if active_device and device.DeviceID == active_device.DeviceID:
                active_moninfo = moninfo
            else:
                active_moninfo = None
            display_edid = get_display_name_edid(device, active_moninfo)
            try:
                profile = get_display_profile(
                    path_only=True, devicekey=device.DeviceKey
                )
            except Exception as exception:
                print(
                    "Could not get display profile for display "
                    f"device {device.DeviceKey} ({display_edid[0]}):",
                    exception,
                )
                profile = None
            if profile:
                profile = os.path.basename(profile)
            self.devices2profiles[device.DeviceKey] = (
                display_edid,
                profile,
                get_profile_desc(profile),
            )
            debug_print(f"{display_edid[0]} ({device.DeviceKey}): {profile}")

    def _set_active_profile(
        self,
        active_device: PyDISPLAY_DEVICE,
        display: str,
        devices: list[PyDISPLAY_DEVICE],
        dry_run: bool = False,
    ) -> None:
        """Set the active profile for a display device.

        Args:
            active_device (PyDISPLAY_DEVICE): The active display device.
            display (str): The display name.
            devices (list[PyDISPLAY_DEVICE]): List of display devices.
            dry_run (bool): If True, do not actually set the profile.
        """
        # Set the active profile
        device = active_device
        if not device:
            return
        if (
            not dry_run
            and devices[0].DeviceKey != device.DeviceKey
            and self._defer_profile_association(devices[0].DeviceKey, display)
        ):
            return
        try:
            correct_profile = get_display_profile(
                path_only=True, devicekey=device.DeviceKey
            )
        except Exception as exception:
            print(
                "Could not get display profile for active display "
                f"device {device.DeviceKey} ({display}):",
                exception,
            )
            return
        if correct_profile:
            correct_profile = os.path.basename(correct_profile)
        device = devices[0]
        current_profile = self.devices2profiles[device.DeviceKey][1]
        if correct_profile and current_profile != correct_profile and not dry_run:
            print(
                f"Fixing profile association for {display}:",
                current_profile,
                "->",
                correct_profile,
            )
            try:
                if not is_superuser() and not per_user_profiles_isenabled(
                    devicekey=device.DeviceKey
                ):
                    # Can only associate profiles to the display if
                    # per-user-profiles are enabled or if running as admin
                    enable_per_user_profiles(devicekey=device.DeviceKey)
                set_display_profile(
                    os.path.basename(correct_profile), devicekey=device.DeviceKey
                )
            except OSError as exception:
                print(exception)
            else:
                # Keep the original profile if a previous fix hasn't been reset
                self._fixed_profile_associations.setdefault(
                    device.DeviceKey,
                    (self.devices2profiles[device.DeviceKey][0][0], current_profile),
                )

    def _set_manual_restore(
        self, event: object = None, manual_restore: bool = True
    ) -> None:
        """Set the manual restore state for profile loading.

        Args:
            event (object): The event that triggered this method.
            manual_restore (bool): Whether to set the manual restore state.
        """
        if event:
            print("Menu command:", end=" ")
        print("Set calibration state to load profile vcgt")
        if self.lock.locked():
            print("Waiting to acquire lock...")
        with self.lock:
            print("Acquired lock")
            setcfg("profile_loader.reset_gamma_ramps", 0)
            self._manual_restore = manual_restore
            self._reset_gamma_ramps = False
            print("Releasing lock")
        self._refresh_visual_state()
        self.writecfg()

    def _set_reset_gamma_ramps(
        self, event: object = None, manual_restore: bool = True
    ) -> None:
        """Set the calibration state to reset video card gamma ramps.

        Args:
            event (object): The event that triggered this method.
            manual_restore (bool): Whether to set the manual restore state.
        """
        if event:
            print("Menu command:", end=" ")
        print("Set calibration state to reset vcgt")
        if self.lock.locked():
            print("Waiting to acquire lock...")
        with self.lock:
            print("Acquired lock")
            setcfg("profile_loader.reset_gamma_ramps", 1)
            self._manual_restore = manual_restore
            self._reset_gamma_ramps = True
            print("Releasing lock")
        self._refresh_visual_state()
        self.writecfg()

    def _refresh_visual_state(self) -> None:
        """Refresh the persistent UI's visual state (icon/tooltip), if any."""
        raise NotImplementedError

    def _post_to_gui_thread(self, func: Callable, *args: object) -> None:
        """Run ``func(*args)`` on the GUI thread, ASAP.

        Used by the display-configuration monitoring thread
        (:meth:`_check_display_conf` and friends) to safely touch UI state
        from a background thread.

        Args:
            func (Callable): The callable to run on the GUI thread.
            *args (object): Positional arguments to pass to ``func``.
        """
        raise NotImplementedError

    def _post_to_gui_thread_delayed(
        self, delay_ms: int, func: Callable, *args: object
    ) -> None:
        """Run ``func(*args)`` on the GUI thread after a delay.

        Args:
            delay_ms (int): The delay in milliseconds before ``func`` runs.
            func (Callable): The callable to run on the GUI thread.
            *args (object): Positional arguments to pass to ``func``.
        """
        raise NotImplementedError

    def _animate_busy_icon(self) -> None:
        """Show a "processing" indicator while applying."""
        raise NotImplementedError

    def _request_forced_shutdown(self) -> None:
        """Quit on the GUI thread, without confirmation.

        Used by :meth:`_check_display_conf` when
        :meth:`_check_keep_running` notices something external (e.g. a
        Windows session shutdown/logoff) asked us to exit.
        """
        raise NotImplementedError

    def _should_apply_profiles(
        self,
        enumerate_windows_and_processes: bool = True,
        manual_override: int = 2,
    ) -> bool:
        """Determine if profiles should be applied.

        Args:
            enumerate_windows_and_processes (bool, optional): Whether to
                enumerate windows and processes to check if other software is
                running.
            manual_override (int, optional): Manual override for profile
                loading state:

                    0: Do not load profiles
                    1: Load profiles
                    2: Load profiles with manual restore.

                Defaults to 2.

        Returns:
            bool: True if profiles should be applied, False otherwise.
        """
        displaycal_running = self._is_displaycal_running()
        if displaycal_running:
            enumerate_windows_and_processes = False
        return (
            not self._is_other_running(enumerate_windows_and_processes)
            and (not displaycal_running or self._manual_restore == manual_override)
            and not self._skip
            and (
                "--force" in sys.argv[1:]
                or self._manual_restore
                or (
                    config.getcfg("profile.load_on_login")
                    and (
                        sys.platform != "win32"
                        or not calibration_management_isenabled()
                    )
                )
            )
        )

    def _toggle_fix_profile_associations(
        self, event: object, parent: object = None
    ) -> bool:
        """Toggle the fix profile associations setting.

        Args:
            event (object): An object with an ``IsChecked()`` method.
            parent (object): The parent window for the dialog (optional).

        Returns:
            bool: True if the fix profile associations setting is enabled,
                  False otherwise.
        """
        raise NotImplementedError

    def _set_exceptions(self) -> None:
        """Set exceptions for profile loading."""
        self._exceptions = {}
        self._exception_names = set()
        exceptions = config.getcfg("profile_loader.exceptions").strip()
        if exceptions:
            print("Exceptions:")
        for exception in exceptions.split(";"):
            exception = exception.split(":", 2)
            if len(exception) < 3:
                # Malformed, ignore
                continue
            for i in range(2):
                try:
                    exception[i] = int(exception[i])
                except Exception:
                    exception[i] = 0
            enabled, reset, path = exception
            key = path.lower()
            self._exceptions[key] = (enabled, reset, path)
            self._exception_names.add(os.path.basename(key))
            print(
                f"Enabled={bool(enabled)}",
                "Action={}".format((reset and "Reset") or "Disable"),
                path,
            )

    def _set_profile_associations(self, event: object = None) -> None:
        """Open the profile associations dialog.

        Args:
            event (object): The event that triggered this method.
        """
        raise NotImplementedError

    def writecfg(self) -> None:
        """Write configuration to the config file."""
        config.writecfg(
            module="apply-profiles",
            options=("argyll.dir", "profile.load_on_login", "profile_loader"),
        )


def get_display_name_edid(
    device: Device,
    moninfo: None | dict = None,
    index: None | int = None,
    include_adapter: bool = False,
) -> tuple[str, dict]:
    """Return display name and EDID information.

    Args:
        device (Device): The display device object.
        moninfo (None | dict, optional): Monitor information dictionary.
            Defaults to None
        index (None | int, optional): Index of the display. Defaults to None.
        include_adapter (bool, optional): Whether to include adapter
            information. Defaults to False.

    Returns:
        tuple[str, dict]: Display name and EDID information.
    """
    edid = {}
    if device:
        display = str(device.DeviceString)
        with contextlib.suppress(Exception):
            edid = get_edid(device=device)
    else:
        display = lang.getstr("unknown")
    display = edid.get("monitor_name", display)
    if moninfo:
        m_left, m_top, m_right, m_bottom = moninfo["Monitor"]
        m_width = m_right - m_left
        m_height = m_bottom - m_top
        display = f"{display} @ {m_left:d}, {m_top:d}, {m_width:d}x{m_height:d}"
        if moninfo["Flags"] & MONITORINFOF_PRIMARY:
            display += " [PRIMARY]"
        if moninfo.get("_adapter") and include_adapter:
            display += " - {}".format(moninfo["_adapter"].DeviceString)
    if index is not None:
        display = f"{index + 1:d}. {display}"
    return display, edid


def get_profile_desc(
    profile_path: str, include_basename_if_different: bool = True
) -> str:
    """Return profile description or path if not available.

    Args:
        profile_path (str): Path to the ICC profile.
        include_basename_if_different (bool, optional): Whether to include the
            basename if it is different from the profile description.

    Returns:
        str: Profile description or path.
    """
    if not profile_path:
        return ""
    try:
        profile = ICCProfile(profile_path)
        profile_desc = profile.getDescription()
    except Exception as exception:
        if not isinstance(exception, IOError):
            exception = traceback.format_exc()
        print(f"Could not get description of profile {profile_path}:", exception)
    else:
        basename = os.path.basename(profile_path)
        name = os.path.splitext(basename)[0]
        if (
            basename != profile_desc
            and include_basename_if_different
            and name not in (profile_desc, safe_asciize(profile_desc))
        ):
            return f"{profile_desc} ({basename})"
        return profile_desc
    return profile_path


def filter_unknown_args() -> None | str:
    """Filter unknown command-line arguments.

    Returns:
        None | str: The first unknown argument found, or None if all arguments
            are recognized.
    """
    unknown_option = None
    for arg in sys.argv[1:]:
        if (
            arg
            not in (
                "--debug",
                "-d",
                "--help",
                "--force",
                "-V",
                "--version",
                "--skip",
                "--test",
                "-t",
                "--verbose",
                "--verbose=1",
                "--verbose=2",
                "--verbose=3",
                "-v",
            )
            and (
                arg not in ("--oneshot", "--task", "--profile-associations")
                or sys.platform != "win32"
            )
            and (
                arg not in ("--verify", "--silent", "--error-dialog")
                or sys.platform == "win32"
            )
        ):
            unknown_option = arg
            break
    return unknown_option


def display_help_message() -> None:
    """Display help message for the profile loader application."""
    print(f"Usage: {os.path.basename(sys.argv[0])} [OPTION]...")
    print("Apply profiles to configured display devices and load calibration")
    print(f"Version {VERSION_STRING}")
    print("")
    print("Options:")
    print("  --help           Output this help text and exit")
    print("  --force          Force loading of calibration/profile (if it has been")
    print(f"                   disabled in {APPNAME}.ini)")
    print("  --skip           Skip initial loading of calibration")
    if sys.platform == "win32":
        print("  --oneshot        Exit after loading calibration")
        print("  -V, --version    Output version information and exit")
        print("")
        print("Installer options (need administrator rights, exit when done):")
        print("  --setup-task     Create the scheduled task that starts the")
        print("                   profile loader at login")
        print("  --disable-calibration-management")
        print("                   Turn off Windows' own calibration loading")
        print("  --enable-calibration-management")
        print("                   Turn on Windows' own calibration loading")
        print("")
        import textwrap

        print(
            "Configuration options ({}):".format(
                os.path.join(CONFIG_HOME, APPBASENAME + "-apply-profiles.ini")
            )
        )
        print("")
        for cfgname, cfgdefault in sorted(config.DEFAULTS.items()):
            if (
                not cfgname.startswith("profile_loader.")
                and cfgname != "profile.load_on_login"
            ):
                continue
            # Documentation
            key = cfgname.split(".", 1)[1]
            cfgdoc = {
                "load_on_login": "Apply calibration state on login and preserve",
                "buggy_video_drivers": (
                    "List of buggy video driver names (case "
                    "insensitive, delimiter: ';')"
                ),
                "check_gamma_ramps": (
                    "Check if video card gamma table has "
                    "changed and reapply calibration state if so"
                ),
                "exceptions": (
                    "List of exceptions (case "
                    "insensitive, delimiter: ';', format: "
                    "<enabled [0|1]>:<reset video card gamma table [0|1]:"
                    "<executable path>)"
                ),
                "fix_profile_associations": "Automatically fix profile asociations",
                "ignore_unchanged_gamma_ramps": (
                    "Ignore unchanged gamma table, i.e. reapply "
                    "calibration state even if no change (only "
                    "effective if profile_loader."
                    "track_other_processes = 0)"
                ),
                "quantize_bits": "Quantize video card gamma table to <n> bits",
                "reset_gamma_ramps": "Reset video card gamma table to linear",
                "track_other_processes": (
                    "Reapply calibration state when other processes launch or exit"
                ),
                "tray_icon_animation_quality": "Tray icon animation quality, 0 = off",
            }.get(key)

            if cfgdoc is None:
                continue
            # Name and valid values
            valid = config.VALID_VALUES.get(cfgname)
            if valid:
                valid = "[{}]".format("|".join(f"{v}" for v in valid))
            else:
                valid = config.VALID_RANGES.get(cfgname)
                if valid:
                    valid = "[{}..{}]".format(*tuple(valid))
                elif isinstance(cfgdefault, int):
                    # Boolean
                    valid = "[0|1]"
                elif isinstance(cfgdefault, str):
                    # String
                    valid = "<string>"
                    cfgdefault = f"'{cfgdefault}'"
                else:
                    valid = ""
            print(cfgname.ljust(45, " "), valid)
            cfgdoc += f" [Default: {cfgdefault}]."
            for line in textwrap.fill(cfgdoc, 75).splitlines():
                print(" " * 4 + line.rstrip())
    else:
        print("  --verify         Verify if calibration was loaded correctly")
        print("  --silent         Do not show dialog box on error")
        print("  --error-dialog   Force dialog box on error")
        print("  -V, --version    Output version information and exit")
