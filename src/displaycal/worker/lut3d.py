"""Create and install 3D LUTs."""

from __future__ import annotations

import contextlib
import getpass
import http.client
import math
import os
import subprocess as sp
import sys
import tempfile
import zlib
from time import strftime, time

from displaycal import config
from displaycal import localization as lang
from displaycal.argyll.cgats import extract_cal_from_profile
from displaycal.argyll.options import get_arg, parse_argument_string
from displaycal.argyll.tools import (
    get_argyll_util,
    get_argyll_version_string,
    make_argyll_compatible_path,
)
from displaycal.argyll.xicclu import _xicclu_mp
from displaycal.color import colormath, imfile
from displaycal.color.colormath import VidRGB_to_eeColor, eeColor_to_VidRGB
from displaycal.config import (
    DEFAULTS,
    EXE,
    EXE_EXT,
    EXEDIR,
    PROFILE_EXT,
    PYDIR,
    get_data_path,
    getcfg,
)
from displaycal.icc_profile import (
    DictType,
    ICCProfile,
    LUT16Type,
    ProfileSequenceDescType,
    Text,
    s15Fixed16Number,
    s15Fixed16Number_tohex,
)
from displaycal.icc_profile.display_profile.current import _applycal_bug_workaround
from displaycal.meta import NAME as APPNAME
from displaycal.meta import VERSION_STRING
from displaycal.options import DEBUG, EECOLOR65, EXPERIMENTAL, TEST
from displaycal.pattern_generators import madvr
from displaycal.utils.debughelpers import Error, Info, UnloggedError, UnloggedInfo
from displaycal.utils.decimals import stripzeros
from displaycal.utils.multiprocess import cpu_count, pool_slice
from displaycal.utils.os_util import which


