"""Input file discovery shared by teacher-data utilities."""

import os
from pathlib import Path
import stat


def discover_files(source_dir: Path, pattern: str, recursive: bool):
    """Find inputs, reporting scan failures for filename-only patterns."""
    separators = tuple(sep for sep in (os.sep, os.altsep) if sep)
    if not (len(Path(pattern).parts) == 1 and pattern not in ('.', '..', '**')
            and not pattern.endswith(separators)):
        yield from (source_dir.rglob(pattern) if recursive else source_dir.glob(pattern))
        return

    def onerror(error):
        raise error

    for directory, dirs, names in os.walk(source_dir, onerror=onerror):
        for name in names:
            path = Path(directory) / name
            if path.match(pattern):
                try:
                    if stat.S_ISREG(path.stat().st_mode):
                        yield path
                except FileNotFoundError:
                    if not path.is_symlink():
                        raise
        if not recursive:
            dirs.clear()
