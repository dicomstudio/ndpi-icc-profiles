# ndpi-icc-profiles

Extract ICC profiles from a user-mode minidump:

```sh
poetry install
poetry run extract-icc-profiles path\to\file.dmp path\to\profiles
```

Profiles with an NDP.view identifier are written using that name, such as
`C13210_MI_00.icc`. Other profiles are named from their ICC description, so
generic profiles such as sRGB profiles are included too. Identical profile data
associated with multiple identifiers is written under each identifier. The
command exits with a nonzero status if no profiles are extracted.
The output directory is created if needed; existing files with the same names
are overwritten.

## Build a data-only wheel

Use `non_free.py` to package one or more local ICC files without adding Python
modules to the wheel:

```sh
python non_free.py --name ndpi-icc-profiles-nonfree --version 0.1.0 --output-dir dist *.icc
```

The script checks the ICC header, preserves each filename, and writes a
`py3-none-any` wheel. Use `--force` to replace an existing wheel. The default
wheel metadata does not declare a license; pass `--license` only when you know
the correct license label.

### Generate a TIFF

Generate an uncompressed, 8-bit RGB Classic TIFF (black by default):

```powershell
poetry run generate-tiff .\black.tif
```

Use `--bit-depth 8|16` to choose the bits per sample (default: 8). Sixteen-bit
output is currently limited to black, uncompressed images; it can be tiled but
cannot be combined with `--rgb`, `--jpeg`, or `--round-trippable-rgb`.

Use `--grayscale` for a single-sample black image instead of RGB, for example:

```powershell
poetry run generate-tiff --grayscale --bit-depth 16 --tile 256,256 gray16.tiff
```

Grayscale supports uncompressed strips or tiles at either bit depth and JPEG
at 8 bits. It cannot be combined with `--rgb` or `--round-trippable-rgb`.

Use `--tile TW,TL` (for example, `--tile 256,256`) to write tiled output.
Tile dimensions must be multiples of 16; tiled output cannot be combined with
`--jpeg` or `--round-trippable-rgb`.

Use `--rgb` to fill the image with a row-major color ramp through packed
24-bit RGB values, from `0x000000` to `0xFFFFFF`. The fixed step is based on
the image's pixel count (`0xFFFFFF / (pixel_count - 1)`, rounded to the
nearest packed value); a one-pixel image is black. Unlike a grayscale ramp,
the RGB channels vary independently across the image. This works with
uncompressed, JPEG, and tiled output. JPEG compression can alter the ramp's
pixel values; tiled TIFF output can be converted losslessly to JPEG XR by
`tiff2ndpi`.

Add `--jpeg` to use JPEG compression for the image strip, with YCbCr 4:4:4
for RGB images or a single grayscale component, and quality 100. JPEG output
includes restart markers and
requires at least six 8x8 MCU blocks. Pillow generates the JPEG data; the
complete JPEG bitstream is written to the strip without a separate JPEGTables
tag (347).
`--round-trippable-rgb` is a JPEG-only workaround (a hack), not a general
image-quality mode; it implies `--jpeg` and is only valid for JPEG output.
The script samples the RGB space using at most one candidate per actual MCU,
keeps only tuples that Pillow's JPEG decoder round-trips exactly, and cycles
those tuples across the MCU grid. It verifies the final JPEG pixels before
writing the TIFF.
The uncompressed mode uses only the Python standard library.

### Set a TIFF tag

The local `tiff-set-tag.py` script sets existing scalar integer tags in
every directory of a TIFF or NDPI file. For example:

```powershell
python .\tiff-set-tag.py .\slide.ndpi 65428 0
```

The file is modified in place; make a backup first. Values may be decimal or
prefixed with `0x` for hexadecimal. Directories without the tag are reported
and left unchanged; the tool does not add tags. It validates the directory
chain and matching tag types before writing. Tag 65428 is an unsigned
32-bit integer in the inspected NDPI samples.

### Add or repair an NDPI image signature

The NDP.view2 investigation was undertaken to support interoperability with
independently developed software, in the context of Article L122-6-1 of the
French Intellectual Property Code. The article sets conditions and limits on
software analysis and the use of information obtained; its applicability
depends on the circumstances.

For the supported NDPI layout, tag 65428 is an image signature derived from
JPEG bytes selected using the restart offsets in tag 65426. It is not a
checksum of the complete image. By default, `tiff2ndpi` writes tag 65428 as
zero; pass `--authcode` to calculate the image signature:

```powershell
poetry run tiff2ndpi .\copy.ndpi .\copy-repaired.ndpi --authcode
```

For an uncompressed tiled grayscale or RGB TIFF, `tiff2ndpi` encodes each tile as JPEG XR
and writes compression tag 259 as 22610. For example:

