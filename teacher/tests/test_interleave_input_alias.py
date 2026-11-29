import os
import ntpath
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'interleave_teacher_files.py'
sys.path.insert(0, str(SCRIPT.parent))
import interleave_teacher_files as interleave


class InterleaveInputAliasTests(unittest.TestCase):
    def test_hardlink_from_relative_symlink_points_to_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            target = source / 'teacher.dat'
            target.write_bytes(b'teacher data')
            try:
                (source / 'linked.hcpe3').symlink_to(target.name)
            except OSError as exc:
                self.skipTest(f'symlinks unavailable: {exc}')
            result = subprocess.run([sys.executable, str(SCRIPT), '-s', str(source),
                                     '-o', str(output), '--method', 'hardlink'],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            produced = output / '0001-linked.hcpe3'
            self.assertFalse(produced.is_symlink())
            self.assertTrue(os.path.samefile(produced, target))
            self.assertEqual(produced.read_bytes(), b'teacher data')

    def test_output_directory_collision_preserves_existing_first_output(self):
        for collision in ('second', 'manifest'):
            with self.subTest(collision=collision), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output = root / 'source', root / 'output'
                source.mkdir()
                output.mkdir()
                (source / 'a.hcpe3').write_bytes(b'a')
                (source / 'b.hcpe3').write_bytes(b'b')
                first = output / '0001-a.hcpe3'
                first.write_bytes(b'old')
                target = output / ('0002-b.hcpe3' if collision == 'second' else 'interleaved-manifest.tsv')
                target.mkdir()
                result = subprocess.run([sys.executable, str(SCRIPT), '-s', str(source),
                                         '-o', str(output), '--force'], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('output path is a directory', result.stderr)
                self.assertEqual(first.read_bytes(), b'old')
                self.assertTrue(target.is_dir())

    def test_scan_failure_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'a.hcpe3').write_bytes(b'new')
            existing = output / '0001-a.hcpe3'
            existing.write_bytes(b'previous')
            def failed_walk(path, onerror):
                yield str(source), ['unreadable'], ['a.hcpe3']
                onerror(PermissionError('unreadable directory'))
            argv = [str(SCRIPT), '-s', str(source), '-o', str(output), '--recursive', '--force']
            with patch.object(sys, 'argv', argv), patch.object(os, 'walk', failed_walk):
                with self.assertRaises(PermissionError):
                    interleave.main()
            self.assertEqual(existing.read_bytes(), b'previous')

    def test_failed_cleanup_keeps_manifest_for_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            (source / 'a.hcpe3').write_bytes(b'A')
            (source / 'b.hcpe3').write_bytes(b'B')
            command = [sys.executable, str(SCRIPT), '-s', str(source), '-o', str(output)]
            first = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(first.returncode, 0, first.stderr)
            stale = output / '0002-b.hcpe3'
            manifest = output / 'interleaved-manifest.tsv'
            old_manifest = manifest.read_bytes()
            (source / 'b.hcpe3').unlink()
            original_unlink = Path.unlink
            def blocked(path, *args, **kwargs):
                if path == stale:
                    raise PermissionError('file is in use')
                return original_unlink(path, *args, **kwargs)
            with patch.object(sys, 'argv', [str(SCRIPT), '-s', str(source), '-o', str(output), '--force']), \
                 patch.object(Path, 'unlink', blocked):
                with self.assertRaisesRegex(PermissionError, 'file is in use'):
                    interleave.main()
            self.assertTrue(stale.exists())
            self.assertEqual(manifest.read_bytes(), old_manifest)
            retry = subprocess.run(command + ['--force'], capture_output=True, text=True)
            self.assertEqual(retry.returncode, 0, retry.stderr)
            self.assertFalse(stale.exists())
            self.assertEqual((output / '0001-a.hcpe3').read_bytes(), b'A')

    @unittest.skipUnless(os.name == 'nt', 'requires a Windows case-insensitive filesystem')
    def test_force_keeps_output_when_source_name_changes_case(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            original = source / 'a.hcpe3'
            original.write_bytes(b'input')
            command = [sys.executable, str(SCRIPT), '-s', str(source), '-o', str(output)]
            first = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(first.returncode, 0, first.stderr)
            temporary = source / 'renaming.hcpe3'
            original.rename(temporary)
            temporary.rename(source / 'A.hcpe3')
            second = subprocess.run(command + ['--force'], capture_output=True, text=True)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual((output / '0001-A.hcpe3').read_bytes(), b'input')

    def test_cleanup_uses_windows_case_insensitive_names(self):
        old = Path('out/0001-a.hcpe3')
        new = interleave.OutputItem(1, 1, Path('src/A.hcpe3'), Path('out/0001-A.hcpe3'))
        obsolete = Path('out/0002-old.hcpe3')
        with patch.object(interleave.os.path, 'normcase', side_effect=ntpath.normcase):
            self.assertEqual(interleave.obsolete_manifest_outputs([old, obsolete], [new]), [obsolete])

    def test_missing_manifest_subdirectory_is_created(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            (source / 'x.hcpe3').write_bytes(b'input')
            command = [sys.executable, str(SCRIPT), '-s', str(source), '-o', str(output),
                       '--manifest', 'meta/list.tsv']
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((output / '0001-x.hcpe3').read_bytes(), b'input')
            self.assertTrue((output / 'meta' / 'list.tsv').is_file())

    def test_manifest_directory_cannot_be_an_output_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'x.hcpe3').write_bytes(b'input')
            previous = output / '0001-x.hcpe3'
            previous.write_bytes(b'previous')
            command = [sys.executable, str(SCRIPT), '-s', str(source), '-o', str(output),
                       '--manifest', '0001-x.hcpe3/list.tsv', '--force']
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('manifest directory must not be inside an output file', result.stderr)
            self.assertEqual(previous.read_bytes(), b'previous')

    def test_manifest_in_subdirectory_may_share_output_basename(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            (output / 'meta').mkdir(parents=True)
            (source / 'x.hcpe3').write_bytes(b'input')
            command = [sys.executable, str(SCRIPT), '-s', str(source), '-o', str(output),
                       '--manifest', 'meta/0001-x.hcpe3']
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((output / '0001-x.hcpe3').read_bytes(), b'input')
            self.assertIn('source_index', (output / 'meta' / '0001-x.hcpe3').read_text())

    @unittest.skipIf(os.name == 'nt', 'Windows filenames cannot contain these characters')
    def test_manifest_round_trip_with_tabs_newlines_and_quotes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            unusual = source / 'a\t"line\nbreak.hcpe3'
            unusual.write_bytes(b'A')
            (source / 'z.hcpe3').write_bytes(b'Z')
            command = [sys.executable, str(SCRIPT), '-s', str(source), '-o', str(output)]
            first = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(first.returncode, 0, first.stderr)
            old_output = output / ('0001-' + unusual.name)
            self.assertEqual(old_output.read_bytes(), b'A')
            unusual.unlink()
            second = subprocess.run(command + ['--force'], capture_output=True, text=True)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertFalse(old_output.exists())
            self.assertEqual((output / '0001-z.hcpe3').read_bytes(), b'Z')
            self.assertFalse((output / '0002-z.hcpe3').exists())

    def test_force_removes_only_obsolete_outputs_listed_in_manifest(self):
        for method in ('copy', 'hardlink'):
            with self.subTest(method=method), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output = root / 'source', root / 'output'
                source.mkdir()
                (source / 'a.hcpe3').write_bytes(b'A')
                (source / 'b.hcpe3').write_bytes(b'B')
                command = [sys.executable, str(SCRIPT), '-s', str(source), '-o', str(output), '--method', method]
                first = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(first.returncode, 0, first.stderr)
                unrelated = output / '0003-unrelated.hcpe3'
                unrelated.write_bytes(b'keep')
                (source / 'b.hcpe3').unlink()
                second = subprocess.run(command + ['--force'], capture_output=True, text=True)
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertEqual((output / '0001-a.hcpe3').read_bytes(), b'A')
                self.assertFalse((output / '0002-b.hcpe3').exists())
                self.assertEqual(unrelated.read_bytes(), b'keep')

    def test_later_copy_failure_preserves_previous_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            (source / 'a.hcpe3').write_bytes(b'A')
            (source / 'b.hcpe3').write_bytes(b'B')
            command = [sys.executable, str(SCRIPT), '-s', str(source), '-o', str(output)]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            old = {path.name: path.read_bytes() for path in output.iterdir()}
            real_copy = interleave.shutil.copy2
            calls = 0
            def fail_second(src, dst):
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError('disk full')
                return real_copy(src, dst)
            with patch.object(sys, 'argv', [str(SCRIPT), '-s', str(source), '-o', str(output), '--force']), \
                 patch.object(interleave.shutil, 'copy2', side_effect=fail_second):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    interleave.main()
            self.assertEqual({path.name: path.read_bytes() for path in output.iterdir()}, old)

    def test_output_can_be_parent_of_source(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            source = output / 'source'
            source.mkdir()
            original = source / 'a.hcpe3'
            original.write_bytes(b'input')
            result = subprocess.run([sys.executable, str(SCRIPT), '-s', str(source), '-o', str(output)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((output / '0001-a.hcpe3').read_bytes(), b'input')
            self.assertEqual(original.read_bytes(), b'input')

    def test_nested_output_is_excluded_from_recursive_input(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            output = source / 'output'
            output.mkdir()
            original = source / 'input.hcpe3'
            original.write_bytes(b'input')
            (output / 'old.hcpe3').write_bytes(b'old')
            self.assertEqual(interleave.collect_files(source, output, ['*.hcpe3'], True), [original])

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
            self.assertEqual(interleave.collect_files(source, output, ['*.hcpe3'], True), [])

    def test_copy_failure_preserves_output_and_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_dir, output_dir = root / 'source', root / 'output'
            source_dir.mkdir()
            output_dir.mkdir()
            (source_dir / 'input.hcpe3').write_bytes(b'input')
            output = output_dir / '0001-input.hcpe3'
            manifest = output_dir / 'interleaved-manifest.tsv'
            output.write_bytes(b'old output')
            old_manifest = b'index\toutput\tsource_index\tinput\tbytes\n'
            manifest.write_bytes(old_manifest)

            def fail_copy(src, dst):
                dst.write_bytes(b'partial')
                raise OSError('disk full')

            with patch.object(sys, 'argv', [str(SCRIPT), '-s', str(source_dir),
                                           '-o', str(output_dir), '--force']), \
                 patch.object(interleave.shutil, 'copy2', side_effect=fail_copy):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    interleave.main()
            self.assertEqual(output.read_bytes(), b'old output')
            self.assertEqual(manifest.read_bytes(), old_manifest)
            self.assertEqual({p.name for p in output_dir.iterdir()}, {output.name, manifest.name})

    def test_hardlink_success_replaces_previous_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source.hcpe3'
            output = root / 'output.hcpe3'
            source.write_bytes(b'input')
            output.write_bytes(b'old output')
            item = interleave.OutputItem(1, 1, source, output)
            interleave.copy_item(item, 'hardlink')
            self.assertTrue(os.path.samefile(source, output))
            self.assertEqual(output.read_bytes(), b'input')

    def test_manifest_must_not_collide_with_output(self):
        for hardlink in (False, True):
            with self.subTest(hardlink=hardlink), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source_dir, output_dir = root / 'source', root / 'output'
                source_dir.mkdir()
                output_dir.mkdir()
                source = source_dir / 'input.hcpe3'
                source.write_bytes(b'original')
                output = output_dir / '0001-input.hcpe3'
                manifest = output if not hardlink else output_dir / 'manifest.tsv'
                if hardlink:
                    output.write_bytes(b'old output')
                    os.link(output, manifest)
                result = subprocess.run([sys.executable, str(SCRIPT), '-s', str(source_dir), '-o', str(output_dir),
                                         '--manifest', manifest.name, '--force'], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('manifest must not be the same file as an output', result.stderr)
                self.assertEqual(source.read_bytes(), b'original')
                if hardlink:
                    self.assertEqual(output.read_bytes(), b'old output')
                    self.assertEqual(manifest.read_bytes(), b'old output')
                else:
                    self.assertFalse(output.exists())

    def test_manifest_hardlink_to_input_is_not_truncated(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_dir, output_dir = root / 'source', root / 'output'
            source_dir.mkdir()
            output_dir.mkdir()
            source = source_dir / 'input.hcpe3'
            source.write_bytes(b'original')
            os.link(source, output_dir / 'interleaved-manifest.tsv')
            result = subprocess.run([sys.executable, str(SCRIPT), '-s', str(source_dir), '-o', str(output_dir),
                                     '--force'], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('manifest must not be the same file as an input', result.stderr)
            self.assertEqual(source.read_bytes(), b'original')
