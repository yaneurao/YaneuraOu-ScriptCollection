from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import kif_extractor_common as extractor


class ExtractorScanErrorsTest(unittest.TestCase):
    def test_missing_input_does_not_replace_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / 'think_sfens.txt'
            output.write_text('previous results\n')
            with self.assertRaises(FileNotFoundError):
                extractor.run_extractor(root / 'missing', output)
            self.assertEqual(output.read_text(), 'previous results\n')

    def test_unreadable_subdirectory_does_not_replace_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_dir = root / 'input'
            denied = input_dir / 'denied'
            denied.mkdir(parents=True)
            output = root / 'think_sfens.txt'
            output.write_text('previous results\n')
            original_iterdir = Path.iterdir

            def guarded_iterdir(path):
                if path == denied:
                    raise PermissionError('cannot read directory')
                return original_iterdir(path)

            with patch.object(Path, 'iterdir', guarded_iterdir):
                with self.assertRaises(PermissionError):
                    extractor.run_extractor(input_dir, output)
            self.assertEqual(output.read_text(), 'previous results\n')

    def test_unreadable_kifu_does_not_replace_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            input_dir = root / 'input'
            input_dir.mkdir()
            (input_dir / 'game.kif').write_text('棋譜', encoding='utf-8')
            output = root / 'think_sfens.txt'
            output.write_text('previous results\n')
            with patch.object(extractor, 'read_text', side_effect=PermissionError('cannot read game')):
                with self.assertRaises(PermissionError):
                    extractor.run_extractor(input_dir, output)
            self.assertEqual(output.read_text(), 'previous results\n')

    def test_finalist_and_rating_scans_report_io_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            game = root / 'game.csa'
            game.write_text('')
            with patch.object(extractor, 'read_csa_header', side_effect=PermissionError('cannot read game')):
                with self.assertRaises(PermissionError):
                    extractor.collect_high_rating_players_from_headers(
                        [game], thresholds=[1000], year_filter=None, date_filter=None, verbose=False)
            with patch.object(Path, 'open', side_effect=PermissionError('cannot read game')):
                with self.assertRaises(PermissionError):
                    extractor.denryu_header_contains_final(game)

    def test_failed_output_write_preserves_previous_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / 'think_sfens.txt'
            output.write_text('previous results\n')
            with patch.object(extractor, 'position_line', side_effect=['startpos moves 7g7f', OSError('disk full')]):
                with self.assertRaises(OSError):
                    extractor.write_position_lines([object(), object()], output)
            self.assertEqual(output.read_text(), 'previous results\n')
            self.assertEqual(list(root.iterdir()), [output])


if __name__ == '__main__':
    unittest.main()
