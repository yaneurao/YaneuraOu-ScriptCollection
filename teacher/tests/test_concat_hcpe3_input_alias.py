import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'concat_hcpe3.py'
sys.path.insert(0, str(SCRIPT.parent))
import concat_hcpe3 as concat


class ConcatInputAliasTests(unittest.TestCase):
    def test_later_output_directory_preserves_existing_first_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'a.hcpe3').write_bytes(b'a')
            (source / 'b.hcpe3').write_bytes(b'b')
            first = output / 'merged-00001.hcpe3'
            first.write_bytes(b'old')
            (output / 'merged-00002.hcpe3').mkdir()
            result = subprocess.run([sys.executable, str(SCRIPT), '-s', str(source), '1',
                                     '-o', str(output), '--force'], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('output path is a directory', result.stderr)
            self.assertEqual(first.read_bytes(), b'old')

    def test_recursive_scan_error_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'a.hcpe3').write_bytes(b'new')
            existing = output / 'merged-00001.hcpe3'
            existing.write_bytes(b'old')

            def failed_walk(path, onerror):
                yield str(source), ['unreadable'], ['a.hcpe3']
                onerror(PermissionError('unreadable directory'))

            argv = [str(SCRIPT), '-s', str(source), '1', '-o', str(output), '--recursive', '--force']
            with patch.object(sys, 'argv', argv), patch.object(concat.os, 'walk', failed_walk):
                with self.assertRaises(PermissionError):
                    concat.main()
            self.assertEqual(existing.read_bytes(), b'old')

    def test_force_removes_obsolete_numbered_outputs_after_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            (source / 'a.hcpe3').write_bytes(b'A')
            (source / 'b.hcpe3').write_bytes(b'B')
            def run(group_size, force=False):
                command = [sys.executable, str(SCRIPT), '-s', str(source), str(group_size), '-o', str(output)]
                return subprocess.run(command + (['--force'] if force else []), capture_output=True, text=True)
            first = run(1)
            self.assertEqual(first.returncode, 0, first.stderr)
            backup = output / 'merged-backup.hcpe3'
            backup.write_bytes(b'keep')
            second = run(2, force=True)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual((output / 'merged-00001.hcpe3').read_bytes(), b'AB')
            self.assertFalse((output / 'merged-00002.hcpe3').exists())
            self.assertEqual(backup.read_bytes(), b'keep')

    def test_output_can_be_parent_of_source(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            source = output / 'source'
            source.mkdir()
            original = source / 'a.hcpe3'
            original.write_bytes(b'input')
            result = subprocess.run([sys.executable, str(SCRIPT), '-s', str(source), '1', '-o', str(output)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((output / 'merged-00001.hcpe3').read_bytes(), b'input')
            self.assertEqual(original.read_bytes(), b'input')

    def test_nested_output_is_excluded_from_recursive_input(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            output = source / 'output'
            output.mkdir()
            original = source / 'input.hcpe3'
            original.write_bytes(b'input')
            (output / 'old.hcpe3').write_bytes(b'old')
            self.assertEqual(concat.collect_files(source, output, '*.hcpe3', True), [original])

    def test_source_link_to_output_file_is_excluded(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            source = output / 'source'
            source.mkdir()
            old = output / 'old.hcpe3'
            old.write_bytes(b'old')
            try:
                (source / 'link.hcpe3').symlink_to(old)
            except OSError as exc:
                self.skipTest(f'symlinks unavailable: {exc}')
            self.assertEqual(concat.collect_files(source, output, '*.hcpe3', True), [])

    def test_successful_multiple_groups_and_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            (source / 'a.hcpe3').write_bytes(b'first')
            (source / 'b.hcpe3').write_bytes(b'second')
            result = subprocess.run([sys.executable, str(SCRIPT), '-s', str(source), '1', '-o', str(output)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            first, second = output / 'merged-00001.hcpe3', output / 'merged-00002.hcpe3'
            self.assertEqual(first.read_bytes(), b'first')
            self.assertEqual(second.read_bytes(), b'second')
            manifest = (output / 'merged-manifest.tsv').read_text()
            self.assertIn(str(first), manifest)
            self.assertIn(str(second), manifest)
            self.assertNotIn('.concat-hcpe3-', manifest)

    def test_later_group_failure_preserves_all_existing_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'a.hcpe3').write_bytes(b'new first')
            (source / 'b.hcpe3').write_bytes(b'new second')
            first = output / 'merged-00001.hcpe3'
            second = output / 'merged-00002.hcpe3'
            manifest = output / 'merged-manifest.tsv'
            obsolete = output / 'merged-00003.hcpe3'
            first.write_bytes(b'old first')
            second.write_bytes(b'old second')
            manifest.write_bytes(b'old manifest')
            obsolete.write_bytes(b'old extra')
            real_copy = concat.shutil.copyfileobj
            calls = 0
            def fail_second(src, dst, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError('disk full')
                return real_copy(src, dst, **kwargs)
            with patch.object(sys, 'argv', [str(SCRIPT), '-s', str(source), '1', '-o', str(output), '--force']), \
                 patch.object(concat.shutil, 'copyfileobj', side_effect=fail_second):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    concat.main()
            self.assertEqual(first.read_bytes(), b'old first')
            self.assertEqual(second.read_bytes(), b'old second')
            self.assertEqual(manifest.read_bytes(), b'old manifest')
            self.assertEqual(obsolete.read_bytes(), b'old extra')
            self.assertEqual(set(output.iterdir()), {first, second, manifest, obsolete})

    def test_copy_failure_preserves_output_and_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_dir, output_dir = root / 'source', root / 'output'
            source_dir.mkdir()
            output_dir.mkdir()
            (source_dir / 'input.hcpe3').write_bytes(b'input')
            output = output_dir / 'merged-00001.hcpe3'
            manifest = output_dir / 'merged-manifest.tsv'
            output.write_bytes(b'old output')
            manifest.write_bytes(b'old manifest')

            def fail_copy(src, dst, **kwargs):
                dst.write(b'partial')
                raise OSError('disk full')

            with patch.object(sys, 'argv', [str(SCRIPT), '-s', str(source_dir), '1',
                                           '-o', str(output_dir), '--force']), \
                 patch.object(concat.shutil, 'copyfileobj', side_effect=fail_copy):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    concat.main()
            self.assertEqual(output.read_bytes(), b'old output')
            self.assertEqual(manifest.read_bytes(), b'old manifest')
            self.assertEqual({p.name for p in output_dir.iterdir()}, {output.name, manifest.name})

    def test_manifest_hardlinked_to_output_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_dir, output_dir = root / 'source', root / 'output'
            source_dir.mkdir()
            output_dir.mkdir()
            (source_dir / 'input.hcpe3').write_bytes(b'input')
            output = output_dir / 'merged-00001.hcpe3'
            output.write_bytes(b'old output')
            os.link(output, output_dir / 'merged-manifest.tsv')
            result = subprocess.run([sys.executable, str(SCRIPT), '-s', str(source_dir), '1',
                                     '-o', str(output_dir), '--force'], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('manifest must not be the same file as an output', result.stderr)
            self.assertEqual(output.read_bytes(), b'old output')

    def test_force_rejects_output_or_manifest_linked_to_input(self):
        for name in ('merged-00001.hcpe3', 'merged-manifest.tsv'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source_dir, output_dir = root / 'source', root / 'output'
                source_dir.mkdir()
                output_dir.mkdir()
                source = source_dir / 'input.hcpe3'
                source.write_bytes(b'original')
                os.link(source, output_dir / name)
                result = subprocess.run([sys.executable, str(SCRIPT), '-s', str(source_dir), '1',
                                         '-o', str(output_dir), '--force'], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('output must not be the same file as an input', result.stderr)
                self.assertEqual(source.read_bytes(), b'original')
