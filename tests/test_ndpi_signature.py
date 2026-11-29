import io
from pathlib import Path
import struct
import tempfile
import unittest

from ndpi_signature import _signature, find_signatures, repair


class SignatureTests(unittest.TestCase):
    def test_signature_vectors(self):
        for count, expected in ((10, 0xA40E562A), (50, 0xE08E3ECB)):
            offsets = [20 + i * 100 for i in range(count)]
            data = bytes((i * 13 + 7) % 256 for i in range(offsets[-1] + 100))
            with self.subTest(count=count):
                self.assertEqual(_signature(io.BytesIO(data), len(data), 0, len(data), offsets), expected)

    def test_repair_copies_only_signature_and_refuses_overwrite(self):
        count = 50
        offsets = [20 + i * 100 for i in range(count)]
        image = bytes((i * 13 + 7) % 256 for i in range(offsets[-1] + 100))
        image_offset = 256
        index_offset = image_offset + len(image)
        tags = [(273, 4, 1, image_offset), (279, 4, 1, len(image)),
                (65426, 4, count, index_offset), (65428, 4, 1, 0)]
        header = b"II\x2a\x00" + struct.pack("<I", 8)
        directory = struct.pack("<H", len(tags))
        directory += b"".join(struct.pack("<HHII", *entry) for entry in tags)
        directory += struct.pack("<I", 0)
        contents = (header + directory).ljust(image_offset, b"\0")
        contents += image + struct.pack(f"<{count}I", *offsets)
        with tempfile.TemporaryDirectory() as temp:
            source, target = Path(temp) / "source.ndpi", Path(temp) / "fixed.ndpi"
            source.write_bytes(contents)
            changes = repair(source, target)
            self.assertEqual(changes, [(54, 0, 0xE08E3ECB)])
            expected = bytearray(contents)
            struct.pack_into("<I", expected, 54, 0xE08E3ECB)
            self.assertEqual(target.read_bytes(), expected)
            self.assertEqual(source.read_bytes(), contents)
            with self.assertRaises(FileExistsError):
                repair(source, target)

    def test_rejects_bad_interval_and_directory_cycle(self):
        with self.assertRaisesRegex(ValueError, "Invalid JPEG restart interval"):
            _signature(io.BytesIO(b"\0" * 100), 100, 0, 100, [0] * 6)
        with self.assertRaisesRegex(ValueError, "Cycle"):
            find_signatures(io.BytesIO(b"II\x2a\x00\x08\x00\x00\x00\x00\x00\x08\x00\x00\x00"))


if __name__ == "__main__":
    unittest.main()
