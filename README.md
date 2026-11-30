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

Extract the built-in profiles directly from a viewer executable instead:

```powershell
poetry run extract-icc-profiles "C:\Program Files\Hamamatsu\NDP.view\NDPView2.exe" .\profiles
```

Alternatively, pass a ZIP containing `NDPView2.exe`, or the NDP.view setup ZIP:

```powershell
poetry run extract-icc-profiles ".\NDP.view 2.10.0 RUO Setup.zip" .\profiles --allow-setup-execution
```

For a setup ZIP, the flag explicitly allows the ZIP's executable to run with
`/extract` in a temporary directory on Windows, with `RunAsInvoker` to avoid
requesting elevation. **Only use it with a trusted ZIP:** the setup is
executable code and can perform other actions. The extractor does not install
the application. When setup supplies both architectures, it selects the x64
viewer. A ZIP containing `NDPView2.exe`
directly does not require the flag and does not execute it. The ZIP must contain
exactly one matching viewer or, if absent, exactly one setup executable.

This reconstructs ICC profiles from the x64 stack-byte initialization code
observed in NDP.view2 2.10.0.18; other versions or builds may use a different
layout and are not guaranteed to work. It does not execute the viewer.
That version contains eight such profiles; profiles generated only at runtime
are not extracted.
The output directory is created if needed, and existing profile files with
the same names are overwritten. No profiles found results in a nonzero exit.
Input dispatch is case-insensitive by filename extension: `.exe` and `.zip`
use executable extraction; other extensions are treated as minidumps.

#### Executable profile investigation

This analysis was undertaken to support interoperability with independently
developed software, in the context of Article L122-6-1 of the French
Intellectual Property Code. The article sets conditions and limits on software
analysis and the use of information obtained; its applicability depends on the
circumstances. It does not by itself establish permission to redistribute the
extracted profiles.

The observations below concern the x64 NDP.view2 2.10.0.18 executable with
SHA-256 `c39cdbfbd353ec4db1e14d9b756a93dcc3db90aab5008665494430ee52578807`.
Addresses are preferred virtual addresses, not file offsets, and may differ in
other builds or after relocation. The function labels below are descriptive
labels for this investigation, not recovered vendor symbol names.

* **Profile initializer** (`0x140bf5750`): the PE unwind table describes a
  function ending at `0x140d5ddf7` (exclusive). It initializes eight ICC byte
  arrays on the stack using consecutive x64 instructions of the form
  `mov byte ptr [rsp + displacement], immediate`. For example, the C13220 array begins at
  `0x140bf9e82` and ends before `0x140c41082`.
* **Byte-range helper** (`0x141387030`): after an array is initialized, this
  helper stores the supplied start and end pointers as a pair.
* **Byte-range copy helper** (`0x141387220`): the initializer subsequently
  calls this helper with that range; its code allocates storage and copies the
  bytes.
* **Profile-object helper** (`0x1413872b0`) and **entry helper**
  (`0x141387360`): these are called after the byte-range copy. The initializer
  passes a RIP-relative identifier string to them; for C13220, references at
  `0x140c410ff` and `0x140c41133` resolve to `C13220_MI_00` at
  `0x141b95670`. These labels describe the observed calls, not confirmed
  source-level types or APIs.

The executable contains neither the complete local C13220 ICC byte sequence
nor a contiguous `acsp` signature: the ICC bytes are instruction immediates
rather than a standalone resource. `extract-icc-profiles` reconstructs
consecutive stack-byte stores in executable PE sections, validates the ICC
structure and profile, and uses nearby RIP-relative identifier references for
device filenames. Generic profiles are named from their ICC descriptions.
This is a pattern-based static analysis, not a general x64 emulator; changed
compiler output or another storage layout may not be recognized.

For the inspected executable, all eight reconstructed files matched the local
dump-extracted copies byte-for-byte: three generic sRGB profiles and five
device-named files. `C12740_MI_00` and `C13140_MI_00` contain identical ICC
bytes despite their distinct identifiers. The dump also contained an opRGB
profile; its origin was not established by this executable analysis.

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

For an uncompressed tiled image with the same solid 8x8 RGB blocks as
`--round-trippable-rgb`, use `--tile 256,256 --block-rgb`. This uses Pillow's
JPEG probe to select colors, but writes uncompressed tiles. It is intended for
controlled comparisons with JPEG and JPEG XR.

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

## Measure the ICC profile matrix

