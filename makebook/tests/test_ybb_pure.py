import random
import io
import struct
from contextlib import redirect_stdout
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import cshogi
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ybb_db_converter_pure as pure
import convert_db_to_ybb as native_to_ybb
import convert_ybb_to_db as native_to_db
import YaneuraOuBookLib as booklib
from YaneuraOuBookLib import read_yaneuraou_book


class PureYbbTests(unittest.TestCase):
    def test_ybb_duplicate_uses_last_record_before_sorting(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / 'book.ybb'
            board = cshogi.Board()
            first = booklib.usi_to_move16(board, '7g7f')
            second = booklib.usi_to_move16(board, '2g2f')
            binary.write_bytes(booklib.YBB_HEADER_STRUCT.pack(booklib.YBB_MAGIC, 1, booklib.YBB_FLAG_MOVE_DEPTH)
                               + booklib.YBB_INDEX_STRUCT.pack(booklib.pack_sfen(board), 0, 1, 3)
                               + booklib.YBB_MOVE_DEPTH_STRUCT.pack(first, -100, 10)
                               + booklib.YBB_MOVE_DEPTH_STRUCT.pack(second, 0, 20)
                               + booklib.YBB_MOVE_DEPTH_STRUCT.pack(first, 100, 30))
            direct = read_yaneuraou_book(str(binary))[board.sfen()]
            with booklib.YbbBookProbe(binary) as probe:
                probed = probe.probe(board.sfen())
            self.assertEqual(direct, probed)
            self.assertEqual([(move.move, move.value, move.depth) for move in direct],
                             [('7g7f', 100, 30), ('2g2f', 0, 20)])
            for converter in (pure.convert_ybb_to_db, native_to_db.convert_ybb_to_db):
                with self.subTest(converter=converter.__module__):
                    output, work = root / f'{converter.__module__}.db', root / converter.__module__
                    work.mkdir()
                    converter(binary, output, work, 10, 1024, 2)
                    self.assertEqual(read_yaneuraou_book(str(output))[board.sfen()], direct)

    def test_ybb_missing_move_counts_stay_absent_when_read_or_converted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / 'book.ybb'
            board = cshogi.Board()
            moves = [booklib.BookMove(cshogi.move_to_usi(move), 'none', 100 - index, 10, index + 1)
                     for index, move in enumerate(list(board.legal_moves)[:12])]
            booklib.write_ybb_book({board.sfen(): moves}, binary)
            direct = read_yaneuraou_book(str(binary))[board.sfen()]
            with booklib.YbbBookProbe(binary) as probe:
                probed = probe.probe(board.sfen())
            self.assertEqual(len(direct), 12)
            self.assertTrue(all(move.move_count == 0 for move in direct))
            self.assertEqual(direct, probed)
            self.assertEqual([move.value for move in direct], sorted((move.value for move in direct), reverse=True))
            for converter in (pure.convert_ybb_to_db, native_to_db.convert_ybb_to_db):
                with self.subTest(converter=converter.__module__):
                    output, work = root / f'{converter.__module__}.db', root / converter.__module__
                    work.mkdir()
                    converter(binary, output, work, 10, 1024, 2)
                    converted = read_yaneuraou_book(str(output))[board.sfen()]
                    self.assertEqual(converted, direct)
                    self.assertTrue(all(move.move_count == 0 for move in converted))

    def test_unsorted_temporary_run_preserves_existing_output(self):
        cases = (
            ('ybb', native_to_ybb.YbbRunWriter, native_to_ybb.write_final_ybb),
            ('ybb', pure.YbbRunWriter, pure.write_final_ybb),
            ('db', native_to_db.DbRunWriter, native_to_db.write_final_db),
            ('db', pure.DbRunWriter, pure.write_final_db),
        )
        for kind, writer, write_final in cases:
            with self.subTest(kind=kind, writer=writer), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                run, output = root / 'input.run', root / f'output.{kind}'
                output.write_bytes(b'previous')
                if kind == 'ybb':
                    with writer(run, 2, 4) as stream:
                        stream.write((b'\x02' * 32, 1, bytes(4)))
                        stream.write((b'\x01' * 32, 1, bytes(4)))
                else:
                    with writer(run, 2) as stream:
                        stream.write((b'z', b'last\n'))
                        stream.write((b'a', b'first\n'))
                with self.assertRaisesRegex(ValueError, 'not sorted'):
                    if kind == 'ybb':
                        write_final([run], output, 0, 4, 0)
                    else:
                        write_final([run], output, 0)
                self.assertEqual(output.read_bytes(), b'previous')
                self.assertEqual(set(root.iterdir()), {run, output})

    def test_duplicate_move_and_unsorted_values_round_trip_in_eval_order(self):
        for to_ybb in (pure.convert_db_to_ybb, native_to_ybb.convert_db_to_ybb):
            for to_db in (pure.convert_ybb_to_db, native_to_db.convert_ybb_to_db):
                with self.subTest(to_ybb=to_ybb.__module__, to_db=to_db.__module__), \
                        tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    source, binary, output = root / 'source.db', root / 'book.ybb', root / 'output.db'
                    work1, work2 = root / 'work1', root / 'work2'
                    work1.mkdir()
                    work2.mkdir()
                    source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n'
                                      '7g7f none 100 10 1\n2g2f none 20 20 1\n'
                                      '7g7f none -30 40 1\n')
                    to_ybb(source, binary, work1, 10, 1024, 2, True)
                    to_db(binary, output, work2, 10, 1024, 2)
                    moves = next(iter(read_yaneuraou_book(str(output)).values()))
                    self.assertEqual([(move.move, move.value, move.depth) for move in moves],
                                     [('2g2f', 20, 20), ('7g7f', -30, 40)])

    def test_cleanup_failure_reports_retained_work_directory(self):
        for cleanup in (pure.cleanup_work_dir, booklib.cleanup_work_dir):
            with self.subTest(cleanup=cleanup.__module__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                work = root / 'work'
                work.mkdir()
                (work / 'large.run').write_bytes(b'data')
                output = io.StringIO()
                with patch('shutil.rmtree', side_effect=PermissionError('file locked')), redirect_stdout(output):
                    cleanup(work, root, True)
                self.assertIn(str(work), output.getvalue())
                self.assertIn('file locked', output.getvalue())
                self.assertTrue((work / 'large.run').exists())

    def test_changed_db_input_preserves_existing_ybb(self):
        for module in (pure, native_to_ybb):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output, work = root / 'input.db', root / 'output.ybb', root / 'work'
                work.mkdir()
                source.write_text(f'# NOE:1\nsfen {cshogi.Board().sfen()}\n7g7f none 1 10 1\n')
                output.write_bytes(b'previous')
                original = module.parse_move_line
                def change_input(line):
                    with source.open('a') as file:
                        file.write('# changed\n')
                    return original(line)
                with patch.object(module, 'parse_move_line', side_effect=change_input):
                    with self.assertRaisesRegex(ValueError, 'input file changed'):
                        module.convert_db_to_ybb(source, output, work, 10, 1024, 2, True)
                self.assertEqual(output.read_bytes(), b'previous')

    def test_changed_ybb_input_preserves_existing_db(self):
        for module in (pure, native_to_db):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output, work = root / 'input.ybb', root / 'output.db', root / 'work'
                work.mkdir()
                packed = pure.pack_sfen_text(cshogi.Board().sfen())
                move = pure.usi_to_move16('7g7f')
                source.write_bytes(pure.YBB_HEADER_STRUCT.pack(pure.YBB_MAGIC, 1, 0)
                                   + pure.YBB_INDEX_STRUCT.pack(packed, 0, 1, 1)
                                   + pure.YBB_MOVE_STRUCT.pack(move, 1))
                output.write_bytes(b'previous')
                original = module.ybb_record_to_db_block
                def change_input(*args):
                    result = original(*args)
                    with source.open('ab') as file:
                        file.write(b'x')
                    return result
                with patch.object(module, 'ybb_record_to_db_block', side_effect=change_input):
                    with self.assertRaisesRegex(ValueError, 'input file changed'):
                        module.convert_ybb_to_db(source, output, work, 10, 1024, 2)
                self.assertEqual(output.read_bytes(), b'previous')

    def test_truncated_ybb_does_not_replace_existing_db(self):
        for converter in (pure.convert_ybb_to_db, native_to_db.convert_ybb_to_db):
            for location in ('index', 'moves'):
                with self.subTest(converter=converter.__module__, location=location), \
                        tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    source, output, work = root / 'input.ybb', root / 'output.db', root / 'work'
                    work.mkdir()
                    output.write_bytes(b'previous')
                    header = pure.YBB_HEADER_STRUCT.pack(pure.YBB_MAGIC, 1, 0)
                    if location == 'index':
                        source.write_bytes(header + bytes(pure.YBB_INDEX_STRUCT.size - 1))
                    else:
                        index = pure.YBB_INDEX_STRUCT.pack(bytes(32), 0, 1, 1)
                        source.write_bytes(header + index + bytes(pure.YBB_MOVE_STRUCT.size - 1))
                    with self.assertRaises(ValueError):
                        converter(source, output, work, 1, 1024, 2)
                    self.assertEqual(output.read_bytes(), b'previous')

    def test_run_header_undercount_preserves_existing_final_output(self):
        cases = (
            ('ybb', native_to_ybb.write_ybb_run, native_to_ybb.write_final_ybb),
            ('ybb', pure.write_ybb_run, pure.write_final_ybb),
            ('db', native_to_db.write_db_run, native_to_db.write_final_db),
            ('db', pure.write_db_run, pure.write_final_db),
        )
        for kind, write_run, write_final in cases:
            with self.subTest(kind=kind, writer=write_run), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                run = root / 'input.run'
                output = root / ('output.ybb' if kind == 'ybb' else 'output.db')
                output.write_bytes(b'previous')
                if kind == 'ybb':
                    write_run([(bytes(32), 1, bytes(4))], run, 4)
                else:
                    write_run([(b'key', b'block')], run)
                with run.open('r+b') as file:
                    file.seek(8)
                    file.write(struct.pack('<Q', 0))
                with self.assertRaisesRegex(ValueError, 'trailing data'):
                    if kind == 'ybb':
                        write_final([run], output, 0, 4, 0)
                    else:
                        write_final([run], output, 0)
                self.assertEqual(output.read_bytes(), b'previous')
                self.assertEqual(set(root.iterdir()), {run, output})

    def test_run_readers_close_files_when_header_is_invalid(self):
        readers = (native_to_ybb.YbbRunReader(Path('unused'), 4),
                   native_to_db.DbRunReader(Path('unused')),
                   pure.YbbRunReader(Path('unused'), 4),
                   pure.DbRunReader(Path('unused')))
        for reader in readers:
            with self.subTest(reader=type(reader)), patch.object(Path, 'open', return_value=io.BytesIO(b'bad')) as opened:
                stream = opened.return_value
                with self.assertRaises((ValueError, struct.error)):
                    with reader:
                        self.fail('invalid header was accepted')
                self.assertTrue(stream.closed)
                self.assertIsNone(reader.file)

    def test_run_writers_close_files_when_header_write_fails(self):
        class FailedWrite(io.BytesIO):
            def write(self, data):
                raise OSError('disk full')
        writers = (native_to_ybb.YbbRunWriter(Path('unused'), 1, 4),
                   native_to_db.DbRunWriter(Path('unused'), 1),
                   pure.YbbRunWriter(Path('unused'), 1, 4),
                   pure.DbRunWriter(Path('unused'), 1))
        for writer in writers:
            with self.subTest(writer=type(writer)), patch.object(Path, 'open', return_value=FailedWrite()) as opened:
                stream = opened.return_value
                with self.assertRaisesRegex(OSError, 'disk full'):
                    with writer:
                        self.fail('failed header write was accepted')
                self.assertTrue(stream.closed)
                self.assertIsNone(writer.file)

    def test_ybb_conversion_rejects_input_output_aliases(self):
        converters = (
            ('to_ybb', pure.convert_db_to_ybb),
            ('to_ybb', native_to_ybb.convert_db_to_ybb),
            ('to_db', pure.convert_ybb_to_db),
            ('to_db', native_to_db.convert_ybb_to_db),
        )
        for direction, converter in converters:
            for kind in ('same', 'hardlink', 'symlink'):
                with self.subTest(direction=direction, converter=converter, kind=kind), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    source = root / 'source.ybb'
                    source.write_bytes(b'original input')
                    output = source if kind == 'same' else root / 'alias.ybb'
                    if kind == 'hardlink':
                        os.link(source, output)
                    elif kind == 'symlink':
                        try:
                            output.symlink_to(source)
                        except OSError as exc:
                            self.skipTest(f'symlinks unavailable: {exc}')
                    with self.assertRaisesRegex(ValueError, 'source and destination must be different'):
                        if direction == 'to_ybb':
                            converter(source, output.with_suffix(''), root, 1, 1024, 2, True)
                        else:
                            converter(source.with_suffix(''), output, root, 1, 1024, 2)
                    self.assertEqual(source.read_bytes(), b'original input')

    def test_conversion_limits_rejected_before_reading_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            missing = root / 'missing'
            for limits, message in (((0, 1024, 2), 'chunk_positions'),
                                    ((1, 0, 2), 'chunk_bytes'),
                                    ((1, 1024, 1), 'max_open_runs'),
                                    ((1, 1024, 0), 'max_open_runs')):
                with self.subTest(limits=limits):
                    for converter in (pure.convert_db_to_ybb, native_to_ybb.convert_db_to_ybb):
                        with self.assertRaisesRegex(ValueError, message):
                            converter(missing, root / 'out.ybb', root, *limits, True)
                    for converter in (pure.convert_ybb_to_db, native_to_db.convert_ybb_to_db):
                        with self.assertRaisesRegex(ValueError, message):
                            converter(missing, root / 'out.db', root, *limits)
            self.assertEqual(list(root.iterdir()), [])

    def test_merge_rejects_invalid_fan_in(self):
        for limit in (0, 1, -1):
            with self.subTest(limit=limit):
                with self.assertRaisesRegex(ValueError, 'max_open_runs'):
                    pure.reduce_ybb_runs([Path('a'), Path('b')], Path('.'), limit, 4, 1)
                with self.assertRaisesRegex(ValueError, 'max_open_runs'):
                    pure.reduce_db_runs([Path('a'), Path('b')], Path('.'), limit, 1)

    def test_writers_preserve_existing_dot_tmp_and_output_on_failure(self):
        writers = (
            lambda out: native_to_ybb.write_final_ybb([], out, 0, 4, 0),
            lambda out: pure.write_final_ybb([], out, 0, 4, 0),
            lambda out: native_to_db.write_final_db([], out, 0),
            lambda out: pure.write_final_db([], out, 0),
            lambda out: booklib.write_ybb_book({}, out),
        )
        for writer in writers:
            with self.subTest(writer=writer), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                output = root / 'result.ybb'
                old_tmp = root / 'result.ybb.tmp'
                output.write_bytes(b'old output')
                old_tmp.write_bytes(b'unrelated data')
                with patch('os.replace', side_effect=PermissionError('locked')):
                    with self.assertRaisesRegex(PermissionError, 'locked'):
                        writer(output)
                self.assertEqual(output.read_bytes(), b'old output')
                self.assertEqual(old_tmp.read_bytes(), b'unrelated data')
                self.assertEqual(set(root.iterdir()), {output, old_tmp})
                writer(output)
                self.assertEqual(old_tmp.read_bytes(), b'unrelated data')

    def test_concurrent_writers_use_distinct_temporary_files(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'result.ybb'
            barrier = threading.Barrier(2)
            real_replace = booklib.os.replace
            used = []
            def synchronized_replace(src, dst):
                used.append(Path(src))
                barrier.wait(timeout=5)
                real_replace(src, dst)
            with patch('os.replace', side_effect=synchronized_replace), ThreadPoolExecutor(max_workers=2) as pool:
                futures = [pool.submit(booklib.write_ybb_book, {}, output) for _ in range(2)]
                for future in futures:
                    future.result(timeout=10)
            self.assertEqual(len(set(used)), 2)
            self.assertTrue(output.is_file())
            self.assertEqual(list(output.parent.glob('.result.ybb.*.tmp')), [])

    def test_positions_with_missing_pieces_match_cshogi(self):
        for sfen in ('4k4/9/9/9/9/9/9/9/4K4 b - 1',
                     '4k4/9/9/9/9/9/9/9/4K4 b 2P2p 1'):
            with self.subTest(sfen=sfen):
                board = cshogi.Board(sfen)
                packed = np.empty(1, dtype=cshogi.PackedSfen)
                board.to_psfen(packed)
                expected = packed[0]['sfen'].tobytes()
                self.assertEqual(pure.pack_sfen_text(sfen), expected)
                self.assertEqual(pure.unpack_sfen_text(expected, 1), sfen)

    def test_sfen_invalid_zero_counts_and_trailing_tokens_are_rejected(self):
        start = cshogi.Board().sfen()
        board, turn, _, ply = start.split()
        for sfen in (f'{board} {turn} 0P {ply}',
                     f'0{board} {turn} - {ply}', f'{start} trailing'):
            with self.subTest(sfen=sfen), self.assertRaises(ValueError):
                pure.pack_sfen_text(sfen)

    def test_duplicate_move_keeps_one_entry_with_latest_value(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source.db'
            source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n'
                              '7g7f none 1 10 1\n2g2f none 20 20 1\n7g7f none 30 40 1\n')
            for module in (pure, native_to_ybb):
                work = root / module.__name__
                work.mkdir()
                output = root / f'{module.__name__}.ybb'
                module.convert_db_to_ybb(source, output, work, 10, 1_000_000, 2, True)
                moves = next(iter(read_yaneuraou_book(str(output)).values()))
                self.assertEqual([(move.move, move.value, move.depth) for move in moves],
                                 [('7g7f', 30, 40), ('2g2f', 20, 20)])

    def test_full_conversion_matches_cshogi_with_multiple_runs(self):
        rng = random.Random(85)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source.db'
            board = cshogi.Board()
            with source.open('w', encoding='utf-8') as out:
                out.write('#YANEURAOU-DB2016 1.00\n')
                for _ in range(60):
                    moves = list(board.legal_moves)
                    if not moves:
                        break
                    out.write(f'sfen {board.sfen()}\n')
                    for move in rng.sample(moves, min(3, len(moves))):
                        out.write(f'{cshogi.move_to_usi(move)} none {rng.randrange(-500, 500)} 20 1\n')
                    board.push(rng.choice(moves))
            work1, work2 = root / 'work1', root / 'work2'
            work1.mkdir()
            work2.mkdir()
            native, python = root / 'native.ybb', root / 'python.ybb'
            args = (7, 1_000_000, 2, True)
            native_to_ybb.convert_db_to_ybb(source, native, work1, *args)
            pure.convert_db_to_ybb(source, python, work2, *args)
            self.assertEqual(native.read_bytes(), python.read_bytes())
            db1, db2 = root / 'native.db', root / 'python.db'
            native_to_db.convert_ybb_to_db(native, db1, work1, 7, 1_000_000, 2)
            pure.convert_ybb_to_db(python, db2, work2, 7, 1_000_000, 2)
            self.assertEqual(db1.read_bytes(), db2.read_bytes())

    def test_duplicate_kings_are_not_silently_discarded(self):
        sfen = '9/9/9/9/4K4/9/9/9/4K4 b - 1'
        with self.assertRaisesRegex(ValueError, 'duplicate king'):
            pure.pack_sfen_text(sfen)

    def test_packed_positions_and_moves_match_cshogi(self):
        rng = random.Random(123)
        board = cshogi.Board()
        packed = np.empty(1, dtype=cshogi.PackedSfen)
        for _ in range(300):
            sfen = board.sfen()
            board.to_psfen(packed)
            expected = packed[0]['sfen'].tobytes()
            self.assertEqual(pure.pack_sfen_text(sfen), expected)
            self.assertEqual(pure.unpack_sfen_text(expected, int(sfen.split()[-1])), sfen)
            moves = list(board.legal_moves)
            if not moves:
                break
            for move in rng.sample(moves, min(8, len(moves))):
                usi = cshogi.move_to_usi(move)
                encoded = int(cshogi.move16_to_psv(cshogi.move16(move)))
                self.assertEqual(pure.usi_to_move16(usi), encoded)
                self.assertEqual(pure.move16_to_usi(encoded), usi)
            board.push(rng.choice(moves))

    def test_missing_king_rejected_without_replacing_conversion_output(self):
        start = cshogi.Board().sfen()
        positions = (start.replace('lnsgkgsnl/', 'lnsg1gsnl/', 1),
                     start.replace('/LNSGKGSNL ', '/LNSG1GSNL ', 1))
        for sfen in positions:
            with self.subTest(sfen=sfen), tempfile.TemporaryDirectory() as directory:
                board = cshogi.Board(sfen)
                with self.assertRaisesRegex(ValueError, 'missing king'):
                    booklib.pack_sfen(board)
                with self.assertRaisesRegex(ValueError, 'missing king'):
                    pure.pack_sfen_text(sfen)
                root = Path(directory)
                source = root / 'input.db'
                source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {sfen}\nnone none 0 0\n')
                for module in (pure, native_to_ybb):
                    output = root / f'{module.__name__}.ybb'
                    output.write_bytes(b'previous')
                    work = root / f'{module.__name__}-work'
                    work.mkdir()
                    with self.assertRaisesRegex(ValueError, 'missing king'):
                        module.convert_db_to_ybb(source, output, work, 10, 1024, 2, True)
                    self.assertEqual(output.read_bytes(), b'previous')

        packed = bytearray(booklib.pack_sfen(cshogi.Board()))
        packed[1] = (packed[1] & 0x80) | 127
        with self.assertRaisesRegex(ValueError, 'missing king'):
            booklib.board_from_packed_sfen(bytes(packed))
        with self.assertRaisesRegex(ValueError, 'missing king'):
            pure.unpack_sfen_text(bytes(packed), 1)

    def test_ybb_overlapping_kings_are_rejected_without_replacing_db(self):
        packed = bytearray(booklib.pack_sfen(cshogi.Board()))
        header = packed[0] | (packed[1] << 8)
        black_king = (header >> 1) & 0x7f
        packed[1] = (packed[1] & 0x80) | black_king
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.ybb'
            source.write_bytes(booklib.YBB_HEADER_STRUCT.pack(booklib.YBB_MAGIC, 1, booklib.YBB_FLAG_MOVE_DEPTH)
                               + booklib.YBB_INDEX_STRUCT.pack(bytes(packed), 0, 1, 1)
                               + booklib.YBB_MOVE_DEPTH_STRUCT.pack(0, 10, 1))
            with self.assertRaisesRegex(ValueError, 'both kings'):
                list(booklib.read_yaneuraou_book_blocks(str(source)))
            with booklib.open_book_probe(source) as probe:
                with self.assertRaisesRegex(ValueError, 'both kings'):
                    probe.probe(cshogi.Board().sfen())
            for module in (pure, native_to_db):
                with self.subTest(converter=module.__name__):
                    output = root / f'{module.__name__}.db'
                    output.write_bytes(b'previous')
                    work = root / f'{module.__name__}-work'
                    work.mkdir()
                    with self.assertRaisesRegex(ValueError, 'both kings'):
                        module.convert_ybb_to_db(source, output, work, 10, 1024, 2)
                    self.assertEqual(output.read_bytes(), b'previous')

    def test_malformed_ybb_move_is_rejected_before_decoding(self):
        invalid_moves = (0x4000, 0x4000 | (8 << 7), 0xc000 | (1 << 7), 127, 81 << 7)
        for invalid_move in invalid_moves:
            with self.subTest(move=invalid_move), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / 'input.ybb'
                source.write_bytes(booklib.YBB_HEADER_STRUCT.pack(booklib.YBB_MAGIC, 1, booklib.YBB_FLAG_MOVE_DEPTH)
                                   + booklib.YBB_INDEX_STRUCT.pack(booklib.pack_sfen(cshogi.Board()), 0, 1, 1)
                                   + booklib.YBB_MOVE_DEPTH_STRUCT.pack(invalid_move, 10, 1))
                with self.assertRaises(ValueError):
                    list(booklib.read_yaneuraou_book_blocks(str(source)))
                with booklib.open_book_probe(source) as probe:
                    with self.assertRaises(ValueError):
                        probe.probe(cshogi.Board().sfen())
                for module in (pure, native_to_db):
                    output = root / f'{module.__name__}.db'
                    output.write_bytes(b'previous')
                    work = root / f'{module.__name__}-work'
                    work.mkdir()
                    with self.assertRaises(ValueError):
                        module.convert_ybb_to_db(source, output, work, 10, 1024, 2)
                    self.assertEqual(output.read_bytes(), b'previous')

    def test_same_square_ybb_move_is_rejected_without_replacing_db(self):
        square = pure.square_from_usi('7g')
        invalid_move = square | (square << 7)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input.ybb'
            source.write_bytes(booklib.YBB_HEADER_STRUCT.pack(booklib.YBB_MAGIC, 1, booklib.YBB_FLAG_MOVE_DEPTH)
                               + booklib.YBB_INDEX_STRUCT.pack(booklib.pack_sfen(cshogi.Board()), 0, 1, 1)
                               + booklib.YBB_MOVE_DEPTH_STRUCT.pack(invalid_move, 10, 1))
            with self.assertRaisesRegex(ValueError, 'invalid same-square ybb move'):
                list(booklib.read_yaneuraou_book_blocks(str(source)))
            with booklib.open_book_probe(source) as probe:
                with self.assertRaisesRegex(ValueError, 'invalid same-square ybb move'):
                    probe.probe(cshogi.Board().sfen())
            for module in (pure, native_to_db):
                with self.subTest(converter=module.__name__):
                    output = root / f'{module.__name__}.db'
                    output.write_bytes(b'previous')
                    work = root / f'{module.__name__}-work'
                    work.mkdir()
                    with self.assertRaisesRegex(ValueError, 'invalid same-square ybb move'):
                        module.convert_ybb_to_db(source, output, work, 10, 1024, 2)
                    self.assertEqual(output.read_bytes(), b'previous')

    def test_same_square_moves_are_rejected_without_replacing_ybb(self):
        for move in ('7g7g', '1a1a', '2a2a+'):
            with self.subTest(move=move), tempfile.TemporaryDirectory() as directory:
                with self.assertRaisesRegex(ValueError, 'invalid usi move'):
                    pure.usi_to_move16(move)
                root = Path(directory)
                source = root / 'input.db'
                source.write_text(f'#YANEURAOU-DB2016 1.00\nsfen {cshogi.Board().sfen()}\n'
                                  f'{move} none 10 1 1\n')
                for module in (pure, native_to_ybb):
                    with self.subTest(converter=module.__name__):
                        output = root / f'{module.__name__}.ybb'
                        output.write_bytes(b'previous')
                        work = root / f'{module.__name__}-work'
                        work.mkdir()
                        with self.assertRaises(ValueError):
                            module.convert_db_to_ybb(source, output, work, 10, 1024, 2, True)
                        self.assertEqual(output.read_bytes(), b'previous')

    def test_drop_with_trailing_characters_is_invalid(self):
        for move in ('P*5e+', 'P*5efoo'):
            with self.subTest(move=move), self.assertRaises(ValueError):
                pure.usi_to_move16(move)


if __name__ == '__main__':
    unittest.main()
import os
