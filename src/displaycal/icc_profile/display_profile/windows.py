"""Windows-specific display ICC profile get/set functions."""

from __future__ import annotations

import ctypes
import ntpath
import os
import sys
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from displaycal.defaultpaths import ICCPROFILES
from displaycal.icc_profile.constants import (
    COLOR_PROFILE_SUBTYPE,
    COLOR_PROFILE_TYPE,
    WCS_PROFILE_MANAGEMENT_SCOPE,
)
from displaycal.system.windows.mscms_types import COLORPROFILESUBTYPE, COLORPROFILETYPE

if sys.platform == "win32":
    import winreg

    try:
        import win32api  # noqa: F401  # availability checked via sys.modules below
        import win32gui
    except ImportError:
        pass

    from displaycal.system.windows import util as util_win
    from displaycal.system.windows.mscms import WCSManagerProxy
    from displaycal.system.windows.mscms_wrapper import (
        display_color_profile_apis_available,
    )

    # WCS only available under Vista and later
    mscms = None if sys.getwindowsversion() < (6,) else WCSManagerProxy()

if TYPE_CHECKING:
    from collections.abc import Callable

    from displaycal.icc_profile import ICCProfile


SRGB_PROFILE_NAME = "sRGB Color Space Profile.icm"


@dataclass(frozen=True)
class DisplayProfileSelection:
    """How the display profile was picked from the registry associations.

    Attributes:
        advanced_color_active (bool | None): Whether the display is in an
            Advanced Color mode (HDR or Auto Color Management), None if
            unknown.
        color_mode (str | None): The active color mode ("SDR", "WCG" or
            "HDR"), None if Windows doesn't report it.
        current_user (bool): Whether the per-user associations were used,
            otherwise the system-wide ones.
        slot (str | None): The association list the profile was taken from,
            "ICMProfile" or "ICMProfileAC", None if neither had an entry.
        filename (str | None): The selected profile file name, which is the
            sRGB default if neither list had an entry in system scope.
        sdr_filenames (tuple[str, ...]): The ICMProfile associations.
        ac_filenames (tuple[str, ...]): The ICMProfileAC associations.
    """

    advanced_color_active: bool | None
    color_mode: str | None
    current_user: bool
    slot: str | None
    filename: str | None
    sdr_filenames: tuple[str, ...] = ()
    ac_filenames: tuple[str, ...] = ()

    @property
    def preferred_slot(self) -> str:
        """Return the association list the current color mode asks for."""
        return "ICMProfileAC" if self.advanced_color_active else "ICMProfile"

    @property
    def fallback(self) -> str | None:
        """Return the fallback that was used, if any.

        One of "AC to SDR" (Advanced Color mode, ICMProfileAC is empty),
        "SDR to AC" (unknown mode, ICMProfile is empty) or "sRGB" (no
        association at all), None if the preferred list was used.
        """
        if self.slot is None:
            return "sRGB" if self.filename else None
        if self.slot == self.preferred_slot:
            return None
        return "AC to SDR" if self.slot == "ICMProfile" else "SDR to AC"

    def describe(self) -> list[str]:
        """Return a human readable description for the log.

        Returns:
            list[str]: The Advanced Color state and selected association on
                the first line, the contents of both association lists on the
                second line.
        """
        state = {True: "on", False: "off", None: "unknown"}[self.advanced_color_active]
        if self.color_mode:
            state = f"{state} ({self.color_mode})"
        scope = "user" if self.current_user else "system"
        if self.slot:
            source = f"{self.slot} ({scope} scope)"
            fallback = self.fallback
            if fallback:
                source += f", fallback {fallback}, {self.preferred_slot} is empty"
            selected = f"profile from {source}: {self.filename}"
        elif self.filename:
            selected = f"no {scope} scope association, using default {self.filename}"
        else:
            selected = f"no {scope} scope association"

        def _list(filenames: tuple[str, ...]) -> str:
            return "[{}]".format(", ".join(filenames))

        return [
            f"Advanced Color {state}, {selected}",
            f"Associations ({scope} scope): "
            f"ICMProfile={_list(self.sdr_filenames)}, "
            f"ICMProfileAC={_list(self.ac_filenames)}",
        ]


