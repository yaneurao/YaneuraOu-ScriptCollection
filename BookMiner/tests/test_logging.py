import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'CommonLib'))
import YaneShogiLib as lib


class LoggingTest(unittest.TestCase):
    def test_reinitialization_closes_old_file_without_truncating_it(self):
        with tempfile.TemporaryDirectory() as directory:
            previous_dir = os.getcwd()
            previous_file, previous_enabled = lib.log_file, lib.write_log
            try:
                os.chdir(directory)
                lib.log_file = None
                lib.write_log = False
                with patch.object(lib, 'make_time_stamp', return_value='fixed'):
                    lib.enable_print_log()
                    first = lib.log_file
                    lib.print_log('first message')
                    lib.enable_print_log()
                    self.assertTrue(first.closed)
                    lib.print_log('second message')
                    lib.log_file.close()
                contents = (Path(directory) / 'log' / 'log_fixed.log').read_text()
                self.assertIn('first message', contents)
                self.assertIn('second message', contents)
            finally:
                lib.log_file, lib.write_log = previous_file, previous_enabled
                os.chdir(previous_dir)
