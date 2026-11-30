import contextlib
from io import StringIO
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

import generate_scanner_matrix as matrix


class TestScannerMatrix(unittest.TestCase):
    def test_generate_inspect_resume_and_summarize(self):
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(StringIO()):
            root = Path(directory)
            data = root / "scanners"
            models = ("C13210", "C13140", "UNKNOWN")
            with patch.object(matrix, "MODELS", models):
                matrix.generate(data, "64,64")
                matrix.generate(data, "64,64")
                with self.assertRaisesRegex(ValueError, "differs"):
                    matrix.generate(data, "128,128")

            with Image.open(data / "source.tiff") as image:
                self.assertEqual(image.tag_v2[259], 7)
                self.assertEqual(set(image.convert("RGB").tobytes()), {0})
            for index, model in enumerate(models, 1):
                raw = (data / f"case-{index:03d}" / "slide.ndpi").read_bytes()
                ifd = struct.unpack_from("<I", raw, 4)[0]
                count = struct.unpack_from("<H", raw, ifd)[0]
                tags = {
                    tag: (kind, size, value)
                    for tag, kind, size, value in (
                        struct.unpack_from("<HHII", raw, ifd + 2 + 12 * i)
                        for i in range(count)
                    )
                }
                self.assertEqual(tags[259][2] & 0xFFFF, 7)
                self.assertEqual(raw[tags[272][2]:tags[272][2] + tags[272][1]], model.encode() + b"\0")
                self.assertIn(65428, tags)

            output = root / "SCANNERS.json"
            with self.assertRaisesRegex(ValueError, "complete all inspections"):
                matrix.summarize(data, output, False)
            self.assertFalse(output.exists())

            calls = []
            legacy_result = data / "case-001" / "info-controls.json"
            legacy_result.write_text(json.dumps({
                "info": {"Scanner model": "old OCR result"},
                "controls": {},
            }), encoding="utf-8")

            def fake_driver(command, log, timeout=None, capture=False):
                self.assertIn("--scanner-model-from-clipboard", command)
                self.assertTrue(capture)
                case = Path(command[-1]).parent.name
                calls.append(case)
                if case == "case-002" and calls.count(case) == 1:
                    raise RuntimeError("interrupted")
                reported = {
                    "case-001": "NanoZoomer S60 (C13210)",
                    "case-002": "NanoZoomer S60 (C13140)",
                    "case-003": "UNKNOWN",
                }[case]
                return json.dumps({"Scanner model": reported})

            with patch.object(matrix, "run_command", fake_driver):
                with self.assertRaisesRegex(RuntimeError, "interrupted"):
                    matrix.inspect(data, sys.executable, 10)
                matrix.inspect(data, sys.executable, 10)
            self.assertEqual(calls, ["case-001", "case-002", "case-002", "case-003"])
            matrix.summarize(data, output, False)
            self.assertEqual(json.loads(output.read_text(encoding="utf-8")), {
                "NanoZoomer S60": ["C13210", "C13140"],
            })
            with self.assertRaises(FileExistsError):
                matrix.summarize(data, output, False)

            result = data / "case-001" / "scanner-model.json"
            result.write_text(json.dumps({
                "Scanner model": "NanoZoomer S60 (wrong)",
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unexpected Scanner model"):
                matrix.summarize(data, output, True)
            self.assertIn("NanoZoomer S60", output.read_text(encoding="utf-8"))

    def test_scanner_model_result_requires_a_model(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "info.json"
            for result in (
                {},
                {"Scanner model": ""},
            ):
                path.write_text(json.dumps(result), encoding="utf-8")
                with self.subTest(result=result), self.assertRaises(ValueError):
                    matrix.read_scanner_model(path, "C13210")

    def test_rejects_mismatched_copied_model(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "info.json"
            for reported in (
                "NanoZoomer S360MD (C13220-1 IMDJ)",
                "NanoZoomer S540MD (C17400-OOMD)",
            ):
                path.write_text(json.dumps({"Scanner model": reported}), encoding="utf-8")
                with self.subTest(reported=reported), self.assertRaisesRegex(
                    ValueError, "unexpected Scanner model"
                ):
                    matrix.read_scanner_model(path, "C13220-11MDJ")


if __name__ == "__main__":
    unittest.main()
