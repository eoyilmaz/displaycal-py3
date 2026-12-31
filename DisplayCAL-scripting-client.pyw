#!/usr/bin/env python3

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))

exec(
    open(
        os.path.join(
            os.path.dirname(__file__),
            "scripts",
            os.path.splitext(os.path.basename(__file__))[0].lower(),
        )
    ).read()
)
