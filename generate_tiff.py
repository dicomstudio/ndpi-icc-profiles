#!/usr/bin/env python3
"""Generate a Classic TIFF, optionally with JPEG compression or tiling."""

import argparse
from contextlib import contextmanager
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


def parse_tile_size(value):
    tile_width, tile_length = parse_size(value)
    if tile_width % 16 or tile_length % 16:
        raise argparse.ArgumentTypeError("tile dimensions must be multiples of 16")
    return tile_width, tile_length


def _rgb_pixel_data(start_pixel, pixel_count, total_pixels):
    denominator = total_pixels - 1
    pixels = bytearray(pixel_count * 3)
    if denominator <= 0:
        return pixels
    for offset, pixel in enumerate(range(start_pixel, start_pixel + pixel_count)):
        color = (pixel * 0xFFFFFF + denominator // 2) // denominator
        pixels[offset * 3] = color >> 16
        pixels[offset * 3 + 1] = (color >> 8) & 0xFF
        pixels[offset * 3 + 2] = color & 0xFF
    return pixels


def _rgb_tile_data(width, height, tile_width, tile_length, tile_index, tiles_across):
    tile = bytearray(tile_width * tile_length * 3)
    x_start = tile_index % tiles_across * tile_width
    y_start = tile_index // tiles_across * tile_length
    visible_width = min(tile_width, width - x_start)
    for row in range(min(tile_length, height - y_start)):
        pixels = _rgb_pixel_data(
            (y_start + row) * width + x_start,
            visible_width,
            width * height,
        )
        start = row * tile_width * 3
        tile[start:start + len(pixels)] = pixels
    return tile


def _rgb_block_tile_data(
    width, height, tile_width, tile_length, tile_index, tiles_across, colors
):
    tile = bytearray(tile_width * tile_length * 3)
    x_start = tile_index % tiles_across * tile_width
    y_start = tile_index // tiles_across * tile_length
    blocks_across = (width + 7) // 8
    for y in range(min(tile_length, height - y_start)):
        for x in range(min(tile_width, width - x_start)):
            index = ((y_start + y) // 8) * blocks_across + (x_start + x) // 8
            color_offset = index % (len(colors) // 3) * 3
            offset = (y * tile_width + x) * 3
            tile[offset:offset + 3] = colors[color_offset:color_offset + 3]
    return tile


@contextmanager
def _allow_generated_image_size(size):
    from PIL import Image

    pixel_count = size[0] * size[1]
    original_limit = Image.MAX_IMAGE_PIXELS
    try:
        if original_limit is not None and pixel_count > original_limit:
            # The JPEG was generated here, so Pillow's untrusted-image limit is unnecessary.
            Image.MAX_IMAGE_PIXELS = pixel_count
        yield
    finally:
        Image.MAX_IMAGE_PIXELS = original_limit


def _decode_generated_jpeg(data):
    from PIL import Image

    with Image.open(io.BytesIO(data)) as decoded:
        decoded.load()
        return decoded.convert("RGB")


def _rgb_images_equal(first, second):
    if first.size != second.size or first.mode != second.mode:
        return False
    width, height = first.size
    for top in range(0, height, 8):
        box = (0, top, width, min(top + 8, height))
        first_rows = first.crop(box)
        second_rows = second.crop(box)
        try:
            if first_rows.tobytes() != second_rows.tobytes():
                return False
        finally:
            first_rows.close()
            second_rows.close()
    return True


def _find_round_trippable_rgb_tuples(size, restart):
    from PIL import Image

    width, height = size
    mcus_across = (width + 7) // 8
    mcus_down = (height + 7) // 8
    mcu_count = mcus_across * mcus_down
    seed_colors = (
        (0, 0, 0),
        (255, 255, 255),
        (31, 255, 255),
        (36, 146, 73),
        (241, 187, 200),
        (143, 243, 65),
        (92, 85, 116),
        (250, 140, 237),
        (54, 251, 223),
        (213, 51, 88),
        (175, 217, 195),
        (101, 38, 153),
    )

    def candidate_color(index):
        if index < len(seed_colors):
            return seed_colors[index]
        code = ((index - len(seed_colors) + 1) * 0x9E3779) & 0xFFFFFF
        return code >> 16, (code >> 8) & 0xFF, code & 0xFF

    with Image.new("RGB", size) as probe:
        for index in range(mcu_count):
            color = candidate_color(index)
            x = index % mcus_across * 8
            y = index // mcus_across * 8
            probe.paste(color, (x, y, min(x + 8, width), min(y + 8, height)))

        buffer = io.BytesIO()
        probe.save(buffer, format="JPEG", subsampling=0, quality=100, **restart)
        with _allow_generated_image_size(size):
            decoded = _decode_generated_jpeg(buffer.getvalue())
            try:
                verified = bytearray()
                seen_colors = bytearray(1 << 24)
                for index in range(mcu_count):
                    color = candidate_color(index)
                    x = index % mcus_across * 8
                    y = index // mcus_across * 8
                    box = (x, y, min(x + 8, width), min(y + 8, height))
                    region = decoded.crop(box)
                    try:
                        if region.getextrema() == tuple((channel, channel) for channel in color):
                            color_code = (color[0] << 16) | (color[1] << 8) | color[2]
                            if not seen_colors[color_code]:
                                seen_colors[color_code] = 1
                                verified.extend(color)
                    finally:
                        region.close()
            finally:
                decoded.close()
    return bytes(verified)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="output TIFF file")
    parser.add_argument(
        "--size",
        type=parse_size,
        default=(1920, 1200),
        metavar="X,Y",
        help="image width and height (default: 1920,1200)",
    )
    parser.add_argument(
        "--bit-depth",
        type=int,
        choices=(8, 16),
        default=8,
        help="bits per sample (8 or 16; default: 8)",
    )
    parser.add_argument("--jpeg", action="store_true", help="compress the image with JPEG")
    parser.add_argument(
        "--tile",
        type=parse_tile_size,
        metavar="TW,TL",
        help="write an uncompressed tiled TIFF",
    )
    parser.add_argument(
        "--round-trippable-rgb",
        action="store_true",
        help="JPEG-only workaround: write a verified RGB tuple per MCU (implies --jpeg)",
    )
    parser.add_argument(
        "--rgb",
        action="store_true",
        help="write a row-major color ramp through RGB values from black to white",
    )
    parser.add_argument(
        "--block-rgb",
        action="store_true",
        help="write JPEG-round-trippable 8x8 RGB blocks (uncompressed tiled output only)",
    )
    parser.add_argument(
        "--grayscale",
        action="store_true",
        help="write a single-sample black grayscale image",
    )
    parser.add_argument("--force", action="store_true", help="replace an existing TIFF file")
    args = parser.parse_args()
    width, height = args.size

    if args.bit_depth == 16 and (
        args.jpeg or args.rgb or args.round_trippable_rgb
    ):
        parser.error("--bit-depth 16 currently supports only black, uncompressed output")
    if args.rgb and args.round_trippable_rgb:
        parser.error("--rgb cannot be combined with --round-trippable-rgb")
    if args.block_rgb and (
        args.tile is None or args.rgb or args.round_trippable_rgb
        or args.jpeg or args.grayscale or args.bit_depth != 8
    ):
        parser.error("--block-rgb requires 8-bit RGB uncompressed tiled output")
    if args.grayscale and (args.rgb or args.round_trippable_rgb):
        parser.error("--grayscale cannot be combined with RGB options")
    jpeg = args.jpeg or args.round_trippable_rgb
    if args.tile is not None and jpeg:
        parser.error("--tile cannot be combined with JPEG options")
    tiled = args.tile is not None
    samples_per_pixel = 1 if args.grayscale else 3
    entry_count = 11 if jpeg and not args.grayscale else 10 if tiled else 9
    bits_offset = 8 + 2 + entry_count * 12 + 4
    reference_offset = bits_offset + (6 if samples_per_pixel == 3 else 0)
    pixel_offset = reference_offset + (48 if jpeg and not args.grayscale else 0)
    bytes_per_sample = args.bit_depth // 8
    pixel_bytes = width * height * samples_per_pixel * bytes_per_sample
    if width > 0xFFFFFFFF or height > 0xFFFFFFFF or pixel_offset + pixel_bytes > 0xFFFFFFFF:
        parser.error("image is too large for Classic TIFF")

    block_colors = None
    if args.block_rgb:
        if width > 65500 or height > 65500:
            parser.error("JPEG probe dimensions must not exceed 65500 pixels")
        if ((width + 7) // 8) * ((height + 7) // 8) < 6:
            parser.error("image must contain at least six 8x8 blocks for the JPEG probe")
        restart = {"restart_marker_rows": 1} if height > 40 else {"restart_marker_blocks": 1}
        block_colors = _find_round_trippable_rgb_tuples((width, height), restart)
        if not block_colors:
            parser.error("Pillow found no round-trippable RGB tuples for this image size")

    jpeg_data = None
    round_trippable_color_count = None
    if jpeg:
        if width > 65500 or height > 65500:
            parser.error("JPEG dimensions must not exceed 65500 pixels")
        if ((width + 7) // 8) * ((height + 7) // 8) < 6:
            parser.error("JPEG image must contain at least six 8x8 blocks for restart markers")
        from PIL import Image

        restart = {"restart_marker_rows": 1} if height > 40 else {"restart_marker_blocks": 1}
        mcus_across = (width + 7) // 8
        mcus_down = (height + 7) // 8
        colors = None
        if args.round_trippable_rgb:
            colors = _find_round_trippable_rgb_tuples((width, height), restart)
            if not colors:
                parser.error("Pillow found no round-trippable RGB tuples for this image size")
            round_trippable_color_count = len(colors) // 3
        image = (
            Image.frombytes(
                "RGB", (width, height),
                _rgb_pixel_data(0, width * height, width * height),
            )
            if args.rgb
            else Image.new("L" if args.grayscale else "RGB", (width, height), 0)
        )
        if colors is not None:
            for index in range(mcus_across * mcus_down):
                x = index % mcus_across * 8
                y = index // mcus_across * 8
                color_offset = index % (len(colors) // 3) * 3
                image.paste(
                    tuple(colors[color_offset:color_offset + 3]),
                    (x, y, min(x + 8, width), min(y + 8, height)),
                )
        with image:
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", subsampling=0, quality=100, **restart)
            jpeg_data = buffer.getvalue()
            if args.round_trippable_rgb:
                with _allow_generated_image_size(image.size):
                    decoded = _decode_generated_jpeg(jpeg_data)
                    try:
                        if not _rgb_images_equal(image, decoded):
                            parser.error("JPEG RGB tuples did not round-trip exactly")
                    finally:
                        decoded.close()
        pixel_bytes = len(jpeg_data)
        if pixel_offset + pixel_bytes > 0xFFFFFFFF:
            parser.error("image is too large for Classic TIFF")

    arrays_offset = pixel_offset
    if tiled:
        tile_width, tile_length = args.tile
        tiles_across = (width + tile_width - 1) // tile_width
        tiles_down = (height + tile_length - 1) // tile_length
        tile_count = tiles_across * tiles_down
        tile_bytes = tile_width * tile_length * samples_per_pixel * bytes_per_sample
        tile_padding = tile_bytes % 2 if tile_count > 1 else 0
        data_offset = pixel_offset + (tile_count * 8 if tile_count > 1 else 0)
        total_data_size = tile_count * tile_bytes + (tile_count - 1) * tile_padding
        if data_offset + total_data_size > 0xFFFFFFFF:
            parser.error("image is too large for Classic TIFF")
    else:
        rows_per_strip = height if jpeg else 1
        strip_count = (height + rows_per_strip - 1) // rows_per_strip
        full_strip_size = rows_per_strip * width * samples_per_pixel * bytes_per_sample
        strip_padding = full_strip_size % 2 if strip_count > 1 else 0
        data_offset = pixel_offset + (strip_count * 8 if strip_count > 1 else 0)
        if data_offset + pixel_bytes + (strip_count - 1) * strip_padding > 0xFFFFFFFF:
            parser.error("image is too large for Classic TIFF")

    entries = [
        (256, 4, 1, width),
        (257, 4, 1, height),
        (258, 3, samples_per_pixel, args.bit_depth if args.grayscale else bits_offset),
        (259, 3, 1, 7 if jpeg else 1),
        (262, 3, 1, 1 if args.grayscale else 6 if jpeg else 2),
    ]
    if tiled:
        entries.extend((
            (277, 3, 1, samples_per_pixel),
            (322, 4, 1, tile_width),
            (323, 4, 1, tile_length),
            (324, 4, tile_count, arrays_offset if tile_count > 1 else data_offset),
            (325, 4, tile_count,
             arrays_offset + 4 * tile_count if tile_count > 1 else tile_bytes),
        ))
    else:
        entries.extend((
            (273, 4, strip_count, arrays_offset if strip_count > 1 else data_offset),
            (277, 3, 1, samples_per_pixel),
            (278, 3, 1, rows_per_strip),
            (279, 4, strip_count,
             arrays_offset + 4 * strip_count if strip_count > 1 else pixel_bytes),
        ))
    if jpeg and not args.grayscale:
        entries.append((530, 3, 2, 0x00010001))
        entries.append((532, 5, 6, reference_offset))
    chroma_black = 128
    with args.output.open("wb" if args.force else "xb") as output:
        output.write(struct.pack("<2sHIH", b"II", 42, 8, entry_count))
        for entry in entries:
            output.write(struct.pack("<HHII", *entry))
        output.write(struct.pack("<I", 0))
        if not args.grayscale:
            output.write(struct.pack("<3H", args.bit_depth, args.bit_depth, args.bit_depth))
        if jpeg and not args.grayscale:
            output.write(
                struct.pack(
                    "<12I", 0, 1, 255, 1, chroma_black, 1, 255, 1,
                    chroma_black, 1, 255, 1,
                )
            )
        if tiled and tile_count > 1:
            for start in range(0, tile_count, 4096):
                amount = min(4096, tile_count - start)
                offsets = [
                    data_offset + index * (tile_bytes + tile_padding)
                    for index in range(start, start + amount)
                ]
                output.write(struct.pack(f"<{amount}I", *offsets))
            for start in range(0, tile_count, 4096):
                amount = min(4096, tile_count - start)
                output.write(struct.pack(f"<{amount}I", *([tile_bytes] * amount)))
        elif not tiled and strip_count > 1:
            for start in range(0, strip_count, 4096):
                amount = min(4096, strip_count - start)
                offsets = [
                    data_offset + index * (full_strip_size + strip_padding)
                    for index in range(start, start + amount)
                ]
                output.write(struct.pack(f"<{amount}I", *offsets))
            for start in range(0, strip_count, 4096):
                amount = min(4096, strip_count - start)
                sizes = [
                    min(rows_per_strip, height - index * rows_per_strip)
                    * width * samples_per_pixel * bytes_per_sample
                    for index in range(start, start + amount)
                ]
                output.write(struct.pack(f"<{amount}I", *sizes))
        if jpeg_data is not None:
            output.write(jpeg_data)
        elif args.rgb or args.block_rgb:
            if tiled:
                for tile_index in range(tile_count):
                    if args.block_rgb:
                        output.write(_rgb_block_tile_data(
                            width, height, tile_width, tile_length, tile_index,
                            tiles_across, block_colors,
                        ))
                    else:
                        output.write(_rgb_tile_data(
                            width, height, tile_width, tile_length, tile_index, tiles_across
                        ))
                    if tile_index < tile_count - 1 and tile_padding:
                        output.write(b"\0")
            else:
                for row in range(height):
                    output.write(_rgb_pixel_data(row * width, width, width * height))
                    if row < height - 1 and strip_padding:
                        output.write(b"\0")
        else:
            block = bytes(1024 * 1024)
            remaining = (
                total_data_size if tiled
                else pixel_bytes + (strip_count - 1) * strip_padding
            )
            while remaining:
                size = min(remaining, len(block))
                output.write(block[:size])
                remaining -= size
    if round_trippable_color_count is not None:
        print(f"Round-trippable RGB colors: {round_trippable_color_count}")


if __name__ == "__main__":
    main()