class Lut3DMixin:
    """Create 3D LUTs and install them to devices."""

    def lut3d_get_filename(
        self, path=None, include_input_profile=True, include_ext=True
    ):
        """Generate a filename for the 3D LUT based on current settings.

        Args:
            path (str): Optional base path for the LUT filename.
            include_input_profile (bool): Whether to include the input profile
                name in the filename.
            include_ext (bool): Whether to include the file extension in the
                filename.

        Returns:
            str: The generated filename for the 3D LUT.
        """
        # 3D LUT filename with crcr32 hash before extension - up to DCG 2.9.0.7
        profile_save_path = os.path.splitext(
            path or getcfg("calibration.file") or DEFAULTS["calibration.file"]
        )[0]
        lut3d = [
            (getcfg("3dlut.gamap.use_b2a") and "gg") or "G",
            "i{}".format(getcfg("3dlut.rendering_intent")),
            "r{:d}".format(getcfg("3dlut.size")),
            "e{}".format(getcfg("3dlut.encoding.input")),
            "E{}".format(getcfg("3dlut.encoding.output")),
            "I{}:{}:{}".format(
                getcfg("3dlut.trc_gamma_type"),
                getcfg("3dlut.trc_output_offset"),
                getcfg("3dlut.trc_gamma"),
            ),
        ]
        if getcfg("3dlut.format") == "3dl":
            lut3d.append(str(getcfg("3dlut.bitdepth.input")))
        if getcfg("3dlut.format") in ("3dl", "png", "ReShade"):
            lut3d.append(str(getcfg("3dlut.bitdepth.output")))
        if include_ext:
            lut3d_ext = getcfg("3dlut.format")
            if lut3d_ext == "eeColor":
                lut3d_ext = "txt"
            elif lut3d_ext == "madVR":
                lut3d_ext = "3dlut"
            elif lut3d_ext == "ReShade":
                lut3d_ext = "png"
            elif lut3d_ext == "icc":
                lut3d_ext = PROFILE_EXT[1:]
        else:
            lut3d_ext = ""
        if include_input_profile:
            input_profname = os.path.splitext(
                os.path.basename(getcfg("3dlut.input.profile"))
            )[0]
        else:
            input_profname = ""
        lut3d_path = ".".join(
            [
                _f
                for _f in [
                    profile_save_path,
                    input_profname,
                    "{:X}".format(zlib.crc32("-".join(lut3d).encode()) & 0xFFFFFFFF),
                    lut3d_ext,
                ]
                if _f
            ]
        )
        if not include_input_profile or not os.path.isfile(lut3d_path):
            # 3D LUT filename with plain options before extension - DCG 2.9.0.8+
            enc_in = lut3d[3][1:]
            enc_out = lut3d[4][1:]
            encoding = enc_in
            if enc_in != enc_out:
                encoding += enc_out
            cal_exclude = "" if getcfg("3dlut.output.profile.apply_cal") else "e"
            if getcfg("3dlut.trc").startswith("smpte2084"):
                lut3dp = [str(getcfg("3dlut.trc_output_offset")) + ",2084"]
                if (
                    getcfg("3dlut.hdr_peak_luminance") < 10000
                    or getcfg("3dlut.trc") == "smpte2084.rolloffclip"
                    or getcfg("3dlut.hdr_minmll")
                    or getcfg("3dlut.hdr_maxmll") < 10000
                ):
                    lut3dp.append("@{:0.0f}".format(getcfg("3dlut.hdr_peak_luminance")))
                    if getcfg("3dlut.trc") == "smpte2084.hardclip":
                        lut3dp.append("h")
                    else:
                        lut3dp.append("s")
                        # Alternate clip - softer
                        if getcfg("3dlut.hdr_maxmll_alt_clip"):
                            lut3dp.append("s")
                    if getcfg("3dlut.hdr_minmll"):
                        lut3dp.append("{:.4f}".format(getcfg("3dlut.hdr_minmll")))
                    if (
                        getcfg("3dlut.hdr_minmll")
                        and getcfg("3dlut.hdr_maxmll") < 10000
                    ):
                        lut3dp.append("-")
                    if getcfg("3dlut.hdr_maxmll") < 10000:
                        lut3dp.append("{:0.0f}".format(getcfg("3dlut.hdr_maxmll")))
                    if getcfg("3dlut.trc") == "smpte2084.rolloffclip":
                        # Hue and chroma preservation
                        if getcfg("3dlut.hdr_sat") != 0.5:
                            lut3dp.append("s{:.1f}".format(getcfg("3dlut.hdr_sat")))
                        if getcfg("3dlut.hdr_hue") != 1.0:
                            lut3dp.append("h{:.1f}".format(getcfg("3dlut.hdr_hue")))
            elif getcfg("3dlut.trc") == "hlg":
                lut3dp = ["HLG"]
                if getcfg("3dlut.hdr_ambient_luminance") != 5:
                    ambient = stripzeros(getcfg("3dlut.hdr_ambient_luminance"))
                    lut3dp.append(f"@{ambient}")
            elif getcfg("3dlut.apply_trc"):
                lut3dp = [
                    lut3d[5][1].replace("b", "bb") + lut3d[5][3:].replace(":", ",")
                ]  # TRC
            else:
                # Use src profile TRC unmodified
                lut3dp = []
            lut3dp.extend(
                [
                    cal_exclude,
                    lut3d[0],  # Gamut mapping mode
                    lut3d[1][1:],  # Rendering intent
                    encoding,
                    lut3d[2][1:],
                ]
            )  # Resolution
            bitdepth_in = None
            bitdepth_out = None
            if len(lut3d) > 6:
                bitdepth_in = lut3d[6]  # Input bitdepth
            if len(lut3d) > 7:
                bitdepth_out = lut3d[7]  # Output bitdepth
            if bitdepth_in or bitdepth_out:
                bitdepth = bitdepth_in
                if bitdepth_out and bitdepth_in != bitdepth_out:
                    bitdepth += bitdepth_out
                lut3dp.append(bitdepth)
            lut3d_path = ".".join(
                [
                    _f
                    for _f in [
                        profile_save_path,
                        input_profname,
                        "".join(lut3dp),
                        lut3d_ext,
                    ]
                    if _f
                ]
            )
        return lut3d_path

    def create_3dlut(
        self,
        profile_in,
        path,
        profile_abst=None,
        profile_out=None,
        apply_cal=True,
        intent="r",
        file_format="cube",
        size=17,
        input_bits=10,
        output_bits=12,
        maxval=None,
        input_encoding="n",
        output_encoding="n",
        trc_gamma=None,
        trc_gamma_type="B",
        trc_output_offset=0.0,
        save_link_icc=True,
        apply_black_offset=True,
        use_b2a=False,
        white_cdm2=100,
        minmll=0,
        maxmll=10000,
        use_alternate_master_white_clip=True,
        hdr_sat=0.5,
        hdr_hue=0.5,
        ambient_cdm2=5,
        content_rgb_space="DCI P3",
        hdr_display=False,
        XYZwp=None,
    ):
        """Create a 3D LUT from one (device link) or two (device) profiles.

        Optionally incorporating an abstract profile.
        """
        # .cube: http://doc.iridas.com/index.php?title=LUT_Formats
        # .3dl: http://www.kodak.com/US/plugins/acrobat/en/motion/products/look/UserGuide.pdf
        #       http://download.autodesk.com/us/systemdocs/pdf/lustre_color_management_user_guide.pdf
        # .spi3d: https://github.com/imageworks/OpenColorIO/blob/master/src/core/FileFormatSpi3D.cpp
        # .mga: http://pogle.pandora-int.com/download/manual/lut3d_format.html

        print("-" * 80)
        print(lang.getstr("3dlut.create"))

        for profile in (profile_in, profile_out):
            if (
                profile.profileClass not in (b"mntr", b"link", b"scnr", b"spac")
                or profile.colorSpace != b"RGB"
            ):
                raise NotImplementedError(
                    lang.getstr(
                        "profile.unsupported",
                        (
                            profile.profileClass.decode("utf-8"),
                            profile.colorSpace.decode("utf-8"),
                        ),
                    )
                )
            if profile_in.profileClass == b"link":
                break

        # Setup temp dir
        cwd = self.create_tempdir()
        if isinstance(cwd, Exception):
            raise cwd

        result = None

        path = os.path.split(path)
        path = os.path.join(path[0], make_argyll_compatible_path(path[1], is_name=True))
        filename, ext = os.path.splitext(path)
        name = os.path.basename(filename)

        if profile_in.profileClass == b"link":
            link_basename = os.path.basename(profile_in.filename)
            link_filename = os.path.join(cwd, link_basename)
            profile_in.write(link_filename)
        else:
            collink = get_argyll_util("collink")
            if not collink:
                raise Error(lang.getstr("argyll.util.not_found", "collink"))

            extra_args = parse_argument_string(getcfg("extra_args.collink"))

            smpte2084 = trc_gamma in ("smpte2084.hardclip", "smpte2084.rolloffclip")
            hlg = trc_gamma == "hlg"
            hdr = smpte2084 or hlg

            profile_in_basename = make_argyll_compatible_path(
                os.path.basename(profile_in.filename), is_name=True
            )

            # XXX: collink creates dark blotch in yellow with perceptual intent
            # when using HDR PQ tonemapping - force to colorimetric and rely on
            # our own perceptual mapping
            if hdr and not hlg:
                if intent == "p":
                    intent = "r"
                elif intent == "pa":
                    intent = "aw"

            hdr_use_src_gamut = (
                hdr
                and profile_in_basename == "Rec2020.icm"
                and intent in ("la", "lp", "p", "pa", "ms", "s", "aa")
                and not get_arg("-G", extra_args)
                and not get_arg("-g", extra_args)
            )

            if hdr and not hdr_use_src_gamut and not use_b2a:
                # Always use B2A instead of inverse forward table (faster and
                # better result if B2A table has enough effective resolution)
                # for HDR with colorimetric intents
                # Check B2A resolution and regenerate on-the-fly if too low
                # and created by ArgyllCMS
                b2a = profile_out.tags.get("B2A1", profile_out.tags.get("B2A0"))
                a2b = profile_out.tags.get("A2B1", profile_out.tags.get("A2B0"))
                if (
                    not b2a
                    or (
                        isinstance(b2a, LUT16Type)
                        and b2a.clut_grid_steps < 17
                        and profile_out.creator == "argl"
                    )
                ) and a2b:
                    clutres = getcfg("profile.b2a.hires.size")
                    b2aresult = self.update_profile_B2A(profile_out, clutres=clutres)
                    if isinstance(b2aresult, Exception):
                        raise b2aresult
                    profile_out.write()
                if "B2A1" in profile_out.tags or "B2A0" in profile_out.tags:
                    use_b2a = True

            # Argyll applycal can't deal with single gamma TRC tags
            # or TRC tags with less than 256 entries
            _applycal_bug_workaround(profile_out)

            # Prepare building a device link
            link_basename = name + PROFILE_EXT
            link_filename = os.path.join(cwd, link_basename)

            profile_out_basename = make_argyll_compatible_path(
                os.path.basename(profile_out.filename), is_name=True
            )
            if profile_in_basename == profile_out_basename:
                (profile_out_filename, profile_out_ext) = os.path.splitext(
                    profile_out_basename
                )
                profile_out_basename = f"{profile_out_filename} (2){profile_out_ext}"
            profile_out.filename = os.path.join(cwd, profile_out_basename)
            profile_out.write()
            profile_out_cal_path = os.path.splitext(profile_out.filename)[0] + ".cal"

            manufacturer = profile_out.getDeviceManufacturerDescription()
            model = profile_out.getDeviceModelDescription()
            device_manufacturer = profile_out.device["manufacturer"]
            device_model = profile_out.device["model"]
            mmod = profile_out.tags.get("mmod")

            self.set_sessionlogfile(None, name, cwd)

            collink_version_string = get_argyll_version_string("collink")
            use_collink_bt1886 = trc_gamma and not hdr

            # The display profile may not reflect the measured black point.
            # Get it from the embedded TI3 instead if zero from lookup.
            odata = self.xicclu(profile_out, (0, 0, 0), pcs="x")
            if len(odata) != 1 or len(odata[0]) != 3:
                raise ValueError(f"Blackpoint is invalid: {odata}")
            XYZbp = odata[0]
            if not XYZbp[1] and isinstance(profile_out.tags.get("targ"), Text):
                XYZbp = profile_out.get_chardata_bkpt()
                if XYZbp:
                    XYZbp = [
                        v * XYZbp[1] for v in list(profile_out.tags.wtpt.pcs.values())
                    ]
                    self.log(
                        "Using black Y from destination profile characterization "
                        f"data (normalized 0..100): {XYZbp[1] * 100:.6f}"
                    )
                    use_collink_bt1886 = False
            elif XYZbp[1]:
                # Use display profile blackpoint
                XYZbp = None

            # Using xicclu instead of collink is more accurate on and near
            # the gray axis (in some cases, i.e. HDR and cLUT res < 65,
            # significantly so)
            use_xicclu = (
                (EXPERIMENTAL or hdr)
                and not profile_abst
                and intent in ("a", "aw", "r")
                and input_encoding in ("n", "t", "T")
                and output_encoding in ("n", "t")
            )

            # Apply calibration?
            if apply_cal:
                extract_cal_from_profile(profile_out, profile_out_cal_path)

                if use_xicclu:
                    # Apply the calibration to the 'out' profile, as collink
                    # isn't used for the device link
                    applycal = get_argyll_util("applycal")
                    if not applycal:
                        raise Error(lang.getstr("argyll.util.not_found", "applycal"))
                    self.log(lang.getstr("apply_cal"))
                    result = self.exec_cmd(
                        applycal,
                        [
                            "-v",
                            profile_out_cal_path,
                            profile_out_basename,
                            profile_out.filename,
                        ],
                        capture_output=True,
                        skip_scripts=True,
                        sessionlogfile=self.sessionlogfile,
                    )
                    if isinstance(result, Exception) and not getcfg("dry_run"):
                        raise result
                    if not result:
                        raise Error(
                            "\n\n".join(
                                [lang.getstr("apply_cal.error"), "\n".join(self.errors)]
                            )
                        )
                    profile_out = ICCProfile(profile_out.filename)

            in_rgb_space = profile_in.get_rgb_space()
            if in_rgb_space:
                in_colors = colormath.get_rgb_space_primaries_wp_xy(in_rgb_space)
                if file_format == "madVR":
                    # Use a D65 white for the 3D LUT Input_Primaries as
                    # madVR can only deal correctly with D65
                    # Use the same D65 xy values as written by madVR
                    # 3D LUT install API (ASTM E308-01)
                    in_colors[6:] = [0.31273, 0.32902]
            else:
                in_colors = []

            if hdr_use_src_gamut:
                content_rgb_space = colormath.get_rgb_space(content_rgb_space)
                # Always force content RGB space whitepoint to D65 so
                # default RGB to ICtCp matrix gives Ct=Cp=0 for R=G=B
                # when tone mapping
                content_rgb_space = list(content_rgb_space)
                content_rgb_space[1] = colormath.get_whitepoint("D65")
                content_colors = colormath.get_rgb_space_primaries_wp_xy(
                    content_rgb_space
                )

            if hdr_use_src_gamut and content_colors[:6] != in_colors[:6]:
                # Use source gamut to preserve more saturation.
                # Assume content colorspace (i.e. DCI P3) encoded within
                # container colorspace (i.e. Rec. 2020)

                # Get source profile
                crx, cry = content_rgb_space[2:][0][:2]
                cgx, cgy = content_rgb_space[2:][1][:2]
                cbx, cby = content_rgb_space[2:][2][:2]
                cwx, cwy = colormath.XYZ2xyY(*content_rgb_space[1])[:2]
                rgb_space_name = (
                    colormath.find_primaries_wp_xy_rgb_space_name(content_colors)
                    or "Custom"
                )
                cat = profile_in.guess_cat() or "Bradford"
                self.log(
                    "Using chromatic adaptation transform matrix from "
                    "input profile for content colorspace:",
                    cat,
                )
                profile_src = ICCProfile.from_chromaticities(
                    crx,
                    cry,
                    cgx,
                    cgy,
                    cbx,
                    cby,
                    cwx,
                    cwy,
                    2.2,
                    rgb_space_name,
                    "",
                    cat=cat,
                )
                fd, profile_src.filename = tempfile.mkstemp(
                    PROFILE_EXT, f"{rgb_space_name}-", dir=cwd
                )
                stream = os.fdopen(fd, "wb")
                profile_src.write(stream)
                stream.close()
            else:
                profile_src = profile_out

            # Deal with applying TRC
            if trc_gamma:
                if use_collink_bt1886 and not use_xicclu:
                    # Make sure the profile has the expected Rec. 709 TRC
                    # for BT.1886
                    self.log(
                        f"{APPNAME}: Applying Rec. 709 TRC to "
                        f"{os.path.basename(profile_in.filename)}"
                    )
                    for channel in ["r", "g", "b"]:
                        if f"{channel}TRC" in profile_in.tags:
                            profile_in.tags[f"{channel}TRC"].set_trc(-709)
                else:
                    # For HDR, or if collink can't be used, alter the TRC of the
                    # source profile (note that accuracy is limited due to
                    # 16-bit encoding used in ICC profile)
                    self.blend_profile_blackpoint(
                        profile_in,
                        profile_out,
                        XYZbp,
                        trc_output_offset,
                        trc_gamma,
                        trc_gamma_type,
                        white_cdm2=white_cdm2,
                        minmll=minmll,
                        maxmll=maxmll,
                        use_alternate_master_white_clip=use_alternate_master_white_clip,
                        ambient_cdm2=ambient_cdm2,
                        content_rgb_space=content_rgb_space,
                        hdr_chroma_compression=not hdr_use_src_gamut
                        or content_colors[:6] != in_colors[:6],
                        hdr_sat=hdr_sat,
                        hdr_hue=hdr_hue,
                        hdr_target_profile=profile_src,
                    )
            elif apply_black_offset:
                # Apply only the black point blending portion of BT.1886 mapping
                self.blend_profile_blackpoint(
                    profile_in, profile_out, XYZbp, 1.0, apply_trc=False
                )

            # Deal with whitepoint
            profile_in_wtpt_XYZ = list(profile_in.tags.wtpt.ir.values())
            if XYZwp:
                # Quantize to ICC s15Fixed16Number encoding
                XYZwp = [s15Fixed16Number(s15Fixed16Number_tohex(v)) for v in XYZwp]
            else:
                XYZwp = profile_in_wtpt_XYZ
            if XYZwp != profile_in_wtpt_XYZ:
                self.log(
                    "Using whitepoint chromaticity {:.4f} {:.4f} for input".format(
                        *colormath.XYZ2xyY(*XYZwp)[:2]
                    )
                )
                (
                    profile_in.tags.wtpt.X,
                    profile_in.tags.wtpt.Y,
                    profile_in.tags.wtpt.Z,
                ) = XYZwp

            profile_in.filename = os.path.join(cwd, profile_in_basename)
            profile_in.write()

            if hdr_use_src_gamut and content_colors[:6] != in_colors[:6] and False:
                # XXX: Old code - could be removed?
                # Use source gamut to preserve more saturation.
                # Assume content colorspace (i.e. DCI P3) encoded within
                # container colorspace (i.e. Rec. 2020)

                tools = {}
                for toolname in (  # "iccgamut",
                    # "timage",
                    "cctiff",
                    "tiffgamut",
                ):
                    tools[toolname] = get_argyll_util(toolname)
                    if not tools[toolname]:
                        raise Error(lang.getstr("argyll.util.not_found", toolname))

                # Apply HDR TRC to source
                self.blend_profile_blackpoint(
                    profile_src,
                    profile_out,
                    XYZbp,
                    trc_output_offset,
                    trc_gamma,
                    trc_gamma_type,
                    white_cdm2=white_cdm2,
                    minmll=minmll,
                    maxmll=maxmll,
                    use_alternate_master_white_clip=use_alternate_master_white_clip,
                    ambient_cdm2=ambient_cdm2,
                    hdr_chroma_compression=False,
                    hdr_sat=hdr_sat,
                    hdr_hue=hdr_hue,
                )

                profile_src.write()

                # Create link from source to destination profile
                gam_link_filename = tempfile.mktemp(PROFILE_EXT, "gam-link-", dir=cwd)  # noqa: S306
                result = self.exec_cmd(
                    collink,
                    [
                        "-v",
                        "-G",
                        "-ir",
                        profile_src.filename,
                        profile_in_basename,
                        gam_link_filename,
                    ],
                    capture_output=True,
                    skip_scripts=True,
                    sessionlogfile=self.sessionlogfile,
                )
                if isinstance(result, Exception) and not getcfg("dry_run"):
                    raise result
                if not result:
                    raise Error(
                        "\n".join(self.errors)
                        or "{} {}".format(collink, lang.getstr("error"))
                    )

                # Create RGB image
                # gam_in_tiff = tempfile.mktemp(".tif", "gam-in-", dir=cwd)
                # result = self.exec_cmd(tools["timage"], ["-x", gam_in_tiff],
                # capture_output=True,
                # skip_scripts=True,
                # sessionlogfile=self.sessionlogfile)
                # if isinstance(result, Exception) and not getcfg("dry_run"):
                # raise result
                # elif not result:
                # raise Error("\n".join(self.errors) or lang.getstr("error"))
                fd, gam_in_tiff = tempfile.mkstemp(".tif", "gam-in-", dir=cwd)
                stream = os.fdopen(fd, "wb")
                imfile.write_rgb_clut(stream, 65, file_format="TIFF")
                stream.close()

                # Convert RGB image from source to destination to get source
                # encoded within destination.
                gam_out_tiff = tempfile.mktemp(".tif", "gam-out-", dir=cwd)  # noqa: S306
                result = self.exec_cmd(
                    tools["cctiff"],
                    ["-p", gam_link_filename, gam_in_tiff, gam_out_tiff],
                    capture_output=True,
                    skip_scripts=True,
                    sessionlogfile=self.sessionlogfile,
                )
                if isinstance(result, Exception) and not getcfg("dry_run"):
                    raise result
                if not result:
                    raise Error(
                        "\n".join(self.errors)
                        or "{} {}".format(tools["cctiff"], lang.getstr("error"))
                    )

                # Create gamut surface from image
                # gam_filename = os.path.splitext(profile_src.filename)[0] + ".gam"
                # result = self.exec_cmd(tools["iccgamut"], ["-ir", "-pj",
                # profile_src.filename],
                # capture_output=True,
                # skip_scripts=True,
                # sessionlogfile=self.sessionlogfile)
                gam_filename = os.path.splitext(gam_out_tiff)[0] + ".gam"
                result = self.exec_cmd(
                    tools["tiffgamut"],
                    ["-ir", "-pj", profile_in.filename, gam_out_tiff],
                    capture_output=True,
                    skip_scripts=True,
                    sessionlogfile=self.sessionlogfile,
                )
                if isinstance(result, Exception) and not getcfg("dry_run"):
                    raise result
                if not result:
                    raise Error(
                        "\n".join(self.errors)
                        or "{} {}".format(tools["tiffgamut"], lang.getstr("error"))
                    )
            else:
                gam_filename = None

            # Now build the device link
            args = [
                "-v",
                "-qh",
                "-g" if use_b2a else "-G",
                f"-i{intent}",
                f"-r{size:d}",
                "-n",
            ]
            if gam_filename:
                # Use source gamut
                args.insert(3, gam_filename)
            if profile_abst:
                profile_abst.write(os.path.join(cwd, "abstract.icc"))
                args.extend(["-p", "abstract.icc"])
            if file_format == "madVR":
                args.append("-3m")
            elif file_format == "eeColor" and not TEST:
                args.append("-3e")
            elif file_format == "cube" and not TEST:
                args.append("-3c")
            args.append(f"-e{input_encoding}")
            args.append(f"-E{output_encoding}")
            args.append("-b")  # Use RGB->RGB forced black point hack
            if use_collink_bt1886 and trc_gamma_type in ("b", "B"):
                args.append(f"-I{trc_gamma_type}:{trc_output_offset}:{trc_gamma}")
            if apply_cal:
                # Apply the calibration when building our device link
                # i.e. use collink -a parameter (apply calibration curves
                # to link output and append linear)
                args.extend(["-a", os.path.basename(profile_out_cal_path)])
            if extra_args:
                args += extra_args

            # cLUT Input value tweaks to make Video encoded black land on
            # 65 res grid nodes, which should help 33 and 17 res cLUTs too
            def cLUT65_to_VidRGB(v):
                if size not in (17, 33, 65):
                    return v
                return colormath.cLUT65_to_VidRGB(v)

            def VidRGB_to_cLUT65(v):
                if size not in (17, 33, 65):
                    return v
                return colormath.VidRGB_to_cLUT65(v)

            logfiles = self.get_logfiles()

            xts = time()
            if use_xicclu:
                # Create device link using xicclu
                is_argyll_lut_format = file_format == "icc"

                def clipVidRGB(RGB, black_hack=True):
                    """Clip a value to the RGB Video range 16..235 RGB.

                    Clip the incoming value RGB[] in place.
                    Return a bit mask of the channels that have/would clip,
                    scale all non-black values to avoid positive clipping and
                    return the restoring scale factor (> 1.0) if this has occurred,
                    return the full value in the clip direction in full[],
                    and return the uncliped value in unclipped[].

                    """
                    clipmask = 0
                    scale = 1.0
                    full = [None] * 3
                    unclipped = list(RGB)

                    # Locate the channel with the largest value
                    mx = max(RGB)
                    # One channel positively clipping
                    if mx > 235.0 / 255.0:
                        scale = ((235.0 - 16.0) / 255.0) / (mx - (16.0 / 255.0))

                        # Scale all non-black value down towards black,
                        # to avoid clipping
                        for i, v in enumerate(RGB):
                            # Note if channel would clip in itself
                            if v > 235.0 / 255.0:
                                full[i] = 1.0
                                clipmask |= 1 << i
                            if v > 16.0 / 255.0:
                                RGB[i] = (v - 16.0 / 255.0) * scale + 16.0 / 255.0

                    # See if any values negatively clip
                    for i, v in enumerate(RGB):
                        cond = v <= 16.0 / 255.0 if black_hack else v < 16.0 / 255.0
                        if cond:
                            RGB[i] = 16.0 / 255.0
                            full[i] = 0.0
                            clipmask |= 1 << i

                    scale = 1.0 / scale

                    return clipmask, scale, full, unclipped, RGB

                logfiles.write("Generating input values...\n")
                clip = {}
                seen = {}  # Seen RGB input values
                seenkeys = {}
                RGB_src_in = []
                maxind = size - 1.0
                level_16 = VidRGB_to_cLUT65(16.0 / 255) * maxind
                level_235 = VidRGB_to_cLUT65(235.0 / 255) * maxind
                prevperc = 0
                cliphack = False  # Clip TV levels BtB/WtW in for full range out?
                for a in range(size):
                    for b in range(size):
                        for c in range(size):
                            if self.thread_abort:
                                raise Info(lang.getstr("aborted"))
                            abc = (a, b, c)
                            RGB = [v / maxind for v in abc]
                            if input_encoding in ("t", "T"):
                                # TV levels in
                                if (
                                    cliphack
                                    and output_encoding == "n"
                                    and (
                                        min(abc) < level_16
                                        or max(abc) > math.ceil(level_235)
                                    )
                                ):
                                    # Don't lookup out of range values
                                    continue
                                RGB = [cLUT65_to_VidRGB(v) for v in RGB]
                                clip[abc] = clipVidRGB(RGB)
                                if a == b == c and a in (
                                    math.ceil(level_16),
                                    math.ceil(level_235),
                                ):
                                    self.log(
                                        "Input RGB (0..255) {:f} {:f} {:f}".format(
                                            *[v * 255 for v in RGB]
                                        )
                                    )
                                # Convert 16..235 to 0..255 for xicclu
                                RGB = [
                                    colormath.convert_range(
                                        v, 16.0 / 255, 235.0 / 255, 0, 1
                                    )
                                    for v in RGB
                                ]
                            RGB = [min(max(v, 0), 1) * 255 for v in RGB]
                            seenkey = tuple(round(v * 257) for v in RGB)
                            seenkeys[abc] = seenkey
                            if seenkey in seen:
                                continue
                            seen[seenkey] = True
                            RGB_src_in.append(RGB)
                        perc = round(
                            ((a + 1) * (b + 1) * (c + 1)) / float(size**3) * 100
                        )
                        if perc > prevperc:
                            logfiles.write(f"\r{perc:0.0f}%")
                            prevperc = perc
                logfiles.write("\n")
                self.log("Skipped", size**3 - len(seen), "duplicate input values")
                # Forward lookup input RGB through source profile
                logfiles.write("Looking up input values through source profile...\n")
                XYZ_src_out = self.xicclu(
                    profile_in,
                    RGB_src_in,
                    intent[0],
                    pcs="x",
                    scale=255,
                    logfile=logfiles,
                )
                del RGB_src_in
                if intent == "aw":
                    XYZw = self.xicclu(profile_in, [[1, 1, 1]], intent[0], pcs="x")[0]
                    # Lookup scaled down white XYZ
                    logfiles.write("Looking for solution...\n")
                    for n in range(9):
                        XYZscaled = [
                            [v * (1 - (n * 2001 + i) / 20000.0) for v in XYZw]
                            for i in range(2001)
                        ]
                        RGBscaled = self.xicclu(
                            profile_out,
                            XYZscaled,
                            "a",
                            "b" if use_b2a else "if",
                            pcs="x",
                            get_clip=True,
                        )
                        # Find point at which it no longer clips
                        XYZwscaled = None
                        for i, RGBclip in enumerate(RGBscaled):
                            if self.thread_abort:
                                raise Info(lang.getstr("aborted"))
                            if RGBclip[3] is True or max(RGBclip[:3]) > 1:
                                # Clipped, skip
                                continue
                            # Found
                            XYZwscaled = XYZscaled[i]
                            logfiles.write(
                                f"Solution found at index {i:d} "
                                f"(step size {1 / 2000.0:f})\n"
                            )
                            logfiles.write(
                                "RGB white {:6.4f} {:6.4f} {:6.4f}\n".format(
                                    *RGBclip[:3]
                                )
                            )
                            logfiles.write(
                                "XYZ white {:6.4f} {:6.4f} {:6.4f}, "
                                "CCT {:.1f} K\n".format(
                                    *(XYZscaled[i] + [colormath.XYZ2CCT(*XYZwscaled)])
                                )
                            )
                            break
                        else:
                            if n == 8:
                                break
                        if XYZwscaled:
                            # Found solution
                            break
                    if not XYZwscaled:
                        raise Error(
                            f"No solution found in {n:d} iterations with {i:d} steps"
                        )
                    for XYZ in XYZ_src_out:
                        XYZ[:] = [v / XYZw[1] * XYZwscaled[1] for v in XYZ]
                    del RGBscaled
                # Inverse forward lookup source profile output XYZ through
                # destination profile
                num_cpus = cpu_count()
                num_workers = min(max(num_cpus, 1), size)
                if "A2B0" in profile_out.tags and not use_b2a:
                    if num_cpus > 2:
                        num_workers = int(num_workers * 0.75)
                    num_batches = size // 9
                else:
                    if num_cpus > 2:
                        num_workers = 2
                    num_batches = 1
                direction = "backward" if use_b2a else "inverse forward"
                logfiles.write(
                    f"Creating device link from {direction} "
                    f"lookup ({num_workers:d} workers)...\n"
                )
                RGB_dst_out = []
                for slices in pool_slice(
                    _xicclu_mp,
                    XYZ_src_out,
                    (profile_out.filename, intent[0], "b" if use_b2a else "if"),
                    {
                        "pcs": "x",
                        "use_cam_clipping": True,
                        "abortmessage": lang.getstr("aborted"),
                    },
                    num_workers,
                    self.thread_abort,
                    logfiles,
                    num_batches=num_batches,
                ):
                    RGB_dst_out.extend(slices)
                del XYZ_src_out
                logfiles.write("\n")
                logfiles.write("Filling cLUT...\n")
                profile_link = ICCProfile()
                profile_link.profileClass = b"link"
                profile_link.connectionColorSpace = b"RGB"
                profile_link.setDescription(name)
                profile_link.setCopyright(getcfg("copyright"))
                profile_link.tags.pseq = ProfileSequenceDescType(profile=profile_link)
                profile_link.tags.pseq.add(profile_in)
                profile_link.tags.pseq.add(profile_out)
                profile_link.tags.A2B0 = A2B0 = LUT16Type(None, "A2B0", profile_link)
                A2B0.matrix = colormath.Matrix3x3([[1, 0, 0], [0, 1, 0], [0, 0, 1]])
                if input_encoding in ("t", "T"):
                    A2B0.input = [[]] * 3
                    for i in range(2048):
                        A2B0.input[0].append(VidRGB_to_cLUT65(i / 2047.0) * 65535)
                else:
                    A2B0.input = [[0, 65535]] * 3
                A2B0.output = [[0, 65535]] * 3
                A2B0.clut = []
                clut = {}
                n = 0
                for a in range(size):
                    for b in range(size):
                        for c in range(size):
                            abc = (a, b, c)
                            if (
                                cliphack
                                and input_encoding in ("t", "T")
                                and output_encoding == "n"
                                and (
                                    min(abc) < level_16
                                    or max(abc) > math.ceil(level_235)
                                )
                            ):
                                # TV levels in, no value from lookup, full
                                # range out
                                continue
                            seenkey = seenkeys[abc]
                            if seenkey in seen and seen[seenkey] is not True:
                                RGB = seen[seenkey]
                            else:
                                if input_encoding in ("t", "T"):
                                    cond = min(abc) <= level_16 and min(abc) == max(abc)
                                else:
                                    cond = max(abc) == 0
                                if cond:
                                    # Black hack
                                    self.log(
                                        "Black hack - forcing output RGB "
                                        "{:0.0f} {:0.0f} {:0.0f}".format(
                                            *[
                                                cLUT65_to_VidRGB(v / maxind) * 255
                                                for v in abc
                                            ]
                                        )
                                    )
                                    RGB = [0] * 3
                                else:
                                    RGB = RGB_dst_out[n]
                                seen[seenkey] = RGB
                                n += 1
                            clut[abc] = RGB
                del seen
                del seenkeys
                del RGB_dst_out
                preserve_sync = getcfg("3dlut.preserve_sync")
                prevperc = 0
                for a in range(size):
                    for b in range(size):
                        A2B0.clut.append([])
                        for c in range(size):
                            abc = (a, b, c)
                            if (
                                cliphack
                                and input_encoding in ("t", "T")
                                and output_encoding == "n"
                                and (
                                    min(abc) < level_16
                                    or max(abc) > math.ceil(level_235)
                                )
                            ):
                                # TV levels in, no value from lookup, full
                                # range out
                                key = tuple(
                                    min(
                                        max(v, math.ceil(level_16)),
                                        math.ceil(level_235),
                                    )
                                    for v in abc
                                )
                                RGB = clut[key]
                            else:
                                # Got value from lookup
                                RGB = clut[abc]
                                del clut[abc]
                                if output_encoding == "t":
                                    # TV levels out
                                    # Convert 0..255 to 16..235
                                    RGB = [
                                        colormath.convert_range(
                                            v, 0, 1, 16.0 / 255, 235.0 / 255
                                        )
                                        for v in RGB
                                    ]

                                    if input_encoding in ("t", "T"):
                                        # TV levels in, scale/extrapolate clip
                                        clipmask, scale, full, uci, cin = clip[abc]
                                        del clip[abc]
                                        for j, v in enumerate(RGB):
                                            if not clipmask:
                                                RGB[j] = v
                                                continue
                                            if (
                                                input_encoding != "T"
                                                and scale > 1
                                                and v > 16.0 / 255.0
                                            ):
                                                # We got +ve clipping
                                                # Re-scale all non-black values
                                                v = (
                                                    v - 16.0 / 255.0
                                                ) * scale + 16.0 / 255.0

                                            # Deal with -ve clipping and sync
                                            if clipmask & (1 << j):
                                                if full[j] == 0.0:
                                                    # Only extrapolate in black
                                                    # direction
                                                    ifull = (
                                                        1.0 - full[j]
                                                    )  # Opposite limit to full

                                                    # Do simple extrapolation
                                                    # (Not perfect though)
                                                    v = ifull + (v - ifull) * (
                                                        uci[j] - ifull
                                                    ) / (cin[j] - ifull)

                                                # Clip or pass sync through
                                                if (
                                                    v < 0.0
                                                    or v > 1.0
                                                    or (
                                                        preserve_sync
                                                        and abs(uci[j] - full[j]) < 1e-6
                                                    )
                                                ):
                                                    v = full[j]

                                            RGB[j] = v

                            RGB = [min(max(v, 0), 1) * 65535 for v in RGB]
                            A2B0.clut[-1].append(RGB)
                        perc = round(len(A2B0.clut) / float(size**2) * 100)
                        if perc > prevperc:
                            logfiles.write(f"\r{perc:0.0f}%")
                            prevperc = perc
                logfiles.write("\n")
                profile_link.write(link_filename)
                self.log("Finished creating device link in", time() - xts, "seconds")
                result = True
                del clip
                del clut
                del A2B0
            else:
                # Create device link (and 3D LUT, if applicable) using collink
                is_argyll_lut_format = file_format in ("madVR", "icc") or (
                    file_format in ("eeColor", "cube") and not TEST
                )
                result = self.exec_cmd(
                    collink,
                    [*args, profile_in_basename, profile_out_basename, link_filename],
                    capture_output=True,
                    skip_scripts=True,
                )
                if result and not isinstance(result, Exception):
                    self.log("Finished creating 3D LUT in", time() - xts, "seconds")

            if (
                result
                and not isinstance(result, Exception)
                and save_link_icc
                and os.path.isfile(link_filename)
            ):
                profile_link = ICCProfile(link_filename)
                profile_link.setDescription(name)
                profile_link.setCopyright(getcfg("copyright"))
                if manufacturer:
                    profile_link.setDeviceManufacturerDescription(manufacturer)
                if model:
                    profile_link.setDeviceModelDescription(model)
                profile_link.device["manufacturer"] = device_manufacturer
                profile_link.device["model"] = device_model
                if mmod:
                    profile_link.tags.mmod = mmod
                profile_link.tags.meta = DictType()
                profile_link.tags.meta.update(
                    [
                        ("CMF_product", APPNAME),
                        ("CMF_binary", APPNAME),
                        ("CMF_version", VERSION_STRING),
                        (
                            "collink.args",
                            sp.list2cmdline(
                                [
                                    *args,
                                    profile_in_basename,
                                    profile_out_basename,
                                    link_basename,
                                ]
                            ),
                        ),
                        ("collink.version", collink_version_string),
                        ("encoding.input", input_encoding),
                        ("encoding.output", output_encoding),
                    ]
                )
                profile_link.calculate_id()
                profile_link.write(f"{filename}{PROFILE_EXT}")
                profile_link.tags.A2B0.clut_writepng(f"{filename}.A2B0.CLUT.png")
                del profile_link

                if use_xicclu and file_format == "madVR":
                    # We need to up-interpolate the device link ourself
                    # Call this in a separate process so I/O congestion
                    # doesn't interfere with UI updates and audio
                    # madvr.icc_device_link_to_madvr(link_filename,
                    # rgb_space=profile_in.get_rgb_space(),
                    # hdr=smpte2084 + hdr_display,
                    # logfile=logfiles,
                    # convert_video_rgb_to_clut65=True)
                    interp_args = []
                    if os.path.basename(EXE).lower().startswith("python"):
                        if os.path.basename(EXE).lower().startswith("pythonw"):
                            cmd = os.path.join(
                                EXEDIR, "python" + os.path.basename(EXE)[7:]
                            )
                        else:
                            cmd = EXE
                        py = os.path.normpath(
                            os.path.join(
                                PYDIR, "..", f"{APPNAME}-eeColor-to-madVR-converter.py"
                            )
                        )
                        if os.path.exists(py):
                            # Running from source
                            # Need to run unbuffered so we can grab
                            # progress
                            interp_args.append("-u")
                            interp_args.append(py)
                        else:
                            # Regular install
                            # Need to run unbuffered so we can grab
                            # progress
                            interp_args.append("-u")
                            if sys.platform in ("win32", "darwin"):
                                interp_args.append(
                                    get_data_path(
                                        os.path.join(
                                            "scripts",
                                            f"{APPNAME.lower()}-eecolor-to-madvr-converter",
                                        )
                                    )
                                )
                            else:
                                # Linux
                                interp_args.append(
                                    which(
                                        f"{APPNAME.lower()}-eecolor-to-madvr-converter"
                                    )
                                )
                    else:
                        cmd = os.path.join(
                            PYDIR, f"{APPNAME}-eeColor-to-madVR-converter{EXE_EXT}"
                        )
                    if in_colors:
                        interp_args.append(
                            "--colorspace={}".format(
                                ",".join([str(v) for v in in_colors])
                            )
                        )
                    interp_args.append(f"--hdr={smpte2084 + hdr_display:0.0f}")
                    interp_args.append("--convert-video-rgb-to-clut65")
                    interp_args.append("--append-linear-cal")
                    interp_args.append("--batch")
                    interp_args.append(link_filename)
                    result = self.exec_cmd(
                        cmd,
                        interp_args,
                        capture_output=True,
                        skip_scripts=True,
                        stream_output=True,
                    )
                    if DEBUG:
                        h3d = madvr.H3DLUT(os.path.join(cwd, name + ".3dlut"))
                        h3d.write_devicelink(filename + ".3dlut" + PROFILE_EXT)

            if result and not isinstance(result, Exception):
                if file_format == "madVR" and is_argyll_lut_format:
                    # We need to update Input_Primaries, otherwise the
                    # madVR 3D LUT won't work correctly! (collink fills
                    # Input_Primaries from a lookup through the input
                    # profile, which won't work correctly if the input
                    # profile is cLUT-based. Also, we want to use a D65
                    # white as madVR can only deal correctly with D65
                    h3d = madvr.H3DLUT(os.path.join(cwd, name + ".3dlut"))
                    input_primaries = h3d.parametersData.get("Input_Primaries")
                    if input_primaries:
                        if in_colors:
                            h3d.parametersData["Input_Primaries"] = in_colors
                        if smpte2084:
                            h3d.parametersData["Input_Transfer_Function"] = "PQ"
                            if hdr_display:
                                h3d.parametersData["Output_Transfer_Function"] = "PQ"
                        h3d.write()
                    else:
                        raise Error("madVR 3D LUT doesn't contain Input_Primaries")

                if hdr or not use_collink_bt1886 or XYZwp:
                    if not hdr and XYZwp != profile_in_wtpt_XYZ:
                        # Update profile description
                        profile_in.setDescription(
                            "{} {}x {}y".format(
                                profile_in.getDescription(),
                                *[
                                    stripzeros(f"{v:.4f}")
                                    for v in colormath.XYZ2xyY(*XYZwp)[:2]
                                ],
                            )
                        )
                    # Save source profile
                    in_name, in_ext = os.path.splitext(profile_in_basename)
                    profile_in.filename = os.path.join(
                        os.path.dirname(path),
                        self.lut3d_get_filename(profile_in_basename, False, False)
                        + in_ext,
                    )
                    profile_in.write()
                    if isinstance(profile_in.tags.get("A2B0"), LUT16Type):
                        # Write diagnostic PNG
                        profile_in.tags.A2B0.clut_writepng(
                            "{}.A2B0.CLUT.png".format(  # noqa: UP032
                                os.path.splitext(profile_in.filename)[0]
                            )
                        )
                    if isinstance(profile_in.tags.get("DBG0"), LUT16Type):
                        # HDR RGB
                        profile_in.tags.DBG0.clut_writepng(
                            "{}.DBG0.CLUT.png".format(  # noqa: UP032
                                os.path.splitext(profile_in.filename)[0]
                            )
                        )
                    if isinstance(profile_in.tags.get("DBG1"), LUT16Type):
                        # Display RGB
                        profile_in.tags.DBG1.clut_writepng(
                            "{}.DBG1.CLUT.png".format(  # noqa: UP032
                                os.path.splitext(profile_in.filename)[0]
                            )
                        )
                    if isinstance(profile_in.tags.get("DBG2"), LUT16Type):
                        # Display XYZ
                        profile_in.tags.DBG2.clut_writepng(
                            "{}.DBG2.CLUT.png".format(  # noqa: UP032
                                os.path.splitext(profile_in.filename)[0]
                            )
                        )

            if is_argyll_lut_format or (use_xicclu and file_format == "madVR"):
                # Collink has already written the 3DLUT for us,
                # or we have written the madVR 3D LUT
                if file_format == "cube":
                    if maxval is None:
                        maxval = 1.0
                    # Strip any leading whitespace from each line (although
                    # leading/trailing spaces are allowed according to the spec).
                    # Also, Argyll does not write (optional) DOMAIN_MIN/MAX
                    # keywords. Add them after the fact.
                    cube_filename = os.path.join(cwd, f"{name}.cube")
                    if os.path.isfile(cube_filename):
                        add_domain = True
                        cube_data = []
                        with open(cube_filename, "rb") as cube_file:
                            for line in cube_file:
                                # Strip any leading whitespace
                                line = line.lstrip()
                                if line.startswith(b"DOMAIN_"):
                                    # Account for the possibility that a
                                    # future Argyll version might write
                                    # DOMAIN_MIN/MAX keywords.
                                    add_domain = False
                                elif line.startswith(b"0.") and add_domain:
                                    # 1st cube data entry marks end of keywords.
                                    # Add DOMAIN_MIN/MAX keywords
                                    cube_data.append(b"DOMAIN_MIN 0.0 0.0 0.0\n")
                                    fp_offset = str(maxval).find(".")
                                    domain_max = b"DOMAIN_MAX %s %s %s\n" % (
                                        (b"%%.%if" % len(str(maxval)[fp_offset + 1 :]),)
                                        * 3
                                    )
                                    cube_data.append(domain_max % ((maxval,) * 3))
                                    cube_data.append(b"\n")
                                    add_domain = False
                                cube_data.append(line)
                        # Write updated cube
                        with open(cube_filename, "wb") as cube_file:
                            cube_file.write(b"".join(cube_data))
                result2 = self.wrapup(
                    not isinstance(result, UnloggedInfo) and result,
                    dst_path=path,
                    ext_filter=[".3dlut", ".cube", ".log", ".png", ".txt", ".wrl"],
                )
                if not result:
                    result = UnloggedError(lang.getstr("aborted"))
                if isinstance(result2, Exception):
                    if isinstance(result, Exception):
                        result = Error(f"{result}\n\n{result2}")
                    else:
                        result = result2
                if not isinstance(result, Exception):
                    return

            if isinstance(result, Exception):
                raise result
            if not result:
                raise UnloggedError(lang.getstr("aborted"))

        # We have to create the 3DLUT ourselves
        logfiles.write(f"Generating {file_format} 3D LUT...\n")

        # Create input RGB values
        RGB_oin = []
        RGB_in = []
        RGB_indexes = []
        seen = {}
        if file_format == "eeColor":
            # Fixed size
            size = 65
        elif file_format == "ReShade":
            file_format = "png"
        if file_format == "3dl":
            if maxval is None:
                maxval = 1023
            if output_bits is None:
                output_bits = math.log(maxval + 1) / math.log(2)
            if input_bits is None:
                input_bits = output_bits

            # Note: We only round up for the input values, output values
            # are rounded to nearest integer
            def quantizer(v):
                return math.ceil(v * (2**input_bits - 1))

            scale = quantizer(1.0)
        else:

            def quantizer(v):
                return v

            scale = 1.0
        step = 1.0 / (size - 1)
        RGB_triplet = [0.0, 0.0, 0.0]
        RGB_index = [0, 0, 0]
        # Set the fastest and slowest changing columns, from right to left
        if file_format in ("3dl", "mga", "spi3d") or (
            file_format == "png" and getcfg("3dlut.image.order") == "bgr"
        ):
            columns = (0, 1, 2)
        elif file_format == "eeColor":
            columns = (2, 0, 1)
        else:
            columns = (2, 1, 0)
        for i in range(size):
            # Red
            if file_format == "eeColor" and not EECOLOR65 and i == size - 1:
                # Last cLUT entry is fixed to 1.0 for eeColor and unchangeable
                continue
            RGB_triplet[columns[0]] = quantizer(step * i)
            RGB_index[columns[0]] = i
            for j in range(size):
                # Green
                if file_format == "eeColor" and not EECOLOR65 and j == size - 1:
                    # Last cLUT entry is fixed to 1.0 for eeColor and unchangeable
                    continue
                RGB_triplet[columns[1]] = quantizer(step * j)
                RGB_index[columns[1]] = j
                for k in range(size):
                    # Blue
                    if self.thread_abort:
                        raise Info(lang.getstr("aborted"))
                    if file_format == "eeColor" and not EECOLOR65 and k == size - 1:
                        # Last cLUT entry is fixed to 1.0 for eeColor and unchangeable
                        continue
                    RGB_triplet[columns[2]] = quantizer(step * k)
                    RGB_oin.append(list(RGB_triplet))
                    RGB_copy = list(RGB_triplet)
                    if file_format == "eeColor":
                        for l in range(3):
                            RGB_copy[l] = eeColor_to_VidRGB(RGB_copy[l])
                            if input_encoding in ("t", "T"):
                                RGB_copy[l] = VidRGB_to_cLUT65(RGB_copy[l])
                    RGB_index[columns[2]] = k
                    RGB_in.append(RGB_copy)
                    RGB_indexes.append(list(RGB_index))

        # Lookup RGB -> RGB values through devicelink profile using icclu
        RGB_out = self.xicclu(
            link_filename, RGB_in, scale=scale, use_icclu=True, logfile=logfiles
        )

        if file_format == "eeColor" and output_encoding == "n":
            RGBw = self.xicclu(link_filename, [[1, 1, 1]], use_icclu=True)[0]

        # Remove temporary files, move log file
        result2 = self.wrapup(dst_path=path, ext_filter=[".log"])

        if isinstance(result, Exception):
            raise result

        valsep = " "
        if file_format not in ("dcl", "png"):
            lut = [[f"# Created with {APPNAME} {VERSION_STRING}"]]
            linesep = "\n"
        if file_format in ("3dl", "dcl"):
            maxval = math.pow(2, output_bits) - 1
            if file_format == "3dl":
                lut.append([f"# INPUT RANGE: {input_bits:d}"])
                lut.append([f"# OUTPUT RANGE: {output_bits:d}"])
                lut.append([])
                for i in range(size):
                    lut[-1].append(f"{quantizer(i * step):d}")
            else:
                # dcl
                lut = [["# DeviceControl-LG 3D"]]
                linesep = "\r\n"
            for RGB_triplet in RGB_out:
                lut.append([])
                for component in (0, 1, 2):
                    lut[-1].append(
                        f"{round(RGB_triplet[component] / scale * maxval):d}"
                    )
        elif file_format == "cube":
            if maxval is None:
                maxval = 1.0
            lut.append([f"LUT_3D_SIZE {size:d}"])
            lut.append(["DOMAIN_MIN 0.0 0.0 0.0"])
            fp_offset = str(maxval).find(".")
            domain_max = "DOMAIN_MAX {} {} {}".format(
                *((f"{{:.{len(str(maxval)[fp_offset + 1 :]):d}f}}",) * 3)
            )
            lut.append([domain_max.format(*((maxval,) * 3))])
            lut.append([])
            for RGB_triplet in RGB_out:
                lut.append([])
                for component in (0, 1, 2):
                    lut[-1].append(f"{RGB_triplet[component] * maxval:.6f}")
        elif file_format == "spi3d":
            if maxval is None:
                maxval = 1.0
            lut = [["SPILUT 1.0"]]
            lut.append(["3 3"])
            lut.append(["{:d} {:d} {:d}".format(*([size] * 3))])
            for i, RGB_triplet in enumerate(RGB_out):
                lut.append([str(index) for index in RGB_indexes[i]])
                for component in (0, 1, 2):
                    lut[-1].append(f"{RGB_triplet[component] * maxval:.6f}")
        elif file_format == "eeColor":
            if maxval is None:
                maxval = 1.0
            lut = []
            for i, RGB_triplet in enumerate(RGB_out):
                lut.append([f"{component * maxval:.6f}" for component in RGB_oin[i]])
                for component in (0, 1, 2):
                    v = RGB_triplet[component] * maxval
                    if output_encoding == "n":
                        # For eeColor and full range RGB, make sure that the cLUT
                        # output maps to 1.0
                        # The output curve will correct this
                        v /= RGBw[component]
                        v = min(v, 1)
                    v = VidRGB_to_eeColor(v)
                    lut[-1].append(f"{v:.6f}")
            linesep = "\r\n"
        elif file_format == "mga":
            lut = [
                ["#HEADER"],
                [f"#filename: {os.path.basename(path)}"],
                ["#type: 3D cube file"],
                ["#format: 1.00"],
                ["#created: {}".format(strftime("%d %B %Y"))],
                [f"#owner: {getpass.getuser()}"],
                [f"#title: {os.path.splitext(os.path.basename(path))[0]}"],
                ["#END"],
            ]
            lut.append([])
            lut.append(["channel 3d"])
            lut.append([f"in {size**3:d}"])
            maxval = 2**output_bits - 1
            lut.append([f"out {maxval + 1:d}"])
            lut.append([""])
            lut.append(["format lut"])
            lut.append([""])
            lut.append(["values\tred\tgreen\tblue"])
            for i, RGB_triplet in enumerate(RGB_out):
                lut.append([f"{i:d}"])
                for component in (0, 1, 2):
                    lut[-1].append(f"{round(RGB_triplet[component] * maxval)}")
            valsep = "\t"
        elif file_format == "png":
            lut = [[]]
            if output_bits > 8:
                # PNG only supports 8 and 16 bit
                output_bits = 16
            maxval = 2**output_bits - 1
            for RGB_triplet in RGB_out:
                if len(lut[-1]) == size:
                    # Append new scanline
                    lut.append([])
                lut[-1].append([round(v * maxval) for v in RGB_triplet])
            # Current layout is vertical
            if getcfg("3dlut.image.layout") == "h":
                # Change layout to horizontal
                lutv = lut
                lut = [[]]
                for i in range(size):
                    if len(lut[-1]) == size**2:
                        # Append new scanline
                        lut.append([])
                    for j in range(size):
                        lut[-1].extend(lutv[i + size * j])

        if file_format != "png":
            lut.append([])
            for i, line in enumerate(lut):
                lut[i] = valsep.join(line)
            result = linesep.join(lut)

        # Write 3DLUT
        with open(path, "wb") as lut_file:
            if file_format != "png":
                lut_file.write(result.encode())
            else:
                im = imfile.Image(lut, output_bits)
                im.write(lut_file)

        if file_format == "eeColor":
            # Write eeColor 1D LUTs
            for i, color in enumerate(["red", "green", "blue"]):
                for count, inout in [(1024, "first"), (8192, "second")]:
                    with open(f"{filename}-{inout}1d{color}.txt", "wb") as lut1d:
                        for j in range(count):
                            v = j / (count - 1.0)
                            if inout == "second" and output_encoding == "n":
                                # For eeColor and Full range RGB, unmap the
                                # cLUT output maps from 1.0
                                v *= RGBw[i]
                            n_v = f"{v:.6f}\n"
                            lut1d.write(n_v.encode())

        if isinstance(result2, Exception):
            raise result2

    def install_3dlut(
        self,
        path,
        filename=None,
        *,
        prisma_connection: http.client.HTTPConnection | None = None,
    ):
        """Install 3D LUT from file.

        Args:
            path (str): Path to the 3D LUT file.
            filename (str, optional): Destination filename for Prisma uploads.
            prisma_connection: The connection checked for this Qt Prisma upload.
                Without one, Prisma opens a fresh connection before uploading.

        Returns:
            Info | Exception: The outcome to display to the user.
        """
        if prisma_connection is None and getcfg("3dlut.format") == "madVR" and madvr:
            # Install (load) 3D LUT using madTPG
            print(path)
            hdr_to_sdr = not getcfg("3dlut.hdr_display")
            # Get parameters from actual 3D LUT file
            h3dlut = madvr.H3DLUT(path)
            xy = h3dlut.parametersData.get("Input_Primaries", [])
            smpte2084 = h3dlut.parametersData.get("Input_Transfer_Function") == "PQ"
            if len(xy) < 6:
                # Should never happen
                return Error("madVR 3D LUT doesn't contain Input_Primaries")
            slot, rgb_space_name = h3dlut.source_colorspace
            if slot is not None:
                print("Input primaries match", rgb_space_name)
            else:
                return Error(
                    lang.getstr(
                        "3dlut.madvr.colorspace.unsupported",
                        [rgb_space_name or lang.getstr("unknown"), *xy[:6]],
                    )
                )
            args = [path, True, slot]
            if smpte2084:
                methodname = "load_hdr_3dlut_file"
                args.append(hdr_to_sdr)
                lut3d_section = "HDR"
                if hdr_to_sdr:
                    lut3d_section += " to SDR"
            else:
                methodname = "load_3dlut_file"
                lut3d_section = "calibration"
            print(
                "Installing madVR 3D LUT for "
                f"{lut3d_section} slot {slot:d} ({rgb_space_name})..."
            )
            try:
                # Connect & load 3D LUT
                if self.madtpg_connect() and getattr(self.madtpg, methodname)(*args):
                    raise Info(lang.getstr("3dlut.install.success"))
                raise Error(lang.getstr("3dlut.install.failure"))
            except Exception as exception:
                return exception
        elif config.get_display_name(None, True) == "Prisma":
            try:
                if not self.patterngenerator:
                    self.setup_patterngenerator()
                client = self.patterngenerator
                with client.lut_upload_connection(
                    prisma_connection, owner=self._prisma_upload_owner(client)
                ):
                    self._install_prisma_3dlut(
                        client,
                        path,
                        filename,
                        retry_closed_connection=prisma_connection is not None,
                    )
            except Exception as exception:
                return exception
            return Info(lang.getstr("3dlut.install.success"))
        else:
            return Error(lang.getstr("3dlut.install.unsupported"))

    @contextlib.contextmanager
    def _prisma_upload_owner(self, client):
        """Reserve the Prisma registry entry for the upload transaction."""
        with self._prisma_owner_lock:
            if self.patterngenerator is not client:
                raise http.client.NotConnected("The Prisma upload client changed")
            yield

    def _install_prisma_3dlut(self, client, path, filename, *, retry_closed_connection):
        """Upload the LUT and assign it to the selected Prisma preset."""
        # Check preset. If it has a custom LUT assigned, we delete the
        # currently assigned LUT before uploading, unless its filename
        # is the same as the LUT to be uploaded, in which case it will
        # be simply overwritten, and unless the custom LUT is still
        # assigned to another preset as well.
        presetname = getcfg("patterngenerator.prisma.preset")
        if False:
            # NEVER?
            # Check all presets for currently assigned LUT
            # Check the preset we're going to use for the upload last
            presetnames = [
                name
                for name in config.VALID_VALUES["patterngenerator.prisma.preset"]
                if name != presetname
            ]
        else:
            # Check only the preset we're going to use for the upload
            presetnames = []
        presetnames.append(presetname)
        assigned_luts = {}
        for presetname in presetnames:
            self.log("Loading Prisma preset", presetname)
            preset = client.load_preset(
                presetname, retry_closed_connection=retry_closed_connection
            )
            assigned_lut = preset["v"].get("cube", "")
            if assigned_lut not in assigned_luts:
                assigned_luts[assigned_lut] = 0
            assigned_luts[assigned_lut] += 1
        # Only remove the currently assigned custom LUT if it's not
        # assigned to another preset
        if assigned_lut.lower().endswith(".3dl") and assigned_luts[assigned_lut] == 1:
            remove = preset["v"]["cube"]
        else:
            remove = False
        # Check total size of installed 3D LUTs. The Prisma has 1 MB of
        # custom LUT storage, which is enough for 15 67 KB LUTs.
        maxsize = 1024 * 67 * 15
        installed = client.get_installed_3dluts()
        rawlen = len(installed["raw"])
        size = 0
        numinstalled = 0
        for table in installed["v"]["tables"]:
            if table.get("n") != remove:
                size += table.get("s", 0)
                numinstalled += 1
            else:
                rawlen -= len(
                    '{{"n":"{}", "s":{:d}}},'.format(table["n"], table.get("s", 0))
                )
        filesize = os.stat(path).st_size
        size_exceeded = size + filesize > maxsize
        # NOTE that the total number of 3D LUT slots seems to be limited
        # to 32, which includes built-in LUTs.
        maxluts = 32
        luts_exceeded = numinstalled >= maxluts
        if size_exceeded or luts_exceeded:
            if size_exceeded:
                missing = size + filesize - maxsize
            elif luts_exceeded:
                missing = filesize * (numinstalled + 1 - maxluts)
            else:
                missing = size + filesize - 1024 * 67 * 2
            raise Error(
                lang.getstr(
                    "3dlut.holder.out_of_memory",
                    (
                        getcfg("patterngenerator.prisma.host"),
                        round(missing / 1024.0),
                        getcfg("patterngenerator.prisma.host"),
                        "Prisma",
                    ),
                )
            )
        if remove and remove != filename:
            self.log("Removing currently assigned LUT", remove)
            client.remove_3dlut(remove)
        self.log("Uploading LUT", path, "as", filename)
        client.load_3dlut_file(path, filename)
        self.log("Setting LUT", filename)
        client.set_3dlut(filename)
        self.log("Setting PrismaVue to zero")
        client.set_prismavue(0)
