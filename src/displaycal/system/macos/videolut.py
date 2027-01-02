"""Video LUTs and display profiles through CoreGraphics and ColorSync on macOS."""

from __future__ import annotations

import ctypes
import os
import sys
from time import sleep

from displaycal.icc_profile import ICCProfile, get_display_profile
from displaycal.meta import NAME as APPNAME

_coregraphics = None
_corefoundation = None
_colorsync = None


def _get_coregraphics():
    """Return the CoreGraphics CDLL (macOS only), or None."""
    global _coregraphics
    if _coregraphics is None and sys.platform == "darwin":
        try:
            _coregraphics = ctypes.CDLL(
                "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
            )
        except OSError:
            _coregraphics = False  # Mark as tried-and-failed
    return _coregraphics or None


def _get_corefoundation():
    """Return the CoreFoundation CDLL (macOS only), or None."""
    global _corefoundation
    if _corefoundation is None and sys.platform == "darwin":
        try:
            _corefoundation = ctypes.CDLL(
                "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
            )
        except OSError:
            _corefoundation = False  # Mark as tried-and-failed
    return _corefoundation or None


def _get_colorsync():
    """Return the ColorSync CDLL (macOS only), or None."""
    global _colorsync
    if _colorsync is None and sys.platform == "darwin":
        try:
            _colorsync = ctypes.CDLL(
                "/System/Library/Frameworks/ColorSync.framework/ColorSync"
            )
        except OSError:
            _colorsync = False  # Mark as tried-and-failed
    return _colorsync or None


def _macos_active_display_ids(max_displays=16):
    """Return active CGDirectDisplayIDs in CoreGraphics enumeration order.

    This order matches ArgyllCMS' ``dispwin -d`` numbering (both come from
    CGGetActiveDisplayList), so index i here is display i+1 for dispwin.

    Returns:
        None | ctypes.CDLL, list[int]: The CoreGraphics CDLL (for reuse by the
            caller) and the list of display IDs, or (None, []) if
            CoreGraphics is unavailable.
    """
    cg = _get_coregraphics()
    if cg is None:
        return None, []
    cg.CGGetActiveDisplayList.argtypes = [
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_uint32),
    ]
    ids = (ctypes.c_uint32 * max_displays)()
    count = ctypes.c_uint32(0)
    if cg.CGGetActiveDisplayList(max_displays, ids, ctypes.byref(count)) != 0:
        return cg, []
    return cg, list(ids[: count.value])


def get_macos_display_identity(display_index, max_displays=16):
    """Return the CoreGraphics id and EDID vendor/product/serial of a display.

    Used to tell apart displays that share the same resolution when matching
    them against system_profiler output (issue #991), and to match a display
    to its ioreg EDID (issue #1151).

    Args:
        display_index (int): Zero-based display index (CoreGraphics/dispwin
            order).
        max_displays (int): Maximum number of active displays to enumerate.

    Returns:
        None | tuple[int, int, int, int]: The ``(display_id, vendor_id,
            product_id, serial_number)``, or None if CoreGraphics is
            unavailable or the index is out of range.
    """
    cg, ids = _macos_active_display_ids(max_displays)
    if cg is None or not 0 <= display_index < len(ids):
        return None
    display_id = ids[display_index]
    for func_name in (
        "CGDisplayVendorNumber",
        "CGDisplayModelNumber",
        "CGDisplaySerialNumber",
    ):
        func = getattr(cg, func_name)
        func.argtypes = [ctypes.c_uint32]
        func.restype = ctypes.c_uint32
    return (
        display_id,
        cg.CGDisplayVendorNumber(display_id),
        cg.CGDisplayModelNumber(display_id),
        cg.CGDisplaySerialNumber(display_id),
    )


