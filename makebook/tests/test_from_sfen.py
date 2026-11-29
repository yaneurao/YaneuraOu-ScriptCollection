import os
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import from_sfen


class FromSfenTests(unittest.TestCase):
    def test_move_limit_must_be_nonnegative(self):
        records = [('startpos moves 7g7f 3c3d 2g2f', from_sfen.COLOR_ANY, 1)]
        with self.assertRaisesRegex(ValueError, 'nonnegative'):
            from_sfen.from_sfen_records(records, -2)
        self.assertEqual(from_sfen.from_sfen_records(records, 0), {})
        self.assertEqual(len(from_sfen.from_sfen_records(records, 1)), 1)

        with patch.object(sys, 'argv', ['from_sfen.py', 'input', 'output', '--moves', '-2']), \
             redirect_stderr(io.StringIO()) as errors:
            with self.assertRaises(SystemExit):
                from_sfen.main()
        self.assertIn('nonnegative integer', errors.getvalue())

    def test_illegal_move_reports_actual_line_number_after_blank_lines(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'games.sfen'
            source.write_text('\nstartpos moves 7g7f 3c3d\n  \nstartpos moves bad-move\n')
            records = from_sfen.load_sfens(str(source), from_sfen.COLOR_ANY)
            with redirect_stderr(io.StringIO()) as errors:
                from_sfen.from_sfen_records(records, 16)
            self.assertIn('line = 4', errors.getvalue())

    def test_distinct_output_is_written(self):
        for extension in ('db', 'ybb'):
            with self.subTest(extension=extension), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / 'games.sfen'
                output = Path(directory) / f'book.{extension}'
                source.write_text('startpos moves 7g7f 3c3d\n')
                with patch.object(sys, 'argv', ['from_sfen.py', str(source), str(output)]):
                    from_sfen.main()
                self.assertGreater(output.stat().st_size, 0)
                self.assertEqual(source.read_text(), 'startpos moves 7g7f 3c3d\n')

    def test_input_output_alias_is_rejected(self):
        for mode in ('single', 'black', 'white'):
            for kind in ('same', 'hardlink', 'symlink'):
                with self.subTest(mode=mode, kind=kind), tempfile.TemporaryDirectory() as directory:
                    source = Path(directory) / 'games.sfen'
                    source.write_text('startpos moves 7g7f 3c3d\n')
                    output = source if kind == 'same' else Path(directory) / 'output.db'
                    if kind == 'hardlink':
                        os.link(source, output)
                    elif kind == 'symlink':
                        try:
                            output.symlink_to(source)
                        except OSError as exc:
                            self.skipTest(f'symlinks unavailable: {exc}')
                    if mode == 'single':
                        arguments = [str(source), str(output)]
                    elif mode == 'black':
                        arguments = ['bw', str(source), 'no_file', str(output)]
                    else:
                        arguments = ['bw', 'no_file', str(source), str(output)]
                    with patch.object(sys, 'argv', ['from_sfen.py', *arguments]):
                        with self.assertRaisesRegex(ValueError, 'source and destination must be different'):
                            from_sfen.main()
                    self.assertEqual(source.read_text(), 'startpos moves 7g7f 3c3d\n')


if __name__ == '__main__':
    unittest.main()
