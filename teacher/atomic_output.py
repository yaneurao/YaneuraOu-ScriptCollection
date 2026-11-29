"""Write a result alongside its destination and publish it only on success."""

from contextlib import contextmanager
import os
from pathlib import Path
import tempfile


def validate_directory_outputs(source_files, source_dir: Path, dest_dir: Path):
    """Reject any output that aliases an input, before writing any file."""
    source_paths = {os.path.normcase(str(path.resolve())): path for path in source_files}
    source_inodes = {}
    for path in source_files:
        stat = path.stat()
        if stat.st_ino:
            source_inodes[(stat.st_dev, stat.st_ino)] = path
    for path in source_files:
        output = dest_dir / path.relative_to(source_dir)
        alias = source_paths.get(os.path.normcase(str(output.resolve())))
        if alias is None and output.exists():
            stat = output.stat()
            if stat.st_ino:
                alias = source_inodes.get((stat.st_dev, stat.st_ino))
        if alias is not None:
            raise ValueError(f"output {output} aliases input {alias}")


@contextmanager
def atomic_binary_output(destination: Path):
    fd, name = tempfile.mkstemp(prefix=f'.{destination.name}.', suffix='.tmp', dir=destination.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'wb') as stream:
            yield stream
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def atomic_text_output(destination: Path):
    fd, name = tempfile.mkstemp(prefix=f'.{destination.name}.', suffix='.tmp', dir=destination.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as stream:
            yield stream
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
