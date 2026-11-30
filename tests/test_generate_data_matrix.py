import contextlib
from io import StringIO
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageCms

import generate_data_matrix as matrix


class TestDataMatrix(unittest.TestCase):
    def test_threshold_is_strict_and_keeps_all_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profiles = [root / name for name in ("first.icc", "second.icc", "boundary.icc")]
            values = [(0.0, 0.0499999, 10), (0.0, 0.0, 10), (0.0, 0.05, 10)]
            with patch.object(matrix.comparison, "compare", side_effect=values):
                matches, best, errors = matrix.measure_profiles(
                    profiles, root / "source.tiff", root / "export.tiff", root
                )
            self.assertEqual([item[0] for item in matches], ["first.icc", "second.icc"])
            self.assertEqual(best, ("second.icc", 0.0, 10))
            self.assertEqual(errors, [])

    def test_generation_export_resume_and_analysis(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(StringIO()):
            root = Path(directory)
            data = root / "data"
            profiles = root / "profiles"
            profiles.mkdir()
            (profiles / "srgb.icc").write_bytes(
                ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
            )
            entries = [
                ("C13210", 17, "jpeg"), ("C13210", None, "jpegxr"),
                ("NONE", 0, "jpeg"), ("NONE", 17, "jpeg"),
            ]
            with patch.object(matrix, "MATRIX", entries):
                matrix.generate(data, "64,64")
                matrix.generate(data, "64,64")
                with self.assertRaisesRegex(ValueError, "differs"):
                    matrix.generate(data, "128,128")

            with Image.open(data / "case-001" / "source.tiff") as jpeg_source:
                jpeg_pixels = jpeg_source.convert("RGB").tobytes()
            with Image.open(data / "case-002" / "source.tiff") as tiled_source:
                self.assertEqual(jpeg_pixels, tiled_source.convert("RGB").tobytes())
            for case, compression, mode in (("case-001", 7, 17), ("case-002", 22610, None)):
                raw = (data / case / "slide.ndpi").read_bytes()
                ifd = struct.unpack_from("<I", raw, 4)[0]
                count = struct.unpack_from("<H", raw, ifd)[0]
                tags = {
                    tag: (kind, size, value)
                    for tag, kind, size, value in (
                        struct.unpack_from("<HHII", raw, ifd + 2 + 12 * index)
                        for index in range(count)
                    )
                }
                self.assertEqual(tags[259][2] & 0xFFFF, compression)
                self.assertEqual(raw[tags[272][2]:tags[272][2] + tags[272][1]], b"C13210\0")
                if mode is None:
                    self.assertNotIn(65441, tags)
                else:
                    self.assertEqual(tags[65441][2], mode)

            table = root / "TABLE.md"
            with self.assertRaisesRegex(ValueError, "complete all inspections"):
                matrix.analyze(data, profiles, table, False)
            self.assertFalse(table.exists())

            calls = []

            def fake_driver(command, log, timeout=None, capture=False):
                if "--info" in command:
                    self.assertIn("--controls", command)
                    self.assertIn("--allow-partial-info", command)
                    self.assertTrue(capture)
                    case = Path(command[-1]).parent.name
                    calls.append(f"inspect-{case}")
                    state = {"case-003": False, "case-004": None}.get(case, True)
                    return json.dumps({"info": {}, "controls": {"Colour profile": state}})
                self.assertIn("--colour_profile", command)
                self.assertEqual(command[command.index("--format") + 1], "tiff")
                self.assertIn("--exit", command)
                pending = Path(command[command.index("--export") + 1])
                calls.append(pending.parent.name)
                if calls.count("case-002") == 1 and pending.parent.name == "case-002":
                    pending.write_bytes(b"partial")
                    raise RuntimeError("viewer failed")
                with Image.open(pending.parent / "source.tiff") as image:
                    image = image.convert("RGB")
                    framed = Image.new("RGB", (image.width + 16, image.height + 16), (1, 2, 3))
                    framed.paste(image, (8, 8))
                    framed.save(pending)

            with patch.object(matrix, "run_command", fake_driver):
                with self.assertRaisesRegex(RuntimeError, "viewer failed"):
                    matrix.export(data, sys.executable)
                self.assertTrue((data / "case-001" / "export.tiff").exists())
                self.assertFalse((data / "case-002" / "export.tiff").exists())
                matrix.export(data, sys.executable)
            self.assertEqual(calls, [
                "inspect-case-001", "inspect-case-002", "inspect-case-003", "inspect-case-004",
                "case-001", "case-002", "case-002",
            ])
            self.assertEqual(matrix.analyze(data, profiles, table, False), 0)
            report = table.read_text(encoding="utf-8")
            self.assertIn("| C13210 | 17 | jpeg | srgb.icc (0.000000000%", report)
            self.assertIn("| C13210 | absent | jpegxr | srgb.icc (0.000000000%", report)
            self.assertIn("| NONE | 0 | jpeg | - | - | Colour profile off |", report)
            self.assertIn("| NONE | 17 | jpeg | - | - | Colour profile disabled |", report)
            with self.assertRaises(FileExistsError):
                matrix.analyze(data, profiles, table, False)

    def test_comparison_error_is_not_a_match(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(matrix.comparison, "compare", side_effect=ValueError("bad bounds")):
                matches, best, errors = matrix.measure_profiles(
                    [root / "broken.icc"], root / "source", root / "export", root
                )
            self.assertEqual(matches, [])
            self.assertIsNone(best)
            self.assertEqual(errors, ["broken.icc: bad bounds"])

    def test_control_json_requires_a_real_boolean_or_null(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "controls.json"
            for value in (0, 1, "true", {}):
                path.write_text(
                    json.dumps({"info": {}, "controls": {"Colour profile": value}}),
                    encoding="utf-8",
                )
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, "invalid Colour"):
                    matrix.read_controls(path)


if __name__ == "__main__":
    unittest.main()
