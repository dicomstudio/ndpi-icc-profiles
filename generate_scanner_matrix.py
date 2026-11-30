#!/usr/bin/env python3
"""Generate and inspect NDPI files to map scanner product numbers to names."""

import argparse
import json
from pathlib import Path
import re
import shutil
import sys

from generate_data_matrix import ROOT, check_tiff, run_command


# Known product numbers from opentile's NDPI matrix and this repository.
MODELS = (
    "NanoZoomer", "C9600-12", "C10730-12", "C12000-02",
    "C12740", "C13140", "C13210", "C13210-01",
    "C13220", "C13220-01", "C13220-31",
    "C13220-01MD", "C13220-11MDJ", "C13220-21MDEU",
    "C13220-61MDK", "C13220-71MD", "C13239", "C13239-01",
    "C16300-11MDJ", "C16300-21MDEU", "C16300-31MDCA",
    "C16300-61MDK", "C16300-71MD", "C16600-21MDEU",
    "C17400-00MD", "C17400-21MDEU",
)


def validate_models(models):
    if not models:
        raise ValueError("model list is empty")
    seen = set()
    for model in models:
        if not isinstance(model, str) or not model or not model.isascii() or "\0" in model:
            raise ValueError(f"invalid Model: {model!r}")
        if model in seen:
            raise ValueError(f"duplicate Model: {model!r}")
        seen.add(model)


def read_manifest(data_dir):
    path = data_dir / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or manifest.get("version") != 1:
        raise ValueError(f"invalid manifest: {path}")
    models = manifest.get("models")
    if not isinstance(models, list) or not isinstance(manifest.get("size"), str):
        raise ValueError(f"invalid manifest: {path}")
    validate_models(models)
    return manifest


def case_directory(data_dir, index):
    return data_dir / f"case-{index:03d}"


def read_inspection(path, model):
    result = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(result, dict) or not isinstance(result.get("info"), dict):
        raise ValueError(f"invalid info/controls JSON: {path}")
    if not isinstance(result.get("controls"), dict):
        raise ValueError(f"missing controls in {path}")
    reported = result["info"].get("Scanner model")
    if not isinstance(reported, str) or not reported.strip():
        raise ValueError(f"missing Scanner model in {path}")
    reported = reported.strip()
    if reported == model:
        return None
    match = re.fullmatch(r"(.+?) \(([^()]*)\)", reported)
    if match and match.group(1).strip():
        name, reported_model = match.groups()
        if reported_model == model:
            return name.strip()
        # OCR can confuse 1/I/l and 0/O and insert spaces within a model number.
        normalize = lambda value: re.sub(r"\s+", "", value).upper().translate(
            str.maketrans({"I": "1", "L": "1", "O": "0"})
        )
        if normalize(reported_model) == normalize(model):
            print(f"Warning: OCR Model mismatch in {path}: {reported_model!r}, expected {model!r}; review",
                  file=sys.stderr)
            return name.strip()
    raise ValueError(f"unexpected Scanner model in {path}: {reported!r}; expected {model!r}")


def generate(data_dir, size):
    validate_models(MODELS)
    manifest = {"version": 1, "size": size, "models": list(MODELS)}
    data_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = data_dir / "manifest.json"
    if manifest_path.exists():
        if read_manifest(data_dir) != manifest:
            raise ValueError("existing manifest differs from the current models or size")
    else:
        if any(data_dir.iterdir()):
            raise ValueError(f"{data_dir} is not empty and has no scanner manifest")
        with manifest_path.open("x", encoding="utf-8") as output:
            json.dump(manifest, output, indent=2)
            output.write("\n")

    source = data_dir / "source.tiff"
    if not source.exists():
        if any(case_directory(data_dir, i).exists() for i in range(1, len(MODELS) + 1)):
            raise ValueError(f"source is missing for existing cases in {data_dir}")
        pending = data_dir / "source.pending.tiff"
        pending.unlink(missing_ok=True)
        run_command(
            [sys.executable, str(ROOT / "generate_tiff.py"), str(pending),
             "--size", size, "--jpeg"],
            data_dir / "commands.txt",
        )
        check_tiff(pending)
        pending.rename(source)
    else:
        check_tiff(source)

    for index, model in enumerate(MODELS, 1):
        case_dir = case_directory(data_dir, index)
        case_dir.mkdir(exist_ok=True)
        slide = case_dir / "slide.ndpi"
        print(f"Generating {index}/{len(MODELS)}: {model}", flush=True)
        if not slide.exists():
            if (case_dir / "info-controls.json").exists():
                raise ValueError(f"slide is missing for existing inspection in {case_dir}")
            pending = case_dir / "slide.pending.ndpi"
            pending.unlink(missing_ok=True)
            run_command(
                [sys.executable, str(ROOT / "tiff2ndpi.py"), str(source),
                 str(pending), "--model", model, "--authcode"],
                case_dir / "commands.txt",
            )
            if not pending.is_file() or not pending.stat().st_size:
                raise ValueError(f"converter did not produce {pending}")
            pending.rename(slide)
        elif not slide.is_file() or not slide.stat().st_size:
            raise ValueError(f"invalid slide: {slide}")


