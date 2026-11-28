import struct
import unittest

from extract_icc_profiles import (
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


if __name__ == "__main__":
    unittest.main()
