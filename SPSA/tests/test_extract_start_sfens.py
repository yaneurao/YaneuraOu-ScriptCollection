from pathlib import Path
import os
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from extract_start_sfens import extract_start_sfens


class ExtractStartSfensTest(unittest.TestCase):
    def test_input_alias_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'book.db', Path(directory) / 'alias.txt'
            source.write_text('sfen board b - 32\n7g7f none 40 2 1\n')
            os.link(source, output)
            with self.assertRaisesRegex(ValueError, 'must be different'):
                extract_start_sfens(source, output, 32, 50)
            self.assertEqual(source.read_text(), 'sfen board b - 32\n7g7f none 40 2 1\n')

    def test_comments_and_blank_lines_before_bestmove(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'book.db', Path(directory) / 'out.txt'
            source.write_text('#YANEURAOU-DB2016 1.00\n'
                              'sfen board b - 32\n# comment\n\n// comment\n'
                              '7g7f none 40 2 1\n2g2f none 0 2 1\n'
                              'sfen other w - 32\n3c3d none 60 2 1\n', encoding='utf-8')
            self.assertEqual(extract_start_sfens(source, output, 32, 50), 1)
            self.assertEqual(output.read_text(), 'sfen board b - 32\n')

    def test_input_failure_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            source, output = Path(directory) / 'book.db', Path(directory) / 'out.txt'
            output.write_text('previous\n')
            with self.assertRaises(FileNotFoundError):
                extract_start_sfens(source, output, 32, 50)
            source.write_text('sfen board b - 32\ninvalid\n')
            with self.assertRaisesRegex(ValueError, 'invalid bestmove'):
                extract_start_sfens(source, output, 32, 50)
            self.assertEqual(output.read_text(), 'previous\n')
            self.assertEqual({p.name for p in Path(directory).iterdir()}, {'book.db', 'out.txt'})
