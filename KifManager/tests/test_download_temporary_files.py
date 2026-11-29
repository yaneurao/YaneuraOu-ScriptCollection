import io
import os
import struct
import shutil
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import denryu_kif_downloader_core as denryu
import wcsc_kif_downloader_core as wcsc
import floodgate_kif_downloader_core as floodgate
import shogidb2_kif_downloader as shogidb2


class DownloadTemporaryTests(unittest.TestCase):
    def test_live_download_rejects_filename_collisions_before_fetching_kifu(self):
        for module in (denryu, wcsc):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with patch.object(module, 'fetch_bytes') as fetch:
                    if module is denryu:
                        games = [('game?', 'one'), ('game*', 'two')]
                        with patch.object(module, 'fetch_live_game_list', return_value=('list', games)):
                            with self.assertRaisesRegex(module.DenryuDownloadError, 'ファイル名が重複'):
                                module.download_denryu_from_live(
                                    key='denryu', source_url='https://example.test/denryusen/dr7_prd/',
                                    output_dir=root / 'denryu', limiter=module.RateLimiter(0),
                                    overwrite=True, timeout=1, log=None)
                    else:
                        urls = ['https://example.test/first/game.csa', 'https://example.test/second/game.csa']
                        with patch.object(module, 'fetch_kifu_urls', return_value=('list', urls)):
                            with self.assertRaisesRegex(module.DownloadError, 'ファイル名が重複'):
                                module.download_wcsc_kif(module.WcscDownloadJob(
                                    'wcsc35', root, 0, overwrite=True, timeout=1, use_live_page=True))
                    fetch.assert_not_called()
                self.assertEqual(list(root.iterdir()), [])

    def test_live_download_write_failure_preserves_existing_kifu(self):
        for module in (denryu, wcsc):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                output = root / ('denryu' if module is denryu else 'wcsc35')
                output.mkdir()
                existing = output / 'game.csa'
                existing.write_bytes(b'previous')
                def fail_after_partial_write(path, data):
                    with path.open('wb') as file:
                        file.write(data[:2])
                    raise OSError('disk full')
                with patch.object(Path, 'write_bytes', new=fail_after_partial_write), \
                     patch.object(module, 'fetch_bytes', return_value=b'new content'):
                    if module is denryu:
                        with patch.object(module, 'fetch_live_game_list', return_value=('list', [('game', 'Game')])):
                            with self.assertRaisesRegex(OSError, 'disk full'):
                                module.download_denryu_from_live(
                                    key='denryu', source_url='https://example.test/denryusen/dr7_prd/',
                                    output_dir=output, limiter=module.RateLimiter(0), overwrite=True,
                                    timeout=1, log=None)
                    else:
                        with patch.object(module, 'fetch_kifu_urls', return_value=('list', ['https://example.test/game.csa'])):
                            with self.assertRaisesRegex(OSError, 'disk full'):
                                module.download_wcsc_kif(module.WcscDownloadJob(
                                    'wcsc35', root, 0, overwrite=True, timeout=1, use_live_page=True))
                self.assertEqual(existing.read_bytes(), b'previous')
                self.assertEqual(list(output.iterdir()), [existing])

    def test_floodgate_rejects_colliding_destinations_before_downloading(self):
        from datetime import date
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            existing = root / '20261129' / 'game.csa'
            existing.parent.mkdir()
            existing.write_bytes(b'previous')
            html = b'<a href="first/game.csa">one</a><a href="second/game.csa">two</a>'
            with patch.object(floodgate, 'fetch_bytes', return_value=html), \
                 patch.object(floodgate, 'download_changed_file') as download:
                with self.assertRaisesRegex(floodgate.FloodgateDownloadError, 'ファイル名が重複'):
                    floodgate.download_daily_csa_files(root, page_url='https://example.test/',
                        label='test', fallback_date=date(2026, 11, 29), timeout=1)
                download.assert_not_called()
            self.assertEqual(existing.read_bytes(), b'previous')

    def test_floodgate_repeated_identical_link_is_downloaded_once(self):
        from datetime import date
        with tempfile.TemporaryDirectory() as directory:
            html = b'<a href="game.csa">one</a><a href="game.csa">two</a>'
            with patch.object(floodgate, 'fetch_bytes', return_value=html), \
                 patch.object(floodgate, 'download_changed_file', return_value=(3, False, 3, None)) as download:
                stats = floodgate.download_daily_csa_files(Path(directory), page_url='https://example.test/',
                    label='test', fallback_date=date(2026, 11, 29), timeout=1)
            self.assertEqual(stats.found, 1)
            self.assertEqual(stats.downloaded, 1)
            download.assert_called_once()

    def test_floodgate_rejects_encoded_path_separators_in_filenames(self):
        for url in ('https://example.test/%2e%2e%2fgame.csa',
                    'https://example.test/%2e%2e%5cgame.csa',
                    'https://example.test/%2foutside.csa',
                    'https://example.test/bad%00name.csa'):
            with self.subTest(url=url):
                with self.assertRaisesRegex(floodgate.FloodgateDownloadError, '安全なCSAファイル名'):
                    floodgate.csa_filename_from_url(url)
        self.assertEqual(floodgate.csa_filename_from_url('https://example.test/%E6%A3%8B%E8%AD%9C.csa'), '棋譜.csa')

    @unittest.skipUnless(shutil.which('7z'), '7z unavailable')
    def test_real_external_lha_extraction_with_japanese_filename(self):
        try:
            import lhafile
        except ImportError:
            self.skipTest('lhafile unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive, output, work = root / 'game.lzh', root / 'output', root / 'work'
            output.mkdir()
            work.mkdir()
            name, data = '棋譜.csa'.encode('cp932'), b'game data'
            header = struct.pack('<BB5sII4sBBB', 22 + len(name), 0, b'-lh0-',
                                 len(data), len(data), bytes(4), 0, 0, len(name))
            header += name + struct.pack('<H', lhafile.crc16(data))
            header = header[:1] + bytes([sum(header[2:]) % 256]) + header[2:]
            archive.write_bytes(header + data + b'\0')
            members = wcsc.list_lha_members(archive)
            result = wcsc.extract_lha_archive_with_external(
                archive, output, work, False, None, expected_members=members)
            self.assertEqual(result, (1, 1, 0))
            self.assertEqual((output / '棋譜.csa').read_bytes(), data)

    @unittest.skipUnless(shutil.which('7z'), '7z unavailable')
    def test_real_external_lha_extraction_with_japanese_directories(self):
        try:
            import lhafile
        except ImportError:
            self.skipTest('lhafile unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive, output, work = root / 'games.lzh', root / 'output', root / 'work'
            output.mkdir()
            work.mkdir()
            def entry(filename, data):
                name = filename.encode('cp932')
                header = struct.pack('<BB5sII4sBBB', 22 + len(name), 0, b'-lh0-',
                                     len(data), len(data), bytes(4), 0, 0, len(name))
                header += name + struct.pack('<H', lhafile.crc16(data))
                return header[:1] + bytes([sum(header[2:]) % 256]) + header[2:] + data
            archive.write_bytes(entry('大会\\棋譜.csa', b'game one')
                                + entry('大会\\決勝.csa', b'game two') + b'\0')
            members = wcsc.list_lha_members(archive)
            result = wcsc.extract_lha_archive_with_external(
                archive, output, work, False, None, expected_members=members)
            self.assertEqual(result, (2, 2, 0))
            self.assertEqual((output / '大会' / '棋譜.csa').read_bytes(), b'game one')
            self.assertEqual((output / '大会' / '決勝.csa').read_bytes(), b'game two')

    def test_real_lhafile_lists_unsupported_compression_for_external_validation(self):
        try:
            import lhafile  # noqa: F401
        except ImportError:
            self.skipTest('lhafile unavailable')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            name, data = b'game.csa', b'abcd'
            header = struct.pack('<BB5sII4sBBB', 22 + len(name), 0, b'-lh4-',
                                 len(data), len(data), bytes(4), 0, 0, len(name))
            header += name + struct.pack('<H', 0)
            header = header[:1] + bytes([sum(header[2:]) % 256]) + header[2:]
            archive = root / 'game.lzh'
            archive.write_bytes(header + data + b'\0')
            with self.assertRaises(wcsc.UnsupportedLhaCompressionError):
                wcsc.list_lha_members(archive)
            expected = [wcsc.LhaMember('game.csa', 'game.csa', 4)]
            self.assertEqual(wcsc.list_lha_members(archive, allow_unsupported=True), expected)
            with patch.object(wcsc, 'extract_lha_archive_with_external', return_value=(1, 1, 0)) as external:
                wcsc.extract_lha_archive(archive_path=archive, output_dir=root, work_dir=root,
                                         overwrite=False, log=None)
            self.assertEqual(external.call_args.kwargs['expected_members'], expected)

    @unittest.skipIf(os.name == 'nt', 'Windows cannot create filenames containing ? or *')
    def test_external_lha_sanitizes_names_and_detects_collisions(self):
        for collision in (False, True):
            with self.subTest(collision=collision), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                output, work = root / 'output', root / 'work'
                output.mkdir()
                work.mkdir()
                existing = output / 'a_.csa'
                existing.write_bytes(b'old')
                members = [wcsc.LhaMember('a?.csa', 'a_.csa', 4)]
                def extract(*args, **kwargs):
                    staging = work / 'external-extract'
                    (staging / 'a?.csa').write_bytes(b'full')
                    if collision:
                        (staging / 'a*.csa').write_bytes(b'also')
                    return Mock(returncode=0)
                with patch.object(wcsc, 'find_external_lha_extract_command', return_value=['fake']), \
                     patch.object(wcsc.subprocess, 'run', side_effect=extract):
                    if collision:
                        with self.assertRaisesRegex(wcsc.DownloadError, '重複'):
                            wcsc.extract_lha_archive_with_external(root / 'input.lzh', output, work, True, None,
                                                                   expected_members=members)
                    else:
                        self.assertEqual(wcsc.extract_lha_archive_with_external(
                            root / 'input.lzh', output, work, True, None, expected_members=members), (1, 1, 0))
                self.assertEqual(existing.read_bytes(), b'old' if collision else b'full')

    def test_external_lha_valid_members_are_published(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output, work = root / 'output', root / 'work'
            output.mkdir()
            work.mkdir()
            members = [wcsc.LhaMember('a', 'a.csa', 4), wcsc.LhaMember('b', 'b.csa', 4)]
            def extract(*args, **kwargs):
                staging = work / 'external-extract'
                (staging / 'a.csa').write_bytes(b'aaaa')
                (staging / 'b.csa').write_bytes(b'bbbb')
                return Mock(returncode=0)
            with patch.object(wcsc, 'find_external_lha_extract_command', return_value=['fake']), \
                 patch.object(wcsc.subprocess, 'run', side_effect=extract):
                counts = wcsc.extract_lha_archive_with_external(root / 'input.lzh', output, work, True, None,
                                                               expected_members=members)
            self.assertEqual(counts, (2, 2, 0))
            self.assertEqual((output / 'a.csa').read_bytes(), b'aaaa')
            self.assertEqual((output / 'b.csa').read_bytes(), b'bbbb')

    def test_external_lha_validates_expected_members_before_publishing(self):
        for scenario in ('missing', 'short', 'duplicate'):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                output, work = root / 'output', root / 'work'
                output.mkdir()
                work.mkdir()
                existing = output / 'a.csa'
                existing.write_bytes(b'old')
                members = [wcsc.LhaMember('a', 'a.csa', 4), wcsc.LhaMember('b', 'b.csa', 4)]
                if scenario == 'duplicate':
                    members[1] = wcsc.LhaMember('b', 'a.csa', 4)
                def extract(*args, **kwargs):
                    staging = work / 'external-extract'
                    (staging / 'a.csa').write_bytes(b'full')
                    if scenario == 'short':
                        (staging / 'b.csa').write_bytes(b'bad')
                    return Mock(returncode=0)
                with patch.object(wcsc, 'find_external_lha_extract_command', return_value=['fake']), \
                     patch.object(wcsc.subprocess, 'run', side_effect=extract):
                    with self.assertRaises(wcsc.DownloadError):
                        wcsc.extract_lha_archive_with_external(root / 'input.lzh', output, work, True, None,
                                                               expected_members=members)
                self.assertEqual(existing.read_bytes(), b'old')
                self.assertEqual(list(output.iterdir()), [existing])

    def test_external_lha_scan_failure_preserves_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output, work = root / 'output', root / 'work'
            output.mkdir()
            work.mkdir()
            existing = output / 'game.csa'
            existing.write_bytes(b'previous')
            def extract(*args, **kwargs):
                (work / 'external-extract' / 'game.csa').write_bytes(b'new')
                return Mock(returncode=0)
            def failed_walk(path, onerror):
                yield str(path), ['unreadable'], ['game.csa']
                onerror(PermissionError('unreadable directory'))
            with patch.object(wcsc, 'find_external_lha_extract_command', return_value=['fake']), \
                 patch.object(wcsc.subprocess, 'run', side_effect=extract), \
                 patch.object(os, 'walk', failed_walk):
                with self.assertRaisesRegex(PermissionError, 'unreadable directory'):
                    wcsc.extract_lha_archive_with_external(root / 'input.lzh', output, work, True, None)
            self.assertEqual(existing.read_bytes(), b'previous')

    def test_external_lha_rejects_link_outside_staging(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output, work = root / 'output', root / 'work'
            output.mkdir()
            work.mkdir()
            outside = root / 'outside.csa'
            outside.write_bytes(b'outside')
            def extract(*args, **kwargs):
                try:
                    (work / 'external-extract' / 'game.csa').symlink_to(outside)
                except OSError as exc:
                    self.skipTest(f'symlinks unavailable: {exc}')
                return Mock(returncode=0)
            with patch.object(wcsc, 'find_external_lha_extract_command', return_value=['fake']), \
                 patch.object(wcsc.subprocess, 'run', side_effect=extract):
                with self.assertRaisesRegex(wcsc.DownloadError, '出力フォルダ外'):
                    wcsc.extract_lha_archive_with_external(root / 'input.lzh', output, work, True, None)
            self.assertEqual(list(output.iterdir()), [])
            self.assertEqual(outside.read_bytes(), b'outside')

    def test_lha_unsupported_member_triggers_external_extractor_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive, output, work = root / 'games.lzh', root / 'output', root / 'work'
            archive.write_bytes(b'fake archive')
            output.mkdir()
            work.mkdir()
            existing = output / 'game.csa'
            existing.write_bytes(b'old')
            entries = [SimpleNamespace(filename='game.csa', compress_type=b'-lh5-', file_size=3),
                       SimpleNamespace(filename='other.csa', compress_type=b'-lh4-', file_size=3)]
            class FakeLhaFile:
                def __init__(self, stream): pass
                def infolist(self): return entries
            fake_lha = SimpleNamespace(LhaFile=FakeLhaFile,
                                       Lhafile=SimpleNamespace(SUPPORTED_COMPRESS_TYPE=(b'-lh5-', b'-lhd-')))
            with patch.object(wcsc, 'import_lhafile_module', return_value=fake_lha), \
                 patch.object(wcsc, 'read_lha_member') as read, \
                 patch.object(wcsc, 'extract_lha_archive_with_external', return_value=(2, 2, 0)) as external:
                counts = wcsc.extract_lha_archive(archive_path=archive, output_dir=output,
                                                   work_dir=work, overwrite=True, log=None)
            self.assertEqual(counts, (2, 2, 0))
            external.assert_called_once()
            read.assert_not_called()
            self.assertEqual(existing.read_bytes(), b'old')

    def test_lha_replaces_incomplete_existing_files_without_overwrite(self):
        for external in (False, True):
            with self.subTest(external=external), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                output, work = root / 'output', root / 'work'
                output.mkdir()
                work.mkdir()
                (output / 'short.csa').write_bytes(b'ol')
                (output / 'same.csa').write_bytes(b'keep')
                data = {'short.csa': b'full', 'same.csa': b'new!'}
                if external:
                    def extract(*args, **kwargs):
                        staging = work / 'external-extract'
                        for name, contents in data.items():
                            (staging / name).write_bytes(contents)
                        return Mock(returncode=0)
                    with patch.object(wcsc, 'find_external_lha_extract_command', return_value=['fake']), \
                         patch.object(wcsc.subprocess, 'run', side_effect=extract):
                        counts = wcsc.extract_lha_archive_with_external(root / 'input.lzh', output, work, False, None)
                else:
                    members = [wcsc.LhaMember(name, name, len(contents)) for name, contents in data.items()]
                    with patch.object(wcsc, 'list_lha_members', return_value=members), \
                         patch.object(wcsc, 'read_lha_member', side_effect=lambda archive, name: data[name]) as read:
                        counts = wcsc.extract_lha_archive_with_lhafile(root / 'input.lzh', output, False, None)
                        self.assertEqual(read.call_count, 1)
                self.assertEqual(counts, (2, 1, 1))
                self.assertEqual((output / 'short.csa').read_bytes(), b'full')
                self.assertEqual((output / 'same.csa').read_bytes(), b'keep')

    def test_invalid_archive_size_marker_does_not_prevent_download(self):
        for module in (denryu, wcsc):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                marker = module.archive_size_marker_path(root, 'games.zip')
                marker.write_bytes(b'\xff')
                self.assertIsNone(module.read_archive_size_marker(root, 'games.zip'))
                self.assertFalse(module.should_skip_archive_download(root, 'games.zip', 100, False))

    def test_archive_size_marker_write_failure_preserves_previous_marker(self):
        for module in (denryu, wcsc):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                marker = module.archive_size_marker_path(root, 'games.zip')
                marker.write_text('100')
                with patch.object(Path, 'replace', side_effect=PermissionError('locked')):
                    with self.assertRaises(PermissionError):
                        module.write_archive_size_marker_if_needed(root, 'games.zip', 200)
                self.assertEqual(marker.read_text(), '100')
                self.assertEqual(list(root.iterdir()), [marker])

    def test_7z_truncated_member_preserves_existing_output(self):
        for module in (denryu, wcsc):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                output, work = root / 'output', root / 'work'
                output.mkdir()
                work.mkdir()
                existing = output / 'a.csa'
                existing.write_bytes(b'previous')
                entries = [SimpleNamespace(filename='a.csa', is_file=True, uncompressed=4),
                           SimpleNamespace(filename='b.csa', is_file=True, uncompressed=4)]
                class Archive:
                    def __init__(self, *args, **kwargs): pass
                    def __enter__(self): return self
                    def __exit__(self, *args): pass
                    def list(self): return entries
                    def extract(self, *, path, targets):
                        (path / 'a.csa').write_bytes(b'full')
                        (path / 'b.csa').write_bytes(b'bad')
                error_type = module.DenryuDownloadError if module is denryu else module.DownloadError
                with patch.dict(sys.modules, {'py7zr': SimpleNamespace(SevenZipFile=Archive)}):
                    with self.assertRaisesRegex(error_type, '展開サイズが一致しません'):
                        module.extract_7z_archive(root / 'input.7z', output, work, True, None)
                self.assertEqual(existing.read_bytes(), b'previous')
                self.assertEqual(list(output.iterdir()), [existing])

    def test_7z_duplicate_and_missing_members_preserve_existing_output(self):
        for module in (denryu, wcsc):
            for duplicate in (False, True):
                with self.subTest(module=module.__name__, duplicate=duplicate), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    output, work = root / 'output', root / 'work'
                    output.mkdir()
                    work.mkdir()
                    existing = output / 'game.csa'
                    existing.write_bytes(b'old')
                    entries = [SimpleNamespace(filename='game.csa', is_file=True)]
                    if duplicate:
                        entries.append(SimpleNamespace(filename='game.csa', is_file=True))
                    class Archive:
                        def __init__(self, *args, **kwargs): pass
                        def __enter__(self): return self
                        def __exit__(self, *args): pass
                        def list(self): return entries
                        def extract(self, **kwargs): pass
                    fake_py7zr = SimpleNamespace(SevenZipFile=Archive)
                    error_type = module.DenryuDownloadError if module is denryu else module.DownloadError
                    with patch.dict(sys.modules, {'py7zr': fake_py7zr}):
                        with self.assertRaises(error_type):
                            module.extract_7z_archive(root / 'input.7z', output, work, True, None)
                    self.assertEqual(existing.read_bytes(), b'old')
                    self.assertEqual(list(output.iterdir()), [existing])

    def test_real_7z_distinct_members_are_extracted(self):
        try:
            import py7zr
        except ImportError:
            self.skipTest('py7zr unavailable')
        for module in (denryu, wcsc):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                output, work = root / 'output', root / 'work'
                output.mkdir()
                work.mkdir()
                source = root / 'source.csa'
                source.write_bytes(b'game')
                archive = root / 'games.7z'
                with py7zr.SevenZipFile(archive, 'w') as file:
                    file.write(source, arcname='nested/game.csa')
                    file.write(source, arcname='__MACOSX/ignored.csa')
                self.assertEqual(module.extract_7z_archive(archive, output, work, False, None), (1, 1, 0))
                self.assertEqual((output / 'nested' / 'game.csa').read_bytes(), b'game')
                self.assertFalse((work / '7z-extract' / '__MACOSX').exists())

    def test_lha_publish_failure_preserves_existing_output(self):
        for external in (False, True):
            with self.subTest(external=external), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                output, work = root / 'output', root / 'work'
                output.mkdir()
                work.mkdir()
                existing = output / 'game.csa'
                existing.write_bytes(b'old')
                if external:
                    def extract(*args, **kwargs):
                        (work / 'external-extract' / 'game.csa').write_bytes(b'new')
                        return Mock(returncode=0)
                    with patch.object(wcsc, 'find_external_lha_extract_command', return_value=['fake']), \
                         patch.object(wcsc.subprocess, 'run', side_effect=extract), \
                         patch.object(Path, 'replace', side_effect=PermissionError('locked')):
                        with self.assertRaises(PermissionError):
                            wcsc.extract_lha_archive_with_external(root / 'input.lzh', output, work, True, None)
                else:
                    members = [wcsc.LhaMember('game.csa', 'game.csa')]
                    with patch.object(wcsc, 'list_lha_members', return_value=members), \
                         patch.object(wcsc, 'read_lha_member', return_value=b'new'), \
                         patch.object(Path, 'replace', side_effect=PermissionError('locked')):
                        with self.assertRaises(PermissionError):
                            wcsc.extract_lha_archive_with_lhafile(root / 'input.lzh', output, True, None)
                self.assertEqual(existing.read_bytes(), b'old')
                self.assertEqual(list(output.iterdir()), [existing])

    def test_lha_duplicate_names_are_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            existing = root / 'game.csa'
            existing.write_bytes(b'old')
            members = [wcsc.LhaMember('one', 'game.csa'), wcsc.LhaMember('two', 'game.csa')]
            with patch.object(wcsc, 'list_lha_members', return_value=members), \
                 patch.object(wcsc, 'read_lha_member') as read:
                with self.assertRaisesRegex(wcsc.DownloadError, '重複'):
                    wcsc.extract_lha_archive_with_lhafile(root / 'input.lzh', root, True, None)
                read.assert_not_called()
            self.assertEqual(existing.read_bytes(), b'old')

    def test_zip_distinct_paths_are_extracted(self):
        for module in (denryu, wcsc):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                archive, output = root / 'games.zip', root / 'output'
                output.mkdir()
                with zipfile.ZipFile(archive, 'w') as file:
                    file.writestr('first/a.csa', b'first')
                    file.writestr('second/a.csa', b'second')
                counts = module.extract_zip_archive(archive_path=archive, output_dir=output,
                                                    overwrite=False, log=None)
                self.assertEqual(counts, (2, 2, 0))
                self.assertEqual((output / 'first' / 'a.csa').read_bytes(), b'first')
                self.assertEqual((output / 'second' / 'a.csa').read_bytes(), b'second')

    def test_zip_conflicting_or_invalid_paths_do_not_modify_outputs(self):
        for module in (denryu, wcsc):
            for second in ('a*.csa', '../outside.csa'):
                with self.subTest(module=module.__name__, second=second), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    archive, output = root / 'games.zip', root / 'output'
                    output.mkdir()
                    existing = output / 'a_.csa'
                    existing.write_bytes(b'old')
                    with zipfile.ZipFile(archive, 'w') as file:
                        file.writestr('a?.csa', b'new first')
                        file.writestr(second, b'new second')
                    error_type = module.DenryuDownloadError if module is denryu else module.DownloadError
                    with self.assertRaises(error_type):
                        module.extract_zip_archive(archive_path=archive, output_dir=output,
                                                   overwrite=True, log=None)
                    self.assertEqual(existing.read_bytes(), b'old')
                    self.assertEqual(list(output.iterdir()), [existing])

    def test_failed_archive_extraction_invalidates_old_success_marker(self):
        for module in (denryu, wcsc):
            for failure in ('download', 'extract'):
                with self.subTest(module=module.__name__, failure=failure), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    output = root / 'output'
                    output.mkdir()
                    marker = module.archive_size_marker_path(output, 'games.zip')
                    marker.write_text('100')
                    url_name = 'find_archive_url' if module is denryu else 'fetch_wcsc_archive_url'
                    download_error = OSError('download failed') if failure == 'download' else None
                    with patch.object(Path, 'cwd', return_value=root), \
                         patch.object(module, url_name, return_value='https://example.test/games.zip'), \
                         patch.object(module, 'fetch_archive_content_length', return_value=100), \
                         patch.object(module, 'download_to_file', return_value=100, side_effect=download_error), \
                         patch.object(module, 'extract_archive', side_effect=OSError('extract failed')):
                        with self.assertRaises(OSError):
                            if module is denryu:
                                module.download_denryu_from_archive(
                                    key='event', source_url='https://example.test', explicit_archive_url='',
                                    output_dir=output, limiter=Mock(), overwrite=True, timeout=1, log=None)
                            else:
                                module.download_wcsc_archive_from_index(
                                    normalized_name='event', output_dir=output, limiter=Mock(),
                                    overwrite=True, timeout=1, log=None)
                    self.assertEqual(marker.exists(), failure == 'download')
                    if marker.exists():
                        self.assertEqual(marker.read_text(), '100')

    def test_archive_success_marker_is_written_only_after_completed_extraction(self):
        for module in (denryu, wcsc):
            for cancelled in (False, True):
                with self.subTest(module=module.__name__, cancelled=cancelled), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    output = root / 'output'
                    output.mkdir()
                    marker = module.archive_size_marker_path(output, 'games.zip')
                    marker.write_text('100')
                    stopped = False
                    def extract(**kwargs):
                        nonlocal stopped
                        stopped = cancelled
                        return 1, 1, 0
                    url_name = 'find_archive_url' if module is denryu else 'fetch_wcsc_archive_url'
                    with patch.object(Path, 'cwd', return_value=root), \
                         patch.object(module, url_name, return_value='https://example.test/games.zip'), \
                         patch.object(module, 'fetch_archive_content_length', return_value=100), \
                         patch.object(module, 'download_to_file', return_value=100), \
                         patch.object(module, 'extract_archive', side_effect=extract):
                        if module is denryu:
                            module.download_denryu_from_archive(
                                key='event', source_url='https://example.test', explicit_archive_url='',
                                output_dir=output, limiter=Mock(), overwrite=True, timeout=1, log=None,
                                should_stop=lambda: stopped)
                        else:
                            module.download_wcsc_archive_from_index(
                                normalized_name='event', output_dir=output, limiter=Mock(),
                                overwrite=True, timeout=1, log=None, should_stop=lambda: stopped)
                    self.assertEqual(marker.exists(), not cancelled)
                    if marker.exists():
                        self.assertEqual(marker.read_text(), '100')

    def test_stop_during_final_read_preserves_existing_output(self):
        for module in (floodgate, denryu, wcsc):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / 'game.csa'
                output.write_bytes(b'previous')
                stopped = False
                class Response(io.BytesIO):
                    def read(self, size=-1):
                        nonlocal stopped
                        data = super().read(size)
                        if not data:
                            stopped = True
                        return data
                response = Response(b'new data')
                with patch.object(module, 'urlopen', return_value=response):
                    if module is floodgate:
                        with patch.object(module, 'fetch_content_length', return_value=None):
                            with self.assertRaisesRegex(module.FloodgateDownloadError, '停止要求'):
                                module.download_changed_file('https://example.test/game', output, 1, lambda: stopped)
                    else:
                        error_type = module.DenryuDownloadError if module is denryu else module.DownloadError
                        with self.assertRaisesRegex(error_type, '停止要求'):
                            module.download_to_file('https://example.test/game', output,
                                                    Mock(wait=Mock(return_value=True)), 1, lambda: stopped)
                self.assertEqual(output.read_bytes(), b'previous')
                self.assertEqual(list(output.parent.iterdir()), [output])

    def test_floodgate_unknown_remote_size_compares_downloaded_content(self):
        for archive in (False, True):
            for new_data in (b'old!', b'new!'):
                with self.subTest(archive=archive, new_data=new_data), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    output = root / ('wdoor2026.7z' if archive else 'game.csa')
                    output.write_bytes(b'old!')
                    def fake_download(url, path, timeout, stop):
                        path.write_bytes(new_data)
                        return len(new_data)
                    with patch.object(floodgate, 'fetch_content_length', return_value=None), \
                         patch.object(floodgate, 'download_to_file', side_effect=fake_download):
                        if archive:
                            with patch.object(floodgate, 'find_archive_url', return_value='https://example.test/book'):
                                stats = floodgate.download_floodgate_kif(floodgate.FloodgateDownloadJob(2026, root))
                            skipped = stats.skipped
                        else:
                            _, skipped, _, _ = floodgate.download_changed_file(
                                'https://example.test/game', output, 1, None)
                    self.assertEqual(skipped, new_data == b'old!')
                    self.assertEqual(output.read_bytes(), new_data)
                    self.assertEqual(list(root.iterdir()), [output])

    def test_truncated_get_response_preserves_existing_output(self):
        for module in (floodgate, denryu, wcsc):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / 'game.csa'
                output.write_bytes(b'previous')
                response = io.BytesIO(b'truncated')
                response.headers = {'Content-Length': '20'}
                with patch.object(module, 'urlopen', return_value=response):
                    if module is floodgate:
                        with patch.object(module, 'fetch_content_length', return_value=None):
                            with self.assertRaisesRegex(module.FloodgateDownloadError, 'サイズが一致しません'):
                                module.download_changed_file('https://example.test/game', output, 1, None)
                    else:
                        error_type = module.DenryuDownloadError if module is denryu else module.DownloadError
                        with self.assertRaisesRegex(error_type, 'サイズが一致しません'):
                            module.download_to_file('https://example.test/game', output,
                                                    Mock(wait=Mock(return_value=True)), 1)
                self.assertEqual(output.read_bytes(), b'previous')
                self.assertEqual(list(output.parent.iterdir()), [output])

    def test_floodgate_completion_checks_last_game_and_inline_statements(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'game.csa'
            cases = [
                ('PI,+,+7776FU,%TORYO\n', True),
                ('PI\n+\n+7776FU\n%TORYO\n\'final comment\n', True),
                ('PI,+,+7776FU,%TORYO,/\nPI,+,+2726FU\n', False),
                ('PI\n+\n+7776FU\n%TORYO\n/\n', False),
                ('PI\n+\n+7776FU\n\'comment %TORYO\n', False),
            ]
            for contents, expected in cases:
                with self.subTest(contents=contents):
                    path.write_text(contents)
                    self.assertEqual(floodgate.is_complete_csa_file(path), expected)

    def test_floodgate_completed_csa_outcomes_skip_network(self):
        for terminal in ('%TSUMI', '%+ILLEGAL_ACTION', '%-ILLEGAL_ACTION'):
            with self.subTest(terminal=terminal), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'game.csa'
                path.write_text(f'PI\n+\n+7776FU\n{terminal}\n')
                self.assertTrue(floodgate.is_complete_csa_file(path))
                with patch.object(floodgate, 'fetch_content_length') as head, \
                     patch.object(floodgate, 'download_to_file') as download:
                    written, skipped, _, _ = floodgate.download_changed_file(
                        'https://example.test/game.csa', path, 1, None)
                self.assertTrue(skipped)
                self.assertEqual(written, 0)
                head.assert_not_called()
                download.assert_not_called()

    def test_partial_multigame_is_not_skipped_as_complete(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'game.csa'
            partial = b'PI,+,+7776FU,%TORYO,/\nPI,+,+2726FU\n'
            complete = partial + b'%TORYO\n'
            output.write_bytes(partial)
            def fake_download(url, path, timeout, stop):
                path.write_bytes(complete)
                return len(complete)
            with patch.object(floodgate, 'fetch_content_length', return_value=len(complete)), \
                 patch.object(floodgate, 'download_to_file', side_effect=fake_download) as download:
                _, skipped, _, _ = floodgate.download_changed_file('https://example.test/game', output, 1, None)
            self.assertFalse(skipped)
            download.assert_called_once()
            self.assertEqual(output.read_bytes(), complete)

    def test_atomic_write_and_copy_keep_existing_files_on_failure(self):
        for module in (denryu, wcsc):
            for operation in ('write', 'copy'):
                with self.subTest(module=module.__name__, operation=operation), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    output, existing_tmp, source = root / 'out.csa', root / 'out.csa.tmp', root / 'source.csa'
                    output.write_bytes(b'old')
                    existing_tmp.write_bytes(b'unrelated')
                    source.write_bytes(b'new')
                    action = (lambda: module.write_bytes_atomically(output, b'new')) if operation == 'write' else (
                        lambda: module.copy_file_atomically(source, output))
                    with patch.object(Path, 'replace', side_effect=PermissionError('locked')):
                        with self.assertRaises(PermissionError):
                            action()
                    self.assertEqual(output.read_bytes(), b'old')
                    self.assertEqual(existing_tmp.read_bytes(), b'unrelated')
                    self.assertEqual(set(root.iterdir()), {output, existing_tmp, source})
                    action()
                    self.assertEqual(output.read_bytes(), b'new')
                    self.assertEqual(existing_tmp.read_bytes(), b'unrelated')

    def test_download_staging_does_not_replace_existing_tmp(self):
        for module in (denryu, wcsc):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                output, existing_tmp = root / 'out.csa', root / 'out.csa.tmp'
                output.write_bytes(b'old')
                existing_tmp.write_bytes(b'unrelated')
                with patch.object(module, 'urlopen', return_value=io.BytesIO(b'new')):
                    module.download_to_file('https://example.test/game', output, Mock(wait=Mock(return_value=True)), 1)
                self.assertEqual(output.read_bytes(), b'new')
                self.assertEqual(existing_tmp.read_bytes(), b'unrelated')

    def test_floodgate_replace_failure_cleans_only_own_temporary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output, existing_tmp = root / 'out.csa', root / 'out.csa.tmp'
            output.write_bytes(b'old')
            existing_tmp.write_bytes(b'unrelated')
            def fake_download(url, path, timeout, stop):
                path.write_bytes(b'new!')
                return 4
            with patch.object(floodgate, 'fetch_content_length', return_value=4), \
                 patch.object(floodgate, 'download_to_file', side_effect=fake_download), \
                 patch.object(Path, 'replace', side_effect=PermissionError('locked')):
                with self.assertRaises(PermissionError):
                    floodgate.download_changed_file('https://example.test/game', output, 1, None)
            self.assertEqual(output.read_bytes(), b'old')
            self.assertEqual(existing_tmp.read_bytes(), b'unrelated')
            self.assertEqual(set(root.iterdir()), {output, existing_tmp})

    def test_shogidb2_staging_is_unique(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'out.kif'
            first = shogidb2.unique_temporary_path(output)
            second = shogidb2.unique_temporary_path(output)
            self.assertNotEqual(first, second)
            self.assertTrue(first.exists() and second.exists())