# The last DisplayProfileSelection made by get_display_profile_windows() for
# each device key, so the Profile Loader can log it without querying again.
_last_selections: dict[str, DisplayProfileSelection] = {}


def get_last_display_profile_selection(
    devicekey: str,
) -> DisplayProfileSelection | None:
    """Return how the profile of a display was picked the last time it was read.

    Args:
        devicekey (str): The device key of the display.

    Returns:
        DisplayProfileSelection | None: The selection made by the last
            get_display_profile_windows() call for this device key that went
            through the registry, None if there was none.
    """
    return _last_selections.get(str(devicekey))


def _wcs_get_display_profile(
    devicekey: str,
    scope: int = WCS_PROFILE_MANAGEMENT_SCOPE["CURRENT_USER"],
    profile_type: int = COLOR_PROFILE_TYPE["ICC"],
    profile_subtype: int = COLOR_PROFILE_SUBTYPE["NONE"],
    profile_id: int = 0,
    path_only: bool = False,
    use_cache: bool = True,
) -> None | str | ICCProfile:
    """Get display profile using WCS API.

    Args:
        devicekey (str): The device key to query.
        scope (int, optional): The scope of the profile management.
        profile_type (int, optional): The type of the color profile.
        profile_subtype (int, optional): The subtype of the color profile.
        profile_id (int, optional): The ID of the color profile.
        path_only (bool, optional): If True, return the profile path as a
            string, otherwise return an ICCProfile object.
        use_cache (bool, optional): If True, use cached profile if available.

    Returns:
        None | str | ICCProfile: The display profile path as a string or
            an ICCProfile object, or None if no profile is found.
    """
    from displaycal.icc_profile import ICCProfile

    prof = mscms.get_default_color_profile(
        scope, devicekey, profile_type, profile_subtype, profile_id
    )
    if prof:
        if path_only:
            return os.path.join(ICCPROFILES[0], prof)
        return ICCProfile(prof, use_cache=use_cache)
    return None


def _winreg_get_display_profile(
    monkey: list,
    current_user: bool = False,
    path_only: bool = False,
    use_cache: bool = True,
    advanced_color_active: bool | None = None,
) -> None | str | ICCProfile:
    """Get display profile from Windows registry.

    Windows keeps two separate association lists per display, ICMProfile for
    SDR and ICMProfileAC for Advanced Color (HDR or Auto Color Management),
    and the last entry of each list is that mode's default profile. Only the
    list matching the display's current mode is used, so the result doesn't
    depend on which registry value happened to be created first (issue #989).

    Args:
        monkey (list): Registry key path components for the display.
        current_user (bool): If True, use HKEY_CURRENT_USER, otherwise
            HKEY_LOCAL_MACHINE.
        path_only (bool): If True, return the profile path as a string,
            otherwise return an ICCProfile object.
        use_cache (bool): If True, use cached profile if available.
        advanced_color_active (bool | None): Whether the display is currently
            in Advanced Color (HDR) mode. If True, the ICMProfileAC default is
            used, falling back to ICMProfile if there is none. If False, only
            ICMProfile is used. None means unknown, in which case ICMProfile
            is preferred and ICMProfileAC is only used if there is no
            ICMProfile association.

    Returns:
        None | str | ICCProfile: The display profile path as a string or
            an ICCProfile object, or None if no profile is found.
    """
    selection = _winreg_get_display_profile_selection(
        monkey, current_user, advanced_color_active
    )
    return _profile_from_filename(selection.filename, path_only, use_cache)