```powershell
poetry run tiff2ndpi --model C13210 --force .\black.tiff .\black.ndpi
```

The output must not already exist unless `--force` is provided. For files with existing signatures, the
script updates tag 65428 and skips directories without it. If no signature
exists, it can add tags 65426 and 65428 to a single-directory TIFF containing
one baseline YCbCr 4:4:4 JPEG strip with at least six restart intervals, such
as a TIFF generated with `generate-tiff --jpeg`. It validates the JPEG DRI
and RST markers and copies the JPEG data unchanged; it does not re-encode.
Older generated TIFFs without restart markers must be regenerated. It can also
convert a single-directory, uncompressed 8-bit or 16-bit unsigned black-is-zero
grayscale or RGB tiled TIFF
to lossless JPEG XR tiles (compression 22610) using `imagecodecs`; `--authcode`
is not supported for JPEG XR output.

For 16-bit grayscale tiled input, `--compat` writes TIFF metadata reporting
8-bit RGB (BitsPerSample 8,8,8, SamplesPerPixel 3, RGB photometric
interpretation) for NDP.view compatibility. The JPEG XR tiles remain lossless
16-bit grayscale; the metadata deliberately misrepresents their contents and
other TIFF readers may not handle the output. The flag is rejected for other
input layouts. On success, the command prints a warning describing the
metadata and the actual tile format.

```powershell
poetry run tiff2ndpi --model C13210 --compat --force .\gray16.tiff .\gray16.ndpi
```

The script supports little-endian Classic TIFF files smaller than 4 GiB. JPEG
strip inputs require scalar LONG strip offset and size tags; tiled inputs must
be uncompressed, unsigned 8-bit or 16-bit black-is-zero grayscale or RGB. It rejects 64-bit restart-offset
tables and other unsupported layouts. Adding the signature does not add other NDPI metadata or
guarantee compatibility with NDPI viewers. The script does not repair damaged
JPEG data or restart tables.

When adding tags to a generated TIFF, the script also writes tag 65421 as a
single FLOAT value of 1.0 (SourceLens/magnification).
It adds Model (tag 272) as an ASCII string, defaulting to `NONE`; use
`--model VALUE` to specify another ASCII value. It also adds XResolution and
YResolution as 1/1 RATIONAL values and sets ResolutionUnit to inches.
Use `--filter_set VALUE` to add FilterSet (tag 65434) as a null-terminated
ASCII string when adding NDPI metadata. Passing it for an already-signed NDPI
is rejected; those files are only signature-updated. Following
[Hamamatsu's NDPi format](https://nanozoomer.hamamatsu.com/eu/en/SDK-API/Our-file-format.html),
the Model and FilterSet strings are stored outside the IFD even when they are
short enough to fit inline.

Use `--capture_mode LONG` to add or replace CaptureMode (tag 65441) as a
single unsigned 32-bit LONG when adding NDPI metadata. Values range from 0
to 4294967295. As with `--filter_set`, it is rejected for already-signed
files.

In NDP.view2 2.10.0.18 (executable SHA-256
`c39cdbfbd353ec4db1e14d9b756a93dcc3db90aab5008665494430ee52578807`),
the tile-error handlers reference `[ErrorLoadingTile]` at preferred virtual
addresses `0x141748c28` and `0x141748a38`. The displayed English text is in
`languages\English.lan`. The tag reader at `0x1413d5430` builds an index
object; `0x1413cd9c0` compares the stored signature with the result of
`0x1413cddd0`, reporting `invalid image signature` on mismatch.

The calculation samples four bytes within selected restart intervals, XORs
them with `1d 6e db 2a`, and concatenates them in that order. For fewer than
44 offsets, the fourth input byte is zero and the viewer compares only the
upper 24 bits. The script writes the resulting low byte `0x2a` in that case;
the original low byte cannot be recovered from this comparison.

## Compare an export with its source

```powershell
poetry run python .\compare_tiff_with_spatial_diff.py .\C13210_MI_00.icc .\colors_small.tiff .\colors_small_on.tiff
```

The script converts the reference from the supplied ICC profile to sRGB using
the perceptual rendering intent. It assumes the export has a solid background
whose color appears at all four corners, and estimates the rendered image
bounds, offset and scale from pixels different from that background. This is
not general-purpose image registration: image content matching the background,
other borders, or a cropped or translated image can produce misleading bounds.
Exports without matching corner colors are rejected.

It reports RMSE as a percentage of the 8-bit RGB maximum. The full-image RMSE
compares the cropped export with the converted reference resized using bilinear
interpolation; it includes differences caused by the viewer's rendering.
For the synthetic test image with solid 8x8 color blocks, it also reports RMSE
at corresponding block centers, excluding non-solid blocks. This sampled
metric does not measure the error of the complete image.
