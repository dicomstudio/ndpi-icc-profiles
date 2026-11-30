#!/usr/bin/env python3
"""Compare an ICC-transformed TIFF with a rendered TIFF export."""

import argparse
import math
from pathlib import Path
from typing import Optional, Tuple

from PIL import Image, ImageChops, ImageCms, ImageStat


def open_rgb_tiff(path: Path) -> Image.Image:
    with Image.open(path) as image:
        if image.format != "TIFF" or image.n_frames != 1:
            raise ValueError(f"{path} must be a single-image TIFF")
        return image.convert("RGB")


def find_image_bounds(image: Image.Image) -> Tuple[int, int, int, int]:
    width, height = image.size
    background = image.getpixel((0, 0))
    if any(
        image.getpixel(position) != background
        for position in ((width - 1, 0), (0, height - 1), (width - 1, height - 1))
    ):
        raise ValueError("export corners do not have a uniform background")
    background_image = Image.new("RGB", image.size, background)
    bounds = ImageChops.difference(image, background_image).getbbox()
    if bounds is None:
        raise ValueError("export contains only the background color")
    return bounds


def rmse_percentage(first: Image.Image, second: Image.Image) -> float:
    if first.size != second.size or first.mode != "RGB" or second.mode != "RGB":
        raise ValueError("RMSE requires equally sized RGB images")
    difference = ImageChops.difference(first, second)
    squared_error = sum(ImageStat.Stat(difference).sum2)
    return 100 * math.sqrt(squared_error / (first.width * first.height * 3)) / 255


def block_center_rmse_percentage(
    reference: Image.Image,
    converted: Image.Image,
    exported: Image.Image,
    bounds: Tuple[int, int, int, int],
) -> Tuple[Optional[float], int]:
    left, top, right, bottom = bounds
    width, height = right - left, bottom - top
    squared_error = 0
    count = 0
    for y in range(4, reference.height - 4, 8):
        for x in range(4, reference.width - 4, 8):
            block = reference.crop((x - 4, y - 4, x + 4, y + 4))
            if any(low != high for low, high in block.getextrema()):
                continue
            export_x = round(left + x * width / reference.width)
            export_y = round(top + y * height / reference.height)
            if export_x >= right or export_y >= bottom:
                continue
            expected = converted.getpixel((x, y))
            actual = exported.getpixel((export_x, export_y))
            squared_error += sum((a - b) ** 2 for a, b in zip(expected, actual))
            count += 1
    if not count:
        return None, 0
    return 100 * math.sqrt(squared_error / (3 * count)) / 255, count


def compare(
    profile_path: Path, reference_path: Path, exported_path: Path
) -> Tuple[float, Optional[float], int]:
    reference = open_rgb_tiff(reference_path)
    exported = open_rgb_tiff(exported_path)
    transform = ImageCms.buildTransform(
        ImageCms.getOpenProfile(str(profile_path)),
        ImageCms.createProfile("sRGB"),
        "RGB",
        "RGB",
        renderingIntent=ImageCms.Intent.PERCEPTUAL,
    )
    converted = ImageCms.applyTransform(reference, transform)
    left, top, right, bottom = bounds = find_image_bounds(exported)
    width, height = right - left, bottom - top
    resized = converted.resize((width, height), Image.Resampling.BILINEAR)
    full_rmse = rmse_percentage(resized, exported.crop(bounds))
    block_rmse, count = block_center_rmse_percentage(
        reference, converted, exported, bounds
    )

    print(f"Detected content bounds (left, top, right, bottom): {bounds}")
    print(f"Spatial offset (x, y): ({left}, {top}) pixels")
    print(
        f"Approximate scale (x, y): "
        f"({width / reference.width:.6f}, {height / reference.height:.6f})"
    )
    print(f"Aligned full-image RMSE (bilinear): {full_rmse:.6f}%")
    if block_rmse is None:
        print("Solid 8x8 block-center RMSE: unavailable (no qualifying blocks)")
    else:
        print(f"Solid 8x8 block-center RMSE ({count} samples): {block_rmse:.6f}%")
    return full_rmse, block_rmse, count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("icc_profile", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("exported", type=Path)
    args = parser.parse_args()
    try:
        compare(args.icc_profile, args.reference, args.exported)
    except (OSError, ValueError, ImageCms.PyCMSError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
