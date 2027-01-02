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
                if profile.profileClass == b"spac":
                    print(f)
                    print("ICC Version:", profile.version)
                    print("Color space:", profile.colorSpace)
                    print("Connection color space:", profile.connectionColorSpace)
                    print("")
