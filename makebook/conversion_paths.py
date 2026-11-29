"""Path validation shared by the standalone and GUI book converters."""

import os
from pathlib import Path


def require_distinct_files(source: Path, destination: Path) -> None:
    if source.resolve() == destination.resolve() or (
        source.exists() and destination.exists() and os.path.samefile(source, destination)
    ):
        raise ValueError("source and destination must be different files")
