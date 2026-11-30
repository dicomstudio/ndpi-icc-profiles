#!/usr/bin/env python3
"""Generate slides, export them with NDP.view, and compare ICC profiles."""

import argparse
from contextlib import redirect_stdout
from io import StringIO
from itertools import product
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from PIL import Image, ImageCms

import compare_tiff_with_spatial_diff as comparison


ROOT = Path(__file__).resolve().parent

# Edit these lists to change the Cartesian product, or replace MATRIX with
# explicit (Model, CaptureMode, compression) tuples. None omits CaptureMode.
MODELS = ("NONE", "C12740", "C13140", "C13210", "C13220", "C13239")
CAPTURE_MODES = (None, 0, 17)
COMPRESSIONS = ("jpeg", "jpegxr")
MATRIX = list(product(MODELS, CAPTURE_MODES, COMPRESSIONS))

THRESHOLD_PERCENT = 0.05


def run_command(command, log, timeout=None, capture=False):
    with log.open("a", encoding="utf-8") as output:
        output.write(f"$ {subprocess.list2cmdline(command)}\n")
        output.flush()
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as captured:
            environment = os.environ.copy()
            environment["PYTHONIOENCODING"] = "utf-8"
            try:
                result = subprocess.run(
                    command, stdout=captured if capture else output,
                    stderr=output if capture else subprocess.STDOUT,
                    timeout=timeout, env=environment,
                )
            except subprocess.TimeoutExpired as error:
                output.write(f"Timed out after {timeout} seconds\n\n")
                raise RuntimeError(
                    f"command timed out after {timeout} seconds; see {log}; "
                    "the viewer may still need to be closed"
                ) from error
            captured.seek(0)
            stdout = captured.read() if capture else ""
            if capture:
                output.write(stdout)
        output.write(f"Exit code: {result.returncode}\n\n")
    if result.returncode:
        raise RuntimeError(f"command failed ({result.returncode}); see {log}")
    return stdout


def validate_matrix(matrix):
    seen = set()
    for model, mode, compression in matrix:
        if not isinstance(model, str) or not model or "\0" in model or not model.isascii():
            raise ValueError(f"invalid Model: {model!r}")
        if mode is not None and (type(mode) is not int or not 0 <= mode <= 0xFFFFFFFF):
            raise ValueError(f"invalid CaptureMode: {mode!r}")
        if compression not in COMPRESSIONS:
            raise ValueError(f"invalid compression: {compression!r}")
        if (model, mode, compression) in seen:
            raise ValueError(f"duplicate matrix entry: {(model, mode, compression)!r}")
        seen.add((model, mode, compression))
    if not seen:
        raise ValueError("matrix is empty")


def read_manifest(data_dir):
    manifest_path = data_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("version") != 1:
        raise ValueError(f"invalid manifest: {manifest_path}")
    entries = manifest.get("matrix")
    if not isinstance(entries, list) or any(
        not isinstance(entry, list) or len(entry) != 3 for entry in entries
    ):
        raise ValueError(f"invalid matrix in {manifest_path}")
    matrix = [tuple(entry) for entry in entries]
    validate_matrix(matrix)
    if not isinstance(manifest.get("size"), str):
        raise ValueError(f"invalid size in {manifest_path}")
    return manifest


def case_directory(data_dir, index):
    return data_dir / f"case-{index:03d}"


def check_tiff(path):
    with Image.open(path) as image:
        if image.format != "TIFF" or image.n_frames != 1:
            raise ValueError(f"{path} must be a single-image TIFF")
        image.load()


def read_controls(path):
    result = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(result, dict) or not isinstance(result.get("info"), dict):
        raise ValueError(f"invalid info/controls JSON: {path}")
    controls = result.get("controls")
    if not isinstance(controls, dict) or "Colour profile" not in controls:
        raise ValueError(f"missing Colour profile in {path}")
    value = controls["Colour profile"]
    if value is not True and value is not False and value is not None:
        raise ValueError(f"invalid Colour profile value in {path}: {value!r}")
    return value


