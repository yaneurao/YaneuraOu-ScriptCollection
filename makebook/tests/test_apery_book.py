import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import cshogi
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from convert_from_apery import convert_from_apery, read_apery_entries
from convert_to_apery import convert_to_apery, usi_to_apery_move16
from YaneuraOuBookLib import read_yaneuraou_book, trim_number


class AperyBookTests(unittest.TestCase):
    def test_shorter_transposition_through_unregistered_position(self):
        long_line = ['1g1f', '5a5b', '5i5h', '3c3d', '5h5i', '5b5a', '2g2f', '7c7d', '9g9f']
        short_line = ['2g2f', '3c3d', '1g1f', '7c7d', '9g9f']
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'book.bin', root / 'book.db'
            entries = []
            for line in (long_line, short_line):
                board = cshogi.Board()
                for index, move in enumerate(line):
                    if line != short_line or index != 1:
                        entries.append((board.book_key(), usi_to_apery_move16(move), 1, 10))
                    board.push_usi(move)
            np.array(entries, dtype=cshogi.BookEntry).tofile(source)
            with contextlib.redirect_stdout(io.StringIO()):
                convert_from_apery(str(source), str(output), 1)
            book = read_yaneuraou_book(str(output))
            board = cshogi.Board()
            for move in short_line[:3]:
                board.push_usi(move)
            self.assertIn(board.sfen(), book)
            self.assertEqual(book[board.sfen()][0].move, '7c7d')
            board.push_usi('7c7d')
            self.assertIn(board.sfen(), book)
            self.assertEqual(book[board.sfen()][0].move, '9g9f')

    def test_unregistered_position_depth_controls_discovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.bin'
            board = cshogi.Board()
            board.push_usi('7g7f')
            np.array([(board.book_key(), usi_to_apery_move16('3c3d'), 1, 10)],
                     dtype=cshogi.BookEntry).tofile(source)
            for depth in (0, 1):
                output = root / f'output-{depth}.db'
                with contextlib.redirect_stdout(io.StringIO()):
                    convert_from_apery(str(source), str(output), depth)
                book = read_yaneuraou_book(str(output))
                if depth == 0:
                    self.assertEqual(book, {})
                else:
                    self.assertEqual(book[board.sfen()][0].move, '3c3d')

    def test_negative_unregistered_depth_is_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'input.bin', root / 'output.db'
            source.write_bytes(b'')
            output.write_bytes(b'previous')
            with self.assertRaisesRegex(ValueError, 'nonnegative'):
                convert_from_apery(str(source), str(output), -1)
            result = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1] / 'convert_from_apery.py'),
                                     str(source), str(output), '--unreg-depth', '-1'],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('--unreg-depth must be nonnegative', result.stderr)
            self.assertEqual(output.read_bytes(), b'previous')

    def test_ponder_follows_transpositions_and_cycles(self):
        cases = (
            ([['1g1f', '5a5b', '5i5h', '3c3d', '5h5i', '5b5a', '2g2f', '7c7d', '9g9f'],
              ['2g2f', '3c3d', '1g1f', '7c7d', '9g9f']], ['2g2f', '3c3d'], '1g1f', '7c7d'),
            ([['5i5h', '5a5b', '5h5i', '5b5a']],
             ['5i5h', '5a5b', '5h5i'], '5b5a', '5i5h'),
        )
        for lines, parent_moves, selected_move, expected_ponder in cases:
            with self.subTest(lines=lines), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output = root / 'book.bin', root / 'book.db'
                entries = []
                for line in lines:
                    board = cshogi.Board()
                    for move in line:
                        self.assertIn(board.move_from_usi(move), board.legal_moves)
                        entries.append((board.book_key(), usi_to_apery_move16(move), 1, 10))
                        board.push_usi(move)
                np.array(entries, dtype=cshogi.BookEntry).tofile(source)
                with contextlib.redirect_stdout(io.StringIO()):
                    convert_from_apery(str(source), str(output), 0)
                book = read_yaneuraou_book(str(output))
                parent = cshogi.Board()
                for move in parent_moves:
                    parent.push_usi(move)
                moves = next(moves for sfen, moves in book.items()
                             if trim_number(sfen) == trim_number(parent.sfen()))
                selected = next(move for move in moves if move.move == selected_move)
                self.assertEqual(selected.ponder, expected_ponder)
                if len(lines) == 2:
                    parent.push_usi(selected_move)
                    self.assertIn(parent.sfen(), book)
                    self.assertEqual(book[parent.sfen()][0].move_count, 2)
                    parent.push_usi(expected_ponder)
                    self.assertIn(parent.sfen(), book)

    def test_changed_apery_input_preserves_existing_output(self):
        for change in ('append', 'truncate', 'replace'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output = root / 'input.bin', root / 'output.db'
                original_data = bytes(np.dtype(cshogi.BookEntry).itemsize)
                source.write_bytes(original_data)
                output.write_bytes(b'previous')
                read = np.fromfile

                def change_during_read(*args, **kwargs):
                    entries = read(*args, **kwargs)
                    if change == 'append':
                        with source.open('ab') as stream:
                            stream.write(original_data)
                    elif change == 'truncate':
                        source.write_bytes(b'')
                    else:
                        replacement = root / 'replacement.bin'
                        replacement.write_bytes(original_data)
                        os.replace(replacement, source)
                    return entries

                with patch('convert_from_apery.np.fromfile', side_effect=change_during_read):
                    with self.assertRaisesRegex(ValueError, 'input file changed'):
                        convert_from_apery(str(source), str(output), 1)
                self.assertEqual(output.read_bytes(), b'previous')

    def test_input_output_alias_is_rejected_before_conversion(self):
        for converter in (convert_to_apery, lambda source, dest: convert_from_apery(source, dest, 1)):
            for kind in ('same', 'hardlink', 'symlink'):
                with self.subTest(converter=converter, kind=kind), tempfile.TemporaryDirectory() as directory:
                    source = Path(directory) / 'source.db'
                    source.write_bytes(b'original input')
                    output = source if kind == 'same' else Path(directory) / 'output.bin'
                    if kind == 'hardlink':
                        os.link(source, output)
                    elif kind == 'symlink':
                        try:
                            output.symlink_to(source)
                        except OSError as exc:
                            self.skipTest(f'symlinks unavailable: {exc}')
                    with self.assertRaisesRegex(ValueError, 'source and destination must be different'):
                        converter(str(source), str(output))
                    self.assertEqual(source.read_bytes(), b'original input')

    def test_invalid_move_is_rejected_without_overwriting_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'book.db'
            output = Path(directory) / 'book.bin'
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n'
                              'bad-move none 12 1 1\n')
            output.write_bytes(b'old data')
            with self.assertRaisesRegex(ValueError, 'illegal or non-board move'):
                convert_to_apery(str(source), str(output))
            self.assertEqual(output.read_bytes(), b'old data')

    def test_same_board_at_different_plies_uses_earliest_ply(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'book.db'
            output = Path(directory) / 'book.bin'
            base = cshogi.Board().sfen().rsplit(' ', 1)[0]
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {base} 3\n2g2f none 0 1 10\n'
                              f'sfen {base} 1\n7g7f none 12 1 1\n')
            convert_to_apery(str(source), str(output))
            entries = np.fromfile(output, dtype=cshogi.BookEntry)
            self.assertEqual(len(entries), 1)
            self.assertEqual(int(entries[0]['fromToPro']), usi_to_apery_move16('7g7f'))
            self.assertEqual(int(entries[0]['score']), 12)

    def test_write_failure_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'book.db'
            output = Path(directory) / 'book.bin'
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n'
                              '7g7f none 12 1 1\n')
            output.write_bytes(b'old data')
            def fail_during_write(*args):
                self.assertTrue(list(Path(directory).glob('.book.bin.*.tmp')))
                raise OSError('disk full')
            with patch('convert_to_apery.struct.pack', side_effect=fail_during_write):
                with self.assertRaises(OSError):
                    convert_to_apery(str(source), str(output))
            self.assertEqual(output.read_bytes(), b'old data')
            self.assertEqual({p.name for p in Path(directory).iterdir()}, {'book.db', 'book.bin'})

    def test_truncated_record_is_not_silently_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'book.bin'
            source.write_bytes(bytes(np.dtype(cshogi.BookEntry).itemsize) + b'\x01')
            with self.assertRaisesRegex(ValueError, 'truncated Apery book'):
                read_apery_entries(str(source))


if __name__ == '__main__':
    unittest.main()
