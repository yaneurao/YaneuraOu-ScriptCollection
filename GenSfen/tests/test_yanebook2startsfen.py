import sys
import os
import tempfile
import subprocess
import random
import unittest
from unittest.mock import MagicMock, patch
from pathlib import Path

import cshogi

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'GenSfen'))
from yanebook2startsfen import InMemoryYbb, flipped_start_sfen, retrieve_yanebook
from YaneShogiLib import flipped_sfen, trim_sfen_ply
from YaneuraOuBookLib import BookMove, pack_sfen, read_ybb_book_blocks, write_ybb_book
from gensfen import SharedState, YbbStartPositions
from types import SimpleNamespace


class StartSfenExtractionTests(unittest.TestCase):
    def test_ybb_random_order_visits_each_position_once_per_cycle(self):
        for count in range(1, 301):
            positions = YbbStartPositions.__new__(YbbStartPositions)
            positions.count = count
            positions.position = lambda index: index
            for _ in range(2):
                positions.reset()
                actual = [positions.pop() for _ in range(count)]
                self.assertEqual(set(actual), set(range(count)))
                self.assertEqual(len(positions), 0)
                with self.assertRaises(IndexError):
                    positions.pop()

    def test_ybb_start_positions_report_progress_by_byte(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'start.ybb'
            board = cshogi.Board()
            write_ybb_book({board.sfen(): [BookMove('7g7f', 'none', 0, 0, 1)]}, path)
            progress = MagicMock()
            progress.__enter__.return_value = progress
            with patch('gensfen.tqdm', return_value=progress) as create_progress:
                result = SharedState.read_startpos_sfens(
                    SimpleNamespace(settings={'START_SFENS_PATH': str(path)}))
            self.assertEqual(len(result), 1)
            self.assertEqual(create_progress.call_args.kwargs['total'], path.stat().st_size)
            progress.update.assert_called_once_with(path.stat().st_size)

    def test_parallel_ybb_matches_single_worker_across_batches(self):
        rng = random.Random(2701)
        board = cshogi.Board()
        book = {}
        while len(book) < 2200:
            legal = list(board.legal_moves)
            if not legal or board.move_number > 100:
                board.reset()
                continue
            book.setdefault(board.sfen(), [BookMove(cshogi.move_to_usi(m), 'none',
                                                     (i - 1) * 90, 0, 1)
                                           for i, m in enumerate(legal[:3])])
            board.push(rng.choice(legal))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.ybb'
            write_ybb_book(book, source)
            outputs = []
            for workers in (1, 2):
                output = root / f'{workers}.txt'
                retrieve_yanebook(str(source), str(output), eval_min=-150, eval_max=100, workers=workers)
                outputs.append(output.read_bytes())
            self.assertEqual(outputs[0], outputs[1])

    def test_invalid_worker_count_and_text_parallelism_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / 'out.txt'
            output.write_text('previous')
            for source, workers in ((root / 'in.ybb', 0), (root / 'in.db', 2)):
                with self.subTest(source=source, workers=workers), self.assertRaises(ValueError):
                    retrieve_yanebook(str(source), str(output), workers=workers)
                self.assertEqual(output.read_text(), 'previous')

    def test_threads_cli_uses_parallel_extraction(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'input.ybb', root / 'out.txt'
            write_ybb_book({cshogi.Board().sfen(): [BookMove('7g7f', 'none', 0, 0, 1)]}, source)
            result = subprocess.run([sys.executable, str(ROOT / 'GenSfen/yanebook2startsfen.py'),
                                     str(source), str(output), '--threads', '2'],
                                    capture_output=True, text=True, check=True)
            self.assertIn('2 プロセス', result.stdout)
            board = cshogi.Board()
            board.push_usi('7g7f')
            self.assertEqual(output.read_text().strip(), board.sfen())

    def test_parallel_failure_preserves_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'input.ybb', root / 'out.txt'
            write_ybb_book({cshogi.Board().sfen(): [BookMove('7g7f', 'none', 0, 0, 1)]}, source)
            data = bytearray(source.read_bytes())
            data[76:78] = (127).to_bytes(2, 'little')
            source.write_bytes(data)
            output.write_text('previous')
            with self.assertRaises(ValueError):
                retrieve_yanebook(str(source), str(output), workers=2)
            self.assertEqual(output.read_text(), 'previous')

    def test_fast_flip_preserves_two_digit_hand_counts(self):
        sfens = [cshogi.Board().sfen().rsplit(' ', 1)[0],
                 '3k4b/3g5/1G+N1p+Sn2/+P1rR4+S/4B1PP1/1PP2L1Sl/n3n3P/2S4GL/3+l1Pg1K w 10P']
        for sfen in sfens:
            with self.subTest(sfen=sfen):
                self.assertEqual(flipped_start_sfen(sfen), flipped_sfen(sfen))
    def test_asymmetric_black_eval_range_for_both_sides(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            black = cshogi.Board()
            white = cshogi.Board()
            white.push_usi('7g7f')
            black_moves = [('2g2f', -150), ('3g3f', 100), ('4g4f', -151), ('5g5f', 101)]
            white_moves = [('3c3d', -100), ('8c8d', 150), ('9c9d', 151), ('1c1d', -101)]
            book = {board.sfen(): [BookMove(move, 'none', value, 0, 1) for move, value in moves]
                    for board, moves in ((black, black_moves), (white, white_moves))}
            source_db, source_ybb = root / 'book.db', root / 'book.ybb'
            source_db.write_text('#YANEURAOU-DB2016 1.00\n' + ''.join(
                f'sfen {sfen}\n' + ''.join(f'{m.move} none {m.value} 0 1\n' for m in moves)
                for sfen, moves in book.items()), encoding='utf-8')
            write_ybb_book(book, source_ybb)
            expected = set()
            for board, moves in ((black, black_moves[:2]), (white, white_moves[:2])):
                for move, _ in moves:
                    child = cshogi.Board(board.sfen())
                    child.push_usi(move)
                    expected.add(child.sfen())
            for source in (source_db, source_ybb):
                output = root / f'{source.stem}-{source.suffix[1:]}.txt'
                result = subprocess.run([sys.executable, str(ROOT / 'GenSfen/yanebook2startsfen.py'),
                                         str(source), str(output), '--eval-min', '-150', '--eval-max', '100'],
                                        capture_output=True, text=True, check=True)
                self.assertEqual({line.strip() for line in output.read_text().splitlines()}, expected)
                self.assertIn('末端判定', result.stderr)
                self.assertIn('テキスト書出', result.stderr)

    def test_incompatible_eval_options_leave_output_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / 'out.txt'
            output.write_text('previous')
            for kwargs in ({'eval_limit': 100, 'eval_min': -150}, {'eval_min': 101, 'eval_max': 100}):
                with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                    retrieve_yanebook(str(root / 'missing.ybb'), str(output), **kwargs)
                self.assertEqual(output.read_text(), 'previous')

    def test_ybb_progress_reports_input_and_output_phases(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'input.ybb', root / 'output.ybb'
            write_ybb_book({cshogi.Board().sfen(): [BookMove('7g7f', 'none', 10, 0, 1)]}, source)
            result = subprocess.run([sys.executable, str(ROOT / 'GenSfen/yanebook2startsfen.py'),
                                     str(source), str(output)], capture_output=True, text=True, check=True)
            self.assertIn('YBB読込', result.stderr)
            self.assertIn('末端判定', result.stderr)
            self.assertIn('YBB変換', result.stderr)
            self.assertIn('YBB書出', result.stderr)
            self.assertIn('ソート中', result.stdout)

    def test_ybb_is_fully_loaded_before_positions_are_decoded(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'input.ybb'
            board = cshogi.Board()
            write_ybb_book({board.sfen(): [BookMove('7g7f', 'none', 10, 0, 1)]}, source)
            memory_book = InMemoryYbb(source)
            source.unlink()
            blocks = list(memory_book.blocks())
            self.assertEqual(blocks[0][0], board.sfen())
            self.assertEqual(blocks[0][1][0].move, '7g7f')
            self.assertTrue(memory_book.contains(pack_sfen(board)))

    def test_ybb_reads_every_byte_in_multiple_chunks(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'input.ybb'
            board = cshogi.Board()
            write_ybb_book({board.sfen(): [BookMove('7g7f', 'none', 10, 0, 1)]}, source)
            with source.open('ab') as output:
                output.write(b'\x5a' * (20 * 1024 * 1024))
            size = source.stat().st_size
            original_open = Path.open
            read_counts = []
            class TrackedReader:
                def __init__(self, wrapped):
                    self.wrapped = wrapped
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    self.wrapped.close()
                def fileno(self):
                    return self.wrapped.fileno()
                def readinto(self, buffer):
                    count = self.wrapped.readinto(buffer)
                    read_counts.append(count)
                    return count
                def read(self, count):
                    return self.wrapped.read(count)
            def open_tracked(path, *args, **kwargs):
                return TrackedReader(original_open(path, *args, **kwargs))
            with patch.object(Path, 'open', open_tracked):
                memory_book = InMemoryYbb(source)
            self.assertGreaterEqual(len(read_counts), 3)
            self.assertEqual(sum(read_counts), size)
            self.assertEqual(len(memory_book.data), size)
            self.assertEqual(memory_book.data[-1024:], b'\x5a' * 1024)

    def test_corrupt_ybb_index_preserves_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'input.ybb', root / 'output.txt'
            board = cshogi.Board()
            child = cshogi.Board()
            child.push_usi('7g7f')
            write_ybb_book({board.sfen(): [BookMove('7g7f', 'none', 0, 0, 1)],
                            child.sfen(): [BookMove('3c3d', 'none', 0, 0, 1)]}, source)
            data = bytearray(source.read_bytes())
            data[32:76], data[76:120] = data[76:120], data[32:76]
            source.write_bytes(data)
            output.write_text('previous')
            with self.assertRaisesRegex(ValueError, 'not strictly sorted'):
                retrieve_yanebook(str(source), str(output))
            self.assertEqual(output.read_text(), 'previous')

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

    def test_ybb_loaded_index_excludes_direct_and_flipped_book_positions(self):
        root = cshogi.Board()
        child = cshogi.Board()
        child.push_usi('7g7f')
        for flip in (False, True):
            with self.subTest(flip=flip), tempfile.TemporaryDirectory() as directory:
                source, output = Path(directory) / 'input.ybb', Path(directory) / 'out.txt'
                target_sfen = flipped_sfen(child.sfen()) + ' 2' if flip else child.sfen()
                target_board = cshogi.Board(target_sfen)
                reply = cshogi.move_to_usi(next(iter(target_board.legal_moves)))
                write_ybb_book({root.sfen(): [BookMove('7g7f', 'none', 0, 0, 1)],
                                target_sfen: [BookMove(reply, 'none', 0, 0, 1)]}, source)
                retrieve_yanebook(str(source), str(output))
                self.assertNotIn(child.sfen(), {line.strip() for line in output.read_text().splitlines()})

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
