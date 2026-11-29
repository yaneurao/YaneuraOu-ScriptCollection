from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import kif_extractor_common as extractor


class FloodgateDateBoundaryTest(unittest.TestCase):
    def test_daily_folder_includes_only_the_exact_end_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = root / '20250101', root / '20250102'
            first.mkdir()
            second.mkdir()
            csa = 'V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n-3334FU\n%TORYO\n'
            for folder, stamp in ((first, '20250101000000'), (first, '20250101120000'),
                                  (second, '20250102000000'), (second, '20250102000001')):
                game = csa.replace('+7776FU', '+2726FU') if stamp.startswith('20250102') else csa
                (folder / f'floodgate+alice+bob+{stamp}.csa').write_text(game)
            date_filter = extractor.make_date_filter('floodgate', '2025-01-01', '2025-01-01')
            selected = list(extractor.iter_kifu_files(root, source_kind='floodgate', date_filter=date_filter))
            self.assertEqual({path.name.rsplit('+', 1)[-1] for path in selected},
                             {'20250101120000.csa', '20250102000000.csa'})
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                             start_date='2025-01-01', end_date='2025-01-01')
            self.assertEqual(stats.scanned, 2)
            self.assertEqual(stats.selected, 2)

    def test_new_year_midnight_remains_eligible_for_year_filter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            day = root / '20260101'
            day.mkdir()
            game = day / 'floodgate+alice+bob+20260101000000.csa'
            game.write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n-3334FU\n%TORYO\n')
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                             start_date='2025', end_date='2025')
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().strip(), 'startpos moves 7g7f 3c3d')


if __name__ == '__main__':
    unittest.main()
