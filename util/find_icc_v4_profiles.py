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
                if profile.version >= 4:
                    print(os.path.join(p, f))
                    print(
                        "Descriptions:",
                        profile.tags.desc.keys(),
                        profile.tags.desc.values()[0].keys(),
                    )
                    print("")