def get_macos_videolut_maxima(max_displays=16):
    """Return the maximum VideoLUT output value for each active display (macOS).

    Used to detect a display whose VideoLUT has been clobbered to all-black
    (issue #694): a black VideoLUT has a maximum output near 0.0, a normal one
    near 1.0. The list is indexed in CoreGraphics active-display order, which
    matches ArgyllCMS' ``dispwin -d`` numbering (both come from
    CGGetActiveDisplayList).

    Returns:
        list[None | float]: Per-display maxima (0.0 - 1.0), None for a display
            that couldn't be read, or [] if CoreGraphics is unavailable.
    """
    cg, ids = _macos_active_display_ids(max_displays)
    if cg is None or not ids:
        return []
    cg.CGDisplayGammaTableCapacity.restype = ctypes.c_uint32
    cg.CGDisplayGammaTableCapacity.argtypes = [ctypes.c_uint32]
    cg.CGGetDisplayTransferByTable.argtypes = [
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_uint32),
    ]
    maxima = []
    for did in ids:
        cap = cg.CGDisplayGammaTableCapacity(did) or 256
        red = (ctypes.c_float * cap)()
        green = (ctypes.c_float * cap)()
        blue = (ctypes.c_float * cap)()
        nent = ctypes.c_uint32(0)
        if (
            cg.CGGetDisplayTransferByTable(
                did, cap, red, green, blue, ctypes.byref(nent)
            )
            != 0
        ):
            maxima.append(None)
            continue
        channel_max = 0.0
        for channel in (red, green, blue):
            for j in range(nent.value):
                channel_max = max(channel_max, channel[j])
        maxima.append(channel_max)
    return maxima


def get_macos_videolut_capacity(display_index, max_displays=16):
    """Return the VideoLUT entry count for one active macOS display.

    Args:
        display_index (int): Zero-based display index (CoreGraphics/dispwin
            order, see :func:`_macos_active_display_ids`).
        max_displays (int): The most active displays to enumerate.

    Returns:
        None | int: The VideoLUT capacity, or None if it couldn't be read.
    """
    cg, ids = _macos_active_display_ids(max_displays)
    if cg is None or display_index >= len(ids):
        return None
    cg.CGDisplayGammaTableCapacity.restype = ctypes.c_uint32
    cg.CGDisplayGammaTableCapacity.argtypes = [ctypes.c_uint32]
    return cg.CGDisplayGammaTableCapacity(ids[display_index]) or None


def set_macos_videolut(display_index, red, green, blue, max_displays=16):
    """Set one active macOS display's VideoLUT directly via CoreGraphics.

    Bypasses spawning a ``dispwin`` subprocess entirely. Argyll's dispwin has
    to exit after every invocation, and macOS's own cleanup of a just-exited
    process's transient VideoLUT claim has a bug where it can zero a
    *different*, untouched display's gamma table (issue #824). Applying
    corrected tables to every clobbered display from a single persistent
    process, with no process exit in between, avoids that OS bug entirely -
    confirmed experimentally on real multi-display hardware.

    Args:
        display_index (int): Zero-based display index (CoreGraphics/dispwin
            order, see :func:`_macos_active_display_ids`).
        red (Sequence[float]): Red channel output values (0.0 - 1.0).
        green (Sequence[float]): Green channel output values (0.0 - 1.0), the
            same length as ``red``.
        blue (Sequence[float]): Blue channel output values (0.0 - 1.0), the
            same length as ``red``.
        max_displays (int): The most active displays to enumerate.

    Returns:
        bool: True on success.
    """
    cg, ids = _macos_active_display_ids(max_displays)
    if cg is None or display_index >= len(ids):
        return False
    nent = len(red)
    cg.CGSetDisplayTransferByTable.restype = ctypes.c_int32
    cg.CGSetDisplayTransferByTable.argtypes = [
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float),
    ]
    red_arr = (ctypes.c_float * nent)(*red)
    green_arr = (ctypes.c_float * nent)(*green)
    blue_arr = (ctypes.c_float * nent)(*blue)
    return (
        cg.CGSetDisplayTransferByTable(
            ids[display_index], nent, red_arr, green_arr, blue_arr
        )
        == 0
    )


