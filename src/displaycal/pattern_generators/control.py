"""Control the pattern generators from the worker."""

from __future__ import annotations

import http.client
import re
import sys
from time import sleep

from displaycal import config
from displaycal import localization as lang
from displaycal.config import DEFAULTS, getcfg
from displaycal.meta import NAME as APPNAME
from displaycal.options import VERBOSE
from displaycal.pattern_generators import madvr
from displaycal.pattern_generators.patterngenerators import (
    PrismaPatternGeneratorClient,
    ResolveCMPatternGeneratorServer,
    ResolveLSPatternGeneratorServer,
    WebWinHTTPPatternGeneratorServer,
)
from displaycal.utils.debughelpers import Error


def get_pattern_geometry():
    """Return pattern geometry for pattern generator."""
    x, y, size = [float(v) for v in getcfg("dimensions.measureframe").split(",")]
    if config.is_ui_native_wayland():
        # No way to get coordinates under native Wayland, default to center
        x = y = 0.5
    size = size * DEFAULTS["size.measureframe"]
    match = re.search(r"@ -?\d+, -?\d+, (\d+)x(\d+)", getcfg("displays", raw=True))
    display_size = [int(item) for item in match.groups()] if match else [1920, 1080]
    w, h = [min(size / v, 1.0) for v in display_size]
    if config.get_display_name(None, True) == "Prisma":
        w = h
    x = (display_size[0] - w * display_size[0]) * x / display_size[0]
    y = (display_size[1] - h * display_size[1]) * y / display_size[1]
    x, y, w, h = [max(v, 0) for v in (x, y, w, h)]
    size = w * h
    return x, y, w, h, size


