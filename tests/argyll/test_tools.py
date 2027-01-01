import os
import sys
from unittest.mock import patch
from urllib.error import URLError

import pytest

from displaycal import config
from displaycal.argyll.tools import (
    debug_print,
    get_argyll_latest_version,
    get_argyll_util,
    get_argyll_version,
    get_argyll_version_string,
    make_argyll_compatible_path,
    verbose_print,
)
from displaycal.dev.mocks import check_call_str
from tests.data.argyll_sp_data import SUBPROCESS_COM


@pytest.fixture(scope="function")
def setup_verbose_level(request):
    """Fixture to set up the verbose level for tests."""
    from displaycal import options

    orig_value = options.VERBOSE
    options.VERBOSE = request.param
    yield
    options.VERBOSE = orig_value


@pytest.fixture(scope="function")
def setup_debug_level(request):
    """Fixture to set up the debug level for tests."""
    from displaycal import options

    orig_value = options.DEBUG
    options.DEBUG = request.param
    yield
    options.DEBUG = orig_value


# todo: deactivated test temporarily
# def test_xicclu_is_working_properly(data_files):
#     """testing if ``displaycal.argyll.xicclu.Xicclu`` is working properly"""
#     from displaycal.icc_profile import ICCProfile
#     from displaycal.argyll.xicclu import Xicclu
#
#     profile = ICCProfile(profile=data_files["default.icc"].absolute())
#     xicclu = Xicclu(profile, "r", "a", pcs="X", scale=100)
#     assert xicclu() is not None


def test_get_argyll_util(setup_argyll):
    """Test get_argyll_util() function."""
    config.initcfg()
    result = get_argyll_util("ccxxmake")
    expected_result = os.path.join(config.getcfg("argyll.dir"), "ccxxmake")
    if sys.platform == "win32":
        expected_result += ".exe"
    assert result == expected_result


def test_get_argyll_version_string_1(tmp_path, monkeypatch):
    """Test get_argyll_version_string() function."""
    utility = str(tmp_path / f"ccxxmake{config.EXE_EXT}")
    monkeypatch.setattr("displaycal.argyll.tools.getcfg", lambda name: str(tmp_path))
    monkeypatch.setattr("displaycal.argyll.tools.check_set_argyll_bin", lambda paths: True)
    monkeypatch.setattr(
        "displaycal.argyll.tools.get_argyll_util", lambda name, paths: utility
    )
    # Replacing communicate alone still launches a real utility whose pipes
    # are never drained and whose process is never reaped.
    with patch("displaycal.argyll.tools.sp.Popen") as popen:
        popen.return_value.communicate.return_value = SUBPROCESS_COM
        result = get_argyll_version_string("ccxxmake")
        popen.return_value.communicate.assert_called_once()
    expected_result = "2.3.0"
    assert result == expected_result


def test_get_argyll_version_1(setup_argyll):
    """Test get_argyll_version() function."""
    with check_call_str("displaycal.argyll.tools.get_argyll_version_string", "2.3.0"):
        result = get_argyll_version("ccxxmake")
    expected_result = [2, 3, 0]
    assert result == expected_result


def test_verbose_print_verbose_level_skipped(setup_argyll, capsys):
    """Test verbose_print() function."""
    test_value = "Test message"
    verbose_print(test_value)
    assert capsys.readouterr().out == f"{test_value}\n"


@pytest.mark.parametrize("setup_verbose_level", [3], indirect=True)
def test_verbose_print_verbose_level_is_lower_than_verbose(
    setup_argyll, setup_verbose_level, capsys
):
    """Test verbose_print() function."""
    test_value = "Test message"
    verbose_print(test_value, verbose_level=2)
    assert capsys.readouterr().out == f"{test_value}\n"


@pytest.mark.parametrize("setup_verbose_level", [3], indirect=True)
def test_verbose_print_verbose_level_is_equal_to_verbose(
    setup_argyll, setup_verbose_level, capsys
):
    """Test verbose_print() function."""
    test_value = "Test message"
    verbose_print(test_value, verbose_level=3)
    assert capsys.readouterr().out == f"{test_value}\n"


@pytest.mark.parametrize("setup_verbose_level", [3], indirect=True)
def test_verbose_print_verbose_level_is_higher_than_verbose(
    setup_argyll, setup_verbose_level, capsys
):
    """Test verbose_print() function."""
    test_value = "Test message"
    verbose_print(test_value, verbose_level=4)
    assert capsys.readouterr().out != f"{test_value}\n"


@pytest.mark.parametrize(
    "setup_verbose_level, test_value",
    [(3, True), (3, False)],
    indirect=["setup_verbose_level"],
)
def test_verbose_print_verbose_with_an_if_statement(
    setup_argyll, setup_verbose_level, test_value, capsys
):
    """Test verbose_print() function with an if statement."""
    cond1_value = ["Info:", "name", "=", "exe"]
    cond2_value = ["Info:", "name", "not found in", "PATH"]
    verbose_print(*(cond1_value if test_value else cond2_value), verbose_level=3)

    assert capsys.readouterr().out == (
        " ".join(cond1_value if test_value else cond2_value) + "\n"
    )


@pytest.mark.parametrize("setup_debug_level", [1], indirect=True)
def test_debug_print_debug_level_skipped(setup_argyll, setup_debug_level, capsys):
    """Test debug_print() function."""
    test_value = "Test message"
    debug_print(test_value)
    assert capsys.readouterr().out == f"{test_value}\n"


