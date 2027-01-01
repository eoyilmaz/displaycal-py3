"""Run the ArgyllCMS tools and interact with them."""

from __future__ import annotations

import codecs
import contextlib
import ctypes
import datetime
import getpass
import math
import os
import re
import shutil
import subprocess as sp
import sys
import tempfile
import textwrap
import threading
import traceback
from functools import partial
from hashlib import md5
from threading import current_thread
from time import sleep, time

from displaycal import config
from displaycal import localization as lang
from displaycal.argyll.cgats import extract_cal_from_profile, verify_cgats
from displaycal.argyll.options import get_arg
from displaycal.argyll.tools import (
    get_argyll_util,
    get_argyll_utilname,
    make_argyll_compatible_path,
)
from displaycal.argyll.xicclu import printcmdline
from displaycal.color.cgats import (
    CGATS,
    CGATSError,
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
    ISAPP,
    SCRIPT_EXT,
    get_data_path,
    getcfg,
)
from displaycal.icc_profile import (
    ICCProfile,
    ICCProfileInvalidError,
    VideoCardGammaTableType,
)
from displaycal.log import LOG, DummyLogger, LogFile, get_file_logger
from displaycal.meta import NAME as APPNAME
from displaycal.options import DEBUG, VERBOSE
from displaycal.pattern_generators import madvr
from displaycal.pattern_generators.control import get_pattern_geometry
from displaycal.pattern_generators.patterngenerators import (
    WebWinHTTPPatternGeneratorServer,
)
from displaycal.system.linux import colord
from displaycal.system.macos.videolut import reload_black_videoluts
from displaycal.system.sudo import Sudo
from displaycal.utils import audio
from displaycal.utils.debughelpers import (
    Error,
    UnloggedError,
    UnloggedInfo,
    UnloggedWarning,
    show_error_dialog,
)
from displaycal.utils.file_checks import check_create_dir, check_file_isfile
from displaycal.utils.os_util import make_win32_compatible_long_path, quote_args, which
from displaycal.utils.pipe_process import EOF, TIMEOUT, PipeProcess
from displaycal.utils.qt import running_qt_application
from displaycal.utils.streams import EncodedWriter, Files, LineBufferedStream
from displaycal.utils.streams import StringIOu as StringIO
from displaycal.utils.strings import safe_basestring, safe_str, strtr
from displaycal.worker.output import FilteredStream, ProgressFilter

if sys.platform == "win32":
    import win32api
    import win32event

    from displaycal.system.windows.util import run_as_admin

if sys.platform == "darwin":
    from displaycal.system.macos.util import (
        mac_terminal_do_script,
        mac_terminal_set_colors,
    )

if sys.platform not in ("darwin", "win32"):
    from displaycal.defaultpaths import XDG_DATA_HOME

    try:
        from displaycal.system.linux.dbus_util import (
            BUSTYPE_SESSION,
            DBusException,
            DBusObject,
            dbus_session,
            dbus_system,
        )
    except ImportError:
        dbus_session = None
        dbus_system = None

# How often a keystroke that keeps failing to send is logged in full, see
# Worker._send_pending_buffer()
SEND_FAILURE_LOG_INTERVAL = 10


# How long (in seconds) an aborted measurement command gets to exit on its own
# before it is terminated, see Worker._get_abort_timeout()
ABORT_TIMEOUT = 20


ABORT_TIMEOUT_INSTRUMENT_SETUP = 10


workers = []


WAIT_FILE_TEMPLATE = """# coding=utf-8
import os, sys, time
if sys.platform != "win32":
    print(*(["\\nCurrent RGB"] + sys.argv[1:]))
abortfilename = os.path.join(r"{script_dir}", ".abort")
okfilename = os.path.join(r"{script_dir}", ".ok")
while True:
    if os.path.isfile(abortfilename):
        break
    if os.path.isfile(okfilename):
        try:
            os.remove(okfilename)
        except OSError as e:
            pass
        else:
            break
    time.sleep(0.001)
"""


def get_python_and_pythonpath():
    """Return (system) python and pythonpath."""
    # Determine the path of python, and python module search paths
    # If we are running 'frozen', expect python.exe in the same directory
    # as the packed executable.
    # py2exe: The python executable can be included via setup script by
    # adding it to 'data_files'
    pythonpath = list(sys.path)
    dirname = os.path.dirname(sys.executable)
    if sys.platform == "win32":
        if getattr(sys, "frozen", False):
            pythonpath = [dirname]
            # If we are running 'frozen', add library.zip and lib\library.zip
            # to sys.path
            # py2exe: Needs appropriate 'zipfile' option in setup script and
            # 'bundle_files' 3
            pythonpath.append(os.path.join(dirname, "library.zip"))
            pythonpath.append(os.path.join(dirname, "library.zip", "displaycal"))
            if os.path.isdir(os.path.join(dirname, "lib")):
                dirname = os.path.join(dirname, "lib")
                pythonpath.append(os.path.join(dirname, "library.zip"))
                pythonpath.append(os.path.join(dirname, "library.zip", "displaycal"))
        python = os.path.join(dirname, "python.exe")
    # Linux / Mac OS X
    elif ISAPP:
        python = os.path.join(dirname, "python")
    else:
        paths = os.defpath.split(os.pathsep)
        python = (
            which("python3.7", paths)
            or which("python3.6", paths)
            or "/usr/bin/env python"
        )
    return (python, pythonpath)