Edit `MODELS`, `CAPTURE_MODES`, and `COMPRESSIONS` near the top of
`generate_data_matrix.py` to configure the Cartesian product, or replace
`MATRIX` with explicit `(model, capture_mode, compression)` tuples. `None`
means the CaptureMode tag is absent. Defaults cover `NONE` and the five
device models, absent/0/17 capture modes, and JPEG/JPEG XR NDPI compression.
These are test inputs, not claims about supported scanner configurations.

Run the three stages separately from the project directory:

```powershell
poetry run python .\generate_data_matrix.py generate
poetry run python .\generate_data_matrix.py export
poetry run python .\generate_data_matrix.py analyze --profiles .\out
```

Generation writes `data\manifest.json` and one `source.tiff` and `slide.ndpi`
per case. Both compression paths use the same JPEG-round-trippable RGB
blocks; the JPEG XR path starts from uncompressed tiles. Generation can be
rerun with the same matrix and size to resume; it refuses a different matrix
or size in an existing data directory. Use `--data-dir` on each stage to
choose another directory, and `generate --size X,Y` to change dimensions.
Do not modify generated files between stages.

Export requires a working Windows NDP.view2 installation and an
`ndpview-driver` supporting `--allow-partial-info` on PATH. First it runs
`--info --controls --allow-partial-info` for every case and saves the JSON
as `info-controls.json`. The driver's controls inspection clicks Reset.
Then it requests `--colour_profile true`, TIFF format and viewer exit, one
case at a time, only where the JSON reports `"Colour profile": true`. Cases
reporting false or null (disabled) are not exported. Completed inspections
and TIFF exports are checked and skipped on rerun. On failure or interruption,
rerun the same export command; an incomplete temporary export is discarded
before that case is retried. See each case's `commands.txt` for errors.
The default per-operation timeout is 180 seconds; change it with
`export --timeout SECONDS`. A timed-out driver may leave the viewer open;
close it before resuming.

To run a driver checkout without installing it, use
`export --driver path\to\ndpview_driver.py --driver-python path\to\python.exe`.
That Python interpreter must have the driver's dependencies installed.

Analysis requires every inspection and every eligible TIFF export, and writes
`TABLE.md` in the current directory. False and disabled cases are reported as
unavailable. It refuses to overwrite a table without `--force`; `--table`
selects another output path. Candidate `.icc` files are read from the
specified directory, and every candidate below **0.05%** solid-block-center
RMSE is listed. Comparison errors are reported and make the command fail.
Multiple profiles can have indistinguishable transforms, so a match is
evidence for the tested colors, not proof of a unique profile. No match can
also mean the viewer transform or candidate set differs from the assumptions.
Inspect the per-profile comparison files, particularly detected bounds, scale,
sample counts and full-image RMSE. The sampled threshold alone does not measure
the whole image.

## Measure scanner model names

`generate_scanner_matrix.py` tests product numbers in opentile's NDPI scanner
matrix, scanner model IDs listed in NDP.view2, and the five device models used
above. Edit `MODELS` in the script to test a different set; each case has one
Model tag and a black JPEG image. The candidate list is not a claim that every
value is recognized.

Run the stages separately:

```powershell
poetry run python .\generate_scanner_matrix.py generate
poetry run python .\generate_scanner_matrix.py inspect
poetry run python .\generate_scanner_matrix.py summarize
```

Generation writes a manifest, a shared black source TIFF, and one NDPI per case
under `scanners`. Rerunning it resumes the same model list and size; it rejects
a different manifest. Use `--data-dir` on each stage to choose another folder
and `generate --size X,Y` to change the dimensions.

Inspection requires NDP.view2 on Windows and an `ndpview-driver` with
`--scanner-model-from-clipboard` on PATH. It saves the copied scanner model as
JSON in each case's `scanner-model.json`; completed results are validated and
skipped on rerun. This avoids OCR for the scanner model. Use
`inspect --driver path\to\ndpview_driver.py --driver-python path\to\python.exe`
for a checkout, or `inspect --timeout SECONDS` to change the default
180-second timeout. Check `commands.txt` after a failure; a timed out driver
may leave the viewer open. Keep the data path short: a long slide filename can
wrap in NDP.view2's Image Info panel and shift the clipboard click target,
causing it to copy another field (for example, `No`) instead of the scanner
model. If this happens, rerun the stages with a short path, such as
`--data-dir C:\scanner-matrix`.

Summary requires all scanner model results and writes `SCANNERS.json` as
product-name keys with lists of Model tag values, matching opentile's matrix
shape. It includes only results of the form `Product name (Model)` and reports
unchanged Model values as unrecognized, omitting them from the JSON. Missing
or mismatched scanner models are errors. Use `summarize --output PATH` for
another destination and `--force` to replace an existing file.
