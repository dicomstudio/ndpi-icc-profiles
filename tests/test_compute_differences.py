import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

from compute_differences import compute_rmse


SCRIPT = Path(__file__).resolve().parent.parent / "compute_differences.py"


class ComputeDifferencesTests(unittest.TestCase):
    def save_image(self, path, size, pixels):
        image = Image.new("RGB", size)
        image.putdata(pixels)
        image.save(path, format="TIFF")
        image.close()

    def test_computes_rgb_rmse_and_prints_it(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "one.tiff"
            second = Path(directory) / "second.tiff"
            pixels = [(0, 0, 0), (0, 0, 0)]
            self.save_image(first, (2, 1), pixels)
            self.save_image(second, (2, 1), [(3, 4, 0), (0, 0, 0)])

            expected = math.sqrt(25 / 6)
            self.assertAlmostEqual(compute_rmse(first, second), expected)
            result = subprocess.run(
                [sys.executable, str(SCRIPT), str(first), str(second)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                result.stdout.strip(),
                f"RGB RMSE (8-bit scale 0-255): {expected:.6f} / 255 "
                f"({expected / 255 * 100:.2f}% of maximum; 0 = identical)",
            )

    def test_rejects_different_dimensions(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "one.tiff"
            second = Path(directory) / "second.tiff"
            self.save_image(first, (1, 1), [(0, 0, 0)])
            self.save_image(second, (2, 1), [(0, 0, 0)] * 2)

            with self.assertRaisesRegex(ValueError, "dimensions differ"):
                compute_rmse(first, second)

    def test_applies_icc_profile_to_first_image(self):
        from unittest import mock

        from PIL import ImageCms, ImageOps

        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "one.tiff"
            second = Path(directory) / "second.tiff"
            profile = Path(directory) / "srgb.icc"
            profile.write_bytes(
                ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
            )
            self.save_image(first, (1, 1), [(200, 100, 50)])
            self.save_image(second, (1, 1), [(200, 100, 50)])
            self.assertEqual(compute_rmse(first, second, profile), 0.0)

            with mock.patch.object(
                ImageCms, "applyTransform", lambda image, _: ImageOps.invert(image)
            ):
                self.assertAlmostEqual(
                    compute_rmse(first, second, profile),
                    math.sqrt(((55 - 200) ** 2 + (155 - 100) ** 2 + (205 - 50) ** 2) / 3),
                )

            with self.assertRaisesRegex(ValueError, "Invalid ICC profile"):
                compute_rmse(first, second, first)

    def test_compares_jpeg_and_uncompressed_tiff(self):
        with tempfile.TemporaryDirectory() as directory:
            jpeg = Path(directory) / "jpeg.tiff"
            uncompressed = Path(directory) / "rgb.tiff"
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT.parent / "generate_tiff.py"),
                    str(jpeg),
                    "--size",
                    "17,19",
                    "--jpeg",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.save_image(uncompressed, (17, 19), [(0, 0, 0)] * (17 * 19))
            self.assertEqual(compute_rmse(jpeg, uncompressed), 0.0)


if __name__ == "__main__":
    unittest.main()
