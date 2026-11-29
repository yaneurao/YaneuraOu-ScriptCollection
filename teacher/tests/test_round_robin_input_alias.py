import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import cshogi
import numpy as np

SCRIPT = Path(__file__).resolve().parents[1] / 'concat_hcpe3_round_robin.py'
sys.path.insert(0, str(SCRIPT.parents[1] / 'CommonLib'))
from TeacherFormatLib import HCPE3_HEADER, MOVE_INFO
sys.path.insert(0, str(SCRIPT.parent))
import concat_hcpe3_round_robin as merger


def game_bytes():
    header = np.zeros(1, dtype=HCPE3_HEADER)
    board = cshogi.Board()
    board.to_hcp(header['hcp'])
    header['moveNum'] = 1
    move = np.zeros(1, dtype=MOVE_INFO)
    move['selectedMove16'] = cshogi.move16(board.move_from_usi('7g7f'))
    return header.tobytes() + move.tobytes()


class RoundRobinInputAliasTests(unittest.TestCase):
    def test_later_output_directory_preserves_existing_first_output(self):
        for shuffled in (False, True):
            with self.subTest(shuffled=shuffled), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output = root / 'source', root / 'output'
                source.mkdir()
                output.mkdir()
                (source / 'input.hcpe3').write_bytes(game_bytes() * 2)
                first = output / 'mixed-00001.hcpe3'
                first.write_bytes(b'old')
                (output / 'mixed-00002.hcpe3').mkdir()
                args = [sys.executable, str(SCRIPT), '--source', str(source), '--output', str(output),
                        '--force', '--no-progress']
                args += ['--shuffle-positions', '--positions', '1', '--bucket-count', '2'] if shuffled else ['--split', '2']
                result = subprocess.run(args, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('output path is a directory', result.stderr)
                self.assertEqual(first.read_bytes(), b'old')

    def test_scan_failure_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'input.hcpe3').write_bytes(game_bytes())
            existing = output / 'mixed-00001.hcpe3'
            existing.write_bytes(b'previous')
            def failed_walk(path, onerror):
                yield str(source), ['unreadable'], ['input.hcpe3']
                onerror(PermissionError('unreadable directory'))
            argv = [str(SCRIPT), '--source', str(source), '--output', str(output),
                    '--recursive', '--force', '--no-progress']
            with patch.object(sys, 'argv', argv), patch.object(os, 'walk', failed_walk):
                with self.assertRaises(PermissionError):
                    merger.main()
            self.assertEqual(existing.read_bytes(), b'previous')

    def test_prefix_with_glob_metacharacters_is_literal(self):
        for shuffle in (False, True):
            with self.subTest(shuffle=shuffle), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output = root / 'source', root / 'output'
                source.mkdir()
                output.mkdir()
                original = game_bytes()
                (source / 'input.hcpe3').write_bytes(original)
                command = [sys.executable, str(SCRIPT), '--source', str(source), '--output', str(output),
                           '--prefix', 'mix[1]', '--no-progress']
                if shuffle:
                    command += ['--shuffle-positions', '--bucket-count', '2']
                result = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((output / 'mix[1]-00001.hcpe3').read_bytes(), original)

    def test_force_keeps_other_files_with_same_prefix(self):
        for shuffle in (False, True):
            with self.subTest(shuffle=shuffle), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output = root / 'source', root / 'output'
                source.mkdir()
                output.mkdir()
                (source / 'input.hcpe3').write_bytes(game_bytes())
                for name in ('mixed-backup.hcpe3', 'mixed-02.hcpe3'):
                    (output / name).write_bytes(b'keep')
                command = [sys.executable, str(SCRIPT), '--source', str(source),
                           '--output', str(output), '--force', '--no-progress']
                if shuffle:
                    command += ['--shuffle-positions', '--bucket-count', '2']
                result = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                for name in ('mixed-backup.hcpe3', 'mixed-02.hcpe3'):
                    self.assertEqual((output / name).read_bytes(), b'keep')

    def test_merge_read_failure_preserves_existing_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'input.hcpe3').write_bytes(game_bytes() * 2)
            first = output / 'mixed-00001.hcpe3'
            second = output / 'mixed-00002.hcpe3'
            manifest = output / 'mixed-manifest.tsv'
            first.write_bytes(b'previous first')
            second.write_bytes(b'previous second')
            manifest.write_text('previous manifest', encoding='utf-8')
            argv = [str(SCRIPT), '--source', str(source), '--output', str(output),
                    '--split', '2', '--force', '--no-progress']
            read_next = merger.InputFileReader.next_game
            def fail_second(reader, game_index, cache):
                if game_index == 2:
                    raise OSError('read failure')
                return read_next(reader, game_index, cache)
            with patch.object(sys, 'argv', argv), \
                 patch.object(merger.InputFileReader, 'next_game', fail_second):
                with self.assertRaisesRegex(OSError, 'read failure'):
                    merger.main()
            self.assertEqual(first.read_bytes(), b'previous first')
            self.assertEqual(second.read_bytes(), b'previous second')
            self.assertEqual(manifest.read_text(encoding='utf-8'), 'previous manifest')
            self.assertEqual(set(output.iterdir()), {first, second, manifest})

    def test_merge_force_removes_obsolete_parts_after_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            output.mkdir()
            original = game_bytes()
            (source / 'input.hcpe3').write_bytes(original)
            old = output / 'mixed-00001.hcpe3'
            old.write_bytes(b'old')
            obsolete = output / 'mixed-00002.hcpe3'
            obsolete.write_bytes(b'obsolete')
            result = subprocess.run(
                [sys.executable, str(SCRIPT), '--source', str(source), '--output', str(output),
                 '--force', '--no-progress'], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(old.read_bytes(), original)
            self.assertFalse(obsolete.exists())
            manifest = (output / 'mixed-manifest.tsv').read_text(encoding='utf-8')
            self.assertIn(str(old), manifest)
            self.assertNotIn('.concat_hcpe3_output-', manifest)

    def test_shuffle_write_failure_preserves_previous_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'input.hcpe3').write_bytes(game_bytes())
            old = output / 'mixed-00001.hcpe3'
            old.write_bytes(b'previous output')
            manifest = output / 'mixed-manifest.tsv'
            manifest.write_text('previous manifest', encoding='utf-8')
            argv = [str(SCRIPT), '--source', str(source), '--output', str(output),
                    '--shuffle-positions', '--bucket-count', '2', '--force', '--no-progress']
            with patch.object(sys, 'argv', argv), \
                 patch.object(merger.PositionSplitWriter, 'write', side_effect=OSError('disk full')):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    merger.main()
            self.assertEqual(old.read_bytes(), b'previous output')
            self.assertEqual(manifest.read_text(encoding='utf-8'), 'previous manifest')
            self.assertEqual(set(output.iterdir()), {old, manifest})

    def test_shuffle_invalid_split_preserves_outputs_and_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'input.hcpe3').write_bytes(game_bytes())
            old = output / 'mixed-00001.hcpe3'
            old.write_bytes(b'previous output')
            manifest = output / 'mixed-manifest.tsv'
            manifest.write_text('previous manifest', encoding='utf-8')
            result = subprocess.run(
                [sys.executable, str(SCRIPT), '--source', str(source), '--output', str(output),
                 '--shuffle-positions', '--bucket-count', '2', '--split', '2', '--force',
                 '--no-progress'], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('--split cannot be greater', result.stderr)
            self.assertEqual(old.read_bytes(), b'previous output')
            self.assertEqual(manifest.read_text(encoding='utf-8'), 'previous manifest')
            self.assertEqual(set(output.iterdir()), {old, manifest})

    def test_shuffle_success_replaces_old_outputs_and_records_final_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            output.mkdir()
            original = game_bytes()
            (source / 'input.hcpe3').write_bytes(original)
            (output / 'mixed-00001.hcpe3').write_bytes(b'previous output')
            obsolete = output / 'mixed-00002.hcpe3'
            obsolete.write_bytes(b'obsolete')
            result = subprocess.run(
                [sys.executable, str(SCRIPT), '--source', str(source), '--output', str(output),
                 '--shuffle-positions', '--bucket-count', '2', '--force', '--no-progress'],
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            final = output / 'mixed-00001.hcpe3'
            self.assertEqual(final.read_bytes(), original)
            self.assertFalse(obsolete.exists())
            manifest = (output / 'mixed-manifest.tsv').read_text(encoding='utf-8')
            self.assertIn(str(final), manifest)
            self.assertNotIn('.concat_hcpe3_output-', manifest)

    def test_invalid_split_does_not_truncate_existing_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'input.hcpe3').write_bytes(game_bytes())
            manifest = output / 'mixed-manifest.tsv'
            manifest.write_text('previous manifest', encoding='utf-8')
            result = subprocess.run(
                [sys.executable, str(SCRIPT), '--source', str(source), '--output', str(output),
                 '--split', '2', '--force', '--no-progress'], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('--split cannot be greater', result.stderr)
            self.assertEqual(manifest.read_text(encoding='utf-8'), 'previous manifest')

    def test_existing_later_split_is_rejected_before_any_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'input.hcpe3').write_bytes(game_bytes() * 2)
            existing = output / 'mixed-00002.hcpe3'
            existing.write_bytes(b'previous')
            result = subprocess.run(
                [sys.executable, str(SCRIPT), '--source', str(source), '--output', str(output),
                 '--split', '2', '--no-progress'], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('output already exists', result.stderr)
            self.assertEqual(existing.read_bytes(), b'previous')
            self.assertEqual(list(output.iterdir()), [existing])

    def test_manifest_hardlinked_to_output_is_rejected(self):
        for shuffle in (False, True):
            with self.subTest(shuffle=shuffle), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source_dir, output_dir = root / 'source', root / 'output'
                source_dir.mkdir()
                output_dir.mkdir()
                (source_dir / 'input.hcpe3').write_bytes(b'input')
                output = output_dir / 'mixed-00001.hcpe3'
                output.write_bytes(b'old output')
                os.link(output, output_dir / 'mixed-manifest.tsv')
                command = [sys.executable, str(SCRIPT), '--source', str(source_dir),
                           '--output', str(output_dir), '--force']
                if shuffle:
                    command.append('--shuffle-positions')
                result = subprocess.run(command, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('manifest must not be the same file as an output', result.stderr)
                self.assertEqual(output.read_bytes(), b'old output')

    def test_output_and_manifest_hardlinks_are_rejected(self):
        for name in ('mixed-00001.hcpe3', 'mixed-manifest.tsv'):
            for shuffle in (False, True):
                with self.subTest(name=name, shuffle=shuffle), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    source_dir, output_dir = root / 'source', root / 'output'
                    source_dir.mkdir()
                    output_dir.mkdir()
                    source = source_dir / 'input.hcpe3'
                    source.write_bytes(b'original')
                    os.link(source, output_dir / name)
                    command = [sys.executable, str(SCRIPT), '--source', str(source_dir),
                               '--output', str(output_dir), '--force']
                    if shuffle:
                        command.append('--shuffle-positions')
                    result = subprocess.run(command, capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('output must not be the same file as an input', result.stderr)
                    self.assertEqual(source.read_bytes(), b'original')
