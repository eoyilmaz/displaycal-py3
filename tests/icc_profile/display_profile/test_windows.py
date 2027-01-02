"""Tests for the Windows display profile set/unset functions (issue #1077)."""

from __future__ import annotations

from unittest import mock

import pytest

from displaycal.icc_profile.constants import WCS_PROFILE_MANAGEMENT_SCOPE
from displaycal.icc_profile.display_profile import windows as _icc
from displaycal.system.windows.mscms_types import COLORPROFILESUBTYPE, COLORPROFILETYPE

DEVICEKEY = (
    "\\Registry\\Machine\\System\\CurrentControlSet\\Control\\Class\\"
    "{4d36e96e-e325-11ce-bfc1-08002be10318}\\0015"
)
SCOPE = WCS_PROFILE_MANAGEMENT_SCOPE["CURRENT_USER"]


class FakeWCS:
    """A fake WCSManagerProxy keeping one association list per device.

    The last entry of the list is the default profile, as in the registry.

    Args:
        profiles (list[str]): The initially associated profiles.
        reorder_on_reassociate (bool): If True, associating an already
            associated profile moves it to the end of the list, like Windows
            did before Windows 11 25H2. If False, it is a silent no-op, like
            Windows 11 25H2.
        default_error (bool): If True, ``get_default_color_profile`` raises
            OSError, like it does when HDR is enabled.
        ac_profiles (tuple[str, ...]): The initial Advanced Color (ICMProfileAC)
            associations, default last.
        ac_noop (bool): If True, the display color profile APIs succeed
            without storing anything, like on a remote desktop session's
            virtual display (#1119 review).
    """

    def __init__(
        self,
        profiles: list[str],
        reorder_on_reassociate: bool = False,
        default_error: bool = False,
        ac_profiles: tuple[str, ...] = (),
        ac_noop: bool = False,
    ) -> None:
        self.profiles = list(profiles)
        self.reorder_on_reassociate = reorder_on_reassociate
        self.default_error = default_error
        self.ac_profiles = list(ac_profiles)
        self.ac_noop = ac_noop
        self.calls = []

    def associate_color_profile_with_device(self, scope, profile_name, device_key):
        self.calls.append(("associate", profile_name))
        if profile_name in self.profiles:
            if self.reorder_on_reassociate:
                self.profiles.remove(profile_name)
                self.profiles.append(profile_name)
            return
        self.profiles.append(profile_name)

    def disassociate_color_profile_from_device(self, scope, profile_name, device_key):
        self.calls.append(("disassociate", profile_name))
        if profile_name in self.profiles:
            self.profiles.remove(profile_name)

    def get_default_color_profile(self, scope, device_key):
        if self.default_error:
            raise OSError("HDR enabled")
        return self.profiles[-1] if self.profiles else None

    def get_device_color_profile_list(self, scope, device_key):
        return list(self.profiles)

    def add_display_color_profile_association(
        self,
        scope,
        profile_name,
        adapter_id_low,
        adapter_id_high,
        source_id,
        set_as_default=True,
        associate_as_advanced_color=False,
    ):
        self.calls.append(
            (
                "add_display",
                scope,
                profile_name,
                adapter_id_low,
                adapter_id_high,
                source_id,
                set_as_default,
                associate_as_advanced_color,
            )
        )
        if self.ac_noop or not associate_as_advanced_color:
            return
        if profile_name not in self.ac_profiles:
            self.ac_profiles.append(profile_name)
        elif set_as_default:
            self.ac_profiles.remove(profile_name)
            self.ac_profiles.append(profile_name)

    def remove_display_color_profile_association(
        self,
        scope,
        profile_name,
        adapter_id_low,
        adapter_id_high,
        source_id,
        dissociate_advanced_color=False,
    ):
        self.calls.append(
            (
                "remove_display",
                scope,
                profile_name,
                adapter_id_low,
                adapter_id_high,
                source_id,
                dissociate_advanced_color,
            )
        )
        if not self.ac_noop and dissociate_advanced_color:
            if profile_name in self.ac_profiles:
                self.ac_profiles.remove(profile_name)

    def set_display_default_color_profile_association(
        self,
        scope,
        profile_name,
        adapter_id_low,
        adapter_id_high,
        source_id,
        c_prof_type=COLORPROFILETYPE.CPT_ICC,
        c_prof_subtype=COLORPROFILESUBTYPE.CPST_STANDARD_DISPLAY_COLOR_MODE,
    ):
        self.calls.append(
            (
                "set_display_default",
                scope,
                profile_name,
                adapter_id_low,
                adapter_id_high,
                source_id,
                c_prof_type,
                c_prof_subtype,
            )
        )
        if (
            not self.ac_noop
            and c_prof_subtype == COLORPROFILESUBTYPE.CPST_EXTENDED_DISPLAY_COLOR_MODE
            and profile_name in self.ac_profiles
        ):
            self.ac_profiles.remove(profile_name)
            self.ac_profiles.append(profile_name)

    def registry_by_slot(self, monkey, current_user=False):
        """Stand-in for ``_winreg_get_display_profiles_by_slot``."""
        return {
            "ICMProfile": list(self.profiles),
            "ICMProfileAC": list(self.ac_profiles),
        }


