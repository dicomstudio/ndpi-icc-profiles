#!/usr/bin/env python3
"""Extract ICC profiles from a minidump, NDP.view2 executable, or setup ZIP."""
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

import iccdev  # pip install iccdev

HEADER_SIZE = 128
SIG_OFFSET = 36  # 'acsp' signature offset within the header
MAX_PROFILE_SIZE = 256 * 1024 * 1024
MAX_TAGS = 1000
# NDP.view profile records in the dump place the 12-byte ID before the ICC data.
PROFILE_ID_DISTANCE = 136
PROFILE_ID_PATTERN = re.compile(rb"C\d{5}_MI_00")
STORE = b"\xc6\x84\x24"
PROFILE_ID = re.compile(rb"C\d{5}_MI_00\0")
MAX_ZIP_MEMBER_SIZE = 1024 * 1024 * 1024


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


def extract_dump(dmp_path, output_dir):
    profiles = {}
    used_names = {}
    written = 0
    with dmp_path.open("rb") as f:
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as buf:
            output_dir.mkdir(parents=True, exist_ok=True)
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
                                with (output_dir / name).open("wb") as out:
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


def extract_executable(exe_path, output_dir):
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
    parser.add_argument("input", type=Path, help="minidump, NDP.view2 executable, or setup ZIP")
    parser.add_argument("output_dir", type=Path, help="directory for extracted ICC profiles")
    parser.add_argument(
        "--allow-setup-execution", action="store_true",
        help="allow executing a ZIP's setup program with /extract (trusted ZIPs only)",
    )
    args = parser.parse_args()
    try:
        if args.input.suffix.lower() in (".exe", ".zip"):
            with executable_from_input(args.input, args.allow_setup_execution) as executable:
                return extract_executable(executable, args.output_dir)
        return extract_dump(args.input, args.output_dir)
    except (OSError, ValueError, struct.error, zipfile.BadZipFile) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    sys.exit(main())
