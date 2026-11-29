#!/usr/bin/env python3
"""Generate a black RGB Classic TIFF, optionally with JPEG compression."""

import argparse
import io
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


def split_jpeg_tables(data):
    if not data.startswith(b"\xff\xd8") or not data.endswith(b"\xff\xd9"):
        raise ValueError("Invalid JPEG stream")
    tables = bytearray(b"\xff\xd8")
    image = bytearray(b"\xff\xd8")
    found = set()
    offset = 2
    while offset < len(data):
        marker_start = offset
        if data[offset] != 0xFF:
            raise ValueError("Invalid JPEG marker")
        while offset < len(data) and data[offset] == 0xFF:
            offset += 1
        if offset >= len(data):
            raise ValueError("Truncated JPEG marker")
        marker = data[offset]
        offset += 1
        if marker == 0xDA:
            image.extend(data[marker_start:])
            break
        if offset + 2 > len(data):
            raise ValueError("Truncated JPEG segment")
        length = int.from_bytes(data[offset:offset + 2], "big")
        end = offset + length
        if length < 2 or end > len(data):
            raise ValueError("Invalid JPEG segment length")
        if marker in (0xDB, 0xC4):
            tables.extend(data[marker_start:end])
            found.add(marker)
        else:
            image.extend(data[marker_start:end])
        offset = end
    else:
        raise ValueError("JPEG scan not found")
    if found != {0xDB, 0xC4}:
        raise ValueError("JPEG quantization or Huffman tables missing")
    tables.extend(b"\xff\xd9")
    return bytes(tables), bytes(image)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="output TIFF file")
    parser.add_argument(
        "--size",
        type=parse_size,
        default=(1920, 1216),
        metavar="X,Y",
        help="image width and height (default: 1920,1216)",
    )
    parser.add_argument("--jpeg", action="store_true", help="compress the image with JPEG")
    parser.add_argument("--force", action="store_true", help="replace an existing TIFF file")
    args = parser.parse_args()
    width, height = args.size

    entry_count = 12 if args.jpeg else 10
    bits_offset = 8 + 2 + entry_count * 12 + 4
    reference_offset = bits_offset + 6
    pixel_offset = reference_offset + 48
    pixel_bytes = width * height * 3
    if width > 0xFFFFFFFF or height > 0xFFFFFFFF or pixel_offset + pixel_bytes > 0xFFFFFFFF:
        parser.error("image is too large for Classic TIFF")

    jpeg_data = None
    jpeg_tables = b""
    rows_per_strip = min(height, 65535)
    strip_count = (height + rows_per_strip - 1) // rows_per_strip
    if args.jpeg:
        if width > 65500 or height > 65500:
            parser.error("JPEG dimensions must not exceed 65500 pixels")
        if ((width + 7) // 8) * ((height + 7) // 8) < 6:
            parser.error("JPEG image must contain at least six 8x8 blocks for restart markers")
        from PIL import Image

        with Image.new("RGB", (width, height), (0, 0, 0)) as image:
            buffer = io.BytesIO()
            restart = {"restart_marker_rows": 1} if height > 40 else {"restart_marker_blocks": 1}
            image.save(buffer, format="JPEG", subsampling=0, quality=100, **restart)
            jpeg_tables, jpeg_data = split_jpeg_tables(buffer.getvalue())
        pixel_offset += len(jpeg_tables) + len(jpeg_tables) % 2
        pixel_bytes = len(jpeg_data)
        if pixel_offset + pixel_bytes > 0xFFFFFFFF:
            parser.error("image is too large for Classic TIFF")

    arrays_offset = pixel_offset
    if strip_count > 1:
        pixel_offset += strip_count * 8
        strip_sizes = [
            min(rows_per_strip, height - index * rows_per_strip) * width * 3
            for index in range(strip_count)
        ]
        strip_offsets = []
        end_offset = pixel_offset
        for index, size in enumerate(strip_sizes):
            strip_offsets.append(end_offset)
            end_offset += size
            if index < strip_count - 1:
                end_offset += size % 2
        if end_offset > 0xFFFFFFFF:
            parser.error("image is too large for Classic TIFF")
    else:
        strip_sizes = [pixel_bytes]
        strip_offsets = [pixel_offset]

    entries = [
        (256, 4, 1, width),
        (257, 4, 1, height),
        (258, 3, 3, bits_offset),
        (259, 3, 1, 7 if args.jpeg else 1),
        (262, 3, 1, 6 if args.jpeg else 2),
        (273, 4, strip_count, arrays_offset if strip_count > 1 else pixel_offset),
        (277, 3, 1, 3),
        (278, 3, 1, rows_per_strip),
        (279, 4, strip_count, arrays_offset + 4 * strip_count if strip_count > 1 else pixel_bytes),
    ]
    if args.jpeg:
        entries.append((347, 7, len(jpeg_tables), reference_offset + 48))
        entries.append((530, 3, 2, 0x00010001))
    entries.append((532, 5, 6, reference_offset))
    chroma_black = 128 if args.jpeg else 0
    with args.output.open("wb" if args.force else "xb") as output:
        output.write(struct.pack("<2sHIH", b"II", 42, 8, entry_count))
        for entry in entries:
            output.write(struct.pack("<HHII", *entry))
        output.write(
            struct.pack(
                "<I3H12I", 0, 8, 8, 8, 0, 1, 255, 1, chroma_black, 1,
                255, 1, chroma_black, 1, 255, 1,
            )
        )
        if strip_count > 1:
            output.write(struct.pack(f"<{strip_count}I", *strip_offsets))
            output.write(struct.pack(f"<{strip_count}I", *strip_sizes))
        if jpeg_data is not None:
            output.write(jpeg_tables)
            if len(jpeg_tables) % 2:
                output.write(b"\0")
            output.write(jpeg_data)
        else:
            block = bytes(1024 * 1024)
            for index, strip_size in enumerate(strip_sizes):
                remaining = strip_size
                while remaining:
                    size = min(remaining, len(block))
                    output.write(block[:size])
                    remaining -= size
                if index < strip_count - 1 and strip_size % 2:
                    output.write(b"\0")


if __name__ == "__main__":
    main()
