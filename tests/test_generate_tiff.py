import io
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from generate_tiff import (
    _allow_generated_image_size,
    _decode_generated_jpeg,
    _find_round_trippable_rgb_tuples,
)

SCRIPT = Path(__file__).resolve().parent.parent / "generate_tiff.py"


def jpeg_header_markers(data):
    offset = 2
    markers = []
    while True:
        if data[offset] != 0xFF:
            raise ValueError("Invalid JPEG marker")
        while data[offset] == 0xFF:
            offset += 1
        marker = data[offset]
        markers.append(marker)
        offset += 1
        if marker in (0xDA, 0xD9):
            return markers
        offset += int.from_bytes(data[offset:offset + 2], "big")


class TestGenerateTiff(unittest.TestCase):
    def run_tool(self, path, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(path), *args],
            capture_output=True,
            text=True,
        )

    def check_reference_black_white(self, data, tags, jpeg=False):
        self.assertEqual(tags[532][:2], (5, 6))
        self.assertEqual(
            struct.unpack_from("<12I", data, tags[532][2]),
            (0, 1, 255, 1, 128 if jpeg else 0, 1, 255, 1,
             128 if jpeg else 0, 1, 255, 1),
        )

    def check_image(self, path, width, height):
        data = path.read_bytes()
        self.assertEqual(struct.unpack_from("<2sHI", data), (b"II", 42, 8))
        count = struct.unpack_from("<H", data, 8)[0]
        entries = [
            struct.unpack_from("<HHII", data, 10 + 12 * index)
            for index in range(count)
        ]
        self.assertEqual([entry[0] for entry in entries], sorted(e[0] for e in entries))
        tags = {tag: (kind, count, value) for tag, kind, count, value in entries}
        self.assertEqual(tags[256], (4, 1, width))
        self.assertEqual(tags[257], (4, 1, height))
        self.assertEqual(tags[259], (3, 1, 1))
        self.assertEqual(tags[262], (3, 1, 2))
        self.assertNotIn(347, tags)
        self.assertEqual(tags[277], (3, 1, 3))
        self.assertEqual(tags[278], (3, 1, 1))
        self.assertEqual(tags[258][:2], (3, 3))
        self.assertEqual(struct.unpack_from("<3H", data, tags[258][2]), (8, 8, 8))
        self.assertNotIn(532, tags)
        self.assertEqual(struct.unpack_from("<I", data, 10 + 12 * count)[0], 0)
        self.assertEqual(tags[273][:2], (4, height))
        self.assertEqual(tags[279][:2], (4, height))
        self.assertEqual(tags[279][2], tags[273][2] + 4 * height)
        strip_offsets = struct.unpack_from(f"<{height}I", data, tags[273][2])
        strip_sizes = struct.unpack_from(f"<{height}I", data, tags[279][2])
        data_offset = tags[273][2] + 8 * height
        strip_size = width * 3
        for index, (offset, size) in enumerate(zip(strip_offsets, strip_sizes)):
            self.assertEqual(size, strip_size)
            self.assertEqual(offset, data_offset + index * (strip_size + strip_size % 2))
            self.assertEqual(data[offset:offset + size], bytes(size))
        self.assertEqual(strip_offsets[-1] + strip_sizes[-1], len(data))
        with Image.open(path) as tiff:
            self.assertNotIn(532, tiff.tag_v2)
            self.assertEqual(tiff.tag_v2[278], 1)
            self.assertEqual(tiff.convert("RGB").getextrema(), ((0, 0),) * 3)

    def test_default_and_custom_size(self):
        with tempfile.TemporaryDirectory() as directory:
            for index, (args, width, height) in enumerate((
                ((), 1920, 1200),
                (("--size", "3,2", "--bit-depth", "8"), 3, 2),
                (("--size", "(1, 5)"), 1, 5),
            )):
                with self.subTest(args=args):
                    path = Path(directory) / f"{index}.tif"
                    result = self.run_tool(path, *args)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.check_image(path, width, height)

    def test_16_bit_black_strip_and_tiled_output(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "16-bit.tif"
            result = self.run_tool(path, "--size", "3,2", "--bit-depth", "16")
            self.assertEqual(result.returncode, 0, result.stderr)

            data = path.read_bytes()
            entry_count = struct.unpack_from("<H", data, 8)[0]
            tags = {
                tag: (kind, count, value)
                for tag, kind, count, value in (
                    struct.unpack_from("<HHII", data, 10 + 12 * index)
                    for index in range(entry_count)
                )
            }
            self.assertEqual(tags[258][:2], (3, 3))
            self.assertEqual(struct.unpack_from("<3H", data, tags[258][2]), (16, 16, 16))
            self.assertEqual(tags[279][:2], (4, 2))
            strip_offsets = struct.unpack_from("<2I", data, tags[273][2])
            strip_sizes = struct.unpack_from("<2I", data, tags[279][2])
            self.assertEqual(strip_sizes, (18, 18))
            self.assertEqual(data[strip_offsets[0]:strip_offsets[-1] + 18], bytes(36))
            self.assertEqual(strip_offsets[-1] + strip_sizes[-1], len(data))

            result = self.run_tool(
                path, "--size", "17,19", "--tile", "16,16", "--bit-depth", "16",
                "--force",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            data = path.read_bytes()
            entry_count = struct.unpack_from("<H", data, 8)[0]
            tags = {
                tag: (kind, count, value)
                for tag, kind, count, value in (
                    struct.unpack_from("<HHII", data, 10 + 12 * index)
                    for index in range(entry_count)
                )
            }
            self.assertEqual(struct.unpack_from("<3H", data, tags[258][2]), (16, 16, 16))
            self.assertEqual(tags[324][:2], (4, 4))
            offsets = struct.unpack_from("<4I", data, tags[324][2])
            sizes = struct.unpack_from("<4I", data, tags[325][2])
            self.assertEqual(sizes, (1536,) * 4)
            self.assertEqual(data[offsets[0]:offsets[-1] + sizes[-1]], bytes(1536 * 4))
            self.assertEqual(offsets[-1] + sizes[-1], len(data))

    def test_16_bit_rejects_rgb_and_jpeg_modes(self):
        with tempfile.TemporaryDirectory() as directory:
            for index, options in enumerate((
                ("--rgb",),
                ("--jpeg",),
                ("--round-trippable-rgb",),
            )):
                with self.subTest(options=options):
                    path = Path(directory) / f"{index}.tif"
                    result = self.run_tool(
                        path, "--size", "64,64", "--bit-depth", "16", *options
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("only black, uncompressed", result.stderr)
                    self.assertFalse(path.exists())

    def test_grayscale_black_strips_and_tiles(self):
        with tempfile.TemporaryDirectory() as directory:
            for bit_depth in (8, 16):
                for width, height, tile_size in (
                    (3, 1, None), (3, 2, None),
                    (3, 2, "16,16"), (17, 19, "16,16"),
                ):
                    with self.subTest(bit_depth=bit_depth, size=(width, height),
                                      tile=tile_size):
                        path = Path(directory) / f"gray-{bit_depth}-{width}-{height}-{tile_size}.tif"
                        options = [
                            "--grayscale", "--bit-depth", str(bit_depth),
                            "--size", f"{width},{height}",
                        ]
                        if tile_size:
                            options.extend(("--tile", tile_size))
                        result = self.run_tool(path, *options)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        data = path.read_bytes()
                        count = struct.unpack_from("<H", data, 8)[0]
                        tags = {
                            tag: (kind, n, value)
                            for tag, kind, n, value in (
                                struct.unpack_from("<HHII", data, 10 + 12 * index)
                                for index in range(count)
                            )
                        }
                        self.assertEqual(tags[258], (3, 1, bit_depth))
                        self.assertEqual(tags[262], (3, 1, 1))
                        self.assertEqual(tags[277], (3, 1, 1))
                        offset_tag, size_tag = (324, 325) if tile_size else (273, 279)
                        chunk_count = tags[offset_tag][1]
                        if chunk_count == 1:
                            offsets, sizes = (tags[offset_tag][2],), (tags[size_tag][2],)
                        else:
                            offsets = struct.unpack_from(
                                f"<{chunk_count}I", data, tags[offset_tag][2]
                            )
                            sizes = struct.unpack_from(
                                f"<{chunk_count}I", data, tags[size_tag][2]
                            )
                        expected_size = (256 if tile_size else width) * bit_depth // 8
                        self.assertEqual(sizes, (expected_size,) * chunk_count)
                        for offset, size in zip(offsets, sizes):
                            self.assertEqual(data[offset:offset + size], bytes(size))
                        self.assertEqual(offsets[-1] + sizes[-1], len(data))
                        with Image.open(path) as image:
                            self.assertEqual(image.size, (width, height))
                            self.assertEqual(image.getextrema(), (0, 0))

    def test_grayscale_jpeg_and_incompatible_rgb_options(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gray.tif"
            result = self.run_tool(path, "--size", "17,19", "--grayscale", "--jpeg")
            self.assertEqual(result.returncode, 0, result.stderr)
            with Image.open(path) as image:
                self.assertEqual(image.mode, "L")
                self.assertEqual(image.tag_v2[258], (8,))
                self.assertEqual(image.tag_v2[259], 7)
                self.assertEqual(image.tag_v2[262], 1)
                self.assertEqual(image.tag_v2[277], 1)
                self.assertNotIn(530, image.tag_v2)
                self.assertNotIn(532, image.tag_v2)
                self.assertEqual(image.getextrema(), (0, 0))
            for option in ("--rgb", "--round-trippable-rgb"):
                with self.subTest(option=option):
                    path.write_bytes(b"existing")
                    result = self.run_tool(path, "--grayscale", option, "--force")
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("cannot be combined", result.stderr)
                    self.assertEqual(path.read_bytes(), b"existing")

    def test_bit_depth_accepts_only_8_or_16(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.tif"
            result = self.run_tool(path, "--bit-depth", "12")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("choose from 8, 16", result.stderr)
            self.assertFalse(path.exists())

    def test_rgb_ramp_uncompressed_tiled_and_jpeg(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rgb.tif"
            result = self.run_tool(path, "--size", "8,1", "--rgb")
            self.assertEqual(result.returncode, 0, result.stderr)
            expected = bytes((
                0, 0, 0, 36, 146, 73, 73, 36, 146, 109, 182, 219,
                146, 73, 36, 182, 219, 109, 219, 109, 182, 255, 255, 255,
            ))
            with Image.open(path) as image:
                self.assertEqual(image.convert("RGB").tobytes(), expected)

            result = self.run_tool(path, "--size", "1,1", "--rgb", "--force")
            self.assertEqual(result.returncode, 0, result.stderr)
            with Image.open(path) as image:
                self.assertEqual(image.convert("RGB").getpixel((0, 0)), (0, 0, 0))

            result = self.run_tool(
                path, "--size", "17,19", "--tile", "16,16", "--rgb", "--force"
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            with Image.open(path) as image:
                rgb = image.convert("RGB")
                self.assertEqual(rgb.getpixel((0, 0)), (0, 0, 0))
                self.assertEqual(rgb.getpixel((16, 18)), (255, 255, 255))
                self.assertNotEqual(rgb.getpixel((15, 0)), rgb.getpixel((16, 0)))

            result = self.run_tool(
                path, "--size", "24,16", "--jpeg", "--rgb", "--force"
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            with Image.open(path) as image:
                rgb = image.convert("RGB")
                self.assertNotEqual(rgb.getpixel((0, 0)), rgb.getpixel((23, 15)))

    def test_rgb_and_round_trippable_rgb_are_mutually_exclusive(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.tif"
            result = self.run_tool(
                path, "--size", "64,64", "--rgb", "--round-trippable-rgb"
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("cannot be combined", result.stderr)
            self.assertFalse(path.exists())

    def test_invalid_sizes_do_not_create_output(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.tif"
            for size in ("0,1", "-1,1", "1", "(1,2", "1,2)", "4294967296,1", "65536,65536"):
                with self.subTest(size=size):
                    result = self.run_tool(path, "--size", size)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertTrue(result.stderr)
                    self.assertFalse(path.exists())

    def test_tall_uncompressed_images_use_one_row_per_strip(self):
        with tempfile.TemporaryDirectory() as directory:
            for height in (65535, 65536, 131071):
                with self.subTest(height=height):
                    path = Path(directory) / f"{height}.tif"
                    result = self.run_tool(path, "--size", f"1,{height}")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.check_image(path, 1, height)

    def test_existing_file_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.tif"
            path.write_bytes(b"existing")
            result = self.run_tool(path, "--size", "1,1")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_bytes(), b"existing")

    def test_force_overwrites_existing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.tif"
            for args in ((), ("--jpeg",)):
                with self.subTest(args=args):
                    path.write_bytes(b"existing" * 1000)
                    result = self.run_tool(path, "--size", "17,19", "--force", *args)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    with Image.open(path) as image:
                        self.assertEqual(image.size, (17, 19))
                        self.assertEqual(image.convert("RGB").getextrema(), ((0, 0),) * 3)
                        self.assertEqual(image.tag_v2[278], 19 if args else 1)
                        self.assertEqual(image.tag_v2[273][-1] + image.tag_v2[279][-1],
                                         path.stat().st_size)

    def test_tiled_tiff_writes_tile_tags_and_decodes(self):
        with tempfile.TemporaryDirectory() as directory:
            for tile_size in ("16,16", "32,32"):
                with self.subTest(tile_size=tile_size):
                    tile_width, tile_length = (int(value) for value in tile_size.split(","))
                    width, height = 17, 19
                    across = (width + tile_width - 1) // tile_width
                    down = (height + tile_length - 1) // tile_length
                    tile_count = across * down
                    tile_bytes = tile_width * tile_length * 3
                    path = Path(directory) / f"{tile_width}.tif"
                    result = self.run_tool(
                        path, "--size", f"{width},{height}", "--tile", tile_size
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)

                    data = path.read_bytes()
                    entry_count = struct.unpack_from("<H", data, 8)[0]
                    tags = {
                        tag: (kind, count, value)
                        for tag, kind, count, value in (
                            struct.unpack_from("<HHII", data, 10 + 12 * index)
                            for index in range(entry_count)
                        )
                    }
                    self.assertEqual([*tags], sorted(tags))
                    self.assertEqual(tags[322], (4, 1, tile_width))
                    self.assertEqual(tags[323], (4, 1, tile_length))
                    self.assertEqual(tags[324][:2], (4, tile_count))
                    self.assertEqual(tags[325][:2], (4, tile_count))
                    for strip_tag in (273, 278, 279):
                        self.assertNotIn(strip_tag, tags)

                    if tile_count == 1:
                        offsets = (tags[324][2],)
                        sizes = (tags[325][2],)
                        data_offset = offsets[0]
                    else:
                        self.assertEqual(tags[325][2], tags[324][2] + 4 * tile_count)
                        offsets = struct.unpack_from(
                            f"<{tile_count}I", data, tags[324][2]
                        )
                        sizes = struct.unpack_from(
                            f"<{tile_count}I", data, tags[325][2]
                        )
                        data_offset = tags[324][2] + 8 * tile_count
                    self.assertEqual(sizes, (tile_bytes,) * tile_count)
                    self.assertEqual(
                        offsets,
                        tuple(data_offset + index * tile_bytes for index in range(tile_count)),
                    )
                    for offset, size in zip(offsets, sizes):
                        self.assertEqual(data[offset:offset + size], bytes(size))
                    self.assertEqual(offsets[-1] + sizes[-1], len(data))

                    with Image.open(path) as image:
                        self.assertEqual(image.size, (width, height))
                        self.assertEqual(image.tag_v2[322], tile_width)
                        self.assertEqual(image.tag_v2[323], tile_length)
                        self.assertNotIn(273, image.tag_v2)
                        self.assertEqual(image.convert("RGB").getextrema(), ((0, 0),) * 3)

    def test_tile_rejects_jpeg_and_nonconforming_tile_sizes(self):
        with tempfile.TemporaryDirectory() as directory:
            for index, options in enumerate((
                ("--tile", "16,16", "--jpeg"),
                ("--tile", "16,16", "--round-trippable-rgb"),
                ("--tile", "17,16"),
            )):
                with self.subTest(options=options):
                    path = Path(directory) / f"{index}.tif"
                    result = self.run_tool(path, "--size", "64,64", *options)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertTrue(result.stderr)
                    self.assertFalse(path.exists())

    def test_force_does_not_overwrite_on_invalid_size(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.tif"
            path.write_bytes(b"existing")
            result = self.run_tool(path, "--size", "0,1", "--force")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_bytes(), b"existing")

    def test_jpeg_strip_and_tiff_decode(self):
        with tempfile.TemporaryDirectory() as directory:
            for width, height in ((41, 1), (1, 41), (17, 19), (1920, 1216)):
                with self.subTest(width=width, height=height):
                    path = Path(directory) / f"{width}.tif"
                    result = self.run_tool(path, "--size", f"{width},{height}", "--jpeg")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    data = path.read_bytes()
                    count = struct.unpack_from("<H", data, 8)[0]
                    tags = {
                        tag: (kind, count, value)
                        for tag, kind, count, value in (
                            struct.unpack_from("<HHII", data, 10 + 12 * index)
                            for index in range(count)
                        )
                    }
                    self.assertEqual(tags[259], (3, 1, 7))
                    self.assertEqual(tags[262], (3, 1, 6))
                    self.assertEqual(tags[278], (3, 1, height))
                    self.assertNotIn(347, tags)
                    self.assertEqual(tags[530], (3, 2, 0x00010001))
                    self.check_reference_black_white(data, tags, jpeg=True)
                    offset = tags[273][2]
                    size = tags[279][2]
                    self.assertEqual(offset + size, len(data))
                    self.assertEqual(offset % 2, 0)
                    strip = data[offset:offset + size]
                    self.assertEqual(strip[:2], b"\xff\xd8")
                    self.assertEqual(strip[-2:], b"\xff\xd9")
                    self.assertEqual(set(jpeg_header_markers(strip)),
                                     {0xC0, 0xC4, 0xDB, 0xDD, 0xE0, 0xDA})
                    dri = strip.index(b"\xff\xdd")
                    self.assertEqual(strip[dri + 2:dri + 4], b"\0\x04")
                    interval = struct.unpack_from(">H", strip, dri + 4)[0]
                    self.assertEqual(interval, (width + 7) // 8 if height > 40 else 1)
                    scan = strip.index(b"\xff\xda")
                    scan += 2 + struct.unpack_from(">H", strip, scan + 2)[0]
                    markers = [match.group(0)[1] for match in
                               re.finditer(rb"\xff[\xd0-\xd7]", strip[scan:])]
                    blocks = ((width + 7) // 8) * ((height + 7) // 8)
                    self.assertEqual(len(markers), (blocks - 1) // interval)
                    self.assertEqual(markers, [0xD0 + index % 8 for index in range(len(markers))])
                    with Image.open(io.BytesIO(strip)) as jpeg:
                        self.assertEqual(jpeg.format, "JPEG")
                        self.assertEqual(jpeg.size, (width, height))
                        self.assertEqual(
                            [(component, h, v) for component, h, v, _ in jpeg.layer],
                            [(1, 1, 1), (2, 1, 1), (3, 1, 1)],
                        )
                        self.assertEqual(set(jpeg.quantization), {0, 1})
                        self.assertTrue(all(value == 1 for table in jpeg.quantization.values()
                                            for value in table))
                        self.assertEqual(jpeg.convert("RGB").getextrema(), ((0, 0),) * 3)
                    with Image.open(path) as tiff:
                        self.assertEqual(tiff.size, (width, height))
                        self.assertEqual(tiff.tag_v2[530], (1, 1))
                        self.assertNotIn(347, tiff.tag_v2)
                        self.assertEqual(tiff.tag_v2[532], (0, 255, 128, 255, 128, 255))
                        self.assertEqual(tiff.convert("RGB").getextrema(), ((0, 0),) * 3)

    def test_round_trippable_rgb_uses_one_verified_tuple_per_mcu(self):
        with tempfile.TemporaryDirectory() as directory:
            for width, height in ((41, 1), (17, 19), (129, 129)):
                with self.subTest(width=width, height=height):
                    path = Path(directory) / f"{width}.tif"
                    result = self.run_tool(
                        path, "--size", f"{width},{height}", "--round-trippable-rgb"
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    mcu_columns = (width + 7) // 8
                    mcu_rows = (height + 7) // 8
                    with Image.open(path) as image:
                        self.assertEqual(image.tag_v2[259], 7)
                        self.assertEqual(image.tag_v2[530], (1, 1))
                        self.assertIn(532, image.tag_v2)
                        decoded = image.convert("RGB")
                        colors = set()
                        for index in range(mcu_columns * mcu_rows):
                            x0 = index % mcu_columns * 8
                            y0 = index // mcu_columns * 8
                            box = (x0, y0, min(x0 + 8, width), min(y0 + 8, height))
                            region = decoded.crop(box)
                            extrema = region.getextrema()
                            color = tuple(channel[0] for channel in extrema)
                            self.assertEqual(extrema, tuple((value, value) for value in color))
                            colors.add(color)
                            for y in range(y0, min(y0 + 8, height)):
                                for x in range(x0, min(x0 + 8, width)):
                                    self.assertEqual(decoded.getpixel((x, y)), color)
                        self.assertGreater(len(colors), 1)
                        self.assertTrue(any(len(set(color)) > 1 for color in colors))
                        self.assertEqual(
                            result.stdout.strip(),
                            f"Round-trippable RGB colors: {len(colors)}",
                        )

                        buffer = io.BytesIO()
                        restart = (
                            {"restart_marker_rows": 1}
                            if height > 40 else {"restart_marker_blocks": 1}
                        )
                        decoded.save(
                            buffer, format="JPEG", subsampling=0, quality=100, **restart
                        )
                        buffer.seek(0)
                        with Image.open(buffer) as round_tripped:
                            self.assertEqual(
                                round_tripped.convert("RGB").tobytes(), decoded.tobytes()
                            )

    def test_round_trippable_rgb_decodes_sizes_above_pillow_limit(self):
        size = (41, 1)
        restart = {"restart_marker_blocks": 1}
        with patch.object(Image, "MAX_IMAGE_PIXELS", 1):
            colors = _find_round_trippable_rgb_tuples(size, restart)
            self.assertTrue(colors)
            self.assertEqual(Image.MAX_IMAGE_PIXELS, 1)
            with Image.new("RGB", size, (0, 0, 0)) as image:
                buffer = io.BytesIO()
                image.save(buffer, format="JPEG", subsampling=0, quality=100, **restart)
            with _allow_generated_image_size(size):
                decoded = _decode_generated_jpeg(buffer.getvalue())
                try:
                    self.assertEqual(decoded.size, size)
                finally:
                    decoded.close()
            self.assertEqual(Image.MAX_IMAGE_PIXELS, 1)

    def test_jpeg_dimension_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.tif"
            result = self.run_tool(path, "--size", "65501,1", "--jpeg")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("JPEG dimensions", result.stderr)
            self.assertFalse(path.exists())

    def test_jpeg_rejects_too_few_restart_intervals(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.tif"
            for size in ("1,1", "3,2", "8,40"):
                with self.subTest(size=size):
                    result = self.run_tool(path, "--size", size, "--jpeg")
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("at least six", result.stderr)
                    self.assertFalse(path.exists())
            path.write_bytes(b"existing")
            result = self.run_tool(path, "--size", "1,1", "--jpeg", "--force")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_bytes(), b"existing")

if __name__ == "__main__":
    unittest.main()
