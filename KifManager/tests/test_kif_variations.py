import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import kif_extractor_common as extractor


class KifVariationsTest(unittest.TestCase):
    def test_mainline_nested_variation_and_sibling_variation(self):
        for separator in ('：', ':'):
            with self.subTest(separator=separator), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                source = root / 'game.kif'
                source.write_text(
                    '先手：Alice\n後手：Bob\n手合割：平手\n'
                    '手数----指手---------消費時間--\n'
                    '1 ７六歩(77)\n2 ３四歩(33)\n3 ２六歩(27)\n'
                    f'\n変化{separator}2手\n2 ８四歩(83)\n3 ２六歩(27)\n'
                    f'\n変化{separator}3手\n3 ６六歩(67)\n'
                    f'\n変化{separator}2手\n2 ４四歩(43)\n3 ２六歩(27)\n',
                    encoding='utf-8',
                )
                output = root / 'output.txt'
                stats = extractor.run_extractor(root, output, allow_non_startpos=True)
                self.assertEqual(stats.skipped_parse, 0)
                self.assertEqual(output.read_text().splitlines(), [
                    'startpos moves 7g7f 3c3d 2g2f',
                    'startpos moves 7g7f 8c8d 2g2f',
                    'startpos moves 7g7f 8c8d 6g6f',
                    'startpos moves 7g7f 4c4d 2g2f',
                ])

    def test_later_variation_falls_back_to_parent_when_previous_branch_is_short(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / 'game.kif'
            source.write_text(
                '手合割：平手\n1 ７六歩(77)\n** 10\n2 ３四歩(33)\n** 20\n'
                '3 ２六歩(27)\n** 30\n4 ８四歩(83)\n5 ２五歩(26)\n'
                '変化：2手\n2 ８四歩(83)\n** 99\n'
                '変化：4手\n4 ４四歩(43)\n** 40\n', encoding='utf-8')
            games = extractor.parse_kif(source, include_eval_records=True, require_names=False)
            self.assertEqual([game.moves for game in games], [
                ['7g7f', '3c3d', '2g2f', '8c8d', '2f2e'],
                ['7g7f', '8c8d'],
                ['7g7f', '3c3d', '2g2f', '4c4d']])
            self.assertEqual([record.value for record in games[2].eval_records], [10, 20, 30, 40])

    def test_later_variation_falls_back_to_nearest_viable_nested_parent(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / 'game.kif'
            source.write_text(
                '手合割：平手\n1 ７六歩(77)\n2 ３四歩(33)\n3 ２六歩(27)\n'
                '4 ８四歩(83)\n5 ２五歩(26)\n'
                '変化：2手\n2 ８四歩(83)\n3 ２六歩(27)\n4 ３四歩(33)\n5 ２五歩(26)\n'
                '変化：3手\n3 ６六歩(67)\n'
                '変化：5手\n5 ７八金(69)\n', encoding='utf-8')
            games = extractor.parse_kif(source, require_names=False)
            self.assertEqual(games[-1].moves, ['7g7f', '8c8d', '2g2f', '3c3d', '6i7h'])

    def test_variation_falls_back_when_move_is_illegal_in_recent_branch(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / 'game.kif'
            source.write_text(
                '手合割：平手\n1 ７六歩(77)\n** 10\n2 ３四歩(33)\n** 20\n'
                '3 ２六歩(27)\n** 30\n4 ８四歩(83)\n5 ２五歩(26)\n'
                '変化：2手\n2 ８四歩(83)\n** 99\n3 ２六歩(27)\n4 ４四歩(43)\n'
                '変化：4手\n4 ８四歩(83)\n** 40\n', encoding='utf-8')
            games = extractor.parse_kif(source, include_eval_records=True, require_names=False)
            self.assertEqual(games[-1].moves, ['7g7f', '3c3d', '2g2f', '8c8d'])
            self.assertEqual([record.value for record in games[-1].eval_records], [10, 20, 30, 40])

    def test_invalid_variation_still_fails_if_no_parent_is_valid(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / 'game.kif'
            source.write_text(
                '手合割：平手\n1 ７六歩(77)\n2 ３四歩(33)\n3 ２六歩(27)\n4 ８四歩(83)\n'
                '変化：2手\n2 ８四歩(83)\n3 ２六歩(27)\n4 ４四歩(43)\n'
                '変化：4手\n4 ７六歩(77)\n', encoding='utf-8')
            with self.assertRaises(extractor.ParseError):
                extractor.parse_kif(source, require_names=False)

    def test_variations_inherit_only_parent_evaluations_before_branch(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / 'game.kif'
            source.write_text(
                '先手：Alice\n後手：Bob\n手合割：平手\n'
                '1 ７六歩(77)\n** 100\n2 ３四歩(33)\n** 200\n'
                '変化：2手\n2 ８四歩(83)\n** -300\n', encoding='utf-8')
            games = extractor.parse_kif(source, include_eval_records=True)
            self.assertEqual([[r.value for r in game.eval_records] for game in games],
                             [[100, 200], [100, -300]])

    def test_invalid_variation_does_not_produce_partial_game(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / 'game.kif'
            source.write_text('手合割：平手\n1 ７六歩(77)\n変化：3手\n3 ２六歩(27)\n', encoding='utf-8')
            with self.assertRaisesRegex(extractor.ParseError, 'missing parent'):
                extractor.parse_kif(source, require_names=False)

    def test_missing_move_number_is_not_silently_renumbered(self):
        for content in (
            '手合割：平手\n1 ７六歩(77)\n3 ３四歩(33)\n',
            '手合割：平手\n1 ７六歩(77)\n2 ３四歩(33)\n'
            '変化：2手\n2 ８四歩(83)\n4 ２六歩(27)\n',
        ):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as d:
                source = Path(d) / 'game.kif'
                source.write_text(content, encoding='utf-8')
                with self.assertRaisesRegex(extractor.ParseError, 'move number'):
                    extractor.parse_kif(source, require_names=False)

    def test_move_numbers_can_begin_later_if_consecutive(self):
        moves = extractor.parse_kif_moves_with_board(
            '10 ７六歩(77)\n11 ３四歩(33)\n', extractor.cshogi.STARTING_SFEN)
        self.assertEqual(extractor.moves_to_usi(moves), ['7g7f', '3c3d'])

    def test_evaluation_sides_follow_board_turn_when_numbering_starts_later(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / 'game.kif'
            source.write_text('手合割：平手\n10 ７六歩(77)\n** 100\n'
                              '11 ３四歩(33)\n** -100\n', encoding='utf-8')
            game = extractor.parse_kif(source, include_eval_records=True, require_names=False)[0]
            self.assertEqual([(record.side, record.value) for record in game.eval_records],
                             [(extractor.cshogi.BLACK, 100), (extractor.cshogi.WHITE, -100)])

    def test_evaluation_sides_follow_white_to_move_initial_position(self):
        records = extractor.extract_kif_eval_records_with_ply(
            '1 ３四歩(33)\n** 100\n2 ７六歩(77)\n** -100\n', initial_side=extractor.cshogi.WHITE)
        self.assertEqual([(record.side, record.value) for _, record in records],
                         [(extractor.cshogi.WHITE, 100), (extractor.cshogi.BLACK, -100)])

    def test_variations_with_later_move_numbers_keep_correct_prefix_and_evals(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / 'game.kif'
            source.write_text(
                '手合割：平手\n10 ７六歩(77)\n** 100\n11 ３四歩(33)\n** 200\n12 ２六歩(27)\n'
                '変化：11手\n11 ８四歩(83)\n** -300\n12 ２六歩(27)\n'
                '変化：12手\n12 ６六歩(67)\n', encoding='utf-8')
            games = extractor.parse_kif(source, include_eval_records=True, require_names=False)
            self.assertEqual([game.moves for game in games], [
                ['7g7f', '3c3d', '2g2f'], ['7g7f', '8c8d', '2g2f'], ['7g7f', '8c8d', '6g6f']])
            self.assertEqual([[(record.side, record.value) for record in game.eval_records] for game in games], [
                [(extractor.cshogi.BLACK, 100), (extractor.cshogi.WHITE, 200)],
                [(extractor.cshogi.BLACK, 100), (extractor.cshogi.WHITE, -300)],
                [(extractor.cshogi.BLACK, 100), (extractor.cshogi.WHITE, -300)]])

    def test_move_after_terminal_is_rejected_in_mainline_and_variation(self):
        for content in (
            '手合割：平手\n1 ７六歩(77)\n2 投了\n3 ２六歩(27)\n',
            '手合割：平手\n1 ７六歩(77)\n2 ３四歩(33)\n'
            '変化：2手\n2 ８四歩(83)\n3 投了\n4 ８五歩(84)\n',
        ):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as d:
                source = Path(d) / 'game.kif'
                source.write_text(content, encoding='utf-8')
                with self.assertRaisesRegex(extractor.ParseError, 'KIF move after game end'):
                    extractor.parse_kif(source, require_names=False)

    def test_comments_after_terminal_and_following_variation_are_allowed(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / 'game.kif'
            source.write_text('手合割：平手\n1 ７六歩(77)\n2 ３四歩(33)\n3 投了\n'
                              '* 終局後のコメント\n変化：2手\n2 ８四歩(83)\n3 投了\n'
                              '* 変化のコメント\n', encoding='utf-8')
            games = extractor.parse_kif(source, require_names=False)
            self.assertEqual([game.moves for game in games],
                             [['7g7f', '3c3d'], ['7g7f', '8c8d']])

    def test_result_comments_are_not_counted_as_move_evaluations(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / 'game.kif'
            source.write_text(
                '手合割：平手\n1 ７六歩(77)\n** 500\n2 ３四歩(33)\n'
                '3 投了\n** -500\n変化：2手\n2 ８四歩(83)\n3 投了\n** -700\n',
                encoding='utf-8')
            games = extractor.parse_kif(source, include_eval_records=True, require_names=False)
            self.assertEqual([[(record.side, record.value) for record in game.eval_records] for game in games],
                             [[(extractor.cshogi.BLACK, 500)], [(extractor.cshogi.BLACK, 500)]])
            self.assertFalse(any(extractor.reversal_passes(game, 300) for game in games))

    def test_multiple_evaluations_on_one_move_do_not_create_a_reversal(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / 'game.kif'
            source.write_text('手合割：平手\n1 ７六歩(77)\n** 500\n** -500\n'
                              '2 ３四歩(33)\n', encoding='utf-8')
            game = extractor.parse_kif(source, include_eval_records=True, require_names=False)[0]
            self.assertEqual([(record.side, record.value) for record in game.eval_records],
                             [(extractor.cshogi.BLACK, -500)])
            self.assertFalse(extractor.reversal_passes(game, 300))


if __name__ == '__main__':
    unittest.main()