@pytest.fixture()
def fake_wcs(monkeypatch):
    """Return a function installing a FakeWCS as the module ``mscms`` proxy.

    The registry association lists are read from the FakeWCS too, and the
    Advanced Color read-back doesn't wait between attempts.
    """
    monkeypatch.setattr(_icc, "_ADVANCED_COLOR_VERIFY_DELAY", 0)
    with mock.patch.object(_icc, "mscms", None, create=True):

        def install(*args, **kwargs):
            _icc.mscms = FakeWCS(*args, **kwargs)
            monkeypatch.setattr(
                _icc,
                "_winreg_get_display_profiles_by_slot",
                _icc.mscms.registry_by_slot,
            )
            return _icc.mscms

        yield install


def _ac_util_win(monkeypatch, source=(1234, 0, 1)):
    """Install a mock ``util_win`` for the Advanced Color path."""
    util_win = mock.Mock()
    util_win.per_user_profiles_isenabled.return_value = True
    util_win.get_display_config_source.return_value = source
    util_win.get_gdi_device_name_for_devicekey.return_value = r"\\.\DISPLAY1"
    monkeypatch.setattr(_icc, "util_win", util_win, raising=False)
    return util_win


def test_set_already_associated_profile_becomes_default_on_25h2(fake_wcs):
    """An already associated profile is re-associated so it becomes default."""
    wcs = fake_wcs(["sRGB Color Space Profile.icm", "display.icc"])
    assert _icc._wcs_set_display_profile(
        DEVICEKEY, "sRGB Color Space Profile.icm", SCOPE
    )
    assert wcs.profiles == ["display.icc", "sRGB Color Space Profile.icm"]
    assert wcs.calls == [
        ("associate", "sRGB Color Space Profile.icm"),
        ("disassociate", "sRGB Color Space Profile.icm"),
        ("associate", "sRGB Color Space Profile.icm"),
    ]


def test_set_already_associated_profile_old_windows_no_reassociate(fake_wcs):
    """Where Windows still reorders, no disassociate round trip is done."""
    wcs = fake_wcs(["a.icc", "b.icc"], reorder_on_reassociate=True)
    assert _icc._wcs_set_display_profile(DEVICEKEY, "a.icc", SCOPE)
    assert wcs.profiles == ["b.icc", "a.icc"]
    assert ("disassociate", "a.icc") not in wcs.calls


def test_set_default_profile_again_is_left_alone(fake_wcs):
    """Setting the current default again doesn't disassociate it."""
    wcs = fake_wcs(["a.icc", "b.icc"])
    assert _icc._wcs_set_display_profile(DEVICEKEY, "b.icc", SCOPE)
    assert wcs.profiles == ["a.icc", "b.icc"]
    assert wcs.calls == [("associate", "b.icc")]


def test_set_new_profile_is_appended_as_default(fake_wcs):
    """A not yet associated profile is just associated once."""
    wcs = fake_wcs(["a.icc"])
    assert _icc._wcs_set_display_profile(DEVICEKEY, "new.icc", SCOPE)
    assert wcs.profiles == ["a.icc", "new.icc"]
    assert wcs.calls == [("associate", "new.icc")]


def test_set_profile_default_unknown_keeps_old_behaviour(fake_wcs):
    """If the default can't be queried (e.g. HDR), nothing is disassociated."""
    wcs = fake_wcs(["a.icc", "b.icc"], default_error=True)
    assert _icc._wcs_set_display_profile(DEVICEKEY, "a.icc", SCOPE)
    assert wcs.profiles == ["a.icc", "b.icc"]
    assert wcs.calls == [("associate", "a.icc")]


