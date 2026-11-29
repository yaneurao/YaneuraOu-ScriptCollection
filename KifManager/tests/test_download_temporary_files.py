import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import denryu_kif_downloader_core as denryu
import wcsc_kif_downloader_core as wcsc
import floodgate_kif_downloader_core as floodgate
import shogidb2_kif_downloader as shogidb2


class DownloadTemporaryTests(unittest.TestCase):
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
