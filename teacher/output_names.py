"""Validation for generated teacher-data filenames."""

import os


def validate_output_prefix(prefix: str) -> None:
    separators = tuple(sep for sep in (os.sep, os.altsep) if sep)
    if (not prefix or prefix in ('.', '..') or '\0' in prefix
            or any(sep in prefix for sep in separators)
            or os.path.splitdrive(prefix)[0]):
        raise ValueError('--prefix must be a filename prefix, not a path')


def reject_directory_targets(paths) -> None:
    """Check every destination before publishing any file."""
    for path in paths:
        if path.is_dir():
            raise IsADirectoryError(f'output path is a directory: {path}')
