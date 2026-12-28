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
