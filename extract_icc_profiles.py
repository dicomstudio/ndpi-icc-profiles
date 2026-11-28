#!/usr/bin/env python3
"""Extract complete ICC profiles from a user-mode minidump (.DMP) file.

Profiles are written to the current working directory as 1.icc, 2.icc, ...
"""
import argparse
import hashlib
import mmap
import struct
import sys

import iccdev  # pip install iccdev

HEADER_SIZE = 128
SIG_OFFSET = 36  # 'acsp' signature offset within the header
MAX_PROFILE_SIZE = 256 * 1024 * 1024
MAX_TAGS = 1000


def validate(buf, start, file_size):
    """Return the profile size if a complete, plausible profile starts at `start`."""
    if start < 0 or start + HEADER_SIZE + 4 > file_size:
        return None
    size = struct.unpack_from(">I", buf, start)[0]
    if size < HEADER_SIZE + 4 or size > MAX_PROFILE_SIZE:
        return None
    if start + size > file_size:
        return None  # truncated in the dump
    if buf[start + 8] not in (2, 4, 5):  # major version
        return None
    if buf[start + 12:start + 16] not in (
        b"scnr", b"mntr", b"prtr", b"link", b"spac", b"abst", b"nmcl"
    ):
        return None
    tag_count = struct.unpack_from(">I", buf, start + HEADER_SIZE)[0]
    if tag_count == 0 or tag_count > MAX_TAGS:
        return None
    if HEADER_SIZE + 4 + 12 * tag_count > size:
        return None
    for i in range(tag_count):
        sig, off, tsize = struct.unpack_from(
            ">4sII", buf, start + HEADER_SIZE + 4 + 12 * i
        )
        if off + tsize > size or off < HEADER_SIZE + 4 + 12 * tag_count:
            return None
        if not all(32 <= c < 127 for c in sig):
            return None
    return size


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("dmp", help="path to the DMP file")
    args = ap.parse_args()

    count = 0
    seen = set()
    with open(args.dmp, "rb") as f:
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as buf:
            file_size = len(buf)
            pos = buf.find(b"acsp")
            while pos != -1:
                start = pos - SIG_OFFSET
                size = validate(buf, start, file_size)
                if size:
                    data = bytes(buf[start:start + size])
                    digest = hashlib.sha256(data).digest()
                    if digest not in seen:
                        seen.add(digest)
                        result = iccdev.validate_profile(data)
                        if result.status not in (
                            iccdev.ValidationStatus.OK,
                            iccdev.ValidationStatus.WARNING,
                        ):
                            print(
                                f"skipped offset 0x{start:x} ({size} bytes): "
                                f"{result.status.name}"
                            )
                            pos = buf.find(b"acsp", pos + 1)
                            continue
                        count += 1
                        name = f"{count}.icc"
                        with open(name, "wb") as out:
                            out.write(data)
                        print(
                            f"{name}: offset 0x{start:x}, {size} bytes, "
                            f"{result.status.name}"
                        )
                pos = buf.find(b"acsp", pos + 1)
    print(f"{count} profile(s) extracted")
    return 0 if count else 1


if __name__ == "__main__":
    sys.exit(main())