def _winreg_get_display_profile_selection(
    monkey: list,
    current_user: bool = False,
    advanced_color_active: bool | None = None,
    color_mode: str | None = None,
) -> DisplayProfileSelection:
    """Pick the display profile from the registry associations.

    See _winreg_get_display_profile() for the rules.

    Args:
        monkey (list): Registry key path components for the display.
        current_user (bool): If True, use HKEY_CURRENT_USER, otherwise
            HKEY_LOCAL_MACHINE.
        advanced_color_active (bool | None): Whether the display is currently
            in Advanced Color mode, None if unknown.
        color_mode (str | None): The active color mode, only recorded in the
            result.

    Returns:
        DisplayProfileSelection: The selected profile and where it came from.
    """
    filenames_by_slot = _winreg_get_display_profiles_by_slot(monkey, current_user)
    sdr_filenames = filenames_by_slot["ICMProfile"]
    ac_filenames = filenames_by_slot["ICMProfileAC"]
    if advanced_color_active:
        slots = ("ICMProfileAC", "ICMProfile")
    elif advanced_color_active is False:
        slots = ("ICMProfile",)
    else:
        slots = ("ICMProfile", "ICMProfileAC")
    slot = next((name for name in slots if filenames_by_slot[name]), None)
    # last existing file in the list is active
    filename = filenames_by_slot[slot][-1] if slot else None
    if not filename and not current_user:
        # fall back to sRGB
        filename = SRGB_PROFILE_NAME
    return DisplayProfileSelection(
        advanced_color_active=advanced_color_active,
        color_mode=color_mode,
        current_user=current_user,
        slot=slot,
        filename=filename,
        sdr_filenames=tuple(sdr_filenames),
        ac_filenames=tuple(ac_filenames),
    )


def _profile_from_filename(
    filename: str | None, path_only: bool, use_cache: bool = True
) -> None | str | ICCProfile:
    """Return the profile path or ICCProfile for an associated file name.

    Args:
        filename (str | None): The profile file name.
        path_only (bool): If True, return the profile path as a string,
            otherwise return an ICCProfile object.
        use_cache (bool): If True, use cached profile if available.

    Returns:
        None | str | ICCProfile: The profile path or ICCProfile, None if
            filename is None.
    """
    from displaycal.icc_profile import ICCProfile

    if not filename:
        return None
    if path_only:
        return os.path.join(ICCPROFILES[0], filename)
    return ICCProfile(filename, use_cache=use_cache)


def _winreg_get_display_profiles(
    monkey: list,
    current_user: bool = False,
    exclude_advanced_color: bool = False,
) -> list:
    """Get display profile filenames from Windows registry.

    Args:
        monkey (list): Registry key path components for the display.
        current_user (bool): If True, use HKEY_CURRENT_USER, otherwise
            HKEY_LOCAL_MACHINE.
        exclude_advanced_color (bool): If True, skip profiles stored under
            ICMProfileAC (the Windows HDR Calibration / Advanced Color profile
            slot).  Pass True when the display is not currently in HDR mode so
            the SDR profile is used instead.

    Returns:
        list: List of profile filenames.
    """
    filenames = []
    for name, slot_filenames in _winreg_get_display_profiles_by_slot(
        monkey, current_user
    ).items():
        if name == "ICMProfileAC" and exclude_advanced_color:
            continue
        filenames.extend(slot_filenames)
    return filenames


def _winreg_get_display_profiles_by_slot(
    monkey: list,
    current_user: bool = False,
) -> dict[str, list]:
    """Get display profile filenames from Windows registry, per slot.

    Args:
        monkey (list): Registry key path components for the display.
        current_user (bool): If True, use HKEY_CURRENT_USER, otherwise
            HKEY_LOCAL_MACHINE.

    Returns:
        dict[str, list]: The existing profile filenames associated in the
            "ICMProfile" (SDR) and "ICMProfileAC" (Advanced Color) slots, in
            registry enumeration order (the last entry of each slot is that
            slot's default profile). Keys are always present.
    """
    filenames_by_slot = {"ICMProfile": [], "ICMProfileAC": []}
    try:
        if current_user and sys.getwindowsversion() >= (6,):
            # Vista / Windows 7 ONLY
            # User has to place a check in 'use my settings for this device'
            # in the color management control panel at least once to cause
            # this key to be created, otherwise it won't exist
            subkey = "\\".join(
                [
                    "Software",
                    "Microsoft",
                    "Windows NT",
                    "CurrentVersion",
                    "ICM",
                    "ProfileAssociations",
                    "Display",
                    *monkey,
                ]
            )
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey)
        else:
            subkey = "\\".join(
                ["SYSTEM", "CurrentControlSet", "Control", "Class", *monkey]
            )
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey)
        numsubkeys, numvalues, mtime = winreg.QueryInfoKey(key)
        for i in range(numvalues):
            name, value, type_ = winreg.EnumValue(key, i)
            if name not in filenames_by_slot or not value:
                continue

            if type_ == winreg.REG_BINARY:
                # Win2k/XP
                # convert to list of strings
                value = value.decode("utf-16").split("\0")
            elif type_ == winreg.REG_MULTI_SZ:
                # Vista / Windows 7
                # nothing to be done, _winreg returns a list of strings
                pass
            if not isinstance(value, list):
                value = [value]
            while "" in value:
                value.remove("")
            filenames_by_slot[name].extend(value)
        winreg.CloseKey(key)
    except OSError as exception:
        if exception.args[0] == 2:
            # Key does not exist
            pass
        else:
            raise
    return {
        name: [
            filename
            for filename in filenames
            if os.path.isfile(os.path.join(ICCPROFILES[0], filename))
        ]
        for name, filenames in filenames_by_slot.items()
    }


