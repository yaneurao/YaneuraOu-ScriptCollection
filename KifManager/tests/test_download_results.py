import contextlib
import importlib.util
import io
from pathlib import Path
import queue
import sys
import threading
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


def load_module(path):
    spec = importlib.util.spec_from_file_location("test_results_" + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


gui = load_module(ROOT / "kif-manager.py")
daily = load_module(ROOT / "scripts/floodgate-daily-kif-downloader.py")
annual = load_module(ROOT / "scripts/floodgate-kif-downloader.py")
import shogidb2_kif_downloader as shogi


class DownloadResultsTests(unittest.TestCase):
    def test_yearly_failure_count(self):
        output = io.StringIO()
        with patch.object(annual, "download_floodgate_kif", side_effect=OSError("offline")), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(annual.main(["2015", "2017"]), 1)
        self.assertIn("completed=0 failed=3", output.getvalue())

    def test_partial_download_results(self):
        instance = gui.KifManager.__new__(gui.KifManager)
        instance.log_queue = queue.Queue()
        instance.cancel_event = threading.Event()
        instance._put_log = Mock()
        for module, name, args, worker in (
            (daily, "download_floodgate_daily_kif", ["2026-01-01"], instance._floodgate_daily_download_worker),
            (shogi, "download_shogidb2_kif", ["event"], instance._shogidb2_download_worker),
        ):
            for failed, errors in [(0, 0), (1, 0)] + ([(0, 1)] if module is shogi else []):
                with self.subTest(name=name, failed=failed, errors=errors):
                    stats = Mock(days=[], failed=failed, page_load_errors=errors)
                    with patch.object(module, name, return_value=stats), contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(module.main(args), int(bool(failed or errors)))
                    with patch.object(gui, name, return_value=stats):
                        worker(Mock())
                    self.assertEqual(instance.log_queue.get_nowait(),
                                     ("done", "失敗あり" if failed or errors else "完了"))
