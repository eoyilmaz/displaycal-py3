import atexit
import os
import sys
import tempfile

# Isolate every DisplayCAL user path (preferences/config file, logs, storage,
# cache, ...) under a throwaway per-session directory, so running the test
# suite never reads from or writes to the developer's real config (e.g.
# ~/Library/Preferences/DisplayCAL/DisplayCAL.ini on macOS, ~/.config/DisplayCAL
# on Linux). DisplayCAL computes these paths from $HOME (and the XDG_* /
# Windows equivalents) at *import time* (see DisplayCAL/defaultpaths.py), so
# this must run before the first import of any DisplayCAL module — hence it
# sits at the very top of this file, ahead of every other import.
_TEST_HOME = tempfile.mkdtemp(prefix="displaycal-test-home-")
os.environ["HOME"] = _TEST_HOME
# Force (not setdefault) these: CI runners (e.g. GitHub Actions) often already
# export XDG_CONFIG_HOME/XDG_CACHE_HOME/XDG_DATA_HOME pointing outside
# _TEST_HOME, which would defeat the isolation above.
os.environ["XDG_CACHE_HOME"] = os.path.join(_TEST_HOME, ".cache")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_TEST_HOME, ".config")
os.environ["XDG_DATA_HOME"] = os.path.join(_TEST_HOME, ".local", "share")
if sys.platform == "win32":
    # Best-effort: the pywin32 SHGetSpecialFolderPath lookup DisplayCAL uses on
    # Windows queries the OS directly and ignores these, but the ctypes
    # fallback and any other HOME-based logic still benefit.
    os.environ["USERPROFILE"] = _TEST_HOME
    os.environ.setdefault("APPDATA", os.path.join(_TEST_HOME, "AppData", "Roaming"))
    os.environ.setdefault("LOCALAPPDATA", os.path.join(_TEST_HOME, "AppData", "Local"))

import faulthandler
import gc
import glob
import pathlib
import platform
import shutil
import subprocess
import tarfile
import time
import webbrowser
import zipfile

# Diagnostic-only: CI hangs (see issue #7's Qt-migration test-suite work) have
# repeatedly turned out to be real, un-mocked blocking calls (subprocesses,
# modal dialogs, QThread signal delivery) that are invisible from the outside
# -- a cancelled GitHub Actions job's log shows only the last test that
# *finished*, never what the process was actually doing when it stalled.
# Dumping every thread's real Python-level stack trace once a single test has
# been running for too long (see pytest_runtest_protocol() below) turns that
# blind spot into a short wait. Written to its own file rather than stderr:
# pytest's default per-test fd-level capturing would otherwise trap the dump in
# a buffer that's only flushed when the test finishes -- exactly what never
# happens on a hang. The workflow's "Dump thread stacks" step (if: always())
# prints this file even when the job gets cancelled mid-test. Gated to CI only
# so local runs stay quiet.
_faulthandler_dump_file = None
# Well above the slowest test (about 30 s on Windows), well below the 5 minute
# timeout of the workflow's "Test with pytest" step.
_STUCK_TEST_TIMEOUT = 90
if os.environ.get("GITHUB_ACTIONS") == "true":
    faulthandler.enable()
    _faulthandler_dump_file = open("faulthandler_dump.log", "a", buffering=1)


_pytest_exitstatus = None


def pytest_sessionfinish(session, exitstatus):
    # Just record the result here; see the atexit callback below for why the
    # actual (conditional) os._exit() happens later, not in this hook.
    global _pytest_exitstatus
    _pytest_exitstatus = exitstatus
    background_thread = sys.modules.get("DisplayCAL.ui.background_thread")
    if exitstatus and background_thread:
        # It would end the process with exit code 0 if a test left a thread running
        atexit.unregister(background_thread.exit_if_threads_are_running)