class PatternGeneratorMixin:
    """Set up the pattern generators and send patterns to them."""

    def madtpg_init(self):
        """Initialize madTPG connection."""
        if hasattr(self, "madtpg"):
            return
        if sys.platform == "win32" and getcfg("madtpg.native"):
            # Using native implementation (madHcNet32.dll)
            self.madtpg = madvr.MadTPG()
        else:
            # Using madVR net-protocol pure python implementation
            self.madtpg = madvr.MadTPGNet()
            self.madtpg.debug = VERBOSE

    def madtpg_connect(self):
        """Connect to madTPG and check version.

        Returns:
            bool: True if connected successfully, False otherwise.
        """
        self.madtpg_init()
        self.patterngenerator = self.madtpg
        if self.madtpg.connect(method3=madvr.CM_StartLocalInstance, timeout3=3000):
            # Check madVR version
            madvr_version = self.madtpg.get_version()
            if not madvr_version or madvr_version < madvr.MIN_VERSION:
                self.madtpg_disconnect(False)
                raise Error(lang.getstr("madvr.outdated", madvr.MIN_VERSION))
            self.log(
                "Connected to madVR version {:d}.{:d}.{:d}.{:d} ({})".format(
                    *(*madvr_version, self.madtpg.uri)
                )
            )
            self.madtpg.set_osd_text("\u25b6")  # "Play" symbol
            return True
        return False

    def madtpg_disconnect(self, restore_settings=True):
        """Restore madVR settings and disconnect.

        Args:
            restore_settings (bool): If True, restore madTPG settings before
                disconnecting. If False, do not restore settings.
        """
        if restore_settings:
            self.madtpg_restore_settings()
        if self.madtpg.disconnect():
            self.log("Successfully disconnected from madTPG")

    def madtpg_restore_settings(
        self, reconnect=True, restore_fullscreen=None, restore_osd=None
    ):
        """Restore madTPG settings (fullscreen and OSD).

        Args:
            reconnect (bool): If True, re-connect to madTPG before restoring
                settings. If False, assume madTPG is already connected.
            restore_fullscreen (bool): If True, restore the fullscreen state
                of madTPG. If None, use the previous state stored in
                `madtpg_previous_fullscreen`.
            restore_osd (bool): If True, restore the OSD state of madTPG.
                If None, use the previous state stored in `madtpg_osd`.
                If both `restore_fullscreen` and `restore_osd` are None, no
                settings are restored.
        """
        if restore_fullscreen is None:
            restore_fullscreen = getattr(self, "madtpg_previous_fullscreen", None)
        if restore_osd is None:
            restore_osd = getattr(self, "madtpg_osd", None) is False
        if not restore_fullscreen and not restore_osd:
            return

        check = not reconnect or self.madtpg.get_version()
        if not check and reconnect:
            check = self.madtpg_connect()
        if check:
            if restore_fullscreen:
                # Restore fullscreen
                if self.madtpg.set_use_fullscreen_button(True):
                    self.log(
                        f"{APPNAME}: Restored madTPG 'use fullscreen' button state"
                    )
                    self.madtpg_previous_fullscreen = None
                else:
                    self.log(
                        f"{APPNAME}: Warning - couldn't restore madTPG "
                        "'use fullscreen' button state"
                    )
                if not reconnect:
                    if self.madtpg.is_fse_mode_enabled():
                        # Allow three seconds for automatic switch to FSE
                        sleep(3)
                    # Allow three seconds for fullscreen to settle
                    sleep(3)
            if restore_osd:
                # Restore disable OSD
                if self.madtpg.set_disable_osd_button(True):
                    self.log(f"{APPNAME}: Restored madTPG 'disable OSD' button state")
                    self.madtpg_osd = None
                else:
                    self.log(
                        f"{APPNAME}: Warning - couldn't restore madTPG "
                        "'disable OSD' button state"
                    )
        else:
            buttons = []
            if restore_fullscreen:
                buttons.append("'use fullscreen'")
            if restore_osd:
                buttons.append("'disable OSD'")
            self.log(
                f"{APPNAME}: Warning - couldn't re-connect to madTPG "
                f"to restore {'/'.join(buttons)} button states"
            )

    def madtpg_show_osd(self, msg=None, leave_fullscreen=False):
        """Show madTPG OSD, optionally with message and leaving fullscreen.

        Args:
            msg (str): Message to show in OSD. If None, no message is shown.
            leave_fullscreen (bool): If True, leave fullscreen mode if
                currently in fullscreen mode. If False, stay in fullscreen
                mode.
        """
        if self.madtpg.is_fullscreen() and leave_fullscreen:
            self.madtpg_previous_fullscreen = True
            self.madtpg.set_use_fullscreen_button(False)
        self.madtpg_osd = not self.madtpg.is_disable_osd_button_pressed()
        if not self.madtpg_osd:
            self.madtpg.set_disable_osd_button(False)
        if msg:
            self.madtpg.set_osd_text(msg)
            if self.cmdname == "dispcal":
                self.madtpg.show_progress_bar(6)

    def setup_patterngenerator(self, logfile=None):
        """Set up the pattern generator instance based on the current configuration.

        Args:
            logfile (File, optional): Log file to use for the pattern generator.
        """
        pgname = config.get_display_name(None, True)
        if self.patterngenerator:
            # Use existing pattern generator instance
            self.patterngenerator.logfile = logfile
            self.patterngenerator.use_video_levels = getcfg(
                "patterngenerator.use_video_levels"
            )
            if hasattr(self.patterngenerator, "conn"):
                # Try to use existing connection
                try:
                    self.patterngenerator_send(
                        (0.5,) * 3, raise_exceptions=True, increase_sent_count=False
                    )
                except (OSError, http.client.HTTPException) as exception:
                    self.log(exception)
                    self.patterngenerator.disconnect_client()
        elif pgname == "Prisma":
            patterngenerator = PrismaPatternGeneratorClient
            self.patterngenerator = patterngenerator(
                host=getcfg("patterngenerator.prisma.host"),
                port=getcfg("patterngenerator.prisma.port"),
                use_video_levels=getcfg("patterngenerator.use_video_levels"),
                logfile=logfile,
            )
        elif pgname == "Web @ localhost":
            patterngenerator = WebWinHTTPPatternGeneratorServer
            self.patterngenerator = patterngenerator(
                port=getcfg("webserver.portnumber"), logfile=logfile
            )
        elif pgname.startswith("Chromecast "):
            from displaycal.pattern_generators.chromecast import (
                ChromeCastPatternGenerator,
            )

            self.patterngenerator = ChromeCastPatternGenerator(
                name=self.get_display_name(), logfile=logfile
            )
        elif pgname == "Resolve":
            # Resolve
            if getcfg("patterngenerator.resolve") == "LS":
                patterngenerator = ResolveLSPatternGeneratorServer
            else:
                patterngenerator = ResolveCMPatternGeneratorServer
            self.patterngenerator = patterngenerator(
                port=getcfg("patterngenerator.resolve.port"),
                use_video_levels=getcfg("patterngenerator.use_video_levels"),
                logfile=logfile,
            )

    @property
    def patterngenerator(self):
        """Return the current pattern generator instance.

        Returns:
            PatternGenerator: Instance of a pattern generator class, such as
                PrismaPatternGeneratorClient or
                WebWinHTTPPatternGeneratorServer.
        """
        pgname = config.get_display_name()
        return self._patterngenerators.get(pgname)

    @patterngenerator.setter
    def patterngenerator(self, patterngenerator):
        """Set the current pattern generator instance.

        Args:
            patterngenerator (PatternGenerator): Instance of a pattern
                generator class, such as PrismaPatternGeneratorClient or
                WebWinHTTPPatternGeneratorServer.
        """
        pgname = config.get_display_name()
        if pgname == "Prisma":
            # Setup may run on the GUI thread while the worker performs I/O.
            if not self._prisma_owner_lock.acquire(blocking=False):
                raise OSError(
                    "Cannot replace the Prisma client during a Prisma LUT upload"
                )
            try:
                self._patterngenerators[pgname] = patterngenerator
            finally:
                self._prisma_owner_lock.release()
        else:
            self._patterngenerators[pgname] = patterngenerator

    @property
    def patterngenerators(self):
        """Return all pattern generators.

        Returns:
            dict: Dictionary of pattern generator instances, keyed by display
        """
        return self._patterngenerators

    def pattern_shown(self):
        """Go on measuring, the color sent with ``show_pattern()`` is on screen."""
        self._patterngenerator_wait = False

    def patterngenerator_send(
        self, rgb, bgrgb=None, raise_exceptions=False, increase_sent_count=True
    ):
        """Send RGB color to pattern generator.

        Args:
            rgb (tuple): RGB color to send, as a tuple of three floats in the
                range [0, 1].
            bgrgb (tuple, optional): Background RGB color to send, as a tuple
                of three floats in the range [0, 1]. Defaults to None.
            raise_exceptions (bool, optional): Whether to raise exceptions on
                failure. Defaults to False.
            increase_sent_count (bool, optional): Whether to increase the sent
                count. Defaults to True.

        Returns:
            None or Exception: Returns None if successful, or an Exception if
                an error occurred.
        """
        if getattr(self, "abort_requested", False):
            return
        x, y, w, h, size = get_pattern_geometry()
        if bgrgb is not None:
            pass
        elif getcfg("measure.darken_background"):
            bgrgb = (0, 0, 0)
        elif size == 1.0:
            bgrgb = list(rgb)
        else:
            # Constant APL (matches madTPG 'gamma light')
            desired_apl = getcfg("patterngenerator.apl")
            bgrgb = [min(max(desired_apl - v * size, 0) / (1.0 - size), 1) for v in rgb]
            bgrgb_apl = sum(bgrgb) / 3.0 * (1 - size)
            rgb_apl = sum(rgb) / 3.0 * size
            needed_bgrgb_apl = max(desired_apl - rgb_apl, 0)
            if bgrgb_apl > needed_bgrgb_apl:
                f = needed_bgrgb_apl / bgrgb_apl
                bgrgb = [v * f for v in bgrgb]
        self.log(
            f"{APPNAME}: Sending RGB {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f}, "
            f"background RGB {bgrgb[0]:.3f} {bgrgb[1]:.3f} {bgrgb[2]:.3f}, "
            f"x {x:.4f}, y {y:.4f}, w {w:.4f}, h {h:.4f}"
        )
        if self._use_patternwindow:
            # Preliminary Wayland support. This still needs a lot
            # of work as Argyll doesn't support Wayland natively yet,
            # so we use virtual display to drive our own patch window.
            if self.show_pattern is None:
                self.log(f"{APPNAME}: Warning - no window to show the RGB color")
                return
            self._patterngenerator_wait = True
            self.show_pattern(rgb)
            # Wait for call to return
            while self._patterngenerator_wait and not self.subprocess_abort:
                sleep(0.001)
        else:
            try:
                self.patterngenerator.send(rgb, bgrgb, x=x, y=y, w=w, h=h)
            except Exception as exception:
                if raise_exceptions:
                    raise
                self.exec_cmd_returnvalue = exception
                self.abort_subprocess()
                return
        if increase_sent_count:
            self.patterngenerator_sent_count += 1
            self.log(
                f"{APPNAME}: Patterngenerator sent count: "
                f"{self.patterngenerator_sent_count:d}"
            )

    @property
    def _use_patternwindow(self):
        # Preliminary Wayland support. This still needs a lot
        # of work as Argyll doesn't support Wayland natively yet,
        # so we use virtual display to drive our own patch window.
        return (
            not config.is_virtual_display()
            and (
                # os.getenv("XDG_SESSION_TYPE") == "wayland"
                getcfg("patterngenerator.use_pattern_window")
            )
            and self.argyll_virtual_display
        )
