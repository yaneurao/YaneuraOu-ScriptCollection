from pathlib import Path, PureWindowsPath
import os
import sys
import tempfile
import unittest
import warnings
import zipfile
from datetime import date
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import kif_extractor_common as extractor


class ExtractorScanErrorsTest(unittest.TestCase):
    def test_windows_extraction_paths_support_drive_and_unc_without_double_prefix(self):
        for original, expected in (
            (r"C:\book\tmp", r"\\?\C:\book\tmp"),
            (r"\\server\share\book", r"\\?\UNC\server\share\book"),
            (r"\\?\C:\book\tmp", r"\\?\C:\book\tmp"),
        ):
            with self.subTest(original=original), patch.object(extractor, "os") as windows, \
                    patch.object(extractor, "Path", PureWindowsPath):
                windows.name = "nt"
                windows.path.abspath.return_value = original
                self.assertEqual(str(extractor.extraction_path(PureWindowsPath(original))), expected)

    def test_truncated_floodgate14_table_is_not_used_or_cached(self):
        truncated = ('<table class="player-rating"><tr><td>Alice</td><td>4000</td></tr>'
                     '<tr><td>Bob</td><td>')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output.txt'
            source.mkdir()
            (source / 'game.csa').write_text(
                "V2.2\nN+Alice\nN-Bob\n'black_rate: 1000\n'white_rate: 1000\n"
                'PI\n+\n+7776FU\n%TORYO\n')
            output.write_text('previous\n')
            with patch.object(extractor, 'fetch_floodgate14_rating_page', return_value=truncated):
                with self.assertRaisesRegex(RuntimeError, '表が途中で切れています'):
                    extractor.run_extractor(source, output, source_kind='floodgate',
                                            min_rating=3800, require_rating=True,
                                            use_floodgate14_rating=True)
                rating_date, today = date(2025, 1, 1), date(2025, 1, 2)
                with self.assertRaisesRegex(RuntimeError, '表が途中で切れています'):
                    extractor.load_floodgate14_ratings(rating_date, cache_dir=root, today=today)
            self.assertEqual(output.read_text(), 'previous\n')
            self.assertFalse(extractor.floodgate14_rating_cache_path(root, rating_date).exists())

    def test_unreadable_floodgate14_response_preserves_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output.txt'
            source.mkdir()
            (source / 'game.csa').write_text(
                "V2.2\nN+Alice\nN-Bob\n'black_rate: 1000\n'white_rate: 1000\n"
                'PI\n+\n+7776FU\n%TORYO\n')
            output.write_text('previous\n')
            with patch.object(extractor, 'fetch_floodgate14_rating_page', return_value='<html>error</html>'):
                with self.assertRaisesRegex(RuntimeError, 'ratingを読み取れません'):
                    extractor.run_extractor(source, output, source_kind='floodgate',
                                            min_rating=3800, require_rating=True,
                                            use_floodgate14_rating=True)
            self.assertEqual(output.read_text(), 'previous\n')

    def test_invalid_floodgate14_response_is_not_cached_and_invalid_cache_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            cache_dir = Path(directory)
            rating_date, today = date(2025, 1, 1), date(2025, 1, 2)
            cache = extractor.floodgate14_rating_cache_path(cache_dir, rating_date)
            with patch.object(extractor, 'fetch_floodgate14_rating_page', return_value='<html>error</html>'):
                with self.assertRaisesRegex(RuntimeError, 'ratingを読み取れません'):
                    extractor.load_floodgate14_ratings(rating_date, cache_dir=cache_dir, today=today)
            self.assertFalse(cache.exists())
            cache.write_text('<html>error</html>')
            with patch.object(extractor, 'fetch_floodgate14_rating_page') as fetch:
                with self.assertRaisesRegex(RuntimeError, 'ratingを読み取れません'):
                    extractor.load_floodgate14_ratings(rating_date, cache_dir=cache_dir, today=today)
                fetch.assert_not_called()

    def test_floodgate14_fetch_failure_preserves_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output.txt'
            source.mkdir()
            (source / 'game.csa').write_text(
                "V2.2\nN+Alice\nN-Bob\n'black_rate: 1000\n'white_rate: 1000\n"
                'PI\n+\n+7776FU\n%TORYO\n')
            output.write_text('previous\n')
            with patch.object(extractor, 'fetch_floodgate14_rating_page', side_effect=OSError('network error')):
                with self.assertRaisesRegex(RuntimeError, 'floodgate14 rating取得失敗'):
                    extractor.run_extractor(source, output, source_kind='floodgate',
                                            min_rating=3800, require_rating=True,
                                            use_floodgate14_rating=True)
            self.assertEqual(output.read_text(), 'previous\n')

    def test_entry_stat_error_preserves_previous_output(self):
        for entry_type in ('directory', 'csa', 'archive'):
            with self.subTest(entry_type=entry_type), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, output = root / 'source', root / 'output.txt'
                source.mkdir()
                (source / 'game.csa').write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n')
                blocked = source / {'directory': 'subdir', 'csa': 'blocked.csa', 'archive': 'blocked.zip'}[entry_type]
                if entry_type == 'directory':
                    blocked.mkdir()
                else:
                    blocked.write_bytes(b'blocked')
                output.write_text('previous\n')
                original_stat = Path.stat
                def failing_stat(path, *args, **kwargs):
                    if path == blocked:
                        raise PermissionError('cannot stat input')
                    return original_stat(path, *args, **kwargs)
                with patch.object(Path, 'stat', failing_stat):
                    for scan in (extractor.iter_kifu_files, extractor.iter_archive_files):
                        with self.assertRaisesRegex(PermissionError, 'cannot stat input'):
                            list(scan(source))
                    with self.assertRaisesRegex(PermissionError, 'cannot stat input'):
                        extractor.run_extractor(source, output)
                self.assertEqual(output.read_text(), 'previous\n')

    def test_denryu_final_uses_tournament_header_only(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'game.kif'
            for title, expected in [('第3回電竜戦【A級】', True), ('【決勝リーグ】', True),
                                    ('【<span class="red_color">A級', True), ('準決勝', False),
                                    ('予選', False), ('【B級】', False)]:
                with self.subTest(title=title):
                    path.write_text(f'棋戦：{title}\n先手：決勝太郎\n後手：Bob\n*決勝進出を目指す\n',
                                    encoding='cp932')
                    self.assertEqual(extractor.denryu_header_contains_final(path), expected)

    def test_denryu_multi_game_final_does_not_promote_preliminary_players(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'dr7_prd'
            root.mkdir()
            def game(event, black, white, move):
                return (f'V2.2\nN+{black}\nN-{white}\n$EVENT:{event}\nPI\n+\n'
                        f"{move}\n'決勝\n%TORYO\n")
            (root / 'games.csa').write_text('/\n'.join([
                game('予選', 'Other', 'Guest', '+7776FU'),
                game('決勝リーグ', 'Alice', 'Bob', '+2726FU'),
                game('予選', 'Alice', 'Other', '+9796FU'),
            ]), encoding='utf-8')
            output = root / 'out.txt'
            extractor.run_extractor(root, output, source_kind='denryu', wcsc_finalists_only=True)
            self.assertEqual(set(output.read_text().splitlines()), {'startpos moves 2g2f', 'startpos moves 9g9f'})

    def test_denryu_dr7_prd_folder_identifies_finalists(self):
        self.assertIsNone(extractor.infer_denryu_event_key(Path('dr7_tsec7') / 'game.csa'))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'dr7_prd'
            root.mkdir()
            (root / 'dr7prdf1-final.csa').write_text(
                'V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n')
            (root / 'preliminary.csa').write_text(
                'V2.2\nN+Alice\nN-Carol\nPI\n+\n+2726FU\n%TORYO\n')
            output = Path(directory) / 'output.txt'
            stats = extractor.run_extractor(root, output, source_kind='denryu', wcsc_finalists_only=True)
            self.assertEqual(stats.selected, 2)
            self.assertEqual(set(output.read_text().splitlines()),
                             {'startpos moves 7g7f', 'startpos moves 2g2f'})

    def test_finalists_can_be_identified_from_non_startpos_games(self):
        for source_kind, tournament, final_folder, preliminary in [
            ('wcsc', 'wcsc36', 'F1', 'U1'),
            ('denryu', 'dr3_production', 'dr3prda', 'preliminary'),
        ]:
            with self.subTest(source_kind=source_kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory) / tournament
                final = root / final_folder
                prelim = root / preliminary
                final.mkdir(parents=True)
                prelim.mkdir()
                (final / 'final.csa').write_text(
                    'V2.2\nN+Alice\nN-Bob\nPI82HI\n-\n-3334FU\n%TORYO\n')
                (prelim / 'game.csa').write_text(
                    'V2.2\nN+Alice\nN-Carol\nPI\n+\n+7776FU\n%TORYO\n')
                output = Path(directory) / 'output.txt'
                stats = extractor.run_extractor(root, output, source_kind=source_kind,
                    wcsc_finalists_only=True, allow_non_startpos=True, exclude_handicap=True)
                self.assertEqual(stats.selected, 1)
                self.assertEqual(output.read_text().splitlines(), ['startpos moves 7g7f'])

    def test_archive_work_dir_cannot_supply_tournament_stage_or_date(self):
        # This random temporary name was previously read as lower division L2554.
        work = Path('wcsc30/20250101/tmp/kif-extractor-archives-l2554_8o/0000')
        game = work / 'wcsc36/F1/records/games/game.csa'
        self.assertEqual(extractor.infer_wcsc_stage(game), 'F')
        self.assertEqual(extractor.infer_wcsc_event_key(game), 'wcsc36')
        self.assertEqual(extractor.infer_year_from_path(game, 'wcsc'), 2026)
        self.assertIsNone(extractor.infer_game_date_from_path(game))
        self.assertIsNone(extractor.infer_year_from_path(game, 'floodgate'))
        self.assertIsNone(extractor.infer_wcsc_stage(work / 'wcsc36/game.csa'))
        self.assertIsNone(extractor.infer_denryu_stage_from_path(Path('dr7prdf1') / work / 'game.csa'))

    def test_archive_preserves_final_stage_in_parent_folder(self):
        cases = [('wcsc', 'wcsc36', 'F1'), ('denryu', 'dr3_production', 'dr3prda')]
        for source_kind, tournament, final_folder in cases:
            with self.subTest(source_kind=source_kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / tournament / final_folder / 'records'
                source.mkdir(parents=True)
                with zipfile.ZipFile(source / 'games.zip', 'w') as archive:
                    archive.writestr('game.csa', 'V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n')
                output = root / 'output.txt'
                with patch.object(Path, 'cwd', return_value=root):
                    stats = extractor.run_extractor(source, output, source_kind=source_kind,
                                                    wcsc_finalists_only=True)
                self.assertEqual(stats.selected, 1)
                self.assertEqual(output.read_text().splitlines(), ['startpos moves 7g7f'])

    def test_wcsc_distribution_year_and_event_keys_agree(self):
        for folder, number in [('CSA2002', 12), ('WCSC2003', 13), ('WCSC2006', 16)]:
            game = Path(folder) / 'final' / 'game.csa'
            self.assertEqual(extractor.infer_wcsc_event_key(game), f'wcsc{number}')
            self.assertEqual(extractor.infer_year_from_path(game, 'wcsc'), 1990 + number)
        self.assertEqual(extractor.infer_year_from_path(Path('wcso1.zip'), 'wcsc'), 2020)
        self.assertEqual(extractor.infer_year_from_path(Path('wcso1/WCSC36+F1_1.csa'), 'wcsc'), 2026)
        self.assertEqual(extractor.infer_wcsc_stage(Path('final/WCSC36+U1_1.csa')), 'U')

    def test_wcsc_early_main_league_qualifies_players(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'wcsc7'
            for folder, name, move in [('HONSEN', 'Alice', '+7776FU'),
                                       ('YOSEN', 'Alice', '+2726FU'),
                                       ('YOSEN', 'Other', '+9796FU')]:
                (root / folder).mkdir(parents=True, exist_ok=True)
                (root / folder / f'{name}.csa').write_text(
                    f'V2.2\nN+{name}\nN-{folder}\nPI\n+\n{move}\n%TORYO\n')
            output = root / 'out.txt'
            extractor.run_extractor(root, output, source_kind='wcsc', wcsc_finalists_only=True)
            self.assertEqual(set(output.read_text().splitlines()), {'startpos moves 7g7f', 'startpos moves 2g2f'})

    def test_archive_in_tournament_folder_keeps_year_for_filtering(self):
        for tournament, year in [('wcsc36', 2026), ('wcso1', 2020)]:
            for selection in ('parent', 'tournament', 'nested'):
                with self.subTest(tournament=tournament, selection=selection), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    source = root / tournament
                    source.mkdir()
                    nested = source / 'records'
                    nested.mkdir()
                    with zipfile.ZipFile(nested / 'results.zip', 'w') as archive:
                        archive.writestr('game.csa', 'V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n')
                    output = root / 'output.txt'
                    with patch.object(Path, 'cwd', return_value=root):
                        input_dir = {'parent': root, 'tournament': source, 'nested': nested}[selection]
                        stats = extractor.run_extractor(input_dir, output,
                                                        source_kind='wcsc', start_year=year, end_year=year)
                    self.assertEqual(stats.selected, 1)
                    self.assertEqual(output.read_text().splitlines(), ['startpos moves 7g7f'])

    def test_year_filter_checks_tournament_directories_inside_unknown_zip(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game = 'V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n'
            with zipfile.ZipFile(root / 'games.zip', 'w') as archive:
                archive.writestr('wcsc35/old.csa', game)
                archive.writestr('wcsc36/current.csa', game.replace('+7776FU', '+2726FU'))
            output = root / 'output.txt'
            with patch.object(Path, 'cwd', return_value=root):
                stats = extractor.run_extractor(root, output, source_kind='wcsc',
                                                start_year=2026, end_year=2026)
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().splitlines(), ['startpos moves 2g2f'])

    def test_duplicate_7z_paths_do_not_silently_drop_a_game(self):
        try:
            import py7zr
        except ImportError:
            self.skipTest('py7zr unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input'
            source.mkdir()
            first = root / 'first.csa'
            second = root / 'second.csa'
            first.write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n')
            second.write_text(first.read_text().replace('+7776FU', '+2726FU'))
            with py7zr.SevenZipFile(source / 'games.7z', 'w') as archive:
                archive.write(first, arcname='game.csa')
                archive.write(second, arcname='game.csa')
            output = root / 'output.txt'
            output.write_text('previous result\n')
            with patch.object(Path, 'cwd', return_value=root):
                with self.assertRaisesRegex(RuntimeError, 'duplicate 7z member path'):
                    extractor.run_extractor(source, output)
            self.assertEqual(output.read_text(), 'previous result\n')

    def test_duplicate_zip_paths_do_not_silently_drop_a_game(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / 'output.txt'
            output.write_text('previous result\n')
            first = 'V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n'
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', UserWarning)
                with zipfile.ZipFile(root / 'games.zip', 'w') as archive:
                    archive.writestr('game.csa', first)
                    archive.writestr('game.csa', first.replace('+7776FU', '+2726FU'))
            with patch.object(Path, 'cwd', return_value=root):
                with self.assertRaisesRegex(RuntimeError, 'duplicate zip member path'):
                    extractor.run_extractor(root, output)
            self.assertEqual(output.read_text(), 'previous result\n')

    def test_text_output_cannot_replace_link_target_of_kifu_or_archive(self):
        for suffix, content in (('.csa', b'V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n'),
                                ('.zip', b'archive data')):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                output = root / 'output.txt'
                output.write_bytes(content)
                try:
                    (root / ('game' + suffix)).symlink_to(output)
                except OSError as exc:
                    self.skipTest(f'symlinks unavailable: {exc}')
                with self.assertRaisesRegex(ValueError, 'output must not be a kifu or archive'):
                    extractor.run_extractor(root, output)
                self.assertEqual(output.read_bytes(), content)

    def test_kifu_or_archive_cannot_be_replaced_by_output(self):
        for name, data in (('game.csa', b'V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n'),
                           ('games.zip', b'archive data')):
            for kind in ('same', 'hardlink', 'symlink'):
                with self.subTest(name=name, kind=kind), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    source = root / name
                    source.write_bytes(data)
                    output = source if kind == 'same' else root / ('out' + source.suffix)
                    if kind == 'hardlink':
                        os.link(source, output)
                    elif kind == 'symlink':
                        try:
                            output.symlink_to(source)
                        except OSError as exc:
                            self.skipTest(f'symlinks unavailable: {exc}')
                    with self.assertRaisesRegex(ValueError, 'output must not be a kifu or archive'):
                        extractor.run_extractor(root, output)
                    self.assertEqual(source.read_bytes(), data)

    def test_player_list_cannot_be_replaced_by_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'game.csa').write_text('V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n')
            players = root / 'players.txt'
            players.write_text('Alice\n')
            with self.assertRaisesRegex(ValueError, 'output must not be a player-list'):
                extractor.run_extractor(root, players, either_player_list=players)
            self.assertEqual(players.read_text(), 'Alice\n')

    def test_archive_search_follows_symlinks_without_following_cycles(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, external = root / 'input', root / 'external'
            source.mkdir()
            external.mkdir()
            archive = external / 'games.zip'
            with zipfile.ZipFile(archive, 'w') as file:
                file.writestr('game.csa', 'V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n')
            try:
                (source / 'link').symlink_to(external, target_is_directory=True)
                (external / 'cycle').symlink_to(source, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f'directory symlinks unavailable: {exc}')
            self.assertEqual([path.resolve() for path in extractor.iter_archive_files(source)], [archive.resolve()])
            with patch.object(Path, 'cwd', return_value=root):
                stats = extractor.run_extractor(source, root / 'output.txt')
            self.assertEqual(stats.selected, 1)
            self.assertEqual((root / 'output.txt').read_text().strip(), 'startpos moves 7g7f')

    def test_directory_symlink_cycle_is_skipped_but_other_links_are_followed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, external = root / 'input', root / 'external'
            source.mkdir()
            external.mkdir()
            (source / 'local.csa').write_text('local')
            (external / 'remote.csa').write_text('remote')
            nested = source / 'nested'
            nested.mkdir()
            try:
                (nested / 'cycle').symlink_to(source, target_is_directory=True)
                (source / 'link').symlink_to(external, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f'directory symlinks unavailable: {exc}')
            found = list(extractor.iter_kifu_files(source))
            self.assertCountEqual([path.resolve() for path in found],
                                  [(source / 'local.csa').resolve(), (external / 'remote.csa').resolve()])

    def test_other_active_extraction_is_not_scanned_as_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with zipfile.ZipFile(root / 'games.zip', 'w') as archive:
                archive.writestr('game.csa', 'V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n')
                archive.writestr('nested.zip', b'not an input archive')
            with patch.object(Path, 'cwd', return_value=root):
                with extractor.extracted_archive_roots(root, year_filter=None, verbose=False):
                    stats = extractor.run_extractor(root, root / 'output.txt')
            self.assertEqual(stats.scanned, 1)
            self.assertEqual(stats.selected, 1)
            self.assertEqual(stats.skipped_duplicate, 0)

    def test_archive_extraction_inside_input_is_not_scanned_twice(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive_game = 'V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n'
            other_game = archive_game.replace('+7776FU', '+2726FU')
            with zipfile.ZipFile(root / 'games.zip', 'w') as archive:
                archive.writestr('game.csa', archive_game)
            (root / 'tmp').mkdir()
            (root / 'tmp' / 'ordinary.csa').write_text(other_game)
            with patch.object(Path, 'cwd', return_value=root):
                stats = extractor.run_extractor(root, root / 'output.txt')
            self.assertEqual(stats.scanned, 2)
            self.assertEqual(stats.selected, 2)
            self.assertEqual(stats.skipped_duplicate, 0)
            self.assertEqual(set((root / 'output.txt').read_text().splitlines()),
                             {'startpos moves 7g7f', 'startpos moves 2g2f'})
            self.assertTrue((root / 'tmp' / 'ordinary.csa').exists())

    def test_concurrent_archive_extractions_do_not_touch_existing_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'input'
            source.mkdir()
            with zipfile.ZipFile(source / 'games.zip', 'w') as archive:
                archive.writestr('game.csa', 'game data')
            tmp = root / 'tmp'
            existing = tmp / f'kif-extractor-archives-{os.getpid()}'
            existing.mkdir(parents=True)
            sentinel = existing / 'keep.txt'
            sentinel.write_text('preserve')
            with patch.object(Path, 'cwd', return_value=root):
                with extractor.extracted_archive_roots(source, year_filter=None, verbose=False) as first:
                    self.assertEqual((first[0] / 'game.csa').read_text(), 'game data')
                    with extractor.extracted_archive_roots(source, year_filter=None, verbose=False) as second:
                        self.assertNotEqual(first[0], second[0])
                        self.assertEqual((first[0] / 'game.csa').read_text(), 'game data')
                        self.assertEqual((second[0] / 'game.csa').read_text(), 'game data')
                    self.assertTrue((first[0] / 'game.csa').exists())
                self.assertEqual(sentinel.read_text(), 'preserve')
                self.assertTrue(tmp.is_dir())
                self.assertEqual(list(tmp.iterdir()), [existing])

    def test_missing_input_does_not_replace_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / 'think_sfens.txt'
            output.write_text('previous results\n')
            with self.assertRaises(FileNotFoundError):
                extractor.run_extractor(root / 'missing', output)
            self.assertEqual(output.read_text(), 'previous results\n')

    def test_unreadable_subdirectory_does_not_replace_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_dir = root / 'input'
            denied = input_dir / 'denied'
            denied.mkdir(parents=True)
            output = root / 'think_sfens.txt'
            output.write_text('previous results\n')
            original_iterdir = Path.iterdir

            def guarded_iterdir(path):
                if path == denied:
                    raise PermissionError('cannot read directory')
                return original_iterdir(path)

            with patch.object(Path, 'iterdir', guarded_iterdir):
                with self.assertRaises(PermissionError):
                    extractor.run_extractor(input_dir, output)
            self.assertEqual(output.read_text(), 'previous results\n')

    def test_unreadable_kifu_does_not_replace_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_dir = root / 'input'
            input_dir.mkdir()
            (input_dir / 'game.kif').write_text('棋譜', encoding='utf-8')
            output = root / 'think_sfens.txt'
            output.write_text('previous results\n')
            with patch.object(extractor, 'read_text', side_effect=PermissionError('cannot read game')):
                with self.assertRaises(PermissionError):
                    extractor.run_extractor(input_dir, output)
            self.assertEqual(output.read_text(), 'previous results\n')

    def test_finalist_and_rating_scans_report_io_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game = root / 'game.csa'
            game.write_text('')
            with patch.object(Path, 'open', side_effect=PermissionError('cannot read game')):
                with self.assertRaises(PermissionError):
                    extractor.collect_high_rating_players_from_headers(
                        [game], thresholds=[1000], year_filter=None, date_filter=None, verbose=False)
            with patch.object(Path, 'open', side_effect=PermissionError('cannot read game')):
                with self.assertRaises(PermissionError):
                    extractor.denryu_header_contains_final(game)

    def test_failed_output_write_preserves_previous_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / 'think_sfens.txt'
            output.write_text('previous results\n')
            with patch.object(extractor, 'position_line', side_effect=['startpos moves 7g7f', OSError('disk full')]):
                with self.assertRaises(OSError):
                    extractor.write_position_lines([object(), object()], output)
            self.assertEqual(output.read_text(), 'previous results\n')
            self.assertEqual(list(root.iterdir()), [output])


if __name__ == '__main__':
    unittest.main()