if (
    os.environ.get("GITHUB_ACTIONS") == "true"
    and sys.platform == "darwin"
    and sys.version_info[:2] == (3, 13)
):

    def _exit_before_native_shutdown_crash():
        """Sidestep a native, traceback-less segfault during CPython 3.13's
        own interpreter finalization, reproduced twice in a row on macOS CI
        only (other macOS Python versions in the same run are unaffected),
        always *after* every test has already passed. faulthandler can't
        catch it (it isn't a Python-level fault) and extensive investigation
        of the audio (pyglet) and Qt/PySide6 shutdown paths found no
        code-level cause to fix.

        Registered here (near the top of this file, before any DisplayCAL
        module -- and therefore before pyglet's own atexit-registered audio
        driver cleanup -- gets imported) so that atexit's LIFO ordering runs
        this *last*: every other cleanup still gets a chance to run first,
        and only once they're done do we os._exit() with the real, already
        fully-successful exit status -- short-circuiting the later, deeper
        native finalization step that's actually segfaulting. A genuine
        failure (exitstatus != 0) is left to go through the normal shutdown
        path unchanged, so this can never hide a real test failure or
        mid-run crash.
        """
        if _pytest_exitstatus == 0:
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(0)

    atexit.register(_exit_before_native_shutdown_crash)


from urllib.error import URLError

import pytest
import wx
from requests import HTTPError

import DisplayCAL
from DisplayCAL import audio, config, real_display_size_mm, util_os
from DisplayCAL.argyll import (
    get_argyll_latest_version,
    get_argyll_version_string,
    parse_argyll_version_string,
)
from DisplayCAL.colormath import get_rgb_space
from DisplayCAL.config import setcfg, writecfg
from DisplayCAL.debughelpers import DownloadError
from DisplayCAL.icc_profile import ICCProfile
from DisplayCAL.util_os import which
from DisplayCAL.worker import Worker

# Never let a test pop a real browser tab or hand a URL/file to the OS's
# default-app opener. Help-menu / update-check / donate handlers across both
# the wx and Qt UIs call ``util_os.launch_file`` (which shells out to macOS's
# ``open``) or ``webbrowser.open`` directly, and several of those handlers
# aren't mocked by the tests that exercise them. Patching ``util_os`` here,
# before any other DisplayCAL module has a chance to do
# ``from DisplayCAL.util_os import launch_file`` (which binds a separate name
# into that module's own namespace), means every such import picks up this
# no-op instead of the real one. Tests that assert on the call args still
# work: their own ``monkeypatch.setattr(some_module, "launch_file", ...)``
# overrides this for the duration of that test and reverts back to this
# no-op afterwards, never to the real, OS-shelling-out function. The real
# function is kept for the ``real_launch_file`` fixture, so tests of
# ``launch_file()`` itself can call it with the OS calls mocked out.
_real_launch_file = util_os.launch_file
util_os.launch_file = lambda *args, **kwargs: None
webbrowser.open = lambda *args, **kwargs: True
webbrowser.open_new = lambda *args, **kwargs: True
webbrowser.open_new_tab = lambda *args, **kwargs: True
try:
    # Same reasoning for the Qt side: about_window.py / tooltip_window.py
    # call QDesktopServices.openUrl() directly on link/button activation.
    from qtpy.QtGui import QDesktopServices

    QDesktopServices.openUrl = staticmethod(lambda *args, **kwargs: True)
except ImportError:
    pass

# Every "instrument connected" / "measurement taken" / startup chime in the
# app goes through audio.Sound(path).safe_play() (worker.py's measurement_/
# commit_sound, display_cal.py's startup_sound, ui/startup.py's
# play_startup_sound(), ui/untethered_window.py, wx_windows.py's progress
# gauge, ...). All of those call sites do `audio.Sound(...)` module-qualified
# rather than `from DisplayCAL.audio import Sound`, so replacing the class
# attribute here -- before any other DisplayCAL module has a chance to call
# it -- makes every one of them transparently construct the module's own
# no-op DummySound instead, silencing beep.wav/camera_shutter.wav/
# intro_new.wav etc. for the whole test session without needing a per-file
# monkeypatch.
audio.Sound = audio.DummySound


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(item):
    """Dump all thread stacks if this one test gets stuck (CI only).

    The timer must be restarted for every test, don't let it run for the whole
    session: faulthandler reads the frames of the other threads without holding
    the GIL. That's fine while they are stuck, but if they are running, the
    frames change underneath it, and it crashes the process with an access
    violation or never returns (issue #1130).
    """
    if _faulthandler_dump_file is None:
        return (yield)
    faulthandler.dump_traceback_later(
        _STUCK_TEST_TIMEOUT, file=_faulthandler_dump_file
    )
    try:
        return (yield)
    finally:
        faulthandler.cancel_dump_traceback_later()


