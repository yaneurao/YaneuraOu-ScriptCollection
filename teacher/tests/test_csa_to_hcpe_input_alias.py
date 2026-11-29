import os
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'csa_to_hcpe.py'
sys.path.insert(0, str(SCRIPT.parent))


class CsaInputAliasTests(unittest.TestCase):
    def test_unreadable_input_does_not_replace_existing_output(self):
        import csa_to_hcpe as module
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'games'
            source.mkdir()
            content = 'V2.2\nN+Black\nN-White\nPI\n+\n+7776FU\n%TORYO\n'
            (source / 'a.csa').write_text(content)
            blocked = source / 'b.csa'
            blocked.write_text(content)
            output = root / 'out.hcpe'
            output.write_bytes(b'previous')
            args = SimpleNamespace(input=source, output=output, no_recursive=False,
                                   include_draw=True, out_maxmove=False, filter_moves=0,
                                   filter_rating=0, uniq=False, progress_interval=0, teacher_eval=0)
            read = module.read_csa_text
            def read_or_fail(path):
                if path == blocked:
                    raise PermissionError('cannot read input')
                return read(path)
            with patch.object(module, 'parse_args', return_value=args), \
                 patch.object(module, 'read_csa_text', side_effect=read_or_fail):
                with self.assertRaisesRegex(PermissionError, 'cannot read input'):
                    module.main()
            self.assertEqual(output.read_bytes(), b'previous')
            self.assertFalse(list(root.glob('.out.hcpe.*.tmp')))

    def test_malformed_game_is_skipped_without_hiding_valid_game(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'games'
            source.mkdir()
            (source / 'a.csa').write_text('invalid CSA statement\n')
            (source / 'b.csa').write_text('V2.2\nN+Black\nN-White\nPI\n+\n+7776FU\n%TORYO\n')
            output = root / 'out.hcpe'
            result = subprocess.run([sys.executable, str(SCRIPT), str(source), str(output),
                                     '--filter-moves', '0'], capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('skipped_error 1', result.stdout)
            self.assertEqual(output.stat().st_size, 38)

    def test_recursive_scan_error_does_not_replace_existing_output(self):
        import csa_to_hcpe as module
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'games'
            source.mkdir()
            (source / 'ok.csa').write_text('V2.2\nN+A\nN-B\nPI\n+\n+7776FU\n%TORYO\n')
            blocked = source / 'blocked'
            blocked.mkdir()
            output = root / 'out.hcpe'
            output.write_bytes(b'previous')
            args = SimpleNamespace(input=source, output=output, no_recursive=False,
                                   include_draw=True, out_maxmove=False, filter_moves=0,
                                   filter_rating=0, uniq=False, progress_interval=0, teacher_eval=0)
            original_scandir = os.scandir
            def scandir(path):
                if Path(path) == blocked:
                    raise PermissionError('cannot scan blocked directory')
                return original_scandir(path)
            with patch.object(module, 'parse_args', return_value=args), \
                 patch.object(module.os, 'scandir', side_effect=scandir):
                with self.assertRaisesRegex(PermissionError, 'cannot scan'):
                    module.main()
            self.assertEqual(output.read_bytes(), b'previous')

    def test_rating_filter_uses_same_file_snapshot_as_moves(self):
        import csa_to_hcpe as module
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'game.csa', root / 'output.hcpe'
            original = ("V2.2\nN+Black\nN-White\n'black_rate: 4000\n'white_rate: 4100\n"
                        'PI\n+\n+7776FU\n%TORYO\n')
            replacement = original.replace('4000', '1000').replace('4100', '1000')
            source.write_text(original)
            args = SimpleNamespace(input=source, output=output, no_recursive=False,
                                   include_draw=True, out_maxmove=False, filter_moves=0,
                                   filter_rating=3800, uniq=False, progress_interval=0, teacher_eval=0)
            read = module.read_csa_text
            def read_then_replace(path):
                text = read(path)
                path.write_text(replacement)
                return text
            with patch.object(module, 'parse_args', return_value=args), \
                 patch.object(module, 'read_csa_text', side_effect=read_then_replace) as read_once:
                module.main()
            self.assertEqual(read_once.call_count, 1)
            self.assertEqual(output.stat().st_size, module.HCPE.itemsize)

    def test_failed_game_does_not_hide_a_later_duplicate(self):
        import cshogi
        import csa_to_hcpe as module
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'games.csa', root / 'output.hcpe'
            source.write_text('fixture')
            board = cshogi.Board()
            game = SimpleNamespace(endgame='%TORYO', moves=[board.move_from_usi('7g7f')],
                                   sfen=board.sfen(), win=cshogi.BLACK_WIN)
            args = SimpleNamespace(input=source, output=output, no_recursive=False,
                                   include_draw=True, out_maxmove=False, filter_moves=0,
                                   filter_rating=0, uniq=True, progress_interval=0, teacher_eval=0)
            real_write = module.write_game_hcpe
            attempts = []
            def fail_then_write(kif, stream, teacher_eval):
                attempts.append(kif)
                if len(attempts) == 1:
                    raise ValueError('bad game')
                return real_write(kif, stream, teacher_eval)
            with patch.object(module, 'parse_args', return_value=args), \
                 patch.object(module, 'parse_csa_games', return_value=[game, game]), \
                 patch.object(module, 'write_game_hcpe', side_effect=fail_then_write):
                module.main()
            self.assertEqual(len(attempts), 2)
            self.assertEqual(output.stat().st_size, module.HCPE.itemsize)

    def test_max_moves_requires_opt_in_and_writes_draw_result(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'game.csa', root / 'out.hcpe'
            source.write_text('V2.2\nN+Black\nN-White\nPI\n+\n+7776FU\n%MAX_MOVES\n')
            for enabled in (False, True):
                args = [sys.executable, str(SCRIPT), str(source), str(output), '--filter-moves', '0']
                if enabled:
                    args.append('--out_maxmove')
                result = subprocess.run(args, capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(output.stat().st_size, 38 if enabled else 0)
                if enabled:
                    sys.path.insert(0, str(SCRIPT.parents[1] / 'CommonLib'))
                    import numpy as np
                    from TeacherFormatLib import HCPE
                    self.assertEqual(np.fromfile(output, dtype=HCPE)['gameResult'].tolist(), [0])

    def test_multistatement_games_keep_moves_results_and_rating_sections(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'games.csa', root / 'out.hcpe'
            source.write_text("V2.2,N+Black,N-White\n'black_rate: 4000\n'white_rate: 4100\n"
                              "PI,+,+7776FU,T1,-3334FU,T1,%TORYO,/\n"
                              "V2.2,N+Other,N-White\n'black_rate: 1000\n'white_rate: 1000\n"
                              "PI,+,+2726FU,T1,-8384FU,T1,%TORYO\n")
            result = subprocess.run([sys.executable, str(SCRIPT), str(source), str(output),
                                     '--filter-rating', '3800', '--filter-moves', '0'],
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('games 2', result.stdout)
            self.assertIn('output_games 1', result.stdout)
            self.assertEqual(output.stat().st_size, 2 * 38)
            sys.path.insert(0, str(SCRIPT.parents[1] / 'CommonLib'))
            import cshogi
            import numpy as np
            from TeacherFormatLib import HCPE
            records = np.fromfile(output, dtype=HCPE)
            self.assertEqual(records['gameResult'].tolist(), [cshogi.WHITE_WIN, cshogi.WHITE_WIN])

    def test_initial_eval_comment_does_not_crash_converter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'game.csa', root / 'out.hcpe'
            source.write_text("V2.2\nN+Alice\nN-Bob\nPI\n+\n'** 100\n+7776FU\n%TORYO\n")
            result = subprocess.run([sys.executable, str(SCRIPT), str(source), str(output),
                                     '--filter-moves', '0'], capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(output.stat().st_size, 38)

    def test_rating_filter_uses_each_game_header_in_multigame_file(self):
        for first, second in ((4000, 1000), (1000, 4000), (4000, None)):
            with self.subTest(first=first, second=second), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output = root / 'games.csa', root / 'out.hcpe'
                def game(rating):
                    ratings = '' if rating is None else f"'black_rate: {rating}\n'white_rate: {rating}\n"
                    return f'V2.2\nN+Black\nN-White\nPI\n+\n{ratings}+7776FU\n%TORYO\n'
                source.write_text(game(first) + '/\n' + game(second))
                result = subprocess.run([sys.executable, str(SCRIPT), str(source), str(output),
                                         '--filter-rating', '3800', '--filter-moves', '0'],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('games 2', result.stdout)
                self.assertIn('output_games 1', result.stdout)
                self.assertEqual(output.stat().st_size, 38)

    def test_rating_filter_reads_comments_after_side_to_move(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'game.csa', root / 'out.hcpe'
            source.write_text("V2.2\nN+Black\nN-White\nPI\n+\n'black_rate: 4000\n"
                              "'white_rate: 4100\n+7776FU\n%TORYO\n")
            result = subprocess.run([sys.executable, str(SCRIPT), str(source), str(output),
                                     '--filter-rating', '3800', '--filter-moves', '0'],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('output_games 1', result.stdout)
            self.assertEqual(output.stat().st_size, 38)

    def test_nonfinite_rating_is_not_accepted_by_filter(self):
        for rating in ('nan', 'inf', '-inf'):
            with self.subTest(rating=rating), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output = root / 'game.csa', root / 'out.hcpe'
                source.write_text("V2.2\nN+Black\nN-White\n'black_rate: " + rating +
                                  "\n'white_rate: 4100\nPI\n+\n+7776FU\n%TORYO\n")
                result = subprocess.run([sys.executable, str(SCRIPT), str(source), str(output),
                                         '--filter-rating', '3800', '--filter-moves', '0'],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('skipped_missing_rating 1', result.stdout)
                self.assertEqual(output.stat().st_size, 0)

    def test_invalid_filter_and_eval_are_rejected_without_touching_output(self):
        for args in (('--filter-rating', 'nan'), ('--filter-rating', '-1'),
                     ('--teacher-eval', '32768'), ('--teacher-eval', '-32769')):
            with self.subTest(args=args), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output = root / 'game.csa', root / 'out.hcpe'
                source.write_text('game')
                output.write_bytes(b'previous')
                result = subprocess.run([sys.executable, str(SCRIPT), str(source), str(output), *args],
                                        capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(output.read_bytes(), b'previous')

    def test_output_write_error_is_not_reported_as_skipped_game(self):
        spec = importlib.util.spec_from_file_location('csa_to_hcpe_test', SCRIPT)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'game.csa', root / 'output.hcpe'
            source.write_text('game')
            output.write_bytes(b'previous')
            args = SimpleNamespace(input=source, output=output, no_recursive=False,
                                   include_draw=True, out_maxmove=False, filter_moves=0,
                                   filter_rating=0, uniq=False, progress_interval=0, teacher_eval=0)
            game = SimpleNamespace(endgame='%TORYO', moves=[1])
            with patch.object(module, 'parse_args', return_value=args), \
                 patch.object(module, 'parse_csa_games', return_value=[game]), \
                 patch.object(module, 'write_game_hcpe', side_effect=OSError('disk full')):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    module.main()
            self.assertEqual(output.read_bytes(), b'previous')
            self.assertFalse(list(root.glob('.output.hcpe.*.tmp')))

    def test_successful_conversion_publishes_complete_output(self):
        import cshogi
        import csa_to_hcpe as module
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'game.csa', root / 'output.hcpe'
            source.write_text('game')
            output.write_bytes(b'previous')
            args = SimpleNamespace(input=source, output=output, no_recursive=False,
                                   include_draw=True, out_maxmove=False, filter_moves=0,
                                   filter_rating=0, uniq=False, progress_interval=0, teacher_eval=0)
            board = cshogi.Board()
            game = SimpleNamespace(endgame='%TORYO', moves=[board.move_from_usi('7g7f')],
                                   sfen=board.sfen(), win=1)
            with patch.object(module, 'parse_args', return_value=args), \
                 patch.object(module, 'parse_csa_games', return_value=[game]):
                module.main()
            self.assertEqual(output.stat().st_size, module.HCPE.itemsize)

    def test_output_alias_does_not_destroy_csa(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'game.csa'
            alias = root / 'output.hcpe'
            source.write_bytes(b'V2.2\nN+Black\nN-White\n')
            for kind in ('same', 'hardlink', 'symlink'):
                with self.subTest(kind=kind):
                    if alias.exists() or alias.is_symlink():
                        alias.unlink()
                    output = source if kind == 'same' else alias
                    if kind == 'hardlink':
                        os.link(source, alias)
                    elif kind == 'symlink':
                        try:
                            alias.symlink_to(source)
                        except OSError:
                            continue
                    result = subprocess.run([sys.executable, str(SCRIPT), str(root), str(output)],
                                            capture_output=True, text=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('output must not be the same file', result.stderr)
                    self.assertEqual(source.read_bytes(), b'V2.2\nN+Black\nN-White\n')
