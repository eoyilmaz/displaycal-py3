#!/usr/bin/env python3
import os
import sys

sys.path.insert(
    0,
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"),
)

from displaycal import icc_profile as iccp
from displaycal.defaultpaths import ICCPROFILES, ICCPROFILES_HOME


def main():
    for p in set(ICCPROFILES_HOME + ICCPROFILES):
        if not os.path.isdir(p):
            continue
        for f in os.listdir(p):
            try:
                profile = iccp.ICCProfile(os.path.join(p, f))
            except Exception:
                pass
            if "clrt" not in profile.tags:
                continue
            print(f)
            print(profile.connectionColorSpace)
            for name in profile.tags.clrt:
                print(name, profile.tags.clrt[name])
            print("")


if __name__ == "__main__":
    main()
