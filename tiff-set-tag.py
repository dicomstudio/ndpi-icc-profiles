#!/usr/bin/env python3
#
#  Set an existing scalar integer tag in TIFF directories.
#
#  Copyright (c) 2012 Carnegie Mellon University
#  Copyright (c) 2026 Benjamin Gilbert
#  All rights reserved.
#
#  OpenSlide is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Lesser General Public License as
#  published by the Free Software Foundation, version 2.1.
#
#  OpenSlide is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
#  GNU Lesser General Public License for more details.
#
#  You should have received a copy of the GNU Lesser General Public
#  License along with OpenSlide. If not, see
#  <http://www.gnu.org/licenses/>.
#

from argparse import ArgumentParser
import os
import struct
import sys


INTEGER_TYPES = {
    1: "B", 3: "H", 4: "I", 6: "b", 8: "h", 9: "i",
    16: "Q", 17: "q",
}


def set_tag(path, tag, value):
    with open(path, "r+b") as fh:
        file_size = os.fstat(fh.fileno()).st_size

        def read_at(offset, size):
            if offset < 0 or size < 0 or offset + size > file_size:
                raise ValueError(f"Truncated TIFF data at offset {offset}")
            fh.seek(offset)
            data = fh.read(size)
            if len(data) != size:
                raise ValueError(f"Could not read TIFF data at offset {offset}")
            return data

        header = read_at(0, 4)
        if header[:2] == b"II":
            endian = "<"
        elif header[:2] == b"MM":
            endian = ">"
        else:
            raise ValueError("Not a TIFF file")

        def unpack_at(offset, fmt):
            return struct.unpack(endian + fmt, read_at(offset, struct.calcsize(endian + fmt)))

        version = struct.unpack(endian + "H", header[2:])[0]
        if version == 43:
            if unpack_at(4, "HH") != (8, 0):
                raise ValueError("Bad BigTIFF header")
            directory = unpack_at(8, "Q")[0]
            count_fmt, entry_fmt, next_fmt = "Q", "HHQQ", "Q"
            ndpi = False
        elif version == 42:
            directory = unpack_at(4, "I")[0]
            count_fmt, entry_fmt, next_fmt = "H", "HHII", "I"
            ndpi = False

            def contains_ndpi_marker(offset, extension_size):
                if offset <= 0 or offset > file_size - 2:
                    return False
                count = unpack_at(offset, "H")[0]
                end = offset + 2 + count * 12
                if end + extension_size > file_size:
                    return False
                entries = read_at(offset + 2, count * 12)
                return any(item[0] == 65420 for item in
                           struct.iter_unpack(endian + "HHII", entries))

            # NDPI uses a 64-bit first-IFD pointer despite its TIFF header.
            if file_size >= 12:
                candidate = unpack_at(4, "Q")[0]
                if contains_ndpi_marker(candidate, 8):
                    directory = candidate
                    next_fmt = "Q"
                    ndpi = True
            if not ndpi and contains_ndpi_marker(directory, 0):
                raise ValueError("Invalid NDPI first directory offset or header")
        else:
            raise ValueError("Unsupported TIFF version")

        if not directory:
            raise ValueError("TIFF contains no directories")
        entry_size = struct.calcsize(endian + entry_fmt)
        count_size = struct.calcsize(endian + count_fmt)
        next_size = struct.calcsize(endian + next_fmt)
        visited = set()
        updates = []
        missing = []

        while directory:
            if directory in visited:
                raise ValueError("TIFF directory loop detected")
            visited.add(directory)
            directory_number = len(visited) - 1
            count = unpack_at(directory, count_fmt)[0]
            entries_offset = directory + count_size
            next_offset = entries_offset + count * entry_size
            entries = read_at(entries_offset, count * entry_size)
            next_directory = unpack_at(next_offset, next_fmt)[0]
            if ndpi:
                read_at(next_offset + next_size, count * 4)

            matches = [
                (index, entry)
                for index, entry in enumerate(
                    struct.iter_unpack(endian + entry_fmt, entries)
                )
                if entry[0] == tag
            ]
            if len(matches) > 1:
                raise ValueError(f"Duplicate tag {tag} in directory {directory_number}")
            if not matches:
                missing.append(directory_number)
            else:
                index, (_, type_id, value_count, _) = matches[0]
                if value_count != 1 or type_id not in INTEGER_TYPES:
                    raise ValueError(
                        f"Tag {tag} in directory {directory_number} is not "
                        "a scalar integer"
                    )
                fmt = INTEGER_TYPES[type_id]
                size = struct.calcsize(fmt)
                slot_size = 8 if version == 43 else 4
                if size > slot_size:
                    raise ValueError(
                        f"Tag {tag} in directory {directory_number} is not inline"
                    )
                try:
                    data = struct.pack(endian + fmt, value)
                except struct.error as exc:
                    raise ValueError(
                        f"Value {value} is out of range for tag {tag} "
                        f"in directory {directory_number}"
                    ) from exc
                value_offset = entries_offset + index * entry_size + (
                    12 if version == 43 else 8
                )
                updates.append((value_offset, data))
                if ndpi and type_id in (4, 9):
                    # NDPI stores high value bits in a separate extension array.
                    updates.append((next_offset + next_size + index * 4, b"\0" * 4))
            directory = next_directory

        if not updates:
            raise ValueError(f"Tag {tag} not found in any directory")

        for offset, data in updates:
            fh.seek(offset)
            if fh.write(data) != len(data):
                raise OSError(f"Short write at offset {offset}")
        return len(visited) - len(missing), missing


def integer(value):
    return int(value, 0)


def main():
    parser = ArgumentParser(
        description="Set an existing scalar integer TIFF tag in all directories."
    )
    parser.add_argument("filename", help="TIFF or NDPI file to modify in place")
    parser.add_argument("tag", type=integer, help="tag number (for example 65428)")
    parser.add_argument("value", type=integer, help="new integer value")
    args = parser.parse_args()
    if not 0 <= args.tag <= 65535:
        parser.error("tag must be between 0 and 65535")
    try:
        updated, missing = set_tag(args.filename, args.tag, args.value)
    except (OSError, ValueError, struct.error) as exc:
        parser.exit(1, f"error: {exc}\n")
    print(f"Updated tag {args.tag} in {updated} director{'y' if updated == 1 else 'ies'}.")
    if missing:
        print(
            "Tag missing from directories: " + ", ".join(map(str, missing)),
            file=sys.stderr,
        )


if __name__ == "__main__":
    main()
