#!/usr/bin/env python3
"""Build a data-only wheel from ICC files, using only the Python standard library."""

import argparse
import base64
import csv
import glob
import hashlib
import io
import os
import re
import tempfile
import zipfile
from pathlib import Path

DEFAULT_NAME = "ndpi-icc-profiles-nonfree"
DEFAULT_VERSION = "0.1.0"
VERSION_PATTERN = re.compile(
    r"(?:[0-9]+!)?[0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc)[0-9]+)?"
    r"(?:\.post[0-9]+)?(?:\.dev[0-9]+)?"
    r"(?:\+[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?",
    re.IGNORECASE,
)


def normalize_name(name):
    if not re.fullmatch(r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*", name):
        raise ValueError(f"Invalid distribution name: {name!r}")
    return re.sub(r"[-_.]+", "_", name).lower()


def read_profiles(patterns):
    profiles = {}
    source_paths = set()
    filenames = set()

    for pattern in patterns:
        matches = sorted(glob.glob(pattern, recursive=True))
        if not matches:
            raise FileNotFoundError(f"No files match {pattern!r}")
        for match in matches:
            path = Path(match)
            if not path.is_file():
                raise ValueError(f"Not a file: {path}")
            if path.suffix.lower() != ".icc":
                raise ValueError(f"Not an .icc file: {path}")

            resolved_path = path.resolve()
            if resolved_path in source_paths:
                continue
            source_paths.add(resolved_path)

            filename = path.name
            if "/" in filename or "\\" in filename or any(
                ord(character) < 32 for character in filename
            ):
                raise ValueError(f"Unsafe ICC filename: {filename!r}")
            if filename.casefold() in filenames:
                raise ValueError(f"Duplicate ICC filename: {filename!r}")
            filenames.add(filename.casefold())

            data = path.read_bytes()
            if len(data) < 128 or int.from_bytes(data[:4], "big") != len(data):
                raise ValueError(f"Invalid ICC profile size: {path}")
            if data[36:40] != b"acsp":
                raise ValueError(f"Missing ICC 'acsp' signature: {path}")
            profiles[filename] = data

    if not profiles:
        raise ValueError("No ICC profiles were provided")
    return sorted(profiles.items(), key=lambda item: item[0].casefold())


def record_digest(data):
    digest = hashlib.sha256(data).digest()
    encoded = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return f"sha256={encoded}"


def make_record(files, record_path):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, lineterminator="\n")
    for filename, data in sorted(files.items()):
        writer.writerow((filename, record_digest(data), len(data)))
    writer.writerow((record_path, "", ""))
    return stream.getvalue().encode("utf-8")


def build_wheel(
    patterns,
    output_dir=Path("dist"),
    name=DEFAULT_NAME,
    version=DEFAULT_VERSION,
    license_name=None,
    force=False,
):
    package_name = normalize_name(name)
    if not VERSION_PATTERN.fullmatch(version):
        raise ValueError(f"Invalid PEP 440 version: {version!r}")
    if license_name and any(character in license_name for character in "\r\n"):
        raise ValueError("License metadata must be a single line")

    profiles = read_profiles(patterns)
    dist_info = f"{package_name}-{version}.dist-info"
    files = {
        f"{package_name}/{filename}": data
        for filename, data in profiles
    }

    metadata = [
        "Metadata-Version: 2.1",
        f"Name: {name}",
        f"Version: {version}",
        "Summary: Data-only ICC profile resources",
        "Requires-Python: >=3.9",
    ]
    if license_name:
        metadata.append(f"License: {license_name}")
    files[f"{dist_info}/METADATA"] = ("\n".join(metadata) + "\n\n").encode("utf-8")
    files[f"{dist_info}/WHEEL"] = (
        "Wheel-Version: 1.0\n"
        "Generator: non_free.py\n"
        "Root-Is-Purelib: true\n"
        "Tag: py3-none-any\n"
    ).encode("utf-8")
    files[f"{dist_info}/top_level.txt"] = f"{package_name}\n".encode("utf-8")
    record_path = f"{dist_info}/RECORD"
    files[record_path] = make_record(files, record_path)

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    wheel_path = output_dir / f"{package_name}-{version}-py3-none-any.whl"
    if wheel_path.exists() and not force:
        raise FileExistsError(f"{wheel_path} already exists; pass --force to replace it")

    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=output_dir, prefix=".wheel-", suffix=".tmp", delete=False
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)

        with zipfile.ZipFile(
            temporary_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
        ) as archive:
            for filename, data in sorted(files.items()):
                entry = zipfile.ZipInfo(filename, date_time=(1980, 1, 1, 0, 0, 0))
                entry.compress_type = zipfile.ZIP_DEFLATED
                entry.create_system = 3
                entry.external_attr = 0o100644 << 16
                archive.writestr(entry, data, compresslevel=9)

        if wheel_path.exists() and not force:
            raise FileExistsError(
                f"{wheel_path} already exists; pass --force to replace it"
            )
        os.replace(temporary_path, wheel_path)
        temporary_path = None
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)

    return wheel_path, len(profiles)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "icc_files",
        nargs="+",
        help="ICC file paths or glob patterns, for example '*.icc'",
    )
    parser.add_argument("--name", default=DEFAULT_NAME, help="PyPI distribution name")
    parser.add_argument("--version", default=DEFAULT_VERSION, help="package version")
    parser.add_argument("--output-dir", type=Path, default=Path("dist"))
    parser.add_argument(
        "--license",
        dest="license_name",
        help="optional one-line license label to add to wheel metadata",
    )
    parser.add_argument(
        "--force", action="store_true", help="replace an existing wheel"
    )
    args = parser.parse_args(argv)

    try:
        wheel_path, count = build_wheel(
            args.icc_files,
            args.output_dir,
            args.name,
            args.version,
            args.license_name,
            args.force,
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(f"Built {wheel_path} with {count} ICC profile(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
