"""Parse ArgyllCMS command line options and read them back from files."""

from __future__ import annotations

import re

from displaycal import config
from displaycal.argyll.names import INTENTS, VIEWCONDS
from displaycal.color.cgats import CGATS
from displaycal.config import DEFAULTS, FS_ENC
from displaycal.icc_profile import (
    ICCProfile,
    MultiLocalizedUnicodeType,
    TextDescriptionType,
)


def parse_argument_string(args):
    """Parse an argument string and return a list of arguments."""
    return [
        re.sub(r'^["\']|["\']$', "", arg)
        for arg in re.findall(
            r'(?:^|\s+)(-[^\s"\']+|"[^"]+?"|\'[^\']+?\'|[^\s"\']+)', args
        )
    ]


def get_cfg_option_from_args(option_name, argmatch, args, whole=False):
    """Parse args and return option (if found), otherwise return default."""
    option = DEFAULTS[option_name]
    iarg = get_arg(argmatch, args, whole)
    if iarg:
        if len(iarg[1]) == len(argmatch):
            # Option value is the next argument
            if len(args) > iarg[0] + 1:
                option = args[iarg[0] + 1]
        else:
            # Option value follows argument directly
            option = iarg[1][len(argmatch) :]
    return option


def get_options_from_args(dispcal_args=None, colprof_args=None) -> tuple[str, str]:
    """Extract options used for dispcal and colprof from argument strings."""
    re_options_dispcal = [
        r"[moupHVFE]",
        r"d(?:\d+(?:,\d+)?|madvr|web)",
        r"[cv]\d+",
        r"q(?:{})".format("|".join(config.VALID_VALUES["calibration.quality"])),
        r"y(?:{})".format(
            "|".join([_f for _f in config.VALID_VALUES["measurement_mode"] if _f])
        ),
        r"[tT](?:\d+(?:\.\d+)?)?",
        r"w\d+(?:\.\d+)?,\d+(?:\.\d+)?",
        r"[bfakAB]\d+(?:\.\d+)?",
        r"(?:g(?:240|709|l|s)|[gG]\d+(?:\.\d+)?)",
        r"[pP]\d+(?:\.\d+)?,\d+(?:\.\d+)?,\d+(?:\.\d+)?",
        r'X(?:\s*\d+|\s+["\'][^"\']+?["\'])',  # Argyll >= 1.3.0 colorimeter correction
        #                                          matrix /
        #                                        Argyll >= 1.3.4 calibration spectral
        #                                          sample
        r"I[bw]{,2}",  # Argyll >= 1.3.0 drift compensation
        r"YA",  # Argyll >= 1.5.0 disable adaptive mode
        r"Q\w+",
    ]
    re_options_colprof = [
        r"q[lmh]",
        r"b[lmh]",  # B2A quality
        r"a(?:{})".format("|".join(config.VALID_VALUES["profile.type"])),
        r'[sSMA]\s+["\'][^"\']+?["\']',
        r"[cd](?:{})(?=\W|$)".format("|".join(VIEWCONDS)),
        r"[tT](?:{})(?=\W|$)".format("|".join(INTENTS)),
    ]
    options_dispcal = []
    options_colprof = []

    if dispcal_args:
        if isinstance(dispcal_args, bytes):
            dispcal_args = dispcal_args.decode("UTF-8")
        options_dispcal = re.findall(
            r" -({})".format("|".join(re_options_dispcal)), f" {dispcal_args}"
        )
    if colprof_args:
        if isinstance(colprof_args, bytes):
            colprof_args = colprof_args.decode("UTF-8")
        options_colprof = re.findall(
            r" -(" + "|".join(re_options_colprof) + ")", " " + colprof_args
        )
    return options_dispcal, options_colprof


