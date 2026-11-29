import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import cshogi
import numpy as np

SCRIPT = Path(__file__).resolve().parents[1] / 'concat_hcpe3_round_robin.py'
sys.path.insert(0, str(SCRIPT.parents[1] / 'CommonLib'))
from TeacherFormatLib import HCPE3_HEADER, MOVE_INFO


def game_bytes():
    header = np.zeros(1, dtype=HCPE3_HEADER)
    board = cshogi.Board()
    board.to_hcp(header['hcp'])
    header['moveNum'] = 1
    move = np.zeros(1, dtype=MOVE_INFO)
    move['selectedMove16'] = cshogi.move16(board.move_from_usi('7g7f'))
    return header.tobytes() + move.tobytes()


class RoundRobinInputAliasTests(unittest.TestCase):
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
