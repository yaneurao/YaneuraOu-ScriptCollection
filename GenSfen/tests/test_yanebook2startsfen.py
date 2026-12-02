import sys
import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import cshogi

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'GenSfen'))
from yanebook2startsfen import retrieve_yanebook
from YaneShogiLib import flipped_sfen, trim_sfen_ply
from YaneuraOuBookLib import BookMove, read_ybb_book_blocks, write_ybb_book
from gensfen import SharedState
from types import SimpleNamespace


class StartSfenExtractionTests(unittest.TestCase):
    def test_db_ybb_input_output_and_eval_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            board = cshogi.Board()
            source_db = root / 'input.db'
            source_db.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {board.sfen()}\n'
                                 '7g7f none 100 0 1\n2g2f none -101 0 1\n'
                                 '3g3f none -100 0 1\n', encoding='utf-8')
            source_ybb = root / 'input.ybb'
            write_ybb_book({board.sfen(): [BookMove('7g7f', 'none', 100, 0, 1),
                                           BookMove('2g2f', 'none', -101, 0, 1),
                                           BookMove('3g3f', 'none', -100, 0, 1)]}, source_ybb)
            expected = set()
            for move in ('7g7f', '3g3f'):
                child = cshogi.Board()
                child.push_usi(move)
                expected.add(child.sfen())
            for source in (source_db, source_ybb):
                for extension in ('txt', 'ybb'):
                    with self.subTest(source=source.suffix, output=extension):
                        output = root / f'{source.suffix[1:]}.{extension}'
                        retrieve_yanebook(str(source), str(output), 100)
                        if extension == 'ybb':
                            blocks = list(read_ybb_book_blocks(output))
                            self.assertTrue(all(not moves for _, moves in blocks))
                            actual = {sfen for sfen, _ in blocks}
                            state = SimpleNamespace(settings={'START_SFENS_PATH': str(output)})
                            self.assertEqual(set(SharedState.read_startpos_sfens(state)), expected)
                        else:
                            actual = {line.strip() for line in output.read_text().splitlines()}
                        self.assertEqual(actual, expected)

    def test_invalid_ybb_or_eval_limit_preserves_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.ybb'
            source.write_bytes(b'invalid')
            output = root / 'starts.ybb'
            output.write_bytes(b'previous')
            for limit in (-1, 100):
                with self.subTest(limit=limit), self.assertRaises(ValueError):
                    retrieve_yanebook(str(source), str(output), limit)
                self.assertEqual(output.read_bytes(), b'previous')

    def test_unscored_move_requires_no_filter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'input.db', root / 'output.txt'
            source.write_text(f'sfen {cshogi.Board().sfen()}\n7g7f none none\n')
            retrieve_yanebook(str(source), str(output), 100)
            self.assertEqual(output.read_text(), '')
            retrieve_yanebook(str(source), str(output))
            self.assertNotEqual(output.read_text(), '')

    def test_output_replace_failure_preserves_previous_result(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'input.db', Path(directory) / 'out.txt'
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n'
                              '7g7f none 0 1 1\n', encoding='utf-8')
            output.write_text('previous result')
            with patch('yanebook2startsfen.os.replace', side_effect=OSError('disk full')):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    retrieve_yanebook(str(source), str(output))
            self.assertEqual(output.read_text(), 'previous result')
            self.assertEqual({path.name for path in Path(directory).iterdir()}, {'input.db', 'out.txt'})

    def test_output_alias_does_not_overwrite_input_book(self):
        with tempfile.TemporaryDirectory() as directory:
            source, alias = Path(directory) / 'input.db', Path(directory) / 'alias.txt'
            original = f'#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n7g7f none 0 1 1\n'
            source.write_text(original, encoding='utf-8')
            os.link(source, alias)
            for output in (source, alias):
                with self.subTest(output=output), self.assertRaisesRegex(ValueError, 'different files'):
                    retrieve_yanebook(str(source), str(output))
                self.assertEqual(source.read_text(), original)

    def test_headerless_book_keeps_first_position(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'input.db', Path(directory) / 'out.txt'
            board = cshogi.Board()
            source.write_text(f'sfen {board.sfen()}\n7g7f none 0 1 1\n', encoding='utf-8')
            retrieve_yanebook(str(source), str(output))
            board.push_usi('7g7f')
            self.assertEqual(output.read_text().strip(), board.sfen())

    def test_invalid_or_empty_book_preserves_output(self):
        for contents in ('', 'not a book\n'):
            with self.subTest(contents=contents), tempfile.TemporaryDirectory() as directory:
                source, output = Path(directory) / 'input.db', Path(directory) / 'out.txt'
                source.write_text(contents, encoding='utf-8')
                output.write_text('previous result')
                with self.assertRaises(ValueError):
                    retrieve_yanebook(str(source), str(output))
                self.assertEqual(output.read_text(), 'previous result')

    def test_duplicate_book_blocks_contribute_all_moves(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'input.db', Path(directory) / 'out.txt'
            root = cshogi.Board()
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {root.sfen()}\n7g7f none 0 1 1\n'
                              f'sfen {root.sfen()}\n2g2f none 0 1 1\n', encoding='utf-8')
            retrieve_yanebook(str(source), str(output))
            expected = set()
            for move in ('7g7f', '2g2f'):
                board = cshogi.Board()
                board.push_usi(move)
                expected.add(board.sfen())
            self.assertEqual(set(output.read_text().splitlines()), {s + ' ' for s in expected})

    def test_mirrored_book_position_is_not_a_frontier(self):
        root = cshogi.Board()
        child = cshogi.Board()
        child.push_usi('7g7f')
        child_key, child_ply = trim_sfen_ply(child.sfen())
        mirrored = flipped_sfen(child_key) + f' {child_ply}'
        blocks = [f'sfen {root.sfen()}\n7g7f none 0 1 1\n', f'sfen {mirrored}\n']
        for order in (blocks, blocks[::-1]):
            with self.subTest(order=order), tempfile.TemporaryDirectory() as directory:
                source, output = Path(directory) / 'input.db', Path(directory) / 'out.txt'
                source.write_text('#YANEURAOU-DB2016 1.00\n' + ''.join(order), encoding='utf-8')
                retrieve_yanebook(str(source), str(output))
                self.assertEqual(output.read_text(), '')

    def test_only_leaf_positions_are_output_in_either_book_order(self):
        root = cshogi.Board()
        child = cshogi.Board()
        child.push_usi('7g7f')
        leaf = cshogi.Board(child.sfen())
        leaf.push_usi('3c3d')
        blocks = [f'sfen {root.sfen()}\n7g7f none 0 1 1\n',
                  f'sfen {child.sfen()}\n3c3d none 0 1 1\n']
        for order in (blocks, blocks[::-1]):
            with self.subTest(order=order), tempfile.TemporaryDirectory() as directory:
                source, output = Path(directory) / 'input.db', Path(directory) / 'out.txt'
                source.write_text('#YANEURAOU-DB2016 1.00\n' + ''.join(order), encoding='utf-8')
                retrieve_yanebook(str(source), str(output))
                self.assertEqual(output.read_text().splitlines(), [leaf.sfen() + ' '])

    def test_comments_and_blank_lines_are_not_moves(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'input.db', Path(directory) / 'output.txt'
            source.write_text(f'\ufeff#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n'
                              '# comment\n\n7g7f\tnone 0 1 1\n// comment\nnone none 0 0 0\n',
                              encoding='utf-8')
            retrieve_yanebook(str(source), str(output))
            board = cshogi.Board()
            board.push_usi('7g7f')
            self.assertEqual(output.read_text().strip(), board.sfen())

    def test_illegal_move_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'input.db', Path(directory) / 'output.txt'
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n'
                              '7g7f+ none 0 1 1\n', encoding='utf-8')
            output.write_text('old output')
            with self.assertRaisesRegex(ValueError, 'illegal book move'):
                retrieve_yanebook(str(source), str(output))
            self.assertEqual(output.read_text(), 'old output')


if __name__ == '__main__':
    unittest.main()
