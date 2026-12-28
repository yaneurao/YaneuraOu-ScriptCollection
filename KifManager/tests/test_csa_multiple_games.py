from pathlib import Path
import sys
import random
import subprocess
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import kif_extractor_common as extractor


class MultipleCsaGamesTest(unittest.TestCase):
    def test_malformed_statement_only_drops_its_own_game(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'games.csa'
            path.write_text(self.make_game('Alice', 'Bob', 4000, 100, '+7776FU') +
                            '/\nV2.2\nN+Broken\nN-Game\nBAD\n/\n' +
                            self.make_game('Carol', 'Dave', 4500, -50, '+2726FU'))
            games = extractor.parse_csa(path, include_eval_records=True)
            self.assertEqual([(g.black, g.black_rating, g.moves[0], g.eval_records[0].value)
                              for g in games],
                             [('Alice', 4000, '7g7f', 100), ('Carol', 4500, '2g2f', -50)])
            output = root / 'result.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate')
            self.assertEqual(stats.selected, 2)
            self.assertEqual(output.read_text().splitlines(),
                             ['startpos moves 7g7f 3c3d', 'startpos moves 2g2f 3c3d'])

    def test_single_game_date_and_ratings_ignore_empty_sections(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'wdoor+20250101120000.csa'
            game = ("V2.2\nN+Alice\nN-Bob\n$START_TIME:2026/01/02 12:00:00\n"
                    "'black_rate: 4000\n'white_rate: 4100\nPI\n+\n+7776FU\n%TORYO\n")
            for prefix, suffix in [('', '/\n'), ('/\n', '/\n\n'), ("'intro\n/\n", "/\n'footer\n")]:
                with self.subTest(prefix=prefix, suffix=suffix):
                    source.write_text(prefix + game + suffix)
                    self.assertFalse(extractor.csa_has_multiple_games(source))
                    self.assertEqual(extractor.read_csa_header(source).black, 'Alice')
                    self.assertEqual(len(list(extractor.iter_csa_headers(source))), 1)
                    output = root / 'result.txt'
                    for year, expected in [('2025', 1), ('2026', 0)]:
                        stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                                        start_date=year, end_date=year,
                                                        min_rating=3800, require_rating=True)
                        self.assertEqual(stats.selected, expected)

    def test_damaged_game_is_rejected_before_native_parser(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "game.csa"
            for prefix in ("'broken\x00\x00\n", "PI,+,T0,", "N+A,N-B,+,"):
                with self.subTest(prefix=prefix):
                    source.write_text(prefix + "+7776FU,T1,%TORYO\n")
                    with patch.object(extractor, "CSA") as parser:
                        with self.assertRaises(extractor.ParseError):
                            extractor.parse_csa(source)
                        parser.Parser.parse_str.assert_not_called()
                    source.write_text(source.read_text() + "/\n" +
                                      self.make_game('Alice', 'Bob', 4000, 100, '+7776FU'))
                    self.assertEqual([game.black for game in extractor.parse_csa(source)], ['Alice'])

    def test_unparsed_move_is_not_written_as_none(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'game.csa'
            source.write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7775FU\n%TORYO\n')
            with self.assertRaisesRegex(extractor.ParseError, 'invalid CSA move'):
                extractor.parse_csa(source)
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output)
            self.assertEqual(stats.skipped_parse, 1)
            self.assertEqual(output.read_text(), '')

    def test_bad_move_does_not_hide_other_csa_games(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'games.csa'
            def game(black, white, move):
                return f'V2.2\nN+{black}\nN-{white}\nPI\n+\n{move}\n%TORYO\n'
            source.write_text(game('Alice', 'Bob', '+7776FU') + '/\n'
                              + game('Bad', 'Game', '+7775FU') + '/\n'
                              + game('Carol', 'Dave', '+2726FU'))
            games = extractor.parse_csa(source)
            self.assertEqual([(g.black, g.moves) for g in games],
                             [('Alice', ['7g7f']), ('Carol', ['2g2f'])])
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output)
            self.assertEqual(stats.selected, 2)
            self.assertEqual(output.read_text().splitlines(),
                             ['startpos moves 7g7f', 'startpos moves 2g2f'])

    def test_csa_move_after_terminal_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'game.csa'
            source.write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n'
                              '+7776FU\n%TORYO\n-3334FU\n')
            with self.assertRaisesRegex(extractor.ParseError, 'CSA move after game end'):
                extractor.parse_csa(source)
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output)
            self.assertEqual(stats.skipped_parse, 1)
            self.assertEqual(output.read_text(), '')

    def test_csa_move_after_terminal_does_not_hide_other_games(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'games.csa'
            source.write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n-3334FU\n/\n'
                              'V2.2\nN+Carol\nN-Dave\nPI\n+\n+2726FU\n%TORYO\n')
            games = extractor.parse_csa(source)
            self.assertEqual([(game.black, game.moves) for game in games], [('Carol', ['2g2f'])])

    def test_csa_comment_after_terminal_is_allowed(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'game.csa'
            source.write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n'
                              "'post-game comment\n")
            self.assertEqual(extractor.parse_csa(source)[0].moves, ['7g7f'])

    def test_generated_multigame_csa_preserves_moves_and_evaluations(self):
        rng = random.Random(421)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'games.csa'
            exporter = extractor.CSA.Exporter(str(source), encoding='utf-8')
            expected = []
            try:
                for game_index in range(12):
                    board = extractor.cshogi.Board()
                    exporter.info(board, names=[f'A{game_index}', f'B{game_index}'], version='V2.2')
                    moves, evaluations = [], []
                    for ply in range(30):
                        legal_moves = list(board.legal_moves)
                        if not legal_moves:
                            break
                        move = rng.choice(legal_moves)
                        value = game_index * 100 + ply
                        moves.append(extractor.cshogi.move_to_usi(move))
                        evaluations.append((board.turn, value))
                        exporter.move(move, comment=f'** {value}')
                        board.push(move)
                    exporter.endgame('%TORYO')
                    expected.append((moves, evaluations))
            finally:
                exporter.close()
            games = extractor.parse_csa(source, include_eval_records=True)
            self.assertEqual(len(games), len(expected))
            for index, (game, (moves, evaluations)) in enumerate(zip(games, expected)):
                with self.subTest(game=index):
                    self.assertEqual((game.black, game.white), (f'A{index}', f'B{index}'))
                    self.assertEqual(game.moves, moves)
                    self.assertEqual([(r.side, r.value) for r in game.eval_records], evaluations)

    def test_non_finite_ratings_do_not_pass_rating_filter(self):
        html = ('<table class="player-rating"><tr><td>Alice</td><td>inf</td></tr>'
                '<tr><td>Bob</td><td>4000</td></tr></table>')
        self.assertEqual(extractor.parse_floodgate14_rating_text(html), {'bob': 4000})
        for value in ('inf', '-inf', 'nan', '1e999'):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / 'game.csa'
                source.write_text(f"V2.2\nN+Alice\nN-Bob\n'black_rate: {value}\n"
                                  f"'white_rate: {value}\nPI\n+\n+7776FU\n%TORYO\n")
                self.assertIsNone(extractor.optional_float(value))
                ratings = extractor.collect_high_rating_players_from_headers(
                    [source], thresholds=[3800], year_filter=None, date_filter=None, verbose=False)
                self.assertEqual(ratings[3800], set())
                output = root / 'output.txt'
                stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                                 min_rating=3800, require_rating=True)
                self.assertEqual(stats.selected, 0)
                self.assertEqual(output.read_text(), '')

    def test_negative_reversal_threshold_uses_absolute_value(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'game.csa'
            source.write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n'
                              "'** 10\n-3334FU\n+2726FU\n'** -10\n%TORYO\n")
            game = extractor.parse_csa(source, include_eval_records=True)[0]
            self.assertFalse(extractor.reversal_passes(game, 300))
            self.assertFalse(extractor.reversal_passes(game, -300))
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, reversal_threshold=-300)
            self.assertEqual(stats.selected, 0)
            self.assertEqual(output.read_text(), '')
            source.write_text(source.read_text().replace("'** 10", "'** 500"))
            game = extractor.parse_csa(source, include_eval_records=True)[0]
            self.assertTrue(extractor.reversal_passes(game, 300))
            self.assertTrue(extractor.reversal_passes(game, -300))

    def test_evaluation_marker_does_not_extract_unrelated_numbers(self):
        for line in ("'** depth 500", "'評価値不明 深さ 500", "'info score cp 2.5 depth 500"):
            with self.subTest(line=line):
                self.assertIsNone(extractor.parse_eval_from_comment(line))
        for line in ("'** -250 7g7f", "'評価値： -250", "'評価値 = -250"):
            with self.subTest(line=line):
                self.assertEqual(extractor.parse_eval_from_comment(line), -250)

    def test_score_cp_without_value_does_not_use_depth_as_evaluation(self):
        self.assertIsNone(extractor.parse_eval_from_comment("'info score cp unknown depth 500"))
        self.assertIsNone(extractor.parse_eval_from_comment("'info score cp mate 3 depth 500"))
        self.assertEqual(extractor.parse_eval_from_comment("'info score cp -250 depth 40"), -250)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'game.csa'
            source.write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n'
                              "'** -500\n-3334FU\n+2726FU\n"
                              "'info score cp unknown depth 500\n%TORYO\n")
            game = extractor.parse_csa(source, include_eval_records=True)[0]
            self.assertEqual([(record.side, record.value) for record in game.eval_records],
                             [(extractor.cshogi.BLACK, -500)])
            self.assertFalse(extractor.reversal_passes(game, 300))

    def test_score_cp_comments_accept_case_and_whitespace(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'game.csa'
            source.write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n'
                              "'SCORE   CP 500\n-3334FU\n+2726FU\n"
                              "'Score\tCP -500\n%TORYO\n")
            game = extractor.parse_csa(source, include_eval_records=True)[0]
            self.assertEqual([(record.side, record.value) for record in game.eval_records],
                             [(extractor.cshogi.BLACK, 500), (extractor.cshogi.BLACK, -500)])
            self.assertTrue(extractor.reversal_passes(game, 300))
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, reversal_threshold=300)
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().splitlines(), ['startpos moves 7g7f 3c3d 2g2f'])

    def test_comma_separated_statements_preserve_moves_and_game_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'games.csa'
            source.write_text(
                "V2.2,N+Alice,N-Bob\n'black_rate: 4000\n'white_rate: 4100\n"
                "PI,+,+7776FU,T1,-3334FU,T2,%TORYO,/\n"
                "V2.2,N+Carol,N-Dave\n'black_rate: 4200\n'white_rate: 4300\n"
                "PI,+,+2726FU,T1,-8384FU,T2\n'** 50, comment\n%TORYO\n")
            games = extractor.parse_csa(source, include_eval_records=True)
            self.assertEqual([(g.black, g.white, g.moves) for g in games], [
                ('Alice', 'Bob', ['7g7f', '3c3d']), ('Carol', 'Dave', ['2g2f', '8c8d'])])
            self.assertEqual([g.black_rating for g in games], [4000, 4200])
            self.assertEqual([(r.side, r.value) for r in games[1].eval_records],
                             [(extractor.cshogi.WHITE, 50)])
            self.assertTrue(extractor.csa_has_multiple_games(source))
            headers = list(extractor.iter_csa_headers(source, require_date=False))
            self.assertEqual([(h.black, h.white, h.black_rating) for h in headers],
                             [('Alice', 'Bob', 4000), ('Carol', 'Dave', 4200)])
            output = root / 'think.txt'
            stats = extractor.run_extractor(root, output)
            self.assertEqual(stats.selected, 2)
            self.assertEqual(output.read_text().splitlines(),
                             ['startpos moves 7g7f 3c3d', 'startpos moves 2g2f 8c8d'])

    def test_tsumi_winner_is_detected_only_for_a_checkmated_position(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'mate.csa'
            board = extractor.cshogi.Board('4k4/9/4G4/9/9/9/9/9/4K4 b R 1')
            exporter = extractor.CSA.Exporter(str(source))
            exporter.info(board, names=['Alice', 'Bob'])
            exporter.move(board.move_from_usi('R*1a'))
            exporter.endgame('%TSUMI')
            exporter.close()
            game = extractor.parse_csa(source, allow_non_startpos=True)[0]
            self.assertEqual(game.winner, extractor.cshogi.BLACK)
            self.assertTrue(extractor.losing_player_in_rating_set(game, {'bob'}))
            source.write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TSUMI\n')
            self.assertIsNone(extractor.parse_csa(source)[0].winner)

    def test_hikiwake_is_included_by_drawing_player_filter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game = ("V2.2\nN+Alice\nN-Bob\n'black_rate: 4000\n'white_rate: 1000\n"
                    'PI\n+\n+7776FU\n')
            (root / 'draw.csa').write_text(game + '%HIKIWAKE\n')
            (root / 'interrupted.csa').write_text(game.replace('+7776FU', '+2726FU') + '%CHUDAN\n')
            parsed = extractor.parse_csa(root / 'draw.csa')[0]
            self.assertTrue(parsed.draw)
            self.assertIsNone(parsed.winner)
            self.assertFalse(extractor.parse_csa(root / 'interrupted.csa')[0].draw)
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                            drawing_player_min_rating=3800)
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().splitlines(), ['startpos moves 7g7f'])

    def test_unsupported_initial_position_does_not_hide_other_games(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'games.csa'
            handicap = 'V2.2\nN+Handicap\nN-White\nPI82HI\n-\n-3334FU\n%TORYO\n'
            normal = self.make_game('Alice', 'Bob', 4000, 100, '+7776FU')
            for text in (handicap + '/\n' + normal, normal + '/\n' + handicap):
                with self.subTest(text=text):
                    source.write_text(text)
                    games = extractor.parse_csa(source)
                    self.assertEqual([(g.black, g.white, g.moves) for g in games],
                                     [('Alice', 'Bob', ['7g7f', '3c3d'])])
                    output = root / 'output.txt'
                    stats = extractor.run_extractor(root, output)
                    self.assertEqual(stats.skipped_parse, 0)
                    self.assertEqual(output.read_text().splitlines(), ['startpos moves 7g7f 3c3d'])
            source.write_text(handicap)
            with self.assertRaisesRegex(extractor.ParseError, 'unsupported initial position'):
                extractor.parse_csa(source)

    def test_unnamed_game_does_not_hide_other_named_games(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'games.csa'
            unnamed = 'V2.2\nPI\n+\n+7776FU\n%TORYO\n'
            source.write_text(unnamed + '/\n' + self.make_game('Alice', 'Bob', 4000, 100, '+2726FU'))
            games = extractor.parse_csa(source, require_names=True)
            self.assertEqual([(g.black, g.white) for g in games], [('Alice', 'Bob')])

    def test_moves_headers_and_evals_use_same_file_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'games.csa'
            original = self.make_game('Alice', 'Bob', 4000, 100, '+7776FU')
            replacement = self.make_game('Alice', 'Bob', 1000, -500, '+7776FU')
            for multiple in (False, True):
                with self.subTest(multiple=multiple):
                    contents = original + ('/\n' + original if multiple else '')
                    source.write_text(replacement + ('/\n' + replacement if multiple else ''))
                    with patch.object(extractor, 'read_text', side_effect=[contents, replacement]) as read:
                        games = extractor.parse_csa(source, include_eval_records=True)
                    self.assertEqual(read.call_count, 1)
                    self.assertTrue(all(game.black_rating == 4000 and
                                        [record.value for record in game.eval_records] == [100]
                                        for game in games))

    def test_empty_game_does_not_hide_other_games(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'games.csa'
            source.write_text("V2.2\nN+EmptyA\nN-EmptyB\nPI\n+\n/\n"
                              + self.make_game('Alice', 'Bob', 4000, 10, '+7776FU') + '/\n'
                              + "V2.2\nPI\n+\n/\n"
                              + self.make_game('Carol', 'Dave', 4500, 20, '+2726FU'))
            games = extractor.parse_csa(source, include_eval_records=True)
            self.assertEqual([(game.black, game.white, game.moves) for game in games], [
                ('Alice', 'Bob', ['7g7f', '3c3d']), ('Carol', 'Dave', ['2g2f', '3c3d'])])
            output = root / 'think.txt'
            stats = extractor.run_extractor(root, output)
            self.assertEqual(stats.skipped_parse, 0)
            self.assertEqual(output.read_text().splitlines(),
                             ['startpos moves 7g7f 3c3d', 'startpos moves 2g2f 3c3d'])

    def test_header_scan_keeps_game_boundaries_when_a_game_has_no_moves(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'games.csa'
            source.write_text("V2.2\nN+EmptyA\nN-EmptyB\nPI\n+\n/\n"
                              + self.make_game('Alice', 'Bob', 4000, 10, '+7776FU') + '/\n'
                              + self.make_game('Carol', 'Dave', 4500, 20, '+2726FU'))
            headers = list(extractor.iter_csa_headers(source, require_date=False))
            self.assertEqual([(h.black, h.white, h.black_rating) for h in headers], [
                ('EmptyA', 'EmptyB', None), ('Alice', 'Bob', 4000), ('Carol', 'Dave', 4500)])
            first = extractor.read_csa_header(source, require_date=False)
            self.assertEqual((first.black, first.white, first.black_rating), ('EmptyA', 'EmptyB', None))
            ratings = extractor.collect_high_rating_players_from_headers(
                [source], thresholds=[3800], year_filter=None, date_filter=None, verbose=False)
            self.assertEqual(ratings[3800], {'alice', 'bob', 'carol', 'dave'})

    def test_header_scan_stops_at_move_with_inline_time(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'games.csa'
            source.write_text("V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU,T1\n"
                              "'black_rate: 4000\n'white_rate: 4100\n%TORYO\n/\n"
                              + self.make_game('Carol', 'Dave', 2000, 100, '+2726FU'))
            headers = list(extractor.iter_csa_headers(source, require_date=False))
            self.assertEqual(len(headers), 2)
            self.assertEqual((headers[0].black, headers[0].white,
                              headers[0].black_rating, headers[0].white_rating),
                             ('Alice', 'Bob', None, None))
            self.assertEqual((headers[1].black, headers[1].white,
                              headers[1].black_rating, headers[1].white_rating),
                             ('Carol', 'Dave', 2000, 2010))

    def test_post_move_eval_belongs_to_move_and_includes_last_move(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'game.csa'
            source.write_text("V2.2\nN+Alice\nN-Bob\nPI\n+\n"
                              "+7776FU\nT1\n'** 500 -3334FU\n"
                              "-3334FU\nT1\n'** 0 +2726FU\n"
                              "+2726FU\nT1\n'** -500 -8384FU\n%TORYO\n")
            game = extractor.parse_csa(source, include_eval_records=True)[0]
            self.assertEqual([(record.side, record.value) for record in game.eval_records],
                             [(extractor.cshogi.BLACK, 500), (extractor.cshogi.WHITE, 0),
                              (extractor.cshogi.BLACK, -500)])
            self.assertTrue(extractor.reversal_passes(game, 300))

    def test_latest_eval_of_a_move_wins_and_result_comment_is_ignored(self):
        records = extractor.extract_csa_eval_records_from_lines([
            "'** 10", '+7776FU', "'** 20", "'** 30", '%TORYO', "'** -999"])
        self.assertEqual([(record.side, record.value) for record in records],
                         [(extractor.cshogi.BLACK, 30)])

    def test_floodgate_rating_collection_includes_later_games(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'games.csa'
            source.write_text(self.make_game('Other', 'First', 1000, 100, '+7776FU') + '/\n' +
                              self.make_game('Alice', 'Bob', 4000, -500, '+2726FU'))
            players = extractor.collect_high_rating_players_from_headers(
                [source], thresholds=[3800], year_filter=None, date_filter=None, verbose=False)
            self.assertEqual(players[3800], {'alice', 'bob'})
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                            min_rating=3800, require_rating=True)
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().splitlines(), ['startpos moves 2g2f 3c3d'])

    def test_initial_eval_comment_does_not_crash_cshogi(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'games.csa'
            game = ("V2.2\nN+Alice\nN-Bob\nPI\n+\n'** 100\n"
                    "+7776FU\n%TORYO\n")
            source.write_text(game + '/\n' + game)
            script_dir = Path(__file__).resolve().parents[1] / 'scripts'
            code = ("import sys; sys.path.insert(0, sys.argv[1]); "
                    "from pathlib import Path; import kif_extractor_common as e; "
                    "g=e.parse_csa(Path(sys.argv[2]), include_eval_records=True); "
                    "assert len(g)==2 and all([r.value for r in x.eval_records]==[100] for x in g)")
            result = subprocess.run([sys.executable, '-c', code, str(script_dir), str(source)],
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)

    def make_game(self, black, white, rating, value, move):
        return (f"V2.2\nN+{black}\nN-{white}\n'black_rate: {rating}\n"
                f"'white_rate: {rating + 10}\nPI\n+\n{move}\n'** {value}\n-3334FU\n%TORYO\n")

    def test_second_game_is_not_filtered_out_by_first_game_header(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            records = root / 'records'
            records.mkdir()
            source = records / 'games.csa'
            source.write_text(self.make_game('Other', 'First', 1000, 100, '+7776FU') + '/\n' +
                              self.make_game('Alice', 'Second', 4000, -500, '+2726FU'))
            players = root / 'players.txt'
            players.write_text('Alice\n')
            output = root / 'output.txt'
            stats = extractor.run_extractor(records, output, either_player_list=players)
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().splitlines(), ['startpos moves 2g2f 3c3d'])

    def test_ratings_and_eval_comments_belong_to_each_game(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'games.csa'
            source.write_text(self.make_game('Other', 'First', 1000, 100, '+7776FU') + '/\n' +
                              self.make_game('Alice', 'Second', 4000, -500, '+2726FU'))
            first, second = extractor.parse_csa(source, include_eval_records=True)
            self.assertEqual((first.black_rating, first.white_rating), (1000, 1010))
            self.assertEqual((second.black_rating, second.white_rating), (4000, 4010))
            self.assertEqual([r.value for r in first.eval_records], [100])
            self.assertEqual([r.value for r in second.eval_records], [-500])


if __name__ == '__main__':
    unittest.main()