# Keep every wx.App alive until the session ends. On Windows, wx installs a
# message hook that outlives the app and doesn't check if there still is one.
# If a test drops its wx.App, the next wake-up message that a later Qt test
# takes from the queue crashes the worker (#1140).
_wx_apps = []
_wx_app_init = wx.App.__init__


def _init_and_keep_wx_app(self, *args, **kwargs):
    _wx_apps.append(self)
    _wx_app_init(self, *args, **kwargs)


wx.App.__init__ = _init_and_keep_wx_app


# Collect garbage between tests, on the main thread only, like the Qt
# application does (see DisplayCAL/ui/garbage_collection.py). The tests create
# a plain QApplication, so without this a collection on a background thread
# can destroy the widgets earlier tests left behind, which can corrupt memory
# and crash the worker in some later, unrelated test (#1140).
gc.disable()
_teardown_count = 0


@pytest.hookimpl(trylast=True)
def pytest_runtest_teardown():
    global _teardown_count
    _teardown_count += 1
    if _teardown_count % 100 == 0:
        gc.collect()
    elif gc.get_count()[0] > gc.get_threshold()[0]:
        gc.collect(1 if _teardown_count % 10 == 0 else 0)


@pytest.fixture(autouse=True)
def _restore_dry_run():
    """Put ``dry_run`` back to its value from before the test.

    Several tests turn it on with ``setcfg("dry_run", 1)``, and
    ``config.initcfg()`` doesn't reset the in-memory config, so it stayed on
    for every later test on the same xdist worker (issue #1112).
    """
    dry_run = config.getcfg("dry_run")
    yield
    setcfg("dry_run", dry_run)


@pytest.fixture(autouse=True)
def _no_report_error_dialog(monkeypatch):
    """Fail a test on an unexpected error dialog of the Verification tab.

    ``ReportPanel`` reports errors, e.g. of its black point lookup, in a modal
    dialog. Nobody closes it in a test run, so it would hang until the timeout
    (issue #1236). The errors are raised here instead of in ``_error()``, as an
    exception in a Qt slot doesn't fail the test. Tests that expect an error
    replace ``_error()`` themselves.

    The module isn't imported here, so tests that don't need Qt stay without it.
    """
    module = sys.modules.get("DisplayCAL.ui.measurement_report")
    if module is None:
        yield
        return
    errors = []
    monkeypatch.setattr(
        module.ReportPanel, "_error", lambda self, message: errors.append(message)
    )
    yield
    if errors:
        pytest.fail(f"Unexpected error dialog of the Verification tab: {errors}")


@pytest.fixture
def user_config_file(monkeypatch, tmp_path):
    """Path of a user config file that doesn't exist yet, as on the first run.

    Call ``config.initcfg()`` to start with it. The settings in memory are empty
    during the test, and put back after it.
    """
    previous = dict(config.CFG["Default"])
    config.CFG["Default"].clear()
    monkeypatch.setattr(config, "CONFIG_HOME", str(tmp_path / "user"))
    monkeypatch.setattr(config, "CONFIG_SYS", str(tmp_path / "system"))
    monkeypatch.setattr(config, "CFGINITED", {})
    monkeypatch.setattr(config, "_FIRST_RUN", None)
    (tmp_path / "user").mkdir()
    (tmp_path / "system").mkdir()
    yield tmp_path / "user" / f"{config.APPBASENAME}.ini"
    config.CFG["Default"].clear()
    for name, value in previous.items():
        setcfg(name, value)


