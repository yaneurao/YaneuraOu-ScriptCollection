#!/usr/bin/env python3
"""
Copy teacher files from multiple folders in round-robin filename order.

This is intended for trainer.py input folders where .hcpe and .hcpe3 files can
coexist and are consumed in sorted filename order.
"""

from __future__ import annotations

import argparse
from contextlib import nullcontext
import csv
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import tempfile

try:
    from .atomic_output import atomic_text_output
    from .input_files import discover_files
    from .output_names import reject_directory_targets
except ImportError:
    from atomic_output import atomic_text_output
    from input_files import discover_files
    from output_names import reject_directory_targets


@dataclass(frozen=True)
class SourceSpec:
    source_dir: Path
    patterns: list[str]
    files: list[Path]


@dataclass(frozen=True)
class OutputItem:
    index: int
    source_index: int
    input_file: Path
    output_file: Path


def is_relative_to(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def normalize_pattern(value: str) -> str:
    if value.startswith("."):
        return f"*{value}"
    return value


def parse_source_args(source_args: list[list[str]]) -> list[tuple[Path, list[str]]]:
    sources: list[tuple[Path, list[str]]] = []
    for values in source_args:
        if len(values) > 2:
            raise ValueError("--source must be DIR or DIR PATTERN")
        source_dir = Path(values[0])
        patterns = [normalize_pattern(values[1])] if len(values) == 2 else ["*.hcpe", "*.hcpe3"]
        sources.append((source_dir, patterns))
    return sources


def collect_files(source_dir: Path, output_dir: Path, patterns: list[str], recursive: bool) -> list[Path]:
    resolved_output_dir = output_dir.resolve()
    resolved_source_dir = source_dir.resolve()
    output_contains_source = is_relative_to(resolved_source_dir, resolved_output_dir)
    files: dict[Path, None] = {}
    for pattern in patterns:
        candidates = discover_files(source_dir, pattern, recursive)
        for path in candidates:
            if not path.is_file():
                continue
            resolved_path = path.resolve()
            if (is_relative_to(resolved_path, resolved_output_dir)
                    and not (output_contains_source and is_relative_to(resolved_path, resolved_source_dir))):
                continue
            files[path] = None
    return sorted(files)


def build_sources(args: argparse.Namespace) -> list[SourceSpec]:
    sources: list[SourceSpec] = []
    for source_dir, patterns in parse_source_args(args.source):
        if not source_dir.is_dir():
            raise FileNotFoundError(f"source folder not found: {source_dir}")
        if source_dir.resolve() == args.output.resolve():
            raise ValueError("source folders and --output must be different folders")

        files = collect_files(source_dir, args.output, patterns, args.recursive)
        if not files:
            raise FileNotFoundError(
                f"no input files found in {source_dir}: {', '.join(patterns)}"
            )
        sources.append(SourceSpec(source_dir, patterns, files))
    return sources


def iter_round_robin(sources: list[SourceSpec], output_dir: Path, digits: int) -> list[OutputItem]:
    positions = [0 for _ in sources]
    items: list[OutputItem] = []
    index = 1

    while True:
        made_progress = False
        for source_index, source in enumerate(sources, start=1):
            position = positions[source_index - 1]
            if position >= len(source.files):
                continue
            input_file = source.files[position]
            output_file = output_dir / f"{index:0{digits}d}-{input_file.name}"
            items.append(OutputItem(index, source_index, input_file, output_file))
            positions[source_index - 1] += 1
            index += 1
            made_progress = True
        if not made_progress:
            break

    return items


def copy_item(item: OutputItem, method: str) -> None:
    item.output_file.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f'.{item.output_file.name}.', suffix='.tmp', dir=item.output_file.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        if method == "copy":
            shutil.copy2(item.input_file, temporary)
        elif method == "hardlink":
            temporary.unlink()
            # On some platforms os.link() links the symlink itself even when
            # follow_symlinks defaults to True. Resolve it so relative symlinks
            # do not become broken when the output is moved to another folder.
            os.link(item.input_file.resolve(strict=True), temporary)
        else:
            raise ValueError(f"unknown copy method: {method}")
        os.replace(temporary, item.output_file)
    finally:
        temporary.unlink(missing_ok=True)


def write_manifest_header(manifest) -> None:
    csv.writer(manifest, delimiter='\t', lineterminator='\n').writerow(
        ['index', 'output', 'source_index', 'input', 'bytes']
    )


def write_manifest_row(manifest, item: OutputItem) -> None:
    csv.writer(manifest, delimiter='\t', lineterminator='\n').writerow(
        [item.index, item.output_file, item.source_index, item.input_file, item.input_file.stat().st_size]
    )


def prior_manifest_outputs(manifest_path: Path, output_dir: Path) -> list[Path]:
    """Find prior output names without treating unrelated numbered files as ours."""
    paths = []
    with manifest_path.open('r', encoding='utf-8', newline='') as file:
        reader = csv.DictReader(file, delimiter='\t')
        if reader.fieldnames != ['index', 'output', 'source_index', 'input', 'bytes']:
            raise ValueError(f'invalid previous manifest: {manifest_path}')
        for row in reader:
            try:
                index = int(row['index'])
                output_name = Path(row['output']).name
                source_name = Path(row['input']).name
            except (TypeError, ValueError) as exc:
                raise ValueError(f'invalid previous manifest: {manifest_path}') from exc
            prefix, sep, suffix = output_name.partition('-')
            if index <= 0 or not sep or not prefix.isascii() or not prefix.isdigit() or int(prefix) != index or suffix != source_name:
                raise ValueError(f'invalid previous manifest output: {output_name}')
            paths.append(output_dir / output_name)
    return paths


def obsolete_manifest_outputs(old_outputs: list[Path], items: list[OutputItem]) -> list[Path]:
    # Windowsでは大小文字が違っても同じ出力ファイルになる。
    current_names = {os.path.normcase(item.output_file.name) for item in items}
    return [path for path in old_outputs if os.path.normcase(path.name) not in current_names]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Copy .hcpe/.hcpe3 teacher files from source folders in round-robin order."
    )
    parser.add_argument("-o", "--output", type=Path, required=True, help="output folder")
    parser.add_argument(
        "-s",
        "--source",
        nargs="+",
        action="append",
        required=True,
        metavar="VALUE",
        help="source folder, optionally followed by a glob pattern or extension such as .hcpe3",
    )
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="recursively collect input files from each source folder",
    )
    parser.add_argument(
        "--digits",
        type=int,
        default=4,
        help="zero-padding width for output file numbers",
    )
    parser.add_argument(
        "--method",
        choices=("copy", "hardlink"),
        default="copy",
        help="how to create output files",
    )
    parser.add_argument(
        "--manifest",
        default="interleaved-manifest.tsv",
        help="manifest filename under the output folder",
    )
    parser.add_argument(
        "--no-manifest",
        action="store_true",
        help="do not write the manifest TSV file",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="allow overwriting existing output and manifest files",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.digits <= 0:
        raise ValueError("--digits must be positive")

    sources = build_sources(args)
    items = iter_round_robin(sources, args.output, args.digits)
    if len(str(len(items))) > args.digits:
        raise ValueError(
            f"--digits={args.digits} is too small for {len(items)} output files"
        )

    manifest_path = args.output / args.manifest
    reject_directory_targets([item.output_file for item in items]
                             + ([] if args.no_manifest else [manifest_path]))
    if not args.no_manifest:
        for item in items:
            if manifest_path.resolve() == item.output_file.resolve() or (
                manifest_path.exists() and item.output_file.exists()
                and os.path.samefile(manifest_path, item.output_file)
            ):
                raise ValueError(f"manifest must not be the same file as an output: {item.output_file}")
            if is_relative_to(manifest_path.parent.resolve(), item.output_file.resolve()):
                raise ValueError(f"manifest directory must not be inside an output file: {item.output_file}")
    if not args.no_manifest and manifest_path.exists():
        manifest_stat = manifest_path.stat()
        for item in items:
            source_stat = item.input_file.stat()
            if (manifest_stat.st_dev, manifest_stat.st_ino) == (source_stat.st_dev, source_stat.st_ino):
                raise ValueError(f"manifest must not be the same file as an input: {item.input_file}")
    existing = [item.output_file for item in items if item.output_file.exists()]
    if not args.no_manifest and manifest_path.exists():
        existing.append(manifest_path)
    if existing and not args.force:
        raise FileExistsError(
            "output already exists; use --force to overwrite: " + str(existing[0])
        )

    args.output.mkdir(parents=True, exist_ok=True)
    if not args.no_manifest:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
    old_outputs = (prior_manifest_outputs(manifest_path, args.output)
                   if args.force and not args.no_manifest and manifest_path.exists() else [])

    with tempfile.TemporaryDirectory(prefix='.interleave-teacher-', dir=args.output) as temporary:
        staging = Path(temporary)
        staged_outputs = staging / 'outputs'
        staged_outputs.mkdir()
        staged_manifest = staging / 'manifest' / manifest_path.name
        if not args.no_manifest:
            staged_manifest.parent.mkdir()
        manifest_context = nullcontext(None) if args.no_manifest else atomic_text_output(staged_manifest)
        with manifest_context as manifest:
            if manifest is not None:
                write_manifest_header(manifest)
            total_bytes = 0
            sizes = []
            for item in items:
                staged_item = OutputItem(item.index, item.source_index, item.input_file, staged_outputs / item.output_file.name)
                copy_item(staged_item, args.method)
                size = staged_item.output_file.stat().st_size
                sizes.append(size)
                total_bytes += size
                if manifest is not None:
                    write_manifest_row(manifest, item)
        for item, size in zip(items, sizes):
            (staged_outputs / item.output_file.name).replace(item.output_file)
            print(f"{item.output_file} <- {item.input_file} ({size} bytes)")
        for old_output in obsolete_manifest_outputs(old_outputs, items):
            old_output.unlink(missing_ok=True)
        # Keep the old manifest until cleanup succeeds, so a failed cleanup can
        # be retried and its remaining obsolete files are still discoverable.
        if not args.no_manifest:
            staged_manifest.replace(manifest_path)

    print("sources", len(sources))
    print("output_files", len(items))
    print("bytes", total_bytes)


if __name__ == "__main__":
    main()
