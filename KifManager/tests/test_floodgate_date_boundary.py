from pathlib import Path
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import kif_extractor_common as extractor


class FloodgateDateBoundaryTest(unittest.TestCase):
    def test_official_yearly_archives_outside_range_are_not_extracted(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ('wdoor2014.7z', 'wdoor2015.7z', 'wdoor2016.7z',
                         'wdoor2017.7z', 'wdoor2026-20260607.7z',
                         'wdoor2016-20160607.7z', 'custom.zip'):
                (root / name).touch()
            selected = []
            year_filter = extractor.make_year_filter('floodgate', 2016, 2016)
            with patch.object(extractor, 'extract_archive', side_effect=lambda src, dst: selected.append(src.name)):
                with extractor.extracted_archive_roots(root, year_filter=year_filter, verbose=False):
                    pass
            self.assertCountEqual(selected, ['wdoor2016.7z', 'wdoor2016-20160607.7z', 'custom.zip'])

    def test_player_timestamp_does_not_override_game_timestamp(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / 'wdoor+floodgate-300-10F+engine_20250101120000+Bob+20260607120000.csa'
            path.write_text("V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n")
            stats = extractor.run_extractor(root, root / 'output.txt', source_kind='floodgate',
                                            start_year=2026, start_date='2026-06-07', end_date='2026-06-07')
            self.assertEqual(stats.selected, 1)

    def test_end_of_year_boundary_keeps_following_year_archive(self):
        date_filter = extractor.make_date_filter('floodgate', '2016', '2016')
        year_filter = extractor.make_effective_year_filter('floodgate', None, None, date_filter)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for year in (2015, 2016, 2017, 2018):
                (root / f'wdoor{year}.7z').touch()
            selected = []
            with patch.object(extractor, 'extract_archive', side_effect=lambda src, dst: selected.append(src.name)):
                with extractor.extracted_archive_roots(root, year_filter=year_filter, verbose=False):
                    pass
            self.assertCountEqual(selected, ['wdoor2016.7z', 'wdoor2017.7z'])

    def test_split_date_precedes_older_dated_ancestor_and_archive_year(self):
        for ancestor in ('20250101120000', 'wdoor2025'):
            with self.subTest(ancestor=ancestor), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source_dir = root / ancestor / '2026' / '01' / '02'
                source_dir.mkdir(parents=True)
                source = source_dir / 'game.csa'
                source.write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n')
                self.assertEqual(extractor.infer_game_date_from_path(source).isoformat(), '2026-01-02')
                self.assertEqual(extractor.infer_year_from_path(source, 'floodgate'), 2026)
                output = root / 'output.txt'
                stats = extractor.run_extractor(root / ancestor, output, source_kind='floodgate',
                                                 start_date='2026-01-02', end_date='2026-01-02')
                self.assertEqual(stats.selected, 1)
                self.assertEqual(output.read_text().splitlines(), ['startpos moves 7g7f'])

    def test_single_game_header_date_can_override_archive_year(self):
        game = ('V2.2\nN+Alice\nN-Bob\n$START_TIME:2026/01/02 12:00:00\n'
                "'black_rate: 4000\n'white_rate: 4000\nPI\n+\n+7776FU\n%TORYO\n")
        for in_archive in (False, True):
            with self.subTest(in_archive=in_archive), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / 'input'
                source.mkdir()
                if in_archive:
                    with zipfile.ZipFile(source / 'wdoor2025.zip', 'w') as archive:
                        archive.writestr('game.csa', game)
                else:
                    folder = source / 'wdoor2025'
                    folder.mkdir()
                    (folder / 'game.csa').write_text(game)
                output = root / 'output.txt'
                stats = extractor.run_extractor(source, output, source_kind='floodgate',
                                                 start_year=2026, end_year=2026,
                                                 min_rating=3800, require_rating=True)
                self.assertEqual(stats.selected, 1)
                self.assertEqual(output.read_text().splitlines(), ['startpos moves 7g7f'])

    def test_archive_year_precedes_dated_ancestor_when_game_has_no_date(self):
        path = Path('20261129') / 'wdoor2025' / 'game.csa'
        self.assertEqual(extractor.infer_year_from_path(path, 'floodgate'), 2025)

    def test_game_date_takes_precedence_over_archive_year(self):
        game = ('V2.2\nN+Alice\nN-Bob\n'
                "'black_rate: 4000\n'white_rate: 4000\nPI\n+\n+7776FU\n%TORYO\n")
        for in_archive in (False, True):
            with self.subTest(in_archive=in_archive), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / 'input'
                source.mkdir()
                if in_archive:
                    with zipfile.ZipFile(source / 'wdoor2025.zip', 'w') as archive:
                        archive.writestr('floodgate+20260102120000.csa', game)
                else:
                    folder = source / 'wdoor2025'
                    folder.mkdir()
                    (folder / 'floodgate+20260102120000.csa').write_text(game)
                output = root / 'output.txt'
                stats = extractor.run_extractor(source, output, source_kind='floodgate',
                                                 start_date='2026-01-02', end_date='2026-01-02',
                                                 min_rating=3800, require_rating=True)
                self.assertEqual(stats.selected, 1)
                self.assertEqual(output.read_text().splitlines(), ['startpos moves 7g7f'])

    def test_nearest_parent_date_takes_precedence_over_ancestor_timestamp(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_dir = root / '20250101120000' / '20260102'
            source_dir.mkdir(parents=True)
            source = source_dir / 'game.csa'
            source.write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n')
            self.assertEqual(extractor.infer_game_date_from_path(source).isoformat(), '2026-01-02')
            self.assertIsNone(extractor.infer_game_datetime_from_path(source))
            output = root / 'output.txt'
            stats = extractor.run_extractor(root / '20250101120000', output, source_kind='floodgate',
                                             start_date='2026-01-02', end_date='2026-01-02')
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().splitlines(), ['startpos moves 7g7f'])

    def test_date_split_across_directories_is_supported(self):
        path = Path('data') / '2026' / '01' / '02' / 'game.csa'
        self.assertEqual(extractor.infer_game_date_from_path(path).isoformat(), '2026-01-02')

    def test_filename_date_takes_precedence_over_parent_timestamp(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_dir = root / '20250101120000'
            source_dir.mkdir()
            source = source_dir / '20260102.csa'
            source.write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n')
            self.assertEqual(extractor.infer_game_date_from_path(source).isoformat(), '2026-01-02')
            self.assertIsNone(extractor.infer_game_datetime_from_path(source))
            output = root / 'output.txt'
            stats = extractor.run_extractor(source_dir, output, source_kind='floodgate',
                                             start_date='2026-01-02', end_date='2026-01-02')
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().splitlines(), ['startpos moves 7g7f'])

    def test_comment_dates_do_not_override_start_time(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'game.csa'
            source.write_text(
                "V2.2\n'converted 2020/01/01\n$EVENT:old event 2021/01/01\n"
                'N+Alice\nN-Bob\n$START_TIME:2026/01/02 12:00:00\n'
                "'black_rate: 4000\n'white_rate: 4000\nPI\n+\n+7776FU\n%TORYO\n"
            )
            game = extractor.parse_csa(source)[0]
            self.assertEqual(game.game_date.isoformat(), '2026-01-02')
            year_filter = extractor.make_year_filter('floodgate', 2026, 2026)
            ratings = extractor.collect_high_rating_players_from_headers(
                [source], thresholds=[3800], year_filter=year_filter, date_filter=None, verbose=False)
            self.assertEqual(ratings[3800], {'alice', 'bob'})
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                             start_date='2026-01-02', end_date='2026-01-02')
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().splitlines(), ['startpos moves 7g7f'])

    def test_multigame_without_header_date_uses_path_year(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'floodgate+20250101120000.csa'
            source.write_text(
                "V2.2\nN+OldA\nN-OldB\n'black_rate: 4000\n'white_rate: 4000\n"
                'PI\n+\n+7776FU\n%TORYO\n/\n'
                "V2.2\nN+NewA\nN-NewB\n$START_TIME:2026/01/02 12:00:00\n"
                "'black_rate: 4000\n'white_rate: 4000\nPI\n+\n+2726FU\n%TORYO\n"
            )
            year_filter = extractor.make_year_filter('floodgate', 2026, 2026)
            ratings = extractor.collect_high_rating_players_from_headers(
                [source], thresholds=[3800], year_filter=year_filter, date_filter=None, verbose=False)
            self.assertEqual(ratings[3800], {'newa', 'newb'})
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                             start_year=2026, end_year=2026)
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().splitlines(), ['startpos moves 2g2f'])

    def test_archive_keeps_parent_folder_date_when_game_has_no_date(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            daily = root / '20260102'
            daily.mkdir()
            nested = daily / 'records'
            nested.mkdir()
            with zipfile.ZipFile(nested / 'games.zip', 'w') as archive:
                archive.writestr('game.csa', 'V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n')
            output = root / 'output.txt'
            for input_dir in (root, daily, nested):
                with self.subTest(input_dir=input_dir):
                    stats = extractor.run_extractor(input_dir, output, source_kind='floodgate',
                                                    start_date='2026-01-02', end_date='2026-01-02')
                    self.assertEqual(stats.selected, 1)
                    self.assertEqual(output.read_text().splitlines(), ['startpos moves 7g7f'])

    def test_empty_game_does_not_shift_later_dates_and_ratings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'floodgate+20250101120000.csa'
            def game(year, black, white, rating, move):
                return (f'V2.2\nN+{black}\nN-{white}\n$START_TIME:{year}/01/02 10:00:00\n'
                        f"'black_rate: {rating}\n'white_rate: {rating}\nPI\n+\n{move}\n-3334FU\n%TORYO\n")
            empty = 'V2.2\nN+EmptyA\nN-EmptyB\nPI\n+\n'
            source.write_text(empty + '/\n' + game(2025, 'OldA', 'OldB', 4000, '+7776FU')
                              + '/\n' + empty + '/\n' + game(2026, 'Alice', 'Bob', 4000, '+2726FU')
                              + '/\n' + game(2026, 'LowA', 'LowB', 1000, '+9796FU'))
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate',
                start_date='2026-01-02', end_date='2026-01-02', min_rating=3800, require_rating=True)
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().splitlines(), ['startpos moves 2g2f 3c3d'])

    def test_rating_collection_uses_same_single_game_date_as_extraction(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            day = root / '20250101'
            day.mkdir()
            (day / 'game.csa').write_text(
                "V2.2\nN+Alice\nN-Bob\n$START_TIME:2024/12/31 22:00:00\n"
                "'black_rate: 4000\n'white_rate: 4000\nPI\n+\n+7776FU\n%TORYO\n")
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                             start_date='2025-01-01', end_date='2025-01-01',
                                             min_rating=3800, require_rating=True)
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().strip(), 'startpos moves 7g7f')

    def test_date_only_folder_uses_matching_header_time_for_games_and_ratings(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = []
            for day, clock, move, name in (
                ('31', '00:00:00', '+7776FU', 'Start'),
                ('31', '12:00:00', '+2726FU', 'Day'),
                ('01', '00:00:00', '+9796FU', 'End'),
                ('01', '00:00:01', '+1716FU', 'Late'),
            ):
                date = '2025/12/31' if day == '31' else '2026/01/01'
                folder = root / date.replace('/', '')
                folder.mkdir(exist_ok=True)
                path = folder / f'{name}.csa'
                path.write_text(f"V2.2\nN+{name}\nN-Bob\n$START_TIME:{date} {clock}\n"
                                f"'black_rate: 4000\n'white_rate: 4000\nPI\n+\n{move}\n%TORYO\n")
                paths.append(path)
            dates = extractor.make_date_filter('floodgate', '2025-12-31', '2025-12-31')
            years = extractor.make_effective_year_filter('floodgate', None, None, dates)
            ratings = extractor.collect_high_rating_players_from_headers(
                paths, thresholds=[3800], year_filter=years, date_filter=dates, verbose=False)
            self.assertEqual(ratings[3800], {'day', 'end', 'bob'})
            output = root / 'out.txt'
            extractor.run_extractor(root, output, source_kind='floodgate', min_rating=3800,
                                    require_rating=True, start_date='2025-12-31', end_date='2025-12-31')
            self.assertEqual(set(output.read_text().splitlines()), {'startpos moves 2g2f', 'startpos moves 9g9f'})

    def test_single_game_header_datetimes_obey_midnight_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cases = [
                ('start', '01', '00:00:00', '+7776FU'),
                ('day', '01', '12:00:00', '+2726FU'),
                ('end', '02', '00:00:00', '+9796FU'),
                ('late', '02', '00:00:01', '+1716FU'),
            ]
            paths = []
            for name, day, clock, move in cases:
                path = root / f'{name}.csa'
                path.write_text(f'V2.2\nN+{name}A\nN-{name}B\n$START_TIME:2025/01/{day} {clock}\n'
                                f"'black_rate: 4000\n'white_rate: 4000\nPI\n+\n{move}\n-3334FU\n%TORYO\n")
                paths.append(path)
            date_filter = extractor.make_date_filter('floodgate', '2025-01-01', '2025-01-01')
            year_filter = extractor.make_effective_year_filter('floodgate', None, None, date_filter)
            ratings = extractor.collect_high_rating_players_from_headers(
                paths, thresholds=[3800], year_filter=year_filter, date_filter=date_filter, verbose=False)
            self.assertEqual(ratings[3800], {'daya', 'dayb', 'enda', 'endb'})
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                             start_date='2025-01-01', end_date='2025-01-01')
            self.assertEqual(stats.selected, 2)
            self.assertEqual(set(output.read_text().splitlines()),
                             {'startpos moves 2g2f 3c3d', 'startpos moves 9g9f 3c3d'})

    def test_multigame_header_datetimes_obey_midnight_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'games.csa'
            def game(day, clock, black, white, move):
                return (f'V2.2\nN+{black}\nN-{white}\n$START_TIME:2025/01/{day} {clock}\n'
                        f"'black_rate: 4000\n'white_rate: 4000\nPI\n+\n{move}\n-3334FU\n%TORYO\n")
            source.write_text('/\n'.join([
                game('01', '00:00:00', 'StartA', 'StartB', '+7776FU'),
                game('01', '12:00:00', 'DayA', 'DayB', '+2726FU'),
                game('02', '00:00:00', 'EndA', 'EndB', '+9796FU'),
                game('02', '00:00:01', 'LateA', 'LateB', '+1716FU'),
            ]))
            date_filter = extractor.make_date_filter('floodgate', '2025-01-01', '2025-01-01')
            year_filter = extractor.make_effective_year_filter('floodgate', None, None, date_filter)
            ratings = extractor.collect_high_rating_players_from_headers(
                [source], thresholds=[3800], year_filter=year_filter, date_filter=date_filter, verbose=False)
            self.assertEqual(ratings[3800], {'daya', 'dayb', 'enda', 'endb'})
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                             start_date='2025-01-01', end_date='2025-01-01')
            self.assertEqual(stats.selected, 2)
            self.assertEqual(set(output.read_text().splitlines()),
                             {'startpos moves 2g2f 3c3d', 'startpos moves 9g9f 3c3d'})

    def test_multigame_header_date_in_out_of_range_zip(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / '20250101.zip'
            def game(year, move):
                return (f'V2.2\nN+Alice\nN-Bob\n$START_TIME:{year}/01/02 10:00:00\n'
                        f'PI\n+\n{move}\n-3334FU\n%TORYO\n')
            with zipfile.ZipFile(archive, 'w') as file:
                file.writestr('games.csa', game(2025, '+7776FU') + '/\n' + game(2026, '+2726FU'))
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                             start_date='2026-01-02', end_date='2026-01-02')
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().splitlines(), ['startpos moves 2g2f 3c3d'])

    def test_multigame_header_date_in_out_of_range_daily_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / '20250101'
            folder.mkdir()
            source = folder / 'floodgate+20250101120000.csa'
            def game(year, move):
                return (f'V2.2\nN+Alice\nN-Bob\n$START_TIME:{year}/01/02 10:00:00\n'
                        f'PI\n+\n{move}\n-3334FU\n%TORYO\n')
            source.write_text(game(2025, '+7776FU') + '/\n' + game(2026, '+2726FU'))
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                             start_date='2026-01-02', end_date='2026-01-02')
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().splitlines(), ['startpos moves 2g2f 3c3d'])

    def test_multigame_header_dates_override_filename_date(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'floodgate+20250101120000.csa'
            def game(year, black, white, move):
                return (f'V2.2\nN+{black}\nN-{white}\n$START_TIME:{year}/01/02 10:00:00\n'
                        f"'black_rate: 4000\n'white_rate: 4000\nPI\n+\n{move}\n-3334FU\n%TORYO\n")
            source.write_text(game(2025, 'Old', 'Player', '+7776FU') + '/\n' +
                              game(2026, 'Alice', 'Bob', '+2726FU'))
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                             start_date='2026-01-02', end_date='2026-01-02',
                                             min_rating=3800, require_rating=True)
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().splitlines(), ['startpos moves 2g2f 3c3d'])

    def test_header_date_is_used_when_path_has_no_year(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'games.csa'
            def game(day, move):
                return ('V2.2\nN+Alice\nN-Bob\n' + f'$START_TIME:2025/01/{day} 10:00:00\n'
                        + f'PI\n+\n{move}\n-3334FU\n%TORYO\n')
            source.write_text(game('01', '+7776FU') + '/\n' + game('02', '+2726FU'))
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                             start_date='2025-01-02', end_date='2025-01-02')
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().splitlines(), ['startpos moves 2g2f 3c3d'])

    def test_missing_path_and_header_year_does_not_pass_year_filter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'game.csa').write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n')
            output = root / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate', start_year=2025)
            self.assertEqual(stats.selected, 0)
            self.assertEqual(stats.skipped_year, 1)

    def test_rating_collection_checks_header_year_per_game(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'games.csa'
            def game(year, black, white):
                return (f'V2.2\nN+{black}\nN-{white}\n$START_TIME:{year}/01/01 10:00:00\n'
                        "'black_rate: 4000\n'white_rate: 4000\nPI\n+\n+7776FU\n%TORYO\n")
            source.write_text(game(2024, 'Old', 'Player') + '/\n' + game(2025, 'Alice', 'Bob'))
            date_filter = extractor.make_date_filter('floodgate', '2025', '2025')
            year_filter = extractor.make_effective_year_filter('floodgate', None, None, date_filter)
            result = extractor.collect_high_rating_players_from_headers(
                [source], thresholds=[3800], year_filter=year_filter, date_filter=date_filter, verbose=False)
            self.assertEqual(result[3800], {'alice', 'bob'})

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
