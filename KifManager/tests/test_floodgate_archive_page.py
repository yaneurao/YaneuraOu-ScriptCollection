import io
import tempfile
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import floodgate_kif_downloader_core as floodgate


class FloodgateArchivePageTest(unittest.TestCase):
    def test_archive_found_on_dedicated_page(self):
        page = b'<a href="/shogi/archive/wdoor2026.7z">2026</a>'
        with patch.object(floodgate, 'fetch_bytes', return_value=page) as fetch:
            self.assertEqual(floodgate.find_archive_url(2026),
                             'https://wdoor.c.u-tokyo.ac.jp/shogi/archive/wdoor2026.7z')
        fetch.assert_called_once_with('https://wdoor.c.u-tokyo.ac.jp/shogi/docs/archive/', 60.0)

    def test_daily_current_page_csa_link(self):
        html = '<a href="wdoor+floodgate-300-10F+one+two+20260923000000.csa">csa</a>'
        urls = floodgate.extract_daily_csa_urls(html, base_url='https://wdoor.c.u-tokyo.ac.jp/shogi/x/2026/09/23/')
        self.assertEqual(urls, ['https://wdoor.c.u-tokyo.ac.jp/shogi/x/2026/09/23/wdoor+floodgate-300-10F+one+two+20260923000000.csa'])

    def test_bad_response_does_not_replace_local_files(self):
        for name in ("wdoor2026.7z", "game.csa"):
            for data in (b"", b"\xef\xbb\xbf  <!DOCTYPE html><html>error</html>"):
                with self.subTest(name=name, data=data), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    output = root / name
                    output.write_bytes(b"previous")
                    url = "https://example.test/" + name
                    with patch.object(floodgate, "urlopen", return_value=io.BytesIO(data)), \
                         patch.object(floodgate, "fetch_content_length", return_value=None), \
                         patch.object(floodgate, "find_archive_url", return_value=url):
                        with self.assertRaises(floodgate.FloodgateDownloadError):
                            if name.endswith(".7z"):
                                floodgate.download_floodgate_kif(floodgate.FloodgateDownloadJob(2026, root))
                            else:
                                floodgate.download_changed_file(url, output, 1, None)
                    self.assertEqual(output.read_bytes(), b"previous")
                    self.assertEqual(list(root.iterdir()), [output])