def inspect(data_dir, driver, timeout, driver_python=None):
    manifest = read_manifest(data_dir)
    if Path(driver).suffix.lower() == ".py":
        script = Path(driver).resolve()
        interpreter = shutil.which(driver_python or sys.executable)
        if not script.is_file() or not interpreter:
            raise ValueError("driver script or its Python interpreter not found")
        command = [interpreter, str(script)]
    else:
        executable = shutil.which(driver)
        if not executable:
            raise ValueError("ndpview-driver executable not found")
        command = [executable]

    for index, model in enumerate(manifest["models"], 1):
        slide = case_directory(data_dir, index) / "slide.ndpi"
        if not slide.is_file() or not slide.stat().st_size:
            raise ValueError(f"missing or invalid {slide}; complete generation first")
    for index, model in enumerate(manifest["models"], 1):
        case_dir = case_directory(data_dir, index)
        result = case_dir / "info-controls.json"
        if result.exists():
            read_inspection(result, model)
            print(f"Skipping completed inspection {index}/{len(manifest['models'])}: {model}", flush=True)
            continue
        print(f"Inspecting {index}/{len(manifest['models'])}: {model}", flush=True)
        stdout = run_command(
            command + ["--info", "--controls", "--allow-partial-info", str(case_dir / "slide.ndpi")],
            case_dir / "commands.txt", timeout=timeout, capture=True,
        )
        pending = case_dir / "info-controls.pending.json"
        pending.write_text(stdout, encoding="utf-8")
        read_inspection(pending, model)
        pending.rename(result)


def summarize(data_dir, output_path, force):
    manifest = read_manifest(data_dir)
    if output_path.exists() and not force:
        raise FileExistsError(f"{output_path} already exists; use --force to replace it")
    groups = {}
    unknown = []
    for index, model in enumerate(manifest["models"], 1):
        result = case_directory(data_dir, index) / "info-controls.json"
        if not result.is_file():
            raise ValueError(f"missing {result}; complete all inspections first")
        name = read_inspection(result, model)
        if name is None:
            unknown.append(model)
        else:
            groups.setdefault(name, []).append(model)
    with output_path.open("w" if force else "x", encoding="utf-8") as output:
        json.dump(groups, output, indent=2, ensure_ascii=False)
        output.write("\n")
    print(f"Results: {output_path}")
    if unknown:
        print("Unrecognized models omitted: " + ", ".join(unknown))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="stage", required=True)
    generate_parser = subparsers.add_parser("generate", help="generate black JPEG NDPI files")
    inspect_parser = subparsers.add_parser("inspect", help="inspect and resume with ndpview-driver")
    summary_parser = subparsers.add_parser("summarize", help="write the scanner name matrix")
    for subparser in (generate_parser, inspect_parser, summary_parser):
        subparser.add_argument("--data-dir", type=Path, default=Path("scanners"))
    generate_parser.add_argument("--size", default="1920,1200", help="image dimensions (default: 1920,1200)")
    inspect_parser.add_argument("--driver", default="ndpview-driver", help="driver executable or Python source")
    inspect_parser.add_argument("--driver-python", help="Python interpreter for a driver source file")
    inspect_parser.add_argument("--timeout", type=int, default=180, help="seconds per inspection (default: 180)")
    summary_parser.add_argument("--output", type=Path, default=Path("SCANNERS.json"))
    summary_parser.add_argument("--force", action="store_true", help="replace an existing output")
    args = parser.parse_args()
    try:
        data_dir = args.data_dir.resolve()
        if args.stage == "generate":
            generate(data_dir, args.size)
        elif args.stage == "inspect":
            if args.timeout <= 0:
                raise ValueError("timeout must be positive")
            inspect(data_dir, args.driver, args.timeout, args.driver_python)
        else:
            summarize(data_dir, args.output, args.force)
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f"Error: {error}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
