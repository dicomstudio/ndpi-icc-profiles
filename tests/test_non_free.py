import base64
import csv
import hashlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from non_free import build_wheel


def minimal_icc():
    data = bytearray(128)
    data[:4] = (128).to_bytes(4, "big")
    data[36:40] = b"acsp"
    return bytes(data)


class WheelBuilderTests(unittest.TestCase):
    def test_builds_data_only_wheel_with_record(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "C10000_MI_00.icc"
            source.write_bytes(minimal_icc())

            wheel_path, count = build_wheel(
                [str(source)],
                output_dir=root / "dist",
                name="Example-profiles",
                version="1.2.3",
            )

            self.assertEqual(count, 1)
            with zipfile.ZipFile(wheel_path) as wheel:
                entries = wheel.namelist()
                profile_path = "example_profiles/C10000_MI_00.icc"
                self.assertIn(profile_path, entries)
                self.assertFalse(any(entry.endswith(".py") for entry in entries))

                record_path = "example_profiles-1.2.3.dist-info/RECORD"
                rows = csv.reader(
                    io.StringIO(wheel.read(record_path).decode("utf-8"))
                )
                records = {row[0]: row[1:] for row in rows}
                profile_bytes = wheel.read(profile_path)
                digest = base64.urlsafe_b64encode(
                    hashlib.sha256(profile_bytes).digest()
                ).rstrip(b"=").decode("ascii")
                self.assertEqual(
                    records[profile_path], [f"sha256={digest}", "128"]
                )

    def test_rejects_non_icc_content(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "not-really.icc"
            source.write_bytes(b"not an ICC profile")

            with self.assertRaises(ValueError):
                build_wheel([str(source)], output_dir=Path(temp_dir) / "dist")

    def test_rejects_case_insensitive_filename_collisions(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            first = root / "one" / "Profile.icc"
            second = root / "two" / "profile.icc"
            first.parent.mkdir()
            second.parent.mkdir()
            first.write_bytes(minimal_icc())
            second.write_bytes(minimal_icc())

            with self.assertRaises(ValueError):
                build_wheel(
                    [str(first), str(second)], output_dir=root / "dist"
                )

    def test_does_not_replace_existing_wheel_without_force(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "profile.icc"
            source.write_bytes(minimal_icc())
            output_dir = root / "dist"
            build_wheel([str(source)], output_dir=output_dir)

            with self.assertRaises(FileExistsError):
                build_wheel([str(source)], output_dir=output_dir)


if __name__ == "__main__":
    unittest.main()
