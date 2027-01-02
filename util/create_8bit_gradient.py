#!/usr/bin/env python3
"""Write a 640x640 diagonal gradient that has all 256 grey levels."""

import os

from PIL import Image

SIZE = 640
# Each level is 5 pixels wide
LEVELS = [level for level in range(256) for _ in range(5)]


def main():
    img = Image.new("RGB", (SIZE, SIZE))
    img.putdata([(LEVELS[x + y],) * 3 for y in range(SIZE) for x in range(SIZE)])
    img.save(os.path.join(os.getcwd(), "gradient_8bit.png"))


if __name__ == "__main__":
    main()
