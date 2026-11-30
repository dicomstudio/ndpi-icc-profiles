from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import iccdev

from extract_icc_profiles import (
    main,
    profile_description,
    profile_filename,
    profile_identifier,
)


def make_profile(description, kind="mluc"):
    if kind == "mluc":
        text = description.encode("utf-16-be")
        tag = (
            b"mluc"
            + b"\0" * 4
            + struct.pack(">II", 1, 12)
            + b"enUS"
            + struct.pack(">II", len(text), 28)
            + text
        )
    else:
        text = description.encode("latin-1") + b"\0"
        tag = b"desc" + b"\0" * 4 + struct.pack(">I", len(text)) + text

    profile = bytearray(144 + len(tag))
    struct.pack_into(">I", profile, 128, 1)
    struct.pack_into(">4sII", profile, 132, b"desc", 144, len(tag))
    profile[144:] = tag
    return bytes(profile)


class ProfileNamingTests(unittest.TestCase):
    def test_device_identifier_is_preferred(self):
        profile = make_profile("Device: C13239-01 (serial 000159)")

        self.assertEqual(profile_filename(profile), "C13239_MI_00.icc")

    def test_dump_identifier_overrides_profile_description(self):
        profile = make_profile("Device: C13140 (serial 000003)")

        self.assertEqual(
            profile_filename(profile, "C12740_MI_00"), "C12740_MI_00.icc"
        )

    def test_generic_profiles_use_description(self):
        profile = make_profile("sRGB / g=2.200000 s=0.00000")

        self.assertEqual(
            profile_filename(profile),
            "sRGB-g-2.200000-s-0.00000.icc",
        )

    def test_legacy_description_tag_is_supported(self):
        profile = make_profile("opRGB", kind="desc")

        self.assertEqual(profile_description(profile), "opRGB")
        self.assertEqual(profile_filename(profile), "opRGB.icc")

    def test_dump_identifier_must_be_in_profile_record(self):
        dump = bytearray(300)
        dump[64:76] = b"C13210_MI_00"

        self.assertEqual(profile_identifier(dump, 200), "C13210_MI_00")
        self.assertIsNone(profile_identifier(dump, 199))


class ExtractionTests(unittest.TestCase):
    def test_extracts_profiles_into_created_target_directory(self):
        profile = bytearray(make_profile("Example"))
        struct.pack_into(">I", profile, 0, len(profile))
        profile[8] = 4
        profile[12:16] = b"mntr"
        profile[36:40] = b"acsp"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dump = root / "input.dmp"
            dump.write_bytes(profile + profile)
            target = root / "nested" / "profiles"
            original_cwd = Path.cwd()
            try:
                os.chdir(root)
                with patch("sys.argv", ["extract-icc-profiles", str(dump), str(target)]):
                    with patch("iccdev.validate_profile") as validate_profile:
                        validate_profile.return_value.status = iccdev.ValidationStatus.OK
                        with redirect_stdout(io.StringIO()):
                            self.assertEqual(main(), 0)
                self.assertEqual((target / "Example.icc").read_bytes(), bytes(profile))
                self.assertFalse((root / "Example.icc").exists())
                validate_profile.assert_called_once()
            finally:
                os.chdir(original_cwd)

    def test_requires_output_directory_and_reports_no_profiles(self):
        with patch("sys.argv", ["extract-icc-profiles", "input.dmp"]):
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    main()
            self.assertEqual(raised.exception.code, 2)

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            dump = root / "input.dmp"
            dump.write_bytes(b"no profiles")
            target = root / "profiles"
            target.mkdir()
            with patch("sys.argv", ["extract-icc-profiles", str(dump), str(target)]):
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(main(), 1)
            self.assertEqual(list(target.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
