import importlib.util
import queue
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('kif_manager_process_test', ROOT / 'kif-manager.py')
manager = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = manager
spec.loader.exec_module(manager)


class ExtractProcessTests(unittest.TestCase):
    def instance(self):
        return SimpleNamespace(extract_process_lock=threading.Lock(), extract_process=None,
                               closing=False, _put_log=Mock())

    def test_real_subprocess_extracts_kifu_and_returns_progress(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / '棋譜'
            source.mkdir()
            (source / '対局.csa').write_text('V2.2\nPI\n+\n+7776FU\n-3334FU\n%TORYO\n')
            output = root / '結果.txt'
            instance = self.instance()
            stats = manager.KifManager._run_extract_process(instance, {
                'input_dir': str(source), 'output_path': str(output),
                'allow_non_startpos': True,
            }, 'test')
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().strip(), 'startpos moves 7g7f 3c3d')
            self.assertIsNone(instance.extract_process)
            self.assertTrue(any('棋譜走査対象' in str(call) for call in instance._put_log.call_args_list))

    def test_error_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'output.txt'
            output.write_text('existing\n')
            instance = self.instance()
            with self.assertRaisesRegex(RuntimeError, '棋譜抽出プロセス'):
                manager.KifManager._run_extract_process(instance, {
                    'input_dir': str(Path(directory) / 'missing'), 'output_path': str(output),
                }, 'test')
            self.assertEqual(output.read_text(), 'existing\n')
            self.assertIsNone(instance.extract_process)

    def test_log_poll_yields_to_event_loop_with_backlog(self):
        instance = SimpleNamespace(log_queue=queue.Queue(), _append_log=Mock(), after=Mock())
        for _ in range(150):
            instance.log_queue.put(('log', 'line\n'))
        instance._poll_log_queue = Mock()
        manager.KifManager._poll_log_queue(instance)
        self.assertEqual(instance._append_log.call_count, 100)
        self.assertEqual(instance.log_queue.qsize(), 50)
        instance.after.assert_called_once_with(100, instance._poll_log_queue)

    def test_close_terminates_running_extraction(self):
        process = Mock()
        process.poll.return_value = None
        instance = SimpleNamespace(running=True, extract_process_lock=threading.Lock(),
                                   extract_process=process, closing=False,
                                   _save_settings=Mock(), destroy=Mock())
        with patch.object(manager.messagebox, 'askyesno', return_value=True):
            manager.KifManager._on_close(instance)
        process.terminate.assert_called_once_with()
        self.assertTrue(instance.closing)
        instance.destroy.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