def vcgt_values_to_videolut(vcgt_values, nent):
    """Interpolate vcgt channel points onto a VideoLUT of ``nent`` entries.

    Args:
        vcgt_values (list[list[float, float]]): A single channel's vcgt
            points as returned by
            :meth:`displaycal.icc_profile.VideoCardGammaType.get_values`,
            i.e. ``[input_0_255, output_0_65535]`` pairs.
        nent (int): Target VideoLUT entry count.

    Returns:
        list[float]: ``nent`` output values (0.0 - 1.0), linearly
            interpolated the same way ArgyllCMS' dispwin interpolates a
            .cal file's entries onto a display's actual VideoLUT size.
    """
    ncal = len(vcgt_values)
    values = [point[1] / 65535.0 for point in vcgt_values]
    if ncal < 2 or nent < 2:
        return [values[-1] if values else 1.0] * nent
    out = []
    for i in range(nent):
        pos = (ncal - 1) * i / (nent - 1)
        ix = min(int(pos), ncal - 2)
        weight = pos - ix
        out.append(values[ix] + weight * (values[ix + 1] - values[ix]))
    return out


def get_macos_display_profile_data(display_index, max_displays=16):
    """Return the raw ICC profile bytes CoreGraphics currently has for a display.

    Uses ``CGDisplayCopyColorSpace()``/``CGColorSpaceCopyICCData()`` directly,
    rather than DisplayCAL's usual :func:`displaycal.icc_profile.get_display_profile`
    (which queries the "Image Events" AppleScript scripting interface - this
    has been confirmed to fail outright on current macOS, e.g. Tahoe, raising
    "Can't get display profile of display N (-1728)"), and rather than
    running a dispwin subprocess (which risks re-triggering issue #824).

    Args:
        display_index (int): Zero-based display index (CoreGraphics/dispwin
            order, see :func:`_macos_active_display_ids`).
        max_displays (int): The most active displays to enumerate.

    Returns:
        None | bytes: The profile data, or None if it couldn't be read.
    """
    cg, ids = _macos_active_display_ids(max_displays)
    if cg is None or display_index >= len(ids):
        return None
    cf = _get_corefoundation()
    if cf is None:
        return None
    cg.CGDisplayCopyColorSpace.restype = ctypes.c_void_p
    cg.CGDisplayCopyColorSpace.argtypes = [ctypes.c_uint32]
    cg.CGColorSpaceCopyICCData.restype = ctypes.c_void_p
    cg.CGColorSpaceCopyICCData.argtypes = [ctypes.c_void_p]
    cg.CGColorSpaceRelease.argtypes = [ctypes.c_void_p]
    cf.CFDataGetLength.restype = ctypes.c_long
    cf.CFDataGetLength.argtypes = [ctypes.c_void_p]
    cf.CFDataGetBytePtr.restype = ctypes.c_void_p
    cf.CFDataGetBytePtr.argtypes = [ctypes.c_void_p]
    cf.CFRelease.argtypes = [ctypes.c_void_p]

    colorspace = cg.CGDisplayCopyColorSpace(ids[display_index])
    if not colorspace:
        return None
    try:
        icc_data = cg.CGColorSpaceCopyICCData(colorspace)
        if not icc_data:
            return None
        try:
            length = cf.CFDataGetLength(icc_data)
            ptr = cf.CFDataGetBytePtr(icc_data)
            if not ptr or length <= 0:
                return None
            return ctypes.string_at(ptr, length)
        finally:
            cf.CFRelease(icc_data)
    finally:
        cg.CGColorSpaceRelease(colorspace)


def _get_macos_display_profile(display_index, log=None):
    """Return an ICCProfile for a display, preferring CoreGraphics over AppleScript.

    See :func:`get_macos_display_profile_data` for why. Falls back to
    :func:`displaycal.icc_profile.get_display_profile` if CoreGraphics
    doesn't yield usable profile data.

    Returns:
        None | ICCProfile: The display's current profile, or None.
    """
    data = get_macos_display_profile_data(display_index)
    if data:
        try:
            return ICCProfile(data)
        except Exception as exception:
            if log:
                log(exception)
    try:
        return get_display_profile(display_index)
    except Exception as exception:
        if log:
            log(exception)
        return None