def get_display_profile_windows(
    display_no: int = 0,
    path_only: bool = False,
    devicekey: None | str = None,
    use_active_display_device: bool = True,
    use_registry: bool = True,
) -> None | str | ICCProfile:
    """Return ICC Profile for the given display under Windows.

    Args:
        display_no (int): The display number to query.
        path_only (bool, optional): If True, return the profile path as a
            string, otherwise return an ICCProfile object.
        devicekey (None | str, optional): The device key to query. If None, the
            active display device will be used.
        use_active_display_device (bool, optional): If True, use the active
            display device, otherwise use the first display device.
        use_registry (bool, optional): If True, use the Windows registry to
            get the display profile.

    Raises:
        ImportError: If pywin32 is not available.

    Returns:
        None | str | ICCProfile: The display profile path as a string or
            an ICCProfile object, or None if no profile is found.
    """
    from displaycal.icc_profile import ICCProfile

    profile = None
    if "win32api" not in sys.modules:
        raise ImportError("pywin32 not available")
    gdi_device_name = None
    if not devicekey:
        # The ordering will work as long as Argyll continues using
        # EnumDisplayMonitors
        monitors = util_win.get_real_display_devices_info()
        moninfo = monitors[display_no]
        gdi_device_name = moninfo["Device"]
    if not mscms and not devicekey:
        # Via GetICMProfile. Sucks royally in a multi-monitor setup
        # where one monitor is disabled, because it'll always get
        # the profile of the first monitor regardless if that is the active
        # one or not. Yuck. Also, in this case it does not reflect runtime
        # changes to profile assignments. Double yuck.
        buflen = ctypes.c_ulong(260)
        dc = win32gui.CreateDC(moninfo["Device"], None, None)
        try:
            buf = ctypes.create_unicode_buffer(buflen.value)
            if ctypes.windll.gdi32.GetICMProfileW(
                dc,
                ctypes.byref(buflen),
                ctypes.byref(buf),  # WCHARs
            ):
                if path_only:
                    profile = buf.value
                else:
                    profile = ICCProfile(buf.value, use_cache=True)
        finally:
            win32gui.DeleteDC(dc)
    else:
        if devicekey:
            device = None
        elif use_active_display_device:
            # This would be the correct way. Unfortunately that is not
            # what other apps (or Windows itself) do.
            device = util_win.get_active_display_device(moninfo["Device"])
        else:
            # This is wrong, but it's what other apps use. Matches
            # GetICMProfile sucky behavior i.e. should return the same
            # profile, but atleast reflects runtime changes to profile
            # assignments.
            device = util_win.get_first_display_device(moninfo["Device"])
        if device:
            devicekey = device.DeviceKey
    if devicekey:
        if mscms:
            # Via WCS
            if util_win.per_user_profiles_isenabled(devicekey=devicekey):
                scope = WCS_PROFILE_MANAGEMENT_SCOPE["CURRENT_USER"]
            else:
                scope = WCS_PROFILE_MANAGEMENT_SCOPE["SYSTEM_WIDE"]
            if not use_registry:
                # NOTE: WcsGetDefaultColorProfile causes the whole system
                # to hitch if the profile of the active display device is
                # queried. Windows bug?
                return _wcs_get_display_profile(
                    str(devicekey), scope, path_only=path_only
                )
        else:
            scope = None
            # Via registry
        monkey = devicekey.split("\\")[-2:]  # pun totally intended
        # Current user scope
        current_user = scope == WCS_PROFILE_MANAGEMENT_SCOPE["CURRENT_USER"]
        # Detect Advanced Color (HDR) state so we can skip the ICMProfileAC
        # entry when the display is in SDR mode (issue #627).
        if gdi_device_name is None:
            gdi_device_name = util_win.get_gdi_device_name_for_devicekey(devicekey)
        advanced_color_active, color_mode = (
            util_win.get_advanced_color_state(gdi_device_name)
            if gdi_device_name
            else (None, None)
        )
        selection = _winreg_get_display_profile_selection(
            monkey,
            current_user,
            advanced_color_active=advanced_color_active,
            color_mode=color_mode,
        )
        _last_selections[str(devicekey)] = selection
        profile = _profile_from_filename(selection.filename, path_only)

    return profile


