import configparser
import os
import sys
from unittest.mock import MagicMock, patch

import pytest

from DisplayCAL import config


def test_default_values_1():
    """Test default values of module level variables."""
    from DisplayCAL import config

    config.initcfg()

    assert config.configparser.DEFAULTSECT == "Default"
    assert sys.executable == config.EXE  # venv/bin/python
    assert os.path.dirname(sys.executable) == config.EXEDIR  # venv/bin
    assert os.path.basename(sys.executable) == config.EXENAME  # python
    assert config.ISEXE is False
    # $HOME/.local/bin/pycharm-{PYCHARMVERSION}/plugins/python/helpers/pycharm/_jb_pytest_runner.py
    assert config.PYFILE != ""
    # $HOME/.local/bin/pycharm-{PYCHARMVERSION}/plugins/python/helpers/pycharm/_jb_pytest_runner.py
    assert config.PYPATH != ""
    assert config.ISAPP is False
    assert config.PYNAME != ""  # _jb_pytest_runner
    # assert config.pyext != ""  # .py  This is not valid when pytest runß directly
    # $HOME/Documents/development/displaycal/DisplayCAL
    assert config.PYDIR != ""

    if sys.platform == "linux":
        assert config.XDG_CONFIG_DIR_DEFAULT == "/etc/xdg"
        assert os.path.expanduser("~/.config") == config.XDG_CONFIG_HOME
        assert os.path.expanduser("~/.local/share") == config.XDG_DATA_HOME
        assert os.path.expanduser("~/.local/share") == config.XDG_DATA_HOME_DEFAULT

    # skip the rest of the test for now
    return

    assert [
        "/usr/share/pop",
        os.path.expanduser("~/.local/share/flatpak/exports/share"),
        "/var/lib/flatpak/exports/share",
        "/usr/local/share",
        "/usr/share",
        "/var/lib",
    ] == config.XDG_DATA_DIRS

    from DisplayCAL.meta import VERSION_STRING

    expected_data_dirs = [
        os.path.expanduser("~/.local/share/DisplayCAL"),
        os.path.expanduser("~/.local/share/doc/DisplayCAL"),
        os.path.expanduser(f"~/.local/share/doc/DisplayCAL-{VERSION_STRING}"),
        os.path.expanduser("~/.local/share/doc/displaycal"),
        os.path.expanduser("~/.local/share/doc/packages/DisplayCAL"),
        os.path.expanduser("~/.local/share/flatpak/exports/share/DisplayCAL"),
        os.path.expanduser("~/.local/share/flatpak/exports/share/doc/DisplayCAL"),
        os.path.expanduser(
            f"~/.local/share/flatpak/exports/share/doc/DisplayCAL-{VERSION_STRING}"
        ),
        os.path.expanduser("~/.local/share/flatpak/exports/share/doc/displaycal"),
        os.path.expanduser(
            "~/.local/share/flatpak/exports/share/doc/packages/DisplayCAL"
        ),
        os.path.expanduser("~/.local/share/flatpak/exports/share/icons/hicolor"),
        os.path.expanduser("~/.local/share/icons/hicolor"),
        config.PYDIR,
        os.path.expanduser(
            "~/PycharmProjects/DisplayCAL/venv/lib/python3.9/site-packages/DisplayCAL-3.8.9.3-py3.9-linux-x86_64.egg/DisplayCAL"
        ),
        "/usr/local/share/DisplayCAL",
        "/usr/local/share/doc/DisplayCAL",
        f"/usr/local/share/doc/DisplayCAL-{VERSION_STRING}",
        "/usr/local/share/doc/displaycal",
        "/usr/local/share/doc/packages/DisplayCAL",
        "/usr/local/share/icons/hicolor",
        "/usr/share/DisplayCAL",
        "/usr/share/doc/DisplayCAL",
        f"/usr/share/doc/DisplayCAL-{VERSION_STRING}",
        "/usr/share/doc/displaycal",
        "/usr/share/doc/packages/DisplayCAL",
        "/usr/share/icons/hicolor",
        "/usr/share/pop/DisplayCAL",
        "/usr/share/pop/doc/DisplayCAL",
        f"/usr/share/pop/doc/DisplayCAL-{VERSION_STRING}",
        "/usr/share/pop/doc/displaycal",
        "/usr/share/pop/doc/packages/DisplayCAL",
        "/usr/share/pop/icons/hicolor",
        "/var/lib/DisplayCAL",
        "/var/lib/doc/DisplayCAL",
        f"/var/lib/doc/DisplayCAL-{VERSION_STRING}",
        "/var/lib/doc/displaycal",
        "/var/lib/doc/packages/DisplayCAL",
        "/var/lib/flatpak/exports/share/DisplayCAL",
        "/var/lib/flatpak/exports/share/doc/DisplayCAL",
        f"/var/lib/flatpak/exports/share/doc/DisplayCAL-{VERSION_STRING}",
        "/var/lib/flatpak/exports/share/doc/displaycal",
        "/var/lib/flatpak/exports/share/doc/packages/DisplayCAL",
        "/var/lib/flatpak/exports/share/icons/hicolor",
        "/var/lib/icons/hicolor",
    ]
    assert sorted(config.DATA_DIRS) == sorted(expected_data_dirs)


