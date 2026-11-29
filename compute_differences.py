#!/usr/bin/env python3
"""Compute the RGB pixel RMSE between two TIFF images."""

import argparse
import io
from contextlib import contextmanager
import math
from pathlib import Path
import tempfile


@contextmanager
def _open_rgb_tiff(path, expected_size=None):
    from PIL import Image

    original_limit = Image.MAX_IMAGE_PIXELS
    image = None
    rgb_image = None
    try:
        Image.MAX_IMAGE_PIXELS = None
        image = Image.open(path)
        if image.format != "TIFF":
            raise ValueError(f"{path} is not a TIFF image")
        if image.n_frames != 1:
            raise ValueError(f"{path} must contain exactly one TIFF image")
        if expected_size is not None and image.size != expected_size:
            raise ValueError(
                f"Image dimensions differ: {expected_size} and {image.size}"
            )
        Image.MAX_IMAGE_PIXELS = image.width * image.height
        image.load()
        rgb_image = image if image.mode == "RGB" else image.convert("RGB")
        if rgb_image is not image:
            image.close()
            image = None
        yield rgb_image
    finally:
        try:
            if rgb_image is not None:
                rgb_image.close()
            if image is not None and image is not rgb_image:
                image.close()
        finally:
            Image.MAX_IMAGE_PIXELS = original_limit


def _build_icc_transform(icc_profile):
    from PIL import ImageCms

    try:
        source = ImageCms.ImageCmsProfile(io.BytesIO(Path(icc_profile).read_bytes()))
        return ImageCms.buildTransform(
            source, ImageCms.createProfile("sRGB"), "RGB", "RGB"
        )
    except (ImageCms.PyCMSError, OSError) as error:
        raise ValueError(f"Invalid ICC profile {icc_profile}: {error}") from error


def _write_rgb_rows(image, destination, rows_per_chunk=64, transform=None):
    from PIL import ImageCms

    width, height = image.size
    for top in range(0, height, rows_per_chunk):
        box = (0, top, width, min(top + rows_per_chunk, height))
        rows = image.crop(box)
        try:
            if transform is not None:
                rows = ImageCms.applyTransform(rows, transform)
            destination.write(rows.tobytes())
        finally:
            rows.close()


def compute_rmse(one: Path, second: Path, icc_profile: Path = None) -> float:
    from PIL import Image, ImageChops, ImageStat

    transform = _build_icc_transform(icc_profile) if icc_profile else None
    with tempfile.TemporaryFile(mode="w+b") as first_pixels:
        with _open_rgb_tiff(one) as first:
            first_size = first.size
            _write_rgb_rows(first, first_pixels, transform=transform)

        first_pixels.seek(0)
        squared_error = 0
        with _open_rgb_tiff(second, expected_size=first_size) as other:
            width, height = first_size
            for top in range(0, height, 64):
                band_height = min(64, height - top)
                expected_size = width * band_height * 3
                first_data = first_pixels.read(expected_size)
                if len(first_data) != expected_size:
                    raise OSError("Temporary RGB data ended unexpectedly")
                first_band = Image.frombytes("RGB", (width, band_height), first_data)
                other_band = other.crop((0, top, width, top + band_height))
                difference = ImageChops.difference(first_band, other_band)
                try:
                    squared_error += sum(ImageStat.Stat(difference).sum2)
                finally:
                    first_band.close()
                    other_band.close()
                    difference.close()
            if first_pixels.read(1):
                raise OSError("Temporary RGB data contains unexpected extra bytes")

    return math.sqrt(squared_error / (width * height * 3))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("one", type=Path, help="first TIFF file")
    parser.add_argument("second", type=Path, help="second TIFF file")
    parser.add_argument(
        "--icc-profile",
        type=Path,
        help="existing ICC profile describing the first TIFF; the first image "
        "is converted from this profile to sRGB before computing the RMSE",
    )
    args = parser.parse_args()
    if args.icc_profile is not None and not args.icc_profile.is_file():
        parser.error(f"ICC profile does not exist: {args.icc_profile}")
    try:
        rmse = compute_rmse(args.one, args.second, args.icc_profile)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Error: {error}\n")
    maximum_rmse = 255
    percent_of_maximum = rmse / maximum_rmse * 100
    print(
        f"RGB RMSE (8-bit scale 0-255): {rmse:.6f} / {maximum_rmse} "
        f"({percent_of_maximum:.2f}% of maximum; 0 = identical)"
    )


if __name__ == "__main__":
    main()
