"""The current display profile and the files made from it."""

from __future__ import annotations

import os
from binascii import hexlify

from displaycal import config, defaultpaths
from displaycal.color import colormath
from displaycal.config import PROFILE_EXT, getcfg
from displaycal.icc_profile import CurveType, ICCProfile
from displaycal.utils.file_checks import check_create_dir


def _applycal_bug_workaround(profile):
    # Argyll applycal can't deal with single gamma TRC tags
    # or TRC tags with less than 256 entries
    for channel in "rgb":
        trc_tag = profile.tags.get(channel + "TRC")
        if isinstance(trc_tag, CurveType) and len(trc_tag) < 256:
            num_entries = len(trc_tag)
            if num_entries <= 1:
                # Single gamma
                gamma = trc_tag[0] if num_entries else 1.0
                trc_tag.set_trc(gamma, 256)
            else:
                # Interpolate to 256 entries
                entry_max = num_entries - 1.0
                interp = colormath.Interp(
                    [i / entry_max for i in range(num_entries)], trc_tag[:]
                )
                trc_tag[:] = [interp(i / 255.0) for i in range(256)]


def get_current_profile_path(
    include_display_profile: bool = True,
    save_profile_if_no_path: bool = False,
) -> None | str:
    """Get the current profile path from the configuration.

    Args:
        include_display_profile (bool): Whether to include the display profile.
        save_profile_if_no_path (bool): Whether to save the profile if it has no path.

    Returns:
        None | str: The profile path or None if not found.
    """
    profile = None
    profile_path = getcfg("calibration.file", False)
    if profile_path:
        filename, ext = os.path.splitext(profile_path)
        if ext.lower() in (".icc", ".icm"):
            try:
                profile = ICCProfile(profile_path)
            except Exception as exception:
                print(f"ICCProfile({profile_path}):", exception)
    elif include_display_profile:
        profile = config.get_display_profile()
        if profile and not profile.filename and save_profile_if_no_path:
            if profile.ID == "\0" * 16:
                profile.calculate_id()
            profile_cache_path = os.path.join(defaultpaths.CACHE, "icc")
            if check_create_dir(profile_cache_path) is True:
                profile.filename = os.path.join(
                    profile_cache_path,
                    "id=" + hexlify(profile.ID).decode() + PROFILE_EXT,
                )
                if not os.path.isfile(profile.filename):
                    profile.write()
    if profile:
        return profile.filename

    return profile
