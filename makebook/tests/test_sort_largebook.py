import subprocess
import contextlib
import io
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cshogi


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'makebook'))
import sort_largebook
import merge_largebook
import YaneuraOuBookLib as booklib


class LargeBookSortTests(unittest.TestCase):
    def test_rejects_move_before_first_sfen_without_overwriting_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.db'
            source.write_text('#YANEURAOU-DB2016 1.00\n7g7f none 100 0 1\n'
                              f'sfen {cshogi.Board().sfen()}\n2g2f none 0 0 1\n')
            with self.assertRaisesRegex(ValueError, 'book move before first sfen'):
                list(booklib.read_yaneuraou_book_blocks(str(source)))
            for script in ('sort.py', 'sort_largebook.py'):
                with self.subTest(script=script):
                    output = root / 'output.db'
                    output.write_text('previous\n')
                    extra = ['--tmp-dir', str(root)] if script == 'sort_largebook.py' else []
                    result = subprocess.run([sys.executable, str(ROOT / 'makebook' / script),
                                             str(source), str(output), *extra],
                                            capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('book move before first sfen', result.stderr)
                    self.assertEqual(output.read_text(), 'previous\n')

    def test_unscored_and_comma_moves_match_ybb_conversion(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.db'
            sfen = cshogi.Board().sfen()
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {sfen}\n'
                              '7g7f none None 5 1\n2g2f,150,7\n1g1f,None\n')
            expected = [('2g2f', 150, 7)]
            def moves(path):
                book = booklib.read_yaneuraou_book(str(path))
                return [(m.move, m.value, m.depth) for m in book[sfen]]
            self.assertEqual(moves(source), expected)
            import convert_db_to_ybb
            work = root / 'convert-work'
            work.mkdir()
            ybb = root / 'converted.ybb'
            convert_db_to_ybb.convert_db_to_ybb(source, ybb, work, 10, 1024, 2, True)
            self.assertEqual(moves(ybb), expected)
            with booklib.open_book_probe(source) as probe:
                self.assertEqual([(m.move, m.value, m.depth) for m in probe.probe(sfen)], expected)
            for script in ('sort.py', 'sort_largebook.py'):
                with self.subTest(script=script):
                    output = root / f'{script}.db'
                    extra = ['--tmp-dir', str(root)] if script == 'sort_largebook.py' else []
                    result = subprocess.run([sys.executable, str(ROOT / 'makebook' / script),
                                             str(source), str(output), *extra],
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(moves(output), expected)

    def test_special_moves_survive_db_and_ybb_sorting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.db'
            sfen = cshogi.Board().sfen()
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {sfen}\n'
                              'none none 10 1 1\nresign none 20 2 1\n'
                              'null none 30 3 1\nwin none 40 4 1\n')
            expected = {'none': (10, 1), 'resign': (20, 2),
                        'null': (30, 3), 'win': (40, 4)}
            def read_moves(path):
                book = booklib.read_yaneuraou_book(str(path))
                return {m.move: (m.value, m.depth) for m in book[sfen]}
            self.assertEqual(read_moves(source), expected)
            with booklib.open_book_probe(source) as probe:
                self.assertEqual({m.move: (m.value, m.depth) for m in probe.probe(sfen)}, expected)
            import convert_db_to_ybb
            work = root / 'convert-work'
            work.mkdir()
            ybb = root / 'converted.ybb'
            convert_db_to_ybb.convert_db_to_ybb(source, ybb, work, 10, 1024, 2, True)
            self.assertEqual(read_moves(ybb), expected)
            for script in ('sort.py', 'sort_largebook.py'):
                for extension in ('db', 'ybb'):
                    with self.subTest(script=script, extension=extension):
                        output = root / f'{script}.{extension}'
                        extra = ['--tmp-dir', str(root)] if script == 'sort_largebook.py' else []
                        result = subprocess.run([sys.executable, str(ROOT / 'makebook' / script),
                                                 str(source), str(output), *extra],
                                                capture_output=True, text=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(read_moves(output), expected)

    def test_invalid_numeric_fields_are_rejected_without_replacing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.db'
            sfen = cshogi.Board().sfen()
            for bad_move in ('7g7f none abc 1 1', '7g7f none 12x 1 1',
                             '7g7f none 10 invalid 1', '7g7f none',
                             '7g7f none 10 1 abc', '7g7f none 10 1 12x'):
                with self.subTest(move=bad_move):
                    source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {sfen}\n{bad_move}\n')
                    with self.assertRaisesRegex(ValueError, 'invalid move line'):
                        booklib.read_yaneuraou_book(str(source))
                    with booklib.open_book_probe(source) as probe:
                        with self.assertRaisesRegex(ValueError, 'invalid move line'):
                            probe.probe(sfen)
                    for script in ('sort.py', 'sort_largebook.py'):
                        output = root / f'{script}.db'
                        output.write_text('previous\n')
                        extra = ['--tmp-dir', str(root)] if script == 'sort_largebook.py' else []
                        result = subprocess.run([sys.executable, str(ROOT / 'makebook' / script),
                                                 str(source), str(output), *extra],
                                                capture_output=True, text=True)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn('invalid move line', result.stderr)
                        self.assertEqual(output.read_text(), 'previous\n')

    def test_null_aliases_keep_latest_value_across_db_and_ybb(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.db'
            sfen = cshogi.Board().sfen()
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {sfen}\n'
                              '0000 none 50 1 1\nnull none 100 2 1\npass none 80 3 1\n')
            expected = [('null', 80, 3)]
            def read_moves(path):
                book = booklib.read_yaneuraou_book(str(path))
                return [(m.move, m.value, m.depth) for m in book[sfen]]
            self.assertEqual(read_moves(source), expected)
            with booklib.open_book_probe(source) as probe:
                self.assertEqual([(m.move, m.value, m.depth) for m in probe.probe(sfen)], expected)
            raw_moves = [booklib.BookMove('0000', 'none', 50, 1, 1),
                         booklib.BookMove('null', 'none', 100, 2, 1),
                         booklib.BookMove('pass', 'none', 80, 3, 1)]
            direct_ybb = root / 'direct.ybb'
            booklib.write_ybb_book({sfen: raw_moves}, direct_ybb)
            self.assertEqual(read_moves(direct_ybb), expected)
            self.assertEqual([(m.move, m.value, m.depth, m.move_count) for m in raw_moves],
                             [('0000', 50, 1, 1), ('null', 100, 2, 1), ('pass', 80, 3, 1)])
            import convert_db_to_ybb
            work = root / 'convert-work'
            work.mkdir()
            ybb = root / 'converted.ybb'
            convert_db_to_ybb.convert_db_to_ybb(source, ybb, work, 10, 1024, 2, True)
            self.assertEqual(read_moves(ybb), expected)
            for script in ('sort.py', 'sort_largebook.py'):
                for extension in ('db', 'ybb'):
                    with self.subTest(script=script, extension=extension):
                        output = root / f'{script}.{extension}'
                        extra = ['--tmp-dir', str(root)] if script == 'sort_largebook.py' else []
                        result = subprocess.run([sys.executable, str(ROOT / 'makebook' / script),
                                                 str(source), str(output), *extra],
                                                capture_output=True, text=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(read_moves(output), expected)

    def test_null_aliases_across_multiple_runs_keep_last_value(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.db'
            sfen = cshogi.Board().sfen()
            entries = [('0000', 30), ('null', 10), ('pass', 20), ('0000', 5)]
            source.write_text('#YANEURAOU-DB2016 1.00\n' + ''.join(
                f'sfen {sfen}\n{move} none {value} {value} 1\n' for move, value in entries))
            for extension in ('db', 'ybb'):
                with self.subTest(extension=extension):
                    output = root / f'output.{extension}'
                    result = subprocess.run([sys.executable, str(ROOT / 'makebook' / 'sort_largebook.py'),
                                             str(source), str(output), '--tmp-dir', str(root),
                                             '--chunk-positions', '1', '--max-open-runs', '2'],
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    moves = booklib.read_yaneuraou_book(str(output))[sfen]
                    self.assertEqual([(m.move, m.value, m.depth) for m in moves], [('null', 5, 5)])
                    if extension == 'db':
                        self.assertEqual(moves[0].move_count, 4)

    def test_equal_moves_keep_first_seen_order_across_merge_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.db'
            sfen = cshogi.Board().sfen()
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {sfen}\n'
                              '7g7f none 0 10 1\n2g2f none 0 10 2\n'
                              f'sfen {sfen}\n7g7f none 0 10 1\n2g2f none 0 10 0\n'
                              f'sfen {sfen}\n7g7f none 0 10 0\n2g2f none 0 10 0\n'
                              f'sfen {sfen}\n7g7f none 0 10 0\n2g2f none 0 10 0\n')
            outputs = []
            for script, chunk in (('sort.py', None), ('sort_largebook.py', 1),
                                  ('sort_largebook.py', 100)):
                output = root / f'{script}-{chunk}.db'
                extra = [] if chunk is None else ['--tmp-dir', str(root), '--chunk-positions', str(chunk),
                                                   '--max-open-runs', '2']
                result = subprocess.run([sys.executable, str(ROOT / 'makebook' / script),
                                         str(source), str(output), *extra], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                outputs.append(output.read_text())
            self.assertEqual(outputs[0], outputs[1])
            self.assertEqual(outputs[0], outputs[2])
            self.assertLess(outputs[0].index('7g7f'), outputs[0].index('2g2f'))

    def test_move_count_overflow_matches_uint64_across_merge_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.db'
            sfen = cshogi.Board().sfen()
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {sfen}\n7g7f none 10 10 -1\n'
                              f'sfen {sfen}\n7g7f none 20 20 2\n'
                              f'sfen {sfen}\n7g7f none 30 30 3\n')
            for script, chunk in (('sort.py', None), ('sort_largebook.py', 1),
                                  ('sort_largebook.py', 100)):
                with self.subTest(script=script, chunk=chunk):
                    output = root / f'{script}-{chunk}.db'
                    extra = [] if chunk is None else ['--tmp-dir', str(root), '--chunk-positions', str(chunk),
                                                       '--max-open-runs', '2']
                    result = subprocess.run([sys.executable, str(ROOT / 'makebook' / script),
                                             str(source), str(output), *extra], capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('7g7f none 30 30 4', output.read_text())

    def test_interleaved_equivalent_sfens_keep_last_move_value(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.db'
            sfen = cshogi.Board().sfen()
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {sfen}\n7g7f none 10 10 1\n'
                              f'sfen {sfen[:-1]}01\n7g7f none 20 20 1\n'
                              f'sfen {sfen}\n7g7f none 30 30 1\n')
            outputs = []
            for script, chunk in (('sort.py', None), ('sort_largebook.py', 1),
                                  ('sort_largebook.py', 100)):
                output = root / f'{script}-{chunk}.db'
                extra = [] if chunk is None else ['--tmp-dir', str(root), '--chunk-positions', str(chunk)]
                result = subprocess.run([sys.executable, str(ROOT / 'makebook' / script),
                                         str(source), str(output), *extra], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                outputs.append(booklib.read_yaneuraou_book(str(output)))
            self.assertTrue(all(result == outputs[0] for result in outputs))
            move = outputs[0][sfen][0]
            self.assertEqual((move.value, move.depth, move.move_count), (30, 30, 3))

    def test_equivalent_sfen_spellings_merge_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.db'
            sfen = cshogi.Board().sfen()
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {sfen}\n'
                              '7g7f none 10 20 2\n'
                              f'sfen {sfen[:-1]}01\n'
                              '7g7f none 15 30 3\n2g2f none 5 10 1\n')
            book = booklib.read_yaneuraou_book(str(source))
            for extension in ('db', 'ybb'):
                with self.subTest(extension=extension):
                    output = root / f'output.{extension}'
                    booklib.write_yaneuraou_book(book, str(output))
                    result = booklib.read_yaneuraou_book(str(output))
                    self.assertEqual(list(result), [sfen])
                    moves = {move.move: move for move in result[sfen]}
                    self.assertEqual(set(moves), {'7g7f', '2g2f'})
                    self.assertEqual((moves['7g7f'].value, moves['7g7f'].depth), (15, 30))
                    if extension == 'db':
                        self.assertEqual(moves['7g7f'].move_count, 5)
                        self.assertEqual(output.read_text().count('\nsfen '), 1)
            self.assertEqual(book[f'{sfen[:-1]}01'][0].move_count, 3)

    def test_changed_sorted_input_preserves_existing_merge_output(self):
        for extension in ('db', 'ybb'):
            with self.subTest(extension=extension), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output = root / 'input.db', root / f'output.{extension}'
                source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n'
                                  '7g7f none 0 10 1\n')
                output.write_bytes(b'previous')
                calls = []
                def fake_sort(src, dst, **kwargs):
                    dst.write_text(source.read_text())
                    calls.append(dst)
                    if len(calls) == 2:
                        calls[0].write_text('# truncated\n')
                with patch.object(merge_largebook, 'run_sort_largebook', side_effect=fake_sort):
                    with self.assertRaisesRegex(ValueError, 'input file changed'):
                        merge_largebook.merge_largebook(str(source), str(source), str(output),
                                                       tmp_dir=str(root), chunk_positions=10, chunk_bytes=1024,
                                                       max_open_runs=2, ignore_book_ply=False, keep_temp=False,
                                                       mode='')
                self.assertEqual(output.read_bytes(), b'previous')

    def test_sorted_input_changed_during_merge_preserves_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'input.db', root / 'output.db'
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n'
                              '7g7f none 0 10 1\n')
            output.write_bytes(b'previous')
            original_merge = merge_largebook.merge_open_readers

            def fake_sort(src, dst, **kwargs):
                dst.write_text(source.read_text())

            def change_during_merge(reader1, reader2, dst):
                with reader1.path.open('a') as stream:
                    stream.write('# changed\n')
                return original_merge(reader1, reader2, dst)

            with patch.object(merge_largebook, 'run_sort_largebook', side_effect=fake_sort), \
                 patch.object(merge_largebook, 'merge_open_readers', side_effect=change_during_merge):
                with self.assertRaisesRegex(ValueError, 'input file changed'):
                    merge_largebook.merge_largebook(str(source), str(source), str(output),
                                                   tmp_dir=str(root), chunk_positions=10, chunk_bytes=1024,
                                                   max_open_runs=2, ignore_book_ply=False, keep_temp=False,
                                                   mode='')
            self.assertEqual(output.read_bytes(), b'previous')

    def test_input_change_during_sort_preserves_existing_output(self):
        for extension in ('db', 'ybb'):
            with self.subTest(extension=extension), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                db, source, output = root / 'input.db', root / f'input.{extension}', root / 'output.db'
                db.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n'
                              '7g7f none 0 10 1\n')
                if extension == 'ybb':
                    booklib.write_ybb_book(booklib.read_yaneuraou_book(str(db)), source)
                output.write_bytes(b'previous')
                original = sort_largebook.flush_run
                def change_input(*args, **kwargs):
                    result = original(*args, **kwargs)
                    with source.open('ab') as file:
                        file.write(b'\n')
                    return result
                with patch.object(sort_largebook, 'flush_run', side_effect=change_input):
                    with self.assertRaisesRegex(ValueError, 'input file changed'):
                        sort_largebook.sort_largebook(str(source), str(output), tmp_dir=str(root),
                                                     chunk_positions=1, chunk_bytes=1024,
                                                     max_open_runs=2, ignore_book_ply=False, keep_temp=False)
                self.assertEqual(output.read_bytes(), b'previous')

    def test_changed_run_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'input.db', root / 'output.db'
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n'
                              '7g7f none 0 10 1\n')
            output.write_bytes(b'previous')
            original = sort_largebook.make_sorted_runs
            def truncate_run(*args, **kwargs):
                runs, stats = original(*args, **kwargs)
                runs[0].write_text('# truncated\n')
                return runs, stats
            with patch.object(sort_largebook, 'make_sorted_runs', side_effect=truncate_run):
                with self.assertRaisesRegex(ValueError, 'input file changed'):
                    sort_largebook.sort_largebook(str(source), str(output), tmp_dir=str(root),
                                                 chunk_positions=10, chunk_bytes=1024,
                                                 max_open_runs=2, ignore_book_ply=False, keep_temp=False)
            self.assertEqual(output.read_bytes(), b'previous')

    def test_unsorted_temporary_book_preserves_existing_sort_output(self):
        for duplicate in (False, True):
            with self.subTest(duplicate=duplicate), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                run, output = root / 'bad-run.db', root / 'output.db'
                board = cshogi.Board()
                first = board.sfen()
                board.push_usi('7g7f')
                second = board.sfen()
                high, low = sorted((first, second), reverse=True)
                if duplicate:
                    low = high
                run.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {high}\n7g7f none 0 10 1\n'
                               f'sfen {low}\n2g2f none 0 10 1\n')
                output.write_bytes(b'previous')
                options = dict(tmp_dir=str(root), chunk_positions=10, chunk_bytes=1024,
                               max_open_runs=2, ignore_book_ply=False, keep_temp=False)
                with patch.object(sort_largebook, 'make_sorted_runs',
                                  return_value=([run], sort_largebook.SortStats())):
                    with self.assertRaisesRegex(ValueError, 'not strictly sorted'):
                        sort_largebook.sort_largebook('unused.db', str(output), **options)
                self.assertEqual(output.read_bytes(), b'previous')

    def test_merge_reader_rejects_unsorted_temporary_book(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = root / 'bad-run.db'
            board = cshogi.Board()
            first = board.sfen()
            board.push_usi('7g7f')
            high, low = sorted((first, board.sfen()), reverse=True)
            run.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {high}\n7g7f none 0 10 1\n'
                           f'sfen {low}\n2g2f none 0 10 1\n')
            reader = merge_largebook.BlockReader(run, None)
            try:
                with self.assertRaisesRegex(ValueError, 'not strictly sorted'):
                    reader.advance()
            finally:
                reader.close()

    def test_merge_readers_close_when_output_fails(self):
        for module in (sort_largebook, merge_largebook):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                closed = []
                def blocks(path):
                    try:
                        yield cshogi.Board().sfen(), [booklib.BookMove('7g7f', 'none', 0, 10, 1)]
                        yield cshogi.Board().sfen(), []
                    finally:
                        closed.append(Path(path).name)
                with patch.object(module, 'read_yaneuraou_book_blocks', side_effect=blocks), \
                     patch.object(module, 'write_yaneuraou_header', side_effect=OSError('disk full')):
                    with self.assertRaisesRegex(OSError, 'disk full'):
                        if module is sort_largebook:
                            module.merge_runs([root / 'first', root / 'second'], str(root / 'out.db'))
                        else:
                            module.merge_sorted_books(root / 'first', root / 'second', str(root / 'out.db'), '')
                self.assertCountEqual(closed, ['first', 'second'])

    def test_first_merge_reader_closes_if_second_reader_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            closed = []
            def blocks(path):
                try:
                    if Path(path).name == 'second':
                        raise OSError('read failed')
                    yield cshogi.Board().sfen(), [booklib.BookMove('7g7f', 'none', 0, 10, 1)]
                finally:
                    closed.append(Path(path).name)
            with patch.object(merge_largebook, 'read_yaneuraou_book_blocks', side_effect=blocks):
                with self.assertRaisesRegex(OSError, 'read failed'):
                    merge_largebook.merge_sorted_books(root / 'first', root / 'second', str(root / 'out.db'), '')
            self.assertCountEqual(closed, ['first', 'second'])

    def test_cleanup_failure_reports_retained_work_without_losing_output(self):
        for action in ('sort', 'merge'):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output = root / 'input.db', root / 'output.db'
                source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n'
                                  '7g7f none 0 10 1\n')
                options = dict(tmp_dir=str(root), chunk_positions=10, chunk_bytes=1024,
                               max_open_runs=2, ignore_book_ply=False, keep_temp=False)
                log = io.StringIO()
                with patch('shutil.rmtree', side_effect=PermissionError('file locked')), \
                     contextlib.redirect_stdout(log):
                    if action == 'sort':
                        sort_largebook.sort_largebook(str(source), str(output), **options)
                    else:
                        merge_largebook.merge_largebook(str(source), str(source), str(output), mode='', **options)
                self.assertIn('warning: failed to remove temporary directory', log.getvalue())
                self.assertIn('file locked', log.getvalue())
                self.assertIn('7g7f', output.read_text())

    def test_invalid_limits_are_rejected_before_creating_work(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            work = root / 'temporary'
            for chunk_positions, chunk_bytes, max_open_runs in ((0, 1024, 2), (1, 0, 2), (1, 1024, 1)):
                options = dict(tmp_dir=str(work), chunk_positions=chunk_positions, chunk_bytes=chunk_bytes,
                               max_open_runs=max_open_runs, ignore_book_ply=False, keep_temp=False)
                with self.subTest(options=options):
                    with self.assertRaises(ValueError):
                        sort_largebook.sort_largebook('missing.db', str(root / 'out.db'), **options)
                    with self.assertRaises(ValueError):
                        merge_largebook.merge_largebook('missing1.db', 'missing2.db', str(root / 'out.db'),
                                                       mode='', **options)
                    self.assertFalse(work.exists())
            for fan_in in (0, 1, -1):
                with self.subTest(fan_in=fan_in):
                    with self.assertRaisesRegex(ValueError, 'max_open_runs'):
                        sort_largebook.merge_runs_bounded([root / 'a', root / 'b'], str(root / 'out.db'),
                                                         root, fan_in)

    def test_multiple_merge_passes_match_in_memory_sort_with_repeated_positions(self):
        rng = random.Random(942)
        board = cshogi.Board()
        positions = []
        for move in ('7g7f', '3c3d', '2g2f', '8c8d', '2f2e'):
            positions.append((board.sfen().rsplit(' ', 1)[0],
                              [cshogi.move_to_usi(m) for m in board.legal_moves][:5]))
            board.push_usi(move)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, small, large = root / 'input.db', root / 'small.db', root / 'large.db'
            for case in range(20):
                lines = ['#YANEURAOU-DB2016 1.00']
                for _ in range(15):
                    base, moves = rng.choice(positions)
                    lines.append(f'sfen {base} {rng.choice([1, 3, 5])}')
                    for _ in range(rng.randrange(4)):
                        lines.append(f'{rng.choice(moves)} none {rng.randrange(-20, 21)} '
                                     f'{rng.randrange(10)} {rng.randrange(1, 8)}')
                source.write_text('\n'.join(lines) + '\n', encoding='utf-8')
                with contextlib.redirect_stdout(io.StringIO()):
                    booklib.write_yaneuraou_book(booklib.read_yaneuraou_book(str(source)), str(small))
                    sort_largebook.sort_largebook(str(source), str(large), tmp_dir=directory,
                        chunk_positions=2, chunk_bytes=1000, max_open_runs=2,
                        ignore_book_ply=False, keep_temp=False)
                self.assertEqual(small.read_bytes(), large.read_bytes(), f'case {case}')

    def test_small_book_writer_keeps_previous_output_on_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / 'output.db'
            output.write_bytes(b'previous')
            book = {cshogi.Board().sfen(): [booklib.BookMove('7g7f', 'none', 0, 1, 1)]}
            with patch.object(booklib, 'write_yaneuraou_book_block', side_effect=OSError('disk full')):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    booklib.write_yaneuraou_db_book(book, str(output))
            self.assertEqual(output.read_bytes(), b'previous')
            self.assertFalse(list(root.glob('.output.db.*.tmp')))

    def test_failed_sort_and_merge_preserve_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'input.db', root / 'output.db'
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n'
                              '7g7f none 0 10 1\n')
            options = dict(tmp_dir=str(root), chunk_positions=10, chunk_bytes=1024,
                           max_open_runs=2, ignore_book_ply=False, keep_temp=False)
            def fail_sort(runs, destination, *args):
                Path(destination).write_bytes(b'partial')
                raise OSError('disk full')
            def fail_merge(first, second, destination, mode, *args):
                Path(destination).write_bytes(b'partial')
                raise OSError('disk full')
            for action in ('sort', 'merge'):
                with self.subTest(action=action):
                    output.write_bytes(b'existing')
                    if action == 'sort':
                        with patch.object(sort_largebook, 'merge_runs_bounded', side_effect=fail_sort):
                            with self.assertRaisesRegex(OSError, 'disk full'):
                                sort_largebook.sort_largebook(str(source), str(output), **options)
                    else:
                        def fake_sort(src, dst, **kwargs):
                            dst.write_text(source.read_text())
                        with patch.object(merge_largebook, 'run_sort_largebook', side_effect=fake_sort), \
                             patch.object(merge_largebook, 'merge_sorted_books', side_effect=fail_merge):
                            with self.assertRaisesRegex(OSError, 'disk full'):
                                merge_largebook.merge_largebook(str(source), str(source), str(output), mode='', **options)
                    self.assertEqual(output.read_bytes(), b'existing')
                    self.assertFalse(list(root.glob('.output.db.*.tmp')))

    def test_tab_separated_moves_keep_values_when_sorting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.db'
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n'
                              '7g7f\t3c3d\t-120\t31\t42\n', encoding='utf-8')
            for script in ('sort.py', 'sort_largebook.py'):
                output = root / (script + '.db')
                result = subprocess.run([sys.executable, str(ROOT / 'makebook' / script), str(source), str(output),
                                         *(['--tmp-dir', str(root)] if script == 'sort_largebook.py' else [])],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('7g7f 3c3d -120 31 42', output.read_text())

    def test_many_runs_merge_in_multiple_passes(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source, small, large = folder / 'input.db', folder / 'small.db', folder / 'large.db'
            board = cshogi.Board()
            lines = ['#YANEURAOU-DB2016 1.00']
            for move in ('7g7f', '3c3d', '2g2f', '8c8d', '2f2e', '8d8e'):
                lines.extend([f'sfen {board.sfen()}', f'{move} none 0 10 1'])
                board.push_usi(move)
            source.write_text('\n'.join(lines) + '\n', encoding='utf-8')
            for script, output, extra in (
                ('sort.py', small, []),
                ('sort_largebook.py', large, ['--chunk-positions', '1', '--max-open-runs', '2',
                                               '--tmp-dir', str(folder)]),
            ):
                result = subprocess.run([sys.executable, str(ROOT / 'makebook' / script),
                                         str(source), str(output), *extra], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(small.read_text(), large.read_text())

    def test_empty_earlier_ply_does_not_hide_later_moves(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "input.db"
            small = folder / "small.db"
            large = folder / "large.db"
            base = cshogi.Board().sfen().rsplit(" ", 1)[0]
            source.write_text(
                f"#YANEURAOU-DB2016 1.00\nsfen {base} 1\n"
                f"sfen {base} 3\n7g7f none 42 10 1\n", encoding="utf-8"
            )
            for script, output, extra in (
                ("sort.py", small, []),
                ("sort_largebook.py", large, ["--chunk-positions", "1", "--tmp-dir", str(folder)]),
            ):
                result = subprocess.run(
                    [sys.executable, str(ROOT / "makebook" / script), str(source), str(output), *extra],
                    capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(small.read_text(), large.read_text())
            self.assertIn("7g7f none 42 10 1", large.read_text())


if __name__ == "__main__":
    unittest.main()
