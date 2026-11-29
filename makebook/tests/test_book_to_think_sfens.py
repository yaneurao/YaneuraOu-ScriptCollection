from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'book_to_think_sfens.py'


class BookToThinkSfensSafetyTests(unittest.TestCase):
    def run_script(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True)

    def test_empty_roots_do_not_fall_back_to_startpos(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            book, starts, output = root / 'book.db', root / 'roots.txt', root / 'think.txt'
            book.write_text('#YANEURAOU-DB2016 1.00\n')
            starts.write_text('# no positions\n\n')
            output.write_text('previous result\n')
            result = self.run_script(book, output, '--roots', starts)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('contains no positions', result.stderr)
            self.assertEqual(output.read_text(), 'previous result\n')

    def test_output_cannot_overwrite_book_or_roots(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            book, starts, alias = root / 'book.db', root / 'roots.txt', root / 'alias.txt'
            book.write_text('#YANEURAOU-DB2016 1.00\n')
            starts.write_text('startpos\n')
            os.link(book, alias)
            for output in (book, starts, alias):
                with self.subTest(output=output):
                    result = self.run_script(book, output, '--roots', starts)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('aliases input file', result.stderr)
                    self.assertEqual(book.read_text(), '#YANEURAOU-DB2016 1.00\n')
                    self.assertEqual(starts.read_text(), 'startpos\n')

    def test_two_outputs_cannot_be_same_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            book, output = root / 'book.db', root / 'think.txt'
            book.write_text('#YANEURAOU-DB2016 1.00\n')
            output.write_text('previous result\n')
            result = self.run_script(book, output, '--sfen-output', output)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('aliases output file', result.stderr)
            self.assertEqual(output.read_text(), 'previous result\n')