def generate(data_dir, size):
    validate_matrix(MATRIX)
    manifest = {"version": 1, "size": size, "matrix": [list(entry) for entry in MATRIX]}
    data_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = data_dir / "manifest.json"
    if manifest_path.exists():
        if read_manifest(data_dir) != manifest:
            raise ValueError("existing manifest differs from the current matrix or size")
    else:
        if any(data_dir.iterdir()):
            raise ValueError(f"{data_dir} is not empty and has no matrix manifest")
        with manifest_path.open("x", encoding="utf-8") as output:
            json.dump(manifest, output, indent=2)
            output.write("\n")

    for index, (model, mode, compression) in enumerate(MATRIX, 1):
        case_dir = case_directory(data_dir, index)
        case_dir.mkdir(exist_ok=True)
        source = case_dir / "source.tiff"
        slide = case_dir / "slide.ndpi"
        log = case_dir / "commands.txt"
        print(f"Generating {index}/{len(MATRIX)}: {model}, {mode}, {compression}", flush=True)
        if not source.exists() and (slide.exists() or (case_dir / "export.tiff").exists()):
            raise ValueError(f"source is missing for existing outputs in {case_dir}")
        if not source.exists():
            pending = case_dir / "source.pending.tiff"
            pending.unlink(missing_ok=True)
            command = [sys.executable, str(ROOT / "generate_tiff.py"), str(pending), "--size", size]
            command += (["--round-trippable-rgb"] if compression == "jpeg"
                        else ["--tile", "256,256", "--block-rgb"])
            run_command(command, log)
            check_tiff(pending)
            pending.rename(source)
        else:
            check_tiff(source)
        if not slide.exists():
            pending = case_dir / "slide.pending.ndpi"
            pending.unlink(missing_ok=True)
            command = [sys.executable, str(ROOT / "tiff2ndpi.py"), str(source),
                       str(pending), "--model", model]
            if mode is not None:
                command += ["--capture_mode", str(mode)]
            if compression == "jpeg":
                command.append("--authcode")
            run_command(command, log)
            if not pending.is_file() or not pending.stat().st_size:
                raise ValueError(f"converter did not produce {pending}")
            pending.rename(slide)
        elif not slide.is_file() or not slide.stat().st_size:
            raise ValueError(f"invalid slide: {slide}")


def export(data_dir, driver, timeout=180, driver_python=None):
    manifest = read_manifest(data_dir)
    if Path(driver).suffix.lower() == ".py":
        script = Path(driver).resolve()
        interpreter = shutil.which(driver_python or sys.executable)
        if not script.is_file() or not interpreter:
            raise ValueError("driver script or its Python interpreter not found")
        driver_command = [interpreter, str(script)]
    else:
        executable = shutil.which(driver)
        if not executable:
            raise ValueError("ndpview-driver executable not found")
        driver_command = [executable]
    for index, _ in enumerate(manifest["matrix"], 1):
        case_dir = case_directory(data_dir, index)
        if not (case_dir / "source.tiff").is_file() or not (case_dir / "slide.ndpi").is_file():
            raise ValueError(f"generation incomplete in {case_dir}; run generate first")
    for index, entry in enumerate(manifest["matrix"], 1):
        case_dir = case_directory(data_dir, index)
        controls = case_dir / "info-controls.json"
        if controls.exists():
            read_controls(controls)
            print(f"Skipping completed inspection {index}/{len(manifest['matrix'])}: {entry}", flush=True)
            continue
        print(f"Inspecting {index}/{len(manifest['matrix'])}: {entry}", flush=True)
        stdout = run_command(
            driver_command + ["--info", "--controls", "--allow-partial-info",
                              str(case_dir / "slide.ndpi")],
            case_dir / "commands.txt", timeout=timeout, capture=True,
        )
        pending = case_dir / "info-controls.pending.json"
        pending.write_text(stdout, encoding="utf-8")
        read_controls(pending)
        pending.rename(controls)
    for index, entry in enumerate(manifest["matrix"], 1):
        case_dir = case_directory(data_dir, index)
        state = read_controls(case_dir / "info-controls.json")
        if state is not True:
            print(f"Skipping export {index}/{len(manifest['matrix'])}: Colour profile is {state}", flush=True)
            continue
        target = case_dir / "export.tiff"
        if target.exists():
            check_tiff(target)
            print(f"Skipping completed export {index}/{len(manifest['matrix'])}: {entry}", flush=True)
            continue
        # The viewer's Save dialog defaults to the slide basename.
        pending = case_dir / "slide.tif"
        pending.unlink(missing_ok=True)
        print(f"Exporting {index}/{len(manifest['matrix'])}: {entry}", flush=True)
        run_command(
            driver_command + ["--format", "tiff", "--export", str(pending),
                              "--colour_profile", "true", "--exit", str(case_dir / "slide.ndpi")],
            case_dir / "commands.txt",
            timeout=timeout,
        )
        check_tiff(pending)
        pending.rename(target)


def measure_profiles(profiles, reference, export_path, case_dir):
    matches = []
    best = None
    errors = []
    for index, profile in enumerate(profiles):
        output = StringIO()
        error_text = ""
        try:
            with redirect_stdout(output):
                _, block_rmse, count = comparison.compare(profile, reference, export_path)
            if block_rmse is None:
                raise ValueError("no qualifying solid 8x8 blocks")
            if best is None or block_rmse < best[1]:
                best = (profile.name, block_rmse, count)
            if block_rmse < THRESHOLD_PERCENT:
                matches.append((profile.name, block_rmse, count))
        except (OSError, ValueError, ImageCms.PyCMSError) as error:
            error_text = f"{profile.name}: {error}"
            errors.append(error_text)
        (case_dir / f"comparison-{index:03d}.txt").write_text(
            f"Profile: {profile}\n{output.getvalue()}"
            + (f"Error: {error_text}\n" if error_text else ""),
            encoding="utf-8",
        )
    return matches, best, errors


