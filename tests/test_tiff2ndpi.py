import io
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

from tiff2ndpi import _signature, find_signatures, repair


ROOT = Path(__file__).resolve().parent.parent


class SignatureTests(unittest.TestCase):
    def test_signature_vectors(self):
        for count, expected in ((10, 0xA40E562A), (50, 0xE08E3ECB)):
            offsets = [20 + i * 100 for i in range(count)]
            data = bytes((i * 13 + 7) % 256 for i in range(offsets[-1] + 100))
            with self.subTest(count=count):
                self.assertEqual(_signature(io.BytesIO(data), len(data), 0, len(data), offsets), expected)

    def test_repair_copies_only_signature_and_refuses_overwrite(self):
        count = 50
        offsets = [20 + i * 100 for i in range(count)]
        image = bytes((i * 13 + 7) % 256 for i in range(offsets[-1] + 100))
        image_offset = 256
        index_offset = image_offset + len(image)
        tags = [(273, 4, 1, image_offset), (279, 4, 1, len(image)),
                (65426, 4, count, index_offset), (65428, 4, 1, 0)]
        header = b"II\x2a\x00" + struct.pack("<I", 8)
        directory = struct.pack("<H", len(tags))
        directory += b"".join(struct.pack("<HHII", *entry) for entry in tags)
        directory += struct.pack("<I", 0)
        contents = (header + directory).ljust(image_offset, b"\0")
        contents += image + struct.pack(f"<{count}I", *offsets)
        with tempfile.TemporaryDirectory() as temp:
            source, target = Path(temp) / "source.ndpi", Path(temp) / "fixed.ndpi"
            source.write_bytes(contents)
            changes = repair(source, target)
            self.assertEqual(changes, [(54, 0, 0)])
            expected = bytearray(contents)
            struct.pack_into("<I", expected, 54, 0)
            self.assertEqual(target.read_bytes(), expected)
            self.assertEqual(source.read_bytes(), contents)
            with self.assertRaises(FileExistsError):
                repair(source, target)
            target.write_bytes(b"existing")
            changes = repair(source, target, force=True, authcode=True)
            self.assertEqual(changes, [(54, 0, 0xE08E3ECB)])
            struct.pack_into("<I", expected, 54, 0xE08E3ECB)
            self.assertEqual(target.read_bytes(), expected)

    def test_rejects_bad_interval_and_directory_cycle(self):
        with self.assertRaisesRegex(ValueError, "Invalid JPEG restart interval"):
            _signature(io.BytesIO(b"\0" * 100), 100, 0, 100, [0] * 6)
        with self.assertRaisesRegex(ValueError, "Cycle"):
            find_signatures(io.BytesIO(b"II\x2a\x00\x08\x00\x00\x00\x00\x00\x08\x00\x00\x00"))

    def test_adds_filter_set_as_null_terminated_ascii(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.tiff"
            subprocess.run(
                [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                 "--size", "64,64", "--jpeg"],
                check=True,
            )
            for value in ("abc", "value"):
                with self.subTest(value=value):
                    target = Path(temp) / f"{value}.ndpi"
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "tiff2ndpi.py"), str(source),
                         str(target), "--filter_set", value],
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    data = target.read_bytes()
                    directory = struct.unpack_from("<I", data, 4)[0]
                    count = struct.unpack_from("<H", data, directory)[0]
                    entry = next(
                        struct.unpack_from("<HHII", data, directory + 2 + 12 * index)
                        for index in range(count)
                        if struct.unpack_from(
                            "<H", data, directory + 2 + 12 * index
                        )[0] == 65434
                    )
                    encoded = value.encode("ascii") + b"\0"
                    self.assertEqual(entry[:3], (65434, 2, len(encoded)))
                    self.assertLess(entry[3], directory)
                    self.assertEqual(entry[3] % 2, 0)
                    payload = data[entry[3]:entry[3] + entry[2]]
                    self.assertEqual(payload, encoded)
                    if len(encoded) > 4:
                        with Image.open(target) as image:
                            self.assertEqual(image.tag_v2[65434], value)

            invalid_target = Path(temp) / "invalid.ndpi"
            invalid = subprocess.run(
                [sys.executable, str(ROOT / "tiff2ndpi.py"), str(source),
                 str(invalid_target), "--filter_set", "filtér"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(invalid.returncode, 0)
            self.assertIn("ASCII", invalid.stderr)
            self.assertFalse(invalid_target.exists())
            with self.assertRaisesRegex(ValueError, "NUL"):
                repair(source, invalid_target, filter_set="bad\0")
            self.assertFalse(invalid_target.exists())

            signed = Path(temp) / "signed.ndpi"
            repair(source, signed)
            signed_option_target = Path(temp) / "signed-filter-set.ndpi"
            signed_result = subprocess.run(
                [sys.executable, str(ROOT / "tiff2ndpi.py"), str(signed),
                 str(signed_option_target), "--filter_set", "value"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(signed_result.returncode, 0)
            self.assertIn("only be used when adding", signed_result.stderr)
            self.assertFalse(signed_option_target.exists())

    def test_capture_mode_for_jpeg_and_tiled_input(self):
        with tempfile.TemporaryDirectory() as temp:
            for layout, options in (("jpeg", ["--jpeg"]), ("tiled", ["--tile", "16,16"])):
                source = Path(temp) / f"{layout}.tiff"
                subprocess.run(
                    [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                     "--size", "64,64", *options],
                    check=True,
                )
                original = source.read_bytes()
                directory = struct.unpack_from("<I", original, 4)[0]
                count = struct.unpack_from("<H", original, directory)[0]
                with_existing = bytearray(original)
                new_directory = len(with_existing) + len(with_existing) % 2
                with_existing.extend(bytes(new_directory - len(with_existing)))
                with_existing.extend(struct.pack("<H", count + 1))
                with_existing.extend(original[directory + 2:directory + 2 + count * 12])
                with_existing.extend(struct.pack("<HHII", 65441, 3, 1, 7))
                with_existing.extend(struct.pack("<I", 0))
                struct.pack_into("<I", with_existing, 4, new_directory)

                for existing, value in ((False, None), (False, 0), (False, 0xFFFFFFFF),
                                        (True, None), (True, 123)):
                    with self.subTest(layout=layout, existing=existing, value=value):
                        source.write_bytes(with_existing if existing else original)
                        target = Path(temp) / "output.ndpi"
                        command = [
                            sys.executable, str(ROOT / "tiff2ndpi.py"),
                            str(source), str(target), "--force",
                        ]
                        if value is not None:
                            command.extend(("--capture_mode", str(value)))
                        result = subprocess.run(command, capture_output=True, text=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        data = target.read_bytes()
                        output_directory = struct.unpack_from("<I", data, 4)[0]
                        output_count = struct.unpack_from("<H", data, output_directory)[0]
                        entries = [
                            struct.unpack_from("<HHII", data, output_directory + 2 + 12 * i)
                            for i in range(output_count)
                        ]
                        matches = [entry for entry in entries if entry[0] == 65441]
                        expected = (
                            [(65441, 4, 1, value)] if value is not None
                            else [(65441, 3, 1, 7)] if existing else []
                        )
                        self.assertEqual(matches, expected)

    def test_capture_mode_rejects_invalid_values_and_signed_input(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.tiff"
            target = Path(temp) / "output.ndpi"
            subprocess.run(
                [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                 "--size", "64,64", "--jpeg"],
                check=True,
            )
            for value in ("-1", "4294967296", "not-an-integer"):
                with self.subTest(value=value):
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "tiff2ndpi.py"), str(source),
                         str(target), "--capture_mode", value],
                        capture_output=True, text=True,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(target.exists())
            signed = Path(temp) / "signed.ndpi"
            repair(source, signed)
            result = subprocess.run(
                [sys.executable, str(ROOT / "tiff2ndpi.py"), str(signed),
                 str(target), "--capture_mode", "0"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("only be used when adding", result.stderr)
            self.assertFalse(target.exists())

    def test_signs_generated_tiff_without_changing_jpeg(self):
        with tempfile.TemporaryDirectory() as temp:
            source, target = Path(temp) / "black.tiff", Path(temp) / "black.ndpi"
            subprocess.run(
                [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                 "--size", "64,64", "--jpeg"], check=True,
            )
            original = source.read_bytes()
            result = subprocess.run(
                [sys.executable, str(ROOT / "tiff2ndpi.py"), str(source), str(target)],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("added", result.stdout)
            with Image.open(target) as image:
                self.assertEqual(image.tag_v2[65428], 0)
            target.write_bytes(b"existing")
            forced = subprocess.run(
                [sys.executable, str(ROOT / "tiff2ndpi.py"), str(source), str(target),
                 "--force", "--authcode"],
                capture_output=True, text=True,
            )
            self.assertEqual(forced.returncode, 0, forced.stderr)
            self.assertIn("added", forced.stdout)
            self.assertEqual(source.read_bytes(), original)
            output = target.read_bytes()
            self.assertEqual(output[8:len(original)], original[8:])
            with target.open("rb") as stream:
                signatures = find_signatures(stream, authcode=True)
                self.assertEqual(signatures[0][1], signatures[0][2])
            with Image.open(source) as before, Image.open(target) as after:
                self.assertEqual(after.size, before.size)
                self.assertEqual(after.convert("RGB").getextrema(), ((0, 0),) * 3)
                self.assertEqual(after.tag_v2[272], "NONE")
                self.assertEqual(after.tag_v2[65428], signatures[0][2])
                self.assertEqual(after.tag_v2[65421], 1.0)
                self.assertEqual(after.tag_v2[282], 1.0)
                self.assertEqual(after.tag_v2[283], 1.0)
                self.assertEqual(after.tag_v2[296], 3)
                self.assertGreaterEqual(len(after.tag_v2[65426]), 6)
                self.assertEqual(after.tag_v2[273], before.tag_v2[273])
                self.assertEqual(after.tag_v2[279], before.tag_v2[279])
                start, length = before.tag_v2[273][0], before.tag_v2[279][0]
                self.assertEqual(output[start:start + length], original[start:start + length])

            zeroed_target = Path(temp) / "zeroed.ndpi"
            zeroed = subprocess.run(
                [sys.executable, str(ROOT / "tiff2ndpi.py"), str(target),
                 str(zeroed_target)],
                capture_output=True, text=True,
            )
            self.assertEqual(zeroed.returncode, 0, zeroed.stderr)
            with Image.open(zeroed_target) as image:
                self.assertEqual(image.tag_v2[65428], 0)

            model_target = Path(temp) / "model.ndpi"
            model_result = subprocess.run(
                [sys.executable, str(ROOT / "tiff2ndpi.py"), str(source),
                 str(model_target), "--model", "Scanner X"],
                capture_output=True, text=True,
            )
            self.assertEqual(model_result.returncode, 0, model_result.stderr)
            model_data = model_target.read_bytes()
            directory = struct.unpack_from("<I", model_data, 4)[0]
            count = struct.unpack_from("<H", model_data, directory)[0]
            model_entry = next(
                struct.unpack_from("<HHII", model_data, directory + 2 + 12 * index)
                for index in range(count)
                if struct.unpack_from("<H", model_data, directory + 2 + 12 * index)[0] == 272
            )
            self.assertEqual(model_entry[:3], (272, 2, len(b"Scanner X\0")))
            self.assertEqual(
                model_data[model_entry[3]:model_entry[3] + model_entry[2]],
                b"Scanner X\0",
            )
            with Image.open(model_target) as image:
                self.assertEqual(image.tag_v2[272], "Scanner X")

            short_model_target = Path(temp) / "short-model.ndpi"
            short_model_result = subprocess.run(
                [sys.executable, str(ROOT / "tiff2ndpi.py"), str(source),
                 str(short_model_target), "--model", "M"],
                capture_output=True, text=True,
            )
            self.assertEqual(short_model_result.returncode, 0, short_model_result.stderr)
            short_model_data = short_model_target.read_bytes()
            short_model_directory = struct.unpack_from("<I", short_model_data, 4)[0]
            short_model_count = struct.unpack_from("<H", short_model_data, short_model_directory)[0]
            short_model_entry = next(
                struct.unpack_from(
                    "<HHII", short_model_data, short_model_directory + 2 + 12 * index
                )
                for index in range(short_model_count)
                if struct.unpack_from(
                    "<H", short_model_data, short_model_directory + 2 + 12 * index
                )[0] == 272
            )
            self.assertEqual(short_model_entry[:3], (272, 2, 2))
            self.assertLess(short_model_entry[3], short_model_directory)
            self.assertEqual(short_model_entry[3] % 2, 0)
            self.assertEqual(
                short_model_data[short_model_entry[3]:short_model_entry[3] + 2],
                b"M\0",
            )

            invalid_target = Path(temp) / "non-ascii.ndpi"
            invalid_result = subprocess.run(
                [sys.executable, str(ROOT / "tiff2ndpi.py"), str(source),
                 str(invalid_target), "--model", "Modèle"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(invalid_result.returncode, 0)
            self.assertIn("ASCII", invalid_result.stderr)
            self.assertFalse(invalid_target.exists())

            with self.assertRaises(FileExistsError):
                repair(source, target, authcode=True)

    def test_converts_uncompressed_tiled_tiff_to_jpegxr(self):
        import imagecodecs

        with tempfile.TemporaryDirectory() as temp:
            for tile_size in ("16,16", "32,32"):
                with self.subTest(tile_size=tile_size):
                    source = Path(temp) / f"source-{tile_size}.tiff"
                    target = Path(temp) / f"output-{tile_size}.ndpi"
                    subprocess.run(
                        [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                         "--size", "17,19", "--tile", tile_size, "--rgb"],
                        check=True,
                    )
                    source_data = bytearray(source.read_bytes())
                    source_directory = struct.unpack_from("<I", source_data, 4)[0]
                    source_count = struct.unpack_from("<H", source_data, source_directory)[0]
                    source_tags = {
                        tag: (kind, amount, value)
                        for tag, kind, amount, value in (
                            struct.unpack_from(
                                "<HHII", source_data,
                                source_directory + 2 + 12 * index,
                            )
                            for index in range(source_count)
                        )
                    }
                    tile_width, tile_length = (int(value) for value in tile_size.split(","))
                    tile_count = (
                        (17 + tile_width - 1) // tile_width
                        * ((19 + tile_length - 1) // tile_length)
                    )
                    source_offsets = (
                        (source_tags[324][2],)
                        if tile_count == 1
                        else struct.unpack_from(
                            f"<{tile_count}I", source_data, source_tags[324][2]
                        )
                    )
                    tile_bytes = tile_width * tile_length * 3
                    expected_tiles = [
                        bytes(source_data[offset:offset + tile_bytes])
                        for offset in source_offsets
                    ]
                    target.write_bytes(b"existing")
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "tiff2ndpi.py"), str(source),
                         str(target), "--model", "C13210", "--force",
                         "--filter_set", "value"],
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("compression 22610", result.stdout)

                    data = target.read_bytes()
                    directory = struct.unpack_from("<I", data, 4)[0]
                    count = struct.unpack_from("<H", data, directory)[0]
                    tags = {
                        tag: (kind, amount, value)
                        for tag, kind, amount, value in (
                            struct.unpack_from("<HHII", data, directory + 2 + 12 * index)
                            for index in range(count)
                        )
                    }
                    self.assertEqual(tags[259], (3, 1, 22610))
                    self.assertEqual(tags[322], (4, 1, tile_width))
                    self.assertEqual(tags[323], (4, 1, tile_length))
                    self.assertEqual(tags[324][:2], (4, tile_count))
                    self.assertEqual(tags[325][:2], (4, tile_count))
                    filter_set_tag = tags[65434]
                    self.assertEqual(filter_set_tag[:2], (2, 6))
                    self.assertEqual(
                        data[filter_set_tag[2]:filter_set_tag[2] + 6], b"value\0"
                    )
                    for strip_tag in (273, 278, 279, 65428, 65426):
                        self.assertNotIn(strip_tag, tags)

                    if tile_count == 1:
                        offsets = (tags[324][2],)
                        sizes = (tags[325][2],)
                    else:
                        offsets = struct.unpack_from(
                            f"<{tile_count}I", data, tags[324][2]
                        )
                        sizes = struct.unpack_from(
                            f"<{tile_count}I", data, tags[325][2]
                        )
                    self.assertEqual(len(offsets), tile_count)
                    for offset, size, tile_data in zip(offsets, sizes, expected_tiles):
                        encoded_tile = data[offset:offset + size]
                        self.assertTrue(encoded_tile.startswith(b"II\xbc"))
                        decoded = imagecodecs.jpegxr_decode(encoded_tile)
                        self.assertEqual(decoded.shape, (tile_length, tile_width, 3))
                        self.assertEqual(decoded.tobytes(), tile_data)
                    model_tag = tags[272]
                    self.assertEqual(
                        data[model_tag[2]:model_tag[2] + model_tag[1]],
                        b"C13210\0",
                    )

    def test_converts_16_bit_rgb_tiles_losslessly(self):
        import imagecodecs
        import numpy as np

        with tempfile.TemporaryDirectory() as temp:
            for tile_size in (16, 32):
                with self.subTest(tile_size=tile_size):
                    source = Path(temp) / f"source-{tile_size}.tiff"
                    target = Path(temp) / f"output-{tile_size}.ndpi"
                    subprocess.run(
                        [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                         "--size", "17,19", "--tile", f"{tile_size},{tile_size}",
                         "--bit-depth", "16"],
                        check=True,
                    )
                    source_data = bytearray(source.read_bytes())
                    directory = struct.unpack_from("<I", source_data, 4)[0]
                    count = struct.unpack_from("<H", source_data, directory)[0]
                    tags = {
                        tag: (kind, amount, value)
                        for tag, kind, amount, value in (
                            struct.unpack_from("<HHII", source_data, directory + 2 + 12 * i)
                            for i in range(count)
                        )
                    }
                    tile_count = tags[324][1]
                    offsets = (
                        (tags[324][2],) if tile_count == 1
                        else struct.unpack_from(f"<{tile_count}I", source_data, tags[324][2])
                    )
                    samples = tile_size * tile_size * 3
                    expected = []
                    for index, offset in enumerate(offsets):
                        tile = ((np.arange(samples, dtype=np.uint32) * 317
                                 + index * 7919) % 65536).astype("<u2")
                        tile[:8] = (0, 1, 255, 256, 1023, 32768, 65534, 65535)
                        raw = tile.tobytes()
                        source_data[offset:offset + len(raw)] = raw
                        expected.append(raw)
                    source.write_bytes(source_data)

                    result = subprocess.run(
                        [sys.executable, str(ROOT / "tiff2ndpi.py"), str(source),
                         str(target), "--model", "C13210"],
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertNotIn("Compatibility mode:", result.stdout)
                    output = target.read_bytes()
                    out_directory = struct.unpack_from("<I", output, 4)[0]
                    out_count = struct.unpack_from("<H", output, out_directory)[0]
                    out_tags = {
                        tag: (kind, amount, value)
                        for tag, kind, amount, value in (
                            struct.unpack_from("<HHII", output, out_directory + 2 + 12 * i)
                            for i in range(out_count)
                        )
                    }
                    self.assertEqual(out_tags[259], (3, 1, 22610))
                    self.assertEqual(
                        struct.unpack_from("<3H", output, out_tags[258][2]), (16, 16, 16)
                    )
                    out_offsets = (
                        (out_tags[324][2],) if tile_count == 1
                        else struct.unpack_from(f"<{tile_count}I", output, out_tags[324][2])
                    )
                    sizes = (
                        (out_tags[325][2],) if tile_count == 1
                        else struct.unpack_from(f"<{tile_count}I", output, out_tags[325][2])
                    )
                    for offset, size, raw in zip(out_offsets, sizes, expected):
                        decoded = imagecodecs.jpegxr_decode(output[offset:offset + size])
                        self.assertEqual(decoded.dtype, np.dtype("uint16"))
                        self.assertEqual(decoded.shape, (tile_size, tile_size, 3))
                        np.testing.assert_array_equal(
                            decoded, np.frombuffer(raw, dtype="<u2").reshape(decoded.shape)
                        )

    def test_converts_grayscale_tiles_losslessly(self):
        import imagecodecs
        import numpy as np

        with tempfile.TemporaryDirectory() as temp:
            for bit_depth in (8, 16):
                for tile_size in (16, 32):
                    with self.subTest(bit_depth=bit_depth, tile_size=tile_size):
                        source = Path(temp) / f"source-{bit_depth}-{tile_size}.tiff"
                        target = Path(temp) / f"output-{bit_depth}-{tile_size}.ndpi"
                        subprocess.run(
                            [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                             "--size", "17,19", "--tile", f"{tile_size},{tile_size}",
                             "--grayscale", "--bit-depth", str(bit_depth)],
                            check=True,
                        )
                        data = bytearray(source.read_bytes())
                        directory = struct.unpack_from("<I", data, 4)[0]
                        count = struct.unpack_from("<H", data, directory)[0]
                        tags = {
                            tag: (kind, amount, value)
                            for tag, kind, amount, value in (
                                struct.unpack_from("<HHII", data, directory + 2 + 12 * i)
                                for i in range(count)
                            )
                        }
                        tile_count = tags[324][1]
                        offsets = (
                            (tags[324][2],) if tile_count == 1
                            else struct.unpack_from(f"<{tile_count}I", data, tags[324][2])
                        )
                        dtype = np.dtype("u1" if bit_depth == 8 else "<u2")
                        expected = []
                        for index, offset in enumerate(offsets):
                            tile = ((np.arange(tile_size * tile_size, dtype=np.uint32) * 317
                                     + index * 7919) % (1 << bit_depth)).astype(dtype)
                            tile[:4] = (0, 1, (1 << bit_depth) - 2, (1 << bit_depth) - 1)
                            raw = tile.tobytes()
                            data[offset:offset + len(raw)] = raw
                            expected.append(tile.reshape(tile_size, tile_size))
                        source.write_bytes(data)
                        target.write_bytes(b"existing")
                        result = subprocess.run(
                            [sys.executable, str(ROOT / "tiff2ndpi.py"), str(source),
                             str(target), "--model", "C13210", "--force"],
                            capture_output=True, text=True,
                        )
                        self.assertEqual(result.returncode, 0, result.stderr)
                        output = target.read_bytes()
                        directory = struct.unpack_from("<I", output, 4)[0]
                        count = struct.unpack_from("<H", output, directory)[0]
                        tags = {
                            tag: (kind, amount, value)
                            for tag, kind, amount, value in (
                                struct.unpack_from("<HHII", output, directory + 2 + 12 * i)
                                for i in range(count)
                            )
                        }
                        self.assertEqual(tags[258], (3, 1, bit_depth))
                        self.assertEqual(tags[259], (3, 1, 22610))
                        self.assertEqual(tags[262], (3, 1, 1))
                        self.assertEqual(tags[277], (3, 1, 1))
                        self.assertEqual(
                            output[tags[272][2]:tags[272][2] + tags[272][1]], b"C13210\0"
                        )
                        offsets = (
                            (tags[324][2],) if tile_count == 1
                            else struct.unpack_from(f"<{tile_count}I", output, tags[324][2])
                        )
                        sizes = (
                            (tags[325][2],) if tile_count == 1
                            else struct.unpack_from(f"<{tile_count}I", output, tags[325][2])
                        )
                        for offset, size, tile in zip(offsets, sizes, expected):
                            decoded = imagecodecs.jpegxr_decode(output[offset:offset + size])
                            self.assertEqual(decoded.dtype, dtype)
                            np.testing.assert_array_equal(decoded, tile)

    def test_compat_reports_rgb8_without_changing_grayscale16_tiles(self):
        import imagecodecs
        import numpy as np

        with tempfile.TemporaryDirectory() as temp:
            for tile_size in (16, 32):
                with self.subTest(tile_size=tile_size):
                    source = Path(temp) / f"source-{tile_size}.tiff"
                    normal = Path(temp) / f"normal-{tile_size}.ndpi"
                    compat = Path(temp) / f"compat-{tile_size}.ndpi"
                    subprocess.run(
                        [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                         "--size", "17,19", "--tile", f"{tile_size},{tile_size}",
                         "--grayscale", "--bit-depth", "16"],
                        check=True,
                    )

                    def read_tags(data):
                        directory = struct.unpack_from("<I", data, 4)[0]
                        count = struct.unpack_from("<H", data, directory)[0]
                        return {
                            tag: (kind, amount, value)
                            for tag, kind, amount, value in (
                                struct.unpack_from("<HHII", data, directory + 2 + 12 * i)
                                for i in range(count)
                            )
                        }

                    source_data = bytearray(source.read_bytes())
                    source_tags = read_tags(source_data)
                    tile_count = source_tags[324][1]

                    def values(data, tag):
                        _, amount, value = tag
                        return ((value,) if amount == 1
                                else struct.unpack_from(f"<{amount}I", data, value))

                    expected = []
                    for index, offset in enumerate(values(source_data, source_tags[324])):
                        tile = ((np.arange(tile_size * tile_size, dtype=np.uint32) * 317
                                 + index * 7919) % 65536).astype("<u2")
                        source_data[offset:offset + tile.nbytes] = tile.tobytes()
                        expected.append(tile.reshape(tile_size, tile_size))
                    if tile_size == 32:
                        directory = len(source_data) + len(source_data) % 2
                        source_data.extend(b"\0" * (directory - len(source_data)))
                        entries = sorted(
                            [(tag, *entry) for tag, entry in source_tags.items()]
                            + [(339, 3, 1, 1)]
                        )
                        source_data.extend(struct.pack("<H", len(entries)))
                        for entry in entries:
                            source_data.extend(struct.pack("<HHII", *entry))
                        source_data.extend(struct.pack("<I", 0))
                        struct.pack_into("<I", source_data, 4, directory)
                    source.write_bytes(source_data)
                    repair(source, normal)
                    compat.write_bytes(b"existing")
                    result = subprocess.run(
                        [sys.executable, str(ROOT / "tiff2ndpi.py"), str(source),
                         str(compat), "--compat", "--force", "--model", "C13210"],
                        capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("Compatibility mode: TIFF metadata falsely reports 8-bit RGB", result.stdout)
                    self.assertIn("BitsPerSample=8,8,8", result.stdout)
                    self.assertIn("SamplesPerPixel=3", result.stdout)
                    self.assertIn("PhotometricInterpretation=RGB", result.stdout)
                    self.assertIn("SampleFormat=unsigned per channel if present", result.stdout)
                    self.assertIn("JPEG XR tiles remain 16-bit grayscale", result.stdout)
                    data = compat.read_bytes()
                    tags = read_tags(data)
                    self.assertEqual(tags[258][:2], (3, 3))
                    self.assertEqual(struct.unpack_from("<3H", data, tags[258][2]), (8, 8, 8))
                    self.assertEqual(tags[262], (3, 1, 2))
                    self.assertEqual(tags[277], (3, 1, 3))
                    self.assertEqual(tags[259], (3, 1, 22610))
                    if tile_size == 32:
                        self.assertEqual(tags[339][:2], (3, 3))
                        self.assertEqual(
                            struct.unpack_from("<3H", data, tags[339][2]), (1, 1, 1)
                        )
                    normal_data = normal.read_bytes()
                    normal_tags = read_tags(normal_data)
                    compat_offsets = values(data, tags[324])
                    compat_sizes = values(data, tags[325])
                    normal_offsets = values(normal_data, normal_tags[324])
                    normal_sizes = values(normal_data, normal_tags[325])
                    self.assertEqual(len(compat_offsets), tile_count)
                    self.assertEqual(compat_sizes, normal_sizes)
                    for offset, size, normal_offset, tile in zip(
                        compat_offsets, compat_sizes, normal_offsets, expected
                    ):
                        encoded = data[offset:offset + size]
                        self.assertEqual(encoded, normal_data[normal_offset:normal_offset + size])
                        decoded = imagecodecs.jpegxr_decode(encoded)
                        self.assertEqual(decoded.dtype, np.dtype("uint16"))
                        np.testing.assert_array_equal(decoded, tile)
                    self.assertEqual(source.read_bytes(), source_data)

    def test_compat_rejects_other_input_layouts(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "output.ndpi"
            for name, options in (
                ("gray8", ["--grayscale"]),
                ("rgb16", ["--bit-depth", "16"]),
                ("rgb8", []),
            ):
                with self.subTest(name=name):
                    source = Path(temp) / f"{name}.tiff"
                    subprocess.run(
                        [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                         "--size", "16,16", "--tile", "16,16", *options],
                        check=True,
                    )
                    with self.assertRaisesRegex(ValueError, "--compat.*16-bit grayscale"):
                        repair(source, target, compat=True)
                    self.assertFalse(target.exists())
            jpeg = Path(temp) / "jpeg.tiff"
            subprocess.run(
                [sys.executable, str(ROOT / "generate_tiff.py"), str(jpeg),
                 "--size", "64,64", "--jpeg"],
                check=True,
            )
            with self.assertRaisesRegex(ValueError, "--compat.*16-bit grayscale"):
                repair(jpeg, target, compat=True)
            self.assertFalse(target.exists())
            signed = Path(temp) / "signed.ndpi"
            repair(jpeg, signed)
            with self.assertRaisesRegex(ValueError, "--compat.*16-bit grayscale"):
                repair(signed, target, compat=True)
            self.assertFalse(target.exists())

    def test_rejects_invalid_grayscale_tile_layouts(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.tiff"
            target = Path(temp) / "output.ndpi"
            subprocess.run(
                [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                 "--size", "16,16", "--tile", "16,16", "--grayscale", "--bit-depth", "16"],
                check=True,
            )
            original = source.read_bytes()
            directory = struct.unpack_from("<I", original, 4)[0]
            count = struct.unpack_from("<H", original, directory)[0]
            entry_offsets = {
                struct.unpack_from("<H", original, directory + 2 + 12 * i)[0]:
                directory + 2 + 12 * i
                for i in range(count)
            }
            for tag, value, error in (
                (262, 0, "PhotometricInterpretation"),
                (277, 3, "tag 277"),
                (258, 12, "uniform 8-bit or 16-bit"),
                (325, 256, "tile byte counts"),
            ):
                with self.subTest(tag=tag):
                    data = bytearray(original)
                    struct.pack_into("<I", data, entry_offsets[tag] + 8, value)
                    source.write_bytes(data)
                    target.write_bytes(b"existing")
                    with self.assertRaisesRegex(ValueError, error):
                        repair(source, target, force=True)
                    self.assertEqual(target.read_bytes(), b"existing")
            data = bytearray(original)
            new_directory = len(data) + len(data) % 2
            data.extend(b"\0" * (new_directory - len(data)))
            entries = [
                struct.unpack_from("<HHII", original, directory + 2 + 12 * i)
                for i in range(count)
            ]
            entries.append((339, 3, 1, 2))
            data.extend(struct.pack("<H", len(entries)))
            for entry in sorted(entries):
                data.extend(struct.pack("<HHII", *entry))
            data.extend(struct.pack("<I", 0))
            struct.pack_into("<I", data, 4, new_directory)
            source.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "SampleFormat"):
                repair(source, target, force=True)
            self.assertEqual(target.read_bytes(), b"existing")

    def test_rejects_unsupported_16_bit_tile_sample_layouts(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.tiff"
            target = Path(temp) / "output.ndpi"
            subprocess.run(
                [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                 "--size", "16,16", "--tile", "16,16", "--bit-depth", "16"],
                check=True,
            )
            original = source.read_bytes()
            directory = struct.unpack_from("<I", original, 4)[0]
            count = struct.unpack_from("<H", original, directory)[0]
            entries = [
                struct.unpack_from("<HHII", original, directory + 2 + i * 12)
                for i in range(count)
            ]
            bits_offset = next(entry[3] for entry in entries if entry[0] == 258)
            mixed = bytearray(original)
            struct.pack_into("<3H", mixed, bits_offset, 16, 8, 16)
            signed = bytearray(original)
            signed_directory = len(signed) + len(signed) % 2
            if len(signed) % 2:
                signed.append(0)
            signed_entries = sorted(entries + [(339, 3, 1, 2)])
            signed.extend(struct.pack("<H", len(signed_entries)))
            for entry in signed_entries:
                signed.extend(struct.pack("<HHII", *entry))
            signed.extend(struct.pack("<I", 0))
            struct.pack_into("<I", signed, 4, signed_directory)
            for data, error in ((mixed, "uniform 8-bit or 16-bit"), (signed, "SampleFormat")):
                with self.subTest(error=error):
                    source.write_bytes(data)
                    with self.assertRaisesRegex(ValueError, error):
                        repair(source, target)
                    self.assertFalse(target.exists())

    def test_jpegxr_tile_output_rejects_authcode(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.tiff"
            target = Path(temp) / "output.ndpi"
            subprocess.run(
                [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                 "--size", "17,19", "--tile", "16,16"],
                check=True,
            )
            result = subprocess.run(
                [sys.executable, str(ROOT / "tiff2ndpi.py"), str(source),
                 str(target), "--authcode"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Authcode calculation", result.stderr)
            self.assertFalse(target.exists())

    def test_rejects_invalid_restart_markers(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.tiff"
            subprocess.run(
                [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                 "--size", "64,64", "--jpeg"], check=True,
            )
            original = source.read_bytes()
            with Image.open(source) as image:
                start = image.tag_v2[273][0]
            dri = original.index(b"\xff\xdd", start)
            restart = original.index(b"\xff\xd0", start)
            for name, changes in (
                ("missing-dri", {dri + 1: 0xFE}),
                ("wrong-dri", {dri + 4: 0, dri + 5: 1}),
                ("wrong-rst", {restart + 1: 0xD4}),
            ):
                with self.subTest(name=name):
                    damaged = bytearray(original)
                    for position, value in changes.items():
                        damaged[position] = value
                    bad = Path(temp) / f"{name}.tiff"
                    output = Path(temp) / f"{name}.ndpi"
                    bad.write_bytes(damaged)
                    with self.assertRaisesRegex(ValueError, "DRI|restart"):
                        repair(bad, output)
                    self.assertFalse(output.exists())

    def test_signs_minimum_jpeg_block_layouts(self):
        with tempfile.TemporaryDirectory() as temp:
            for width, height in ((1, 41), (41, 1)):
                with self.subTest(width=width, height=height):
                    source = Path(temp) / f"{width}.tiff"
                    target = Path(temp) / f"{width}.ndpi"
                    subprocess.run(
                        [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                         "--size", f"{width},{height}", "--jpeg"], check=True,
                    )
                    repair(source, target)
                    with Image.open(target) as image:
                        self.assertEqual(len(image.tag_v2[65426]), 6)
                        self.assertEqual(image.convert("RGB").getextrema(), ((0, 0),) * 3)

    def test_validates_existing_restart_index(self):
        with tempfile.TemporaryDirectory() as temp:
            source, signed = Path(temp) / "source.tiff", Path(temp) / "signed.ndpi"
            subprocess.run(
                [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                 "--size", "64,64", "--jpeg"], check=True,
            )
            repair(source, signed, authcode=True)
            data = bytearray(signed.read_bytes())
            directory = struct.unpack_from("<I", data, 4)[0]
            count = struct.unpack_from("<H", data, directory)[0]
            positions = {}
            for index in range(count):
                position = directory + 2 + index * 12
                tag, _, _, value = struct.unpack_from("<HHII", data, position)
                positions[tag] = (position, value)
            struct.pack_into("<H", data, positions[65428][0], 65429)
            unsigned = Path(temp) / "unsigned.tiff"
            unsigned.write_bytes(data)
            repaired = Path(temp) / "repaired.ndpi"
            repair(unsigned, repaired, authcode=True)
            with repaired.open("rb") as stream:
                signatures = find_signatures(stream, authcode=True)
                self.assertEqual(signatures[0][1], signatures[0][2])
            data[positions[65426][1]] ^= 1
            unsigned.write_bytes(data)
            bad_output = Path(temp) / "bad.ndpi"
            with self.assertRaisesRegex(ValueError, "65426"):
                repair(unsigned, bad_output)
            self.assertFalse(bad_output.exists())

    def test_adds_signature_to_single_directory_ndpi(self):
        with tempfile.TemporaryDirectory() as temp:
            source, signed = Path(temp) / "source.tiff", Path(temp) / "signed.ndpi"
            subprocess.run(
                [sys.executable, str(ROOT / "generate_tiff.py"), str(source),
                 "--size", "64,64", "--jpeg"], check=True,
            )
            repair(source, signed, authcode=True, capture_mode=7)
            data = bytearray(signed.read_bytes())
            directory = struct.unpack_from("<I", data, 4)[0]
            count = struct.unpack_from("<H", data, directory)[0]
            for index in range(count):
                position = directory + 2 + index * 12
                if struct.unpack_from("<H", data, position)[0] == 65428:
                    struct.pack_into("<HHII", data, position, 65420, 3, 1, 1)
                    break
            else:
                self.fail("signature tag missing")
            data[8:12] = bytes(4)
            data.extend(bytes(4 + count * 4))
            for index in range(count):
                position = directory + 2 + index * 12
                if struct.unpack_from("<H", data, position)[0] == 65441:
                    struct.pack_into("<I", data, directory + 2 + count * 12 + 8 + index * 4, 1)
                    break
            else:
                self.fail("capture mode tag missing")
            unsigned = Path(temp) / "unsigned.ndpi"
            unsigned.write_bytes(data)
            target = Path(temp) / "repaired.ndpi"
            repair(unsigned, target, authcode=True, model="M", filter_set="abc",
                   capture_mode=123)
            result = target.read_bytes()
            new_directory = struct.unpack_from("<Q", result, 4)[0]
            new_count = struct.unpack_from("<H", result, new_directory)[0]
            extension_start = new_directory + 2 + new_count * 12 + 8
            self.assertEqual(result[extension_start:extension_start + new_count * 4],
                             bytes(new_count * 4))
            new_entries = {
                entry[0]: entry
                for entry in (
                    struct.unpack_from(
                        "<HHII", result, new_directory + 2 + index * 12
                    )
                    for index in range(new_count)
                )
            }
            self.assertEqual(new_entries[65441], (65441, 4, 1, 123))
            for tag, value in ((272, b"M\0"), (65434, b"abc\0")):
                entry = new_entries[tag]
                self.assertEqual(entry[1:3], (2, len(value)))
                self.assertLess(entry[3], new_directory)
                self.assertEqual(entry[3] % 2, 0)
                self.assertEqual(result[entry[3]:entry[3] + entry[2]], value)
            with target.open("rb") as stream:
                signatures = find_signatures(stream, authcode=True)
                self.assertEqual(signatures[0][1], signatures[0][2])


if __name__ == "__main__":
    unittest.main()