def reload_macos_videoluts(indices, log=None):
    """Re-apply calibration to macOS displays directly via CoreGraphics.

    Reads each display's currently active ICC profile (no subprocess) and
    applies its vcgt calibration (or a linear ramp if it has none) to all
    given displays back-to-back, from this single process. See
    :func:`set_macos_videolut` for why avoiding a subprocess-per-display
    matters (issue #824).

    Args:
        indices (Iterable[int]): Zero-based display indices to reload.
        log (None | Callable): Optional logging callable.

    Returns:
        list[int]: Indices that were successfully reloaded.
    """
    reloaded = []
    for i in indices:
        nent = get_macos_videolut_capacity(i)
        if not nent:
            continue
        profile = _get_macos_display_profile(i, log=log)
        vcgt = profile.tags.get("vcgt") if profile else None
        if vcgt:
            r_points, g_points, b_points = vcgt.get_values()[:3]
            red = vcgt_values_to_videolut(r_points, nent)
            green = vcgt_values_to_videolut(g_points, nent)
            blue = vcgt_values_to_videolut(b_points, nent)
        else:
            red = green = blue = [j / (nent - 1.0) for j in range(nent)]
        if set_macos_videolut(i, red, green, blue):
            reloaded.append(i)
        elif log:
            log(f"Failed to set VideoLUT for display {i + 1:d}")
    return reloaded


def _setup_colorsync_device_api(cs, cf):
    """Declare the ctypes signatures used by the ColorSync device helpers."""
    vp = ctypes.c_void_p
    cs.CGDisplayCreateUUIDFromDisplayID.restype = vp
    cs.CGDisplayCreateUUIDFromDisplayID.argtypes = [ctypes.c_uint32]
    cs.ColorSyncDeviceCopyDeviceInfo.restype = vp
    cs.ColorSyncDeviceCopyDeviceInfo.argtypes = [vp, vp]
    cs.ColorSyncDeviceSetCustomProfiles.restype = ctypes.c_bool
    cs.ColorSyncDeviceSetCustomProfiles.argtypes = [vp, vp, vp]
    cf.CFDictionaryGetValue.restype = vp
    cf.CFDictionaryGetValue.argtypes = [vp, vp]
    cf.CFDictionaryGetCount.restype = ctypes.c_long
    cf.CFDictionaryGetCount.argtypes = [vp]
    cf.CFDictionaryGetKeysAndValues.argtypes = [vp, vp, vp]
    cf.CFDictionaryCreate.restype = vp
    cf.CFDictionaryCreate.argtypes = [
        vp,
        ctypes.POINTER(vp),
        ctypes.POINTER(vp),
        ctypes.c_long,
        vp,
        vp,
    ]
    cf.CFGetTypeID.restype = ctypes.c_ulong
    cf.CFGetTypeID.argtypes = [vp]
    cf.CFURLGetTypeID.restype = ctypes.c_ulong
    cf.CFURLGetTypeID.argtypes = []
    cf.CFURLCreateFromFileSystemRepresentation.restype = vp
    cf.CFURLCreateFromFileSystemRepresentation.argtypes = [
        vp,
        ctypes.c_char_p,
        ctypes.c_long,
        ctypes.c_bool,
    ]
    cf.CFURLGetFileSystemRepresentation.restype = ctypes.c_bool
    cf.CFURLGetFileSystemRepresentation.argtypes = [
        vp,
        ctypes.c_bool,
        ctypes.c_char_p,
        ctypes.c_long,
    ]
    cf.CFRelease.argtypes = [vp]


