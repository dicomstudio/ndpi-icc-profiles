#!/usr/bin/env python3
"""Generate a black RGB Classic TIFF using only the standard library."""

import argparse
import re
import struct
from pathlib import Path


def parse_size(value):
    match = re.fullmatch(r"\s*\(?\s*(\d+)\s*,\s*(\d+)\s*\)?\s*", value)
    if not match or value.count("(") != value.count(")"):
        raise argparse.ArgumentTypeError("size must be X,Y or (X,Y)")
    width, height = (int(part) for part in match.groups())
    if width == 0 or height == 0:
        raise argparse.ArgumentTypeError("image dimensions must be positive")
    return width, height


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="output TIFF file (must not exist)")
    parser.add_argument(
        "--size",
        type=parse_size,
        default=(1920, 1216),
        metavar="X,Y",
        help="image width and height (default: 1920,1216)",
    )
    args = parser.parse_args()
    width, height = args.size

    entry_count = 9
    bits_offset = 8 + 2 + entry_count * 12 + 4
    reference_offset = bits_offset + 6
    pixel_offset = reference_offset + 24
    pixel_bytes = width * height * 3
    if width > 0xFFFFFFFF or height > 0xFFFFFFFF or pixel_offset + pixel_bytes > 0xFFFFFFFF:
        parser.error("image is too large for Classic TIFF")

    entries = (
        (256, 4, 1, width),
        (257, 4, 1, height),
        (258, 3, 3, bits_offset),
        (259, 3, 1, 1),
        (262, 3, 1, 2),
        (273, 4, 1, pixel_offset),
        (277, 3, 1, 3),
        (279, 4, 1, pixel_bytes),
        (532, 4, 6, reference_offset),
    )
    with args.output.open("xb") as output:
        output.write(struct.pack("<2sHIH", b"II", 42, 8, entry_count))
        for entry in entries:
            output.write(struct.pack("<HHII", *entry))
        output.write(struct.pack("<I3H6I", 0, 8, 8, 8, 0, 255, 0, 255, 0, 255))
        block = bytes(1024 * 1024)
        while pixel_bytes:
            size = min(pixel_bytes, len(block))
            output.write(block[:size])
            pixel_bytes -= size


if __name__ == "__main__":
    main()
