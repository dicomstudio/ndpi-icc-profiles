#!/usr/bin/env python3
"""Extract ICC profiles from an NDP.view2 executable or setup ZIP."""

import argparse
from contextlib import contextmanager
import hashlib
import mmap
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

import iccdev

from extract_icc_profiles import MAX_PROFILE_SIZE, profile_description, profile_filename, validate


STORE = b"\xc6\x84\x24"
PROFILE_ID = re.compile(rb"C\d{5}_MI_00\0")
MAX_ZIP_MEMBER_SIZE = 1024 * 1024 * 1024


def is_x64_pe(path):
    with path.open("rb") as source:
        header = source.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            raise ValueError(f"Invalid extracted viewer executable: {path.name}")
        source.seek(struct.unpack_from("<I", header, 60)[0])
        pe_header = source.read(6)
        if len(pe_header) != 6 or pe_header[:4] != b"PE\0\0":
            raise ValueError(f"Invalid extracted viewer executable: {path.name}")
        return struct.unpack_from("<H", pe_header, 4)[0] == 0x8664


@contextmanager
def executable_from_input(input_path, allow_setup_execution):
    if input_path.suffix.lower() != ".zip":
        yield input_path
        return

    with zipfile.ZipFile(input_path) as archive:
        entries = [entry for entry in archive.infolist() if not entry.is_dir()]

        def basename(entry):
            return PurePosixPath(entry.filename.replace("\\", "/")).name.lower()

        viewers = [entry for entry in entries if basename(entry) == "ndpview2.exe"]
        if len(viewers) > 1:
            raise ValueError("ZIP contains multiple NDPView2.exe files")
        setups = [entry for entry in entries if basename(entry).endswith("setup.exe")]
        if not viewers and len(setups) != 1:
            raise ValueError("ZIP must contain one NDPView2.exe or one setup executable")
        entry = viewers[0] if viewers else setups[0]
        if not viewers and not allow_setup_execution:
            raise ValueError("ZIP setup requires --allow-setup-execution")
        if not viewers and sys.platform != "win32":
            raise ValueError("Extracting a setup executable requires Windows")
        if entry.file_size > MAX_ZIP_MEMBER_SIZE:
            raise ValueError("ZIP executable exceeds the 1 GiB size limit")

        with tempfile.TemporaryDirectory(prefix="ndpi-profiles-") as temp:
            root = Path(temp)
            executable = root / ("viewer.exe" if viewers else "setup.exe")
            try:
                with archive.open(entry) as source, executable.open("wb") as target:
                    shutil.copyfileobj(source, target)
            except (RuntimeError, NotImplementedError) as error:
                raise ValueError(f"Unable to read ZIP executable: {error}") from error
            if viewers:
                yield executable
                return

            destination = root / "extracted"
            destination.mkdir()
            print("Executing setup from ZIP with /extract", file=sys.stderr)
            environment = os.environ.copy()
            environment["__COMPAT_LAYER"] = "RunAsInvoker"
            try:
                result = subprocess.run(
                    [str(executable), "/extract", str(destination)],
                    cwd=root, env=environment, capture_output=True, text=True,
                    errors="replace", timeout=300,
                )
            except subprocess.TimeoutExpired as error:
                raise ValueError("Setup extraction timed out after 300 seconds") from error
            if result.returncode:
                details = (result.stderr or result.stdout).strip()
                raise ValueError(f"Setup extraction failed with exit code {result.returncode}: {details}")
            extracted = [path for path in destination.rglob("*")
                         if path.is_file() and path.name.lower() == "ndpview2.exe"
                         and is_x64_pe(path)]
            if len(extracted) != 1:
                raise ValueError("Setup did not extract exactly one x64 NDPView2.exe")
            yield extracted[0]


def pe_sections(data):
    """Return file-backed sections of a little-endian x64 PE executable."""
    def unpack(fmt, offset):
        size = struct.calcsize(fmt)
        if offset < 0 or offset + size > len(data):
            raise ValueError("Truncated PE executable")
        return struct.unpack_from(fmt, data, offset)

    if len(data) < 64 or data[:2] != b"MZ":
        raise ValueError("Expected a Windows PE executable")
    pe_offset = unpack("<I", 60)[0]
    if pe_offset + 24 > len(data) or data[pe_offset:pe_offset + 4] != b"PE\0\0":
        raise ValueError("Invalid PE header")
    machine, count = unpack("<HH", pe_offset + 4)
    optional_size = unpack("<H", pe_offset + 20)[0]
    if machine != 0x8664 or optional_size < 2 or unpack("<H", pe_offset + 24)[0] != 0x20B:
        raise ValueError("Only x64 PE32+ executables are supported")
    if not count or count > 96:
        raise ValueError("Invalid PE section count")
    section_table = pe_offset + 24 + optional_size
    sections = []
    for index in range(count):
        offset = section_table + index * 40
        if offset + 40 > len(data):
            raise ValueError("Truncated PE section table")
        rva, size, raw = unpack("<III", offset + 12)
        flags = unpack("<I", offset + 36)[0]
        if raw + size > len(data):
            raise ValueError("PE section extends beyond the file")
        if size:
            sections.append((rva, raw, size, flags))
    if not any(flags & 0x20000000 for _, _, _, flags in sections):
        raise ValueError("PE executable contains no code section")
    return sections