def get_macos_display_custom_profile_path(display_index, max_displays=16):
    """Return the path of the custom profile ColorSync has assigned to a display.

    Args:
        display_index (int): Zero-based display index (CoreGraphics/dispwin
            order, see :func:`_macos_active_display_ids`).
        max_displays (int): Maximum number of active displays to enumerate.

    Returns:
        None | str: The profile path, or None if the display has no custom
            (user assigned) profile or it couldn't be read.
    """
    _cg, ids = _macos_active_display_ids(max_displays)
    cs = _get_colorsync()
    cf = _get_corefoundation()
    if cs is None or cf is None or display_index >= len(ids):
        return None
    _setup_colorsync_device_api(cs, cf)
    vp = ctypes.c_void_p
    uuid = cs.CGDisplayCreateUUIDFromDisplayID(ids[display_index])
    if not uuid:
        return None
    try:
        info = cs.ColorSyncDeviceCopyDeviceInfo(
            vp.in_dll(cs, "kColorSyncDisplayDeviceClass"), uuid
        )
    finally:
        cf.CFRelease(uuid)
    if not info:
        return None
    try:
        custom = cf.CFDictionaryGetValue(
            info, vp.in_dll(cs, "kColorSyncCustomProfiles")
        )
        if not custom:
            return None
        # Custom profiles are keyed by the display mode's profile ID, the
        # active one is the factory profiles' default ID.
        url = None
        factory = cf.CFDictionaryGetValue(
            info, vp.in_dll(cs, "kColorSyncFactoryProfiles")
        )
        if factory:
            default_id = cf.CFDictionaryGetValue(
                factory, vp.in_dll(cs, "kColorSyncDeviceDefaultProfileID")
            )
            if default_id:
                url = cf.CFDictionaryGetValue(custom, default_id)
        if not url and cf.CFDictionaryGetCount(custom) == 1:
            values = (vp * 1)()
            cf.CFDictionaryGetKeysAndValues(custom, None, values)
            url = values[0]
        if not url or cf.CFGetTypeID(url) != cf.CFURLGetTypeID():
            return None
        buf = ctypes.create_string_buffer(4096)
        if not cf.CFURLGetFileSystemRepresentation(url, True, buf, len(buf)):
            return None
        return buf.value.decode("UTF-8")
    finally:
        cf.CFRelease(info)