# get_hidpi_scaling_factor
@pytest.mark.parametrize(
    "platform,expected",
    [
        ("darwin", 1.0),
        ("win32", 1.0),
    ],
)
def test_get_hidpi_scaling_factor_mac_win(monkeypatch, platform, expected):
    monkeypatch.setattr(sys, "platform", platform)
    assert config.get_hidpi_scaling_factor() == expected


def test_get_hidpi_scaling_factor_xrdb(monkeypatch):
    # Simulate Linux, xrdb present, Xft.dpi found
    monkeypatch.setattr(sys, "platform", "linux")
    # Patch which to return True for "xrdb"
    monkeypatch.setattr("DisplayCAL.util_os.which", lambda name: name == "xrdb")
    # Patch get_default_dpi to return 96
    monkeypatch.setattr(config, "get_default_dpi", lambda: 96)

    # Patch subprocess.Popen to simulate xrdb output
    class DummyPopen:
        def __init__(self, *a, **k):
            pass

        def communicate(self):
            return (b"Xft.dpi:        192\n", b"")

    monkeypatch.setattr("subprocess.Popen", DummyPopen)
    assert config.get_hidpi_scaling_factor() == 2.0


def test_get_hidpi_scaling_factor_xrdb_invalid(monkeypatch):
    # Simulate Linux, xrdb present, Xft.dpi invalid
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("DisplayCAL.util_os.which", lambda name: name == "xrdb")
    monkeypatch.setattr(config, "get_default_dpi", lambda: 96)

    class DummyPopen:
        def __init__(self, *a, **k):
            pass

        def communicate(self):
            return (b"Xft.dpi:        notanumber\n", b"")

    monkeypatch.setattr("subprocess.Popen", DummyPopen)
    # Should fall through and return None
    assert config.get_hidpi_scaling_factor() is None


def test_get_hidpi_scaling_factor_kde(monkeypatch):
    # Simulate Linux, no xrdb, KDE desktop, QT_SCREEN_SCALE_FACTORS set
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("DisplayCAL.util_os.which", lambda name: False)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    monkeypatch.setenv("QT_SCREEN_SCALE_FACTORS", "1.5;2.0")

    # Patch wx and real_display_size_mm to avoid wx dependency
    class DummyWx:
        @staticmethod
        def GetApp():
            return None

    monkeypatch.setitem(
        sys.modules, "DisplayCAL.wx_addons", type("mod", (), {"wx": DummyWx})
    )
    # Should use first factor
    assert config.get_hidpi_scaling_factor() == 1.5


def test_get_hidpi_scaling_factor_gnome(monkeypatch):
    # Simulate Linux, no xrdb, not KDE, gsettings present
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("DisplayCAL.util_os.which", lambda name: name == "gsettings")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")

    # Patch subprocess.Popen to simulate gsettings output
    class DummyPopen:
        def __init__(self, *a, **k):
            pass

        def communicate(self):
            return (b"uint32 2", b"")

    monkeypatch.setattr("subprocess.Popen", DummyPopen)
    assert config.get_hidpi_scaling_factor() == 2.0


def test_get_hidpi_scaling_factor_none(monkeypatch):
    # Simulate Linux, no xrdb, not KDE, no gsettings
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("DisplayCAL.util_os.which", lambda name: False)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "XFCE")
    assert config.get_hidpi_scaling_factor() is None


# getcfg debug_print fix (#698)


def test_getcfg_no_debug_print_for_none_default(monkeypatch):
    """debug_print must not fire when the fallback default value is None."""
    monkeypatch.setattr(config, "DEBUG", True)
    mock_debug_print = MagicMock()
    monkeypatch.setattr(config, "debug_print", mock_debug_print)

    fresh_cfg = config.CaseSensitiveConfigParser()
    # "argyll.dir" has DEFAULTS["argyll.dir"] = None
    config.getcfg("argyll.dir", fallback=True, cfg=fresh_cfg)

    mock_debug_print.assert_not_called()


def test_getcfg_debug_print_called_for_non_none_default(monkeypatch):
    """debug_print must fire when the fallback default value is not None."""
    monkeypatch.setattr(config, "DEBUG", True)
    mock_debug_print = MagicMock()
    monkeypatch.setattr(config, "debug_print", mock_debug_print)

    fresh_cfg = config.CaseSensitiveConfigParser()
    # "calibration.ambient_viewcond_adjust" has DEFAULTS value of 0 (not None)
    config.getcfg("calibration.ambient_viewcond_adjust", fallback=True, cfg=fresh_cfg)

    mock_debug_print.assert_called_once()


# getcfg's "*.file" path-correction branch also matched any key ending in
# "profile" (since "profile" itself ends with the substring "file"), so a
# missing/nonexistent path stored under a "...profile" key was silently
# replaced by that key's bundled default instead of being returned as-is --
# breaking every "is this profile path missing?" check built on getcfg.


