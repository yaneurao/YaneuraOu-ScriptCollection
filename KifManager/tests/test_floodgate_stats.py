from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import floodgate_stats as stats


class FloodgateStatsTests(unittest.TestCase):
    def test_multi_game_keeps_valid_games_and_isolates_incomplete_sections(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'games.csa').write_text(
                "V2.2,N+Alice,N-Bob,PI,+,+7776FU,%TORYO,/\n"
                "V2.2,N+Carol,N-Dave,PI,+,+7776FU,/\n"
                "V2.2,PI,+,%TORYO,/\n"
                "V2.2,N+Bob,N-Alice,PI,+\n'comment,/,not a separator\n%SENNICHITE\n/\n")
            player = stats.collect_player_stats(root, 'alice', progress_interval=0)
            everyone = stats.collect_all_player_stats(root, progress_interval=0)
            for result in (player, everyone):
                self.assertEqual(result.scanned_files, 1)
                self.assertEqual(result.parsed_games, 2)
                self.assertEqual(result.skipped_parse, 2)
            self.assertEqual(player.matched_games, 2)
            self.assertEqual(player.black, stats.RoleStats(wins=1))
            self.assertEqual(player.white, stats.RoleStats(draws=1))
            self.assertEqual(set(everyone.players), {'alice', 'bob'})
            self.assertEqual(everyone.players['bob'].stats.white, stats.RoleStats(losses=1))
            self.assertEqual(everyone.players['bob'].stats.black, stats.RoleStats(draws=1))

    def test_illegal_action_uses_offender_sign_independent_of_turn(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'games.csv').write_text(
                'N+Alice,N-Bob,PI,+,%+ILLEGAL_ACTION,/\n'
                'N+Bob,N-Alice,PI,+,%-ILLEGAL_ACTION\n')
            player = stats.collect_player_stats(root, 'Alice', progress_interval=0)
            self.assertEqual(player.black, stats.RoleStats(losses=1))
            self.assertEqual(player.white, stats.RoleStats(losses=1))

    def test_read_failure_is_not_silently_counted_as_bad_game(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'game.csa').touch()
            with patch.object(Path, 'open', side_effect=PermissionError('denied')):
                with self.assertRaises(PermissionError):
                    stats.collect_all_player_stats(root, progress_interval=0)