def set_macos_display_profile(display_index, path, max_displays=16):
    """Assign a profile to a display for the current user via ColorSync.

    macOS loads the profile's vcgt into the display's VideoLUT itself, so,
    unlike a dispwin run, this doesn't leave a process exit behind that can
    black out a display (issue #991).

    Args:
        display_index (int): Zero-based display index (CoreGraphics/dispwin
            order, see :func:`_macos_active_display_ids`).
        path (str): Path of the ICC profile.
        max_displays (int): Maximum number of active displays to enumerate.

    Returns:
        bool: True on success.
    """
    _cg, ids = _macos_active_display_ids(max_displays)
    cs = _get_colorsync()
    cf = _get_corefoundation()
    if cs is None or cf is None or display_index >= len(ids):
        return False
    _setup_colorsync_device_api(cs, cf)
    vp = ctypes.c_void_p
    uuid = cs.CGDisplayCreateUUIDFromDisplayID(ids[display_index])
    if not uuid:
        return False
    raw_path = os.fsencode(path)
    url = cf.CFURLCreateFromFileSystemRepresentation(
        None, raw_path, len(raw_path), False
    )
    if not url:
        cf.CFRelease(uuid)
        return False
    keys = (vp * 2)(
        vp.in_dll(cs, "kColorSyncDeviceDefaultProfileID").value,
        vp.in_dll(cs, "kColorSyncProfileUserScope").value,
    )
    values = (vp * 2)(url, vp.in_dll(cf, "kCFPreferencesCurrentUser").value)
    profile_info = cf.CFDictionaryCreate(
        None,
        keys,
        values,
        2,
        ctypes.addressof(vp.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")),
        ctypes.addressof(vp.in_dll(cf, "kCFTypeDictionaryValueCallBacks")),
    )
    try:
        return bool(
            profile_info
            and cs.ColorSyncDeviceSetCustomProfiles(
                vp.in_dll(cs, "kColorSyncDisplayDeviceClass"), uuid, profile_info
            )
        )
    finally:
        if profile_info:
            cf.CFRelease(profile_info)
        cf.CFRelease(url)
        cf.CFRelease(uuid)


def reassign_macos_display_profiles(indices, log=None):
    """Make macOS re-load calibration by re-assigning each display's profile.

    Re-assigning the display's current custom profile via ColorSync makes
    macOS load its vcgt again, which recovers a black VideoLUT without
    DisplayCAL writing the VideoLUT itself. A process that wrote a VideoLUT
    makes macOS black out a display when it exits (issue #824), this doesn't
    (issue #991).

    Only profiles installed for the current user are re-assigned. Re-assigning
    a system wide profile for the current user would leave a user level
    assignment behind that hides later system wide installs.

    Args:
        indices (Iterable[int]): Zero-based display indices to reload.
        log (None | Callable): Optional logging callable.

    Returns:
        list[int]: Indices whose profile was re-assigned.
    """
    user_profiles_dir = os.path.join(
        os.path.expanduser("~"), "Library", "ColorSync", "Profiles"
    )
    reassigned = []
    for i in indices:
        path = get_macos_display_custom_profile_path(i)
        if (
            not path
            or os.path.dirname(path) != user_profiles_dir
            or not os.path.isfile(path)
        ):
            continue
        if set_macos_display_profile(i, path):
            reassigned.append(i)
        elif log:
            log(f"Failed to re-assign profile {path} to display {i + 1:d}")
    return reassigned


def reload_macos_calibration(indices, log=None):
    """Re-load calibration on macOS displays, preferring ColorSync.

    Uses :func:`reassign_macos_display_profiles`, and only falls back to
    writing the VideoLUT directly (:func:`reload_macos_videoluts`) for
    displays without a profile installed for the current user. The fallback
    keeps the display calibrated while this process runs, but macOS may black
    it out again when this process exits.

    Args:
        indices (Iterable[int]): Zero-based display indices to reload.
        log (None | Callable): Optional logging callable.

    Returns:
        list[int]: Indices that were successfully reloaded.
    """
    indices = list(indices)
    reloaded = reassign_macos_display_profiles(indices, log=log)
    remaining = [i for i in indices if i not in reloaded]
    if remaining:
        reloaded.extend(reload_macos_videoluts(remaining, log=log))
    return reloaded


def reload_black_videoluts(
    dispwin,
    threshold=0.05,
    retries=4,
    settle=0.3,
    log=None,
    _maxima_fn=None,
    _reload=None,
    _sleep=None,
):
    """Re-load the VideoLUT of any macOS display that has gone black (issue #694).

    On macOS the OS (WindowServer) intermittently resets a display's VideoLUT to
    all-black when an ArgyllCMS display tool exits, turning the screen black.
    This detects that via CoreGraphics and re-loads every black display's
    installed calibration from this process (see
    :func:`reload_macos_calibration`), retrying until it sticks or the retries
    run out.

    The re-load deliberately doesn't run ``dispwin -d{N} -L``: every dispwin
    process exit can make macOS clobber a *different* display's VideoLUT
    (issue #824), so on multi-display setups reloading one display per dispwin
    run blacks out the other one, which then gets reloaded and blacks out the
    first one again, making both displays flicker between black and normal
    (issue #991).

    Args:
        dispwin (str): Path to the dispwin executable. Only used to check that
            ArgyllCMS is available.
        threshold (float): VideoLUT max output below which a display is
            considered black.
        retries (int): Maximum number of detect/re-load passes.
        settle (float): Seconds to wait between passes.
        log (None | Callable): Optional logging callable.
        _maxima_fn, _reload, _sleep: Injection points for testing.

    Returns:
        list[int]: Zero-based indices of displays that were re-loaded.
    """
    if sys.platform != "darwin" or not dispwin:
        return []
    maxima_fn = _maxima_fn or get_macos_videolut_maxima
    reload_fn = _reload or (lambda indices: reload_macos_calibration(indices, log=log))
    sleep_fn = _sleep or sleep
    reloaded = []
    for _ in range(max(1, int(retries))):
        black = [
            i for i, m in enumerate(maxima_fn()) if m is not None and m < threshold
        ]
        if not black:
            break
        if log:
            log(
                f"{APPNAME}: VideoLUT for display(s) "
                f"{', '.join(str(i + 1) for i in black)} is black - "
                "re-loading calibration (issue #694)"
            )
        reload_fn(black)
        for i in black:
            if i not in reloaded:
                reloaded.append(i)
        sleep_fn(settle)
    return reloaded
