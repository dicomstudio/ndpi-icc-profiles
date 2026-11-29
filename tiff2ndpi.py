"""Recalculate the NDP.view2 JPEG restart-index image signature."""

import argparse
import os
from pathlib import Path
import shutil
import struct
from typing import BinaryIO, List, Tuple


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


def find_signatures(stream: BinaryIO) -> List[Tuple[int, int, int]]:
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
        new = _signature(stream, size, tags[273][2], tags[279][2], offsets)
        results.append((value_offset, old, new))
    if not results:
        raise ValueError("No TIFF tag 65428 signatures found")
    return results


def repair(input_path: Path, output_path: Path) -> List[Tuple[int, int, int]]:
    """Copy the input to a new file, replacing its image signatures."""
    with input_path.open("rb") as source:
        signatures = find_signatures(source)
        source.seek(0)
        output = output_path.open("xb")
        try:
            with output:
                shutil.copyfileobj(source, output)
                for position, _, value in signatures:
                    output.seek(position)
                    output.write(struct.pack("<I", value))
        except OSError:
            output_path.unlink()
            raise
    return signatures


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Copy an NDPI file and recalculate tag 65428 image signatures."
    )
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path, help="new file; must not already exist")
    args = parser.parse_args()
    try:
        signatures = repair(args.input, args.output)
    except (OSError, ValueError, struct.error) as error:
        parser.exit(1, f"Error: {error}\n")
    for offset, old, new in signatures:
        print(f"{offset:#x}: {old:#010x} -> {new:#010x}")


if __name__ == "__main__":
    main()