class ProcessMixin:
    """Run commands, talk to them and keep their output."""

    def _init_sounds(self, dummy=False) -> None:
        """Initialize sounds for measurement and commit actions.

        Args:
            dummy (bool): If True, use dummy sounds instead of actual sound
                files.
        """
        if dummy:
            self.measurement_sound = audio.DummySound()
            self.commit_sound = audio.DummySound()
        else:
            # Sounds when measuring
            # Needs to be stereo!
            self.measurement_sound = audio.Sound(get_data_path("beep.wav"))
            self.commit_sound = audio.Sound(get_data_path("camera_shutter.wav"))

    def authenticate(self, cmd):
        """Athenticate (using sudo) for a given command.

        The return value will either be True (authentication successful and
        command allowed), False (in case of the user cancelling the password
        dialog), None (Windows or running as root) or an error.

        Args:
            cmd (str): The command to authenticate for.

        Returns:
            bool or None or Error: True if authentication was successful and
                the command is allowed, False if the user cancelled the dialog,
                None if running on Windows or as root, or an Error if the
                command is not allowed or an error occurred during
                authentication.
        """
        if sys.platform == "win32" or os.geteuid() == 0:
            return None
        self.auth_timestamp = 0
        ocmd = cmd
        if cmd and not os.path.isabs(cmd):
            cmd = get_argyll_util(ocmd)
            if not cmd:
                cmd = which(ocmd)
        if not cmd or not os.path.isfile(cmd):
            return Error(lang.getstr("file.missing", ocmd))
        result = True
        if not self.sudo:
            self.sudo = Sudo()
            if not self.sudo:
                result = Error(lang.getstr("file.missing", "sudo"))
        if result is True:
            pwd = self.pwd
            args = [cmd, "-?"]
            if not pwd or not self.sudo.is_allowed(args, pwd):
                # If no password was previously available, or if the requested
                # command cannot be run via sudo regardless of password (we check
                # this with sudo -l <command>), we ask for a password.
                print(lang.getstr("auth"))
                result, pwd = self.sudo.authenticate(args, self.password_prompt)
                if result:
                    self.pwd = pwd
                    result = True
                elif result is False:
                    print(lang.getstr("aborted"))
                else:
                    result = Error(result)
            if result is True:
                self.auth_timestamp = time()
        return result

    @property
    def pwd(self):
        """Return the password for sudo authentication.

        Returns:
            str: The decoded password string.
        """
        return codecs.decode(
            self._pwdstr[10:]
            .ljust(int(math.ceil(len(self._pwdstr[10:]) / 4.0) * 4), "=")
            .encode(),
            "base64",
        ).decode("utf-8")

    @pwd.setter
    def pwd(self, pwd):
        """Set the password for sudo authentication.

        Args:
            pwd (str): The password to set.
        """
        encoded_user_name = codecs.encode(
            md5(getpass.getuser().encode()).hexdigest().encode(),  # noqa: S324
            "base64",
        )[:5].decode("utf-8")
        encoded_pwd = (
            codecs.encode(pwd.encode(), "base64").decode("utf-8").rstrip("=\n")
        )
        self._pwdstr = f"/tmp/{encoded_user_name}{encoded_pwd}"  # noqa: S108

    def abort_all(self, confirm=False):
        """Abort all worker threads and subprocesses.

        Args:
            confirm (bool): If True, show a confirmation dialog before
                aborting.

        Returns:
            bool: True if at least one worker was aborted, False otherwise.
        """
        aborted = False
        for worker in workers:
            if not getattr(worker, "finished", True):
                worker.abort_subprocess(confirm)
                aborted = True
        return aborted

    def abort_subprocess(self, confirm=False):
        """Abort the current subprocess or thread.

        Args:
            confirm (bool): If True, show a confirmation dialog before
                aborting.
        """
        if getattr(self, "abort_requested", False):
            return
        self.abort_requested = True
        if confirm and getattr(self, "progress_wnd", None):
            confirmed = self.progress_wnd.confirm(
                lang.getstr("dialog.confirm_cancel"),
                lang.getstr("yes"),
                lang.getstr("no"),
                "dialog-warning",
            )
            if not confirmed:
                self.progress_wnd.keepGoing = True
                self.abort_requested = False
                return
        self.patch_count = 0
        self.subprocess_abort = True
        self.thread_abort = True
        if self.use_patterngenerator or self.use_madnet_tpg:
            abortfilename = os.path.join(self.tempdir, ".abort")
            open(abortfilename, "w").close()
        threading.Thread(
            target=self._quit_terminate, name="quit_terminate_cmd", daemon=True
        ).start()

    def _quit_terminate(self):
        """Terminate the subprocess and reset the abort state accordingly."""
        try:
            result = self.quit_terminate_cmd()
        except Exception as exception:
            self.log(traceback.format_exc(), fn=LOG)
            if running_qt_application() is not None:
                show_error_dialog(exception, str(exception))
            result = False
        thread = getattr(self, "thread", None)
        if not result or thread is None or not thread.is_alive():
            # Otherwise keep the abort active until the producer has finished.
            # There may not have been a subprocess to terminate yet, and
            # exec_cmd() must not carry on with the one it is about to start
            # (issue #1178). The flag is reset when the producer has finished.
            self.subprocess_abort = False
        if not result:
            self.thread_abort = False
            self.abort_requested = False
            if getattr(self, "progress_wnd", None):
                self.progress_wnd.Resume()

    def clear_cmd_output(self):
        """Clear any output from the last run command."""
        self.cmd = None
        self.cmdname = None
        self.retcode = -1
        self.output = []
        self.errors = []
        self.recent.clear()
        self.retrycount = 0
        self.lastmsg.clear()
        self.repeat = False
        self.send_buffer = None
        # Log interaction with Argyll tools
        if not hasattr(self, "logger") or (
            self.log_interaction and isinstance(self.logger, DummyLogger)
        ):
            self.logger = (
                get_file_logger("interact") if self.log_interaction else DummyLogger()
            )
        if (
            getattr(self, "thread", None)
            and self.thread.is_alive()
            and self.interactive
        ):
            self.logger.info("-" * 80)
        self.sessionlogfile = None
        self.madtpg_bw_lvl = None
        self.madtpg_fullscreen = None
        self.use_madvr = False
        self.use_madnet_tpg = False
        self.use_patterngenerator = False
        self.patch_sequence = False
        self.patch_count = 0
        self.patterngenerator_sent_count = 0
        self.exec_cmd_returnvalue = None
        self.tmpfiles = {}
        # Where the last wrapup() moved the files of a failed run, or None
        self.incomplete_run_path = None
        self.buffer = []
        self._detected_instrument = None
        self._detected_instrument_serial = None

    def exec_cmd(
        self,
        cmd,
        args=None,
        capture_output=False,
        low_contrast=True,
        skip_scripts=False,
        silent=False,
        asroot=False,
        log_output=True,
        shell=False,
        working_dir=None,
        dry_run=None,
        sessionlogfile=None,
        stream_output=False,
    ):
        """Execute a command.

        Return value is either True (succeed), False (failed), None (canceled)
        or an exception.

        Args:
            cmd (str): the full path of the command.
            args (list[str]): The arguments, if any.
            capture_output (bool): If True, swallows any output from the
                command and sets the 'output' and 'errors' properties of the
                Worker instance.
            low_contrast (bool): If True sets low contrast shell colors while
                the command is run.
            skip_scripts (bool): If True, skips the creation of shell scripts
                that allow re-running the command. Note that this is also
                controlled by a global config option and scripts will only be
                created if it evaluates to False.
            silent (bool): If True, skips most output and also most error
                dialogs (except unexpected failures).
            asroot (bool): If True, on Linux runs the command using sudo.
            log_output (bool): If True, logs any output if capture_output is
                also set.
            shell (bool): If True, runs the command in a shell.
            working_dir (str): Working directory. If None, will be determined
                from absulte path of last argument and last argument will be
                set to only the basename. If False, no working dir will be used
                and file arguments not changed.
            dry_run (bool): If True, does not run the command, but returns.
            sessionlogfile (str): If not None, the session log file to write.
            stream_output (bool): If True, processes the output while the command
                runs instead of afterwards. Always the case for the measurement
                commands and some others.
        """
        if args is None:
            args = []

        # convert all args to str if any are bytes
        for i, arg in enumerate(args):
            if isinstance(arg, bytes):
                args[i] = arg.decode("utf-8")

        # If dry_run is explicitly set to False, ignore dry_run config value
        dry_run = dry_run is not False and (dry_run or getcfg("dry_run"))
        if not capture_output:
            capture_output = False
            if sys.stdout and hasattr(sys.stdout, "isatty") and not sys.stdout.isatty():
                capture_output = True

        self.clear_cmd_output()
        if None in [cmd, args]:
            if VERBOSE >= 1 and not silent:
                print(lang.getstr("aborted"))
            return False
        self.cmd = cmd
        cmdname = os.path.splitext(os.path.basename(cmd))[0]
        self.cmdname = cmdname
        if "-?" not in args and cmdname == get_argyll_utilname("dispwin"):
            if "-I" in args or "-U" in args:
                if "-Sl" in args or "-Sn" in args:
                    # Root is required if installing a profile to a system
                    # location
                    asroot = True
            elif "-s" not in args and not self.calibration_loading_generally_supported:
                # Loading/clearing calibration not supported
                # Don't actually do it, pretend we were successful
                if "-V" in args:
                    self.output.append("IS loaded")
                self.retcode = 0
                return True
        if asroot:
            silent = False
        measure_cmds = (
            get_argyll_utilname("dispcal"),
            get_argyll_utilname("dispread"),
            get_argyll_utilname("spotread"),
        )
        process_cmds = (
            get_argyll_utilname("collink"),
            get_argyll_utilname("colprof"),
            get_argyll_utilname("targen"),
        )
        # Run commands through PipeProcess instead of subprocess.Popen if
        # any of these conditions apply
        stream_output = (
            args
            and "-?" not in args
            and (stream_output or cmdname in measure_cmds + process_cmds)
        )
        self.measure_cmd = "-?" not in args and cmdname in measure_cmds
        report_current_cal = cmdname == get_argyll_utilname("dispcal") and (
            "-r" in args or "-z" in args
        )
        if self.measure_cmd and not dry_run and sys.platform not in ("darwin", "win32"):
            # Inhibit session to prevent screensaver/powersaving etc.
            # Useful commands to figure out list of DBus interfaces:
            # dbus-send [--session|--system] \
            #   --dest=org.freedesktop.DBus  \
            #   --type=method_call           \
            #   --print-reply                \
            #   /org/freedesktop/DBus        \
            #   org.freedesktop.DBus.ListNames
            if dbus_session:
                desktop = os.getenv("XDG_CURRENT_DESKTOP", "").split(":")
                inhibit_reason = "Display device measurements"
                gnome_sm = "org.gnome.SessionManager"
                gnome_sm_xid = 0
                # GNOME SessionManager.Inhibit flags:
                # 1 Inhibit logging out
                # 2 Inhibit user switching
                # 4 Inhibit suspending
                # 8 Inhibit idle
                gnome_sm_flags = 1 | 2 | 4 | 8
                ifaces = getattr(self, "dbus_ifaces", None)
                if not ifaces:
                    ifaces = {
                        gnome_sm: {
                            "args": (
                                gnome_sm_xid,
                                inhibit_reason,
                                gnome_sm_flags,
                            ),
                            "uninhibit": "uninhibit",
                        },
                        "org.freedesktop.ScreenSaver": {"precedence": [gnome_sm]},
                        "org.freedesktop.PowerManagement.Inhibit": {
                            "precedence": [gnome_sm]
                        },
                    }
                    self.dbus_ifaces = ifaces
                for bus_name in ifaces:
                    iface_dict = ifaces[bus_name]
                    if bus_name.startswith("org.freedesktop."):
                        skip = False
                        for precedence in iface_dict.get("precedence", []):
                            if ifaces[precedence].get("cookie"):
                                # Already took care of inhibit
                                skip = True
                                break
                        if skip:
                            continue
                    else:
                        iface_domain = bus_name.split(".")[1]
                        if iface_domain.upper() not in desktop:
                            # Not current desktop environment
                            continue
                    object_path = "/" + bus_name.replace(".", "/")
                    other_path = iface_dict.get("path")
                    if other_path:
                        if other_path.startswith("/"):
                            object_path = other_path
                        else:
                            object_path += "/" + other_path
                    if iface_dict.get("cookie"):
                        continue
                    try:
                        iface = iface_dict.get("iface")
                        if not iface:
                            iface = DBusObject(BUSTYPE_SESSION, bus_name, object_path)
                        cookie = iface.inhibit(
                            APPNAME, *iface_dict.get("args", (inhibit_reason,))
                        )
                    except DBusException as exception:
                        # The user might be running a minimal Wayland environment
                        # without a screensaver or power management daemon
                        self.log(
                            f"{APPNAME}: Warning - could not inhibit "
                            f"{bus_name}: {exception}"
                        )
                        continue  # Skip to the next interface
                    iface_dict["iface"] = iface
                    iface_dict["cookie"] = cookie
                    self.log(f"{APPNAME}: Inhibited {bus_name}")
            else:
                self.log(
                    f"{APPNAME}: Warning - no D-Bus session bus - "
                    "cannot inhibit session, screensaver/powersaving may "
                    "still be active!"
                )
        profiling_inhibit = False
        display_profile = None
        if (
            sys.platform not in ("darwin", "win32")
            and self.measure_cmd
            and self._use_patternwindow
            and not dry_run
            and not report_current_cal
        ):
            # Preliminary Wayland support. This still needs a lot
            # of work as Argyll doesn't support Wayland natively yet,
            # so we use virtual display to drive our own patch window.
            # We need to make sure videoLUT is linear. Only way to
            # achieve this currently under Wayland is by using colord.

            # Inhibit display device to reset videoLUT to linear and profile
            # to none
            device_id = self.get_device_id(query=True)
            object_path = None
            if device_id:
                try:
                    object_path = colord.get_object_path(device_id, "device")
                except colord.CDError as exception:
                    self.log(exception)
            else:
                self.log(
                    f"{APPNAME}: Warning - couldn't get display device ID - "
                    "cannot inhibit display device!"
                )
            if dbus_system and object_path:
                # Use DBus interface to call ProfilingInhibit()
                try:
                    cd_device = colord.Device(object_path)
                    cd_device.profiling_inhibit()
                except (colord.CDError, DBusException) as exception:
                    self.log(f"{APPNAME}: Warning - Handled exception: {exception}")
                else:
                    profiling_inhibit = True
                    self.log(f"{APPNAME}: Inhibited display device", object_path)
            elif object_path:
                self.log(
                    f"{APPNAME}: Warning - no D-Bus system bus - "
                    "cannot inhibit display device!"
                )
            if not profiling_inhibit:
                # Fallback - install linear cal sRGB profile
                self.log(f"{APPNAME}: Temporarily installing sRGB profile...")
                display_profile = config.get_display_profile()
                self.srgb = srgb = ICCProfile.from_named_rgb_space("sRGB")
                # Date should not change so the ID stays the same.
                srgb.dateTime = datetime.datetime(2003, 0o1, 23, 0, 0, 0)
                srgb.tags.vcgt = VideoCardGammaTableType("", "vcgt")
                srgb.tags.vcgt.update(
                    {
                        "channels": 3,
                        "entryCount": 256,
                        "entrySize": 1,
                        "data": [
                            list(range(256)),
                            list(range(256)),
                            list(range(256)),
                        ],
                    }
                )
                srgb.setDescription(f"{APPNAME} Linear Calibration sRGB Profile")
                srgb.calculate_id()
                srgb.write(
                    os.path.join(
                        self.tempdir, f"{APPNAME} Linear Calibration sRGB Profile.icc"
                    )
                )
                cdinstall = self._attempt_install_profile_colord(srgb)
                if not cdinstall:
                    return Error(lang.getstr("calibration.reset_error"))
                if isinstance(cdinstall, Exception):
                    return UnloggedError(safe_str(cdinstall))
                self.log(f"{APPNAME}: Successfully assigned sRGB profile")
        self.use_patterngenerator = (
            self.measure_cmd
            and cmdname != get_argyll_utilname("spotread")
            and (
                config.get_display_name() == "Resolve"
                or (
                    config.get_display_name() == "Prisma"
                    and not DEFAULTS["patterngenerator.prisma.argyll"]
                )
                or self._use_patternwindow
            )
        )
        use_3dlut_override = (
            (
                (
                    self.use_patterngenerator
                    and config.get_display_name(None, True) == "Prisma"
                )
                or (
                    config.get_display_name(None, True) == "madVR"
                    and (sys.platform != "win32" or not getcfg("madtpg.native"))
                )
            )
            and cmdname == get_argyll_utilname("dispread")
            and "-V" in args
        )
        if use_3dlut_override:
            args.remove("-V")
        working_basename = None
        if args and args[-1].find(os.path.sep) > -1:
            working_basename = os.path.basename(args[-1])
            if cmdname not in (
                get_argyll_utilname("dispcal"),
                get_argyll_utilname("dispread"),
                get_argyll_utilname("colprof"),
                get_argyll_utilname("targen"),
                get_argyll_utilname("txt2ti3"),
            ):
                # Last arg is with extension
                working_basename = os.path.splitext(working_basename)[0]
            if working_dir is None:
                working_dir = os.path.dirname(args[-1])
        if working_dir is None:
            if self.use_patterngenerator:
                working_dir = self.create_tempdir()
            else:
                working_dir = self.tempdir
        if working_dir and not os.path.isdir(working_dir):
            working_dir = None
        if working_dir and working_dir == self.tempdir:
            # Get a list of files in the temp directory and their modification
            # times so we can determine later if anything has changed and we
            # should keep the files in case of errors
            for filename in os.listdir(working_dir):
                self.tmpfiles[filename] = os.stat(
                    os.path.join(working_dir, filename)
                ).st_mtime
        if (
            working_basename
            and working_dir == self.tempdir
            and not silent
            and log_output
            and not dry_run
        ):
            self.set_sessionlogfile(sessionlogfile, working_basename, working_dir)
        if not silent or VERBOSE >= 3:
            self.log("-" * 80)
            if self.sessionlogfile:
                print("Session log:", self.sessionlogfile.filename)
                print("")
        use_madvr = (
            cmdname
            in (
                get_argyll_utilname("dispcal"),
                get_argyll_utilname("dispread"),
                get_argyll_utilname("dispwin"),
            )
            and get_arg("-dmadvr", args)
            and madvr
        )
        self.use_madvr = use_madvr
        madvr_use_virtual_display = (
            use_madvr
            and self.argyll_virtual_display
            and (sys.platform != "win32" or getcfg("patterngenerator.ffp_insertion"))
        )
        if use_madvr:
            # Try to connect to running madTPG or launch a new instance
            try:
                if self.madtpg_connect():
                    # Connected
                    if (
                        isinstance(self.madtpg, madvr.MadTPGNet)
                        or madvr_use_virtual_display
                    ):
                        # Need to handle calibration clearing/loading/saving
                        # for madVR net-protocol pure python implementation
                        cal = None
                        calfilename = None
                        profile = None
                        ramp = False
                        if cmdname == get_argyll_utilname("dispwin"):
                            if "-c" in args:
                                # Clear calibration
                                self.log("MadTPG_Net clear calibration")
                                ramp = None
                            if "-L" in args:
                                # NOTE: Hmm, profile will be None. It's not
                                # functionality we currently use though.
                                profile = config.get_display_profile()
                            if "-s" in args:
                                # Save calibration. Get from madTPG
                                self.log("MadTPG_Net save calibration:", args[-1])
                                ramp = self.madtpg.get_device_gamma_ramp()
                                if not ramp:
                                    self.madtpg_disconnect(False)
                                    return Error("madVR_GetDeviceGammaRamp failed")
                                cal = """CAL

KEYWORD "DEVICE_CLASS"
DEVICE_CLASS "DISPLAY"
KEYWORD "COLOR_REP"
COLOR_REP "RGB"
BEGIN_DATA_FORMAT
RGB_I RGB_R RGB_G RGB_B
END_DATA_FORMAT
NUMBER_OF_SETS 256
BEGIN_DATA
"""
                                # Convert ushort_Array_256_Array_3 to dictionary
                                RGB = {}
                                for j in range(3):
                                    for i in range(256):
                                        if i not in RGB:
                                            RGB[i] = []
                                        RGB[i].append(ramp[j][i] / 65535.0)
                                # Get RGB from dictionary
                                for i in RGB:
                                    R, G, B = RGB[i]
                                    cal += f"{i / 255.0:f} {R:f} {G:f} {B:f}\n"
                                cal += "END_DATA"
                                # Write out .cal file
                                try:
                                    with open(args[-1], "w") as calfile:
                                        calfile.write(cal)
                                except OSError as exception:
                                    self.madtpg_disconnect(False)
                                    return exception
                                cal = None
                                ramp = False
                            elif working_basename:
                                # .cal/.icc/.icm file to load
                                calfilename = args[-1]
                        elif cmdname == get_argyll_utilname("dispread"):
                            # Check for .cal file to load
                            # NOTE this isn't normally used as we use -K
                            # for madTPG, but is overridable by the user
                            k_arg = get_arg("-k", args, True)
                            if k_arg:
                                calfilename = args[k_arg[0] + 1]
                            else:
                                ramp = None
                        else:
                            # dispcal
                            ramp = None
                        if calfilename:
                            # Load calibration from cal file or ICC profile
                            self.log("MadTPG_Net load calibration:", calfilename)
                            result = check_file_isfile(calfilename)
                            if isinstance(result, Exception):
                                self.madtpg_disconnect(False)
                                return result
                            if calfilename.lower().endswith(".cal"):
                                # .cal file
                                try:
                                    cal = CGATS(calfilename)
                                except (OSError, CGATSError) as exception:
                                    self.madtpg_disconnect(False)
                                    return exception
                            else:
                                # ICC profile
                                try:
                                    profile = ICCProfile(calfilename)
                                except (OSError, ICCProfileInvalidError) as exception:
                                    self.madtpg_disconnect(False)
                                    return exception
                        if profile:
                            # Load calibration from ICC profile (if present)
                            cal = extract_cal_from_profile(profile, None, False)
                            if not cal:
                                # Linear
                                ramp = None
                        if cal:
                            # Check calibration we're going to load
                            try:
                                cal = verify_cgats(cal, ("RGB_R", "RGB_G", "RGB_B"))
                                if len(cal.DATA) != 256:
                                    # Needs to have 256 entries
                                    raise CGATSError(
                                        "{}: {} != 256".format(
                                            lang.getstr("calibration"),
                                            lang.getstr("number_of_entries"),
                                        )
                                    )
                            except CGATSError as exception:
                                self.madtpg_disconnect(False)
                                return exception
                            # Convert calibration to ushort_Array_256_Array_3
                            ramp = ((ctypes.c_ushort * 256) * 3)()
                            for i in range(256):
                                for j, channel in enumerate("RGB"):
                                    ramp[j][i] = round(
                                        cal.DATA[i][f"RGB_{channel}"] * 65535
                                    )
                    else:
                        ramp = None
                    if ramp is not False and not self.madtpg.set_device_gamma_ramp(
                        ramp
                    ):
                        self.madtpg_disconnect(False)
                        return Error("madVR_SetDeviceGammaRamp failed")
                    if (
                        isinstance(self.madtpg, madvr.MadTPGNet)
                        or madvr_use_virtual_display
                    ) and cmdname == get_argyll_utilname("dispwin"):
                        # For madVR net-protocol pure python implementation
                        # we are now done
                        if "-s" not in args:
                            # Only disconnect if we didn't save calibration (as
                            # part of a follow-up measurement)
                            self.madtpg_disconnect(False)
                        return True
                    if "-V" not in args and not use_3dlut_override:
                        endis = "disable"
                    else:
                        endis = "enable"
                    if not getattr(self.madtpg, endis + "_3dlut")():
                        self.madtpg_disconnect(False)
                        return Error(f"madVR_{endis.capitalize()}3dlut failed")
                    fullscreen = self.madtpg.is_use_fullscreen_button_pressed()
                    if sys.platform == "win32":
                        # Make sure interactive display adjustment window isn't
                        # concealed by temporarily disabling fullscreen if
                        # needed. This is only a problem in single display
                        # configurations.
                        if self.single_real_display():
                            # We only have one "real" display connected
                            if cmdname == get_argyll_utilname("dispcal") or (
                                self.dispread_after_dispcal
                                and cmdname == get_argyll_utilname("dispread")
                                and self._detecting_video_levels
                            ):
                                if (
                                    getcfg("calibration.interactive_display_adjustment")
                                    and not getcfg("calibration.update")
                                    and fullscreen
                                ):
                                    # Disable fullscreen
                                    if self.madtpg.set_use_fullscreen_button(False):
                                        self.log(
                                            "Temporarily leaving madTPG fullscreen"
                                        )
                                        self.madtpg_previous_fullscreen = fullscreen
                                    else:
                                        self.log(
                                            "Warning - couldn't "
                                            "temporarily leave madTPG "
                                            "fullscreen"
                                        )
                            elif (
                                getattr(self, "madtpg_previous_fullscreen", None)
                                and cmdname == get_argyll_utilname("dispread")
                                and self.dispread_after_dispcal
                            ):
                                # Restore fullscreen
                                if self.madtpg.set_use_fullscreen_button(True):
                                    self.log("Restored madTPG fullscreen")
                                    self.madtpg_previous_fullscreen = None
                                else:
                                    self.log(
                                        "Warning - couldn't restore madTPG fullscreen"
                                    )
                    self.madtpg_fullscreen = (
                        self.madtpg.is_use_fullscreen_button_pressed()
                    )
                    # IMPORTANT: When making changes to the instrument on screen
                    # detection, also apply them to appropriate part in
                    # Worker.check_instrument_place_on_screen
                    if (
                        (
                            not (
                                cmdname == get_argyll_utilname("dispwin")
                                or self.dispread_after_dispcal
                            )
                            or (
                                cmdname == get_argyll_utilname("dispcal")
                                and ("-m" in args or "-u" in args)
                            )
                            or self._detecting_video_levels
                        )
                        and self.madtpg_fullscreen
                        and not self.instrument_on_screen
                    ):
                        # Show place instrument on screen message with countdown
                        countdown = 15
                        # We need to show the progress bar to make OSD visible
                        if not self.madtpg.show_progress_bar(countdown):
                            self.madtpg_disconnect()
                            return Error("madVR_ShowProgressBar failed")
                        self.madtpg_osd = (
                            not self.madtpg.is_disable_osd_button_pressed()
                        )
                        if not self.madtpg_osd:
                            # Enable OSD if disabled
                            if self.madtpg.set_disable_osd_button(False):
                                self.log(
                                    "Temporarily enabled madTPG OSD for "
                                    "instrument placement countdown"
                                )
                            else:
                                self.log(
                                    "Warning - couldn't temporarily enable madTPG OSD"
                                )
                        for i in range(countdown):
                            if self.subprocess_abort:
                                break
                            if not self.madtpg.set_osd_text(
                                lang.getstr(
                                    "instrument.place_on_screen.madvr",
                                    (countdown - i, self.get_instrument_name()),
                                )
                            ):
                                self.madtpg_disconnect()
                                return Error("madVR_SetOsdText failed")
                            ts = time()
                            if i % 2 == 0:
                                # Flash test area red
                                self.madtpg.show_rgb(0.25, 0.10, 0.10)
                            else:
                                self.madtpg.show_rgb(0.15, 0.15, 0.15)
                            delay = time() - ts
                            if delay < 1:
                                sleep(1 - delay)
                        self.instrument_on_screen = True
                        if not self.madtpg_osd:
                            # Disable OSD
                            if self.madtpg.set_disable_osd_button(True):
                                self.log("Restored madTPG 'Disable OSD' button state")
                                self.madtpg_osd = None
                            else:
                                self.log(
                                    "Warning - could not restore madTPG "
                                    "'Disable OSD' button state"
                                )
                        self.madtpg.set_osd_text("\u25b6")  # "Play" symbol
                        self.madtpg.show_rgb(0.5, 0.5, 0.5)
                    # Get black and white level
                    self.madtpg_bw_lvl = self.madtpg.get_black_and_white_level()
                    if not self.madtpg_bw_lvl:
                        self.log("madVR_GetBlackAndWhiteLevel failed")
                    else:
                        self.log("Output levels: {}-{}".format(*self.madtpg_bw_lvl))
                    # Get pattern config
                    patternconfig = self.madtpg.get_pattern_config()
                    if (
                        not patternconfig
                        or not isinstance(patternconfig, tuple)
                        or len(patternconfig) != 4
                    ):
                        self.madtpg_disconnect()
                        return Error("madVR_GetPatternConfig failed")
                    self.log(f"Pattern area: {patternconfig[0]:d}%")
                    self.log(f"Background level: {patternconfig[1]:d}%")
                    self.log(
                        "Background mode: {}".format(
                            {0: "Constant", 1: "APL gamma", 2: "APL linear"}.get(
                                patternconfig[2], patternconfig[2]
                            )
                        )
                    )
                    self.log(f"Border width: {patternconfig[3]:d} pixels")
                    if (
                        isinstance(self.madtpg, madvr.MadTPGNet)
                        or madvr_use_virtual_display
                    ):
                        dindex = args.index("-dmadvr")
                        args.remove("-dmadvr")
                        if madvr_use_virtual_display:
                            args.insert(dindex, f"-d{self.argyll_virtual_display}")
                        else:
                            args.insert(0, "-P1,1,0.01")
                    else:
                        # Only if using native madTPG implementation!
                        if not get_arg("-P", args):
                            # Setup patch size to match pattern config
                            args.insert(0, f"-P0.5,0.5,{math.sqrt(patternconfig[0]):f}")
                        if not patternconfig[1]:
                            # Setup black background if background level is zero
                            args.insert(0, "-F")
                    self.log("")
                else:
                    return Error(lang.getstr("madtpg.launch.failure"))
            except Exception as exception:
                if isinstance(getattr(self, "madtpg", None), madvr.MadTPGNet) or (
                    getattr(self, "madtpg", None) and madvr_use_virtual_display
                ):
                    self.madtpg_disconnect()
                return exception
        # Use mad* net protocol pure python implementation
        use_madnet = use_madvr and (
            isinstance(self.madtpg, madvr.MadTPGNet) or madvr_use_virtual_display
        )
        # Use mad* net protocol pure python implementation as pattern generator
        self.use_madnet_tpg = use_madnet and cmdname != get_argyll_utilname("dispwin")
        if self.use_patterngenerator or self.use_madnet_tpg:
            # Run a dummy command so we can grab the RGB numbers for
            # the pattern generator from the output
            carg = get_arg("-C", args, True)
            if carg:
                index = min(carg[0] + 1, len(args) - 1)
                args[index] += " && "
            else:
                args.insert(0, "-C")
                args.insert(1, "")
                index = 1
            python, pythonpath = get_python_and_pythonpath()
            script_dir = working_dir
            pythonscript = WAIT_FILE_TEMPLATE.format(script_dir=script_dir)
            waitfilename = os.path.join(script_dir, ".wait")
            if sys.platform == "win32":
                # Avoid problems with encoding
                python = win32api.GetShortPathName(python)
                for i, path in enumerate(pythonpath):
                    if os.path.exists(path):
                        pythonpath[i] = win32api.GetShortPathName(path)
                # Write out .wait.py file
                scriptfilename = f"{waitfilename}.py"
                with open(scriptfilename, "w", encoding="utf-8") as scriptfile:
                    scriptfile.write(pythonscript)
                scriptfilename = win32api.GetShortPathName(scriptfilename)
                # Write out .wait.cmd file
                with open(f"{waitfilename}.cmd", "w", encoding="utf-8") as waitfile:
                    waitfile.write("@echo off\n")
                    waitfile.write("echo.\n")
                    waitfile.write("echo Current RGB %*\n")
                    waitfile.write(
                        'set "PYTHONPATH={}"\n'.format(  # noqa: UP032
                            safe_str(os.pathsep.join(pythonpath), ENC)
                        )
                    )
                    waitfile.write(
                        f'"{safe_str(python, ENC)}" '
                        f'-S "{safe_str(scriptfilename, ENC)}" %*\n'
                    )
                args[index] += waitfilename
            else:
                # Write out .wait file
                with open(waitfilename, "w") as waitfile:
                    waitfile.write(f"#!/usr/bin/env python3\n{pythonscript}")
                os.chmod(waitfilename, 0o755)  # noqa: S103
                args[index] += "{} ./{}".format(
                    strtr(safe_str(python), {'"': r"\"", "$": r"\$"}),
                    os.path.basename(waitfilename),
                )
        if (VERBOSE >= 1 or not silent) and (not silent or VERBOSE >= 3):
            if not silent and dry_run and not self.cmdrun:
                print(lang.getstr("dry_run"))
                print("")
                self.cmdrun = True
            if working_dir:
                self.log(lang.getstr("working_dir"))
                indent = "  "
                for name in working_dir.split(os.path.sep):
                    self.log(
                        textwrap.fill(
                            name + os.path.sep,
                            80,
                            expand_tabs=False,
                            replace_whitespace=False,
                            initial_indent=indent,
                            subsequent_indent=indent,
                        )
                    )
                    indent += " "
                self.log("")
            self.log(lang.getstr("commandline"))
            printcmdline(cmd, args, fn=self.log, cwd=working_dir)
            self.log("")
            if not silent and dry_run:
                if not self.lastcmdname or self.lastcmdname == cmdname:
                    print(lang.getstr("dry_run.end"))
                if use_madnet:
                    self.madtpg_disconnect()
                return UnloggedInfo(lang.getstr("dry_run.info"))
        cmdline = [cmd, *args]
        for i, item in enumerate(cmdline):
            if i > 0 and item.find(os.path.sep) > -1:
                if sys.platform == "win32":
                    item = make_win32_compatible_long_path(item)
                    if (
                        re.search(r"[^\x20-\x7e]", os.path.basename(item))
                        and os.path.exists(item)
                        and i < len(cmdline) - 1
                    ):
                        # Avoid problems with encoding under Windows by using
                        # GetShortPathName, but be careful with the last
                        # parameter which may be used as the basename for the
                        # output file
                        item = win32api.GetShortPathName(item)
                if working_dir and os.path.dirname(cmdline[i]) == working_dir:
                    # Strip the path from all items in the working dir
                    item = os.path.basename(item)
                if item != cmdline[i]:
                    cmdline[i] = item
        if (
            working_dir
            and sys.platform == "win32"
            and re.search(r"[^\x20-\x7e]", working_dir)
            and os.path.exists(working_dir)
        ):
            # Avoid problems with encoding
            working_dir = win32api.GetShortPathName(working_dir)
        sudo = None
        if asroot and (
            (sys.platform != "win32" and os.geteuid() != 0)
            or (sys.platform == "win32" and sys.getwindowsversion() >= (6,))
        ):
            if sys.platform == "win32":
                # Vista and later
                pass
            else:
                if not self.auth_timestamp:
                    if getattr(self, "thread", None) and self.thread.is_alive():
                        # Careful: We can only show the auth dialog if running
                        # in the main GUI thread!
                        if use_madnet:
                            self.madtpg_disconnect()
                        return Error("Authentication requested in non-GUI thread")
                    result = self.authenticate(cmd)
                    if result is False:
                        if use_madnet:
                            self.madtpg_disconnect()
                        return None
                    if isinstance(result, Exception):
                        if use_madnet:
                            self.madtpg_disconnect()
                        return result
                sudo = str(self.sudo)
        if sudo:
            # Sudo may ask for the password
            stream_output = True
            cmdline.insert(0, sudo)
            if (
                cmdname == get_argyll_utilname("dispwin")
                and sys.platform != "darwin"
                and self.sudo.availoptions.get("E")
                and getcfg("sudo.preserve_environment")
            ):
                # Preserve environment so $DISPLAY is set
                cmdline.insert(1, "-E")
            # Use a designated prompt
            cmdline.insert(1, "Password:")
            cmdline.insert(1, "-p")
        if (
            working_dir
            and working_basename
            and not skip_scripts
            and not getcfg("skip_scripts")
        ):
            try:
                cmdfilename = os.path.join(
                    working_dir, f"{working_basename}.{cmdname}{SCRIPT_EXT}"
                )
                allfilename = os.path.join(
                    working_dir, f"{working_basename}.all{SCRIPT_EXT}"
                )
                first = not os.path.exists(allfilename)
                last = cmdname == get_argyll_utilname("dispwin")
                cmdfile = open(cmdfilename, "w")  # noqa: SIM115
                allfile = open(allfilename, "a")  # noqa: SIM115
                cmdfiles = Files((cmdfile, allfile))
                context = cmdfiles if first else cmdfile
                if sys.platform == "win32":
                    context.write("@echo off\n")
                    context.write(f"PATH {os.path.dirname(cmd)};%PATH%\n")
                    cmdfiles.write('pushd "%~dp0"\n')
                    if cmdname in (
                        get_argyll_utilname("dispcal"),
                        get_argyll_utilname("dispread"),
                    ):
                        cmdfiles.write("color 07\n")
                else:
                    context.write(f"PATH={os.path.dirname(cmd)}:$PATH\n")
                    if sys.platform == "darwin" and config.mac_create_app:
                        cmdfiles.write('pushd "`dirname \\"$0\\"`/../../.."\n')
                    else:
                        cmdfiles.write('pushd "`dirname \\"$0\\"`"\n')
                    if (
                        cmdname
                        in (
                            get_argyll_utilname("dispcal"),
                            get_argyll_utilname("dispread"),
                        )
                        and sys.platform != "darwin"
                    ):
                        cmdfiles.write('echo -e "\\033[40;2;37m" && clear\n')
                    os.chmod(cmdfilename, 0o755)  # noqa: S103
                    os.chmod(allfilename, 0o755)  # noqa: S103
                cmdfiles.write(
                    " ".join(quote_args(cmdline)).replace(cmd, cmdname) + "\n"
                )
                if sys.platform == "win32":
                    cmdfiles.write("set exitcode=%errorlevel%\n")
                    if cmdname in (
                        get_argyll_utilname("dispcal"),
                        get_argyll_utilname("dispread"),
                    ):
                        # Reset to default commandline shell colors
                        cmdfiles.write("color\n")
                    cmdfiles.write("popd\n")
                    cmdfiles.write("if not %exitcode%==0 exit /B %exitcode%\n")
                else:
                    cmdfiles.write("exitcode=$?\n")
                    if (
                        cmdname
                        in (
                            get_argyll_utilname("dispcal"),
                            get_argyll_utilname("dispread"),
                        )
                        and sys.platform != "darwin"
                    ):
                        # reset to default commandline shell colors
                        cmdfiles.write('echo -e "\\033[0m" && clear\n')
                    cmdfiles.write("popd\n")
                    cmdfiles.write("if [ $exitcode -ne 0 ]; then exit $exitcode; fi\n")
                cmdfiles.close()
                if sys.platform == "darwin":
                    if config.mac_create_app:
                        # Could also use .command file directly, but using
                        # applescript allows giving focus to the terminal
                        # window automatically after a delay
                        script = (
                            mac_terminal_do_script()
                            + mac_terminal_set_colors(do=False)
                            + [
                                "-e",
                                "set shellscript to quoted form of "
                                "(POSIX path of (path to resource "
                                '"main.command"))',
                                "-e",
                                'tell app "Terminal"',
                                "-e",
                                "do script shellscript in first window",
                                "-e",
                                "delay 3",
                                "-e",
                                "activate",
                                "-e",
                                "end tell",
                                "-o",
                            ]
                        )
                        # Part 1: "cmdfile"
                        appfilename = os.path.join(
                            working_dir, f"{working_basename}.{cmdname}.app"
                        )
                        cmdargs = ["osacompile", *script, appfilename]
                        p = sp.Popen(
                            cmdargs, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE
                        )
                        p.communicate()
                        shutil.move(
                            cmdfilename,
                            f"{appfilename}/Contents/Resources/main.command",
                        )
                        os.chmod(
                            f"{appfilename}/Contents/Resources/main.command",
                            0o755,  # noqa: S103
                        )
                        # Part 2: "allfile"
                        appfilename = os.path.join(
                            working_dir, working_basename + ".all.app"
                        )
                        cmdargs = ["osacompile", *script, appfilename]
                        p = sp.Popen(
                            cmdargs, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE
                        )
                        p.communicate()
                        shutil.copyfile(
                            allfilename,
                            f"{appfilename}/Contents/Resources/main.command",
                        )
                        os.chmod(
                            f"{appfilename}/Contents/Resources/main.command",
                            0o755,  # noqa: S103
                        )
                        if last:
                            os.remove(allfilename)
            except Exception as exception:
                self.log(
                    "Warning - error during shell script creation:", str(exception)
                )
        cmdline = [safe_str(arg, FS_ENC) for arg in cmdline]
        if sudo:
            # Read the password from stdin. Not wanted in the shell scripts
            # above, the terminal would show the password there.
            cmdline.insert(1, "-S")
        working_dir = working_dir if working_dir else None
        try:
            # Argyll tools read keys from stdin instead of the terminal, see
            # displaycal.utils.pipe_process
            os.environ["ARGYLL_NOT_INTERACTIVE"] = "1"
            if DEBUG:
                self.log("[D] argyll_version", self.argyll_version)
                self.log(
                    "[D] ARGYLL_NOT_INTERACTIVE",
                    os.environ.get("ARGYLL_NOT_INTERACTIVE"),
                )
            if self.measure_cmd:
                if isinstance(self.measurement_sound, audio.DummySound):
                    self._init_sounds(dummy=False)
                for name in ("MIN_DISPLAY_UPDATE_DELAY_MS", "DISPLAY_SETTLE_TIME_MULT"):
                    backup = os.getenv(f"ARGYLL_{name}_BACKUP")
                    value = None
                    if getcfg(f"measure.override_{name.lower()}"):
                        if backup is None:
                            # Backup current value if any
                            current = os.getenv(f"ARGYLL_{name}", "")
                            os.environ[f"ARGYLL_{name}_BACKUP"] = current
                        else:
                            current = backup
                        if current:
                            self.log(f"{APPNAME}: Overriding ARGYLL_{name} {current}")
                        # Override
                        value = str(getcfg(f"measure.{name.lower()}"))
                        self.log(f"{APPNAME}: Setting ARGYLL_{name} {value}")
                    elif backup is not None:
                        value = backup
                        del os.environ[f"ARGYLL_{name}_BACKUP"]
                        if value:
                            self.log(f"{APPNAME}: Restoring ARGYLL_{name} {value}")
                        elif f"ARGYLL_{name}" in os.environ:
                            del os.environ[f"ARGYLL_{name}"]
                    elif f"ARGYLL_{name}" in os.environ:
                        self.log(
                            f"{APPNAME}: ARGYLL_{name}",
                            os.getenv(f"ARGYLL_{name}"),
                        )
                    if value:
                        os.environ[f"ARGYLL_{name}"] = value
            elif cmdname in (
                get_argyll_utilname("iccgamut"),
                get_argyll_utilname("tiffgamut"),
                get_argyll_utilname("viewgam"),
                get_argyll_utilname("colprof"),
                get_argyll_utilname("collink"),
            ):
                os.environ["ARGYLL_3D_DISP_FORMAT"] = "VRML"
            if sys.platform not in ("darwin", "win32"):
                os.environ["ENABLE_COLORHUG"] = "1"
            if sys.platform == "win32":
                startupinfo = sp.STARTUPINFO()
                startupinfo.dwFlags |= sp.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = sp.SW_HIDE
            else:
                startupinfo = None
            if not stream_output:
                stderr = sp.STDOUT if silent else tempfile.SpooledTemporaryFile()  # noqa: SIM115
                if capture_output:
                    stdout = tempfile.SpooledTemporaryFile()  # noqa: SIM115
                elif (
                    sys.stdout and hasattr(sys.stdout, "isatty") and sys.stdout.isatty()
                ):
                    stdout = sys.stdout
                else:
                    stdout = sp.PIPE
            else:
                stderr = None
                stdout = EncodedWriter(StringIO(), None, self.cmd_encoding)
                progress_filter = None
                logfiles = []
                if (
                    getattr(self, "thread", None)
                    and self.thread.is_alive()
                    and self.interactive
                    and getattr(self, "terminal", None)
                ):
                    logfiles.append(
                        FilteredStream(
                            self.terminal, discard="", triggers=self.triggers
                        )
                    )
                if log_output:
                    linebuffered_logfiles = []
                    if (
                        sys.stdout
                        and hasattr(sys.stdout, "isatty")
                        and sys.stdout.isatty()
                    ):
                        linebuffered_logfiles.append(print)
                    else:
                        linebuffered_logfiles.append(LOG)
                    if self.sessionlogfile:
                        linebuffered_logfiles.append(self.sessionlogfile)
                    progress_filter = ProgressFilter(
                        FilteredStream(
                            Files(linebuffered_logfiles),
                            self.cmd_encoding,
                            discard="",
                            linesep_in="\n",
                            triggers=[],
                        )
                    )
                    log_stream = LineBufferedStream(progress_filter)
                    logfiles.append(log_stream)
                logfiles.append(stdout)
                if getattr(self, "thread", None) and self.thread.is_alive():
                    logfiles.extend([self.recent, self.lastmsg, self])
                logfiles = Files(logfiles)
                if self.use_patterngenerator:
                    pgname = config.get_display_name()
                    self.setup_patterngenerator(logfiles)
                    if not hasattr(self.patterngenerator, "conn") and hasattr(
                        self.patterngenerator, "wait"
                    ):
                        # Wait for connection - blocking
                        self.patterngenerator.wait()
                        if hasattr(self.patterngenerator, "conn"):
                            self.patterngenerator_send(
                                (0.5,) * 3, increase_sent_count=False
                            )
                        else:
                            # User aborted before connection was established
                            return False
                    if pgname == "Prisma":
                        x, y, w, h, size = get_pattern_geometry()
                        if use_3dlut_override:
                            self.patterngenerator.enable_processing(size=size * 100)
                        else:
                            self.patterngenerator.disable_processing(size=size * 100)
            tries = 1
            # Taking back ownership of files is cleanup, and has to happen even
            # if the user aborted.
            abortable = cmdname != "chown"
            while tries > 0:
                if self.subprocess_abort and abortable:
                    # Don't report the result of a previous command
                    self.retcode = -1
                    break
                if stream_output:
                    try:
                        self.subprocess = PipeProcess(
                            cmdline, cwd=working_dir, encoding=self.cmd_encoding
                        )
                    except (OSError, ValueError) as exception:
                        self.retcode = -1
                        raise Error(str(exception)) from exception

                    if sys.platform == "darwin" and self.measure_cmd:
                        # Caffeinate (prevent sleep/screensaver)
                        caffeinate = which("caffeinate")
                        if caffeinate:
                            wait_pid = str(self.subprocess.pid)
                            try:
                                # -d prevent idle display sleep
                                # -i prevent idle system sleep
                                # -w wait for process <pid> to exit
                                caffeinated = sp.Popen(
                                    [caffeinate, "-d", "-i", "-w", wait_pid],
                                    stdin=sp.PIPE,
                                    stdout=sp.PIPE,
                                    stderr=sp.PIPE,
                                )
                            except Exception as exception:
                                self.log(
                                    f"{APPNAME}: caffeinate could not "
                                    "be started - screensaver and "
                                    "display/system sleep may still "
                                    "occur!"
                                )
                                self.log(exception)
                            else:
                                self.log(
                                    f"{APPNAME}: caffeinate started, "
                                    "preventing screensaver and "
                                    "display/system sleep - waiting "
                                    "for {} (PID {}) to exit".format(cmdname, wait_pid)
                                )

                                def caffeinate_wait(proc):
                                    proc.wait()
                                    self.log(
                                        f"{APPNAME}: caffeinate exited "
                                        f"with code {proc.returncode}"
                                    )

                                wait_thread = threading.Thread(
                                    target=partial(caffeinate_wait, proc=caffeinated)
                                )
                                wait_thread.daemon = True
                                wait_thread.start()
                        else:
                            self.log(
                                f"{APPNAME}: caffeinate not found - "
                                "screensaver and display/system sleep "
                                "may still occur!"
                            )
                    self.subprocess.logfile_read = logfiles
                    if self.subprocess_abort and abortable:
                        # Aborted while the subprocess was being started, so
                        # quit_terminate_cmd() may have missed it.
                        self._terminate_subprocess(self.subprocess)
                    if self.measure_cmd:
                        keyhit_strs = [" or Q to ", r"8\) Exit"]
                        patterns = [*keyhit_strs, "Current", r" \d+ of \d+"]
                        self.log(f"{APPNAME}: Starting interaction with subprocess")
                    else:
                        patterns = []
                        self.log(f"{APPNAME}: Waiting for EOF")
                    loop = 0
                    pwdsent = False
                    authfailed = False
                    eof = False
                    # Counts failed sends of the pending keystroke (see
                    # _send_pending_buffer), so it is retried on the next
                    # expect() timeout instead of being lost.
                    self._send_failures = 0
                    while 1:
                        self._raise_if_unkillable()
                        if loop < 1 and sudo:
                            curpatterns = ["Password:", *patterns]
                        else:
                            curpatterns = patterns
                        # NOTE: Using a timeout of None can block indefinitely
                        # and prevent expect() from ever returning!
                        self.subprocess.expect([*curpatterns, EOF, TIMEOUT], timeout=1)
                        if self.subprocess.after is EOF:
                            self.log(f"{APPNAME}: Reached EOF (OK)")
                            break
                        if self.subprocess.after is TIMEOUT:
                            if not self.subprocess.isalive():
                                self.log(
                                    f"{APPNAME}: Subprocess no longer alive (timeout)"
                                )
                                if eof:
                                    break
                                eof = True
                            elif (
                                self.measure_cmd
                                and self.send_buffer is not None
                                and (self._send_failures or self.subprocess_abort)
                            ):
                                # A silent subprocess (e.g. dispread waiting
                                # at a "hit a key" prompt) never produces a
                                # pattern match, so deliver a keystroke that
                                # failed before, or the abort keys
                                # quit_terminate_cmd() queues, here.
                                self._send_pending_buffer(cmdname)
                            continue
                        if self.subprocess.after == "Password:" and loop < 1 and sudo:
                            if pwdsent:
                                self.subprocess.close_input()
                                authfailed = True
                                self.auth_timestamp = 0
                            else:
                                self.subprocess.send(f"{self.pwd}\n")
                                pwdsent = True
                            if not self.subprocess.isalive():
                                break
                            continue
                        if self.measure_cmd:
                            if [
                                keyhit_str
                                for keyhit_str in keyhit_strs
                                if re.search(keyhit_str, self.subprocess.after)
                            ]:
                                # Wait for the keypress
                                self.log(f"{APPNAME}: Waiting for send buffer")
                                while not self.send_buffer:
                                    self._raise_if_unkillable()
                                    if not self.subprocess.isalive():
                                        self.log(
                                            f"{APPNAME}: Subprocess no longer alive "
                                            f"(unknown reason)"
                                        )
                                        break
                                    sleep(0.05)
                                self.log(
                                    f"{APPNAME}: Send buffer received: "
                                    f"{self.send_buffer}"
                                )
                            if (
                                self.send_buffer is not None
                                and self.subprocess.isalive()
                            ):
                                if (
                                    self.send_buffer == "7"
                                    and use_madvr
                                    and cmdname == get_argyll_utilname("dispcal")
                                ):
                                    # Restore madTPG OSD and fullscreen
                                    self.madtpg_restore_settings(False)
                                self._send_pending_buffer(cmdname)
                        if not self.subprocess.isalive():
                            break
                        loop += 1
                    # We need to call isalive() to set the exitstatus.
                    # We can't use wait() because it might block in the
                    # case of a timeout
                    if self.subprocess.isalive():
                        self.log(f"{APPNAME}: Checking subprocess status")
                        while self.subprocess.isalive():
                            self._raise_if_unkillable()
                            sleep(0.1)
                        self.log(f"{APPNAME}: Subprocess no longer alive (OK)")
                    self.retcode = self.subprocess.exitstatus
                    if progress_filter:
                        log_stream.commit()
                        progress_filter.finish()
                    if authfailed:
                        raise Error(lang.getstr("auth.failed"))
                else:
                    try:
                        if (
                            asroot
                            and sys.platform == "win32"
                            and sys.getwindowsversion() >= (6,)
                        ):
                            p = run_as_admin(cmd, args, close_process=False, show=False)
                            while not self.subprocess_abort:
                                # Wait for subprocess to exit
                                self.retcode = win32event.WaitForSingleObject(
                                    p["hProcess"], 50
                                )
                                if not self.retcode:
                                    break
                            p["hProcess"].Close()
                            return self.retcode == 0
                        self.subprocess = sp.Popen(
                            cmdline,
                            stdin=sp.PIPE,
                            stdout=stdout,
                            stderr=stderr,
                            shell=shell,
                            cwd=working_dir,
                            startupinfo=startupinfo,
                        )
                    except Exception as exception:
                        self.retcode = -1
                        raise Error(str(exception)) from exception
                    if self.subprocess_abort and abortable:
                        self._terminate_subprocess(self.subprocess)
                    while True:
                        try:
                            self.retcode = self.subprocess.wait(timeout=1)
                        except sp.TimeoutExpired:
                            self._raise_if_unkillable()
                        else:
                            break
                if self.is_working() and self.subprocess_abort and self.retcode == 0:
                    self.retcode = -1
                self.subprocess = None
                tries -= 1
                if not silent and stderr:
                    stderr.seek(0)
                    errors = stderr.readlines()
                    if not capture_output or stderr is not stdout:
                        stderr.close()
                    if len(errors):
                        for line in errors:
                            if isinstance(line, bytes):
                                line = line.decode()
                            line = line.strip()
                            if (
                                "Instrument Access Failed" in line
                                and "-N" in cmdline[:-1]
                            ):
                                cmdline.remove("-N")
                                tries = 1
                                break
                            if (
                                line.find("User Aborted") < 0
                                and line.find(
                                    "XRandR 1.2 is faulty - falling back "
                                    "to older extensions"
                                )
                                < 0
                            ):
                                self.errors.append(line)
                    if tries > 0 and not stream_output:
                        stderr = tempfile.SpooledTemporaryFile()  # noqa: SIM115
                if capture_output or stream_output:
                    stdout.seek(0)
                    stdout_readlines = stdout.readlines()
                    self.output = []
                    for line in stdout_readlines:
                        if isinstance(line, bytes):
                            line = line.decode()
                        line = line.strip()
                        line = re.sub(r"^\.{4,}\s*$", "", line).strip()
                        self.output.append(line)
                    stdout.close()
                    if len(self.output) and log_output and not stream_output:
                        self.log("".join(self.output).strip())
                    if tries > 0 and not stream_output:
                        stdout = tempfile.SpooledTemporaryFile()  # noqa: SIM115
                if not silent and len(self.errors):
                    errstr = "".join(self.errors).strip()
                    self.log(errstr)
        except (OSError, Error, RuntimeError) as exception:
            return exception
        except Exception:
            if DEBUG:
                self.log("[D] working_dir:", working_dir)

            # TODO: Fix this in the source of the problem, not here!!!
            new_cmdline = []
            for item in cmdline:
                if isinstance(item, bytes):
                    item = item.decode()
                new_cmdline.append(item)
            cmdline = new_cmdline

            errmsg = " ".join(cmdline) + "\n" + str(traceback.format_exc())
            self.retcode = -1
            return Error(errmsg)
        finally:
            if (
                sudo
                and cmdname not in ("chown", get_argyll_utilname("dispwin"))
                and working_dir
                and working_dir == self.tempdir
                and os.listdir(working_dir)
            ):
                # We need to take ownership of any files created by commands
                # run via sudo otherwise we cannot move or remove them from
                # the temporary directory!
                errors = self.errors
                output = self.output
                retcode = self.retcode
                self.exec_cmd(
                    "chown",
                    ["-R", getpass.getuser(), working_dir],
                    capture_output=capture_output,
                    skip_scripts=True,
                    asroot=True,
                )
                self.errors = errors
                self.output = output
                self.retcode = retcode
            finished = (
                (self.cmdname == "dispcal" and not self.dispread_after_dispcal)
                or (self.cmdname == "dispread" and not self._detecting_video_levels)
                or self.retcode
            )
            if self.patterngenerator and hasattr(self.patterngenerator, "conn"):
                try:
                    if config.get_display_name() == "Resolve":
                        # Send fullscreen black to prevent burn-in
                        if finished:
                            with contextlib.suppress(OSError):
                                self.patterngenerator.send((0,) * 3, x=0, y=0, w=1, h=1)
                    elif isinstance(
                        self.patterngenerator, WebWinHTTPPatternGeneratorServer
                    ):
                        # Keep WebWin server alive across setup/test and
                        # interactive adjustment so connected browsers do not
                        # need to reconnect between consecutive operations.
                        pass
                    else:
                        self.patterngenerator.disconnect_client()
                except Exception as exception:
                    self.log(exception)
            if hasattr(self, "madtpg") and finished:
                self.madtpg_disconnect()
            if (
                sys.platform not in ("darwin", "win32")
                and self.measure_cmd
                and self._use_patternwindow
                and (profiling_inhibit or display_profile)
                and not report_current_cal
            ):
                # Preliminary Wayland support. This still needs a lot
                # of work as Argyll doesn't support Wayland natively yet,
                # so we use virtual display to drive our own patch window.

                # We need to restore the display profile.
                if profiling_inhibit:
                    # Use DBus interface to call ProfilingInhibit()
                    try:
                        cd_device.profiling_uninhibit()
                    except Exception as cd_exception:
                        self.log(cd_exception)
                        profiling_inhibit = False
                    else:
                        self.log(f"{APPNAME}: Uninhibited display device")
                if not profiling_inhibit:
                    # Fallback - restore display profile
                    self.log(f"{APPNAME}: Re-assigning display profile...")
                    cdinstall = self._attempt_install_profile_colord(display_profile)
                    if cdinstall is True:
                        self.log(f"{APPNAME}: Successfully re-assigned display profile")
                    elif not cdinstall:
                        self.log(lang.getstr("calibration.load_error"))
                    # Remove temp sRGB profile
                    try:
                        os.remove(
                            os.path.join(
                                XDG_DATA_HOME,
                                "icc",
                                os.path.basename(self.srgb.filename),
                            )
                        )
                    except Exception as exception:
                        self.log(exception)
        if not silent:
            self.log(cmdname, "exitcode:", self.retcode)
        if self.retcode != 0:
            if stream_output and VERBOSE >= 1 and not silent:
                self.log(lang.getstr("aborted"))
            if stream_output and len(self.output):
                errmsg = None
                for i, line in enumerate(self.output):
                    if (
                        "Calibrate failed with 'User hit Abort Key' (No device error)"
                        in line
                    ):
                        break
                    if (
                        (
                            ": Error" in line
                            and "failed with 'User Aborted'" not in line
                            and "returned error code 1" not in line
                        )
                        or (
                            line.startswith("Failed to")
                            and "Failed to meet target" not in line
                        )
                        or (
                            "Requested ambient light capability" in line
                            and len(self.output) == i + 2
                        )
                        or (
                            "Diagnostic:" in line
                            and (
                                len(self.output) == i + 1
                                or self.output[i + 1].startswith("usage:")
                            )
                        )
                        or "communications failure" in line.lower()
                    ):
                        # "returned error code 1" == user aborted
                        if (
                            sys.platform == "win32"
                            and (
                                "config 1 failed (Operation not supported or "
                                "unimplemented on this platform) (Permissions ?)"
                            )
                            in line
                        ):
                            self.output.insert(
                                i,
                                lang.getstr("argyll.instrument.driver.missing")
                                + "\n\n"
                                + lang.getstr("argyll.error.detail")
                                + " ",
                            )
                        if "Diagnostic:" in line:
                            errmsg = line
                        else:
                            errmsg = "".join(self.output[i:])
                        startpos = errmsg.find(": Error")
                        if startpos > -1:
                            errmsg = errmsg[startpos + 2 :]
                if errmsg:
                    return UnloggedError(errmsg.strip())
        # macOS clobbers a display's VideoLUT to all-black when an ArgyllCMS
        # display tool exits (issue #694). Recover right here, in the worker
        # thread, after the tool has finished - this is race-free (sequential)
        # and independent of whether the GUI stays open, so the screen doesn't
        # stay black through the subsequent profile-creation steps.
        if (
            sys.platform == "darwin"
            and not dry_run
            and args
            and "-?" not in args
            and getcfg("profile_loader.macos_reapply_watch")
            and cmdname
            in (
                get_argyll_utilname("dispcal"),
                get_argyll_utilname("dispread"),
                get_argyll_utilname("spotread"),
                get_argyll_utilname("dispwin"),
                get_argyll_utilname("colprof"),
            )
        ):
            reload_black_videoluts(get_argyll_util("dispwin"), log=self.log)
        if self.exec_cmd_returnvalue is not None:
            return self.exec_cmd_returnvalue
        return self.retcode == 0

    def flush(self):
        """Flush the output and error streams of the worker."""

    def get_logfiles(self, include_progress_buffers: bool = True) -> LineBufferedStream:
        """Get logfiles for logging.

        Args:
            include_progress_buffers (bool): Whether to include progress buffers
                in the returned logfiles. Defaults to True.

        Returns:
            LineBufferedStream: A stream that writes to the logfiles.
        """
        linebuffered_logfiles = []
        if sys.stdout and hasattr(sys.stdout, "isatty") and sys.stdout.isatty():
            linebuffered_logfiles.append(print)
        else:
            linebuffered_logfiles.append(LOG)
        if self.sessionlogfile:
            linebuffered_logfiles.append(self.sessionlogfile)
        logfiles = LineBufferedStream(
            FilteredStream(
                Files(linebuffered_logfiles),
                ENC,
                discard="",
                linesep_in="\n",
                triggers=[],
            )
        )
        if include_progress_buffers:
            logfiles = Files([logfiles, self.recent, self.lastmsg])
        return logfiles

    def is_working(self) -> bool:
        """Check if any Worker instance is busy.

        Returns:
            bool: Return True if at least one of the Worker instances is busy,
                False if all are finished.
        """
        return any(not getattr(worker, "finished", True) for worker in workers)

    def parse(self, txt):
        """Parse the command output and check for specific conditions.

        Args:
            txt (str): Command output.
        """
        if not txt:
            return
        self.logger.info(f"{txt}")
        self.check_instrument_calibration(txt)
        self.check_instrument_place_on_screen(txt)
        self.check_instrument_sensor_position(txt)
        self.check_retry_measurement(txt)
        self.check_is_single_measurement(txt)
        self.check_spotread_result(txt)

    def audio_visual_feedback(self, txt):
        """Provide audio/visual feedback based on the command output.

        Args:
            txt (str): Command output.
        """
        if isinstance(txt, bytes):
            txt = txt.decode()

        if self.cmdname not in (
            get_argyll_utilname("dispcal"),
            get_argyll_utilname("dispread"),
            get_argyll_utilname("spotread"),
        ):
            return

        if self.cmdname == get_argyll_utilname("dispcal") and ", repeat" in txt.lower():
            self.repeat = True
        elif ", ok" in txt.lower():
            self.repeat = False
        if (
            re.search(r"Patch [2-9]\d* of ", txt, re.I)
            or (
                re.search(
                    r"Patch \d+ of |The instrument can be removed from the screen",
                    txt,
                    re.I,
                )
                and self.patch_count > 1
            )
            or (
                "Result is XYZ:" in txt
                and not getattr(self.progress_wnd, "is_untethered_terminal", False)
            )
        ):
            if self.cmdname == get_argyll_utilname("dispcal") and self.repeat:
                if getcfg("measurement.play_sound") and hasattr(
                    self.progress_wnd, "sound_on_off_btn"
                ):
                    self.measurement_sound.safe_play()
            else:
                if getcfg("measurement.play_sound") and (
                    hasattr(self.progress_wnd, "sound_on_off_btn")
                    or getattr(self.progress_wnd, "is_uniformity_terminal", False)
                ):
                    self.commit_sound.safe_play()
                if hasattr(self.progress_wnd, "animbmp"):
                    self.progress_wnd.animbmp.frame = 0

    @property
    def pauseable(self):
        """Return whether the current measurement or calibration is pauseable.

        Returns:
            bool: True if the current measurement or calibration is pauseable,
                False otherwise.
        """
        return self._pauseable

    @pauseable.setter
    def pauseable(self, pauseable):
        """Set whether the current measurement or calibration is pauseable."""
        self._pauseable = pauseable
        self.pauseable_now = False

    def pause_continue(self):
        """Pause or continue the current measurement or calibration."""
        if not self.pauseable or not self.pauseable_now:
            return
        if getattr(self.progress_wnd, "paused", False) and not getattr(
            self, "paused", False
        ):
            self.paused = True
            self.log(f"{APPNAME}: Pausing...")
            self.safe_send("\x1b")
            if self.use_madnet_tpg:
                self.madtpg.set_osd_text("\u23f8")  # "Pause" symbol
        elif not getattr(self.progress_wnd, "paused", False) and getattr(
            self, "paused", False
        ):
            self.paused = False
            self.log(f"{APPNAME}: Continuing...")
            self.safe_send(" ")
            if self.use_madnet_tpg:
                self.madtpg.set_osd_text("\u25b6")  # "Play" symbol

    def _get_abort_timeout(self, subprocess):
        """Return how long to wait for an aborted subprocess to exit by itself.

        While Argyll sets up the instrument it doesn't react to keystrokes, and
        it may be blocked in a USB call for good (issue #1178), so there is
        little point in waiting for long. Anything else, e.g. a slow reading of
        a dark patch, gets the full time.

        Args:
            subprocess: The subprocess being aborted.

        Returns:
            int: The timeout in seconds.
        """
        output = getattr(subprocess, "before", None) or ""
        output = output.strip()
        if output and "Setting up the instrument" in output.splitlines()[-1]:
            return ABORT_TIMEOUT_INSTRUMENT_SETUP
        return ABORT_TIMEOUT

    def _get_unkillable_message(self):
        """Return the message for a subprocess that couldn't be terminated.

        Returns:
            str: The message to show to the user.
        """
        return (
            f"Couldn't terminate {self.cmd}. Please try to end it manually "
            f"before continuing to use {APPNAME}. If you can not terminate "
            f"{self.cmd}, restarting {APPNAME} may also help. Apologies "
            "for the inconvenience."
        )

    def _raise_if_unkillable(self):
        """Stop waiting for the current subprocess if it can't be terminated.

        Called by ``exec_cmd()`` while it waits for the subprocess, which would
        otherwise block the producer, and with it the UI, forever.

        Raises:
            Error: If terminating the current subprocess failed.
        """
        subprocess = self.subprocess
        if subprocess is None or self._unkillable_subprocess is not subprocess:
            return
        self._unkillable_subprocess = None
        if not self.isalive(subprocess):
            # It did exit in the meantime
            return
        self.subprocess = None
        self.retcode = -1
        raise Error(self._get_unkillable_message())

    def _terminate_subprocess(self, subprocess, logfn=print):
        """Terminate a subprocess, forcefully if needed.

        If the subprocess survives, it is remembered so that ``exec_cmd()``
        stops waiting for it, see ``_raise_if_unkillable()``.

        Args:
            subprocess: The subprocess to terminate.
            logfn (callable): Function used for logging.

        Returns:
            bool: True if the subprocess is no longer alive.
        """
        self.log(f"{APPNAME}: Trying to terminate subprocess...", fn=logfn)
        try:
            subprocess.terminate()
            self._wait_for_exit(subprocess, 3)
            if sys.platform != "win32" and self.isalive(subprocess):
                self.log(
                    f"{APPNAME}: Trying to terminate subprocess forcefully...",
                    fn=logfn,
                )
                if isinstance(subprocess, sp.Popen):
                    subprocess.kill()
                else:
                    subprocess.terminate(force=True)
                self._wait_for_exit(subprocess, 3)
        except Exception as exception:
            self.log(traceback.format_exc(), fn=logfn)
            self.log(
                f"{APPNAME}: Exception while terminating subprocess: {exception}",
                fn=logfn,
            )
        if self.isalive(subprocess):
            self.log("...warning: couldn't terminate subprocess.", fn=logfn)
            self._unkillable_subprocess = subprocess
            return False
        self.log("...subprocess terminated.", fn=logfn)
        return True

    def _wait_for_exit(self, subprocess, timeout):
        """Wait up to ``timeout`` seconds for a subprocess to exit.

        Args:
            subprocess: The subprocess to wait for.
            timeout (float): The timeout in seconds.
        """
        ts = time()
        while self.isalive(subprocess) and time() <= ts + timeout:
            sleep(0.25)

    def quit_terminate_cmd(self):
        """Forcefully abort the current subprocess.

        Try to gracefully exit first by sending common Argyll CMS abort
        keystrokes (ESC), forcefully terminate the subprocess if not
        reacting

        """
        # Log to the logfile only if called from another thread than the one
        # that runs the subprocess.
        # self.thread may be present but None (e.g. the Qt UI clears it once
        # its producer thread finishes), so check for None, not just presence.
        thread = getattr(self, "thread", None)
        if (
            thread is not None
            and thread.is_alive()
            and current_thread().name != thread.name
        ):
            logfn = LOG
        else:
            logfn = print
        subprocess = getattr(self, "subprocess", None)
        if self.isalive(subprocess):
            try:
                if self.measure_cmd and hasattr(subprocess, "send"):
                    self.log(
                        f"{APPNAME}: Trying to end subprocess gracefully...", fn=logfn
                    )
                    try:
                        if subprocess.after == "Current":
                            # Stop measurement
                            self.safe_send(" ")
                            sleep(1)
                        ts = time()
                        while (
                            self.isalive(subprocess) and self.subprocess == subprocess
                        ):
                            self.safe_send("\x1b")
                            if time() > ts + self._get_abort_timeout(subprocess):
                                break
                            sleep(0.5)
                    except Exception as exception:
                        self.log(traceback.format_exc(), fn=logfn)
                        self.log(
                            f"{APPNAME}: Exception in quit_terminate_command: "
                            f"{exception}",
                            fn=logfn,
                        )
                elif hasattr(subprocess, "sendintr"):
                    self.log(f"{APPNAME}: Sending CTRL+C to subprocess...", fn=logfn)
                    try:
                        subprocess.sendintr()
                    except Exception as exception:
                        self.log(traceback.format_exc(), fn=logfn)
                        self.log(
                            f"{APPNAME}: Exception in quit_terminate_command: "
                            f"{exception}",
                            fn=logfn,
                        )
                    ts = time()
                    while self.isalive(subprocess):
                        if time() > ts + ABORT_TIMEOUT:
                            break
                        sleep(0.25)
                if self.isalive(subprocess):
                    self._terminate_subprocess(subprocess, logfn)
            except Exception as exception:
                self.log(traceback.format_exc(), fn=logfn)
                self.log(
                    f"{APPNAME}: Exception in quit_terminate_command: {exception}",
                    fn=logfn,
                )
        subprocess_isalive = self.isalive(subprocess)
        thread = getattr(self, "thread", None)
        if subprocess_isalive or (thread is not None and not thread.is_alive()):
            # We don't normally need this as closing of the progress window is
            # handled by _generic_consumer(), but there are two cases where it
            # is desirable to have this 'safety net':
            # 1. The user aborted a running task, but we couldn't terminate the
            #    associated subprocess. In that case, we have a lingering
            #    subprocess which is problematic but we can't do anything about
            #    it. Atleast we need to give control back to the user by closing
            #    the progress window so he can interact with the application
            #    and doesn't have to resort to forecfully terminate it.
            # 2. We started a thread with continue_next=True, which then exited
            #    without returning an error, yet not the result we were looking
            #    for, so we never started the next thread with resume=True, but
            #    we forgot to call stop_progress() exlicitly. This should never
            #    happen if we design our result consumer correctly to handle
            #    this particular case, but we need to make sure the user can
            #    close the progress window in case we mess up.
            if thread is not None and not thread.is_alive():
                self.stop_progress()
            if (
                subprocess_isalive
                and (thread is None or not thread.is_alive())
                and self.subprocess is subprocess
            ):
                # If the producer is still running, exec_cmd() stops waiting for
                # the subprocess and returns this message as error instead. It
                # may have done so already, and forgets the subprocess then. Has
                # to be checked last, a running producer may still get there.
                message = self._get_unkillable_message()
                self.log(f"{APPNAME}: {message}", fn=logfn)
                if running_qt_application() is not None:
                    show_error_dialog(Warning(message), message)
        if self.patterngenerator:
            self.patterngenerator.listening = False
        return not subprocess_isalive

    def safe_send(self, data):
        """Send data to the current subprocess, retrying if necessary.

        Returns:
            bool: Always send True.
        """
        self.send_buffer = data
        return True

    def _send_pending_buffer(self, cmdname):
        """Send ``self.send_buffer`` to the current subprocess.

        The buffer is only cleared once the keystroke was actually delivered,
        so a failed send is retried by the caller
        instead of being silently dropped, which would leave the subprocess
        waiting at its prompt forever (issue #1156).

        A send that keeps failing is retried on every ``expect()`` timeout, so
        only the first and every ``SEND_FAILURE_LOG_INTERVAL``-th failed
        attempt are logged in full, to keep the log from growing with a
        traceback per attempt.

        Args:
            cmdname (str): Name of the running command, for the log.

        Returns:
            bool: True if the keystroke was sent, False otherwise.
        """
        data = self.send_buffer
        failures = self._send_failures
        verbose = failures % SEND_FAILURE_LOG_INTERVAL == 0
        if verbose:
            self.log(f"{APPNAME}: Sending buffer: {data}")
        if not self._safe_send(data, quiet=not verbose):
            self._send_failures = failures + 1
            if verbose:
                self.log(
                    f"{APPNAME}: Warning - couldn't send key(s) {data!r} to "
                    f"{cmdname} (attempt {failures + 1:d}), will retry"
                )
            return False
        if failures:
            self.log(
                f"{APPNAME}: Sent key(s) {data!r} to {cmdname} after "
                f"{failures:d} failed attempt(s)"
            )
        self._send_failures = 0
        if self.send_buffer == data:
            # Another thread may have queued a different keystroke meanwhile.
            self.send_buffer = None
        return True

    def _safe_send(self, data, retry=3, quiet=False):
        """Safely send a keystroke to the current subprocess.

        Args:
            data (str): Data to send to the subprocess.
            retry (int): Number of times to retry sending the data.
            quiet (bool): If True, don't log the attempts and their errors.

        Returns:
            bool: True if the data was sent successfully, False otherwise.
        """
        for i in range(retry):
            if not quiet:
                self.logger.info(f"Sending key(s) {data} ({i + 1:d})")
            try:
                self.subprocess.send_key(data)
            except Exception as exception:
                if not quiet:
                    self.logger.exception(f"Exception: {exception}")
            else:
                return True
            sleep(0.25)
        return False

    def set_sessionlogfile(self, sessionlogfile, basename, dirname) -> None:
        """Set the session logfile for the current session.

        Args:
            sessionlogfile (None | LogFile): LogFile object for the session
                log, or None to create a new one.
            basename (str): Basename for the session log file.
            dirname (str): Directory where the session log file will be stored.
        """
        if sessionlogfile:
            self.sessionlogfile = sessionlogfile
        else:
            self.sessionlogfile = LogFile(basename, dirname)
        self.sessionlogfiles[basename] = self.sessionlogfile

    def set_terminal_cgats(self, cgats):
        """Set the CGATS object for the terminal.

        Args:
            cgats (CGATS): CGATS object.

        Returns:
            None | Exception: None if successful, or an Exception if an error
                occurs.
        """
        if not isinstance(cgats, CGATS):
            try:
                cgats = CGATS(cgats)
            except (
                OSError,
                CGATSInvalidError,
                CGATSInvalidOperationError,
                CGATSKeyError,
                CGATSTypeError,
                CGATSValueError,
            ) as exception:
                return exception
        self.terminal.cgats = cgats
        return None

    def setup_inout(self, basename=None):
        """Setup in/outfile basename and session logfile.

        Args:
            basename (None | str): Basename for the in/output file(s). If None,
                it will use the expanded profile name from the configuration.

        Returns:
            str | Exception: Full path to the in/output file(s) or an Exception
                if an error occurs.
        """
        dirname = self.create_tempdir()
        if not dirname or isinstance(dirname, Exception):
            return dirname
        # Check directory and in/output file(s)
        result = check_create_dir(dirname)
        if isinstance(result, Exception):
            return result
        if basename is None:
            basename = getcfg("profile.name.expanded")
        basename = make_argyll_compatible_path(basename, is_name=True)
        self.set_sessionlogfile(None, basename, dirname)
        return os.path.join(dirname, basename)

    def _init_run_state(
        self,
        *,
        interactive_frame="",
        pauseable=False,
        resume=False,
    ):
        """Reset the per-run state a worker operation needs before it starts.

        Called by the controllers in ``displaycal.ui.worker_runner``.
        ``Worker.__init__`` does not set most of this - it's only ever been
        initialized here - so a caller that skips this method leaves
        attributes like
        ``instrument_calibration_complete`` unset. ``parse()`` (called for
        every line of Argyll output) reads that attribute unconditionally on
        its first call, so a run started without this raises
        ``AttributeError`` immediately - silently, since ``Files.write()``
        treats an ``AttributeError`` from a sink as "not file-like" and
        swallows it - which stalls the run waiting on a keypress that
        nothing ever sends.

        Args:
            interactive_frame (str): Type of interactive window: "", "adjust",
                "untethered", "uniformity", "ambient" or "luminance".
            pauseable (bool): Is the operation pauseable?
            resume (bool): Resume previous progress (keeps
                ``instrument_on_screen`` instead of resetting it).
        """
        self.cmdname = None
        self.cmdrun = False
        self.finished = False
        self.instrument_calibration_complete = False
        self._last_calibration_msg = None
        if not resume:
            self.instrument_on_screen = False
        self.instrument_place_on_screen_msg = False
        self.instrument_sensor_position_msg = False
        self.interactive_frame = interactive_frame
        self.is_single_measurement = interactive_frame in {"ambient", "luminance"}
        self.is_ambient_measurement = interactive_frame == "ambient"
        self.lastcmdname = None
        self.pauseable = pauseable
        self.paused = False
        self.resume = resume
        self.subprocess_abort = False
        self.abort_requested = False
        self.starttime = time()
        self.thread_abort = False

    def stop_progress(self):
        """Stop the progress dialog and clean up."""
        if getattr(self, "progress_wnd", False):
            self.progress_wnd.stop_timer()
            self.progress_wnd.Hide()
            self.subprocess_abort = False
            self.thread_abort = False
            self.interactive = False
        self.resume = False
        self._detected_output_levels = False

        # Uninhibit session if needed
        if hasattr(self, "dbus_ifaces"):
            for bus_name in self.dbus_ifaces:
                iface_dict = self.dbus_ifaces[bus_name]
                cookie = iface_dict.get("cookie")
                if cookie:
                    # Uninhibit. Note that if (e.g.) screensaver timeout has
                    # occurred during the time the session was inhibited, that
                    # may now kick in immediately after uninhibiting
                    uninhibit = iface_dict.get("uninhibit", "un_inhibit")
                    try:
                        getattr(iface_dict["iface"], uninhibit)(cookie)
                    except DBusException as exception:
                        self.log(exception)
                    else:
                        iface_dict["cookie"] = None
                        self.log(f"{APPNAME}: Uninhibited {bus_name}")

    def wrapup(self, copy=True, remove=True, dst_path=None, ext_filter=None):
        """Wrap up - copy and/or clean temporary file(s).

        Args:
            copy (bool or Exception): If True, copy temporary files to
                `dst_path` (if given) or to the default save path.
                If False, do not copy temporary files.
            remove (bool): If True, remove temporary files.
            dst_path (str): Destination path to copy temporary files to.
            ext_filter (list of str): List of file extensions to filter out
                when copying temporary files. If None, defaults to a
                predefined list of common file extensions.

        Returns:
            bool or Exception: True if successful, False if nothing to do,
            or an Exception if an error occurred.
        """
        if DEBUG:
            print(f"[D] wrapup(copy={copy}, remove={remove})")
        self.incomplete_run_path = None
        if not self.tempdir or not os.path.isdir(self.tempdir):
            return None  # nothing to do
        if (
            isinstance(copy, Exception)
            and not isinstance(copy, (UnloggedError, UnloggedInfo, UnloggedWarning))
            and self.sessionlogfile
        ):
            # This is an incomplete run, log exception to session logfile
            self.sessionlogfile.write(safe_basestring(copy))
        while self.sessionlogfiles:
            self.sessionlogfiles.popitem()[1].close()
        self.sessionlogfile = None
        if isinstance(copy, Exception):
            # This is an incomplete run, check if any files have been added or
            # modified (except log files and 'hidden' temporary files)
            changes = False
            for filename in os.listdir(self.tempdir):
                if filename.endswith(".log") or filename in (
                    ".abort",
                    ".ok",
                    ".wait",
                    ".wait.cmd",
                    ".wait.py",
                ):
                    # Skip log files and 'hidden' temporary files
                    continue
                if (
                    filename not in self.tmpfiles
                    or os.stat(os.path.join(self.tempdir, filename)).st_mtime
                    != self.tmpfiles[filename]
                ):
                    changes = True
                    break
            if not changes:
                copy = False
        result = True
        if copy:
            try:
                src_listdir = os.listdir(self.tempdir)
            except Exception as exception:
                result = exception
                remove = False
            if not isinstance(result, Exception) and src_listdir:
                if not ext_filter:
                    ext_filter = [
                        ".app",
                        ".cal",
                        ".ccmx",
                        ".ccss",
                        ".cmd",
                        ".command",
                        ".gam",
                        ".gz",
                        ".icc",
                        ".icm",
                        ".log",
                        ".png",
                        ".sh",
                        ".ti1",
                        ".ti3",
                        ".wrl",
                        ".wrz",
                    ]
                save_path = getcfg("profile.save_path")
                if dst_path is None:
                    dst_path = os.path.join(
                        save_path,
                        getcfg("profile.name.expanded"),
                        getcfg("profile.name.expanded") + ".ext",
                    )
                if isinstance(copy, Exception):
                    # This is an incomplete run
                    parts = os.path.normpath(dst_path).split(os.sep)
                    # DON'T use os.path.join due to how it works under Windows:
                    # os.path.join("c:", "foo") represents a path relative to
                    # the current directory on drive C: (c:foo), not c:\foo.

                    # Save incomplete runs to different directory
                    parts = [config.DATA_HOME, "incomplete", *parts[-2:]]
                    dst_path = os.sep.join(parts)
                result = check_create_dir(os.path.dirname(dst_path))
                if isinstance(result, Exception):
                    remove = False
                else:
                    if isinstance(copy, Exception):
                        self.incomplete_run_path = os.path.dirname(dst_path)
                        print(
                            "Moving files of incomplete run to",
                            self.incomplete_run_path,
                        )
                    for basename in src_listdir:
                        name, ext = os.path.splitext(basename)
                        if ext_filter is None or ext.lower() in ext_filter:
                            src = os.path.join(self.tempdir, basename)
                            dst = os.path.join(os.path.dirname(dst_path), basename)
                            if sys.platform == "win32":
                                dst = make_win32_compatible_long_path(dst)
                            if os.path.exists(dst):
                                if os.path.isdir(dst):
                                    if VERBOSE >= 2:
                                        print(
                                            f"{APPNAME}: Removing existing destination "
                                            "directory tree",
                                            dst,
                                        )
                                    try:
                                        shutil.rmtree(dst, True)
                                    except Exception as exception:
                                        print(
                                            f"Warning - directory '{dst}' "
                                            f"could not be removed: {exception}"
                                        )
                                else:
                                    if VERBOSE >= 2:
                                        print(
                                            f"{APPNAME}: Removing existing destination "
                                            "file",
                                            dst,
                                        )
                                    try:
                                        os.remove(dst)
                                    except Exception as exception:
                                        print(
                                            f"Warning - file '{dst}' "
                                            f"could not be removed: {exception}"
                                        )
                            if remove:
                                if VERBOSE >= 2:
                                    print(
                                        f"{APPNAME}: Moving temporary object "
                                        f"{src} to {dst}"
                                    )
                                try:
                                    shutil.move(src, dst)
                                except Exception as exception:
                                    print(
                                        f"Warning - temporary object '{src}' could not "
                                        f"be moved to '{dst}': {exception}"
                                    )
                                    try:
                                        shutil.copyfile(src, dst)
                                    except Exception as exception:
                                        result2 = Error(
                                            lang.getstr("error.copy_failed", (src, dst))
                                            + "\n"
                                            + str(exception)
                                        )
                                        if isinstance(result, Exception):
                                            result = "\n".join(
                                                str(error)
                                                for error in (result, result2)
                                            )
                                        else:
                                            result = result2
                                        remove = False
                            elif os.path.isdir(src):
                                if VERBOSE >= 2:
                                    print(
                                        f"{APPNAME}: Copying temporary "
                                        f"directory tree {src} to {dst}"
                                    )
                                try:
                                    shutil.copytree(src, dst)
                                except Exception as exception:
                                    print(
                                        f"Warning - temporary directory '{src}' "
                                        "could not be copied to "
                                        f"'{dst}': {exception}"
                                    )
                            else:
                                if VERBOSE >= 2:
                                    print(
                                        f"{APPNAME}: Copying temporary "
                                        f"file {src} to {dst}"
                                    )
                                try:
                                    shutil.copyfile(src, dst)
                                except Exception as exception:
                                    print(
                                        f"Warning - temporary file '{src}' could "
                                        f"not be copied to '{dst}': {exception}"
                                    )
        if remove:
            try:
                src_listdir = os.listdir(self.tempdir)
            except Exception as exception:
                print(f"Error - directory '{self.tempdir}' listing failed: {exception}")
            else:
                for basename in src_listdir:
                    name, ext = os.path.splitext(basename)
                    if ext_filter is None or ext.lower() not in ext_filter:
                        src = os.path.join(self.tempdir, basename)
                        isdir = os.path.isdir(src)
                        if isdir:
                            if VERBOSE >= 2:
                                print(
                                    f"{APPNAME}: Removing temporary directory tree",
                                    src,
                                )
                            try:
                                shutil.rmtree(src, True)
                            except Exception as exception:
                                print(
                                    f"Warning - temporary directory '{src}' could not "
                                    f"be removed: {exception}"
                                )
                        else:
                            if VERBOSE >= 2:
                                print(f"{APPNAME}: Removing temporary file", src)
                            try:
                                os.remove(src)
                            except Exception as exception:
                                print(
                                    f"Warning - temporary file '{src}' could not be "
                                    f"removed: {exception}"
                                )
            try:
                src_listdir = os.listdir(self.tempdir)
            except Exception as exception:
                print(f"Error - directory '{self.tempdir}' listing failed: {exception}")
            else:
                if not src_listdir:
                    if VERBOSE >= 2:
                        print(
                            f"{APPNAME}: Removing empty temporary directory",
                            self.tempdir,
                        )
                    try:
                        shutil.rmtree(self.tempdir, True)
                    except Exception as exception:
                        print(
                            f"Warning - temporary directory '{self.tempdir}' could "
                            f"not be removed: {exception}"
                        )
        if isinstance(result, Exception):
            result = Error(
                "{}\n\n{}".format(
                    result,
                    lang.getstr("tempdir_should_still_contain_files", self.tempdir),
                )
            )
        return result

    def write(self, txt):
        """Write text to the terminal.

        Args:
            txt (str): Text to write.
        """
        if True:
            # Don't buffer
            self._write(txt)
            return
        # NEVER - Use line buffer
        self.buffer.append(txt)
        self.buffer = list(StringIO("".join(self.buffer)))
        for line in self.buffer:
            if not (
                line.endswith("\n")
                or line.rstrip().endswith(":")
                or line.rstrip().endswith(",")
                or line.rstrip().endswith(".")
            ):
                break
            self._write(line)
            self.buffer = self.buffer[1:]

    def _write(self, txt):
        if isinstance(txt, bytes):
            txt = txt.decode()

        self.audio_visual_feedback(txt)
        if getattr(self, "measure_cmd", None):
            # i1 Pro, Spyders: Instrument Type
            # i1D3: Product Name
            # K10: Model
            # specbos: Identification
            instrument = re.search(
                r"(?:Instrument Type|Product Name|Model|Identificaton):\s+([^\r\n]+)",
                txt,
                re.I,
            )
            if instrument:
                self._detected_instrument = instrument.group(1)
            serial = re.search(r"(?:Serial Number):\s+([^\r\n]+)", txt, re.I)
            if serial:
                self._detected_instrument_serial = serial.group(1)
        if re.search(r"press 1|space when done|patch 1 of ", txt, re.I) and (
            # There are some intial measurements which we can't check for
            # unless -D (debug) is used for Argyll tools
            "patch 1 of " not in txt.lower() or not self.patch_sequence
        ):
            if "patch 1 of " in txt.lower():
                self.patch_sequence = True
            self.patch_count = 0
            self.patterngenerator_sent_count = 0
        update = re.search(
            r"[/\\] current|patch \d+ of |"
            r"the instrument can be removed from the screen",
            txt,
            re.I,
        )
        # Send colors to pattern generator
        use_patterngenerator = (
            self.use_patterngenerator
            and self.patterngenerator
            and hasattr(self.patterngenerator, "conn")
        )
        if use_patterngenerator or self.use_madnet_tpg or self._use_patternwindow:
            # sometimes the data is not fully received
            if self.partial_data != "":
                # combine the partial data with the currently received one
                self.log(f"Combining previous data of: {self.partial_data}")
                self.log(f"with                      : {txt}")
                txt = self.partial_data + txt
                self.log(f"to                        : {txt}")

            rgb = re.search(r"Current RGB(?:\s+\d+){3}((?:\s+\d+(?:\.\d+)){3})", txt)
            # Check if the data is partial
            if "Current RGB" in txt and rgb is None:
                self.log(f"Data is not fully received, storing partial data: {txt}")
                self.partial_data = txt

            if rgb:
                # reset the partial data storage, as we fully received the data
                self.partial_data = ""
                update_ffp_insertion_ts = False
                if (
                    getcfg("patterngenerator.ffp_insertion")
                    and self.patterngenerator_sent_count > 1
                ):
                    # Frame insertion
                    frq = getcfg("patterngenerator.ffp_insertion.interval")
                    if time() - getattr(self, "_ffp_insertion_ts", 0) > frq:
                        dur = getcfg("patterngenerator.ffp_insertion.duration")
                        lvl = getcfg("patterngenerator.ffp_insertion.level")
                        self.log(
                            f"{APPNAME}: Frame insertion duration {dur:g}s, "
                            f"level = {lvl * 100:.0f}%"
                        )
                        ts = time()
                        patternconfig = []
                        if self.use_madnet_tpg:
                            patternconfig = self.madtpg.get_pattern_config()
                            self.madtpg.set_pattern_config(
                                patternconfig[0], int(lvl * 100), 0, 0
                            )
                            self.madtpg.show_rgb(lvl, lvl, lvl)
                            self.madtpg.set_pattern_config(100, 0, 0, 0)
                        else:
                            self.patterngenerator_send((lvl, lvl, lvl), (lvl, lvl, lvl))
                        while time() - ts < dur and not (
                            self.subprocess_abort or self.thread_abort
                        ):
                            sleep(0.05)
                        if self.use_madnet_tpg:
                            self.madtpg.set_pattern_config(*patternconfig)
                        update_ffp_insertion_ts = True
                    if (
                        not hasattr(self, "_ffp_insertion_ts")
                        or update_ffp_insertion_ts
                    ):
                        self._ffp_insertion_ts = time()
                rgb = [float(v) for v in rgb.groups()[0].strip().split()]
                if self.use_madnet_tpg:
                    if self.madtpg.show_rgb(*rgb):
                        self.patterngenerator_sent_count += 1
                        self.log(
                            f"{APPNAME}: MadTPG_Net sent count: "
                            f"{self.patterngenerator_sent_count}"
                        )
                    else:
                        self.exec_cmd_returnvalue = Error(
                            lang.getstr("patterngenerator.sync_lost")
                        )
                        self.abort_subprocess()
                else:
                    self.patterngenerator_send(rgb)
                if getcfg("patterngenerator.ffp_insertion") and update_ffp_insertion_ts:
                    # Delay to allow patch update and settle time after
                    # frame insertion. If display update delay is bigger,
                    # do not use extra delay. Otherwise, subtract display
                    # update delay from fixed delay.
                    if getcfg("measure.override_min_display_update_delay_ms"):
                        dur = getcfg("measure.min_display_update_delay_ms") / 1000.0
                    else:
                        dur = 0
                    ts = time()
                    while time() - ts < max(0.8 - dur, 0) and not (
                        self.subprocess_abort or self.thread_abort
                    ):
                        sleep(0.05)
                # Create .ok file which will be picked up by .wait script
                okfilename = os.path.join(self.tempdir, ".ok")
                open(okfilename, "w").close()
            if update and (
                # Check if patch count is higher than patterngenerator sent count
                self.patch_count > self.patterngenerator_sent_count
                and self.exec_cmd_returnvalue is None
            ):
                # XXX: This can happen when pausing/unpausing?
                # Need to investigate
                self.log("Warning - did we loose sync with the pattern generator?")
                # self.exec_cmd_returnvalue = (
                #     Error(lang.getstr("patterngenerator.sync_lost"))
                # )
                # self.abort_subprocess()
        if update and not (
            self.subprocess_abort
            or self.thread_abort
            or "the instrument can be removed from the screen" in txt.lower()
        ):
            self.patch_count += 1
            if use_patterngenerator or self.use_madnet_tpg:
                self.log(f"{APPNAME}: Patch update count: {self.patch_count:d}")
        if self.use_madnet_tpg:
            progress = re.search(
                r"(?:Patch (\d+) of|Number of patches =) (\d+)", txt, re.I
            )
            if progress:
                # Set madTPG progress bar
                try:
                    start = int(progress.group(1) or 0)
                    end = int(progress.group(2))
                except ValueError:
                    pass
                else:
                    self.madtpg.set_progress_bar_pos(start, end)
        # Parse
        self.parse(txt)