@pytest.mark.parametrize(
    "name",
    [
        "3dlut.input.profile",
        "3dlut.abstract.profile",
        "3dlut.output.profile",
        "measurement_report.output_profile",
        "measurement_report.devlink_profile",
        "measurement_report.simulation_profile",
        "gamap_profile",
        "tc_precond_profile",
    ],
)
def test_getcfg_does_not_correct_nonexistent_profile_paths(name):
    """A nonexistent path under a "...profile" key must round-trip as-is.

    Regression test: these keys end in "profile", which itself ends with the
    substring "file", so they used to be wrongly caught by the ".file"-only
    path-correction branch meant for keys like "calibration.file" /
    "testchart.file" and silently replaced with the key's bundled default.
    """
    previous = config.getcfg(name, fallback=False)
    try:
        config.setcfg(name, "/no/such/profile.icc")
        assert config.getcfg(name) == "/no/such/profile.icc"
    finally:
        config.setcfg(name, previous)


def test_getcfg_still_corrects_calibration_file():
    """The intended ".file" keys keep falling back when the path is gone."""
    previous = config.getcfg("calibration.file", fallback=False)
    try:
        config.setcfg("calibration.file", "/no/such/calibration.cal")
        assert config.getcfg("calibration.file") != "/no/such/calibration.cal"
    finally:
        config.setcfg("calibration.file", previous)


# initcfg combined "if not module" block (#698)


def _make_ini(tmp_path: os.PathLike) -> None:
    """Write a minimal DisplayCAL.ini so fetch_config_files finds it."""
    ini = tmp_path / "DisplayCAL.ini"
    ini.write_text("[Default]\n")


