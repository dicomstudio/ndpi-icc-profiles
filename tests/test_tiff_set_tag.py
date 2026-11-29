import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parent.parent / "tiff-set-tag.py"


def make_tiff(endian="<", ndpi=False, bigtiff=False, bad_last=False, loop=False):
    marker = b"II" if endian == "<" else b"MM"
    pack = lambda fmt, *values: struct.pack(endian + fmt, *values)
    if bigtiff:
        header = marker + pack("HHHQ", 43, 8, 0, 16)
        count_fmt, entry_fmt, next_fmt = "Q", "HHQQ", "Q"
    else:
        header = marker + pack("H", 42) + pack("Q" if ndpi else "I", 12 if ndpi else 8)
        count_fmt, entry_fmt, next_fmt = "H", "HHII", "Q" if ndpi else "I"
    directories = []
    for index in range(3):
        entries = [(256, 4, 1, 123)]
        if ndpi:
            entries.append((65420, 3, 1, 1))
        if index != 1:
            entries.append((65428, 2 if bad_last and index == 2 else 4, 1, 10 + index))
        directories.append(entries)
    offsets = []
    offset = len(header)
    for entries in directories:
        offsets.append(offset)
        offset += (struct.calcsize(endian + count_fmt)
                   + len(entries) * struct.calcsize(endian + entry_fmt))
        offset += struct.calcsize(endian + next_fmt) + (4 * len(entries) if ndpi else 0)
    data = bytearray(header)
    for index, entries in enumerate(directories):
        data.extend(pack(count_fmt, len(entries)))
        for entry in entries:
            if bigtiff and endian == ">":
                data.extend(pack("HHQ", *entry[:3]))
                data.extend(pack("I", entry[3]) + b"\0" * 4)
            else:
                data.extend(pack(entry_fmt, *entry))
        next_dir = offsets[index + 1] if index < 2 else offsets[0] if loop else 0
        data.extend(pack(next_fmt, next_dir))
        if ndpi:
            for entry in entries:
                data.extend(pack("I", 1 if entry[0] == 65428 else 0))
    return bytes(data)


class TestTiffSetTag(unittest.TestCase):
    def run_tool(self, data, *args):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "slide.ndpi"
            path.write_bytes(data)
            result = subprocess.run(
                [sys.executable, str(SCRIPT), str(path), *args],
                capture_output=True,
                text=True,
            )
            return result, path.read_bytes()

    def test_updates_existing_ndpi_values_and_extensions(self):
        original = make_tiff(ndpi=True)
        result, changed = self.run_tool(original, "65428", "0x12345678")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("2 directories", result.stdout)
        self.assertIn("directories: 1", result.stderr)
        expected = bytearray(original)
        for old in (10, 12):
            entry = struct.pack("<HHII", 65428, 4, 1, old)
            position = original.index(entry)
            expected[position + 8:position + 12] = struct.pack("<I", 0x12345678)
            # The tag is the last entry in its directory.
            extension = position + 12 + 8 + 4 * 2
            expected[extension:extension + 4] = b"\0" * 4
        self.assertEqual(changed, expected)

    def test_classic_and_bigtiff_byte_orders(self):
        for endian in ("<", ">"):
            for bigtiff in (False, True):
                with self.subTest(endian=endian, bigtiff=bigtiff):
                    original = make_tiff(endian=endian, bigtiff=bigtiff)
                    result, changed = self.run_tool(original, "65428", "42")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    entry_fmt = endian + ("HHQQ" if bigtiff else "HHII")
                    expected = bytearray(original)
                    for old in (10, 12):
                        if bigtiff and endian == ">":
                            entry = struct.pack(">HHQI", 65428, 4, 1, old) + b"\0" * 4
                        else:
                            entry = struct.pack(entry_fmt, 65428, 4, 1, old)
                        pos = original.index(entry)
                        value_offset = pos + (12 if bigtiff else 8)
                        expected[value_offset:value_offset + 4] = struct.pack(
                            endian + "I", 42
                        )
                    self.assertEqual(changed, expected)

    def test_invalid_input_never_writes_earlier_directories(self):
        for original, args in (
            (make_tiff(ndpi=True, bad_last=True), ("65428", "42")),
            (make_tiff(ndpi=True, loop=True), ("65428", "42")),
            (make_tiff(ndpi=True), ("65428", "4294967296")),
            (make_tiff(ndpi=True)[:-1], ("65428", "42")),
            (make_tiff(ndpi=True), ("12345", "42")),
        ):
            with self.subTest(args=args, size=len(original)):
                result, changed = self.run_tool(original, *args)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(result.stderr)
                self.assertEqual(changed, original)


if __name__ == "__main__":
    unittest.main()