@pytest.fixture
def real_launch_file():
    """Return the real ``util_os.launch_file()``, not the no-op stub above.

    Mock ``util_os.sys.platform``, ``util_os.which`` and ``util_os.sp`` in the
    test before calling it, so nothing is actually opened.
    """
    return _real_launch_file


@pytest.fixture(scope="module")
def data_files():
    """Generate data file list."""
    #  test/data
    extensions = [
        "*.cal",
        "*.icc",
        "*.lin",
        "*.ti1",
        "*.ti3",
        "*.tsv",
        "*.txt",
        "*.vrml",
    ]

    displaycal_parent_dir = pathlib.Path(DisplayCAL.__file__).parent
    search_paths = [
        displaycal_parent_dir,
        displaycal_parent_dir / "presets",
        displaycal_parent_dir / "ti1",
        displaycal_parent_dir.parent / "misc" / "ti3",
        displaycal_parent_dir.parent / "tests" / "data",
        displaycal_parent_dir.parent / "tests" / "data" / "sample",
        displaycal_parent_dir.parent / "tests" / "data" / "sample" / "issue129",
        displaycal_parent_dir.parent / "tests" / "data" / "sample" / "issue268",
        displaycal_parent_dir.parent / "tests" / "data" / "icc",
    ]
    d_files = {}
    for path in search_paths:
        for extension in extensions:
            # add files from DisplayCal/presets folder
            for element in path.glob(extension):
                d_files[element.name] = element

    yield d_files


@pytest.fixture(scope="module")
def data_path():
    """Return the tests/data folder path."""
    displaycal_parent_dir = pathlib.Path(DisplayCAL.__file__).parent
    return displaycal_parent_dir.parent / "tests" / "data"


# Populated by _setup_argyll_session the first (and only) time it runs, and
# re-applied to config.CFG on every setup_argyll request below -- see that
# fixture's docstring for why.
_ARGYLL_CFG: dict[str, str] = {}


