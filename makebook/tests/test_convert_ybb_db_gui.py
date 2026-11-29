import importlib.util
from pathlib import Path
import sys
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

import cshogi

SCRIPT = Path(__file__).resolve().parents[1] / 'convert_ybb_db-gui.py'
sys.path.insert(0, str(SCRIPT.parent))
spec = importlib.util.spec_from_file_location('convert_ybb_db_gui', SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
import ybb_db_converter_pure as pure


class ConverterGuiTests(unittest.TestCase):
    def test_changed_input_preserves_output_and_cleans_temporary_files(self):
        for direction in ('db_to_ybb', 'ybb_to_db'):
            with self.subTest(direction=direction), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / ('input.db' if direction == 'db_to_ybb' else 'input.ybb')
                output = root / ('output.ybb' if direction == 'db_to_ybb' else 'output.db')
                tmp_dir = root / 'temporary'
                output.write_bytes(b'previous')
                if direction == 'db_to_ybb':
                    source.write_text(f'# NOE:1\nsfen {cshogi.Board().sfen()}\n7g7f none 1 10 1\n')
                    original = pure.parse_move_line
                    def change_input(line):
                        with source.open('a') as file:
                            file.write('# changed\n')
                        return original(line)
                    target = 'parse_move_line'
                else:
                    packed = pure.pack_sfen_text(cshogi.Board().sfen())
                    source.write_bytes(pure.YBB_HEADER_STRUCT.pack(pure.YBB_MAGIC, 1, 0)
                                       + pure.YBB_INDEX_STRUCT.pack(packed, 0, 1, 1)
                                       + pure.YBB_MOVE_STRUCT.pack(pure.usi_to_move16('7g7f'), 1))
                    original = pure.ybb_record_to_db_block
                    def change_input(*args):
                        result = original(*args)
                        with source.open('ab') as file:
                            file.write(b'x')
                        return result
                    target = 'ybb_record_to_db_block'
                with patch.object(pure, target, side_effect=change_input):
                    with self.assertRaisesRegex(ValueError, 'input file changed'):
                        module.run_conversion(input_path=source, output_path=output, tmp_dir=tmp_dir,
                                              include_depth=True, keep_temp=False, log=lambda text: None)
                self.assertEqual(output.read_bytes(), b'previous')
                self.assertFalse(tmp_dir.exists())

    def test_direction_updates_and_worker_uses_initial_options(self):
        try:
            gui = module.BookConverterGui()
        except tk.TclError as exc:
            self.skipTest(f'Tk display unavailable: {exc}')
        gui.withdraw()
        try:
            gui.input_var.set('input.db')
            self.assertEqual(gui.direction_var.get(), '.db -> .ybb')
            gui.input_var.set('input.ybb')
            self.assertEqual(gui.direction_var.get(), '.ybb -> .db')
            gui.input_var.set('input.db')
            gui.output_var.set('output.ybb')
            gui.include_depth_var.set(True)
            gui.keep_temp_var.set(False)
            with patch.object(module, 'run_conversion', return_value=Path('output.ybb')) as convert, \
                 patch.object(module.threading, 'Thread') as thread:
                gui._start_conversion()
                gui.include_depth_var.set(False)
                gui.keep_temp_var.set(True)
                thread.call_args.kwargs['target']()
                self.assertTrue(convert.call_args.kwargs['include_depth'])
                self.assertFalse(convert.call_args.kwargs['keep_temp'])
        finally:
            gui.destroy()


if __name__ == '__main__':
    unittest.main()