def _wcs_set_display_profile(
    devicekey: str,
    profile_name: str,
    scope: int = WCS_PROFILE_MANAGEMENT_SCOPE["CURRENT_USER"],
) -> bool:
    """Set the current default WCS color profile for the given device.

    If the device is a display, this will also set its video card gamma ramps
    to linear* if the given profile is the display's current default profile
    and Windows calibration management isn't enabled.

    Note that the profile needs to have been already installed.

    * 0..65535 will get mapped to 0..65280, which is a Windows bug.

    Args:
        devicekey (str): The device key of the display.
        profile_name (str): The name of the profile to be set.
        scope (int): The scope of the profile management, either
            WCS_PROFILE_MANAGEMENT_SCOPE["CURRENT_USER"] or
            WCS_PROFILE_MANAGEMENT_SCOPE["SYSTEM_WIDE"].

    Returns:
        bool: True if the profile was set successfully, False otherwise.
    """
    mscms.associate_color_profile_with_device(scope, profile_name, str(devicekey))
    if not _wcs_is_default_display_profile(str(devicekey), profile_name, scope):
        # Associating an already associated profile used to move it to the end
        # of the association list, which made it the default. Windows 11 25H2
        # still reports success but leaves the list untouched, so re-associate
        # it from scratch, which does append it as the new default (#1077).
        mscms.disassociate_color_profile_from_device(
            scope, profile_name, str(devicekey)
        )
        mscms.associate_color_profile_with_device(scope, profile_name, str(devicekey))
    profiles = mscms.get_device_color_profile_list(scope, str(devicekey))
    return profile_name in profiles


def _wcs_is_default_display_profile(
    devicekey: str,
    profile_name: str,
    scope: int,
) -> bool:
    """Return whether the given profile is the default WCS profile of a device.

    Args:
        devicekey (str): The device key of the display.
        profile_name (str): The file name of the profile.
        scope (int): The scope of the profile management, either
            WCS_PROFILE_MANAGEMENT_SCOPE["CURRENT_USER"] or
            WCS_PROFILE_MANAGEMENT_SCOPE["SYSTEM_WIDE"].

    Returns:
        bool: True if the profile is the default, or if the default can't be
            determined (e.g. the display is in HDR mode), False otherwise.
    """
    try:
        default = mscms.get_default_color_profile(scope, devicekey)
    except OSError:
        return True
    if not default:
        return True
    return ntpath.basename(default).lower() == ntpath.basename(profile_name).lower()


