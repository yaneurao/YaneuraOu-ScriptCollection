import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import from_sfen


class FromSfenTests(unittest.TestCase):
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
