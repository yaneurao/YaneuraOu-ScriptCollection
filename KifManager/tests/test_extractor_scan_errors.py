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


if __name__ == '__main__':
    unittest.main()