def _wcs_unset_display_profile(
    devicekey: str,
    profile_name: str,
    scope: int = WCS_PROFILE_MANAGEMENT_SCOPE["CURRENT_USER"],
) -> bool:
    """Unset the current default WCS color profile for the given device.

    If the device is a display, this will also set its video card gamma ramps
    to linear* if the given profile is the display's current default profile
    and Windows calibration management isn't enabled.

    Note that the profile needs to have been already installed.

    * 0..65535 will get mapped to 0..65280, which is a Windows bug.

    Args:
        devicekey (str): The device key of the display.
        profile_name (str): The name of the profile to be unset.
        scope (int): The scope of the profile management, either
            WCS_PROFILE_MANAGEMENT_SCOPE["CURRENT_USER"] or
            WCS_PROFILE_MANAGEMENT_SCOPE["SYSTEM_WIDE"].

    Returns:
        bool: True if the profile was unset successfully, False otherwise.
    """
    mscms.disassociate_color_profile_from_device(scope, profile_name, str(devicekey))
    profiles = mscms.get_device_color_profile_list(scope, str(devicekey))
    return profile_name not in profiles


class AdvancedColorAssociationError(OSError):
    """An Advanced Color (ICMProfileAC) association could not be changed."""


# How often and how long to wait for an Advanced Color association change to
# show up in the registry before reporting that it didn't happen.
_ADVANCED_COLOR_VERIFY_ATTEMPTS = 5
_ADVANCED_COLOR_VERIFY_DELAY = 0.2


def uses_advanced_color_associations(gdi_device_name: None | str) -> bool:
    r"""Return whether a display's associations are managed in ICMProfileAC.

    That is the case if the display is in an Advanced Color mode (HDR or Auto
    Color Management) and Windows has the display color profile APIs needed to
    manage the ``ICMProfileAC`` list. Windows 10 reports HDR as Advanced Color
    too, but doesn't use ``ICMProfileAC`` or export those APIs, so its
    associations stay in the SDR ``ICMProfile`` list (#1119).

    Args:
        gdi_device_name (None | str): The GDI device name of the display, e.g.
            ``'\\.\DISPLAY1'``.

    Returns:
        bool: True if ``ICMProfileAC`` should be listed and changed, False if
            ``ICMProfile`` should.
    """
    return bool(
        gdi_device_name
        and display_color_profile_apis_available()
        and util_win.is_advanced_color_enabled(gdi_device_name)
    )


def get_display_profile_associations(
    monkey: list,
    current_user: bool = False,
    advanced_color: bool = False,
) -> tuple[str, list[str]]:
    """Return the association list that is in effect for a display.

    This follows the same rules as get_display_profile_windows() for the
    association list the dialog manages (see
    uses_advanced_color_associations()), so a profile associations dialog
    shows what the Profile Loader applies: in Advanced Color mode the
    ``ICMProfileAC`` list, or the ``ICMProfile`` list if ``ICMProfileAC`` is
    empty (#1119), otherwise the ``ICMProfile`` list.

    Args:
        monkey (list): Registry key path components for the display.
        current_user (bool): If True, use the per-user associations, otherwise
            the system-wide ones.
        advanced_color (bool): Whether the display's associations are managed
            in ``ICMProfileAC``, see uses_advanced_color_associations().

    Returns:
        tuple[str, list[str]]: The slot in effect, "ICMProfile" or
            "ICMProfileAC", and its profile file names, default first.
    """
    selection = _winreg_get_display_profile_selection(
        monkey, current_user, advanced_color_active=advanced_color
    )
    slot = selection.slot or selection.preferred_slot
    if slot == "ICMProfileAC":
        filenames = list(selection.ac_filenames)
    else:
        filenames = list(selection.sdr_filenames)
    filenames.reverse()
    return slot, filenames


def _advanced_color_target(
    devicekey: str, gdi_device_name: None | str
) -> tuple[str, int, int, int]:
    """Resolve the GDI name and DisplayConfig target for an AC association.

    Raises:
        AdvancedColorAssociationError: If the display or its active
            DisplayConfig path can't be found.
    """
    gdi_name = gdi_device_name or util_win.get_gdi_device_name_for_devicekey(
        str(devicekey)
    )
    if not gdi_name:
        raise AdvancedColorAssociationError(
            f"Could not find the display of device {devicekey}"
        )
    source = util_win.get_display_config_source(gdi_name)
    if not source:
        raise AdvancedColorAssociationError(
            f"Could not find the active display configuration of {gdi_name}"
        )
    return gdi_name, *source