@pytest.fixture(scope="session")
def _setup_argyll_session():
    """Setup ArgyllCMS.

    This will search for ArgyllCMS binaries under ``.local/bin/Argyll*/bin`` and if it
    can not find it, it will download from the source.
    """
    # check if ArgyllCMS is already installed
    xicclu_path = which(f"xicclu{config.EXE_EXT}")
    if xicclu_path:
        # ArgyllCMS is already installed
        argyll_path = pathlib.Path(xicclu_path).parent
        setcfg("argyll.dir", str(argyll_path.absolute()))
        argyll_version_string = get_argyll_version_string(
            "xicclu", True, [str(argyll_path)]
        )
        argyll_version = parse_argyll_version_string(argyll_version_string)
        print(f"argyll_version_string: {argyll_version_string}")
        print(f"argyll_version: {argyll_version}")
        setcfg("argyll.version", argyll_version_string)
        _ARGYLL_CFG["dir"] = str(argyll_path.absolute())
        _ARGYLL_CFG["version"] = argyll_version_string
        writecfg()
        yield argyll_path
        return

    # first look in to ~/local/bin/ArgyllCMS
    home = pathlib.Path().home()
    argyll_search_paths = glob.glob(str(home / ".local" / "bin" / "Argyll*" / "bin"))

    argyll_path = None
    for path in reversed(argyll_search_paths):
        path = pathlib.Path(path)
        if path.is_dir():
            argyll_path = path
            setcfg("argyll.dir", str(argyll_path.absolute()))
            argyll_version_string = get_argyll_version_string(
                "xicclu", True, [str(path)]
            )
            argyll_version = parse_argyll_version_string(argyll_version_string)
            print(f"argyll_version_string: {argyll_version_string}")
            print(f"argyll_version: {argyll_version}")
            setcfg("argyll.version", argyll_version_string)
            _ARGYLL_CFG["dir"] = str(argyll_path.absolute())
            _ARGYLL_CFG["version"] = argyll_version_string
            writecfg()
            break

    print(f"argyll_path: {argyll_path}")
    if argyll_path:
        yield argyll_path
        return

    # apparently argyll has not been found
    # download from source
    get_argyll_latest_version.cache_clear()
    argyll_version = get_argyll_latest_version()
    if argyll_version == config.DEFAULTS.get("argyll.version"):
        # get_argyll_latest_version() couldn't reach the GitHub API (e.g. rate
        # limited) and fell back to the unusable placeholder version, which
        # would otherwise produce a guaranteed 404 download URL below. Fall
        # back to the version pinned in the CI workflow (the same version
        # used to pre-install ArgyllCMS on the runners) instead of giving up.
        env_version = os.environ.get("ARGYLL_VERSION")
        if env_version:
            print(
                f"Could not determine latest ArgyllCMS version, falling back "
                f"to $ARGYLL_VERSION={env_version!r}"
            )
            argyll_version = env_version
    argyll_domain = config.DEFAULTS.get("argyll.domain", "")
    mac_suffix = (
        "macOS11_arm64_bin.tgz"
        if platform.machine().lower() in ("arm64", "aarch64")
        else "osx10.6_x86_64_bin.tgz"
    )
    argyll_download_url = {
        "win32": f"{argyll_domain}/releases/download/{argyll_version}/Argyll_V{argyll_version}_win64_exe.zip",
        "darwin": f"{argyll_domain}/releases/download/{argyll_version}/Argyll_V{argyll_version}_{mac_suffix}",
        "linux": f"{argyll_domain}/releases/download/{argyll_version}/Argyll_V{argyll_version}_linux_x86_64_bin.tgz",
    }

    url = argyll_download_url[sys.platform]

    argyll_temp_path = tempfile.mkdtemp()
    # store current working directory
    current_working_directory = os.getcwd()

    # change dir to argyll temp path
    os.chdir(argyll_temp_path)

    # Download the package file if it doesn't already exist
    argyll_package_file_name = "Argyll.tgz" if sys.platform != "win32" else "Argyll.zip"
    if not os.path.exists(argyll_package_file_name):
        print(f"Downloading: {argyll_package_file_name}")
        print(f"URL: {url}")
        worker = Worker()
        max_download_retries = 3
        base_delay = 10
        for download_attempt in range(max_download_retries):
            result = worker.download(url, download_dir=argyll_temp_path)
            if isinstance(
                result, (DownloadError, HTTPError, PermissionError, URLError)
            ):
                delay = base_delay * (2**download_attempt)
                if download_attempt < max_download_retries - 1:
                    print(
                        f"Error downloading {url}: {result}. "
                        f"Waiting {delay}s before retry..."
                    )
                    time.sleep(delay)
                else:
                    print(f"Error downloading {url}: {result}")
                    raise result
            else:
                break
        download_path = result
        print(f"Downloaded to: {download_path}")
        if os.path.exists(download_path):
            shutil.move(download_path, argyll_package_file_name)
    else:
        print(f"Package file already exists: {argyll_package_file_name}")
        print("Not downloading it again!")

    print(f"Decompressing Argyll Package: {argyll_package_file_name}")
    if sys.platform == "win32":
        with zipfile.ZipFile(argyll_package_file_name, "r") as zip_ref:
            zip_ref.extractall()
    else:
        with tarfile.open(argyll_package_file_name) as tar:
            tar.extractall()

    def cleanup():
        # cleanup the test
        shutil.rmtree(argyll_temp_path, ignore_errors=True)
        os.chdir(current_working_directory)

    argyll_path = pathlib.Path(argyll_temp_path) / f"Argyll_V{argyll_version}" / "bin"
    print(f"argyll_path: {argyll_path}")
    if argyll_path.is_dir():
        print("argyll_path is valid!")
        setcfg("argyll.dir", str(argyll_path.absolute()))
        argyll_version_string = get_argyll_version_string(
            "xicclu", True, [str(argyll_path)]
        )
        argyll_version = parse_argyll_version_string(argyll_version_string)
        print(f"argyll_version_string: {argyll_version_string}")
        print(f"argyll_version: {argyll_version}")
        setcfg("argyll.version", argyll_version_string)
        _ARGYLL_CFG["dir"] = str(argyll_path.absolute())
        _ARGYLL_CFG["version"] = argyll_version_string
        writecfg()
        os.environ["PATH"] = f"{argyll_path}{os.pathsep}{os.environ['PATH']}"
        yield argyll_path
        setcfg("argyll.dir", "")
        writecfg()
        cleanup()
    else:
        print("argyll_path is invalid!")
        cleanup()
        pytest.skip("ArgyllCMS can not be setup!")


