"""Core functionality for display calibration and profiling workflows.

It includes classes and methods for interacting with hardware instruments,
handling pattern generators, managing profiles, and executing Argyll CMS
utilities. The module also supports various platform-specific features and
integrates with external tools like madVR and colord.
"""

from __future__ import annotations

import re
import sys
from threading import Lock

from displaycal.argyll.xicclu import WorkerBase
from displaycal.config import ENC, getcfg
from displaycal.pattern_generators.control import PatternGeneratorMixin
from displaycal.utils.streams import LineCache
from displaycal.worker.b2a import B2AMixin
from displaycal.worker.displays import DisplaysMixin
from displaycal.worker.download import DownloadMixin
from displaycal.worker.instruments import InstrumentsMixin
from displaycal.worker.interaction import InteractionMixin
from displaycal.worker.lut3d import Lut3DMixin
from displaycal.worker.measurement import MeasurementMixin
from displaycal.worker.output import FilteredStream
from displaycal.worker.process import ProcessMixin, workers
from displaycal.worker.profile_install import ProfileInstallMixin
from displaycal.worker.profiling import ProfilingMixin

if sys.platform == "win32":
    from ctypes import windll


class Worker(
    ProcessMixin,
    DisplaysMixin,
    InstrumentsMixin,
    InteractionMixin,
    PatternGeneratorMixin,
    MeasurementMixin,
    ProfilingMixin,
    B2AMixin,
    Lut3DMixin,
    ProfileInstallMixin,
    DownloadMixin,
    WorkerBase,
):
    """Worker class for ArgyllCMS."""

    def __init__(self):
        WorkerBase.__init__(self)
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
        self.paused = False
        self._patterngenerator_wait = False

        self.send_buffer = None
        self._send_failures = 0
        self.partial_data = ""
        # Whether to log the interaction with the Argyll tools to a file. Set by
        # the main window, see clear_cmd_output()
        self.log_interaction = False
        # Fills the measurement window with an RGB color, and returns without
        # waiting for it. Whoever provides it has to call pattern_shown() once
        # the color is on screen. Set by the main window, see
        # patterngenerator_send()
        self.show_pattern = None
        if sys.platform == "win32":
            self.cmd_encoding = f"cp{windll.kernel32.GetACP():d}"
        else:
            self.cmd_encoding = ENC
        self.cmdrun = False
        self.dispcal_create_fast_matrix_shaper = False
        self.dispread_after_dispcal = False
        self.finished = True
        self.instrument_on_screen = False
        self.interactive = False
        self.spotread_just_do_instrument_calibration = False
        self.lastcmdname = None
        # Filter out warnings from OS components (e.g. shared libraries)
        # E.g.:
        # Nov 26 16:28:16  dispcal[1006] <Warning>: void CGSUpdateManager::log() const: conn 0x1ec57 token 0x3ffffffffffd0a  # noqa: E501
        prestrip = re.compile(
            r"\D+\s+\d+\s+\d+:\d+:\d+\s+\w+\[\d+]\s+<Warning>:[\S\s]*"
        )
        discard = [r"[\*\.]+|Current (?:RGB|XYZ)(?: +.*)?"]
        self.lastmsg_discard = re.compile(r"|".join(discard))
        self._init_sounds(dummy=True)
        self.options_colprof = []
        self.options_dispcal = []
        self.options_dispread = []
        self.options_targen = []
        self.pauseable = False
        discard = [
            r"^Display type is .+",
            r"^Doing (?:some initial|check) measurements",
            r"^Adjust .+? Press space when done\.\s*",
            r"^\s*(?:[/\\]\s+)?(?:Adjusted )?(Current",
            r"Initial",
            r"[Tt]arget) (?:Br(?:ightness)?",
            r"50% Level",
            r"white",
            r"(?:Near )?[Bb]lack",
            r"(?:advertised )?gamma",
            r"RGB",
            r"\d(?:\.\d+)?).*",
            r"^Gamma curve .+",
            r"^Display adjustment menu:",
            r"^Press",
            r"^\d\).+",
            r"^(?:1%|Black|Red|Green|Blue|White|Grey)\s+=.+",
            r"^\s*patch \d+ of \d+.*",
            r"^\s*point \d+.*",
            r"^\s*Added \d+/\d+",
            # These need to be last because they're very generic!
            r"[\*\.]+",
            r"\s*\d*%?",
        ]
        self.recent_discard = re.compile(r"|".join(discard), re.I)
        self.resume = False
        self.sudo = None
        self.auth_timestamp = 0
        # Asks the user for the sudo password, see Sudo.authenticate(). Set by
        # the windows that run commands as root
        # (displaycal.ui.worker_runner.PasswordPromptAdapter)
        self.password_prompt = None
        self.sessionlogfiles = {}
        self.triggers = ["Password:"]
        self.recent = FilteredStream(
            LineCache(maxlines=3),
            self.cmd_encoding,
            discard=self.recent_discard,
            triggers=[*self.triggers, "stopped at user request"],
            prestrip=prestrip,
        )
        self.lastmsg = FilteredStream(
            LineCache(),
            self.cmd_encoding,
            discard=self.lastmsg_discard,
            triggers=self.triggers,
            prestrip=prestrip,
        )
        self.clear_argyll_info()
        self.set_argyll_version_from_string(getcfg("argyll.version"), False)
        self.clear_cmd_output()
        self._detecting_video_levels = False
        self._detected_output_levels = False
        self._patterngenerators = {}
        self._prisma_owner_lock = Lock()
        self.progress_wnd = None
        self._pwdstr = ""
        workers.append(self)