def get_options_from_cprt(cprt):
    """Extract options used for dispcal and colprof from profile copyright."""
    if not isinstance(cprt, str):
        if isinstance(cprt, (TextDescriptionType, MultiLocalizedUnicodeType)):
            cprt = str(cprt)
        else:
            cprt = str(cprt, FS_ENC, "replace")
    dispcal_args = cprt.split(" dispcal ")
    colprof_args = None
    if len(dispcal_args) > 1:
        dispcal_args[1] = dispcal_args[1].split(" colprof ")
        if len(dispcal_args[1]) > 1:
            colprof_args = dispcal_args[1][1]
        dispcal_args = dispcal_args[1][0]
    else:
        dispcal_args = None
        colprof_args = cprt.split(" colprof ")
        colprof_args = colprof_args[1] if len(colprof_args) > 1 else None
    return dispcal_args, colprof_args


def get_options_from_cal(cal) -> tuple[list, list]:
    """Try and get options from calibration file.

    First, try the 'ARGYLL_DISPCAL_ARGS' and 'ARGYLL_COLPROF_ARGS' tags. If
    either does not exist, fall back to the copyright tag."""
    if not isinstance(cal, CGATS):
        cal = CGATS(cal)
    if 0 in cal:
        cal = cal[0]
    if not cal or "ARGYLL_DISPCAL_ARGS" not in cal or not cal.ARGYLL_DISPCAL_ARGS:
        return [], []
    dispcal_args = cal.ARGYLL_DISPCAL_ARGS[0]
    return get_options_from_args(dispcal_args)


def get_options_from_profile(profile):
    """Try and get options from profile.

    First, try the 'targ' tag and look for the special DisplayCAL sections of
    'ARGYLL_DISPCAL_ARGS' and 'ARGYLL_COLPROF_ARGS'. If either does not exist,
    fall back to the copyright tag (DisplayCAL < 0.4.0.2)
    """
    if not isinstance(profile, ICCProfile):
        profile = ICCProfile(profile)
    dispcal_args = None
    colprof_args = None
    if "targ" in profile.tags:
        ti3 = CGATS(profile.tags.targ)
        if 1 in ti3 and "ARGYLL_DISPCAL_ARGS" in ti3[1] and ti3[1].ARGYLL_DISPCAL_ARGS:
            dispcal_args = ti3[1].ARGYLL_DISPCAL_ARGS[0]
        if 0 in ti3 and "ARGYLL_COLPROF_ARGS" in ti3[0] and ti3[0].ARGYLL_COLPROF_ARGS:
            colprof_args = ti3[0].ARGYLL_COLPROF_ARGS[0]
    if not dispcal_args and "cprt" in profile.tags:
        dispcal_args = get_options_from_cprt(profile.getCopyright())[0]
    if not colprof_args and "cprt" in profile.tags:
        colprof_args = get_options_from_cprt(profile.getCopyright())[1]
    return get_options_from_args(dispcal_args, colprof_args)


def get_options_from_ti3(ti3):
    """Get dispcal and colprof options from TI3 file if present.

    This looks for the special DisplayCAL sections of 'ARGYLL_DISPCAL_ARGS' and
    'ARGYLL_COLPROF_ARGS'.
    """
    if not isinstance(ti3, CGATS):
        ti3 = CGATS(ti3)
    dispcal_args = None
    colprof_args = None
    if 1 in ti3 and "ARGYLL_DISPCAL_ARGS" in ti3[1] and ti3[1].ARGYLL_DISPCAL_ARGS:
        dispcal_args = ti3[1].ARGYLL_DISPCAL_ARGS[0]
    if 0 in ti3 and "ARGYLL_COLPROF_ARGS" in ti3[0] and ti3[0].ARGYLL_COLPROF_ARGS:
        colprof_args = ti3[0].ARGYLL_COLPROF_ARGS[0]
    return get_options_from_args(dispcal_args, colprof_args)


def get_arg(argmatch, args, whole=False) -> None | tuple[int, str]:
    """Return first found entry beginning with the argmatch string or None.

    Returns:
        None: if no match found.
        tuple[int, str]: index and value of the match.
    """
    for i, arg in enumerate(args):
        if (whole and arg == argmatch) or (not whole and arg.startswith(argmatch)):
            return i, arg
    return None
