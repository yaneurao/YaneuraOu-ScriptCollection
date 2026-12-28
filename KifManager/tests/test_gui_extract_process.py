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
        instance = SimpleNamespace(extract_process_lock=threading.Lock(), extract_process=None,
                                   extract_published=False, cancel_event=threading.Event(),
                                   closing=False, _put_log=Mock())
        instance._run_staged_extract_process = lambda *args: manager.KifManager._run_staged_extract_process(instance, *args)
        return instance

    def test_rating_disabled_survives_settings_reload(self):
        for kind in manager.EXTRACTORS:
            if not manager.is_floodgate_extractor_key(kind.key):
                continue
            pane = Mock(kind=kind)
            manager.ExtractorPane.apply_settings(pane, {})
            pane.min_rating.set.assert_called_with("4000")
            pane.min_rating.get.return_value = ""
            manager.ExtractorPane.apply_settings(pane, manager.ExtractorPane.settings(pane))
            pane.min_rating.set.assert_called_with("")

    def test_nonfinite_filters_and_intervals_are_rejected(self):
        pane = Mock(kind=next(k for k in manager.EXTRACTORS if k.key == "floodgate"))
        for value in ("nan", "inf", "1e999"):
            with self.assertRaises(ValueError):
                manager.parse_download_interval(value)
            for field in ("min_rating", "losing_player_min_rating", "drawing_player_min_rating"):
                getattr(pane, field).get.return_value = value
                with self.assertRaises(ValueError):
                    getattr(manager.ExtractorPane, "_parse_" + field)(pane)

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

    def test_cancel_stops_process_and_keeps_previous_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'kif_extract_subprocess.py').write_text(
                'import json, pathlib, sys, time\n'
                'options = json.load(sys.stdin)\n'
                'pathlib.Path(options["output_path"]).write_text("partial")\n'
                'print("ready", flush=True)\n'
                'time.sleep(60)\n', encoding='utf-8')
            output = root / 'result.txt'
            output.write_text('previous\n')
            instance = self.instance()
            ready = threading.Event()
            instance._put_log.side_effect = lambda text: ready.set() if 'ready' in text else None
            instance.running_action = 'extract'
            instance.status = Mock()
            instance._set_buttons_enabled = Mock()
            errors = []
            def extract():
                try:
                    manager.KifManager._run_extract_process(instance, {
                        'input_dir': str(root), 'output_path': str(output),
                    }, 'test')
                except BaseException as exc:
                    errors.append(exc)
            with patch.object(manager, 'SCRIPTS_DIR', root):
                worker = threading.Thread(target=extract)
                worker.start()
                try:
                    self.assertTrue(ready.wait(5))
                    manager.KifManager._request_stop(instance)
                    worker.join(5)
                    self.assertFalse(worker.is_alive())
                finally:
                    if worker.is_alive():
                        manager.KifManager._request_stop(instance)
                        worker.join(5)
            self.assertEqual(len(errors), 1)
            self.assertIsInstance(errors[0], manager.ExtractionCancelled)
            self.assertEqual(output.read_text(), 'previous\n')
            self.assertEqual(list(root.glob('.kif-extract-*')), [])

    def test_cancel_before_process_start_preserves_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'result.txt'
            output.write_text('previous\n')
            instance = self.instance()
            instance.cancel_event.set()
            with self.assertRaises(manager.ExtractionCancelled):
                manager.KifManager._run_extract_process(instance, {
                    'input_dir': directory, 'output_path': str(output),
                }, 'test')
            self.assertEqual(output.read_text(), 'previous\n')

    def test_staging_still_rejects_output_that_is_an_input(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'game.csa'
            original = 'V2.2\nPI\n+\n+7776FU\n%TORYO\n'
            source.write_text(original)
            instance = self.instance()
            with self.assertRaisesRegex(RuntimeError, '棋譜抽出プロセス'):
                manager.KifManager._run_extract_process(instance, {
                    'input_dir': directory, 'output_path': str(source),
                }, 'test')
            self.assertEqual(source.read_text(), original)

    def test_staging_protects_text_output_referenced_by_input_links(self):
        for name in ("game.csa", "wdoor2014.7z"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                output = root / "result.txt"
                original = "V2.2\nN+Alice\nN-Bob\nPI\n+\n+7776FU\n%TORYO\n"
                output.write_text(original)
                try:
                    (root / name).symlink_to(output)
                except OSError as exc:
                    self.skipTest(f"symlinks unavailable: {exc}")
                instance = self.instance()
                with self.assertRaisesRegex(RuntimeError, "棋譜抽出プロセス"):
                    manager.KifManager._run_extract_process(instance, {
                        "input_dir": directory, "output_path": str(output),
                        "source_kind": "floodgate", "start_year": 2016,
                    }, "test")
                self.assertTrue(any("output must not be a kifu or archive" in str(call)
                                    for call in instance._put_log.call_args_list))
                self.assertEqual(output.read_text(), original)

    def test_cancel_after_publish_does_not_report_cancellation(self):
        instance = self.instance()
        instance.running_action = 'extract'
        instance.extract_published = True
        instance.status = Mock()
        instance._set_buttons_enabled = Mock()
        manager.KifManager._request_stop(instance)
        self.assertFalse(instance.cancel_event.is_set())
        instance.status.set.assert_not_called()

    def test_cancel_handles_process_exiting_during_termination(self):
        instance = self.instance()
        instance.running_action = 'extract'
        instance.status = Mock()
        instance._set_buttons_enabled = Mock()
        instance.extract_process = Mock()
        instance.extract_process.poll.side_effect = [None, 0]
        instance.extract_process.terminate.side_effect = ProcessLookupError()
        manager.KifManager._request_stop(instance)
        self.assertTrue(instance.cancel_event.is_set())
        instance.status.set.assert_called_once_with('停止要求中')

    def test_extract_button_changes_to_cancel(self):
        instance = SimpleNamespace(running_action='extract', cancel_event=threading.Event(),
                                   action_button=Mock(), verbose_check=Mock(),
                                   log_target_files_check=Mock(), _selected_main_key=lambda: 'extract')
        manager.KifManager._set_buttons_enabled(instance, False)
        instance.action_button.configure.assert_called_with(text='cancel', state='normal')
        instance.cancel_event.set()
        manager.KifManager._set_buttons_enabled(instance, False)
        instance.action_button.configure.assert_called_with(text='停止中...', state='disabled')

    def test_log_poll_yields_to_event_loop_with_backlog(self):
        instance = SimpleNamespace(log_queue=queue.Queue(), _append_log=Mock(), after=Mock())
        for _ in range(150):
            instance.log_queue.put(('log', 'line\n'))
        instance._poll_log_queue = Mock()
        manager.KifManager._poll_log_queue(instance)
        self.assertEqual(instance._append_log.call_count, 100)
        self.assertEqual(instance.log_queue.qsize(), 50)
        instance.after.assert_called_once_with(100, instance._poll_log_queue)

    def test_close_after_process_exit_prevents_pending_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "result.txt"
            output.write_text("previous")
            instance = self.instance()
            instance.running = True
            instance._save_settings = Mock()
            instance.destroy = Mock()
            process = Mock()
            process.poll.return_value = 0
            process.stdout = Mock()
            process.stdout.__iter__ = Mock(return_value=iter(["KIF_MANAGER_RESULT {}\n"]))

            def finish(*args, **kwargs):
                (kwargs["cwd"] / output.name).write_text("new")
                return process

            def close_before_publish():
                if not instance.closing:
                    manager.KifManager._on_close(instance)
                return 0

            process.wait.side_effect = close_before_publish
            with patch.object(manager.subprocess, "Popen", side_effect=finish), \
                 patch.object(manager.messagebox, "askyesno", return_value=True):
                with self.assertRaises(manager.ExtractionCancelled):
                    manager.KifManager._run_extract_process(instance, {
                        "input_dir": directory, "output_path": str(output),
                    }, "test")
            self.assertEqual(output.read_text(), "previous")
            self.assertEqual(list(root.iterdir()), [output])
            self.assertIsNone(instance.extract_process)

    def test_close_handles_process_exiting_during_termination(self):
        instance = self.instance()
        instance.running = True
        instance._save_settings = Mock()
        instance.destroy = Mock()
        instance.extract_process = Mock()
        instance.extract_process.poll.side_effect = [None, 0]
        instance.extract_process.terminate.side_effect = ProcessLookupError()
        with patch.object(manager.messagebox, "askyesno", return_value=True):
            manager.KifManager._on_close(instance)
        instance.destroy.assert_called_once_with()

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
