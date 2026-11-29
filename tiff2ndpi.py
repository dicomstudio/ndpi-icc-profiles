"""Copy TIFF/NDPI files, recalculate signatures, or encode tiled TIFFs as JPEG XR."""

import argparse
import os
from pathlib import Path
import shutil
import struct
import tempfile
from typing import BinaryIO, Dict, List, Optional, Tuple


def _read_at(stream: BinaryIO, offset: int, size: int, file_size: int) -> bytes:
    if offset < 0 or size < 0 or offset + size > file_size:
        raise ValueError(f"Data outside the file at offset {offset:#x}")
    stream.seek(offset)
    data = stream.read(size)
    if len(data) != size:
        raise ValueError(f"Unexpected end of file at offset {offset:#x}")
    return data


def _signature(stream: BinaryIO, file_size: int, image_offset: int,
               image_size: int, offsets: List[int]) -> int:
    count = len(offsets)
    if count < 6:
        raise ValueError("A signature requires at least six restart offsets")
    if count > 0x7FFFFFFF // 80:
        raise ValueError("Restart-offset count exceeds the supported range")
    if image_offset + image_size > file_size:
        raise ValueError("JPEG data extends beyond the file")

    def sample(index: int, percentage: int) -> int:
        start, end = offsets[index:index + 2]
        if start >= end or end > image_size or not 3 <= end - start <= 0x7FFFFFFF:
            raise ValueError(f"Invalid JPEG restart interval at index {index}")
        distance = end - start
        if percentage and distance - 2 > 0x7FFFFFFF // percentage:
            raise ValueError(f"JPEG restart interval at index {index} is too large")
        if percentage == 0:
            position = min(distance - 3, 42)
        else:
            position = min(distance - 3, (distance - 2) * percentage // 100)
        return _read_at(stream, image_offset + start + position, 1, file_size)[0]

    values = [
        sample(count * 72 // 100, 0) ^ 0x1D,
        sample(count * 80 // 100, 75) ^ 0x6E,
        sample(count * 75 // 100, 80) ^ 0xDB,
        (sample(42, 72) if count >= 44 else 0) ^ 0x2A,
    ]
    return int.from_bytes(bytes(values), "big")


def find_signatures(
    stream: BinaryIO, *, require_signatures: bool = True, authcode: bool = False
) -> List[Tuple[int, int, int]]:
    """Return (tag value offset, old value, computed value) for each signed IFD.

    This implementation handles little-endian NDPI files smaller than 4 GiB.
    """
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    if size >= 1 << 32:
        raise ValueError("NDPI files of 4 GiB or larger are not supported")
    header = _read_at(stream, 0, 8, size)
    if header[:4] != b"II\x2a\x00":
        raise ValueError("Expected a little-endian classic TIFF/NDPI file")
    directory = struct.unpack_from("<I", header, 4)[0]
    seen = set()
    results = []
    while directory:
        if directory in seen:
            raise ValueError("Cycle in TIFF directory chain")
        seen.add(directory)
        count = struct.unpack("<H", _read_at(stream, directory, 2, size))[0]
        entries = _read_at(stream, directory + 2, count * 12 + 4, size)
        tags = {}
        duplicates = set()
        for i in range(count):
            tag, field_type, field_count, value = struct.unpack_from("<HHII", entries, i * 12)
            if tag in tags:
                duplicates.add(tag)
            tags[tag] = (field_type, field_count, value, directory + 2 + i * 12 + 8)
        directory = struct.unpack_from("<I", entries, count * 12)[0]
        if 65428 not in tags:
            continue
        if duplicates.intersection((273, 279, 65426, 65428, 65432)):
            raise ValueError("Duplicate signature-related TIFF tag")
        for tag in (273, 279, 65426, 65428):
            if tag not in tags:
                raise ValueError(f"Missing TIFF tag {tag} in signed directory")
        for tag in (273, 279, 65428):
            if tags[tag][:2] != (4, 1):
                raise ValueError(f"TIFF tag {tag} must be a scalar LONG")
        index_type, index_count, index_offset, _ = tags[65426]
        if index_type != 4 or index_count < 6:
            raise ValueError("TIFF tag 65426 must contain at least six LONG offsets")
        if 65432 in tags:
            raise ValueError("64-bit restart offsets are not supported")
        raw = _read_at(stream, index_offset, index_count * 4, size)
        offsets = list(struct.unpack(f"<{index_count}I", raw))
        value_offset, old = tags[65428][3], tags[65428][2]
        new = (
            _signature(stream, size, tags[273][2], tags[279][2], offsets)
            if authcode else 0
        )
        results.append((value_offset, old, new))
    if not results and require_signatures:
        raise ValueError("No TIFF tag 65428 signatures found")
    return results


def _restart_offsets(stream: BinaryIO, start: int, length: int, file_size: int,
                     width: int, height: int) -> List[int]:
    if length < 4 or _read_at(stream, start, 2, file_size) != b"\xff\xd8":
        raise ValueError("Expected a JPEG strip")
    offset = 2
    interval = None
    frame_found = False
    while offset + 4 <= length:
        marker, segment_length = struct.unpack(
            ">HH", _read_at(stream, start + offset, 4, file_size)
        )
        if marker >> 8 != 0xFF or segment_length < 2 or offset + 2 + segment_length > length:
            raise ValueError("Invalid JPEG marker or segment length")
        payload = _read_at(stream, start + offset + 4, segment_length - 2, file_size)
        if marker == 0xFFDD:
            if interval is not None or len(payload) != 2:
                raise ValueError("Invalid JPEG DRI marker")
            interval = struct.unpack(">H", payload)[0]
        elif marker == 0xFFC0:
            if (frame_found or len(payload) != 15 or payload[0] != 8
                    or struct.unpack_from(">HH", payload, 1) != (height, width)
                    or payload[5] != 3 or any(payload[i] != 0x11 for i in (7, 10, 13))):
                raise ValueError("JPEG must be baseline YCbCr 4:4:4 with matching dimensions")
            frame_found = True
        elif marker == 0xFFDA:
            if not frame_found or not interval:
                raise ValueError("JPEG frame or nonzero DRI marker is missing")
            if len(payload) != 10 or payload[0] != 3 or payload[-3:] != b"\x00\x3f\x00":
                raise ValueError("JPEG must contain one baseline interleaved scan")
            offset += 2 + segment_length
            break
        elif 0xFFC1 <= marker <= 0xFFCF and marker not in (0xFFC4, 0xFFC8, 0xFFCC):
            raise ValueError("Unsupported JPEG frame type")
        offset += 2 + segment_length
    else:
        raise ValueError("JPEG scan not found")

    offsets = [offset]
    stream.seek(start + offset)
    remaining = length - offset
    marker_prefix = False
    end_found = False
    while remaining:
        block = stream.read(min(65536, remaining))
        if not block:
            raise ValueError("Truncated JPEG strip")
        for byte in block:
            offset += 1
            if not marker_prefix:
                marker_prefix = byte == 0xFF
            elif byte == 0xFF:
                continue
            elif byte == 0:
                marker_prefix = False
            elif 0xD0 <= byte <= 0xD7:
                if byte != 0xD0 + (len(offsets) - 1) % 8:
                    raise ValueError("Invalid JPEG restart marker sequence")
                offsets.append(offset)
                marker_prefix = False
            elif byte == 0xD9 and offset == length:
                end_found = True
                marker_prefix = False
            else:
                raise ValueError("Unsupported marker in JPEG scan")
        remaining -= len(block)
    if not end_found:
        raise ValueError("JPEG end marker not found")
    blocks = ((width + 7) // 8) * ((height + 7) // 8)
    if len(offsets) != (blocks + interval - 1) // interval:
        raise ValueError("JPEG restart marker count does not match DRI")
    if len(offsets) < 6 or any(b - a < 3 for a, b in zip(offsets, offsets[1:])):
        raise ValueError("JPEG requires at least six valid restart intervals")
    return offsets


def _encode_ascii_tag_value(value: str, tag_name: str) -> bytes:
    if "\0" in value:
        raise ValueError(f"{tag_name} must not contain NUL characters")
    try:
        return value.encode("ascii") + b"\0"
    except UnicodeEncodeError as error:
        raise ValueError(f"{tag_name} must contain only ASCII characters") from error


def _encode_model(model: str) -> bytes:
    return _encode_ascii_tag_value(model, "Model")


def _ascii_tag_entry(tag: int, value: bytes, data_offset: int) -> Tuple[int, int, int, int]:
    return tag, 2, len(value), data_offset


def _add_jpegxr_tiled(
    source: BinaryIO,
    output_path: Path,
    file_size: int,
    entries: List[Tuple[int, int, int, int]],
    tags: Dict[int, Tuple[int, int, int, int]],
    model: bytes,
    filter_set: Optional[bytes],
    force: bool,
    compat: bool,
    capture_mode: Optional[int],
) -> None:
    if file_size >= 1 << 32:
        raise ValueError("NDPI files of 4 GiB or larger are not supported")
    if _read_at(source, 0, 4, file_size) != b"II*\0":
        raise ValueError("Expected a little-endian classic TIFF/NDPI file")
    if 65420 in tags:
        raise ValueError("Converting existing NDPI tile offsets is not supported")
    if any(tag in tags for tag in (273, 278, 279)):
        raise ValueError("Tiled TIFF must not contain strip tags")
    for tag in (256, 257, 322, 323):
        if tag not in tags or tags[tag][1:3] != (4, 1):
            raise ValueError(f"TIFF tag {tag} must be a scalar LONG")
    if 259 not in tags or tags[259][1:3] != (3, 1) or tags[259][3] != 1:
        raise ValueError("Only uncompressed tiled TIFF input is supported")
    if 262 not in tags or tags[262][1:3] != (3, 1) or tags[262][3] not in (1, 2):
        raise ValueError("TIFF PhotometricInterpretation must be black-is-zero or RGB")
    samples_per_pixel = 1 if tags[262][3] == 1 else 3
    if (277 not in tags or tags[277][1:3] != (3, 1)
            or tags[277][3] != samples_per_pixel):
        raise ValueError(f"TIFF tag 277 must be {samples_per_pixel} for this photometric interpretation")
    if 258 not in tags or tags[258][1:3] != (3, samples_per_pixel):
        raise ValueError(f"TIFF tag 258 must specify {samples_per_pixel} sample bit depth(s)")
    sample_bits = (
        (tags[258][3] & 0xFFFF,) if samples_per_pixel == 1
        else struct.unpack("<3H", _read_at(source, tags[258][3], 6, file_size))
    )
    if sample_bits not in ((8,) * samples_per_pixel, (16,) * samples_per_pixel):
        raise ValueError("Only uniform 8-bit or 16-bit grayscale or RGB tiled TIFF input is supported")
    if compat and (samples_per_pixel != 1 or sample_bits != (16,)):
        raise ValueError("--compat requires uncompressed 16-bit grayscale tiled TIFF input")
    if 339 in tags:
        _, sample_type, sample_count, sample_value = tags[339]
        if sample_type != 3 or sample_count not in (1, samples_per_pixel):
            raise ValueError("TIFF SampleFormat must specify unsigned integer samples")
        sample_formats = (
            (sample_value & 0xFFFF,) if sample_count == 1
            else struct.unpack("<3H", _read_at(source, sample_value, 6, file_size))
        )
        if any(sample_format != 1 for sample_format in sample_formats):
            raise ValueError("TIFF SampleFormat must specify unsigned integer samples")
    if 284 in tags and (tags[284][1:3] != (3, 1) or tags[284][3] != 1):
        raise ValueError("Planar TIFF tile data is not supported")

    width, height = tags[256][3], tags[257][3]
    tile_width, tile_length = tags[322][3], tags[323][3]
    if not width or not height or not tile_width or not tile_length:
        raise ValueError("TIFF image and tile dimensions must be positive")
    if tile_width % 16 or tile_length % 16:
        raise ValueError("TIFF tile dimensions must be multiples of 16")
    tiles_across = (width + tile_width - 1) // tile_width
    tiles_down = (height + tile_length - 1) // tile_length
    tile_count = tiles_across * tiles_down
    tile_bytes = tile_width * tile_length * samples_per_pixel * (sample_bits[0] // 8)
    for tag in (324, 325):
        if tag not in tags or tags[tag][1:3] != (4, tile_count):
            raise ValueError(f"TIFF tag {tag} must contain {tile_count} LONG values")

    def long_values(tag: int) -> List[int]:
        _, _, amount, value = tags[tag]
        if amount == 1:
            return [value]
        raw = _read_at(source, value, amount * 4, file_size)
        return list(struct.unpack(f"<{amount}I", raw))

    tile_offsets = long_values(324)
    tile_bytecounts = long_values(325)
    if any(bytecount != tile_bytes for bytecount in tile_bytecounts):
        raise ValueError("Uncompressed TIFF tile byte counts do not match tile dimensions")

    try:
        import imagecodecs
        import numpy as np
    except ImportError as error:
        raise ValueError("JPEG XR tile conversion requires imagecodecs and numpy") from error

    encoded_sizes = []
    with tempfile.TemporaryFile() as encoded_tiles:
        for index, (offset, bytecount) in enumerate(zip(tile_offsets, tile_bytecounts)):
            raw_tile = _read_at(source, offset, bytecount, file_size)
            dtype = np.uint8 if sample_bits[0] == 8 else np.dtype("<u2")
            shape = (
                (tile_length, tile_width) if samples_per_pixel == 1
                else (tile_length, tile_width, samples_per_pixel)
            )
            tile = np.frombuffer(raw_tile, dtype=dtype).reshape(shape)
            try:
                # imagecodecs uses level=0.0 to select lossless JPEG XR.
                encoded = imagecodecs.jpegxr_encode(tile, level=0.0)
            except imagecodecs.JpegxrError as error:
                raise ValueError(f"JPEG XR encoding failed: {error}") from error
            if not isinstance(encoded, bytes) or not encoded:
                raise ValueError("JPEG XR encoder returned an empty tile")
            encoded_sizes.append(len(encoded))
            encoded_tiles.write(encoded)
            if index < tile_count - 1 and len(encoded) % 2:
                encoded_tiles.write(b"\0")

        arrays_offset = file_size + file_size % 2
        arrays_size = tile_count * 8 if tile_count > 1 else 0
        data_offset = arrays_offset + arrays_size
        output_offsets = []
        cursor = data_offset
        for index, encoded_size in enumerate(encoded_sizes):
            output_offsets.append(cursor)
            cursor += encoded_size
            if index < tile_count - 1 and encoded_size % 2:
                cursor += 1

        bits_offset = cursor + cursor % 2
        compat_data = b""
        if compat:
            compat_data = struct.pack("<3H", 8, 8, 8)
            if 339 in tags:
                compat_data += struct.pack("<3H", 1, 1, 1)
        resolution_offset = bits_offset + len(compat_data)
        resolution_data = struct.pack("<IIII", 1, 1, 1, 1)
        model_offset = resolution_offset + len(resolution_data)
        filter_set_offset = model_offset + len(model)
        if filter_set is not None:
            filter_set_offset += filter_set_offset % 2
            directory_offset = filter_set_offset + len(filter_set)
        else:
            directory_offset = filter_set_offset
        directory_offset += directory_offset % 2
        replacements = {
            259: (259, 3, 1, 22610),
            324: (
                324, 4, tile_count,
                arrays_offset if tile_count > 1 else output_offsets[0],
            ),
            325: (
                325, 4, tile_count,
                arrays_offset + 4 * tile_count if tile_count > 1 else encoded_sizes[0],
            ),
        }
        if compat:
            replacements.update({
                258: (258, 3, 3, bits_offset),
                262: (262, 3, 1, 2),
                277: (277, 3, 1, 3),
            })
            if 339 in tags:
                replacements[339] = (339, 3, 3, bits_offset + 6)
        new_entries = []
        for entry in entries:
            tag = entry[0]
            if tag in (272, 282, 283, 296, 65421, 273, 278, 279):
                continue
            if filter_set is not None and tag == 65434:
                continue
            if capture_mode is not None and tag == 65441:
                continue
            new_entries.append(replacements.get(tag, entry))
        new_entries.extend((
            (272, 2, len(model), model_offset),
            (282, 5, 1, resolution_offset),
            (283, 5, 1, resolution_offset + 8),
            (296, 3, 1, 3),
            (65421, 11, 1, 0x3F800000),
        ))
        if filter_set is not None:
            new_entries.append(_ascii_tag_entry(65434, filter_set, filter_set_offset))
        if capture_mode is not None:
            new_entries.append((65441, 4, 1, capture_mode))
        new_entries.sort()
        directory_size = 2 + len(new_entries) * 12 + 4
        if (len(new_entries) > 65535
                or directory_offset + directory_size >= 1 << 32):
            raise ValueError("Output is too large for Classic TIFF")

        temporary = None
        if force:
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{output_path.name}.", suffix=".tmp", dir=output_path.parent
            )
            os.close(descriptor)
            temporary = Path(temporary_name)
            output = temporary.open("wb")
        else:
            output = output_path.open("xb")
        try:
            with output:
                source.seek(0)
                shutil.copyfileobj(source, output)
                if file_size % 2:
                    output.write(b"\0")
                if tile_count > 1:
                    for start in range(0, tile_count, 4096):
                        amount = min(4096, tile_count - start)
                        output.write(struct.pack(
                            f"<{amount}I", *output_offsets[start:start + amount]
                        ))
                    for start in range(0, tile_count, 4096):
                        amount = min(4096, tile_count - start)
                        output.write(struct.pack(
                            f"<{amount}I", *encoded_sizes[start:start + amount]
                        ))
                encoded_tiles.seek(0)
                shutil.copyfileobj(encoded_tiles, output)
                if cursor % 2:
                    output.write(b"\0")
                output.write(compat_data)
                output.write(resolution_data)
                output.write(model)
                if filter_set is not None:
                    if output.tell() % 2:
                        output.write(b"\0")
                    output.write(filter_set)
                if output.tell() % 2:
                    output.write(b"\0")
                output.write(struct.pack("<H", len(new_entries)))
                for entry in new_entries:
                    output.write(struct.pack("<HHII", *entry))
                output.write(struct.pack("<I", 0))
                output.seek(4)
                output.write(struct.pack("<I", directory_offset))
            if temporary is not None:
                os.replace(temporary, output_path)
        except OSError:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            elif output_path.exists():
                output_path.unlink()
            raise
    return None


def _add_missing_signature(
    source: BinaryIO, output_path: Path, force: bool = False, model: bytes = b"NONE\0",
    authcode: bool = False, filter_set: Optional[bytes] = None, compat: bool = False,
    capture_mode: Optional[int] = None,
) -> Optional[Tuple[int, None, int]]:
    source.seek(0, os.SEEK_END)
    size = source.tell()
    header = _read_at(source, 0, 8, size)
    directory = struct.unpack_from("<I", header, 4)[0]
    if not directory:
        raise ValueError("TIFF contains no directories")
    count = struct.unpack("<H", _read_at(source, directory, 2, size))[0]
    raw = _read_at(source, directory + 2, count * 12 + 4, size)
    if struct.unpack_from("<I", raw, count * 12)[0]:
        raise ValueError("Adding a signature requires a single-directory TIFF")
    entries = list(struct.iter_unpack("<HHII", raw[:-4]))
    tags = {entry[0]: entry for entry in entries}
    if len(tags) != len(entries):
        raise ValueError("Duplicate TIFF tags are not supported")
    if 330 in tags:
        raise ValueError("Adding a signature to SubIFD files is not supported")
    if any(tag in tags for tag in (322, 323, 324, 325)):
        if authcode:
            raise ValueError("Authcode calculation is not supported for JPEG XR tile output")
        _add_jpegxr_tiled(
            source, output_path, size, entries, tags, model, filter_set, force, compat,
            capture_mode,
        )
        return None
    if compat:
        raise ValueError("--compat requires uncompressed 16-bit grayscale tiled TIFF input")
    ndpi = 65420 in tags
    extensions = {}
    if ndpi:
        if _read_at(source, 8, 4, size) != b"\0" * 4:
            raise ValueError("64-bit NDPI directory offsets are not supported")
        extension_data = _read_at(source, directory + 2 + count * 12 + 4, 4 + count * 4, size)
        if extension_data[:4] != b"\0" * 4:
            raise ValueError("64-bit NDPI directory offsets are not supported")
        extensions = dict(zip((entry[0] for entry in entries),
                              struct.unpack(f"<{count}I", extension_data[4:])))
        if any(extensions.get(tag, 0) for tag in (273, 279, 65426)):
            raise ValueError("64-bit NDPI image or restart offsets are not supported")
    if 65432 in tags:
        raise ValueError("64-bit restart offsets are not supported")
    for tag in (256, 257, 273, 279):
        if tag not in tags or tags[tag][1:3] != (4, 1):
            raise ValueError(f"TIFF tag {tag} must be a scalar LONG")
    for tag, expected in ((259, 7), (262, 6), (277, 3)):
        if tag not in tags or tags[tag][1:3] != (3, 1) or tags[tag][3] != expected:
            raise ValueError(f"TIFF tag {tag} must be {expected} for JPEG conversion")
    if 530 not in tags or tags[530][1:] != (3, 2, 0x00010001):
        raise ValueError("JPEG TIFF must specify YCbCr 4:4:4 sampling")
    width, height = tags[256][3], tags[257][3]
    image_offset, image_size = tags[273][3], tags[279][3]
    if not width or not height or image_offset + image_size > size:
        raise ValueError("Invalid TIFF dimensions or JPEG strip bounds")
    if 278 in tags:
        _, kind, amount, rows = tags[278]
        if kind not in (3, 4) or amount != 1 or rows < height:
            raise ValueError("JPEG TIFF must contain one complete image strip")
    offsets = _restart_offsets(source, image_offset, image_size, size, width, height)
    if 65426 in tags:
        _, kind, amount, index_offset = tags[65426]
        if kind != 4 or amount != len(offsets):
            raise ValueError("TIFF tag 65426 does not match the JPEG restart markers")
        raw_offsets = _read_at(source, index_offset, amount * 4, size)
        if list(struct.unpack(f"<{amount}I", raw_offsets)) != offsets:
            raise ValueError("TIFF tag 65426 does not match the JPEG restart markers")
    value = _signature(source, size, image_offset, image_size, offsets) if authcode else 0

    index_offset = size + size % 2
    index_data = b"" if 65426 in tags else struct.pack(f"<{len(offsets)}I", *offsets)
    resolution_offset = index_offset + len(index_data)
    resolution_data = struct.pack("<IIII", 1, 1, 1, 1)
    model_offset = resolution_offset + len(resolution_data)
    filter_set_offset = model_offset + len(model)
    if filter_set is not None:
        filter_set_offset += filter_set_offset % 2
        directory_offset = filter_set_offset + len(filter_set)
    else:
        directory_offset = filter_set_offset
    directory_offset += directory_offset % 2
    new_entries = [
        entry for entry in entries
        if entry[0] not in (272, 282, 283, 296, 65421)
        and (filter_set is None or entry[0] != 65434)
        and (capture_mode is None or entry[0] != 65441)
    ]
    new_entries.append((272, 2, len(model), model_offset))
    new_entries.append((282, 5, 1, resolution_offset))
    new_entries.append((283, 5, 1, resolution_offset + 8))
    new_entries.append((296, 3, 1, 3))
    new_entries.append((65421, 11, 1, 0x3F800000))
    new_entries.append((65428, 4, 1, value))
    if filter_set is not None:
        new_entries.append(_ascii_tag_entry(65434, filter_set, filter_set_offset))
    if capture_mode is not None:
        new_entries.append((65441, 4, 1, capture_mode))
        extensions.pop(65441, None)
    if index_data:
        new_entries.append((65426, 4, len(offsets), index_offset))
    new_entries.sort()
    directory_size = 2 + len(new_entries) * 12 + 4
    if ndpi:
        directory_size += 4 + len(new_entries) * 4
    if len(new_entries) > 65535 or directory_offset + directory_size >= 1 << 32:
        raise ValueError("Output is too large for Classic TIFF")
    position = directory_offset + 2 + 12 * next(
        index for index, entry in enumerate(new_entries) if entry[0] == 65428
    ) + 8
    source.seek(0)
    temporary = None
    if force:
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{output_path.name}.", suffix=".tmp", dir=output_path.parent
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        output = temporary.open("wb")
    else:
        output = output_path.open("xb")
    try:
        with output:
            shutil.copyfileobj(source, output)
            if size % 2:
                output.write(b"\0")
            output.write(index_data)
            output.write(resolution_data)
            output.write(model)
            if filter_set is not None:
                if output.tell() % 2:
                    output.write(b"\0")
                output.write(filter_set)
            if output.tell() % 2:
                output.write(b"\0")
            output.write(struct.pack("<H", len(new_entries)))
            for entry in new_entries:
                output.write(struct.pack("<HHII", *entry))
            output.write(struct.pack("<I", 0))
            if ndpi:
                output.write(struct.pack("<I", 0))
                for entry in new_entries:
                    output.write(struct.pack("<I", extensions.get(entry[0], 0)))
            output.seek(4)
            output.write(struct.pack("<I", directory_offset))
        if temporary is not None:
            os.replace(temporary, output_path)
    except OSError:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        elif output_path.exists():
            output_path.unlink()
        raise
    return position, None, value


def repair(
    input_path: Path, output_path: Path, force: bool = False, model: str = "NONE",
    authcode: bool = False, filter_set: Optional[str] = None, compat: bool = False,
    capture_mode: Optional[int] = None,
) -> List[Tuple[int, Optional[int], int]]:
    """Copy an input TIFF/NDPI, adding metadata or converting uncompressed tiles."""
    model_data = _encode_model(model)
    filter_set_data = (
        None if filter_set is None
        else _encode_ascii_tag_value(filter_set, "FilterSet")
    )
    if capture_mode is not None and not 0 <= capture_mode <= 0xFFFFFFFF:
        raise ValueError("CaptureMode must be an unsigned 32-bit integer")
    if input_path.resolve() == output_path.resolve():
        raise ValueError("Input and output paths must be different")
    with input_path.open("rb") as source:
        signatures = find_signatures(
            source, require_signatures=False, authcode=authcode
        )
        if signatures and compat:
            raise ValueError("--compat requires uncompressed 16-bit grayscale tiled TIFF input")
        if signatures and filter_set_data is not None:
            raise ValueError("--filter_set can only be used when adding NDPI metadata")
        if signatures and capture_mode is not None:
            raise ValueError("--capture_mode can only be used when adding NDPI metadata")
        if not signatures:
            added_signature = _add_missing_signature(
                source, output_path, force=force, model=model_data,
                authcode=authcode, filter_set=filter_set_data, compat=compat,
                capture_mode=capture_mode,
            )
            return [] if added_signature is None else [added_signature]
        source.seek(0)
        temporary = None
        if force:
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{output_path.name}.", suffix=".tmp", dir=output_path.parent
            )
            os.close(descriptor)
            temporary = Path(temporary_name)
            output = temporary.open("wb")
        else:
            output = output_path.open("xb")
        try:
            with output:
                shutil.copyfileobj(source, output)
                for position, _, value in signatures:
                    output.seek(position)
                    output.write(struct.pack("<I", value))
            if temporary is not None:
                os.replace(temporary, output_path)
        except OSError:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            elif output_path.exists():
                output_path.unlink()
            raise
    return signatures


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Copy a TIFF or NDPI file, recalculate tag 65428 signatures, "
            "or convert uncompressed grayscale or RGB tiles to JPEG XR."
        )
    )
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path, help="output TIFF or NDPI file")
    parser.add_argument(
        "--force", action="store_true", help="replace an existing output file"
    )
    parser.add_argument(
        "--model", default="NONE", help="ASCII Model tag value (default: NONE)"
    )
    parser.add_argument(
        "--authcode", action="store_true",
        help="compute the tag 65428 authcode (default: 0)",
    )
    parser.add_argument(
        "--filter_set",
        help="ASCII FilterSet tag value (tag 65434)",
    )
    parser.add_argument(
        "--capture_mode", type=int, metavar="LONG",
        help="unsigned LONG CaptureMode tag value (tag 65441)",
    )
    parser.add_argument(
        "--compat", action="store_true",
        help="report 16-bit grayscale JPEG XR tiles as 8-bit RGB in TIFF metadata",
    )
    args = parser.parse_args()
    try:
        signatures = repair(
            args.input, args.output, force=args.force, model=args.model,
            authcode=args.authcode, filter_set=args.filter_set, compat=args.compat,
            capture_mode=args.capture_mode,
        )
    except (OSError, ValueError, struct.error) as error:
        parser.exit(1, f"Error: {error}\n")
    if not signatures:
        print("Converted uncompressed TIFF tiles to JPEG XR (compression 22610)")
    if args.compat:
        print(
            "Compatibility mode: TIFF metadata falsely reports 8-bit RGB "
            "(BitsPerSample=8,8,8; SamplesPerPixel=3; PhotometricInterpretation=RGB; "
            "SampleFormat=unsigned per channel if present). "
            "JPEG XR tiles remain 16-bit grayscale."
        )
    for offset, old, new in signatures:
        if old is None:
            print(f"{offset:#x}: added {new:#010x}")
        else:
            print(f"{offset:#x}: {old:#010x} -> {new:#010x}")


if __name__ == "__main__":
    main()
