from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from split_teacher import write_part


class SplitTeacherOutputTest(unittest.TestCase):
    def test_failed_write_preserves_previous_part(self):
        class BrokenRecords:
            def tofile(self, output):
                output.write(b'partial')
                raise OSError('disk full')

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'teacher-001.hcpe'
            output.write_bytes(b'previous')
            with self.assertRaisesRegex(OSError, 'disk full'):
                write_part(BrokenRecords(), output)
            self.assertEqual(output.read_bytes(), b'previous')
            self.assertEqual(list(Path(directory).iterdir()), [output])
