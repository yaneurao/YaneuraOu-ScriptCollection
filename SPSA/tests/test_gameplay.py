import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cshogi

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import BloodgateSPSA as spsa
from ParamLib import Entry
class SpsaGameTests(unittest.TestCase):
    def test_fixed_option_check_reads_evaldir_with_spaces_and_equals(self):
        for declaration in ('EvalDir custom dir=1',
                            'option name EvalDir type string default custom dir=1'):
            with self.subTest(declaration=declaration), tempfile.TemporaryDirectory() as directory:
                engine_dir = Path(directory)
                eval_dir = engine_dir / 'custom dir=1'
                eval_dir.mkdir()
                (engine_dir / 'engine_options.txt').write_text(declaration + '\n', encoding='utf-8')
                (eval_dir / 'eval_options.txt').write_text('FV_SCALE 24\n', encoding='utf-8')
                shared = spsa.SharedState.__new__(spsa.SharedState)
                shared.parameters = [Entry('FV_SCALE', 'int', 24, 16, 64, 1, 0.002, '', False)]
                shared.engine_settings = [[], [{'path': str(engine_dir / 'engine.exe')}]]
                with self.assertRaisesRegex(ValueError, 'FV_SCALE'):
                    shared.validate_tunable_options_are_not_fixed()

    def test_evaldir_option_keeps_slashes_and_empty_value(self):
        shared = spsa.SharedState.__new__(spsa.SharedState)
        self.assertEqual(shared.parse_option_line('EvalDir //server/share'), ('EvalDir', '//server/share'))
        self.assertEqual(shared.parse_option_line('EvalDir=<empty>'), ('EvalDir', ''))
        self.assertIsNone(shared.parse_option_line('# comment'))

    def test_fixed_tunable_options_match_case_insensitively(self):
        for option_file, setting in (('engine_options.txt', 'fv_scale = 24\n'),
                                     ('eval/eval_options.txt', 'FV_scale 24\n')):
            with self.subTest(option_file=option_file), tempfile.TemporaryDirectory() as directory:
                engine_dir = Path(directory)
                path = engine_dir / option_file
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(setting, encoding='utf-8')
                shared = spsa.SharedState.__new__(spsa.SharedState)
                shared.parameters = [Entry('FV_SCALE', 'int', 24, 16, 64, 1, 0.002, '', False)]
                shared.engine_settings = [[], [{'path': str(engine_dir / 'engine.exe')}]]
                with self.assertRaisesRegex(ValueError, '(?i)fv_scale'):
                    shared.validate_tunable_options_are_not_fixed()
                shared.parameters[0].not_used = True
                shared.validate_tunable_options_are_not_fixed()

    def test_eof_saves_once_and_exits_even_when_save_fails(self):
        for error in (None, OSError('disk full')):
            with self.subTest(error=error), tempfile.TemporaryDirectory() as directory:
                config = Path(directory) / 'settings.json5'
                config.write_text('{}', encoding='utf-8')
                shared = Mock()
                shared.write_parameters.side_effect = error
                with patch.object(spsa, 'SETTING_PATH', str(config)), \
                     patch.object(spsa, 'SharedState', return_value=shared), \
                     patch.object(spsa, 'GameMatcher'), patch.object(spsa, 'enable_print_log'), \
                     patch.object(spsa, 'print_log') as log, \
                     patch('builtins.input', side_effect=EOFError) as input_mock:
                    spsa.user_input()
                input_mock.assert_called_once()
                shared.write_parameters.assert_called_once_with()
                self.assertTrue(any(('parameter save failed' if error else 'parameters saved') in str(call)
                                    for call in log.call_args_list))

    def test_second_engine_start_failure_closes_first(self):
        first = Mock()
        settings = SimpleNamespace(engine_path='engine', thread_id=0)
        with patch.object(spsa, 'Engine', side_effect=[first, RuntimeError('failed')]):
            with self.assertRaisesRegex(RuntimeError, 'failed'):
                spsa.ShogiMatch(settings, settings, Mock())
        first.close.assert_called_once_with()

    def test_later_match_start_failure_closes_previous_match(self):
        matcher = spsa.GameMatcher.__new__(spsa.GameMatcher)
        settings = SimpleNamespace(engine_path='engine', node_multiplier_offset=0)
        matcher.threads_all = [[settings, settings], [settings, settings]]
        matcher.shogi_matches = []
        matcher.shared = Mock()
        first = Mock()
        with patch.object(spsa, 'ShogiMatch', side_effect=[first, RuntimeError('failed')]), \
             patch.object(spsa.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'failed'):
                matcher.start_games()
        first.close.assert_called_once_with()
        first.start.assert_not_called()

    def test_worker_error_closes_engines(self):
        match = self.match([], [])
        match.shared.parameters = []
        with patch.object(match, 'generate_parameter_pair', side_effect=RuntimeError('failed')), \
             patch.object(spsa, 'print_log'):
            match.game()
        for engine in match.engines:
            engine.close.assert_called_once_with()

    def test_invalid_control_values_do_not_change_running_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'settings.json5'
            config.write_text('{}', encoding='utf-8')
            with patch.object(spsa, 'SETTING_PATH', str(config)), \
                 patch.object(spsa, 'SharedState'), patch.object(spsa, 'GameMatcher'), \
                 patch.object(spsa, 'enable_print_log'), patch.object(spsa, 'print_log'), \
                 patch.object(spsa, 'MOBILITY', 1.0), patch.object(spsa, 'SCALE', 1.0), \
                 patch('builtins.input', side_effect=['m nan', 's inf', 'm -1', 's -1', '!']):
                spsa.user_input()
                self.assertEqual(spsa.MOBILITY, 1.0)
                self.assertEqual(spsa.SCALE, 1.0)
        self.assertEqual(spsa.parse_control_value('0'), 0.0)
        self.assertEqual(spsa.parse_control_value('2.5'), 2.5)

    def test_close_node_multipliers_have_separate_result_buckets(self):
        manager = spsa.WinManager()
        manager.update(0, 'engine', 1.234567)
        manager.update(1, 'engine', 1.234568)
        self.assertEqual(manager.win_count_by_node_multiplier,
                         {'1.234567': [0], '1.234568': [1]})

    def test_duplicate_start_is_rejected(self):
        matcher = spsa.GameMatcher.__new__(spsa.GameMatcher)
        matcher.shogi_matches = [SimpleNamespace(thread=SimpleNamespace(is_alive=lambda: True))]
        with patch.object(spsa, 'ShogiMatch') as start, self.assertRaisesRegex(RuntimeError, 'already running'):
            matcher.start_games()
        start.assert_not_called()

    def test_start_positions_ignore_blank_lines_and_comments(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'positions.txt'
            path.write_text('\ufeff# comment\n\nstartpos\n// comment\n', encoding='utf-8')
            shared = spsa.SharedState.__new__(spsa.SharedState)
            self.assertEqual(shared.read_start_sfens(str(path)), ['startpos'])
            path.write_text('# no positions\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'no start positions'):
                shared.read_start_sfens(str(path))

    def test_elo_score_includes_draws(self):
        summary = spsa.WinManager().build_summary([1] + [2] * 9)
        self.assertIn('0.550', summary)
        self.assertIn('R34.9', summary)
        self.assertIn('0.500, R', spsa.WinManager().build_summary([2] * 10))

    def match(self, moves0, moves1):
        match = spsa.ShogiMatch.__new__(spsa.ShogiMatch)
        engines = [Mock(), Mock()]
        for engine, moves in zip(engines, (moves0, moves1)):
            engine.go.side_effect = [(move, 0) for move in moves]
        match.engines = engines
        match.t = [SimpleNamespace(engine_nodes=100), SimpleNamespace(engine_nodes=100)]
        match.shared = SimpleNamespace(standard_board=True, kif_manager=Mock())
        return match

    def test_engine_receives_valid_position_and_move_history(self):
        match = self.match(['7g7f'], ['resign'])
        self.assertEqual(match.game_play(0, 'startpos'), 0)
        match.engines[0].go.assert_called_once_with('startpos moves', 100)
        match.engines[1].go.assert_called_once_with('startpos moves 7g7f', 100)

    def test_resignation_at_move_limit_is_not_draw(self):
        match = self.match(['resign'], [])
        root = 'sfen ' + cshogi.STARTING_SFEN.rsplit(' ', 1)[0] + ' 239'
        self.assertEqual(match.game_play(0, root), 1)

    def test_no_legal_move_is_a_loss(self):
        match = self.match(['none'], [])
        root = 'sfen 4k4/9/9/9/9/9/3rgr3/4r4/4K4 b - 1'
        self.assertEqual(match.game_play(0, root), 1)

    def test_no_move_in_nonterminal_position_is_an_error(self):
        match = self.match(['none'], [])
        with self.assertRaisesRegex(ValueError, 'non-terminal'):
            match.game_play(0, 'startpos')
        match.shared.kif_manager.write_kif.assert_not_called()

    def test_second_occurrence_ends_game_as_draw(self):
        match = self.match(['5i6i', '6i5i'], ['5a6a', '6a5a'])
        self.assertEqual(match.game_play(0, 'sfen 4k4/9/9/9/9/9/9/9/4K4 b - 1'), 2)
        self.assertEqual(sum(engine.go.call_count for engine in match.engines), 4)

    def test_continuous_checker_loses(self):
        match = self.match(['5a4a', '4a5a'], ['5c4c', '4c5c'])
        self.assertEqual(match.game_play(0, 'sfen 4k4/9/4R4/9/9/9/9/9/K8 w - 2'), 0)
        self.assertEqual(sum(engine.go.call_count for engine in match.engines), 4)

    def test_repetition_in_root_history_is_detected_before_search(self):
        match = self.match([], [])
        root = 'sfen 4k4/9/9/9/9/9/9/9/4K4 b - 1 moves 5i6i 5a6a 6i5i 6a5a'
        self.assertEqual(match.game_play(0, root), 2)
        self.assertEqual(sum(engine.go.call_count for engine in match.engines), 0)

    def test_parameter_pair_is_generated_under_lock(self):
        match = spsa.ShogiMatch.__new__(spsa.ShogiMatch)
        match.shared = SimpleNamespace(param_lock=threading.Lock())
        params = [Entry('p', 'int', 10, 0, 20, 1, 0.1, '', False)]
        original = match.add_params
        def checked(*args):
            self.assertTrue(match.shared.param_lock.locked())
            return original(*args)
        with patch.object(match, 'generate_shift_params', return_value=[1]), \
             patch.object(match, 'add_params', side_effect=checked):
            self.assertEqual(match.generate_parameter_pair(params), ([1], [11], [9]))


if __name__ == '__main__':
    unittest.main()
