"""Install display profiles and the profile loader."""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess as sp
import sys
from binascii import hexlify
from threading import current_thread, main_thread
from time import sleep

from send2trash import send2trash

from displaycal import config, defaultpaths
from displaycal import localization as lang
from displaycal.config import (
    APPBASENAME,
    AUTOSTART,
    AUTOSTART_HOME,
    EXE,
    EXEDIR,
    PYDIR,
    get_data_path,
    getcfg,
)
from displaycal.icc_profile import (
    ICCProfile,
    ICCProfileInvalidError,
    set_display_profile,
)
from displaycal.meta import NAME as APPNAME
from displaycal.system.linux import colord
from displaycal.utils.debughelpers import Error, Warn
from displaycal.utils.lists import intlist
from displaycal.utils.os_util import dlopen, is_superuser, which
from displaycal.utils.strings import safe_str

if sys.platform == "win32":
    import pythoncom
    import pywintypes
    import win32con
    import winerror
    from win32com.shell import shell as win32com_shell

    from displaycal.system.windows import util as util_win
    from displaycal.system.windows.util import shell_exec

if sys.platform == "darwin":
    from displaycal.system.macos.util import osascript


class ProfileInstallMixin:
    """Install profiles through the tools of each platform."""

    def install_profile(
        self, profile_path, capture_output=True, skip_scripts=False, silent=False
    ):
        """Install a profile to the system and register it.

        Args:
            profile_path (str): Path to the profile file to install.
            capture_output (bool): Whether to capture output from the installation
                process.
            skip_scripts (bool): Whether to skip running scripts during installation.
            silent (bool): Whether to suppress output messages during installation.

        Returns:
            bool | str: True if the installation was successful, a string with
                the installed profile path if the profile was installed with a
                different name, or an exception if the installation failed.
        """
        colord_install = None
        oy_install = None
        argyll_install = self._install_profile_argyll(
            profile_path, capture_output, skip_scripts, silent
        )
        if isinstance(argyll_install, str):
            # The installed name may be different due to escaping non-ASCII
            # chars (see prepare_dispwin), so get the profile path
            profile_path = argyll_install
            argyll_install = True
            if sys.platform == "win32":
                # Assign profile to active display
                display_no = min(len(self.displays), getcfg("display.number")) - 1
                monitors = util_win.get_real_display_devices_info()
                moninfo = monitors[display_no]
                displays = util_win.get_display_devices(moninfo["Device"])
                active_display = util_win.get_active_display_device(None, displays)
                if not active_display:
                    self.log(f"{APPNAME}: Warning - no active display device!")
                    if not displays:
                        self.log(
                            f"{APPNAME}: Warning - could not enumerate "
                            "display devices for {}!".format(moninfo["Device"])
                        )
                elif active_display.DeviceKey != displays[0].DeviceKey:
                    self.log(f"{APPNAME}: Setting profile for active display device...")
                    try:
                        set_display_profile(
                            os.path.basename(profile_path),
                            devicekey=active_display.DeviceKey,
                        )
                    except Exception as exception:
                        # Not a critical error. Only log the exception.
                        if (
                            isinstance(exception, EnvironmentError)
                            and not exception.filename
                            and not os.path.isfile(profile_path)
                        ):
                            exception.filename = profile_path
                        self.log(
                            f"{APPNAME}: Warning - could not set profile for "
                            "active display device:",
                            exception,
                        )
                    else:
                        self.log(f"{APPNAME}: ...ok")
        loader_install = None
        profile = None
        try:
            profile = ICCProfile(profile_path)
        except (OSError, ICCProfileInvalidError) as exception:
            return exception
        device_id = self.get_device_id(quirk=False, query=True)
        if (
            sys.platform not in ("darwin", "win32")
            and not getcfg("dry_run")
            and (
                argyll_install is not True
                or not os.getenv("ARGYLL_USE_COLORD")
                or not dlopen("libcolordcompat.so")
            )
            and which("colormgr")
        ):
            if device_id:
                result = self._attempt_install_profile_colord(profile, device_id)
                colord_install = result
            if not device_id or result is not True:
                gcm_import = bool(which("gcm-import"))
                if gcm_import:
                    self._install_profile_gcm(profile)
                    # gcm-import doesn't seem to return a useful exit code or
                    # stderr output, so check for our profile
                    profilename = os.path.basename(profile.filename)
                    for dirname in defaultpaths.ICCPROFILES_HOME:
                        profile_install_path = os.path.join(dirname, profilename)
                        if os.path.isfile(profile_install_path):
                            colord_install = Warn(lang.getstr("profile.import.success"))
                            break
        if which("oyranos-monitor") and self.check_display_conf_oy_compat(
            getcfg("display.number")
        ):
            if device_id:
                profile_name = re.sub(r"[- ]", "_", device_id.lower()) + ".icc"
            else:
                profile_name = None
            result = self._install_profile_oy(
                profile_path, profile_name, capture_output, skip_scripts, silent
            )
            oy_install = result
        if argyll_install is not True and (
            (colord_install and not isinstance(colord_install, colord.CDError))
            or oy_install is True
        ):
            # Ignore Argyll install errors if colord or Oyranos install was
            # succesful
            argyll_install = None
        # Check if atleast one of our profile install methods did return a
        # result that is not an error
        for result in (argyll_install, colord_install, oy_install):
            check = result is True or isinstance(result, Warning)
            if check:
                break
        # Only go on to create profile loader if profile loading on login
        # isn't disabled in the config file, and we are not under Mac OS X
        # (no loader required  there), and if atleast one of our profile
        # install methods did return a result that is not an error
        if getcfg("profile.load_on_login") and sys.platform != "darwin" and check:
            # Create profile loader. Failing to create it is a critical error
            # under Windows if calibration loading isn't handled by the OS
            # (this is checked), and also under Linux if colord profile install
            # failed (colord handles loading otherwise)
            check = sys.platform == "win32" or (
                not colord_install or isinstance(colord_install, colord.CDError)
            )
            if getcfg("profile.install_scope") == "l" and sys.platform != "win32":
                # We need a system-wide config file to store the path to
                # the Argyll binaries for the profile loader
                if not config.makecfgdir("system", self) or (
                    not config.writecfg("system", self) and check
                ):
                    # If the system-wide config dir could not be created,
                    # or the system-wide config file could not be written,
                    # error out if under Linux and colord profile install failed
                    return Error(lang.getstr("error.autostart_system"))
            if sys.platform == "win32":
                loader_install = self._install_profile_loader_win32(silent)
            else:
                loader_install = self._install_profile_loader_xdg(silent)
            if loader_install is not True and check:
                return loader_install
        # Check if atleast one of our profile install methods returned a result
        for result in (argyll_install, colord_install, oy_install):
            if result is not None:
                return argyll_install, colord_install, oy_install, loader_install
        if not result:
            # This should never happen
            result = Error(lang.getstr("profile.install.error"))
        return result

    def _install_profile_argyll(
        self, profile_path, capture_output=False, skip_scripts=False, silent=False
    ):
        """Install profile using dispwin.

        Args:
            profile_path (str): The path to the profile to install.
            capture_output (bool): Whether to capture the output of the
                command.
            skip_scripts (bool): Whether to skip running scripts.
            silent (bool): Whether to suppress output messages.

        Return:
            str | bool | Exception: The profile path, an error or False.

        """
        if False:  # if sys.platform == "darwin":  # NEVER
            # Alternate way of 'installing' the profile under OS X by just
            # copying it
            profiles = os.path.join("Library", "ColorSync", "Profiles")
            profile_install_path = os.path.join(
                profiles, os.path.basename(profile_path)
            )
            network = os.path.join(os.path.sep, "Network", profiles)
            if getcfg("profile.install_scope") == "l":
                profile_install_path = os.path.join(os.path.sep, profile_install_path)
            elif getcfg("profile.install_scope") == "n" and os.path.isdir(network):
                profile_install_path = os.path.join(network, profile_install_path)
            else:
                profile_install_path = os.path.join(
                    os.path.expanduser("~"), profile_install_path
                )
            cmd, args = "cp", ["-f", profile_path, profile_install_path]
            result = self.exec_cmd(
                cmd,
                args,
                capture_output,
                low_contrast=False,
                skip_scripts=skip_scripts,
                silent=silent,
                asroot=getcfg("profile.install_scope") in ("l", "n"),
            )
            if not isinstance(result, Exception) and result:
                self.output = ["Installed"]
        else:
            cmd, args = self.prepare_dispwin(None, profile_path, True)
            if not isinstance(cmd, Exception):
                profile_path = args[-1]
                if sys.platform == "win32" and sys.getwindowsversion() >= (6,):
                    # Set/unset per-user profiles under Vista / Windows 7
                    idx = getcfg("display.number") - 1
                    try:
                        device0 = util_win.get_display_device(idx, exception_cls=None)
                        devicea = util_win.get_display_device(idx, True)
                    except Exception as exception:
                        self.log(f"util_win.get_display_device({idx}):", exception)
                    else:
                        per_user = "-Sl" not in args
                        for i, device in enumerate((device0, devicea)):
                            if not device:
                                self.log(
                                    "Warning: There is no {} display "
                                    "device to {} per-user profiles".format(
                                        "1st" if i == 0 else "active",
                                        "enable" if per_user else "disable",
                                    )
                                )
                                continue
                            try:
                                util_win.enable_per_user_profiles(
                                    per_user, devicekey=device.DeviceKey
                                )
                            except Exception as exception:
                                self.log(
                                    f"util_win.enable_per_user_profiles({per_user}, "
                                    f"devicekey={device.DeviceKey!r}): "
                                    f"{exception}"
                                )
                if "-Sl" in args and (
                    sys.platform != "darwin"
                    or intlist(platform.mac_ver()[0].split(".")) >= [10, 6]
                ):
                    # If a 'system' install is requested under Linux,
                    # Mac OS X >= 10.6 or Windows,
                    # install in 'user' scope first because a system-wide install
                    # doesn't also set it as current user profile on those systems
                    # (on Mac OS X < 10.6, we can use ColorSyncScripting to set it).
                    # It has the small drawback under Linux and OS X 10.6 that
                    # it will copy the profile to both the user and system-wide
                    # locations, though, which is not a problem under Windows as
                    # they are the same.
                    args.remove("-Sl")
                    result = self.exec_cmd(
                        cmd,
                        args,
                        capture_output,
                        low_contrast=False,
                        skip_scripts=skip_scripts,
                        silent=silent,
                    )
                    output = list(self.output)
                    args.insert(0, "-Sl")
                else:
                    output = None
                    result = True
                if not isinstance(result, Exception) and result:
                    result = self.exec_cmd(
                        cmd,
                        args,
                        capture_output,
                        low_contrast=False,
                        skip_scripts=skip_scripts,
                        silent=silent,
                    )
            else:
                result = cmd
        if not isinstance(result, Exception) and result is not None:
            result = False
            for line in output or self.output:
                if "Installed" in line:
                    if (
                        sys.platform == "darwin"
                        and "-Sl" in args
                        and intlist(platform.mac_ver()[0].split(".")) < [10, 6]
                    ):
                        # The profile has been installed, but we need a little
                        # help from AppleScript to actually make it the default
                        # for the current user. Only works under Mac OS < 10.6
                        n = getcfg("display.number")
                        path = os.path.join(
                            os.path.sep,
                            "Library",
                            "ColorSync",
                            "Profiles",
                            os.path.basename(args[-1]),
                        )
                        applescript = [
                            'tell app "ColorSyncScripting"',
                            f'set displayProfile to POSIX file "{path}" as alias',
                            f"set display profile of display {n:d} to displayProfile",
                            "end tell",
                        ]
                        try:
                            retcode, output, errors = osascript(applescript)
                        except Exception as exception:
                            self.log(exception)
                        else:
                            if errors.strip():
                                self.log(f"osascript error: {errors}")
                            else:
                                result = True
                        break
                    if False:  # if sys.platform == "darwin":  # NEVER
                        # After 'installing' a profile under Mac OS X by just
                        # copying it, show system preferences
                        applescript = [
                            'tell application "System Preferences"',
                            "activate",
                            "set current pane to pane id "
                            '"com.apple.preference.displays"',
                            "reveal (first anchor of current pane whose name is "
                            '"displaysColorTab")',
                            # This needs access for assistive devices enabled
                            # 'tell application "System Events"',
                            # 'tell process "System Preferences"',
                            # 'select row 2 of table 1 of scroll area 1 of group 1 of '
                            # 'tab group 1 of window "<Display name from EDID here>"',
                            # 'end tell',
                            # 'end tell',
                            "end tell",
                        ]
                        try:
                            retcode, output, errors = osascript(applescript)
                        except Exception as exception:
                            self.log(exception)
                        else:
                            if errors.strip():
                                self.log(f"osascript error: {errors}")
                            else:
                                result = True
                    else:
                        result = True
                    break
            if not result and self.errors:
                result = Error("".join(self.errors).strip())
            else:
                result = profile_path
        # DO NOT call wrapup() here, it'll remove the profile in the temp
        # directory before dispwin can get a hold of it when running with UAC
        # under Windows, because that makes the call to dispwin run in a
        # separate thread. DisplayCAL.MainFrame.profile_finish_consumer calls
        # DisplayCAL.MainFrame.start_timers(True) after displaying the result
        # message which takes care of cleanup.
        return result

    def _install_profile_colord(self, profile, device_id):
        """Install profile using colord.

        Args:
            profile (ICCProfile): The ICCProfile object to install.
            device_id (str): The device ID to use for installation.

        Returns:
            bool | colord.CDError: True if the profile was successfully
                installed, or a colord.CDError if an error occurred.
        """
        self.log(f"{APPNAME}: Trying device ID {device_id}")
        try:
            colord.install_profile(device_id, profile, logfn=self.log)
        except Exception as exception:
            self.log(exception)
            return exception
        return True

    def _attempt_install_profile_colord(self, profile, device_id=None):
        """Attempt to install a profile using colord with various quirks.

        Args:
            profile (ICCProfile): The ICCProfile object to install.
            device_id (str, optional): The device ID to use for installation.

        Returns:
            None | bool | colord.CDError: True if the profile was successfully
                installed, None if the device ID was not found, or a
                colord.CDError or colord.CDObjectQueryError if an error
                occurred.
        """
        if not device_id:
            device_id = self.get_device_id(quirk=False, query=True)
        if not device_id:
            return None
        result = False
        # Try a range of possible device IDs
        device_ids = [
            device_id,
            self.get_device_id(quirk=True, truncate_edid_strings=True),
            self.get_device_id(quirk=True, use_serial_32=False),
            self.get_device_id(
                quirk=True, use_serial_32=False, truncate_edid_strings=True
            ),
            self.get_device_id(quirk=True),
            self.get_device_id(quirk=False, truncate_edid_strings=True),
            self.get_device_id(quirk=False, use_serial_32=False),
            self.get_device_id(
                quirk=False, use_serial_32=False, truncate_edid_strings=True
            ),
            # Try with manufacturer omitted
            self.get_device_id(omit_manufacturer=True),
            self.get_device_id(truncate_edid_strings=True, omit_manufacturer=True),
            self.get_device_id(use_serial_32=False, omit_manufacturer=True),
            self.get_device_id(
                use_serial_32=False,
                truncate_edid_strings=True,
                omit_manufacturer=True,
            ),
        ]
        for device_id in dict.fromkeys(device_ids):
            if not device_id:
                continue
            # NOTE: This can block
            result = self._install_profile_colord(profile, device_id)
            if isinstance(result, colord.CDObjectQueryError):
                # Device ID was not found, try next one
                continue
            # Either returned ok or there was another error
            break
        return result

    def _install_profile_gcm(self, profile):
        """Install profile using gcm-import.

        Args:
            profile (ICCProfile): The ICCProfile object to install.

        Returns:
            None: If the profile was successfully installed or already exists.
        """
        if which("colormgr"):
            # Check if profile already exists in database
            try:
                colord.get_object_path("icc-" + hexlify(profile.ID).decode(), "profile")
            except colord.CDObjectNotFoundError:
                # Profile not in database
                pass
            except colord.CDError as exception:
                self.log(exception)
            else:
                # Profile already in database, nothing to do
                return
        # gcm-import will check if the profile is already in the database
        # (based on profile ID), but will fail to overwrite a profile with the
        # same name. We need to remove those profiles so gcm-import can work.
        profilename = os.path.basename(profile.filename)
        for dirname in defaultpaths.ICCPROFILES_HOME:
            profile_install_path = os.path.join(dirname, profilename)
            if (
                os.path.isfile(profile_install_path)
                and profile_install_path != profile.filename
            ):
                try:
                    send2trash([profile_install_path])
                except OSError as exc:
                    self.log(exc)
                else:
                    # Give colord time to recognize that the profile was
                    # removed, otherwise gcm-import may complain if it's
                    # a profile that was already in the database
                    sleep(3)
        # Run gcm-import
        cmd, args = which("gcm-import"), [profile.filename]
        # gcm-import does not seem to return a useful exit code (it's always 1)
        # or stderr output
        self.exec_cmd(cmd, args, capture_output=True, skip_scripts=True)

    def _install_profile_oy(
        self,
        profile_path,
        profile_name=None,
        capture_output=False,
        skip_scripts=False,
        silent=False,
    ):
        """Install profile using oyranos-monitor.

        Args:
            profile_path (str): Path to the profile file to install.
            profile_name (str, optional): Name to use for the installed
                profile. Defaults to None, in which case the basename of the
                profile file is used.
            capture_output (bool, optional): If True, captures the output of
                the command. Defaults to False.
            skip_scripts (bool, optional): If True, skips running scripts.
                Defaults to False.
            silent (bool, optional): If True, suppresses error messages.

        Returns:
            bool or Error: True on success, Error on failure.
        """
        display = self.displays[
            max(0, min(len(self.displays) - 1, getcfg("display.number") - 1))
        ]
        x, y = [pos.strip() for pos in display.split("@")[-1].split(",")[0:2]]
        if getcfg("profile.install_scope") == "l":
            # If system-wide install, copy profile to
            # /var/lib/color/icc/devices/display
            var_icc = "/var/lib/color/icc/devices/display"
            if not profile_name:
                profile_name = os.path.basename(profile_path)
            profile_install_path = os.path.join(var_icc, profile_name)
            result = self.exec_cmd(
                "mkdir",
                ["-p", os.path.dirname(profile_install_path)],
                capture_output=True,
                low_contrast=False,
                skip_scripts=True,
                silent=True,
                asroot=True,
            )
            if not isinstance(result, Exception) and result:
                result = self.exec_cmd(
                    "cp",
                    ["-f", profile_path, profile_install_path],
                    capture_output=True,
                    low_contrast=False,
                    skip_scripts=True,
                    silent=True,
                    asroot=True,
                )
        else:
            result = True
            dirname = None
            for dirname in defaultpaths.ICCPROFILES_DISPLAY_HOME:
                if os.path.isdir(dirname):
                    # Use the first one that exists
                    break
                dirname = None
            if not dirname:
                # Create the first one in the list
                dirname = defaultpaths.ICCPROFILES_DISPLAY_HOME[0]
                try:
                    os.makedirs(dirname)
                except Exception as exception:
                    self.log(exception)
                    result = False
            if result is not False:
                profile_install_path = os.path.join(
                    dirname, os.path.basename(profile_path)
                )
                try:
                    shutil.copyfile(profile_path, profile_install_path)
                except Exception as exception:
                    self.log(exception)
                    result = False
        if not isinstance(result, Exception) and result is not False:
            cmd = which("oyranos-monitor")
            args = ["-x", x, "-y", y, profile_install_path]
            result = self.exec_cmd(
                cmd,
                args,
                capture_output,
                low_contrast=False,
                skip_scripts=skip_scripts,
                silent=silent,
                working_dir=False,
            )
        # if getcfg("profile.install_scope") == "l":
        # result = self.exec_cmd(cmd, args,
        # capture_output,
        # low_contrast=False,
        # skip_scripts=skip_scripts,
        # silent=silent,
        # asroot=True,
        # working_dir=False)
        if not result and self.errors:
            result = Error("".join(self.errors).strip())
        return result

    def _install_profile_loader_win32(self, silent=False):
        """Install profile loader.

        Args:
            silent (bool): If True, suppresses error messages.

        Returns:
            bool or Warning: True on success, Warning on error.
        """
        if (
            sys.platform == "win32"
            and sys.getwindowsversion() >= (6, 1)
            and util_win.calibration_management_isenabled()
        ):
            self._uninstall_profile_loader_win32()
            return True
        # Must return either True on success or an Exception object on error
        result = True
        # Remove outdated (pre-0.5.5.9) profile loaders
        display_no = self.get_display()
        name = f"{APPNAME} Calibration Loader (Display {display_no})"
        if AUTOSTART_HOME:
            loader_v01b = os.path.join(AUTOSTART_HOME, f"dispwin-d{display_no}-c-L.lnk")
            if os.path.exists(loader_v01b):
                try:
                    # delete v0.1b loader
                    os.remove(loader_v01b)
                except Exception as exception:
                    self.log(
                        "Warning - could not remove old "
                        f"v0.1b calibration loader '{loader_v01b}': {exception}"
                    )
            loader_v02b = os.path.join(AUTOSTART_HOME, f"{name}.lnk")
            if os.path.exists(loader_v02b):
                try:
                    # delete v02.b/v0.2.1b loader
                    os.remove(loader_v02b)
                except Exception as exception:
                    self.log(
                        "Warning - could not remove old "
                        f"v0.2b calibration loader '{loader_v02b}': {exception}"
                    )
            loader_v0558 = os.path.join(AUTOSTART_HOME, name + ".lnk")
            if os.path.exists(loader_v0558):
                try:
                    # delete v0.5.5.8 user loader
                    os.remove(loader_v0558)
                except Exception as exception:
                    self.log(
                        "Warning - could not remove old "
                        f"v0.2b calibration loader '{loader_v02b}': {exception}"
                    )
        if AUTOSTART:
            loader_v0558 = os.path.join(AUTOSTART, f"{name}.lnk")
            if os.path.exists(loader_v0558):
                try:
                    # delete v0.5.5.8 system loader
                    os.remove(loader_v0558)
                except Exception as exception:
                    self.log(
                        "Warning - could not remove old "
                        f"v0.2b calibration loader '{loader_v02b}': {exception}"
                    )
        # Create unified loader
        name = f"{APPNAME} Profile Loader"
        if AUTOSTART:
            autostart_lnkname = os.path.join(AUTOSTART, name + ".lnk")
        if AUTOSTART_HOME:
            autostart_home_lnkname = os.path.join(AUTOSTART_HOME, name + ".lnk")
        loader_args = []
        if os.path.basename(EXE).lower() in ("python.exe", "pythonw.exe"):
            cmd = os.path.join(EXEDIR, "pythonw.exe")
            pyw = os.path.normpath(
                os.path.join(PYDIR, "..", f"{APPNAME}-apply-profiles.pyw")
            )
            if os.path.exists(pyw):
                # Running from source
                loader_args.append(pyw)
            else:
                # Regular install
                loader_args.append(
                    get_data_path(os.path.join("scripts", f"{APPNAME}-apply-profiles"))
                )
        else:
            cmd = os.path.join(PYDIR, f"{APPNAME}-apply-profiles.exe")

        not_main_thread = current_thread() != main_thread()
        if not_main_thread:
            # If running in a thread, need to call pythoncom.CoInitialize
            pythoncom.CoInitialize()

        from displaycal.system.windows import taskscheduler

        try:
            ts = taskscheduler.TaskScheduler()
        except Exception as exception:
            print("Warning - could not access task scheduler:", exception)
            ts = None
            task = None
        else:
            task = ts.query_task(f"{APPNAME} Profile Loader Launcher")

        elevate = getcfg(
            "profile.install_scope"
        ) == "l" and sys.getwindowsversion() >= (6,)

        loader_lockfile = os.path.join(
            config.CONFIG_HOME, APPBASENAME + "-apply-profiles.lock"
        )
        loader_running = os.path.isfile(loader_lockfile)

        if not loader_running or (not task and elevate):
            # Launch profile loader if not yet running, or restart if no task
            # and going to elevate (launching profile loader with elevated
            # privileges will try to create scheduled task so we can run
            # elevated at login without UAC prompt)
            errmsg = "Warning - could not launch profile loader"
            if elevate:
                errmsg += " with elevated privileges"
            try:
                shell_exec(
                    cmd,
                    [*loader_args, "--skip"],
                    operation="runas" if elevate else "open",
                    wait_for_idle=True,
                )
            except pywintypes.error as exception:
                if exception.args[0] == winerror.ERROR_CANCELLED:
                    errmsg += " (user cancelled)"
                else:
                    errmsg += " " + safe_str(exception)
                print(errmsg)

        if task or (ts and ts.query_task(f"{APPNAME} Profile Loader Launcher")):
            if not_main_thread:
                pythoncom.CoUninitialize()
            return True

        try:
            scut = pythoncom.CoCreateInstance(
                win32com_shell.CLSID_ShellLink,
                None,
                pythoncom.CLSCTX_INPROC_SERVER,
                win32com_shell.IID_IShellLink,
            )
            scut.SetPath(cmd)
            if len(loader_args) == 1:
                scut.SetWorkingDirectory(PYDIR)
            if os.path.basename(cmd) == f"{APPNAME}-apply-profiles.exe":
                scut.SetIconLocation(cmd, 0)
            else:
                scut.SetIconLocation(
                    get_data_path(
                        os.path.join("theme", "icons", f"{APPNAME}-apply-profiles.ico")
                    ),
                    0,
                )
            scut.SetArguments(sp.list2cmdline(loader_args))
            scut.SetShowCmd(win32con.SW_SHOWDEFAULT)
            if is_superuser():
                if AUTOSTART:
                    try:
                        scut.QueryInterface(pythoncom.IID_IPersistFile).Save(
                            autostart_lnkname, 0
                        )
                    except Exception as exception:
                        if not silent:
                            result = Warning(
                                lang.getstr("error.autostart_creation", AUTOSTART)
                                + "\n"
                                + str(exception)
                            )
                    # Now try user scope
                elif not silent:
                    result = Warning(lang.getstr("error.autostart_system"))
            if AUTOSTART_HOME:
                if AUTOSTART and os.path.isfile(autostart_lnkname):
                    # Remove existing user loader
                    if os.path.isfile(autostart_home_lnkname):
                        os.remove(autostart_home_lnkname)
                else:
                    # Only create user loader if no system loader
                    try:
                        scut.QueryInterface(pythoncom.IID_IPersistFile).Save(
                            autostart_home_lnkname, 0
                        )
                    except Exception as exception:
                        if not silent:
                            result = Warning(
                                lang.getstr("error.autostart_creation", AUTOSTART_HOME)
                                + "\n"
                                + str(exception)
                            )
            elif not silent:
                result = Warning(lang.getstr("error.autostart_user"))
        except Exception as exception:
            if not silent:
                result = Warning(
                    lang.getstr("error.autostart_creation", AUTOSTART_HOME)
                    + "\n"
                    + str(exception)
                )
        finally:
            if not_main_thread:
                # If running in a thread, need to call pythoncom.CoUninitialize
                pythoncom.CoUninitialize()
        return result

    def _uninstall_profile_loader_win32(self):
        """Uninstall profile loader.

        Returns:
            bool: True if the uninstallation was successful, False otherwise.
        """
        name = f"{APPNAME} Profile Loader"
        if AUTOSTART and is_superuser():
            autostart_lnkname = os.path.join(AUTOSTART, name + ".lnk")
            if os.path.exists(autostart_lnkname):
                try:
                    os.remove(autostart_lnkname)
                except Exception as exception:
                    self.log(autostart_lnkname, exception)
        if AUTOSTART_HOME:
            autostart_home_lnkname = os.path.join(AUTOSTART_HOME, name + ".lnk")
            if os.path.exists(autostart_home_lnkname):
                try:
                    os.remove(autostart_home_lnkname)
                except Exception as exception:
                    self.log(autostart_home_lnkname, exception)
        return True

    def _install_profile_loader_xdg(self, silent=False):
        """Install profile loader.

        Args:
            silent (bool): If True, suppresses error messages.

        Returns:
            bool or Warning: True on success, Warning on error.
        """
        # See http://standards.freedesktop.org/autostart-spec
        # Must return either True on success or an Exception object on error
        result = True
        # Remove wrong-cased entry potentially created by DisplayCAL < 3.1.6
        name = f"z-{APPNAME}-apply-profiles"
        desktop_file_path = os.path.join(AUTOSTART_HOME, f"{name}.desktop")
        if os.path.exists(desktop_file_path):
            try:
                os.remove(desktop_file_path)
            except Exception:
                result = Warning(
                    lang.getstr("error.autostart_remove_old", desktop_file_path)
                )
        # Create unified loader
        # Prepend 'z' so our loader hopefully loads after
        # possible nvidia-settings entry (which resets gamma table)
        name = f"z-{APPNAME.lower()}-apply-profiles"
        desktop_file_path = os.path.join(AUTOSTART_HOME, f"{name}.desktop")
        system_desktop_file_path = os.path.join(AUTOSTART, f"{name}.desktop")
        try:
            # Create user loader, even if we later try to
            # move it to the system-wide location so that at least
            # the user loader is present if the move to the system
            # dir fails
            if not os.path.exists(AUTOSTART_HOME):
                os.makedirs(AUTOSTART_HOME)

            desktop_file_buffer = []
            desktop_file_buffer.append("[Desktop Entry]")
            desktop_file_buffer.append("Version=1.0")
            desktop_file_buffer.append("Encoding=UTF-8")
            desktop_file_buffer.append("Type=Application")
            desktop_file_buffer.append(f"Name={APPNAME} ICC Profile Loader")
            desktop_file_buffer.append(
                "Comment={}".format(
                    lang.getstr("calibrationloader.description", lcode="en")
                )
            )
            if lang.getcode() != "en":
                desktop_file_buffer.append(
                    "Comment[{}]={}".format(
                        lang.getcode(),
                        lang.getstr("calibrationloader.description"),
                    )
                )
            pyw = os.path.normpath(
                os.path.join(PYDIR, "..", f"{APPNAME}-apply-profiles.pyw")
            )
            icon = f"{APPNAME.lower()}-apply-profiles"
            if os.path.exists(pyw):
                # Running from source
                icon = get_data_path(f"theme/icons/256x256/{icon}.png")
                executable = pyw
            else:
                # Regular install
                executable = f"{APPNAME.lower()}-apply-profiles"
            desktop_file_buffer.append(f"Icon={icon}")
            desktop_file_buffer.append(f"Exec={executable}")
            desktop_file_buffer.append("Terminal=false")
            with open(desktop_file_path, "w") as desktop_file:
                desktop_file.write("\n".join(desktop_file_buffer))
        except Exception as exception:
            if not silent:
                result = Warning(
                    lang.getstr("error.autostart_creation", desktop_file_path)
                    + "\n"
                    + str(exception)
                )
        else:
            if (
                getcfg("profile.install_scope") == "l"
                and AUTOSTART
                and (
                    # Move system-wide loader
                    self.exec_cmd(
                        "mkdir",
                        ["-p", AUTOSTART],
                        capture_output=True,
                        low_contrast=False,
                        skip_scripts=True,
                        silent=True,
                        asroot=True,
                    )
                    is not True
                    or self.exec_cmd(
                        "mv",
                        ["-f", desktop_file_path, system_desktop_file_path],
                        capture_output=True,
                        low_contrast=False,
                        skip_scripts=True,
                        silent=True,
                        asroot=True,
                    )
                    is not True
                )
                and not silent
            ):
                result = Warning(
                    lang.getstr("error.autostart_creation", system_desktop_file_path)
                )
        return result