def profile_id_after(data, sections, code_rva, code_raw, end, limit):
    """Find the profile identifier referenced by the code following an array."""
    identifiers = set()
    cursor = end
    limit = min(limit, end + 256)
    while True:
        cursor = data.find(b"\x48\x8d\x15", cursor, limit)
        if cursor < 0 or cursor + 7 > limit:
            break
        displacement = struct.unpack_from("<i", data, cursor + 3)[0]
        target = code_rva + cursor - code_raw + 7 + displacement
        for rva, raw, size, _ in sections:
            if rva <= target and target + 13 <= rva + size:
                pos = raw + target - rva
                match = PROFILE_ID.fullmatch(data[pos:pos + 13])
                if match:
                    identifiers.add(match.group()[:-1].decode("ascii"))
        cursor += 7
    if len(identifiers) > 1:
        raise ValueError(f"Ambiguous profile identifiers after offset 0x{end:x}")
    return next(iter(identifiers), None)


def embedded_profiles(data, sections):
    """Reconstruct contiguous x64 stack-byte initializers containing ICC data."""
    for rva, raw, section_size, flags in sections:
        if not flags & 0x20000000:
            continue
        section_end = raw + section_size
        cursor = raw
        while True:
            start = data.find(STORE, cursor, section_end)
            if start < 0:
                break
            cursor = start + 1
            if start + 40 * 8 > section_end:
                continue
            header = bytes(data[start + 7:start + 40 * 8:8])
            if header[36:40] != b"acsp":
                continue
            size = int.from_bytes(header[:4], "big")
            if size < 132 or size > MAX_PROFILE_SIZE or start + size * 8 > section_end:
                raise ValueError(f"Invalid ICC initializer size at offset 0x{start:x}")
            stack_offset = struct.unpack_from("<I", data, start + 3)[0]
            profile = bytearray(size)
            for index in range(size):
                position = start + index * 8
                if (data[position:position + 3] != STORE
                        or struct.unpack_from("<I", data, position + 3)[0] != stack_offset + index):
                    raise ValueError(f"Invalid ICC initializer at offset 0x{position:x}")
                profile[index] = data[position + 7]
            if validate(profile, 0, len(profile)) != size:
                raise ValueError(f"Invalid ICC profile at offset 0x{start:x}")
            end = start + size * 8
            identifier = profile_id_after(data, sections, rva, raw, end, section_end)
            if identifier is None and profile_description(profile).startswith("Device:"):
                raise ValueError(f"Missing profile identifier after offset 0x{end:x}")
            yield start, bytes(profile), identifier
            cursor = end


def extract(exe_path, output_dir):
    with exe_path.open("rb") as source:
        if not source.seek(0, 2):
            raise ValueError("Empty executable")
        with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as data:
            sections = pe_sections(data)
            profiles = list(embedded_profiles(data, sections))

    if not profiles:
        print("No supported embedded ICC profiles found", file=sys.stderr)
        return 1

    used_names = {}
    files = []
    for offset, profile, identifier in profiles:
        result = iccdev.validate_profile(profile)
        if result.status not in (iccdev.ValidationStatus.OK, iccdev.ValidationStatus.WARNING):
            raise ValueError(f"Invalid ICC profile at offset 0x{offset:x}: {result.status.name}")
        digest = hashlib.sha256(profile).digest()
        name = profile_filename(profile, identifier, digest)
        if name in used_names:
            if used_names[name] == digest:
                continue
            raise ValueError(f"Different ICC profiles have the same filename: {name}")
        used_names[name] = digest
        files.append((name, profile, offset, result.status))

    output_dir.mkdir(parents=True, exist_ok=True)
    for name, profile, offset, status in files:
        (output_dir / name).write_bytes(profile)
        print(f"{name}: offset 0x{offset:x}, {len(profile)} bytes, {status.name}")
    print(f"{len(files)} profile file(s) written")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="NDP.view2 executable or setup ZIP")
    parser.add_argument("output_dir", type=Path, help="directory for extracted ICC profiles")
    parser.add_argument(
        "--allow-setup-execution", action="store_true",
        help="allow executing a ZIP's setup program with /extract (trusted ZIPs only)",
    )
    args = parser.parse_args()
    try:
        with executable_from_input(args.input, args.allow_setup_execution) as executable:
            return extract(executable, args.output_dir)
    except (OSError, ValueError, struct.error, zipfile.BadZipFile) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    sys.exit(main())