def test_is_default_display_profile_ignores_case_and_directory(fake_wcs):
    """The default comparison ignores case and any directory part."""
    fake_wcs(["a.icc", "Display.ICC"])
    assert _icc._wcs_is_default_display_profile(
        DEVICEKEY, "C:\\Windows\\System32\\spool\\drivers\\color\\display.icc", SCOPE
    )
    assert not _icc._wcs_is_default_display_profile(DEVICEKEY, "a.icc", SCOPE)


def test_set_display_profile_uses_per_user_scope(fake_wcs, monkeypatch):
    """set_display_profile() fixes the default in the per-user scope too."""
    wcs = fake_wcs(["a.icc", "b.icc"])
    util_win = mock.Mock()
    util_win.per_user_profiles_isenabled.return_value = True
    monkeypatch.setattr(_icc, "util_win", util_win, raising=False)
    assert _icc.set_display_profile("a.icc", devicekey=DEVICEKEY)
    assert wcs.profiles == ["b.icc", "a.icc"]


def test_set_advanced_color_display_profile_uses_display_color_api(
    fake_wcs, monkeypatch
):
    """Advanced Color set uses ColorProfileAdd/SetDisplayDefaultAssociation (#1119)."""
    wcs = fake_wcs(["sdr.icc"], ac_profiles=["other.icc"])
    _ac_util_win(monkeypatch)

    assert _icc.set_display_profile(
        "hdr.icc",
        devicekey=DEVICEKEY,
        advanced_color=True,
        gdi_device_name=r"\\.\DISPLAY1",
    )
    # Only SetDisplayDefault makes it the default, Add just associates it.
    assert wcs.calls == [
        ("add_display", SCOPE, "hdr.icc", 1234, 0, 1, False, True),
        (
            "set_display_default",
            SCOPE,
            "hdr.icc",
            1234,
            0,
            1,
            COLORPROFILETYPE.CPT_ICC,
            COLORPROFILESUBTYPE.CPST_EXTENDED_DISPLAY_COLOR_MODE,
        ),
    ]
    assert wcs.ac_profiles == ["other.icc", "hdr.icc"]
    assert wcs.profiles == ["sdr.icc"]


def test_set_advanced_color_already_associated_profile_becomes_default(
    fake_wcs, monkeypatch
):
    """Set as default on an associated AC profile moves it to the end (#1119)."""
    wcs = fake_wcs([], ac_profiles=["hdr.icc", "other.icc"])
    _ac_util_win(monkeypatch)

    assert _icc.set_display_profile("hdr.icc", devicekey=DEVICEKEY, advanced_color=True)
    assert wcs.ac_profiles == ["other.icc", "hdr.icc"]


def test_set_advanced_color_raises_when_windows_stores_nothing(fake_wcs, monkeypatch):
    """S_OK without an association must fail loudly, not silently (#1119 review)."""
    wcs = fake_wcs([], ac_noop=True)
    _ac_util_win(monkeypatch)

    with pytest.raises(_icc.AdvancedColorAssociationError, match="hdr.icc"):
        _icc.set_display_profile("hdr.icc", devicekey=DEVICEKEY, advanced_color=True)
    assert wcs.ac_profiles == []


def test_set_advanced_color_raises_when_profile_is_not_the_default(
    fake_wcs, monkeypatch
):
    """An association that didn't become the default also fails (#1119 review)."""
    wcs = fake_wcs([], ac_profiles=["hdr.icc", "other.icc"], ac_noop=True)
    _ac_util_win(monkeypatch)

    with pytest.raises(_icc.AdvancedColorAssociationError, match="not the default"):
        _icc.set_display_profile("hdr.icc", devicekey=DEVICEKEY, advanced_color=True)
    assert wcs.ac_profiles == ["hdr.icc", "other.icc"]


def test_unset_advanced_color_display_profile_uses_display_color_api(
    fake_wcs, monkeypatch
):
    """Advanced Color unset uses ColorProfileRemoveDisplayAssociation (#1119)."""
    wcs = fake_wcs(["hdr.icc"], ac_profiles=["hdr.icc"])
    _ac_util_win(monkeypatch)

    assert _icc.unset_display_profile(
        "hdr.icc",
        devicekey=DEVICEKEY,
        advanced_color=True,
        gdi_device_name=r"\\.\DISPLAY1",
    )
    assert wcs.calls == [
        ("remove_display", SCOPE, "hdr.icc", 1234, 0, 1, True),
    ]
    assert wcs.ac_profiles == []
    # The SDR association of the same file is left alone.
    assert wcs.profiles == ["hdr.icc"]