def table(rows):
    lines = [
        "| Model | CaptureMode | NDPI compression | Matching profiles (block-center RMSE) | Best RMSE | Status |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for model, mode, compression, matches, best, status in rows:
        matched = ", ".join(f"{name} ({value:.9f}%, n={count})" for name, value, count in matches) or "-"
        best_text = f"{best[0]} ({best[1]:.9f}%, n={best[2]})" if best else "-"
        cells = (model, "absent" if mode is None else str(mode), compression, matched, best_text, status)
        lines.append("| " + " | ".join(str(cell).replace("|", "\\|").replace("\n", " ") for cell in cells) + " |")
    return "\n".join(lines)


def analyze(data_dir, profiles_dir, table_path, force):
    manifest = read_manifest(data_dir)
    profiles = sorted(
        (path.resolve() for path in profiles_dir.iterdir() if path.is_file() and path.suffix.lower() == ".icc"),
        key=lambda path: path.name.casefold(),
    )
    if not profiles:
        raise ValueError(f"no ICC files found in {profiles_dir}")
    if table_path.exists() and not force:
        raise FileExistsError(f"{table_path} already exists; use --force to replace it")
    states = []
    for index, _ in enumerate(manifest["matrix"], 1):
        case_dir = case_directory(data_dir, index)
        controls_path = case_dir / "info-controls.json"
        if not controls_path.is_file():
            raise ValueError(f"missing {controls_path}; complete all inspections first")
        state = read_controls(controls_path)
        states.append(state)
        for name in (("source.tiff", "export.tiff") if state is True else ("source.tiff",)):
            if not (case_dir / name).is_file():
                raise ValueError(f"missing {case_dir / name}; complete all exports first")
            check_tiff(case_dir / name)

    rows = []
    failed = False
    for index, (model, mode, compression) in enumerate(manifest["matrix"], 1):
        case_dir = case_directory(data_dir, index)
        state = states[index - 1]
        if state is not True:
            status = "Colour profile disabled" if state is None else "Colour profile off"
            rows.append((model, mode, compression, [], None, status))
            continue
        print(f"Analyzing {index}/{len(manifest['matrix'])}: {model}, {mode}, {compression}", flush=True)
        matches, best, errors = measure_profiles(
            profiles, case_dir / "source.tiff", case_dir / "export.tiff", case_dir
        )
        failed |= bool(errors)
        rows.append((model, mode, compression, matches, best, "OK" if not errors else "; ".join(errors)))
    header = (
        "# ICC profile matrix\n\n"
        "Matches have solid 8x8 block-center RMSE strictly below 0.05% after a perceptual "
        "ICC-to-sRGB transform. All matches are shown: equivalent profiles or transforms "
        "cannot be distinguished by this test. No match does not establish which profile is used.\n\n"
        "Cases are compared only when the viewer's `--info --controls` reports "
        "`Colour profile: true`; false and disabled controls are not exported.\n\n"
        "This is a sampled metric, not full-image RMSE. See the per-profile comparison files "
        "in the data directory for alignment, scale, and full-image RMSE; inspect those "
        "and the sample counts before interpreting results.\n\n"
    )
    report = header + table(rows) + "\n"
    with table_path.open("w" if force else "x", encoding="utf-8") as output:
        output.write(report)
    print(report)
    print(f"Results: {table_path}")
    return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="stage", required=True)
    generate_parser = subparsers.add_parser("generate", help="generate TIFF and NDPI files")
    export_parser = subparsers.add_parser("export", help="inspect controls and resume NDP.view TIFF exports")
    analyze_parser = subparsers.add_parser("analyze", help="compare all exports against ICC profiles")
    for subparser in (generate_parser, export_parser, analyze_parser):
        subparser.add_argument("--data-dir", type=Path, default=Path("data"))
    generate_parser.add_argument("--size", default="1920,1200", help="image dimensions (default: 1920,1200)")
    export_parser.add_argument("--driver", default="ndpview-driver", help="ndpview-driver executable or Python source")
    export_parser.add_argument("--driver-python", help="Python interpreter for a driver source file")
    export_parser.add_argument("--timeout", type=int, default=180, help="seconds per export (default: 180)")
    analyze_parser.add_argument("--profiles", type=Path, default=Path("."), help="directory containing ICC files")
    analyze_parser.add_argument("--table", type=Path, default=Path("TABLE.md"))
    analyze_parser.add_argument("--force", action="store_true", help="replace an existing table")
    args = parser.parse_args()
    try:
        data_dir = args.data_dir.resolve()
        if args.stage == "generate":
            generate(data_dir, args.size)
        elif args.stage == "export":
            if args.timeout <= 0:
                raise ValueError("timeout must be positive")
            export(data_dir, args.driver, args.timeout, args.driver_python)
        else:
            return analyze(data_dir, args.profiles, args.table, args.force)
    except (OSError, ValueError, RuntimeError, ImageCms.PyCMSError) as error:
        parser.exit(1, f"Error: {error}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
