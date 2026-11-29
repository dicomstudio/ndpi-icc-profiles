import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from PIL import Image, ImageCms

import compare_tiff_with_spatial_diff as comparison


class TestSpatialComparison(unittest.TestCase):
    def test_compare_reports_offset_and_both_rmse_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "srgb.icc"
            profile.write_bytes(
                ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
            )
            reference = Image.new("RGB", (40, 40))
            for y in range(0, 40, 8):
                for x in range(0, 40, 8):
                    reference.paste(
                        (x * 5, y * 5, 120), (x, y, x + 8, y + 8)
                    )
            exported = Image.new("RGB", (52, 48), (1, 2, 3))
            exported.paste(reference, (6, 4))
            reference_path = root / "reference.tiff"
            exported_path = root / "exported.tiff"
            reference.save(reference_path)
            exported.save(exported_path)

            output = StringIO()
            with redirect_stdout(output):
                comparison.compare(profile, reference_path, exported_path)

            self.assertIn("Spatial offset (x, y): (6, 4) pixels", output.getvalue())
            self.assertIn("Approximate scale (x, y): (1.000000, 1.000000)", output.getvalue())
            self.assertIn("Aligned full-image RMSE (bilinear): 0.000000%", output.getvalue())
            self.assertIn("block-center RMSE (16 samples): 0.000000%", output.getvalue())

    def test_rmse_percentage_uses_full_eight_bit_range(self) -> None:
        black = Image.new("RGB", (2, 2), "black")
        white = Image.new("RGB", (2, 2), "white")
        self.assertEqual(comparison.rmse_percentage(black, white), 100.0)

    def test_block_centers_account_for_scale_and_offset(self) -> None:
        reference = Image.new("RGB", (48, 48))
        for y in range(0, 48, 8):
            for x in range(0, 48, 8):
                reference.paste((x * 4, y * 4, 100), (x, y, x + 8, y + 8))
        exported = Image.new("RGB", (44, 44), (1, 2, 3))
        exported.paste(reference.resize((36, 36), Image.Resampling.NEAREST), (4, 4))
        bounds = comparison.find_image_bounds(exported)
        value, count = comparison.block_center_rmse_percentage(
            reference, reference, exported, bounds
        )
        self.assertEqual(bounds, (4, 4, 40, 40))
        self.assertEqual(count, 25)
        self.assertEqual(value, 0)

    def test_unavailable_block_centers_and_ambiguous_background(self) -> None:
        reference = Image.new("RGB", (16, 16), "black")
        reference.putpixel((0, 0), (1, 1, 1))
        value, count = comparison.block_center_rmse_percentage(
            reference, reference, reference, (0, 0, 16, 16)
        )
        self.assertIsNone(value)
        self.assertEqual(count, 0)
        with self.assertRaisesRegex(ValueError, "corners"):
            comparison.find_image_bounds(reference)
        with self.assertRaisesRegex(ValueError, "only the background"):
            comparison.find_image_bounds(Image.new("RGB", (16, 16)))


if __name__ == "__main__":
    unittest.main()