@pytest.fixture
def setup_argyll(_setup_argyll_session):
    """Re-apply the session-detected ArgyllCMS config on every test.

    ``_setup_argyll_session`` above only runs its (potentially expensive:
    subprocess version probe, or a real download) detection once per test
    session, relying on its ``setcfg("argyll.dir"/"argyll.version", ...)``
    calls to stick around in ``config.CFG`` for the rest of the run. But
    ``config.initcfg()`` (called by several autouse fixtures across the Qt
    test files) resets ALL config keys back to defaults, including those
    two -- so any test that happens to run after an intervening
    ``initcfg()`` in the same process silently sees "no Argyll" again, even
    though the real Argyll install is right there. This surfaced as
    ``test_get_technology_strings_with_argyll_returns_expected_data``
    failing under sequential (no ``-n auto``) CI runs, where far more tests
    share one process. Re-apply the cached values on every request instead
    of trusting they survived.
    """
    if _ARGYLL_CFG:
        setcfg("argyll.dir", _ARGYLL_CFG["dir"])
        setcfg("argyll.version", _ARGYLL_CFG["version"])
    yield _setup_argyll_session


@pytest.fixture(scope="function")
def random_icc_profile():
    """Create a random ICCProfile suitable for modification."""
    rec709_gamma18 = list(get_rgb_space("Rec. 709"))
    icc_profile = ICCProfile.from_rgb_space(rec709_gamma18, b"Rec. 709 gamma 1.8")
    icc_profile_path = tempfile.mktemp(suffix=".icc")
    icc_profile.write(icc_profile_path)

    yield icc_profile, icc_profile_path

    # clean the file
    os.remove(icc_profile_path)


@pytest.fixture(scope="function")
def patch_subprocess():
    """Patch subprocess.

    Yields:
        Any: The patched subprocess class.
    """

    class Process:
        def __init__(self, output=None):
            self.output = output

        def communicate(self):
            return self.output, None

    class PatchedSubprocess:
        passed_args = []
        passed_kwargs = {}
        STDOUT = None
        PIPE = None
        output = {}
        wShowWindow = None
        STARTUPINFO = subprocess.STARTUPINFO if sys.platform == "win32" else None
        STARTF_USESHOWWINDOW = (
            subprocess.STARTF_USESHOWWINDOW if sys.platform == "win32" else None
        )
        SW_HIDE = subprocess.SW_HIDE if sys.platform == "win32" else None

        @classmethod
        def Popen(cls, *args, **kwargs):
            cls.passed_args += args
            cls.passed_kwargs.update(kwargs)
            process = Process(output=cls.output.get("".join(*args)))
            return process

    yield PatchedSubprocess


@pytest.fixture(scope="function")
def patch_argyll_util(monkeypatch):
    """Patch argyll.

    Yields:
        Any: The patched argyll class.
    """

    class PatchedArgyll:
        passed_util_name = []

        @classmethod
        def get_argyll_util(cls, util_name):
            cls.passed_util_name.append(util_name)
            return "dispwin"

    monkeypatch.setattr("DisplayCAL.real_display_size_mm.argyll", PatchedArgyll)

    yield PatchedArgyll


@pytest.fixture(scope="function")
def clear_displays():
    """Clear real_display_size_mm._displays."""
    real_display_size_mm._displays = None
    assert real_display_size_mm._displays is None
