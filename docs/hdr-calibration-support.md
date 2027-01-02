HDR Calibration and Profiling Support
=====================================

> [!NOTE]
> This is a research document, not a plan or a promise. DisplayCAL can't calibrate or
> profile a display in HDR mode today, and nobody has committed to a design or a
> release. The findings come from reading code and documentation on 2026-12-30, nothing
> here was tested on an HDR display.

It answers one question: what would DisplayCAL need to calibrate and profile a display
in HDR mode? The question came up in
[discussion #1287](https://github.com/eoyilmaz/displaycal-py3/discussions/1287), and
earlier in [#496](https://github.com/eoyilmaz/displaycal-py3/issues/496) and
[#636](https://github.com/eoyilmaz/displaycal-py3/issues/636).

Summary
-------

* Windows 11 is the most practical first target. Windows has a documented way to apply an
  HDR correction, the `MHC2` ICC tag.
* ArgyllCMS 3.5.0 has no HDR calibration support that we could find. It can still take the
  readings, but DisplayCAL would have to calculate the correction itself.
* DisplayCAL already has some of the parts: PQ maths, HDR mode detection, Advanced Color
  profile association, and a way to show HDR patches through an external tool.
* Linux depends on the desktop environment, and macOS has not been researched.

Terms
-----

| Term | Meaning |
|---|---|
| PQ, SMPTE ST 2084 | The HDR transfer function. It encodes absolute luminance up to 10,000 cd/m² |
| Advanced Color | Microsoft's name for the Windows modes with system color management: HDR and Auto Color Management (ACM) |
| `vcgt` | The ICC tag that holds the video card gamma table used by SDR calibration |
| `MHC2` | A private ICC tag that holds the correction Windows applies in the display pipeline |
| Roll-off | The gradual compression of highlights near the display's peak luminance |

What DisplayCAL has today
-------------------------

* **HDR 3D LUTs.** PQ 3D LUTs, with a hard clip or a roll-off, can be created for video
  playback and grading, for example with madVR or DaVinci Resolve. They don't affect the
  Windows desktop.
* **PQ and tone mapping code**, used for those 3D LUTs and for synthetic profiles:
  `src/displaycal/color/colormath.py`, `src/displaycal/icc_profile/synthetic.py`,
  `src/displaycal/icc_profile/tonemap.py` and `src/displaycal/icc_profile/tags/curve.py`.
* **HDR mode detection on Windows:** `get_advanced_color_state()` in
  `src/displaycal/system/windows/util.py`.
* **Advanced Color profile association on Windows:** `src/displaycal/system/windows/mscms.py` and
  `src/displaycal/system/windows/mscms_wrapper.py`
  ([#1153](https://github.com/eoyilmaz/displaycal-py3/pull/1153),
  [#1204](https://github.com/eoyilmaz/displaycal-py3/pull/1204)). This decides which
  profile is assigned in HDR mode, it doesn't measure or create one.
* **A route for HDR patches.** [dogegen](https://github.com/ledoge/dogegen) (Windows,
  GPL-3.0) shows 10-bit PQ / BT.2020 patches. Its `resolve_hdr` command uses the Resolve
  protocol, and its documentation says to use it with DisplayCAL's "Resolve" display
  option.

What ArgyllCMS supports
-----------------------

Based on the ArgyllCMS 3.5.0 documentation and a search of its source code:

* `dispcal` has no PQ or HLG target. It supports gamma, L\*, sRGB, Rec. 709, SMPTE 240M
  and BT.1886.
* No HDR or PQ output mode is documented for the patch window of `dispcal` or `dispread`.
* `MHC2`, scRGB and HLG are not mentioned. The only Advanced Color reference found is a
  code comment saying that a Windows API doesn't support those profiles.
* HDR appears in a few `dispread` options, such as `-h`, which scales the patches of its
  drift and refresh calibrations.

`spotread` and `dispread` could still provide the readings, while another program shows
the patches. #496 was closed as an ArgyllCMS matter, but that only holds for the
calibration maths and the patch window.

Clear HDR support in ArgyllCMS would be a much firmer base than our own calibration loop,
so its status should be checked again before any work starts.

How Windows applies an HDR correction
-------------------------------------

Microsoft documents the pipeline and the tag layout in
[Windows hardware display color calibration pipeline](https://learn.microsoft.com/en-us/windows/win32/wcs/display-calibration-mhc).
The steps are:

1. The driver linearizes the source.
2. A color matrix is applied. The driver converts to XYZ, applies the 3x3 matrix from the
   profile, and converts to the display's RGB.
3. The driver encodes the result for the display, with PQ in HDR mode.
4. The per-channel 1D LUTs from the profile are applied to the encoded signal.

The gamma ramp, and so `vcgt`, has undefined behavior in HDR mode.

### The `MHC2` tag

Offsets are relative to the start of the tag data. Fractional values are `s15Fixed16`.

| Bytes | Field |
|---|---|
| 0-3 | `MHC2` signature |
| 4-7 | Reserved, 0 |
| 8-11 | Number of 1D LUT entries, up to 4096, 0 for identity |
| 12-15 | Minimum luminance in cd/m² |
| 16-19 | Peak luminance in cd/m² |
| 20-23 | Offset to the matrix, 0 for identity |
| 24-35 | Offsets to the red, green and blue 1D LUTs |

* The matrix is 3x4, stored row by row, and the fourth column is ignored. It must only hold
  the XYZ to XYZ adjustment.
* Each LUT starts with an `sf32` signature and 4 reserved bytes, followed by values from
  0.0 to 1.0.
* The profile also needs the primaries, the white point and the `lumi` tag, which holds the
  maximum full-frame luminance.
* A profile with only the luminance and gamut data, and no matrix or LUT, is valid. It gives
  HDR applications better information about the display.

### Requirements

* Windows 10 version 2004 or later.
* A WDDM 2.6 driver, or WDDM 3.0 for some vendors.
* Microsoft lists AMD RX 400/500, Intel 10th generation (Ice Lake) and NVIDIA GTX 10xx as
  the oldest supported GPU families, with some exceptions.

The association functions DisplayCAL uses for the Advanced Color list are missing on older
Windows versions, including Windows 10
([#1119](https://github.com/eoyilmaz/displaycal-py3/issues/1119)). An HDR profile would need
another way to be assigned there.

### Limits

* A matrix and three curves can't correct non-linear color errors the way a 3D LUT can.
* Not all hardware supports the full LUT size or precision.
* The [dantmnf/MHC2](https://github.com/dantmnf/MHC2) project reports cursor and
  composition bugs on NVIDIA and AMD, and poor 8-bit LUT quality on Intel.

What is missing
---------------

1. **A calibration loop for HDR.** It would find the real peak and black level, correct the
   grey balance and the PQ tracking with a roll-off near the peak, and fit the matrix.
2. **Reading and writing the `MHC2` tag** in `src/displaycal/icc_profile/tags`.
3. **HDR patch sets.** They need PQ spacing, small windows, and pauses or black frames,
   because OLED and local dimming displays change their brightness with patch size and
   temperature.
4. **Controlled measuring conditions.** An active `MHC2` profile must be neutralized before
   measuring, and DisplayCAL must check that HDR is on.
   [#1076](https://github.com/eoyilmaz/displaycal-py3/issues/1076) asks for the opposite
   warning, for measuring SDR while HDR is on.
5. **HDR verification.** The report would need PQ tracking in absolute luminance and a color
   difference suited to HDR, such as ΔE ITP.
6. **A user interface**, in Qt only.
7. **Hardware testing** with several panel types and GPU vendors.

Platforms
---------

| Platform | Status |
|---|---|
| Windows 11 | Best first target |
| Windows 10 | `MHC2` works from version 2004, but the association functions DisplayCAL uses are missing |
| Linux | KDE Plasma 6.7 reportedly accepts ICC profiles in HDR mode, how it uses them is not confirmed |
| macOS | Not researched |

On Wayland, no standard protocol for calibration tools was found. ArgyllCMS has no native
Wayland support, so DisplayCAL runs through XWayland there. SDR profiles can be created
that way, as long as no other profile is active on the display while measuring. The gamma
table limits are tracked in
[#133](https://github.com/eoyilmaz/displaycal-py3/issues/133).

Possible order of work
----------------------

1. **Manual prototype on Windows 11.** Show patches with dogegen, measure through the
   "Resolve" display option, build an `MHC2` profile by hand, and measure again. This tests
   the riskiest assumptions before any user interface work.
2. Read and write the `MHC2` tag, with tests.
3. A metadata-only profile with the measured peak, black level and gamut.
4. Grey balance and PQ calibration, then the matrix.
5. The verification report and the Qt user interface.

If this is done at all, it fits best after the 4.0.0 restructure
([#1121](https://github.com/eoyilmaz/displaycal-py3/issues/1121)).

Open questions
--------------

* Does ArgyllCMS plan to add a PQ target or HDR patches?
* Does Windows apply the matrix and the LUTs as documented, on all three GPU vendors?
* Which peak, roll-off and patch size should be the target, when a display changes its
  brightness with the content?
* Does the "Resolve" route work without changes for HDR patches?
* Which tags does KWin read from an ICC profile in HDR mode, and does it apply `vcgt`?
* What does macOS offer for HDR calibration?

Related projects
----------------

| Project | What it does | License |
|---|---|---|
| [ledoge/dogegen](https://github.com/ledoge/dogegen) | SDR and HDR test pattern generator for Windows | GPL-3.0 |
| [forbxy/rwhc](https://github.com/forbxy/rwhc) | Windows HDR calibration with ArgyllCMS and dogegen, from #636. The author calls the calibration logic possibly not optimal | AGPL-3.0, avoid copying code into DisplayCAL |
| [AndriyOrlov/HDRDisplayCalibrate](https://github.com/AndriyOrlov/HDRDisplayCalibrate) | SDR and HDR calibration for Windows with ArgyllCMS. A preview, with HDR validated on one monitor | Apache-2.0 |
| [dantmnf/MHC2](https://github.com/dantmnf/MHC2) | Notes on the Windows pipeline and an `MHC2` profile generator | Unlicense |

Sources
-------

* [Windows hardware display color calibration pipeline](https://learn.microsoft.com/en-us/windows/win32/wcs/display-calibration-mhc)
* [ICC profile behavior with Advanced Color](https://learn.microsoft.com/en-us/windows/win32/wcs/advanced-color-icc-profiles)
* ArgyllCMS documentation: [changes](https://www.argyllcms.com/doc/ChangesSummary.html),
  [dispcal](https://www.argyllcms.com/doc/dispcal.html),
  [dispread](https://www.argyllcms.com/doc/dispread.html)
* [KDE Plasma 6.7 ICC support in HDR mode](https://news.lavx.hu/article/kde-plasma-6-7-brings-icc-profile-support-in-hdr-mode-and-direct-scan-out-improvements),
  a secondary source
