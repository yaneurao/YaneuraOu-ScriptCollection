import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import sys

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipIf(os.name == 'nt', 'The test mock uses a POSIX executable script')
class EngineProtocolTest(unittest.TestCase):
    def test_position_prefix_is_not_sent_twice(self):
        root = Path(self.tmp.name)
        marker, engine = root / 'position.txt', root / 'engine-prefix'
        engine.write_text('#!/usr/bin/env python3\nimport pathlib,sys\n'
                          'for line in sys.stdin:\n'
                          ' line=line.strip()\n'
                          ' if line == "usi": print("usiok",flush=True)\n'
                          ' elif line == "isready": print("readyok",flush=True)\n'
                          f' elif line.startswith("position "): pathlib.Path({str(marker)!r}).write_text(line)\n'
                          ' elif line.startswith("go "):\n'
                          '  print("info score cp 42 pv 7g7f",flush=True)\n'
                          '  print("bestmove 7g7f",flush=True)\n'
                          ' elif line == "quit": break\n')
        engine.chmod(0o755)
        result = subprocess.run([str(self.exe), str(engine), '--position-prefix-check'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(marker.read_text(), 'position startpos moves 7g7f')

    def test_engine_count_overflow_is_rejected_before_starting(self):
        missing = Path(self.tmp.name) / 'missing-engine'
        result = subprocess.run([str(self.exe), str(missing), '--count-overflow-check'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_zero_multi_does_not_start_engine(self):
        missing = Path(self.tmp.name) / 'disabled-missing-engine'
        result = subprocess.run([str(self.exe), str(missing), '--disabled-check'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.exe = Path(cls.tmp.name) / 'test-engine'
        subprocess.run(['g++', '-std=c++20', '-pthread', '-I', str(ROOT / 'source'),
                        str(ROOT / 'source' / 'usi_engine.cpp'), str(ROOT / 'tests' / 'usi_engine_test.cpp'),
                        '-o', str(cls.exe)], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_engine(self, searches, ready_lines=()):
        engine = Path(self.tmp.name) / 'mock-engine'
        engine.write_text('#!/usr/bin/env python3\n'
                          'import sys\n'
                          f'searches = iter({searches!r})\n'
                          f'ready_lines = {list(ready_lines)!r}\n'
                          'configured = False\n'
                          'for line in sys.stdin:\n'
                          ' line = line.strip()\n'
                          ' if line == "usi": print("usiok", flush=True)\n'
                          ' elif line == "isready":\n'
                          '  for reply in ready_lines: print(reply, flush=True)\n'
                          '  print("readyok", flush=True)\n'
                          ' elif line.startswith("setoption name MultiPV value "): configured = True\n'
                          ' elif line.startswith("go "):\n'
                          '  assert configured\n'
                          '  for reply in next(searches): print(reply, flush=True)\n'
                          ' elif line == "quit": break\n')
        engine.chmod(0o755)
        return subprocess.run([str(self.exe), str(engine)], capture_output=True, text=True, timeout=10)

    def test_later_engine_start_failure_joins_ready_threads(self):
        engine = Path(self.tmp.name) / 'ready-engine'
        engine.write_text('#!/usr/bin/env python3\nimport sys\n'
                          'for line in sys.stdin:\n'
                          ' if line.strip() == "usi": print("usiok", flush=True)\n'
                          ' elif line.strip() == "isready": print("readyok", flush=True)\n'
                          ' elif line.strip() == "quit": break\n')
        engine.chmod(0o755)
        result = subprocess.run([str(self.exe), str(engine), str(engine) + '-missing'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('engine not found', result.stderr)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'uses /proc/self/fd')
    def test_missing_engine_start_does_not_leak_pipes(self):
        missing = Path(self.tmp.name) / 'missing-engine'
        result = subprocess.run([str(self.exe), str(missing), '--missing-fd-check'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'uses /proc/self/fd')
    def test_second_pipe_creation_failure_closes_first_pipe(self):
        result = subprocess.run([str(self.exe), '/bin/true', '--pipe-fail-check'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_other_engine_does_not_hold_stdin_pipe_open(self):
        first = Path(self.tmp.name) / 'eof-engine'
        second = Path(self.tmp.name) / 'other-engine'
        marker = Path(self.tmp.name) / 'eof-received'
        first.write_text('#!/usr/bin/env python3\nimport pathlib,sys\n'
                         'for line in sys.stdin:\n'
                         ' if line.strip()=="usi": print("usiok",flush=True)\n'
                         f'pathlib.Path({str(marker)!r}).touch()\n')
        second.write_text('#!/usr/bin/env python3\nimport sys\n'
                          'for line in sys.stdin:\n'
                          ' if line.strip()=="usi": print("usiok",flush=True)\n'
                          ' elif line.strip()=="quit": break\n')
        first.chmod(0o755)
        second.chmod(0o755)
        result = subprocess.run([str(self.exe), str(first), str(second), '--inherit-check'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(marker.exists(), 'first engine did not receive EOF after its owner closed the pipe')

    def test_engine_exit_does_not_kill_parent_with_sigpipe(self):
        engine = Path(self.tmp.name) / 'exit-engine'
        engine.write_text('#!/usr/bin/env python3\nimport sys\n'
                          'sys.stdin.readline()\nprint("usiok", flush=True)\n')
        engine.chmod(0o755)
        result = subprocess.run([str(self.exe), str(engine), '--broken-pipe'],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('failed to write to engine stdin', result.stderr)

    def test_bounds_are_used_and_info_string_is_ignored(self):
        result = self.run_engine([["info depth 5 multipv 1 score cp 100 pv 7g7f",
                                   "info depth 5 multipv 2 score cp 20 pv 2g2f",
                                   "info depth 6 multipv 1 score cp 999 lowerbound pv 7g7f",
                                   "info string score cp 777 pv 3g3f", "bestmove 7g7f"]])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['7g7f 999', '2g2f 20'])

    def test_successful_load_path_containing_error_word(self):
        result = self.run_engine([["info string Start loading the model file, path = C:/Error/model.onnx",
                                   "info string The model file has been loaded, path = C:/Error/model.onnx",
                                   "info score cp 42 pv 7g7f", "bestmove 7g7f"]],
                                 ['info string read engine options, path = C:/Error/eval_options.txt',
                                  'info string loading eval file : C:/Error/nn.bin',
                                  'info string loading progress file : C:/Error/progress.bin',
                                  'info string read book file : C:/Error/book.ybb',
                                  'info string book file fallback : C:/Error/book.db -> C:/Error/book.ybb',
                                  'info string priority book file exists twice. use : C:/Error/book.ybb',
                                  'info string serialized filename = C:/Error/model.bin'])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['7g7f 42'])

    def test_explicit_engine_error_is_still_detected(self):
        result = self.run_engine([["info string Error! : read file error"]])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Engine Error!', result.stderr)
        result = self.run_engine([], ['info string loading progress file : C:/Error/progress.bin',
                                      'Error! : failed to read C:/Error/progress.bin : FileNotFound'])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('FileNotFound', result.stderr)

    def test_critical_engine_error_preserves_reason(self):
        result = self.run_engine([["info string CRITICAL ERROR: Command `go` failed. Reason: missing eval"]])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('missing eval', result.stderr)
        result = self.run_engine([], ['info string CRITICAL ERROR: Command `isready` failed. Reason: missing eval'])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('missing eval', result.stderr)

    def test_missing_exact_score_is_not_silently_accepted(self):
        result = self.run_engine([["info depth 1 nodes 10", "bestmove 7g7f"]])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('without a score', result.stderr)

    def test_bound_only_score_is_accepted(self):
        result = self.run_engine([["info score cp -47 upperbound pv 7g7f", "bestmove 7g7f"]])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['7g7f -47'])

    def test_negative_zero_mate_is_loss(self):
        result = self.run_engine([["info score mate -0 pv 7g7f", "bestmove 7g7f"]])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['7g7f -32000'])

    def test_resignation_can_follow_a_scored_pv(self):
        result = self.run_engine([["info depth 12 multipv 1 score cp -26 upperbound pv 1a1b 2g2f",
                                   "bestmove resign"]])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['1a1b -26'])

    def test_no_move_terminal_response_does_not_fail_search(self):
        for move in ('none', '0000', 'win'):
            with self.subTest(move=move):
                result = self.run_engine([[f'bestmove {move}']])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, '')

    def test_ranking_updates_replace_earlier_candidates(self):
        result = self.run_engine([["info multipv 1 score cp 100 pv 7g7f",
                                   "info multipv 2 score cp 20 pv 2g2f",
                                   "info multipv 1 score cp 120 pv 3g3f",
                                   "info multipv 2 score cp 25 pv 7g7f",
                                   "bestmove 3g3f"]])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['3g3f 120', '7g7f 25'])

    def test_partial_ranking_update_does_not_repeat_a_move(self):
        result = self.run_engine([["info multipv 1 score cp 100 pv 7g7f",
                                   "info multipv 2 score cp 20 pv 2g2f",
                                   "info multipv 1 score cp 120 pv 2g2f",
                                   "bestmove 2g2f"]])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['2g2f 120'])

    def test_bestmove_must_match_scored_pv(self):
        result = self.run_engine([["info score cp 100 pv 7g7f", "bestmove 2g2f"]])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('does not match', result.stderr)

    def test_incomplete_research_falls_back_to_previous_result(self):
        result = self.run_engine([["info multipv 1 score cp 100 pv 7g7f",
                                   "info multipv 2 score cp 95 pv 2g2f", "bestmove 7g7f"],
                                  ["info multipv 1 score cp 10 pv 3g3f", "bestmove 3g3f"]])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['7g7f 100', '2g2f 95'])
        self.assertIn('incomplete MultiPV', result.stderr)

    def test_nodes_are_counted_once_per_search_including_research(self):
        result = self.run_engine([["info nodes 3", "info string nodes 999",
                                   "info multipv 1 nodes 8 score cp 100 pv 7g7f",
                                   "info multipv 2 nodes 8 score cp 95 pv 2g2f", "bestmove 7g7f"],
                                  ["info nodes 12", "info nodes -1",
                                   "info multipv 1 score cp 200 pv 3g3f nodes 999",
                                   "bestmove 3g3f"]])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('searched_nodes=20', result.stderr)

    def test_nodes_fall_back_to_requested_count_when_not_reported(self):
        result = self.run_engine([["info score cp 100 pv 7g7f", "bestmove 7g7f"]])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('searched_nodes=100', result.stderr)

    def test_resignation_during_incomplete_research_keeps_previous_result(self):
        for second_search in (["bestmove resign"],
                              ["info multipv 1 score cp -100 pv 3g3f", "bestmove resign"]):
            with self.subTest(second_search=second_search):
                result = self.run_engine([["info multipv 1 score cp 100 pv 7g7f",
                                           "info multipv 2 score cp 95 pv 2g2f", "bestmove 7g7f"],
                                          second_search])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), ['7g7f 100', '2g2f 95'])


if __name__ == '__main__':
    unittest.main()