@pytest.mark.parametrize("setup_debug_level", [3], indirect=True)
def test_debug_print_debug_level_is_lower_than_debug(
    setup_argyll, setup_debug_level, capsys
):
    """Test debug_print() function."""
    test_value = "Test message"
    debug_print(test_value, debug_level=2)
    assert capsys.readouterr().out == f"{test_value}\n"


@pytest.mark.parametrize("setup_debug_level", [3], indirect=True)
def test_debug_print_debug_level_is_equal_to_debug(
    setup_argyll, setup_debug_level, capsys
):
    """Test debug_print() function."""
    test_value = "Test message"
    debug_print(test_value, debug_level=3)
    assert capsys.readouterr().out == f"{test_value}\n"


@pytest.mark.parametrize("setup_debug_level", [3], indirect=True)
def test_debug_print_debug_level_is_higher_than_debug(
    setup_argyll, setup_debug_level, capsys
):
    """Test debug_print() function."""
    test_value = "Test message"
    debug_print(test_value, debug_level=4)
    assert capsys.readouterr().out != f"{test_value}\n"


@pytest.mark.parametrize(
    "setup_debug_level, test_value",
    [(3, True), (3, False)],
    indirect=["setup_debug_level"],
)
def test_debug_print_debug_with_an_if_statement(
    setup_argyll, setup_debug_level, test_value, capsys
):
    """Test debug_print() function with an if statement."""
    cond1_value = ["Info:", "name", "=", "exe"]
    cond2_value = ["Info:", "name", "not found in", "PATH"]
    debug_print(*(cond1_value if test_value else cond2_value), debug_level=3)

    assert capsys.readouterr().out == (
        " ".join(cond1_value if test_value else cond2_value) + "\n"
    )


def test_make_argyll_compatible_path_1():
    """make_argyll_compatible_path is working properly with bytes input."""
    test_value = "C:\\Program Files\\some path\\executable.exe"
    result = make_argyll_compatible_path(test_value)
    if sys.platform == "win32":
        expected_result = "C:\\Program Files\\some path\\executable.exe"
    else:
        expected_result = "C_Program Files_some path_executable.exe"
    assert result == expected_result


def test_make_argyll_compatible_path_2():
    """make_argyll_compatible_path is working properly with bytes input."""
    test_value = b"C:\\Program Files\\some path\\executable.exe"
    result = make_argyll_compatible_path(test_value)
    if sys.platform == "win32":
        expected_result = b"C:\\Program Files\\some path\\executable.exe"
    else:
        expected_result = b"C_Program Files_some path_executable.exe"
    assert result == expected_result


def test_make_argyll_compatible_path_is_name_strips_path_separators():
    """A profile name/description containing '/' must not be able to smuggle
    a path separator into the sanitized filename (#819)."""
    test_value = "My Display / Profile"
    result = make_argyll_compatible_path(test_value, is_name=True)
    assert "/" not in result
    assert os.path.sep not in result
    assert result == "My Display _ Profile"


def test_make_argyll_compatible_path_is_name_strips_path_separators_bytes():
    """Same as above but for bytes input."""
    test_value = b"My Display / Profile"
    result = make_argyll_compatible_path(test_value, is_name=True)
    assert b"/" not in result
    assert result == b"My Display _ Profile"


def test_make_argyll_compatible_path_is_name_strips_all_invalid_chars():
    """is_name=True should strip the full set of filename-invalid characters,
    not just path separators."""
    test_value = 'a\\b/c:d;e*f?g"h<i>j|k'
    result = make_argyll_compatible_path(test_value, is_name=True)
    for char in '\\/:;*?"<>|':
        assert char not in result


@pytest.mark.skipif(
    os.getenv("GITHUB_ACTIONS") == "true",
    reason="Not working properly on GitHub.",
)
def test_get_argyll_version_string_returns_a_proper_value():
    """get_argyll_version_string() returns a proper value."""
    config.initcfg()

    assert get_argyll_version_string(name="ccxxmake", silent=False) != "0.0.0"


def test_get_argyll_latest_version_returns_str():
    """get_argyll_latest_version() returns a str."""
    result = get_argyll_latest_version()
    assert isinstance(result, str)


@pytest.mark.skipif(
    os.getenv("GITHUB_ACTIONS") == "true",
    reason="Test is randomly failing on CI machines.",
)
def test_get_argyll_latest_version_returns_latest_argyll_cms_version():
    """get_argyll_latest_version() returns the latest argyll cms version."""
    result = get_argyll_latest_version()
    assert result == "3.5.0"


def test_get_argyll_latest_version_returns_the_default_version_if_no_internet_connect(
    monkeypatch,
):
    """get_argyll_latest_version() returns the default argyll cms version if no internet connection."""

    def patched_urlopen(*args, **kwargs):
        raise URLError(
            "<urlopen error [Errno 8] nodename nor servname provided, or not known>"
        )

    monkeypatch.setattr("displaycal.argyll.tools.urllib.request.urlopen", patched_urlopen)
    monkeypatch.setattr("displaycal.argyll.tools.time.sleep", lambda _: None)
    get_argyll_latest_version.cache_clear()
    result = get_argyll_latest_version()
    assert result == config.DEFAULTS.get("argyll.version")
