"""Path validation shared by the standalone and GUI book converters."""

import os
from pathlib import Path


def require_distinct_files(source: Path, destination: Path) -> None:
    if source.resolve() == destination.resolve() or (
        source.exists() and destination.exists() and os.path.samefile(source, destination)
    ):
        raise ValueError("source and destination must be different files")


def source_signature(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def require_unchanged_source(source: Path, expected: tuple[int, int, int, int], *streams) -> None:
    if (source_signature(source.stat()) != expected
            or any(source_signature(os.fstat(stream.fileno())) != expected for stream in streams)):
        raise ValueError(f"input file changed during conversion: {source}")
