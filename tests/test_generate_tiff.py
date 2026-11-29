import io
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from generate_tiff import split_jpeg_tables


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
        self.assertEqual(tags[278], (3, 1, height))
        self.assertEqual(tags[258][:2], (3, 3))
        self.assertEqual(struct.unpack_from("<3H", data, tags[258][2]), (8, 8, 8))
        self.check_reference_black_white(data, tags)
        self.assertEqual(struct.unpack_from("<I", data, 10 + 12 * count)[0], 0)
        self.assertEqual(tags[273][:2], (4, 1))
        self.assertEqual(tags[279], (4, 1, width * height * 3))
        self.assertEqual(data[tags[273][2]:], bytes(width * height * 3))
        with Image.open(path) as tiff:
            self.assertEqual(tiff.tag_v2[532], (0, 255, 0, 255, 0, 255))
            self.assertEqual(tiff.convert("RGB").getextrema(), ((0, 0),) * 3)

    def test_default_and_custom_size(self):
        with tempfile.TemporaryDirectory() as directory:
            for index, (args, width, height) in enumerate((
                ((), 1920, 1216),
                (("--size", "3,2"), 3, 2),
                (("--size", "(1, 5)"), 1, 5),
            )):
                with self.subTest(args=args):
                    path = Path(directory) / f"{index}.tif"
                    result = self.run_tool(path, *args)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.check_image(path, width, height)

    def test_invalid_sizes_do_not_create_output(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.tif"
            for size in ("0,1", "-1,1", "1", "(1,2", "1,2)", "4294967296,1", "65536,65536"):
                with self.subTest(size=size):
                    result = self.run_tool(path, "--size", size)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertTrue(result.stderr)
                    self.assertFalse(path.exists())

    def test_tall_uncompressed_images_use_short_rows_per_strip(self):
        with tempfile.TemporaryDirectory() as directory:
            for height, sizes in ((65535, (196605,)), (65536, (196605, 3)),
                                  (131071, (196605, 196605, 3))):
                with self.subTest(height=height):
                    path = Path(directory) / f"{height}.tif"
                    result = self.run_tool(path, "--size", f"1,{height}")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    data = path.read_bytes()
                    count = struct.unpack_from("<H", data, 8)[0]
                    tags = {
                        tag: (kind, amount, value)
                        for tag, kind, amount, value in (
                            struct.unpack_from("<HHII", data, 10 + 12 * index)
                            for index in range(count)
                        )
                    }
                    self.assertEqual(tags[278], (3, 1, 65535))
                    self.assertEqual(tags[273][:2], (4, len(sizes)))
                    self.assertEqual(tags[279][:2], (4, len(sizes)))
                    if len(sizes) == 1:
                        offsets = (tags[273][2],)
                        counts = (tags[279][2],)
                    else:
                        offsets = struct.unpack_from(f"<{len(sizes)}I", data, tags[273][2])
                        counts = struct.unpack_from(f"<{len(sizes)}I", data, tags[279][2])
                    self.assertEqual(counts, sizes)
                    for offset, size in zip(offsets, counts):
                        self.assertEqual(offset % 2, 0)
                        self.assertEqual(data[offset:offset + size], bytes(size))
                    self.assertEqual(offsets[-1] + counts[-1], len(data))
                    with Image.open(path) as image:
                        self.assertEqual(image.size, (1, height))
                        self.assertEqual(image.convert("RGB").getextrema(), ((0, 0),) * 3)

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
                        self.assertEqual(image.tag_v2[273][0] + image.tag_v2[279][0],
                                         path.stat().st_size)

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
                    self.assertEqual(tags[347][0], 7)
                    tables_size, tables_offset = tags[347][1:]
                    tables = data[tables_offset:tables_offset + tables_size]
                    self.assertEqual(tables[:2], b"\xff\xd8")
                    self.assertEqual(tables[-2:], b"\xff\xd9")
                    self.assertEqual(set(jpeg_header_markers(tables)), {0xC4, 0xDB, 0xD9})
                    self.assertEqual(tags[530], (3, 2, 0x00010001))
                    self.check_reference_black_white(data, tags, jpeg=True)
                    offset = tags[273][2]
                    size = tags[279][2]
                    self.assertEqual(offset + size, len(data))
                    self.assertGreaterEqual(offset, tables_offset + tables_size)
                    self.assertEqual(offset % 2, 0)
                    strip = data[offset:offset + size]
                    self.assertEqual(strip[:2], b"\xff\xd8")
                    self.assertEqual(strip[-2:], b"\xff\xd9")
                    self.assertTrue({0xC4, 0xDB}.isdisjoint(jpeg_header_markers(strip)))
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
                    with Image.open(io.BytesIO(tables[:-2] + strip[2:])) as jpeg:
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
                        self.assertEqual(tiff.tag_v2[347], tables)
                        self.assertEqual(tiff.tag_v2[532], (0, 255, 128, 255, 128, 255))
                        self.assertEqual(tiff.convert("RGB").getextrema(), ((0, 0),) * 3)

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

    def test_split_rejects_invalid_jpeg(self):
        for data in (b"", b"\xff\xd8\xff\xd9", b"\xff\xd8\xff\xdb\x00\x01\xff\xd9"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                split_jpeg_tables(data)


if __name__ == "__main__":
    unittest.main()
