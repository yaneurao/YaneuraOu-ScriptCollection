from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import cshogi

SCRIPT = Path(__file__).resolve().parents[1] / 'book_to_think_sfens.py'
sys.path.insert(0, str(SCRIPT.parent))
from book_to_think_sfens import (BookMove, RootPosition, enumerate_leafs,
                                 LeafOutput, flipped_sfen, normalize_sfen_key, read_roots,
                                 append_position_move, write_leafs, write_leaf_sfens, write_output_lines)


class BookToThinkSfensSafetyTests(unittest.TestCase):
    def test_failed_replacement_preserves_both_kinds_of_output(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'output.txt'
            for writer in (write_leafs, write_leaf_sfens):
                path.write_text('previous result\n')
                with patch('book_to_think_sfens.os.replace', side_effect=OSError('failed')):
                    with self.assertRaises(OSError):
                        writer(path, [LeafOutput('startpos', cshogi.Board().sfen())], append=False)
                self.assertEqual(path.read_text(), 'previous result\n')
                self.assertEqual(list(Path(directory).iterdir()), [path])

    def test_append_keeps_existing_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'output.txt'
            path.write_text('previous result\n')
            write_leafs(path, [LeafOutput('startpos', cshogi.Board().sfen())], append=True)
            self.assertEqual(path.read_text(), 'previous result\nstartpos\n')

    def test_failure_during_writing_preserves_previous_output(self):
        def lines():
            yield 'partial result'
            raise OSError('write failed')

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'output.txt'
            path.write_text('previous result\n')
            with self.assertRaises(OSError):
                write_output_lines(path, lines(), append=False)
            self.assertEqual(path.read_text(), 'previous result\n')
            self.assertEqual(list(Path(directory).iterdir()), [path])

    def test_raw_sfen_with_moves_preserves_history_in_leaf_output(self):
        board = cshogi.Board()
        start = board.sfen()
        moves = ['7g7f', '3c3d']
        for move in moves:
            board.push_usi(move)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'roots.txt'
            path.write_text(start + ' moves ' + ' '.join(moves) + '\n')
            roots = read_roots(str(path))
            self.assertEqual(roots[0].sfen_with_ply, board.sfen())
            leafs, _ = enumerate_leafs({}, roots, include_leaf_moves=False,
                                        flip_lookup=True, skip_illegal=False, progress_interval=0)
            self.assertEqual(leafs[0].position_cmd, 'sfen ' + start + ' moves 7g7f 3c3d')

    def test_root_positions_accept_usi_whitespace_and_empty_moves(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'roots.txt'
            path.write_text('position\tstartpos\tmoves\nstartpos\tmoves\t7g7f\n')
            roots = read_roots(str(path))
            self.assertEqual(roots[0].position_cmd, 'startpos moves')
            self.assertEqual(append_position_move(roots[0].position_cmd, '7g7f'),
                             'startpos moves 7g7f')
            self.assertEqual(roots[1].position_cmd, 'startpos moves 7g7f')
            board = cshogi.Board()
            board.push_usi('7g7f')
            self.assertEqual(roots[1].sfen_with_ply, board.sfen())

    def test_both_explicit_flipped_positions_are_traversed(self):
        first = cshogi.Board()
        first.push_usi('7g7f')
        first_key = normalize_sfen_key(first.sfen())
        second_key = flipped_sfen(first_key)
        second = cshogi.Board(second_key + ' 2')
        book = {
            first_key: [BookMove('3c3d', 'none', 0, 1, 1)],
            second_key: [BookMove('2g2f', 'none', 0, 1, 1)],
        }
        roots = [RootPosition('sfen ' + first.sfen(), first.sfen()),
                 RootPosition('sfen ' + second.sfen(), second.sfen())]
        leafs, stats = enumerate_leafs(book, roots, include_leaf_moves=True,
                                       flip_lookup=True, skip_illegal=False, progress_interval=0)
        self.assertEqual(stats['expanded'], 2)
        self.assertEqual(len(leafs), 2)
        self.assertTrue(any(leaf.position_cmd.endswith('moves 3c3d') for leaf in leafs))
        self.assertTrue(any(leaf.position_cmd.endswith('moves 2g2f') for leaf in leafs))

    def test_flipped_fallback_does_not_expand_same_entry_twice(self):
        first = cshogi.Board()
        first.push_usi('7g7f')
        first_key = normalize_sfen_key(first.sfen())
        second = cshogi.Board(flipped_sfen(first_key) + ' 2')
        book = {first_key: [BookMove('3c3d', 'none', 0, 1, 1)]}
        roots = [RootPosition('sfen ' + first.sfen(), first.sfen()),
                 RootPosition('sfen ' + second.sfen(), second.sfen())]
        leafs, stats = enumerate_leafs(book, roots, include_leaf_moves=True,
                                       flip_lookup=True, skip_illegal=False, progress_interval=0)
        self.assertEqual(stats['expanded'], 1)
        self.assertEqual(len(leafs), 1)

    def run_script(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True)

    def test_empty_roots_do_not_fall_back_to_startpos(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            book, starts, output = root / 'book.db', root / 'roots.txt', root / 'think.txt'
            book.write_text('#YANEURAOU-DB2016 1.00\n')
            starts.write_text('# no positions\n\n')
            output.write_text('previous result\n')
            result = self.run_script(book, output, '--roots', starts)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('contains no positions', result.stderr)
            self.assertEqual(output.read_text(), 'previous result\n')

    def test_output_cannot_overwrite_book_or_roots(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            book, starts, alias = root / 'book.db', root / 'roots.txt', root / 'alias.txt'
            book.write_text('#YANEURAOU-DB2016 1.00\n')
            starts.write_text('startpos\n')
            os.link(book, alias)
            for output in (book, starts, alias):
                with self.subTest(output=output):
                    result = self.run_script(book, output, '--roots', starts)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('aliases input file', result.stderr)
                    self.assertEqual(book.read_text(), '#YANEURAOU-DB2016 1.00\n')
                    self.assertEqual(starts.read_text(), 'startpos\n')

    def test_two_outputs_cannot_be_same_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            book, output = root / 'book.db', root / 'think.txt'
            book.write_text('#YANEURAOU-DB2016 1.00\n')
            output.write_text('previous result\n')
            result = self.run_script(book, output, '--sfen-output', output)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('aliases output file', result.stderr)
            self.assertEqual(output.read_text(), 'previous result\n')
