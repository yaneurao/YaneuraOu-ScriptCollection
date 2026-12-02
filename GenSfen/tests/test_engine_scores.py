import io
import os
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, mock_open, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'CommonLib'))
sys.path.insert(0, str(ROOT / 'GenSfen'))
from YaneShogiLib import Engine, EngineConnectionError, KifWriter, Hcpe3Writer, teacher_output_name, SFEN_START_PLY1, usi_mate_to_yaneuraou_eval
from gensfen import GameMatcher, PositionLimitedWriter, ShogiMatch, SharedState, repetition_game_result, user_input
import cshogi


class EngineScoreTest(unittest.TestCase):
    def test_cli_resolves_settings_and_outputs_from_script_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gen = root / 'GenSfen'
            (gen / 'settings').mkdir(parents=True)
            shutil.copy2(ROOT / 'GenSfen/gensfen.py', gen / 'gensfen.py')
            shutil.copytree(ROOT / 'CommonLib', root / 'CommonLib', ignore=shutil.ignore_patterns('__pycache__'))
            (gen / 'settings/gensfen-settings.json5').write_text(json.dumps({
                'START_SFENS_PATH': 'settings/startpos-sfens.txt', 'MAX_GAME_PLY': 320,
                'NODES': 100, 'ENGINE_SETTING': [],
            }), encoding='utf-8')
            (gen / 'settings/startpos-sfens.txt').write_text('startpos\n', encoding='utf-8')
            # 起動場所に紛らわしい別設定を置いても、スクリプト側を読む。
            (root / 'settings').mkdir()
            (root / 'settings/gensfen-settings.json5').write_text('invalid json', encoding='utf-8')
            result = subprocess.run([sys.executable, str(gen / 'gensfen.py')], cwd=root,
                                    input='q\n', capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(list((gen / 'kif').glob('*.pack')))
            self.assertTrue(list((gen / 'log').glob('*.log')))
            self.assertFalse((root / 'kif').exists())
            self.assertFalse((root / 'log').exists())

    def test_closed_input_stops_interactive_generation(self):
        shared = Mock()
        shared.pause_event.is_set.return_value = False
        matcher = Mock()
        with patch('gensfen.enable_print_log'), patch('gensfen.print_log'), \
             patch('gensfen.Path.exists', return_value=True), \
             patch('builtins.open', mock_open(read_data='{"START_SFENS_PATH": "start.txt"}')), \
             patch('pathlib.Path.open', mock_open(read_data=b'startpos')), \
             patch('gensfen.SharedState', return_value=shared), \
             patch('gensfen.GameMatcher', return_value=matcher), \
             patch('builtins.input', side_effect=[EOFError, 'q']) as read:
            user_input([])
        self.assertEqual(read.call_count, 1)
        shared.pause_event.set.assert_called_once()
        matcher.wait_all_threads.assert_called_once()
        shared.teacher_writer.close.assert_called_once()

    @unittest.skipIf(os.name == 'nt', 'POSIX mock engine script')
    def test_automatic_generation_reaches_target_with_real_engine_pipes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gen = root / 'GenSfen'
            (gen / 'settings').mkdir(parents=True)
            shutil.copy2(ROOT / 'GenSfen/gensfen.py', gen / 'gensfen.py')
            shutil.copytree(ROOT / 'CommonLib', root / 'CommonLib', ignore=shutil.ignore_patterns('__pycache__'))
            engine = root / 'engine'
            engine.write_text('#!' + sys.executable + '\n'
                              'import sys, cshogi\n'
                              'board = cshogi.Board()\n'
                              'for line in sys.stdin:\n'
                              ' line = line.strip()\n'
                              ' if line == "isready": print("readyok", flush=True)\n'
                              ' elif line.startswith("position "): board.set_position(line[9:])\n'
                              ' elif line.startswith("go "):\n'
                              '  if board.move_number >= 4: print("bestmove resign", flush=True)\n'
                              '  else:\n'
                              '   move = cshogi.move_to_usi(next(iter(board.legal_moves)))\n'
                              '   print("info score cp 0 pv " + move, flush=True)\n'
                              '   print("bestmove " + move, flush=True)\n'
                              ' elif line == "quit": break\n')
            engine.chmod(0o755)
            (gen / 'settings/start.txt').write_text('startpos\n', encoding='utf-8')
            (gen / 'settings/gensfen-settings.json5').write_text(json.dumps({
                'START_SFENS_PATH': 'settings/start.txt', 'MAX_GAME_PLY': 320,
                'NODES': 1, 'OUTPUT_FORMAT': 'hcpe3',
                'ENGINE_SETTING': [{'path': str(engine), 'name': 'fake', 'multi': 1}],
            }), encoding='utf-8')
            result = subprocess.run([sys.executable, str(gen / 'gensfen.py'), '--positions', '2', '--loop', '2'],
                                    cwd=root, capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('Position target reached', result.stdout)
            outputs = sorted((gen / 'hcpe3').glob('*.hcpe3'))
            self.assertEqual(len(outputs), 2)
            self.assertTrue(all(path.stat().st_size > 0 for path in outputs))
            self.assertTrue(outputs[0].name.endswith('_1-2pos-part1.hcpe3'))
            self.assertTrue(outputs[1].name.endswith('_1-2pos-part2.hcpe3'))
            self.assertEqual(outputs[0].name.split('-part')[0], outputs[1].name.split('-part')[0])

    def test_progress_bar_reports_positions_and_resets_for_next_file(self):
        writer = SimpleNamespace(completed=0, loop_count=2, position_num=12, limit=100,
                                 writer=SimpleNamespace(game_count=3), lock=threading.Lock())
        match = SimpleNamespace(progress_state='searching', completed_searches=17,
                                match_thread=SimpleNamespace(is_alive=lambda: True))
        matcher = GameMatcher.__new__(GameMatcher)
        matcher.shared = SimpleNamespace(teacher_writer=writer)
        matcher.shogi_matches = [match]
        matcher.engine_threads = [None]
        bar = Mock(n=0)
        previous = matcher.update_generation_progress(bar, None)
        bar.update.assert_called_with(12)
        bar.set_postfix_str.assert_not_called()
        bar.n = 0  # tqdm.reset resets the displayed count.
        writer.completed, writer.position_num = 1, 4
        matcher.update_generation_progress(bar, previous)
        self.assertEqual(bar.reset.call_count, 2)
        bar.set_description_str.assert_called_with('Generate 2/2', refresh=False)
        bar.update.assert_called_with(4)

    def test_automatic_writer_disables_periodic_game_logs(self):
        class Writer:
            position_num = 0
        writer = Writer()
        PositionLimitedWriter(writer, 100)
        self.assertFalse(writer.report_progress)

    def test_rotation_keeps_whole_games_and_creates_exact_file_count(self):
        class Writer:
            def __init__(self):
                self.position_num = 0
                self.games = []
                self.closed = False
            def write_game(self, game):
                self.games.append(game)
                self.position_num += game
            def close(self):
                self.closed = True
        writers = [Writer()]
        def create():
            writer = Writer()
            writers.append(writer)
            return writer
        limited = PositionLimitedWriter(writers[0], 5, 3, create)
        for game in (3, 3, 4, 2, 6, 1):
            limited.write_game(game)
        self.assertTrue(limited.reached.is_set())
        self.assertEqual([w.games for w in writers], [[3, 3], [4, 2], [6]])
        limited.close()
        self.assertTrue(all(w.closed for w in writers))

    def test_teacher_filename_includes_nodes_target_and_part(self):
        self.assertEqual(teacher_output_name('hcpe3', 1000000, 'hcpe3', positions=5000000,
                                             part=54, timestamp='20261028110157'),
                         'hcpe3/hcpe3_20261028110157_1000000-5Mpos-part54.hcpe3')
        self.assertEqual(teacher_output_name('kif', 100, 'pack', positions=1500000,
                                             part=1, timestamp='stamp'),
                         'kif/kif_stamp_100-1500000pos-part1.pack')
        self.assertEqual(teacher_output_name('kif', 100, 'pack', timestamp='stamp'),
                         'kif/kif_stamp_100.pack')

    def test_writer_never_overwrites_same_timestamp(self):
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            try:
                os.chdir(directory)
                with patch('YaneShogiLib.make_time_stamp', return_value='same'):
                    for cls in (KifWriter, Hcpe3Writer):
                        first = cls(100)
                        first_file = first.kif_file if cls is KifWriter else first.hcpe3_file
                        first_path = first_file.name
                        first_file.write(b'first')
                        first.close()
                        second = cls(100)
                        second_file = second.kif_file if cls is KifWriter else second.hcpe3_file
                        self.assertNotEqual(first_path, second_file.name)
                        second.close()
                        self.assertEqual(Path(first_path).read_bytes(), b'first')
            finally:
                os.chdir(previous)

    def test_missing_start_positions_fails_before_engines_start(self):
        with patch('gensfen.enable_print_log'), patch('gensfen.print_log'), \
             patch('gensfen.Path.exists', return_value=True), \
             patch('builtins.open', mock_open(read_data='{"START_SFENS_PATH": "missing-starts.txt"}')), \
             patch('gensfen.SharedState') as shared:
            with self.assertRaisesRegex(OSError, 'Cannot open start positions file'):
                user_input([])
            shared.assert_not_called()

    def test_all_engine_pairs_are_ready_before_games_start(self):
        events = []
        class FakeMatch:
            def __init__(self, first, second, shared):
                self.name = first
                events.append(('ready', first))
            def start(self):
                events.append(('start', self.name))
        matcher = GameMatcher.__new__(GameMatcher)
        matcher.shared = SimpleNamespace(output_format='pack', hcpe3_policy_nodes=0, nodes=1,
                                         multipv=1, max_game_ply=320, teacher_writer=None)
        matcher.engine_threads = ['one', 'two']
        matcher.shogi_matches = []
        with patch('gensfen.ShogiMatch', FakeMatch), patch('gensfen.print_log'):
            matcher.start_games()
        self.assertEqual(events, [('ready', 'one'), ('ready', 'two'),
                                  ('start', 'one'), ('start', 'two')])

    def test_stop_sends_all_requests_before_waiting(self):
        events = []
        matches = []
        for number in range(3):
            engine = Mock()
            engine.send_usi.side_effect = lambda cmd, n=number: events.append((n, cmd))
            engine.engine.wait.side_effect = lambda **kw: events.append(('wait', None))
            matches.append(SimpleNamespace(quit=False, stop_event=Mock(), engines=[engine]))
        matcher = GameMatcher.__new__(GameMatcher)
        matcher.shared = SimpleNamespace(pause_event=Mock())
        matcher.shogi_matches = matches
        matcher.wait_all_threads = Mock()
        for match in matches:
            match.close_engines = Mock()
        matcher.stop_all_threads()
        self.assertEqual(events[:6], [(0, 'stop'), (0, 'quit'), (1, 'stop'),
                                     (1, 'quit'), (2, 'stop'), (2, 'quit')])
        self.assertTrue(all(m.quit for m in matches))

    def test_second_occurrence_is_a_draw_by_design(self):
        board = cshogi.Board('4k4/9/9/9/9/9/9/9/4K4 b - 1')
        for move in ('5i6i', '5a6a', '6i5i', '6a5a'):
            self.assertIsNone(repetition_game_result(board))
            board.push_usi(move)
        self.assertEqual(repetition_game_result(board), 0)

    def test_start_positions_accept_bom_and_documented_comments(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'startpos.txt'
            source.write_bytes('\ufeff// comment\nstartpos\n# comment\nstartpos moves 7g7f\n'.encode('utf-8'))
            shared = SimpleNamespace(settings={'START_SFENS_PATH': str(source)})
            self.assertCountEqual(SharedState.read_startpos_sfens(shared),
                                  ['startpos', 'startpos moves 7g7f'])

    def engine_with_output(self, lines):
        engine = Engine.__new__(Engine)
        engine.receive_usi = Mock(side_effect=lines)
        engine.send_usi = Mock()
        engine.dump_engine_io_log = Mock(return_value='')
        return engine

    @unittest.skipIf(os.name == 'nt', 'POSIX mock engine script')
    def test_search_through_real_subprocess_pipe(self):
        with tempfile.TemporaryDirectory() as tmp:
            executable = Path(tmp) / 'mock-engine'
            executable.write_text('#!/usr/bin/env python3\nimport sys\n'
                                  'for line in sys.stdin:\n'
                                  ' line = line.strip()\n'
                                  ' if line == "isready": print("readyok", flush=True)\n'
                                  ' elif line.startswith("go "):\n'
                                  '  print("info string bestmove 2g2f score cp 999 pv 2g2f", flush=True)\n'
                                  '  print("info multipv 1 score cp 42 upperbound pv 7g7f", flush=True)\n'
                                  '  print("bestmove 7g7f", flush=True)\n'
                                  ' elif line == "quit": break\n')
            executable.chmod(0o755)
            engine = Engine(str(executable), 0)
            try:
                self.assertEqual(engine.go('startpos', 100), ('7g7f', 42))
            finally:
                engine.close()

    def test_multipv_uses_score_for_bestmove_not_last_first_rank(self):
        engine = self.engine_with_output([
            'info multipv 1 score cp 100 pv 7g7f',
            'info multipv 2 score cp 80 lowerbound pv 2g2f',
            'bestmove 2g2f',
        ])
        move, score, candidates = engine.go_multipv('startpos', 100, 32000)
        self.assertEqual((move, score), ('2g2f', 80))
        self.assertEqual(candidates, [('7g7f', 100), ('2g2f', 80)])

    def test_info_string_is_not_protocol_data(self):
        engine = self.engine_with_output([
            'info string bestmove 2g2f score cp 999 pv 2g2f',
            'info score cp 42 upperbound pv 7g7f', 'bestmove 7g7f'])
        self.assertEqual(engine.go('startpos', 100), ('7g7f', 42))

    def test_no_matching_score_rejects_game(self):
        engine = self.engine_with_output(['info score cp 42 pv 7g7f', 'bestmove 2g2f'])
        with self.assertRaisesRegex(Exception, 'no score for bestmove'):
            engine.go('startpos', 100)

    def test_score_without_pv_remains_supported(self):
        engine = self.engine_with_output(['info score cp 42', 'bestmove 7g7f'])
        self.assertEqual(engine.go('startpos', 100), ('7g7f', 42))

    def test_terminal_move_needs_no_score(self):
        for move in ('resign', 'win', 'none', '0000'):
            with self.subTest(move=move):
                engine = self.engine_with_output([f'bestmove {move}'])
                self.assertEqual(engine.go('startpos', 100), (move, 0))

    def test_negative_zero_mate(self):
        self.assertEqual(usi_mate_to_yaneuraou_eval('-0'), -32000)
        self.assertEqual(usi_mate_to_yaneuraou_eval('-0', 31000), -31000)

    def test_buffered_output_is_read_after_child_exit(self):
        engine = Engine.__new__(Engine)
        engine.engine = Mock(stdout=io.StringIO('bestmove 7g7f\n'), poll=Mock(return_value=0))
        engine.append_engine_io_log = Mock()
        engine.dump_engine_io_log = Mock()
        engine.search_sfen = 'startpos'
        self.assertEqual(engine.receive_usi(), 'bestmove 7g7f')
        with self.assertRaises(EngineConnectionError):
            engine.receive_usi()

    def test_game_records_the_selected_move_score(self):
        for format_name in ('pack', 'hcpe3'):
            with self.subTest(format=format_name):
                match = ShogiMatch.__new__(ShogiMatch)
                match.quit = False
                pause = threading.Event()
                pause.set()
                match.shared = SimpleNamespace(output_format=format_name, get_next_startpos_sfen=lambda: 'startpos',
                                               pause_event=pause, max_game_ply=200, nodes=100,
                                               hcpe3_policy_nodes=0, hcpe3_mate_score=32000, multipv=2,
                                               hcpe3_resign_eval=None, hcpe3_visits_sum=100,
                                               hcpe3_temperature=100, hcpe3_visit_smoothing=False)
                black, white = Mock(), Mock()
                black.go.return_value = ('7g7f', 42)
                black.go_multipv.return_value = ('7g7f', 42, [('7g7f', 42), ('2g2f', 20)])
                white.go.return_value = ('resign', 0)
                white.go_multipv.return_value = ('resign', 0, [])
                match.engines = [black, white]
                game = match.start_game()
                self.assertEqual(game.position_num, 1)
                if format_name == 'pack':
                    self.assertEqual(int.from_bytes(game.data[3:5], 'little', signed=True), 42)
                else:
                    self.assertEqual(game.records[0][1], 42)
                    self.assertEqual(len(game.records[0][2]), 2)
                    self.assertEqual(sum(visit for _, visit in game.records[0][2]), 100)

    def test_sfen_start_position_and_moves_reach_engine(self):
        for format_name in ('pack', 'hcpe3'):
            with self.subTest(format=format_name):
                match = ShogiMatch.__new__(ShogiMatch)
                pause = threading.Event()
                pause.set()
                start = f'sfen {SFEN_START_PLY1} moves 7g7f'
                match.shared = SimpleNamespace(
                    output_format=format_name, get_next_startpos_sfen=lambda: start + ', eval_limit=400',
                    pause_event=pause, max_game_ply=200, nodes=100,
                    hcpe3_policy_nodes=0, hcpe3_mate_score=32000, multipv=4)
                engine = Mock()
                engine.go.return_value = ('resign', 0)
                engine.go_multipv.return_value = ('resign', 0, [])
                match.engines = [engine, engine]
                match.start_game()
                if format_name == 'pack':
                    engine.go.assert_called_once_with(start, 100)
                else:
                    engine.go_multipv.assert_called_once_with(start, 100, 32000)

    def test_no_move_in_mated_position_is_a_loss(self):
        for format_name in ('pack', 'hcpe3'):
            with self.subTest(format=format_name):
                match = ShogiMatch.__new__(ShogiMatch)
                pause = threading.Event()
                pause.set()
                match.shared = SimpleNamespace(
                    output_format=format_name,
                    get_next_startpos_sfen=lambda: 'sfen 4k4/9/9/9/9/9/3rgr3/4r4/4K4 b - 1',
                    pause_event=pause, max_game_ply=200, nodes=100,
                    hcpe3_policy_nodes=0, hcpe3_mate_score=32000, multipv=4)
                engine = Mock()
                engine.go.return_value = ('none', 0)
                engine.go_multipv.return_value = ('none', 0, [])
                match.engines = [engine, engine]
                game = match.start_game()
                self.assertEqual(game.position_num, 0)
                if format_name == 'pack':
                    self.assertEqual(game.data[-3:], bytes([2, 1, 0]))
                else:
                    self.assertEqual(game.result, 2)

    def test_invalid_bestmove_does_not_become_a_game_result(self):
        for format_name in ('pack', 'hcpe3'):
            with self.subTest(format=format_name):
                match = ShogiMatch.__new__(ShogiMatch)
                pause = threading.Event()
                pause.set()
                match.shared = SimpleNamespace(output_format=format_name, get_next_startpos_sfen=lambda: 'startpos',
                                               pause_event=pause, max_game_ply=200, nodes=100,
                                               hcpe3_policy_nodes=0, hcpe3_mate_score=32000, multipv=4)
                engine = Mock()
                engine.go.return_value = ('none', 0)
                engine.go_multipv.return_value = ('none', 0, [])
                match.engines = [engine, engine]
                with self.assertRaisesRegex(ValueError, 'bestmove'):
                    match.start_game()

    def test_bad_start_position_fails_instead_of_writing_empty_game(self):
        for format_name in ('pack', 'hcpe3'):
            with self.subTest(format=format_name):
                match = ShogiMatch.__new__(ShogiMatch)
                match.shared = Mock(output_format=format_name, get_next_startpos_sfen=Mock(return_value='bad'))
                with self.assertRaisesRegex(ValueError, 'start position'):
                    match.start_game()


if __name__ == '__main__':
    unittest.main()
