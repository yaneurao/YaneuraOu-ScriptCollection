import importlib.util
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from threading import Event, Thread
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('bookminer_unsolved_test', ROOT / 'BookMiner.py')
miner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = miner
spec.loader.exec_module(miner)


class PetaUnsolvedTests(unittest.TestCase):

    def test_missing_peta_moves_do_not_hide_pv_or_normal_cutoff(self):
        peta, normal = miner.Book(), miner.Book()
        root = miner.SFEN_START
        normal.body[root] = miner.PositionInfo([miner.MoveInfo('7g7f', 500, 0)], 1)
        missing = miner.PositionInfo([miner.MoveInfo('none', 1000, 10)], 1)
        self.assertTrue(miner.unsolved_normal_cut_by_eval_limit(root, missing, 400, normal))
        missing.moveinfos.append(miner.MoveInfo('7g7f', 0, 0))
        self.assertTrue(miner.unsolved_normal_cut_by_eval_limit(root, missing, 400, normal))
        missing.moveinfos[-1].depth = 1
        self.assertFalse(miner.unsolved_normal_cut_by_eval_limit(root, missing, 400, normal))
        with patch.object(miner, 'peta_book', peta):
            peta.body[root] = miner.PositionInfo([miner.MoveInfo('none', 1000, 10)], 1)
            self.assertEqual(miner.peta_pv_leaf_position_cmd('startpos', miner.SFEN_START_PLY1, None, 200),
                             'startpos')
            self.assertIsNone(miner.peta_pv_leaf_position_cmd('startpos', miner.SFEN_START_PLY1, 'none', 200))
            peta.body[root].moveinfos.append(miner.MoveInfo('7g7f', 0, 0))
            self.assertEqual(miner.peta_pv_leaf_position_cmd('startpos', miner.SFEN_START_PLY1, None, 200),
                             'startpos moves 7g7f')

    def test_unsolved_game_uses_playable_peta_move_behind_none(self):
        peta = miner.Book()
        peta.body[miner.SFEN_START] = miner.PositionInfo([miner.MoveInfo('none', 1000, 0)], 1)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos\n')
            miner.peta_unsolved((1,), eval_limit=400, normal_book=miner.Book())
            output = root / 'think_sfens.txt'
            self.assertTrue(output.read_text().startswith('startpos,'))
            peta.body[miner.flipped_sfen(miner.SFEN_START)] = miner.PositionInfo([
                miner.MoveInfo(miner.flipped_move('7g7f'), 0, 0)], 1)
            miner.peta_unsolved((1,), eval_limit=400, normal_book=miner.Book())
            self.assertIn('startpos moves 7g7f', output.read_text())

    def test_bfs_ply_updates_distinct_flipped_position_and_marks_book_dirty(self):
        root = '9/4k4/9/9/9/9/9/9/4K4 b - 1'
        board = miner.cshogi.Board(root)
        book = miner.Book()
        for move in ('5i4h', '5b5a', '4h5h', '5a4a'):
            last = miner.trim_sfen(board.sfen())
            book.body[last] = miner.PositionInfo([miner.MoveInfo(move, 0, 1)], 99)
            board.push_usi(move)
        book.mark_clean('saved.db')
        with patch.object(miner, 'SFEN_START', miner.trim_sfen(root)):
            miner.bfs_for_ply(book)
        self.assertEqual(book.body[last].ply, 4)
        self.assertIsNone(book.clean_source())

    def test_bfs_ply_accepts_book_without_start_position(self):
        miner.bfs_for_ply(miner.Book())

    def test_bfs_ply_keeps_clean_book_when_ply_does_not_change(self):
        book = miner.Book()
        book.body[miner.SFEN_START] = miner.PositionInfo([miner.MoveInfo('7g7f', 0, 1)], 1)
        book.mark_clean('saved.db')
        miner.bfs_for_ply(book)
        self.assertEqual(book.clean_source(), 'saved.db')

    def test_pv_continues_through_distinct_flipped_position(self):
        root = '4k4/9/9/9/9/9/9/9/4K4 w - 1'
        board = miner.cshogi.Board(root)
        book = miner.Book()
        moves = ('5a5b', '5i4h', '5b5a', '4h5h', '5a4a')
        for move in moves:
            book.body[miner.trim_sfen(board.sfen())] = miner.PositionInfo([miner.MoveInfo(move, 0, 1)], 1)
            board.push_usi(move)
        with patch.object(miner, 'peta_book', book):
            leaf = miner.peta_pv_leaf_position_cmd('sfen ' + root, root, moves[0], 200, 20)
        self.assertIsNotNone(leaf)
        self.assertTrue(leaf.endswith(' '.join(moves)))

    def test_enqueue_uses_normal_book_eval_even_when_peta_score_is_lower(self):
        peta, normal = miner.Book(), miner.Book()
        peta.body[miner.SFEN_START] = miner.PositionInfo([miner.MoveInfo('7g7f', 0, 0)], 1)
        normal.body[miner.SFEN_START] = miner.PositionInfo([miner.MoveInfo('7g7f', 500, 20)], 1)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos\n')
            miner.peta_unsolved((10, 8, 6, 4), book_extend_ply=1, eval_limit=400, normal_book=normal)
            line = (root / 'think_sfens.txt').read_text().strip()
            self.assertEqual(line, '')
            task = miner.Task(miner.SFEN_START, 1, 400, 'startpos moves 7g7f', max_book_ply=200, book_extend_ply=1)
            manager = object.__new__(miner.EngineManager)
            manager.book_miner_settings = miner.BookMinerSettings()
            manager.global_settings = SimpleNamespace(from_gui=False)
            manager.put_branch_task = Mock()
            engine = Mock()
            engine.thread_settings = SimpleNamespace(thread_id=0)
            engine.last_go_searched_nodes = 100
            self.assertEqual(manager.start_thinking_position(normal, engine, task), miner.TASK_RESULT_DONE)
            engine.go.assert_not_called()

    def test_max_book_ply_does_not_parse_later_invalid_game_moves(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', miner.Book()), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos moves 7g7f 7g7f\n')
            miner.peta_unsolved((10, 8, 6, 4), max_book_ply=2, eval_limit=400)
            self.assertEqual((root / 'think_sfens.txt').read_text().split(',', 1)[0], 'startpos')


    def test_eval_cutoff_does_not_parse_later_invalid_game_moves(self):
        peta = miner.Book()
        peta.body[miner.SFEN_START] = miner.PositionInfo([miner.MoveInfo('7g7f', 500, 0)], 1)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos moves 7g7f 7g7f\n')
            miner.peta_unsolved((10, 8, 6, 4), eval_limit=400, normal_book=peta)
            self.assertEqual((root / 'think_sfens.txt').read_text(), '')

    def test_game_move_below_rank_threshold_enqueues_missing_game_positions(self):
        book = miner.Book()
        moves = ['7g7f', '2g2f', '6g6f', '1g1f', '3g3f', '4g4f', '9g9f']
        book.body[miner.SFEN_START] = miner.PositionInfo([
            miner.MoveInfo(move, 100 - index, 10 if index < 4 else 0)
            for index, move in enumerate(moves)], 1)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', book), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos moves 9g9f 9c9d\n')
            miner.peta_unsolved((10, 8, 6, 4), book_extend_ply=20, eval_limit=400)
            lines = (root / 'think_sfens.txt').read_text().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertTrue(lines[0].startswith('startpos moves 9g9f,'))
            self.assertTrue(lines[1].startswith('startpos moves 9g9f 9c9d,'))
            self.assertTrue(all('book_extend_ply=20' in line for line in lines))

    def test_seventh_game_move_is_used_even_when_child_is_in_peta(self):
        book = miner.Book()
        normal = miner.Book()
        moves = ['7g7f', '2g2f', '6g6f', '1g1f', '3g3f', '4g4f', '9g9f']
        book.body[miner.SFEN_START] = miner.PositionInfo([
            miner.MoveInfo(move, 100 - index, 10 if index < 4 else 0)
            for index, move in enumerate(moves)], 1)
        board = miner.cshogi.Board()
        board.push_usi('9g9f')
        book.body[miner.trim_sfen_ply(board.sfen())[0]] = miner.PositionInfo([miner.MoveInfo('9c9d', 30, 0)], 2)
        normal.body[miner.trim_sfen_ply(board.sfen())[0]] = miner.PositionInfo([miner.MoveInfo('9c9d', 30, 0)], 2)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', book), \
             patch.object(miner, 'BOOK_DIR', directory):
            (Path(directory) / 'think_unsolved_sfens.txt').write_text('startpos moves 9g9f\n')
            miner.peta_unsolved((10, 8, 6, 4), eval_limit=400, normal_book=normal)
            lines = (Path(directory) / 'think_sfens.txt').read_text().splitlines()
            self.assertTrue(any(line.startswith('startpos moves 9g9f 9c9d,') for line in lines), lines)
            normal.body[miner.trim_sfen_ply(board.sfen())[0]].moveinfos[0].eval = 401
            miner.peta_unsolved((10, 8, 6, 4), eval_limit=400, normal_book=normal)
            self.assertEqual((Path(directory) / 'think_sfens.txt').read_text(), '')
            normal.body[miner.trim_sfen_ply(board.sfen())[0]].moveinfos[0].eval = 400
            miner.peta_unsolved((10, 8, 6, 4), eval_limit=400, normal_book=normal)
            self.assertIn('startpos moves 9g9f 9c9d,', (Path(directory) / 'think_sfens.txt').read_text())

    def test_shallow_best_pv_enqueues_first_unsearched_position(self):
        peta = miner.Book()
        normal = miner.Book()
        board = miner.cshogi.Board()
        pv_moves = ['7g7f', '3c3d', '2g2f', '8c8d']
        for index, move in enumerate(pv_moves):
            sfen, ply = miner.trim_sfen_ply(board.sfen())
            peta.body[sfen] = miner.PositionInfo([miner.MoveInfo(move, 20, max(0, 2 - index))], ply)
            normal.body[sfen] = miner.PositionInfo([miner.MoveInfo(move, 20, 20)], ply)
            board.push_usi(move)
        target_sfen = miner.trim_sfen(board.sfen())
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos\n')
            miner.peta_unsolved((10, 8, 6, 4), book_extend_ply=1, eval_limit=400)
            line = (root / 'think_sfens.txt').read_text().strip()
            self.assertTrue(line.startswith('startpos moves 7g7f 3c3d 2g2f 8c8d,'), line)
            manager = object.__new__(miner.EngineManager)
            manager.book_miner_settings = miner.BookMinerSettings()
            manager.global_settings = SimpleNamespace(from_gui=False)
            manager.put_branch_task = Mock()
            engine = Mock()
            engine.thread_settings = SimpleNamespace(thread_id=0)
            engine.last_go_searched_nodes = 100
            legal = miner.cshogi.move_to_usi(next(iter(board.legal_moves)))
            engine.go.return_value = [miner.MoveInfo(legal, 0)]
            task = miner.Task(miner.SFEN_START, 1, 400, line.split(',', 1)[0],
                              max_book_ply=200, book_extend_ply=1)
            self.assertEqual(manager.start_thinking_position(normal, engine, task), miner.TASK_RESULT_DONE)
            self.assertEqual(engine.go.call_count, 1)
            self.assertIn(target_sfen, normal.body)

    def test_depth_zero_pv_continues_through_flipped_positions_and_respects_limits(self):
        book = miner.Book()
        normal = miner.Book()
        board = miner.cshogi.Board()
        board.push_usi('7g7f')
        child = miner.trim_sfen(board.sfen())
        book.body[miner.flipped_sfen(child)] = miner.PositionInfo([
            miner.MoveInfo(miner.flipped_move('3c3d'), 400, 0)], 2)
        normal.body[child] = miner.PositionInfo([miner.MoveInfo('3c3d', 400, 0)], 2)
        with patch.object(miner, 'peta_book', book):
            args = ('startpos', miner.SFEN_START_PLY1, '7g7f', 200)
            self.assertEqual(miner.peta_pv_leaf_position_cmd(*args, 2, 400, normal),
                             'startpos moves 7g7f 3c3d')
            self.assertIsNone(miner.peta_pv_leaf_position_cmd(*args, 1, 400, normal))
            normal.body[child].moveinfos[0].eval = 401
            self.assertIsNone(miner.peta_pv_leaf_position_cmd(*args, 2, 400, normal))

    def test_duplicate_move_does_not_occupy_multiple_ranks(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            source = root / 'peta.db'
            source.write_text('#YANEURAOU-DB2016 1.00\n'
                              f'sfen {miner.SFEN_START} 1\n'
                              '7g7f none 100 0\n2g2f none 30 0\n7g7f none 20 3\n')
            (root / 'think_unsolved_sfens.txt').write_text('startpos\n')
            peta = miner.Book()
            miner.read_regular_book_fast(peta, str(source), 'test')
            with patch.object(miner, 'peta_book', peta):
                miner.peta_unsolved((1, 0), eval_limit=400)
            output = (root / 'think_sfens.txt').read_text()
            self.assertIn('startpos moves 2g2f', output)
            self.assertNotIn('startpos moves 7g7f', output)

    def test_unsorted_peta_file_uses_evaluation_order_for_depths(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            source = root / 'peta.db'
            source.write_text('#YANEURAOU-DB2016 1.00\n'
                              f'sfen {miner.SFEN_START} 1\n'
                              '7g7f none 10 0\n2g2f none 100 1\n')
            (root / 'think_unsolved_sfens.txt').write_text('startpos\n')
            peta = miner.Book()
            miner.read_regular_book_fast(peta, str(source), 'test')
            with patch.object(miner, 'peta_book', peta):
                miner.peta_unsolved((1, 0), eval_limit=400)
            self.assertEqual((root / 'think_sfens.txt').read_text(), '')

    def test_eval_limit_applies_only_to_depth_zero_best(self):
        book = miner.Book()
        board = miner.cshogi.Board()
        book.body[miner.SFEN_START] = miner.PositionInfo([
            miner.MoveInfo('7g7f', 501, 1), miner.MoveInfo('2g2f', 0, 0)], 1)
        board.push_usi('7g7f')
        book.body[miner.trim_sfen_ply(board.sfen())[0]] = miner.PositionInfo([
            miner.MoveInfo('3c3d', -401, 0)], 2)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', book), \
             patch.object(miner, 'BOOK_DIR', directory):
            (Path(directory) / 'think_unsolved_sfens.txt').write_text('startpos moves 7g7f 3c3d\n')
            miner.peta_unsolved((2, 1), eval_limit=400, normal_book=book)
            output = (Path(directory) / 'think_sfens.txt').read_text()
            # 棋譜上はdepthに関係なく通常DBの評価値で止まる。
            self.assertEqual(output, '')
            # PV上はdepth 0でのみ同じ判定を行う。
            self.assertFalse(miner.unsolved_normal_cut_by_eval_limit(
                miner.SFEN_START, book.body[miner.SFEN_START], 400, book))
            child = miner.trim_sfen_ply(board.sfen())[0]
            self.assertTrue(miner.unsolved_normal_cut_by_eval_limit(child, book.body[child], 400, book))

    def test_rank_thresholds_and_eval_cutoff(self):
        book = miner.Book()
        root = miner.cshogi.Board()
        book.body[miner.SFEN_START] = miner.PositionInfo([
            miner.MoveInfo('7g7f', 100, 9), miner.MoveInfo('2g2f', 90, 8),
            miner.MoveInfo('6g6f', 80, 5), miner.MoveInfo('1g1f', 70, 4)], 1)
        root.push_usi('7g7f')
        child = miner.trim_sfen_ply(root.sfen())[0]
        book.body[child] = miner.PositionInfo([miner.MoveInfo('3c3d', 401, 0)], 2)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', book), \
             patch.object(miner, 'BOOK_DIR', directory):
            (Path(directory) / 'think_unsolved_sfens.txt').write_text('# 棋譜\nstartpos moves 7g7f 3c3d\n', encoding='utf-8-sig')
            miner.peta_unsolved((10, 8, 6, 4), eval_limit=400, normal_book=book)
            text = (Path(directory) / 'think_sfens.txt').read_text()
            self.assertIn('startpos moves 6g6f', text)
            self.assertNotIn('startpos moves 7g7f', text)
            self.assertNotIn('startpos moves 2g2f', text)
            self.assertNotIn('startpos moves 1g1f', text)
            book.body[child].moveinfos[0].eval = 400
            miner.peta_unsolved((10, 8, 6, 4), eval_limit=400, normal_book=book)
            text = (Path(directory) / 'think_sfens.txt').read_text()
            self.assertIn('startpos moves 7g7f', text)
            self.assertIn('startpos moves 7g7f 3c3d', text)

    def test_normal_book_never_extends_peta_pv(self):
        peta, normal = miner.Book(), miner.Book()
        board = miner.cshogi.Board()
        peta.body[miner.SFEN_START] = miner.PositionInfo([miner.MoveInfo('7g7f', 500, 0)], 1)
        for move in ('7g7f', '3c3d', '2g2f'):
            sfen, ply = miner.trim_sfen_ply(board.sfen())
            normal.body[sfen] = miner.PositionInfo([miner.MoveInfo(move, 0, 99)], ply)
            board.push_usi(move)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos\n')
            miner.peta_unsolved((1,), eval_limit=400, normal_book=normal)
            self.assertTrue((root / 'think_sfens.txt').read_text().startswith('startpos moves 7g7f,'))
            normal.body[miner.SFEN_START].moveinfos[0].eval = 401
            miner.peta_unsolved((1,), eval_limit=400, normal_book=normal)
            self.assertEqual((root / 'think_sfens.txt').read_text(), '')

    def test_resume_precheck_ignores_search_beyond_previous_repetition(self):
        manager = object.__new__(miner.EngineManager)
        book = miner.Book()
        board = miner.cshogi.Board()
        root_sfen = miner.trim_sfen(board.sfen())
        board.push_usi('5i5h')
        command = f'sfen {board.sfen()} moves 5a5b 5h5i 5b5a 2g2f'
        after = miner.cshogi.Board()
        after.push_usi('2g2f')
        book.searching_sfens.add(miner.trim_sfen(after.sfen()))
        self.assertTrue(manager.position_command_hits_searching_sfen(book, command, 200))
        self.assertFalse(manager.position_command_hits_searching_sfen(book, command, 200, {root_sfen}))

    def test_unsolved_candidates_remain_reachable_after_game_repetition(self):
        peta = miner.Book()
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text(
                'startpos moves 5i5h 5a5b 5h5i 5b5a 2g2f\n')
            miner.peta_unsolved((10,), book_extend_ply=1, eval_limit=400, normal_book=miner.Book())
            outputs = (root / 'think_sfens.txt').read_text().splitlines()
            target = miner.cshogi.Board()
            target.push_usi('2g2f')
            target_sfen = miner.trim_sfen(target.sfen())
            matching = [miner.parse_position_command_entry(line).position_cmd for line in outputs
                        if miner.trim_sfen(miner.decode_position_string(line.split(',', 1)[0])) == target_sfen]
            self.assertTrue(matching, outputs)
            for command in matching:
                seen = set()
                for _, sfen in miner.iter_position_prefixes(command):
                    key = miner.trim_sfen(sfen)
                    self.assertNotIn(key, seen, command)
                    seen.add(key)
            normal = miner.Book()
            manager = object.__new__(miner.EngineManager)
            manager.book_miner_settings = miner.BookMinerSettings()
            manager.global_settings = SimpleNamespace(from_gui=False)
            manager.put_branch_task = Mock()
            engine = Mock()
            engine.thread_settings = SimpleNamespace(thread_id=0)
            engine.last_go_searched_nodes = 100
            def search(sfen, ratio, ply):
                search_board = miner.cshogi.Board(sfen + ' ' + str(ply))
                return [miner.MoveInfo(miner.cshogi.move_to_usi(next(iter(search_board.legal_moves))), 0)]
            engine.go.side_effect = search
            task = miner.Task(miner.SFEN_START, 1, 400, matching[0], max_book_ply=200, book_extend_ply=1)
            self.assertEqual(manager.start_thinking_position(normal, engine, task), miner.TASK_RESULT_DONE)
            self.assertIn(target_sfen, normal.body)

    def test_extension_stops_when_it_revisits_game_path(self):
        normal = miner.Book()
        board = miner.cshogi.Board()
        for move, best in (('5i5h', '2g2f'), ('5a5b', '5a5b'), ('5h5i', '5h5i')):
            key, ply = miner.trim_sfen_ply(board.sfen())
            normal.body[key] = miner.PositionInfo([miner.MoveInfo(best, 0, 0)], ply)
            board.push_usi(move)
        key, ply = miner.trim_sfen_ply(board.sfen())
        normal.body[miner.flipped_sfen(key)] = miner.PositionInfo(
            [miner.MoveInfo(miner.flipped_move('5b5a'), 0, 0)], ply)
        manager = object.__new__(miner.EngineManager)
        manager.book_miner_settings = miner.BookMinerSettings()
        manager.global_settings = SimpleNamespace(from_gui=False)
        manager.put_branch_task = Mock()
        engine = Mock()
        engine.thread_settings = SimpleNamespace(thread_id=0)
        engine.last_go_searched_nodes = 100
        engine.go.return_value = [miner.MoveInfo('3c3d', 0)]
        task = miner.Task(miner.SFEN_START, 1, 400, 'startpos moves 5i5h 5a5b 5h5i',
                          max_book_ply=200, book_extend_ply=3)
        original_think = manager.think_sfen_once
        def deferred_once(book, active_engine, current_sfen, ply, last_ply, visited, max_ply):
            manager.think_sfen_once = original_think
            return None, current_sfen, last_ply, miner.TASK_RESULT_DEFERRED, False
        manager.think_sfen_once = deferred_once
        self.assertEqual(manager.start_thinking_position(normal, engine, task), miner.TASK_RESULT_DEFERRED)
        self.assertIsNotNone(task.resume)
        self.assertIn(miner.SFEN_START, task.resume.path_visited)
        self.assertEqual(manager.start_thinking_position(normal, engine, task), miner.TASK_RESULT_DONE)
        engine.go.assert_not_called()

    def test_extension_does_not_treat_flipped_position_as_repetition(self):
        board = miner.cshogi.Board()
        board.push_usi('7g7f')
        original = miner.trim_sfen(board.sfen())
        flipped = miner.flipped_sfen(original)
        self.assertNotEqual(original, flipped)
        manager = object.__new__(miner.EngineManager)
        manager.book_miner_settings = miner.BookMinerSettings()
        manager.global_settings = SimpleNamespace(from_gui=False)
        manager.put_branch_task = Mock()
        engine = Mock()
        engine.thread_settings = SimpleNamespace(thread_id=0)
        engine.last_go_searched_nodes = 100
        flipped_board = miner.cshogi.Board(flipped + ' 2')
        engine.go.return_value = [miner.MoveInfo(miner.cshogi.move_to_usi(next(iter(flipped_board.legal_moves))), 0)]
        task = miner.Task(flipped, 2, 400, max_book_ply=200, book_extend_ply=1)
        task.resume = miner.TaskResume(True, f'sfen {flipped} 2', 1, 0, miner.PLY_MIN, 0, set(), {original})
        self.assertEqual(manager.start_thinking(miner.Book(), engine, task), miner.TASK_RESULT_DONE)
        engine.go.assert_called_once()

    def test_extension_continues_through_distinct_flipped_book_position(self):
        root = '4k4/9/9/9/9/9/9/9/4K4 w - 1'
        board = miner.cshogi.Board(root)
        book = miner.Book()
        for move in ('5a5b', '5i4h', '5b5a', '4h5h', '5a4a', '5h4h'):
            last_sfen = miner.trim_sfen(board.sfen())
            book.body[last_sfen] = miner.PositionInfo([miner.MoveInfo(move, 0, 1)], 20)
            board.push_usi(move)
        manager = object.__new__(miner.EngineManager)
        manager.book_miner_settings = miner.BookMinerSettings()
        manager.global_settings = SimpleNamespace(from_gui=False)
        manager.put_branch_task = Mock()
        engine = Mock()
        engine.thread_settings = SimpleNamespace(thread_id=0)
        task = miner.Task(miner.trim_sfen(root), 1, 400, max_book_ply=200, book_extend_ply=6)
        self.assertEqual(manager.start_thinking(book, engine, task), miner.TASK_RESULT_DONE)
        self.assertEqual(book.body[last_sfen].ply, 6)
        engine.go.assert_not_called()

    def test_progress_reports_lines_and_prefixes(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', miner.Book()), \
             patch.object(miner, 'BOOK_DIR', directory), patch.object(miner, 'print') as log, \
             patch.object(miner, 'PETA_UNSOLVED_PROGRESS_INTERVAL', 0):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos\nstartpos moves 7g7f\n')
            miner.peta_unsolved((1,), eval_limit=400)
            messages = [str(call.args[0]) for call in log.call_args_list if call.args]
            self.assertTrue(any('[PetaUnsolvedProgress]' in line and 'lines=2' in line
                                and 'prefixes=' in line for line in messages), messages)

    def test_pv_cycle_terminates_and_can_be_cancelled(self):
        peta = miner.Book()
        board = miner.cshogi.Board()
        for move in ('5i5h', '5a5b', '5h5i', '5b5a'):
            key, ply = miner.trim_sfen_ply(board.sfen())
            peta.body[key] = miner.PositionInfo([miner.MoveInfo(move, 0, 1)], ply)
            board.push_usi(move)
        steps = []
        with patch.object(miner, 'peta_book', peta):
            self.assertIsNone(miner.peta_pv_leaf_position_cmd(
                'startpos', miner.SFEN_START_PLY1, '5i5h', 200, 99999, progress=steps.append))
            self.assertLessEqual(len(steps), 5)
            cancel = Event()
            def stop_in_pv(step):
                if step >= 2:
                    cancel.set()
            with self.assertRaises(miner.PetaNextCancelled):
                miner.peta_pv_leaf_position_cmd('startpos', miner.SFEN_START_PLY1, '5i5h',
                                               200, 99999, cancel=cancel, progress=stop_in_pv)

    def test_cancel_during_output_preserves_previous_file(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', miner.Book()), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos\n')
            output = root / 'think_sfens.txt'
            output.write_text('previous\n')
            cancel = Event()
            original = miner.format_position_command_entry
            def cancel_during_write(entry):
                cancel.set()
                return original(entry)
            with patch.object(miner, 'format_position_command_entry', side_effect=cancel_during_write):
                with self.assertRaises(miner.PetaNextCancelled):
                    miner.peta_unsolved((1,), cancel=cancel)
            self.assertEqual(output.read_text(), 'previous\n')

    def test_cancel_during_output_close_preserves_previous_file(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', miner.Book()), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos\n')
            output = root / 'think_sfens.txt'
            output.write_text('previous\n')
            cancel = Event()
            original = miner.tempfile.NamedTemporaryFile

            class CancelOnClose:
                def __init__(self, *args, **kwargs):
                    self.file = original(*args, **kwargs)
                def __enter__(self):
                    return self.file.__enter__()
                def __exit__(self, *args):
                    result = self.file.__exit__(*args)
                    cancel.set()
                    return result

            with patch.object(miner.tempfile, 'NamedTemporaryFile', CancelOnClose):
                with self.assertRaises(miner.PetaNextCancelled):
                    miner.peta_unsolved((1,), cancel=cancel)
            self.assertEqual(output.read_text(), 'previous\n')
            self.assertEqual({path.name for path in root.iterdir()},
                             {'think_unsolved_sfens.txt', 'think_sfens.txt'})




    def test_cancel_while_waiting_for_normal_book_lock(self):
        normal, cancel, waiting, stopped = miner.Book(), Event(), Event(), Event()
        peta_position = miner.PositionInfo([miner.MoveInfo('7g7f', 0, 0)], 1)
        result = []
        def work():
            try:
                miner.unsolved_normal_cut_by_eval_limit(miner.SFEN_START, peta_position, 400, normal,
                                                       cancel, lambda _: waiting.set())
            except miner.PetaNextCancelled:
                result.append('cancelled')
            finally:
                stopped.set()
        with normal.lock:
            thread = Thread(target=work, daemon=True)
            thread.start()
            self.assertTrue(waiting.wait(2), 'normal DB lock was not polled')
            cancel.set()
            self.assertTrue(stopped.wait(2), 'cancellation was blocked by the normal DB lock')
        thread.join(timeout=2)
        self.assertEqual(result, ['cancelled'])

    def test_ranked_pv_reaches_leaf_at_recorded_depth(self):
        peta = miner.Book()
        roots = ('7g7f', '2g2f', '6g6f', '1g1f')
        limits = (10, 8, 6, 4)
        peta.body[miner.SFEN_START] = miner.PositionInfo(
            [miner.MoveInfo(move, 100 - index, limits[index] - 1) for index, move in enumerate(roots)], 1)
        continuation = ('3c3d', '3g3f', '8c8d', '4g4f', '8d8e', '5g5f',
                        '9c9d', '9g9f', '1c1d', '4i3h', '7c7d')
        for root_move, limit in zip(roots, limits):
            board = miner.cshogi.Board()
            board.push_usi(root_move)
            for move in continuation[:limit - 1]:
                key, ply = miner.trim_sfen_ply(board.sfen())
                peta.body[key] = miner.PositionInfo([miner.MoveInfo(move, 0, 0)], ply)
                miner.checked_push_usi(board, move)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos\n')
            miner.peta_unsolved((10, 8, 6, 4), max_step=99999, eval_limit=400)
            commands = [miner.parse_position_command_entry(line).position_cmd
                        for line in (root / 'think_sfens.txt').read_text().splitlines()]
            self.assertEqual([len(miner.parse_position_string(command)[1]) for command in commands],
                             [10, 8, 6, 4])

    def test_game_move_already_at_required_depth_is_not_retraced(self):
        peta = miner.Book()
        peta.body[miner.SFEN_START] = miner.PositionInfo([miner.MoveInfo('7g7f', 0, 11)], 1)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory), \
             patch.object(miner, 'peta_pv_leaf_position_cmd', wraps=miner.peta_pv_leaf_position_cmd) as trace:
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos moves 7g7f\n')
            miner.peta_unsolved((10,), eval_limit=400)
            self.assertEqual(trace.call_count, 0)
            self.assertIn('startpos moves 7g7f', (root / 'think_sfens.txt').read_text())


    def test_game_move_in_top_four_is_not_traced_when_depth_is_sufficient(self):
        roots = ('7g7f', '2g2f', '6g6f', '1g1f')
        depths = (11, 9, 7, 5)
        peta = miner.Book()
        peta.body[miner.SFEN_START] = miner.PositionInfo(
            [miner.MoveInfo(move, 100 - i, depths[i]) for i, move in enumerate(roots)], 1)
        for move in roots:
            with self.subTest(move=move), tempfile.TemporaryDirectory() as directory, \
                 patch.object(miner, 'peta_book', peta), patch.object(miner, 'BOOK_DIR', directory), \
                 patch.object(miner, 'peta_pv_leaf_position_cmd', wraps=miner.peta_pv_leaf_position_cmd) as trace:
                root = Path(directory)
                (root / 'think_unsolved_sfens.txt').write_text('startpos moves ' + move + '\n')
                miner.peta_unsolved((10, 8, 6, 4), eval_limit=400)
                self.assertEqual(trace.call_count, 0)
                self.assertIn('startpos moves ' + move, (root / 'think_sfens.txt').read_text())

    def test_equal_best_pv_follows_only_shortest_depth(self):
        peta = miner.Book()
        peta.body[miner.SFEN_START] = miner.PositionInfo([miner.MoveInfo('7g7f', 0, 1)], 1)
        board = miner.cshogi.Board()
        board.push_usi('7g7f')
        key, ply = miner.trim_sfen_ply(board.sfen())
        peta.body[key] = miner.PositionInfo([miner.MoveInfo('3c3d', -10, 5),
                                            miner.MoveInfo('8c8d', -10, 0)], ply)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos\n')
            miner.peta_unsolved((10,), eval_limit=400)
            lines = (root / 'think_sfens.txt').read_text().splitlines()
            self.assertEqual(len(lines), 1)
            self.assertTrue(lines[0].startswith('startpos moves 7g7f 8c8d,'), lines)

    def test_equal_best_ranked_by_shortest_depth_before_threshold(self):
        peta = miner.Book()
        peta.body[miner.SFEN_START] = miner.PositionInfo([miner.MoveInfo('7g7f', 100, 11),
                                                        miner.MoveInfo('2g2f', 100, 0)], 1)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos\n')
            miner.peta_unsolved((10,), eval_limit=400)
            output = (root / 'think_sfens.txt').read_text()
            self.assertIn('startpos moves 2g2f,', output)
            self.assertNotIn('startpos moves 7g7f', output)

    def test_equal_best_uses_shortest_depth_for_eval_limit(self):
        peta = miner.PositionInfo([miner.MoveInfo('7g7f', 100, 11),
                                   miner.MoveInfo('2g2f', 100, 0)], 1)
        normal = miner.Book()
        normal.body[miner.SFEN_START] = miner.PositionInfo([miner.MoveInfo('7g7f', 401, 20)], 1)
        self.assertTrue(miner.unsolved_normal_cut_by_eval_limit(miner.SFEN_START, peta, 400, normal))

    def test_game_move_below_ranked_range_keeps_its_peta_pv(self):
        peta = miner.Book()
        roots = ('7g7f', '2g2f', '6g6f', '1g1f', '3g3f', '4g4f', '9g9f')
        peta.body[miner.SFEN_START] = miner.PositionInfo(
            [miner.MoveInfo(move, 100 - i, 20 if i < 4 else 3) for i, move in enumerate(roots)], 1)
        board = miner.cshogi.Board()
        board.push_usi('9g9f')
        for move in ('9c9d', '1g1f', '1c1d'):
            key, ply = miner.trim_sfen_ply(board.sfen())
            peta.body[key] = miner.PositionInfo([miner.MoveInfo(move, 0, 1)], ply)
            miner.checked_push_usi(board, move)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory), \
             patch.object(miner, 'peta_pv_leaf_position_cmd', wraps=miner.peta_pv_leaf_position_cmd) as trace:
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos moves 9g9f\n')
            miner.peta_unsolved((10, 8, 6, 4), eval_limit=400)
            self.assertEqual(trace.call_count, 1)
            self.assertIn('startpos moves 9g9f 9c9d 1g1f 1c1d,',
                          (root / 'think_sfens.txt').read_text())

    def test_unsolved_reports_a_cyclic_best_pv(self):
        peta = miner.Book()
        board = miner.cshogi.Board()
        for move in ('5i5h', '5a5b', '5h5i', '5b5a'):
            key, ply = miner.trim_sfen_ply(board.sfen())
            peta.body[key] = miner.PositionInfo([miner.MoveInfo(move, 0, 1)], ply)
            miner.checked_push_usi(board, move)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory), patch.object(miner, 'print') as log:
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos\n')
            miner.peta_unsolved((10,), max_step=99999, eval_limit=400)
            self.assertEqual((root / 'think_sfens.txt').read_text(), '')
            self.assertTrue(any('cycles=1' in str(call.args[0]) for call in log.call_args_list if call.args))

    def test_sufficient_game_line_is_visited_without_any_pv_walk(self):
        peta, board = miner.Book(), miner.cshogi.Board()
        moves = ('7g7f', '3c3d', '2g2f', '8c8d', '2f2e')
        for move in moves:
            key, ply = miner.trim_sfen_ply(board.sfen())
            peta.body[key] = miner.PositionInfo([miner.MoveInfo(move, 0, 11)], ply)
            miner.checked_push_usi(board, move)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory), \
             patch.object(miner, 'peta_pv_leaf_position_cmd', wraps=miner.peta_pv_leaf_position_cmd) as trace, \
             patch.object(miner, 'print') as log:
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos moves ' + ' '.join(moves[:-1]) + '\n')
            miner.peta_unsolved((10,), eval_limit=400)
            self.assertEqual(trace.call_count, 0)
            self.assertEqual((root / 'think_sfens.txt').read_text(), '')
            self.assertTrue(any('processed_prefixes=5' in str(c.args[0]) for c in log.call_args_list if c.args))

    def test_eval_limit_stops_current_game_at_intermediate_position(self):
        peta, normal = miner.Book(), miner.Book()
        peta.body[miner.SFEN_START] = miner.PositionInfo([miner.MoveInfo('7g7f', 0, 11)], 1)
        normal.body[miner.SFEN_START] = miner.PositionInfo([miner.MoveInfo('7g7f', 0, 20)], 1)
        board = miner.cshogi.Board()
        board.push_usi('7g7f')
        child, ply = miner.trim_sfen_ply(board.sfen())
        peta.body[child] = miner.PositionInfo([miner.MoveInfo('3c3d', 0, 11)], ply)
        normal.body[child] = miner.PositionInfo([miner.MoveInfo('3c3d', -401, 20)], ply)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory), patch.object(miner, 'print') as log:
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text(
                'startpos moves 7g7f 7g7f\nstartpos moves 2g2f\n')
            miner.peta_unsolved((10,), eval_limit=400, normal_book=normal)
            output = (root / 'think_sfens.txt').read_text()
            self.assertIn('startpos moves 2g2f', output)
            self.assertNotIn('startpos moves 7g7f', output)
            self.assertTrue(any('input_games=2 processed_prefixes=4' in str(call.args[0])
                                for call in log.call_args_list if call.args))

    def test_sfen_game_uses_flipped_books_and_eval_limit_boundary(self):
        board = miner.cshogi.Board()
        board.push_usi('7g7f')
        start = board.sfen()
        actual = miner.trim_sfen(start)
        flipped = miner.flipped_sfen(actual)
        move = miner.flipped_move('3c3d')
        peta, normal = miner.Book(), miner.Book()
        peta.body[flipped] = miner.PositionInfo([miner.MoveInfo(move, 0, 0)], 2)
        normal.body[flipped] = miner.PositionInfo([miner.MoveInfo(move, -400, 20)], 2)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text(f'sfen {start} moves 8c8d\n')
            miner.peta_unsolved((1,), eval_limit=400, normal_book=normal)
            output = (root / 'think_sfens.txt').read_text()
            self.assertIn(f'sfen {start} moves 3c3d,', output)
            self.assertIn(f'sfen {start} moves 8c8d,', output)
            normal.body[flipped].moveinfos[0].eval = -401
            miner.peta_unsolved((1,), eval_limit=400, normal_book=normal)
            self.assertEqual((root / 'think_sfens.txt').read_text(), '')

    def test_normal_eval_boundary_is_independent_of_game_peta_depth(self):
        for depth in (0, 11):
            for value, limit, expected in ((-401, 400, True), (-400, 400, False),
                                           (400, 400, False), (401, 400, True),
                                           (-1, 0, True), (0, 0, False), (1, 0, True)):
                with self.subTest(depth=depth, value=value, limit=limit):
                    peta = miner.PositionInfo([miner.MoveInfo('7g7f', 0, depth)], 1)
                    normal = miner.Book()
                    normal.body[miner.SFEN_START] = miner.PositionInfo([miner.MoveInfo('7g7f', value, 20)], 1)
                    self.assertEqual(miner.unsolved_normal_eval_exceeds(miner.SFEN_START, limit, normal), expected)
                    self.assertEqual(miner.unsolved_normal_cut_by_eval_limit(
                        miner.SFEN_START, peta, limit, normal), expected and depth == 0)

    def test_unevaluated_direct_normal_entry_does_not_hide_flipped_evaluation(self):
        board = miner.cshogi.Board()
        board.push_usi('7g7f')
        actual = miner.trim_sfen(board.sfen())
        normal = miner.Book()
        normal.body[actual] = miner.PositionInfo([miner.MoveInfo('3c3d', None, 0)], 2)
        normal.body[miner.flipped_sfen(actual)] = miner.PositionInfo(
            [miner.MoveInfo(miner.flipped_move('3c3d'), 401, 0)], 2)
        self.assertTrue(miner.unsolved_normal_eval_exceeds(actual, 400, normal))

    def test_normal_missing_move_does_not_change_unsolved_eval_cutoff(self):
        board = miner.cshogi.Board()
        board.push_usi('7g7f')
        sfen = miner.trim_sfen(board.sfen())
        flipped = miner.flipped_sfen(sfen)
        normal = miner.Book()
        normal.body[sfen] = miner.PositionInfo([miner.MoveInfo('none', 500, 0)], 2)
        self.assertFalse(miner.unsolved_normal_eval_exceeds(sfen, 400, normal))
        normal.body[flipped] = miner.PositionInfo([
            miner.MoveInfo(miner.flipped_move('3c3d'), -500, 0)], 2)
        self.assertTrue(miner.unsolved_normal_eval_exceeds(sfen, 400, normal))
        normal.body[sfen].moveinfos.append(miner.MoveInfo('3c3d', 0, 0))
        self.assertFalse(miner.unsolved_normal_eval_exceeds(sfen, 400, normal))

    def test_unsolved_game_uses_playable_normal_eval_behind_none(self):
        peta, normal = miner.Book(), miner.Book()
        peta.body[miner.SFEN_START] = miner.PositionInfo([miner.MoveInfo('7g7f', 0, 0)], 1)
        normal.body[miner.SFEN_START] = miner.PositionInfo([miner.MoveInfo('none', 500, 0)], 1)
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', peta), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos\n')
            miner.peta_unsolved((1,), eval_limit=400, normal_book=normal)
            output = root / 'think_sfens.txt'
            self.assertIn('startpos moves 7g7f', output.read_text())
            normal.body[miner.flipped_sfen(miner.SFEN_START)] = miner.PositionInfo([
                miner.MoveInfo(miner.flipped_move('7g7f'), -500, 0)], 1)
            miner.peta_unsolved((1,), eval_limit=400, normal_book=normal)
            self.assertEqual(output.read_text(), '')

    def test_invalid_later_game_preserves_previous_output(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', miner.Book()), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('startpos\nstartpos moves 7g7f 7g7f\n')
            output = root / 'think_sfens.txt'
            output.write_text('previous\n')
            with self.assertRaisesRegex(ValueError, r'think_unsolved_sfens\.txt:2'):
                miner.peta_unsolved((10,), eval_limit=400)
            self.assertEqual(output.read_text(), 'previous\n')

    def test_invalid_start_sfen_reports_input_line(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(miner, 'peta_book', miner.Book()), \
             patch.object(miner, 'BOOK_DIR', directory):
            root = Path(directory)
            (root / 'think_unsolved_sfens.txt').write_text('# comment\ninvalid-sfen\n')
            output = root / 'think_sfens.txt'
            output.write_text('previous\n')
            with self.assertRaisesRegex(ValueError, r'think_unsolved_sfens\.txt:2'):
                miner.peta_unsolved((10,), eval_limit=400)
            self.assertEqual(output.read_text(), 'previous\n')
