#!/usr/bin/env python3
import os
import sys

sys.path.insert(
    0,
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"),
)

from displaycal import icc_profile as iccp
from displaycal.defaultpaths import ICCPROFILES, ICCPROFILES_HOME

for p in set(ICCPROFILES_HOME + ICCPROFILES):
    if os.path.isdir(p):
        for f in os.listdir(p):
            try:
                profile = iccp.ICCProfile(os.path.join(p, f))
            except Exception:
                pass
            else:
                curve = None
                for key in ("r", "g", "b", "k"):
                    curve = profile.tags.get(key + "TRC")
                    if curve:
                        break
                if (
                    curve
                    and isinstance(curve, iccp.CurveType)
                    and len(curve) == 1
                    and curve[0] < 1.8
                ):
                    print(f)
                    print(curve)
                    print("")
