import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parent.parent / "generate_tiff.py"


class TestGenerateTiff(unittest.TestCase):
    def run_tool(self, path, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(path), *args],
            capture_output=True,
            text=True,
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
        self.assertEqual(tags[277], (3, 1, 3))
        self.assertEqual(tags[258][:2], (3, 3))
        self.assertEqual(struct.unpack_from("<3H", data, tags[258][2]), (8, 8, 8))
        self.assertEqual(tags[532][:2], (4, 6))
        self.assertEqual(
            struct.unpack_from("<6I", data, tags[532][2]), (0, 255, 0, 255, 0, 255)
        )
        self.assertEqual(struct.unpack_from("<I", data, 10 + 12 * count)[0], 0)
        self.assertEqual(tags[273][:2], (4, 1))
        self.assertEqual(tags[279], (4, 1, width * height * 3))
        self.assertEqual(data[tags[273][2]:], bytes(width * height * 3))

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

    def test_existing_file_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.tif"
            path.write_bytes(b"existing")
            result = self.run_tool(path, "--size", "1,1")
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_bytes(), b"existing")


if __name__ == "__main__":
    unittest.main()
