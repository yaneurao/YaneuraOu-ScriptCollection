import subprocess
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "shuffle_split_teacher_external.py"
sys.path.insert(0, str(SCRIPT.parent))
import shuffle_split_teacher_external as shuffle


class ShuffleSplitSafetyTests(unittest.TestCase):
    def test_changed_input_record_count_preserves_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'source', Path(directory) / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'input.hcpe').write_bytes(bytes(range(38)))
            existing = output / 'shuffled-00001.hcpe'
            existing.write_bytes(b'previous')
            argv = [str(SCRIPT), str(source), str(output), '--force', '--bucket-count', '2']
            with patch.object(sys, 'argv', argv), \
                 patch.object(shuffle, 'validate_fixed_record_file', return_value=2):
                with self.assertRaisesRegex(ValueError, 'input record count changed'):
                    shuffle.main()
            self.assertEqual(existing.read_bytes(), b'previous')

    def test_missing_shuffled_records_preserve_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'source', Path(directory) / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'input.hcpe').write_bytes(bytes(range(38)))
            existing = output / 'shuffled-00001.hcpe'
            existing.write_bytes(b'previous')
            def incomplete(work_dir, staging, **kwargs):
                path = staging / 'shuffled-00001.hcpe'
                path.write_bytes(b'')
                return [path]
            argv = [str(SCRIPT), str(source), str(output), '--force', '--bucket-count', '2']
            with patch.object(sys, 'argv', argv), \
                 patch.object(shuffle, 'write_shuffled_outputs', side_effect=incomplete):
                with self.assertRaisesRegex(ValueError, 'shuffled output size mismatch'):
                    shuffle.main()
            self.assertEqual(existing.read_bytes(), b'previous')

    def test_later_output_directory_preserves_existing_first_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'input.hcpe').write_bytes(bytes(range(38)) * 2)
            first = output / 'shuffled-00001.hcpe'
            first.write_bytes(b'old')
            (output / 'shuffled-00002.hcpe').mkdir()
            result = subprocess.run([sys.executable, str(SCRIPT), str(source), str(output),
                                     '--positions', '1', '--bucket-count', '2', '--force'],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('output path is a directory', result.stderr)
            self.assertEqual(first.read_bytes(), b'old')

    def test_force_rejects_output_linked_to_input(self):
        for index in (1, 2):
            with self.subTest(output_index=index), tempfile.TemporaryDirectory() as directory:
                source, output = Path(directory) / 'source', Path(directory) / 'output'
                source.mkdir()
                output.mkdir()
                original = bytes(range(38))
                input_path = source / 'input.hcpe'
                input_path.write_bytes(original)
                alias = output / f'shuffled-{index:05}.hcpe'
                os.link(input_path, alias)
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), str(source), str(output), '--force', '--bucket-count', '2'],
                    capture_output=True, text=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('output aliases an input file', result.stderr)
                self.assertEqual(input_path.read_bytes(), original)
                self.assertEqual(alias.read_bytes(), original)
                self.assertEqual(set(output.iterdir()), {alias})

    def test_force_rejects_input_symlink_to_obsolete_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'source', Path(directory) / 'output'
            source.mkdir()
            output.mkdir()
            original = bytes(range(38))
            old_output = output / 'shuffled-00002.hcpe'
            old_output.write_bytes(original)
            input_path = source / 'input.hcpe'
            try:
                input_path.symlink_to(old_output)
            except OSError as exc:
                self.skipTest(f'symlinks unavailable: {exc}')
            result = subprocess.run(
                [sys.executable, str(SCRIPT), str(source), str(output), '--force', '--bucket-count', '2'],
                capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('output aliases an input file', result.stderr)
            self.assertEqual(input_path.read_bytes(), original)
            self.assertEqual(set(output.iterdir()), {old_output})

    def test_recursive_scan_error_preserves_previous_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'source', Path(directory) / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'input.hcpe').write_bytes(bytes(range(38)))
            blocked = source / 'blocked'
            blocked.mkdir()
            existing = output / 'shuffled-00001.hcpe'
            existing.write_bytes(b'previous')
            original_scandir = os.scandir
            def scandir(path):
                if Path(path) == blocked:
                    raise PermissionError('cannot scan blocked directory')
                return original_scandir(path)
            with patch.object(sys, 'argv', [str(SCRIPT), str(source), str(output),
                                           '--force', '--recursive', '--format', 'hcpe']), \
                 patch.object(shuffle.os, 'scandir', side_effect=scandir):
                with self.assertRaisesRegex(PermissionError, 'cannot scan'):
                    shuffle.main()
            self.assertEqual(existing.read_bytes(), b'previous')
            self.assertEqual(list(output.iterdir()), [existing])

    def test_output_write_failure_does_not_delete_previous_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'source', Path(directory) / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'input.hcpe').write_bytes(bytes(range(38)))
            existing = output / 'shuffled-00001.hcpe'
            existing.write_bytes(b'previous')

            def fail_after_partial_write(work_dir, staging, **kwargs):
                (staging / 'shuffled-00001.hcpe').write_bytes(b'partial')
                raise OSError('disk full')

            with patch.object(sys, 'argv', [str(SCRIPT), str(source), str(output),
                                           '--force', '--bucket-count', '2']), \
                 patch.object(shuffle, 'write_shuffled_outputs', side_effect=fail_after_partial_write):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    shuffle.main()
            self.assertEqual(existing.read_bytes(), b'previous')
            self.assertEqual(list(output.iterdir()), [existing])

    def test_invalid_input_does_not_delete_previous_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'source', Path(directory) / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'bad.hcpe').write_bytes(b'incomplete')
            existing = output / 'shuffled-00001.hcpe'
            existing.write_bytes(b'previous')
            result = subprocess.run([sys.executable, str(SCRIPT), str(source), str(output),
                                     '--force', '--bucket-count', '2'], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(existing.read_bytes(), b'previous')

    def test_successful_force_replaces_outputs_and_removes_stale_parts(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'source', Path(directory) / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'input.hcpe').write_bytes(bytes(range(38)))
            (output / 'shuffled-00001.hcpe').write_bytes(b'previous')
            (output / 'shuffled-00002.hcpe').write_bytes(b'stale')
            result = subprocess.run([sys.executable, str(SCRIPT), str(source), str(output),
                                     '--force', '--bucket-count', '2'], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((output / 'shuffled-00001.hcpe').read_bytes(), bytes(range(38)))
            self.assertFalse((output / 'shuffled-00002.hcpe').exists())

    def test_force_preserves_unrelated_prefix_matches(self):
        for prefix in ('shuffled', 'mix[1]'):
            with self.subTest(prefix=prefix), tempfile.TemporaryDirectory() as directory:
                source, output = Path(directory) / 'source', Path(directory) / 'output'
                source.mkdir()
                output.mkdir()
                (source / 'input.hcpe').write_bytes(bytes(range(38)))
                keep = [output / f'{prefix}-backup.hcpe', output / f'{prefix}-02.hcpe',
                        output / 'mix1-00002.hcpe']
                for path in keep:
                    path.write_bytes(b'keep')
                stale = output / f'{prefix}-00002.hcpe'
                stale.write_bytes(b'stale')
                result = subprocess.run([sys.executable, str(SCRIPT), str(source), str(output),
                                         '--force', '--prefix', prefix, '--bucket-count', '2'],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(stale.exists())
                for path in keep:
                    self.assertEqual(path.read_bytes(), b'keep')

    def test_separate_directories_preserve_all_records(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            output = Path(directory) / "output"
            source.mkdir()
            original = bytes(range(38)) + bytes(reversed(range(38)))
            (source / "input.hcpe").write_bytes(original)
            result = subprocess.run(
                [sys.executable, str(SCRIPT), str(source), str(output), "--bucket-count", "2"],
                capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            data = (output / "shuffled-00001.hcpe").read_bytes()
            self.assertCountEqual([data[i:i + 38] for i in range(0, len(data), 38)],
                                  [original[:38], original[38:]])

    def test_same_directory_with_force_preserves_input(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "shuffled-00001.hcpe"
            original = bytes(range(38))
            source.write_bytes(original)
            result = subprocess.run(
                [sys.executable, str(SCRIPT), directory, directory, "--force"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(source.read_bytes(), original)

    def test_recursive_output_inside_input_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            output = source / "output"
            output.mkdir()
            original = bytes(range(38))
            (output / "shuffled-00001.hcpe").write_bytes(original)
            result = subprocess.run(
                [sys.executable, str(SCRIPT), directory, str(output), "--recursive", "--force"],
                capture_output=True, text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((output / "shuffled-00001.hcpe").read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