def test_initcfg_sets_lang_default(monkeypatch, tmp_path):
    """initcfg() without a module sets lang when absent from config."""
    _make_ini(tmp_path)
    monkeypatch.setattr(config, "CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(config, "CONFIG_SYS", str(tmp_path))

    fresh_cfg = config.CaseSensitiveConfigParser()
    config.initcfg(cfg=fresh_cfg)

    assert fresh_cfg.get(configparser.DEFAULTSECT, "lang", fallback=None) is not None


def test_initcfg_sets_calibration_ambient_default(monkeypatch, tmp_path):
    """initcfg() without a module sets calibration.ambient_viewcond_adjust when absent."""
    _make_ini(tmp_path)
    monkeypatch.setattr(config, "CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(config, "CONFIG_SYS", str(tmp_path))

    fresh_cfg = config.CaseSensitiveConfigParser()
    config.initcfg(cfg=fresh_cfg)

    value = fresh_cfg.get(
        configparser.DEFAULTSECT, "calibration.ambient_viewcond_adjust", fallback=None
    )
    assert value == config.DEFAULTS["calibration.ambient_viewcond_adjust"]


def test_initcfg_sets_profile_save_path_default(monkeypatch, tmp_path):
    """initcfg() without a module sets profile.save_path to STORAGE when absent."""
    _make_ini(tmp_path)
    monkeypatch.setattr(config, "CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(config, "CONFIG_SYS", str(tmp_path))

    fresh_cfg = config.CaseSensitiveConfigParser()
    config.initcfg(cfg=fresh_cfg)

    value = fresh_cfg.get(configparser.DEFAULTSECT, "profile.save_path", fallback=None)
    assert value == config.STORAGE


def test_initcfg_module_skips_defaults(monkeypatch, tmp_path):
    """initcfg() with a module arg must not touch the module-only defaults."""
    ini = tmp_path / "DisplayCAL-apply-profiles.ini"
    ini.write_text("[Default]\n")
    monkeypatch.setattr(config, "CONFIG_HOME", str(tmp_path))

    fresh_cfg = config.CaseSensitiveConfigParser()
    mock_setcfg = MagicMock()
    monkeypatch.setattr(config, "setcfg", mock_setcfg)

    config.initcfg(module="apply-profiles", cfg=fresh_cfg)

    set_keys = {call.args[0] for call in mock_setcfg.call_args_list}
    assert "lang" not in set_keys
    assert "calibration.ambient_viewcond_adjust" not in set_keys
    assert "profile.save_path" not in set_keys


# writecfg atomicity/locking and oversized-config quarantine (#828)


def test_writecfg_writes_atomically_and_locks(monkeypatch, tmp_path):
    """writecfg() must write via a locked temp file + atomic replace."""
    monkeypatch.setattr(config, "CONFIG_HOME", str(tmp_path))

    fresh_cfg = config.CaseSensitiveConfigParser()
    fresh_cfg.add_section(config.configparser.DEFAULTSECT)
    config.setcfg("lang", "en", cfg=fresh_cfg)

    assert config.writecfg(cfg=fresh_cfg) is True

    cfgfile = tmp_path / f"{config.APPBASENAME}.ini"
    assert cfgfile.is_file()
    assert "lang = en" in cfgfile.read_text()

    # No leftover temp files from the atomic-replace step.
    assert [p for p in tmp_path.iterdir() if p.suffix == ".tmp"] == []
    # The lock file used to serialize concurrent writers must exist.
    assert (tmp_path / f"{config.APPBASENAME}.ini.lock").is_file()


def test_writecfg_blocks_while_lock_held(monkeypatch, tmp_path):
    """A concurrent writer must wait for the lock instead of interleaving."""
    import threading
    import time as time_module

    monkeypatch.setattr(config, "CONFIG_HOME", str(tmp_path))
    cfgfile = tmp_path / f"{config.APPBASENAME}.ini"
    lockfilename = tmp_path / f"{config.APPBASENAME}.ini.lock"

    fresh_cfg = config.CaseSensitiveConfigParser()
    fresh_cfg.add_section(config.configparser.DEFAULTSECT)
    config.setcfg("lang", "en", cfg=fresh_cfg)

    # Hold the exclusive lock ourselves first, simulating a second process
    # (e.g. the profile loader) already mid-write.
    held_lockfile = open(lockfilename, "a+b")
    lock = config.FileLock(held_lockfile, exclusive=True, blocking=True)

    result = {}

    def writer():
        result["ok"] = config.writecfg(cfg=fresh_cfg)

    t = threading.Thread(target=writer)
    t.start()
    time_module.sleep(0.2)
    # writecfg() must still be blocked waiting for our lock.
    assert t.is_alive()
    assert not cfgfile.exists()

    lock.unlock()
    held_lockfile.close()
    t.join(timeout=5)

    assert not t.is_alive()
    assert result.get("ok") is True
    assert "lang = en" in cfgfile.read_text()


def test_initcfg_reads_ini_as_utf8(monkeypatch, tmp_path):
    """initcfg() must decode the ini file as UTF-8 regardless of OS locale.

    writecfg() always encodes as UTF-8 (str.encode() defaults to it
    regardless of locale). If initcfg()'s cfg.read() ever again omits an
    explicit encoding, Python falls back to the OS locale's preferred
    encoding, which on Windows without the "Beta: UTF-8" system-locale
    option is a legacy codepage (e.g. cp1252). That mismatch mis-decodes
    non-ASCII option values on every read, and since writecfg() re-encodes
    the already-garbled string as UTF-8 again, the mojibake compounds on
    every read/write cycle (issue #828).
    """
    monkeypatch.setattr(config, "CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(config, "CONFIG_SYS", str(tmp_path))

    value = "C:\\Users\\Foo\\target 110cdm² gamma 2.2.cal"
    ini = tmp_path / "DisplayCAL.ini"
    ini.write_bytes(f"[Default]\nlast_cal_path = {value}\n".encode())

    fresh_cfg = config.CaseSensitiveConfigParser()
    with patch.object(fresh_cfg, "read", wraps=fresh_cfg.read) as mock_read:
        config.initcfg(cfg=fresh_cfg)
        assert mock_read.call_args.kwargs.get("encoding") == "utf-8"

    assert (
        fresh_cfg.get(configparser.DEFAULTSECT, "last_cal_path", fallback=None) == value
    )


def test_fetch_config_files_quarantines_oversized_file(monkeypatch, tmp_path):
    """A pathologically large config file must be quarantined, not parsed."""
    monkeypatch.setattr(config, "MAX_CFG_FILE_SIZE", 64)
    cfgfile = tmp_path / "DisplayCAL.ini"
    cfgfile.write_text("[Default]\nlast_icc_path = " + ("x" * 200) + "\n")

    cfgfiles = config.fetch_config_files(["DisplayCAL"], [str(tmp_path)])

    assert cfgfiles == []
    assert not cfgfile.exists()
    quarantined = list(tmp_path.glob("DisplayCAL.ini.corrupt-*"))
    assert len(quarantined) == 1


def test_fetch_config_files_loads_normal_sized_file(monkeypatch, tmp_path):
    """A normal-sized config file must load as before."""
    monkeypatch.setattr(config, "MAX_CFG_FILE_SIZE", 10 * 1024 * 1024)
    cfgfile = tmp_path / "DisplayCAL.ini"
    cfgfile.write_text("[Default]\nlang = en\n")

    cfgfiles = config.fetch_config_files(["DisplayCAL"], [str(tmp_path)])

    assert cfgfiles == [str(cfgfile)]
    assert cfgfile.exists()


def test_get_ui_toolkit_reads_persisted_preference(monkeypatch):
    """Without an override flag/env var, the persisted ui.toolkit config wins."""
    monkeypatch.setattr(sys, "argv", ["DisplayCAL"])
    monkeypatch.delenv("DISPLAYCAL_UI", raising=False)
    monkeypatch.setattr(
        config, "getcfg", lambda name: "qt" if name == "ui.toolkit" else None
    )

    assert config.get_ui_toolkit() == "qt"


def test_get_ui_toolkit_defaults_to_wx(monkeypatch):
    """With no flag, env var, or persisted preference, wx is the default."""
    monkeypatch.setattr(sys, "argv", ["DisplayCAL"])
    monkeypatch.delenv("DISPLAYCAL_UI", raising=False)
    monkeypatch.setattr(
        config, "getcfg", lambda name: "wx" if name == "ui.toolkit" else None
    )

    assert config.get_ui_toolkit() == "wx"


def test_get_ui_toolkit_qt_flag_overrides_persisted_wx(monkeypatch):
    """The --qt flag forces Qt for this process regardless of the saved pref."""
    monkeypatch.setattr(sys, "argv", ["DisplayCAL", "--qt"])
    monkeypatch.delenv("DISPLAYCAL_UI", raising=False)
    monkeypatch.setattr(
        config, "getcfg", lambda name: "wx" if name == "ui.toolkit" else None
    )

    assert config.get_ui_toolkit() == "qt"


def test_get_ui_toolkit_wx_flag_overrides_persisted_qt(monkeypatch):
    """The --wx flag forces wx for this process regardless of the saved pref."""
    monkeypatch.setattr(sys, "argv", ["DisplayCAL", "--wx"])
    monkeypatch.delenv("DISPLAYCAL_UI", raising=False)
    monkeypatch.setattr(
        config, "getcfg", lambda name: "qt" if name == "ui.toolkit" else None
    )

    assert config.get_ui_toolkit() == "wx"


def test_get_ui_toolkit_env_var_overrides_persisted_preference(monkeypatch):
    """DISPLAYCAL_UI takes precedence over the persisted ui.toolkit config."""
    monkeypatch.setattr(sys, "argv", ["DisplayCAL"])
    monkeypatch.setenv("DISPLAYCAL_UI", "qt")
    monkeypatch.setattr(
        config, "getcfg", lambda name: "wx" if name == "ui.toolkit" else None
    )

    assert config.get_ui_toolkit() == "qt"


@pytest.mark.parametrize(
    "session, display, gdk_backend, qpa_platform, expected",
    [
        ("wayland", ":0", None, None, ("x11", "xcb")),
        ("wayland", ":0", "wayland", "wayland", ("wayland", "wayland")),
        ("wayland", None, None, None, (None, None)),
        ("x11", ":0", None, None, (None, None)),
    ],
)
def test_use_xwayland_for_ui(
    monkeypatch, session, display, gdk_backend, qpa_platform, expected
):
    """The UI is moved to XWayland only in a Wayland session that has XWayland.

    Backends the user has set themselves are kept.
    """
    for name, value in (
        ("XDG_SESSION_TYPE", session),
        ("DISPLAY", display),
        ("GDK_BACKEND", gdk_backend),
        ("QT_QPA_PLATFORM", qpa_platform),
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    config.use_xwayland_for_ui()

    assert (os.getenv("GDK_BACKEND"), os.getenv("QT_QPA_PLATFORM")) == expected


@pytest.mark.parametrize(
    "session, gdk_backend, expected",
    [
        ("wayland", None, True),
        ("wayland", "wayland,x11", True),
        ("wayland", "*", True),
        ("wayland", "x11", False),
        ("wayland", "x11,wayland", False),
        ("x11", None, False),
    ],
)
def test_is_ui_native_wayland_wx(monkeypatch, session, gdk_backend, expected):
    """Without a Qt application, the GDK backend decides."""
    monkeypatch.delitem(sys.modules, "qtpy", raising=False)
    monkeypatch.setenv("XDG_SESSION_TYPE", session)
    if gdk_backend is None:
        monkeypatch.delenv("GDK_BACKEND", raising=False)
    else:
        monkeypatch.setenv("GDK_BACKEND", gdk_backend)

    assert config.is_ui_native_wayland() is expected


@pytest.mark.parametrize(
    "session, platform_name, expected",
    [
        ("wayland", "wayland", True),
        ("wayland", "wayland-egl", True),
        ("wayland", "xcb", False),
        ("x11", "wayland", False),
    ],
)
def test_is_ui_native_wayland_qt(monkeypatch, session, platform_name, expected):
    """With a Qt application, the platform plugin Qt loaded decides."""
    app = MagicMock()
    app.platformName.return_value = platform_name
    qtgui = MagicMock()
    qtgui.QGuiApplication.instance.return_value = app
    monkeypatch.setitem(sys.modules, "qtpy", MagicMock(QtGui=qtgui))
    monkeypatch.setitem(sys.modules, "qtpy.QtGui", qtgui)
    monkeypatch.setenv("XDG_SESSION_TYPE", session)
    # GDK's choice must not matter for a Qt UI
    monkeypatch.setenv("GDK_BACKEND", "x11" if expected else "wayland")

    assert config.is_ui_native_wayland() is expected


def _offer_qt_cfg(monkeypatch, offer_qt=1, toolkit="wx"):
    """Patch getcfg for should_offer_qt_ui() and clear any toolkit override."""
    monkeypatch.setattr(sys, "argv", ["DisplayCAL"])
    monkeypatch.delenv("DISPLAYCAL_UI", raising=False)
    values = {"ui.offer_qt": offer_qt, "ui.toolkit": toolkit}
    monkeypatch.setattr(config, "getcfg", lambda name: values.get(name))


@pytest.mark.parametrize(
    "argv, env, expected",
    [
        (["DisplayCAL"], None, None),
        (["DisplayCAL", "--qt"], None, "qt"),
        (["DisplayCAL", "--wx"], "qt", "wx"),
        (["DisplayCAL"], "WX", "wx"),
        (["DisplayCAL"], "gtk", None),
    ],
)
def test_get_ui_toolkit_override(monkeypatch, argv, env, expected):
    """Only the --qt/--wx flags and DISPLAYCAL_UI force a toolkit."""
    monkeypatch.setattr(sys, "argv", argv)
    if env is None:
        monkeypatch.delenv("DISPLAYCAL_UI", raising=False)
    else:
        monkeypatch.setenv("DISPLAYCAL_UI", env)

    assert config.get_ui_toolkit_override() == expected


def test_should_offer_qt_ui_on_wx_by_preference(monkeypatch):
    """A wx user who hasn't opted out gets the Qt offer."""
    _offer_qt_cfg(monkeypatch)
    monkeypatch.setattr(config.importlib.util, "find_spec", lambda name: object())

    assert config.should_offer_qt_ui() is True


@pytest.mark.parametrize(
    "offer_qt, toolkit, argv, env",
    [
        (0, "wx", ["DisplayCAL"], None),
        (1, "qt", ["DisplayCAL"], None),
        (1, "wx", ["DisplayCAL", "--wx"], None),
        (1, "wx", ["DisplayCAL"], "wx"),
    ],
    ids=("opted out", "already on Qt", "--wx flag", "DISPLAYCAL_UI=wx"),
)
def test_should_offer_qt_ui_skipped(monkeypatch, offer_qt, toolkit, argv, env):
    """No offer after opting out, on Qt, or when wx is forced for the process."""
    _offer_qt_cfg(monkeypatch, offer_qt, toolkit)
    monkeypatch.setattr(sys, "argv", argv)
    if env:
        monkeypatch.setenv("DISPLAYCAL_UI", env)
    monkeypatch.setattr(config.importlib.util, "find_spec", lambda name: object())

    assert config.should_offer_qt_ui() is False


def test_should_offer_qt_ui_skipped_without_qt(monkeypatch):
    """No offer when PySide6 isn't installed."""
    _offer_qt_cfg(monkeypatch)
    monkeypatch.setattr(
        config.importlib.util,
        "find_spec",
        lambda name: None if name == "PySide6" else object(),
    )

    assert config.should_offer_qt_ui() is False


def test_restart_application_reexecs_process(monkeypatch):
    """restart_application() re-execs via os.execv, stripping --qt/--wx flags."""
    monkeypatch.setattr(
        sys, "orig_argv", ["python3", "DisplayCAL", "--qt", "--verbose"]
    )
    monkeypatch.setattr(sys, "executable", "/usr/bin/python3")
    monkeypatch.delattr(sys, "frozen", raising=False)
    calls = []
    monkeypatch.setattr(config.os, "execv", lambda *args: calls.append(args))

    config.restart_application()

    assert calls == [
        ("/usr/bin/python3", ["/usr/bin/python3", "DisplayCAL", "--verbose"])
    ]


def test_restart_application_keeps_the_code_of_the_appimage(monkeypatch):
    """The AppImage runs "python3 -c <code>", sys.argv only has the "-c"."""
    python = "/tmp/.mount_DisplayCAL/usr/bin/python3"
    code = "import sys; from DisplayCAL.main import main; sys.exit(main())"
    monkeypatch.setattr(sys, "argv", ["-c", "--wx"])
    monkeypatch.setattr(sys, "orig_argv", [python, "-c", code, "--wx"])
    monkeypatch.setattr(sys, "executable", python)
    monkeypatch.delattr(sys, "frozen", raising=False)
    calls = []
    monkeypatch.setattr(config.os, "execv", lambda *args: calls.append(args))

    config.restart_application()

    assert calls == [(python, [python, "-c", code])]


def test_restart_application_frozen_omits_script_arg(monkeypatch):
    """A frozen (py2exe/PyInstaller) build re-execs its own exe, not a script."""
    monkeypatch.setattr(sys, "argv", ["/Applications/DisplayCAL.app", "--wx"])
    monkeypatch.setattr(sys, "executable", "/Applications/DisplayCAL.app")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    calls = []
    monkeypatch.setattr(config.os, "execv", lambda *args: calls.append(args))

    config.restart_application()

    assert calls == [("/Applications/DisplayCAL.app", ["/Applications/DisplayCAL.app"])]


def test_restart_application_starts_the_app_in_a_macos_bundle(monkeypatch):
    """In a py2app bundle sys.executable is a plain Python, not DisplayCAL."""
    macos = "/Applications/DisplayCAL/DisplayCAL.app/Contents/MacOS"
    monkeypatch.setattr(sys, "argv", ["__boot__.py", "--wx"])
    monkeypatch.setattr(sys, "executable", f"{macos}/python")
    monkeypatch.setattr(sys, "frozen", "macosx_app", raising=False)
    monkeypatch.setenv("EXECUTABLEPATH", f"{macos}/DisplayCAL")
    calls = []
    monkeypatch.setattr(config.os, "execv", lambda *args: calls.append(args))

    config.restart_application()

    assert calls == [(f"{macos}/DisplayCAL", [f"{macos}/DisplayCAL"])]


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges")
def test_get_data_path_follows_symlinked_argyll_tools(tmp_path, monkeypatch):
    """Homebrew links Argyll's tools into /opt/homebrew/bin; its ref folder
    sits beside the real ones (Cellar/argyll-cms/<version>/ref)."""
    real = tmp_path / "Cellar" / "argyll-cms" / "3.5.0"
    (real / "bin").mkdir(parents=True)
    (real / "ref").mkdir()
    (real / "ref" / "Rec709.icm").write_bytes(b"icc")
    (real / "bin" / "dispcal").write_bytes(b"")
    linked = tmp_path / "bin"
    linked.mkdir()
    (linked / "dispcal").symlink_to(real / "bin" / "dispcal")
    monkeypatch.setattr(config, "DATA_DIRS", [])
    monkeypatch.setattr(config, "EXTRA_DATA_DIRS", [])
    orig = config.getcfg("argyll.dir")
    config.setcfg("argyll.dir", str(linked))
    try:
        found = config.get_data_path("ref/Rec709.icm")
    finally:
        config.setcfg("argyll.dir", orig)

    assert found == str(real / "ref" / "Rec709.icm")


def test_get_data_path_finds_macports_argyll_ref(tmp_path, monkeypatch):
    """MacPorts has Argyll's tools in /opt/local/bin and its reference files
    in /opt/local/share/argyll/ref (#1049)."""
    prefix = tmp_path / "opt" / "local"
    ref = prefix / "share" / "argyll" / "ref"
    ref.mkdir(parents=True)
    (ref / "Rec709.icm").write_bytes(b"icc")
    (prefix / "bin").mkdir()
    (prefix / "bin" / f"dispcal{config.EXE_EXT}").write_bytes(b"")
    monkeypatch.setattr(config, "DATA_DIRS", [])
    monkeypatch.setattr(config, "EXTRA_DATA_DIRS", [])
    monkeypatch.setattr(config, "which", lambda name: None)
    orig = config.getcfg("argyll.dir")
    config.setcfg("argyll.dir", str(prefix / "bin"))
    try:
        found = config.get_data_path("ref/Rec709.icm")
    finally:
        config.setcfg("argyll.dir", orig)

    assert found is not None
    assert os.path.realpath(found) == os.path.realpath(ref / "Rec709.icm")


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges")
def test_get_data_path_falls_back_to_argyll_on_path(tmp_path, monkeypatch):
    """The configured Argyll folder is gone (a USB stick that isn't plugged
    in): the tools come from the PATH, and so do their reference files."""
    real = tmp_path / "Cellar" / "argyll-cms" / "3.5.0"
    (real / "bin").mkdir(parents=True)
    (real / "ref").mkdir()
    (real / "ref" / "Rec709.icm").write_bytes(b"icc")
    (real / "bin" / "dispcal").write_bytes(b"")
    linked = tmp_path / "bin"
    linked.mkdir()
    (linked / "dispcal").symlink_to(real / "bin" / "dispcal")
    monkeypatch.setattr(config, "DATA_DIRS", [])
    monkeypatch.setattr(config, "EXTRA_DATA_DIRS", [])
    monkeypatch.setattr(config, "which", lambda name: str(linked / name))
    orig = config.getcfg("argyll.dir")
    config.setcfg("argyll.dir", str(tmp_path / "Volumes" / "STICK" / "Argyll" / "bin"))
    try:
        found = config.get_data_path("ref/Rec709.icm")
    finally:
        config.setcfg("argyll.dir", orig)

    assert found == str(real / "ref" / "Rec709.icm")


def test_get_data_path_leaves_the_path_alone_when_argyll_dir_has_ref(
    tmp_path, monkeypatch
):
    """Every icon goes through get_data_path: no PATH scan when not needed."""
    argyll = tmp_path / "Argyll" / "bin"
    argyll.mkdir(parents=True)
    (tmp_path / "Argyll" / "ref").mkdir()
    (tmp_path / "Argyll" / "ref" / "Rec709.icm").write_bytes(b"icc")
    monkeypatch.setattr(config, "DATA_DIRS", [])
    monkeypatch.setattr(config, "EXTRA_DATA_DIRS", [])
    monkeypatch.setattr(config, "which", lambda name: pytest.fail("PATH scanned"))
    orig = config.getcfg("argyll.dir")
    config.setcfg("argyll.dir", str(argyll))
    try:
        found = config.get_data_path("ref/Rec709.icm")
    finally:
        config.setcfg("argyll.dir", orig)

    assert found == str(tmp_path / "Argyll" / "ref" / "Rec709.icm")


def test_setup_cafile_replaces_a_file_that_does_not_exist(tmp_path, monkeypatch):
    """py2app can set `SSL_CERT_FILE` to a file that isn't in the app (#1244)."""
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "openssl.ca" / "no-such-file"))

    config._setup_cafile()

    assert os.path.isfile(os.environ["SSL_CERT_FILE"])


def test_setup_cafile_uses_the_bundled_file_without_certifi(tmp_path, monkeypatch):
    """The CA file shipped with DisplayCAL is used if certifi has none."""
    bundled = tmp_path / "cacert.pem"
    bundled.write_text("bundled")
    monkeypatch.setitem(sys.modules, "certifi", None)
    monkeypatch.setattr(config, "get_data_path", lambda name: str(tmp_path / name))
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "no-such-file"))

    config._setup_cafile()

    assert os.environ["SSL_CERT_FILE"] == str(bundled)


def test_setup_cafile_keeps_an_existing_file(tmp_path, monkeypatch):
    """A CA file chosen by the user is not replaced."""
    chosen = tmp_path / "chosen.pem"
    chosen.write_text("chosen")
    monkeypatch.setenv("SSL_CERT_FILE", str(chosen))

    config._setup_cafile()

    assert os.environ["SSL_CERT_FILE"] == str(chosen)


def test_setup_cafile_uses_the_bundled_file_in_the_macos_app(tmp_path, monkeypatch):
    """In the app, certifi would extract a temporary copy from a ZIP file."""
    bundled = tmp_path / "cacert.pem"
    bundled.write_text("bundled")
    monkeypatch.setattr(config, "ISAPP", True)
    monkeypatch.setattr(config, "get_data_path", lambda name: str(tmp_path / name))
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "no-such-file"))

    config._setup_cafile()

    assert os.environ["SSL_CERT_FILE"] == str(bundled)