def test_unset_advanced_color_raises_when_still_associated(fake_wcs, monkeypatch):
    """A remove that changes nothing fails loudly (#1119 review)."""
    fake_wcs([], ac_profiles=["hdr.icc"], ac_noop=True)
    _ac_util_win(monkeypatch)

    with pytest.raises(_icc.AdvancedColorAssociationError, match="still"):
        _icc.unset_display_profile("hdr.icc", devicekey=DEVICEKEY, advanced_color=True)


@pytest.mark.parametrize("unset", [False, True])
def test_advanced_color_raises_when_display_config_missing(
    fake_wcs, monkeypatch, unset
):
    """A missing DisplayConfig source raises instead of returning False (#1119)."""
    wcs = fake_wcs([])
    _ac_util_win(monkeypatch, source=None)
    fn = _icc.unset_display_profile if unset else _icc.set_display_profile

    with pytest.raises(_icc.AdvancedColorAssociationError):
        fn("hdr.icc", devicekey=DEVICEKEY, advanced_color=True)
    assert wcs.calls == []


@pytest.mark.parametrize("unset", [False, True])
def test_advanced_color_raises_when_gdi_device_name_missing(
    fake_wcs, monkeypatch, unset
):
    """An unknown GDI device name raises instead of returning False (#1119)."""
    wcs = fake_wcs([])
    util_win = _ac_util_win(monkeypatch)
    util_win.get_gdi_device_name_for_devicekey.return_value = None
    fn = _icc.unset_display_profile if unset else _icc.set_display_profile

    with pytest.raises(_icc.AdvancedColorAssociationError):
        fn("hdr.icc", devicekey=DEVICEKEY, advanced_color=True)
    assert wcs.calls == []


@pytest.mark.parametrize(
    ("apis_available", "advanced_color_enabled", "expected"),
    [
        (True, True, True),
        # Windows 10 with HDR on: Advanced Color, but no ICMProfileAC APIs.
        (False, True, False),
        (True, False, False),
        (True, None, False),
    ],
)
def test_uses_advanced_color_associations(
    monkeypatch, apis_available, advanced_color_enabled, expected
):
    """ICMProfileAC is only managed if the display color APIs exist (#1119 review)."""
    util_win = mock.Mock()
    util_win.is_advanced_color_enabled.return_value = advanced_color_enabled
    monkeypatch.setattr(_icc, "util_win", util_win, raising=False)
    monkeypatch.setattr(
        _icc,
        "display_color_profile_apis_available",
        lambda: apis_available,
        raising=False,
    )

    assert _icc.uses_advanced_color_associations(r"\\.\DISPLAY1") is expected
    assert _icc.uses_advanced_color_associations(None) is False


@pytest.mark.parametrize(
    ("sdr", "ac", "advanced_color", "expected"),
    [
        (["s1.icc", "s2.icc"], ["a1.icc"], False, ("ICMProfile", ["s2.icc", "s1.icc"])),
        (
            ["s1.icc"],
            ["a1.icc", "a2.icc"],
            True,
            ("ICMProfileAC", ["a2.icc", "a1.icc"]),
        ),
        # Same fallback as the Profile Loader: an empty ICMProfileAC uses SDR.
        (["s1.icc", "s2.icc"], [], True, ("ICMProfile", ["s2.icc", "s1.icc"])),
        ([], [], True, ("ICMProfileAC", [])),
        ([], ["a1.icc"], False, ("ICMProfile", [])),
    ],
)
def test_get_display_profile_associations(
    monkeypatch, sdr, ac, advanced_color, expected
):
    """The dialogs list the association list that is in effect (#1119 review)."""
    monkeypatch.setattr(
        _icc,
        "_winreg_get_display_profiles_by_slot",
        lambda monkey, current_user=False: {"ICMProfile": sdr, "ICMProfileAC": ac},
    )

    assert (
        _icc.get_display_profile_associations(["{guid}", "0001"], True, advanced_color)
        == expected
    )
