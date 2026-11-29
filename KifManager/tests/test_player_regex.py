from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import kif_extractor_common as extractor


class PlayerRegexTest(unittest.TestCase):
    def test_regex_syntax_and_case_insensitive_matching(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'players.txt'
            path.write_text(r'^(?P<engine>YaneuraOu)-(?P=engine)$' + '\n'
                            + r'^YaneuraOu\S+$' + '\n', encoding='utf-8')
            patterns = extractor.load_player_patterns(path)
            self.assertTrue(extractor.player_matches('YANEURAOU-yaneuraou', patterns))
            self.assertTrue(extractor.player_matches('yaneuraou-123', patterns))
            self.assertFalse(extractor.player_matches('YaneuraOu 123', patterns))
            self.assertFalse(extractor.player_matches('other-engine', patterns))

    def test_specified_empty_list_matches_nothing_but_absent_lists_do_not_filter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'game.csa').write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n')
            empty = root / 'empty.txt'
            empty.write_text('# no patterns\n\n', encoding='utf-8')
            alice = root / 'alice.txt'
            alice.write_text('^alice$\n', encoding='utf-8')
            output = root / 'output.txt'
            for both, either, selected in ((None, None, 1), (empty, None, 0), (None, empty, 0),
                                            (empty, empty, 0), (empty, alice, 1), (alice, empty, 0)):
                with self.subTest(both=both, either=either):
                    stats = extractor.run_extractor(root, output, both_player_list=both, either_player_list=either)
                    self.assertEqual(stats.selected, selected)
                    self.assertEqual(output.read_text().splitlines(),
                                     ['startpos moves 7g7f'] if selected else [])

    def test_explicit_case_sensitive_group_and_extraction(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            player_list = root / 'players.txt'
            player_list.write_text(r'^(?-i:Engine)-\S+$' + '\n', encoding='utf-8')
            (root / 'selected.csa').write_text('V2.2\nN+Engine-A\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n')
            (root / 'excluded.csa').write_text('V2.2\nN+engine-A\nN-Bob\nPI\n+\n+2726FU\n%TORYO\n')
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, either_player_list=player_list)
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().splitlines(), ['startpos moves 7g7f'])


if __name__ == '__main__':
    unittest.main()