# is_first_run (#1251)


def test_is_first_run_ignores_other_config_files(user_config_file, tmp_path):
    """Only the user's own main config file tells that the user was here before."""
    content = "[Default]\nlang = en\n"
    for name in ("apply-profiles", "testchart-editor"):
        path = user_config_file.with_name(f"{config.APPBASENAME}-{name}.ini")
        path.write_text(content)
    (tmp_path / "system" / user_config_file.name).write_text(content)
    config.initcfg()
    assert config.is_first_run()


def test_is_first_run_when_config_file_is_created_later(user_config_file):
    """Writing the config during the first run must not change the answer."""
    config.initcfg()
    assert config.writecfg()
    assert user_config_file.is_file()
    config.initcfg()
    assert config.is_first_run()


def test_is_first_run_with_corrupted_config_file(monkeypatch, user_config_file):
    """A returning user isn't new because the config file had to be moved away."""
    monkeypatch.setattr(config, "MAX_CFG_FILE_SIZE", 64)
    user_config_file.write_text("[Default]\nlast_icc_path = " + "x" * 200 + "\n")
    config.initcfg()
    assert not user_config_file.exists()
    assert not config.is_first_run()


# Settings with the path of a bundled file (#1302)


BUNDLED = "ref/ACES.icm"


def _load_ini(monkeypatch, tmp_path, *lines):
    """Load a DisplayCAL.ini with the given lines into a new configuration."""
    ini = tmp_path / f"{config.APPBASENAME}.ini"
    ini.write_text("\n".join(("[Default]", *lines)) + "\n")
    monkeypatch.setattr(config, "CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(config, "CONFIG_SYS", str(tmp_path))
    cfg = config.CaseSensitiveConfigParser()
    config.initcfg(cfg=cfg, force_load=True)
    return cfg, ini


@pytest.mark.parametrize(
    "option",
    [
        "3dlut.input.profile",
        "calibration.file",
        "gamap_profile",
        "measurement_report.simulation_profile",
    ],
)
@pytest.mark.parametrize(
    "saved",
    [
        "/opt/displaycal/venv/lib/python3.13/site-packages/DisplayCAL/ref/ACES.icm",
        "/tmp/.mount_abc/site-packages/displaycal/data/ref/ACES.icm",
        "/Users/me/Downloads/DisplayCAL.app/Contents/Resources/ref/ACES.icm",
        "/home/me/.local/share/DisplayCAL/dl/Argyll_V3.5.0/ref/ACES.icm",
        "/usr/share/color/argyll/ref/ACES.icm",
        BUNDLED,
    ],
)
def test_bundled_path_of_another_install_is_resolved(
    monkeypatch, tmp_path, option, saved
):
    """A bundled file is found even if another version or package saved it."""
    cfg, _ini = _load_ini(monkeypatch, tmp_path, f"{option} = {saved}")
    assert config.getcfg(option, cfg=cfg) == config.get_data_path(BUNDLED)


def test_bundled_chart_of_4_0_is_resolved(monkeypatch, tmp_path):
    """The charts are found too, not only the profiles."""
    chart = "ref/verify_extended.ti1"
    saved = f"/usr/lib/python3/dist-packages/displaycal/data/{chart}"
    cfg, _ini = _load_ini(monkeypatch, tmp_path, f"measurement_report.chart = {saved}")
    assert config.getcfg("measurement_report.chart", cfg=cfg) == config.get_data_path(
        chart
    )


def test_user_files_in_a_ref_folder_keep_their_path(monkeypatch, tmp_path):
    """A bundled file isn't used in place of a file of the user."""
    user_file = tmp_path / "ref" / "ACES.icm"
    user_file.parent.mkdir()
    user_file.touch()
    line = f"3dlut.input.profile = {user_file}"
    cfg, _ini = _load_ini(monkeypatch, tmp_path, line)
    assert config.getcfg("3dlut.input.profile", cfg=cfg) == str(user_file)

    user_file.unlink()
    cfg, _ini = _load_ini(monkeypatch, tmp_path, line)
    assert config.getcfg("3dlut.input.profile", cfg=cfg) == str(user_file)