def _wait_for_advanced_color_profiles(
    devicekey: str,
    scope: int,
    done: Callable[[list[str]], bool],
) -> bool:
    """Wait until the ICMProfileAC list of a display satisfies ``done``.

    Args:
        devicekey (str): The device key of the display.
        scope (int): The WCS profile management scope that was changed.
        done (Callable[[list[str]], bool]): Called with the lower cased
            ``ICMProfileAC`` file names, default last.

    Returns:
        bool: Whether ``done`` returned True before the attempts ran out.
    """
    monkey = str(devicekey).split("\\")[-2:]
    current_user = scope == WCS_PROFILE_MANAGEMENT_SCOPE["CURRENT_USER"]
    for attempt in range(_ADVANCED_COLOR_VERIFY_ATTEMPTS):
        if attempt:
            time.sleep(_ADVANCED_COLOR_VERIFY_DELAY)
        filenames = _winreg_get_display_profiles_by_slot(monkey, current_user)[
            "ICMProfileAC"
        ]
        if done([ntpath.basename(filename).lower() for filename in filenames]):
            return True
    return False


def _wcs_set_advanced_color_display_profile(
    devicekey: str,
    gdi_device_name: None | str,
    profile_name: str,
    scope: int = WCS_PROFILE_MANAGEMENT_SCOPE["CURRENT_USER"],
) -> bool:
    """Associate and set an Advanced Color (ICMProfileAC) display profile.

    Uses the Windows 11 display color profile APIs
    (``ColorProfileAddDisplayAssociation`` and
    ``ColorProfileSetDisplayDefaultAssociation`` with
    ``CPST_EXTENDED_DISPLAY_COLOR_MODE``), which manage the ``ICMProfileAC`` slot
    that legacy ``WcsAssociateColorProfileWithDevice`` does not support (#1119).

    The APIs can report success without changing anything, so the result is
    read back from the registry, the same list the Profile Loader uses.

    Raises:
        AdvancedColorAssociationError: If the display configuration can't be
            found, or the profile isn't the Advanced Color default afterwards.
    """
    gdi_name, adapter_low, adapter_high, source_id = _advanced_color_target(
        devicekey, gdi_device_name
    )
    mscms.add_display_color_profile_association(
        scope,
        profile_name,
        adapter_low,
        adapter_high,
        source_id,
        # Made the default by set_display_default_color_profile_association()
        # below, which also covers a profile that is already associated.
        set_as_default=False,
        associate_as_advanced_color=True,
    )
    mscms.set_display_default_color_profile_association(
        scope,
        profile_name,
        adapter_low,
        adapter_high,
        source_id,
        c_prof_type=COLORPROFILETYPE.CPT_ICC,
        c_prof_subtype=COLORPROFILESUBTYPE.CPST_EXTENDED_DISPLAY_COLOR_MODE,
    )
    name = ntpath.basename(profile_name).lower()
    if _wait_for_advanced_color_profiles(
        devicekey, scope, lambda filenames: filenames[-1:] == [name]
    ):
        return True
    raise AdvancedColorAssociationError(
        f"Windows reported success, but {profile_name} is not the default "
        f"Advanced Color profile of {gdi_name}"
    )


def _wcs_unset_advanced_color_display_profile(
    devicekey: str,
    gdi_device_name: None | str,
    profile_name: str,
    scope: int = WCS_PROFILE_MANAGEMENT_SCOPE["CURRENT_USER"],
) -> bool:
    """Disassociate an Advanced Color (ICMProfileAC) display profile (#1119).

    Raises:
        AdvancedColorAssociationError: If the display configuration can't be
            found, or the profile is still associated afterwards.
    """
    gdi_name, adapter_low, adapter_high, source_id = _advanced_color_target(
        devicekey, gdi_device_name
    )
    mscms.remove_display_color_profile_association(
        scope,
        profile_name,
        adapter_low,
        adapter_high,
        source_id,
        dissociate_advanced_color=True,
    )
    name = ntpath.basename(profile_name).lower()
    if _wait_for_advanced_color_profiles(
        devicekey, scope, lambda filenames: name not in filenames
    ):
        return True
    raise AdvancedColorAssociationError(
        f"Windows reported success, but {profile_name} is still an Advanced "
        f"Color profile of {gdi_name}"
    )


