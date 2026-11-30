#!/usr/bin/env python3
"""Extract complete ICC profiles from a user-mode minidump (.DMP) file."""
import argparse
import hashlib
import mmap
import re
import struct
import sys
from pathlib import Path

import iccdev  # pip install iccdev

HEADER_SIZE = 128
SIG_OFFSET = 36  # 'acsp' signature offset within the header
MAX_PROFILE_SIZE = 256 * 1024 * 1024
MAX_TAGS = 1000
# NDP.view profile records in the dump place the 12-byte ID before the ICC data.
PROFILE_ID_DISTANCE = 136
PROFILE_ID_PATTERN = re.compile(rb"C\d{5}_MI_00")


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


def profile_identifier(buf, start):
    """Return an NDP.view profile ID stored immediately before an ICC profile."""
    identifier_start = start - PROFILE_ID_DISTANCE
    if identifier_start < 0:
        return None
    identifier = bytes(buf[identifier_start:identifier_start + 12])
    if PROFILE_ID_PATTERN.fullmatch(identifier):
        return identifier.decode("ascii")
    return None


def profile_description(data):
    """Read the ICC profile description from its `desc` tag."""
    if len(data) < HEADER_SIZE + 4:
        return ""
    tag_count = struct.unpack_from(">I", data, HEADER_SIZE)[0]
    if tag_count > MAX_TAGS or HEADER_SIZE + 4 + 12 * tag_count > len(data):
        return ""

    for i in range(tag_count):
        signature, offset, size = struct.unpack_from(
            ">4sII", data, HEADER_SIZE + 4 + 12 * i
        )
        if signature != b"desc" or offset + size > len(data):
            continue
        tag = data[offset:offset + size]
        if tag[:4] == b"mluc" and len(tag) >= 28:
            count, record_size = struct.unpack_from(">II", tag, 8)
            if count == 0 or record_size < 12 or 16 + count * record_size > len(tag):
                continue
            for record in range(count):
                record_offset = 16 + record * record_size
                text_size, text_offset = struct.unpack_from(
                    ">II", tag, record_offset + 4
                )
                if text_size % 2 or text_offset + text_size > len(tag):
                    continue
                description = tag[text_offset:text_offset + text_size].decode(
                    "utf-16-be", errors="replace"
                ).strip("\0")
                if description:
                    return description
        elif tag[:4] == b"desc" and len(tag) >= 12:
            text_size = struct.unpack_from(">I", tag, 8)[0]
            if text_size and 12 + text_size <= len(tag):
                return tag[12:12 + text_size].split(b"\0", 1)[0].decode(
                    "latin-1", errors="replace"
                )
    return ""


def profile_filename(data, identifier=None, digest=None):
    """Choose a stable filename from an NDP.view ID or the ICC description."""
    if identifier:
        return f"{identifier}.icc"

    if digest is None:
        digest = hashlib.sha256(data).digest()
    description = profile_description(data)
    device = re.match(r"Device:\s*(C\d{5})(?:-\d+)?\b", description)
    if device:
        return f"{device.group(1)}_MI_00.icc"

    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", description).strip("._-")
    if stem:
        return f"{stem[:100]}.icc"
    return f"profile-{digest.hex()[:12]}.icc"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("dmp", help="path to the DMP file")
    ap.add_argument("output_dir", type=Path, help="directory for extracted ICC profiles")
    args = ap.parse_args()

    profiles = {}
    used_names = {}
    written = 0
    with open(args.dmp, "rb") as f:
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as buf:
            args.output_dir.mkdir(parents=True, exist_ok=True)
            file_size = len(buf)
            pos = buf.find(b"acsp")
            while pos != -1:
                start = pos - SIG_OFFSET
                size = validate(buf, start, file_size)
                if size:
                    data = bytes(buf[start:start + size])
                    digest = hashlib.sha256(data).digest()
                    if digest not in profiles:
                        result = iccdev.validate_profile(data)
                        if result.status not in (
                            iccdev.ValidationStatus.OK,
                            iccdev.ValidationStatus.WARNING,
                        ):
                            print(
                                f"skipped offset 0x{start:x} ({size} bytes): "
                                f"{result.status.name}"
                            )
                            profiles[digest] = (None, set())
                        else:
                            profiles[digest] = (result.status, set())
                    status, names = profiles[digest]
                    if status is not None:
                        name = profile_filename(
                            data, profile_identifier(buf, start), digest
                        )
                        if name not in names:
                            base_name = name
                            suffix = digest.hex()
                            while name in used_names and used_names[name] != digest:
                                name = f"{base_name[:-4]}-{suffix}.icc"
                                suffix += "-2"
                            if name not in used_names:
                                used_names[name] = digest
                                names.add(name)
                                with (args.output_dir / name).open("wb") as out:
                                    out.write(data)
                                written += 1
                                print(
                                    f"{name}: offset 0x{start:x}, {size} bytes, "
                                    f"{status.name}"
                                )
                            else:
                                names.add(name)
                pos = buf.find(b"acsp", pos + 1)

    print(f"{written} profile file(s) written")
    return 0 if written else 1


if __name__ == "__main__":
    sys.exit(main())
