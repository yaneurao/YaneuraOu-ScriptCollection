import os
import io
import sys
import tempfile
import unittest
import subprocess
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from filter_drawn_games import filter_drawn_games
from filter_hcpe_by_eval import filter_hcpe_by_eval


class FilterInputAliasTests(unittest.TestCase):
    def test_input_record_count_change_preserves_existing_output(self):
        for filter_fn in (filter_drawn_games, filter_hcpe_by_eval):
            for read_count in (1, 3):
                with self.subTest(filter=filter_fn.__name__, read_count=read_count), \
                        tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    source, output = root / 'input.hcpe', root / 'output.hcpe'
                    source.write_bytes(bytes(38) * 2)
                    output.write_bytes(b'previous')
                    original_open = Path.open
                    def open_input(path, *args, **kwargs):
                        if path == source:
                            return io.BytesIO(bytes(38) * read_count)
                        return original_open(path, *args, **kwargs)
                    with patch.object(Path, 'open', open_input):
                        with self.assertRaisesRegex(ValueError, 'input record count changed'):
                            if filter_fn is filter_drawn_games:
                                filter_fn(source, output, 10)
                            else:
                                filter_fn(source, output, 25000, 10)
                    self.assertEqual(output.read_bytes(), b'previous')

    def test_recursive_scan_error_preserves_existing_output(self):
        from filter_drawn_games import filter_directory
        from filter_hcpe_by_eval import filter_hcpe_directory
        for filter_fn in (filter_directory, filter_hcpe_directory):
            with self.subTest(filter=filter_fn.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, dest = root / 'source', root / 'dest'
                source.mkdir()
                dest.mkdir()
                (source / 'x.hcpe').write_bytes(bytes(38))
                output = dest / 'x.hcpe'
                output.write_bytes(b'previous')
                def failed_walk(path, onerror):
                    yield str(source), ['unreadable'], ['x.hcpe']
                    onerror(PermissionError('unreadable directory'))
                with patch.object(os, 'walk', failed_walk):
                    with self.assertRaisesRegex(PermissionError, 'unreadable'):
                        if filter_fn is filter_directory:
                            filter_fn(source, dest, 10, True)
                        else:
                            filter_fn(source, dest, 25000, 10, True)
                self.assertEqual(output.read_bytes(), b'previous')

    def test_directory_filter_accepts_distinct_outputs(self):
        from filter_drawn_games import filter_directory
        from filter_hcpe_by_eval import filter_hcpe_directory
        for filter_fn in (filter_directory, filter_hcpe_directory):
            with self.subTest(filter=filter_fn.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, dest = root / 'source', root / 'dest'
                source.mkdir()
                record = bytearray(38)
                record[36] = 1
                (source / 'x.hcpe').write_bytes(record)
                if filter_fn is filter_directory:
                    counts = filter_fn(source, dest, 10, False)
                else:
                    counts = filter_fn(source, dest, 25000, 10, False)
                self.assertEqual(counts[:3], (1, 1, 0))
                self.assertEqual((dest / 'x.hcpe').read_bytes(), record)

    def test_recursive_output_cannot_overwrite_another_input(self):
        for script in ('filter_drawn_games.py', 'filter_hcpe_by_eval.py'):
            with self.subTest(script=script), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / 'src'
                (source / 'src').mkdir(parents=True)
                first, second = source / 'x.hcpe', source / 'src' / 'x.hcpe'
                first.write_bytes(b'A' * 38)
                second.write_bytes(b'B' * 38)
                result = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve().parents[1] / script),
                     '-source', str(source), '-dest', str(root), '--recursive'],
                    capture_output=True, text=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('aliases input', result.stderr)
                self.assertEqual(first.read_bytes(), b'A' * 38)
                self.assertEqual(second.read_bytes(), b'B' * 38)
                self.assertFalse((root / 'x.hcpe').exists())

    def test_directory_output_hardlink_to_another_input_is_rejected(self):
        from filter_drawn_games import filter_directory
        from filter_hcpe_by_eval import filter_hcpe_directory
        for filter_fn in (filter_directory, filter_hcpe_directory):
            with self.subTest(filter=filter_fn.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, dest = root / 'source', root / 'dest'
                source.mkdir()
                dest.mkdir()
                (source / 'a.hcpe').write_bytes(b'A' * 38)
                (source / 'b.hcpe').write_bytes(b'B' * 38)
                os.link(source / 'b.hcpe', dest / 'a.hcpe')
                with self.assertRaisesRegex(ValueError, 'aliases input'):
                    if filter_fn is filter_directory:
                        filter_fn(source, dest, 10, False)
                    else:
                        filter_fn(source, dest, 25000, 10, False)
                self.assertEqual((source / 'b.hcpe').read_bytes(), b'B' * 38)
                self.assertFalse((dest / 'b.hcpe').exists())

    def test_failed_publish_preserves_previous_output(self):
        for filter_fn in (filter_drawn_games, filter_hcpe_by_eval):
            with self.subTest(filter=filter_fn.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output = root / 'input.hcpe', root / 'output.hcpe'
                source.write_bytes(bytes(38))
                output.write_bytes(b'previous')
                with patch('os.replace', side_effect=OSError('disk full')):
                    with self.assertRaisesRegex(OSError, 'disk full'):
                        if filter_fn is filter_drawn_games:
                            filter_fn(source, output, 10)
                        else:
                            filter_fn(source, output, 25000, 10)
                self.assertEqual(output.read_bytes(), b'previous')
                self.assertFalse(list(root.glob('.output.hcpe.*.tmp')))

    def test_hardlink_and_symlink_preserve_input(self):
        for kind in ("hardlink", "symlink"):
            for filter_fn in (filter_drawn_games, filter_hcpe_by_eval):
                with self.subTest(kind=kind, filter=filter_fn.__name__), tempfile.TemporaryDirectory() as directory:
                    source = Path(directory) / "source.hcpe"
                    output = Path(directory) / "output.hcpe"
                    data = bytes(range(38))
                    source.write_bytes(data)
                    if kind == "hardlink":
                        os.link(source, output)
                    else:
                        try:
                            output.symlink_to(source)
                        except OSError:
                            continue  # Windows may not grant symlink creation privileges.
                    with self.assertRaises(ValueError):
                        if filter_fn is filter_drawn_games:
                            filter_fn(source, output, 10)
                        else:
                            filter_fn(source, output, 25000, 10)
                    self.assertEqual(source.read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