def set_display_profile(
    profile_name: str,
    display_no: int = 0,
    devicekey: None | str = None,
    use_active_display_device: bool = True,
    advanced_color: bool = False,
    gdi_device_name: None | str = None,
) -> bool:
    r"""Set the current default WCS color profile for the given device.

    Args:
        profile_name (str): The name of the profile to be set.
        display_no (int): The display number to set the profile for.
        devicekey (str): The device key of the display.
        use_active_display_device (bool): Whether to use the active display
            device.
        advanced_color (bool): If True, associate and set the profile in the
            Windows 11 Advanced Color (``ICMProfileAC``) slot instead of SDR.
        gdi_device_name (None | str): Optional GDI device name (e.g.
            ``'\\.\DISPLAY1'``) used to resolve DisplayConfig IDs for
            Advanced Color operations.

    Raises:
        AdvancedColorAssociationError: If ``advanced_color`` is True and the
            Advanced Color association could not be changed.

    Returns:
        bool: True if the profile was set successfully, False otherwise.
    """
    # Currently only implemented for Windows.
    # The profile to be assigned has to be already installed!
    if not devicekey:
        device = util_win.get_display_device(display_no, use_active_display_device)
        if not device:
            return False
        devicekey = device.DeviceKey
    if mscms:
        if util_win.per_user_profiles_isenabled(devicekey=devicekey):
            scope = WCS_PROFILE_MANAGEMENT_SCOPE["CURRENT_USER"]
        else:
            scope = WCS_PROFILE_MANAGEMENT_SCOPE["SYSTEM_WIDE"]
        if advanced_color:
            return _wcs_set_advanced_color_display_profile(
                str(devicekey), gdi_device_name, profile_name, scope
            )
        return _wcs_set_display_profile(str(devicekey), profile_name, scope)
    # TODO: Implement for XP
    return False


def unset_display_profile(
    profile_name: str,
    display_no: int = 0,
    devicekey: None | str = None,
    use_active_display_device: bool = True,
    advanced_color: bool = False,
    gdi_device_name: None | str = None,
) -> bool:
    r"""Unset the current default WCS color profile for the given device.

    If the device is a display, this will also set its video card gamma ramps
    to linear* if the given profile is the display's current default profile
    and Windows calibration management isn't enabled.

    Note that the profile needs to have been already installed.
    * 0..65535 will get mapped to 0..65280, which is a Windows bug.

    Args:
        profile_name (str): The name of the profile to be unset.
        display_no (int, optional): The display number to unset the profile
            for. Defaults to 0.
        devicekey (None | str): The device key of the display. Defatults to
            None, which means the active display device will be used.
        use_active_display_device (bool, optional): Whether to use the active
            display device. Defaults to True.
        advanced_color (bool): If True, disassociate the profile from the
            Windows 11 Advanced Color (``ICMProfileAC``) slot instead of SDR.
        gdi_device_name (None | str): Optional GDI device name (e.g.
            ``'\\.\DISPLAY1'``) used to resolve DisplayConfig IDs for
            Advanced Color operations.

    Raises:
        AdvancedColorAssociationError: If ``advanced_color`` is True and the
            Advanced Color association could not be changed.

    Returns:
        bool: True if the profile was unset successfully, False otherwise.
    """
    # Currently only implemented for Windows.
    # The profile to be unassigned has to be already installed!
    if not devicekey:
        device = util_win.get_display_device(display_no, use_active_display_device)
        if not device:
            return False
        devicekey = device.DeviceKey
    if mscms:
        if util_win.per_user_profiles_isenabled(devicekey=devicekey):
            scope = WCS_PROFILE_MANAGEMENT_SCOPE["CURRENT_USER"]
        else:
            scope = WCS_PROFILE_MANAGEMENT_SCOPE["SYSTEM_WIDE"]
        if advanced_color:
            return _wcs_unset_advanced_color_display_profile(
                str(devicekey), gdi_device_name, profile_name, scope
            )
        return _wcs_unset_display_profile(str(devicekey), profile_name, scope)
    # TODO: Implement for XP
    return False
