import sys
import tempfile
from types import SimpleNamespace
import unittest
from pathlib import Path

import cshogi

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from peta_next import (MoveInfo, PositionInfo, RootPosition, peta_next_one_turn, read_peta_book,
                       read_root_positions, load_roots, LeafOutput, write_outputs)


def sfen_after(moves):
    board = cshogi.Board()
    for move in moves:
        board.push_usi(move)
    return board.sfen()


def key(sfen):
    return sfen.rsplit(' ', 1)[0]


class PetaNextSearchTests(unittest.TestCase):
    def test_merged_outputs_remove_identical_lines_and_keep_order(self):
        a = LeafOutput('startpos moves 7g7f', sfen_after(['7g7f']))
        b = LeafOutput('startpos moves 2g2f', sfen_after(['2g2f']))
        c = LeafOutput('startpos moves 7g7f 3c3d', sfen_after(['7g7f', '3c3d']))
        with tempfile.TemporaryDirectory() as directory:
            paths = write_outputs({'black': [a, c], 'white': [a, b]}, directory, verbose=False)
            self.assertEqual(Path(paths['merged_path']).read_text().splitlines(),
                             [a.position_cmd, c.position_cmd, b.position_cmd])
            self.assertEqual(Path(paths['merged_sfen_path']).read_text().splitlines(),
                             [a.sfen_with_ply, c.sfen_with_ply, b.sfen_with_ply])
            self.assertEqual(len(Path(paths['black_path']).read_text().splitlines()), 2)
            self.assertEqual(len(Path(paths['white_path']).read_text().splitlines()), 2)

    def test_empty_explicit_root_file_does_not_use_startpos(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'roots.txt'
            path.write_text('# comment\n\n')
            with self.assertRaisesRegex(ValueError, 'contains no positions'):
                read_root_positions(str(path))
        self.assertEqual(load_roots(SimpleNamespace(root_sfen=None), verbose=False)[0].position_cmd,
                         'startpos')

    def test_illegal_move_in_root_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'roots.txt'
            path.write_text('startpos moves 7g7f+\n')
            with self.assertRaisesRegex(ValueError, 'roots.txt:1'):
                read_root_positions(str(path))

    def test_illegal_move_from_peta_book_is_rejected(self):
        start = sfen_after([])
        book = {key(start): PositionInfo([MoveInfo('7g7f+', 0)])}
        with self.assertRaisesRegex(ValueError, 'illegal move'):
            peta_next_one_turn(book, [RootPosition('startpos', start)], 10, 10, 1, verbose=False)

    def test_root_file_utf8_bom_is_supported(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'roots.txt'
            path.write_text('\ufeffstartpos moves 7g7f\n', encoding='utf-8')
            self.assertEqual(read_root_positions(str(path))[0].sfen_with_ply, sfen_after(['7g7f']))

    def test_headerless_book_keeps_first_position(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'book.db'
            start = sfen_after([])
            path.write_text(f'sfen {start}\n7g7f none 42 1 1\n', encoding='utf-8')
            book = read_peta_book(str(path), show_progress=False)
            self.assertEqual(book[key(start)].moveinfos, [MoveInfo('7g7f', 42)])

    def test_invalid_utf8_does_not_silently_drop_book_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'book.db'
            path.write_bytes(b'#YANEURAOU-DB2016 1.00\nsfen ' + sfen_after([]).encode()
                             + b'\n7g7f none 42 1 1\xff\n')
            with self.assertRaisesRegex(ValueError, 'invalid UTF-8'):
                read_peta_book(str(path), show_progress=False)

    def test_position_with_no_moves_is_a_leaf(self):
        start, child = sfen_after([]), sfen_after(['7g7f'])
        book = {key(start): PositionInfo([MoveInfo('7g7f', 0)]),
                key(child): PositionInfo([])}
        leaves = peta_next_one_turn(book, [RootPosition('startpos', start)], 10, 10, 1, verbose=False)
        self.assertEqual([leaf.position_cmd for leaf in leaves], ['startpos moves 7g7f'])

    def test_overlapping_roots_keep_distinct_evaluation_thresholds(self):
        start, child = sfen_after([]), sfen_after(['7g7f'])
        book = {
            key(start): PositionInfo([MoveInfo('7g7f', 100)]),
            key(child): PositionInfo([MoveInfo('3c3d', 0), MoveInfo('8c8d', -50)]),
        }
        roots = [RootPosition('startpos', start), RootPosition('sfen ' + child, child)]
        leaves = peta_next_one_turn(book, roots, 10, 20, 1, verbose=False)
        self.assertEqual(len(leaves), 2)
        self.assertEqual({key(leaf.sfen_with_ply) for leaf in leaves},
                         {key(sfen_after(['7g7f', '3c3d'])), key(sfen_after(['7g7f', '8c8d']))})

    def test_missing_root_over_max_ply_is_not_output(self):
        root = RootPosition('startpos moves 7g7f', sfen_after(['7g7f']))
        self.assertEqual(peta_next_one_turn({}, [root], 10, 1, 1, verbose=False), [])

    def test_bestmove_tie_uses_only_first_move_on_own_turn(self):
        start = sfen_after([])
        book = {key(start): PositionInfo([MoveInfo('7g7f', 0), MoveInfo('2g2f', 0)])}
        leaves = peta_next_one_turn(book, [RootPosition('startpos', start)], 10, 10, 1, verbose=False)
        self.assertEqual([leaf.position_cmd for leaf in leaves], ['startpos moves 7g7f'])

    def test_side_to_move_uses_sfen_not_ply_parity(self):
        board = cshogi.Board()
        sfen = board.sfen().replace(' b ', ' w ')
        book = {key(sfen): PositionInfo([MoveInfo('3c3d', 0), MoveInfo('8c8d', -5)])}
        leaves = peta_next_one_turn(book, [RootPosition('sfen ' + sfen, sfen)], 10, 10, 1, verbose=False)
        self.assertEqual(len(leaves), 2)


if __name__ == '__main__':
    unittest.main()
