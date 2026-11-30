import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import ImageCms

from extract_icc_profiles import profile_filename
from extract_icc_profiles2 import executable_from_input


ROOT = Path(__file__).resolve().parent.parent


def make_executable(profiles):
    code = bytearray()
    strings = bytearray()
    for profile, identifier in profiles:
        for index, value in enumerate(profile):
            code.extend(b"\xc6\x84\x24")
            code.extend(struct.pack("<I", 0x1000 + index))
            code.append(value)
        if identifier is not None:
            target = 0x10000 + len(strings)
            strings.extend(identifier.encode("ascii") + b"\0")
            displacement = target - (0x1000 + len(code) + 7)
            code.extend(b"\x48\x8d\x15" + struct.pack("<i", displacement))
        code.extend(b"\x90" * 256)
    if not code:
        code.extend(b"\x90")

    header = bytearray(0x200)
    header[:2] = b"MZ"
    struct.pack_into("<I", header, 60, 0x80)
    header[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<HH", header, 0x84, 0x8664, 2)
    struct.pack_into("<H", header, 0x94, 0xF0)
    struct.pack_into("<H", header, 0x98, 0x20B)
    section = 0x98 + 0xF0
    struct.pack_into("<III", header, section + 12, 0x1000, len(code), len(header))
    struct.pack_into("<I", header, section + 36, 0x20000000)
    struct.pack_into("<III", header, section + 52, 0x10000, len(strings), len(header) + len(code))
    return bytes(header + code + strings)


class ExecutableExtractionTests(unittest.TestCase):
    def test_extracts_profiles_and_distinct_identifiers(self):
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        executable = make_executable([
            (profile, "C13220_MI_00"),
            (profile, "C13140_MI_00"),
            (profile, None),
        ])
        self.assertNotIn(b"acsp", executable)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "viewer.exe"
            source.write_bytes(executable)
            target = root / "nested" / "profiles"
            result = subprocess.run(
                [sys.executable, str(ROOT / "extract_icc_profiles2.py"), str(source), str(target)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            names = {"C13220_MI_00.icc", "C13140_MI_00.icc", profile_filename(profile)}
            self.assertEqual({path.name for path in target.iterdir()}, names)
            for name in names:
                self.assertEqual((target / name).read_bytes(), profile)

    def test_rejects_broken_initializer_and_unsupported_files(self):
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        executable = bytearray(make_executable([(profile, "C13220_MI_00")]))
        executable[0x200 + 100 * 8 + 3] ^= 1
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "viewer.exe"
            target = root / "output"
            for contents, error in (
                (executable, "Invalid ICC initializer"),
                (b"not an executable", "Expected a Windows PE"),
                (make_executable([]), "No supported embedded ICC profiles"),
            ):
                with self.subTest(error=error):
                    source.write_bytes(contents)
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "extract_icc_profiles2.py"),
                         str(source), str(target)],
                        capture_output=True, text=True,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(error, result.stderr)
                    self.assertFalse(target.exists())

    def test_output_directory_is_required(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "extract_icc_profiles2.py"), "viewer.exe"],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("output_dir", result.stderr)

    def test_extracts_direct_viewer_from_zip_without_running_it(self):
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        executable = make_executable([(profile, "C13220_MI_00")])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "viewer.zip"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("../NDPView2.exe", executable)
            target = root / "profiles"
            result = subprocess.run(
                [sys.executable, str(ROOT / "extract_icc_profiles2.py"), str(source), str(target)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((target / "C13220_MI_00.icc").read_bytes(), profile)
            self.assertFalse((root / "NDPView2.exe").exists())

    def test_setup_zip_requires_opt_in_and_selects_extracted_viewer(self):
        profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
        executable = make_executable([(profile, "C13220_MI_00")])
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "setup.zip"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("NDP.view Setup.exe", b"setup")
            with patch("extract_icc_profiles2.subprocess.run") as run:
                with self.assertRaisesRegex(ValueError, "--allow-setup-execution"):
                    with executable_from_input(source, False):
                        pass
                run.assert_not_called()

                def extract_setup(command, **kwargs):
                    self.assertEqual(command[1], "/extract")
                    self.assertEqual(kwargs["env"]["__COMPAT_LAYER"], "RunAsInvoker")
                    viewer = Path(command[2]) / "nested" / "NDPView2.exe"
                    viewer.parent.mkdir()
                    viewer.write_bytes(executable)
                    viewer32 = Path(command[2]) / "32-bit" / "NDPView2.exe"
                    viewer32.parent.mkdir()
                    data32 = bytearray(executable)
                    struct.pack_into("<H", data32, 0x84, 0x14C)
                    viewer32.write_bytes(data32)
                    return subprocess.CompletedProcess(command, 0, "", "")

                run.side_effect = extract_setup
                with patch("extract_icc_profiles2.sys.platform", "win32"):
                    with executable_from_input(source, True) as viewer:
                        self.assertEqual(viewer.read_bytes(), executable)
                self.assertFalse(viewer.exists())
                run.side_effect = None
                run.return_value = subprocess.CompletedProcess([], 3, "", "setup error")
                with patch("extract_icc_profiles2.sys.platform", "win32"):
                    with self.assertRaisesRegex(ValueError, "exit code 3: setup error"):
                        with executable_from_input(source, True):
                            pass

    def test_rejects_ambiguous_zip(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "ambiguous.zip"
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("first/NDPView2.exe", b"first")
                archive.writestr("second/NDPView2.exe", b"second")
            with self.assertRaisesRegex(ValueError, "multiple NDPView2"):
                with executable_from_input(source, False):
                    pass


if __name__ == "__main__":
    unittest.main()
