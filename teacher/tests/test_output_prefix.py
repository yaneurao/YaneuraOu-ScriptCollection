import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


TEACHER = Path(__file__).resolve().parents[1]


class OutputPrefixTests(unittest.TestCase):
    def test_paths_are_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / 'source', root / 'output'
            source.mkdir()
            output.mkdir()
            (source / 'input.hcpe3').write_bytes(b'input')
            (source / 'input.hcpe').write_bytes(bytes(38))
            existing = root / 'outside-00001.hcpe'
            existing.write_bytes(b'previous')
            scripts = [
                ('concat_hcpe3.py', ['-s', str(source), '1', '-o', str(output)]),
                ('concat_hcpe3_round_robin.py', ['--source', str(source), '--output', str(output)]),
                ('shuffle_split_teacher_external.py', [str(source), str(output)]),
            ]
            for script, args in scripts:
                for prefix in ('../outside', str(root / 'outside')):
                    with self.subTest(script=script, prefix=prefix):
                        result = subprocess.run(
                            [sys.executable, str(TEACHER / script), *args, '--prefix', prefix, '--force'],
                            capture_output=True, text=True,
                        )
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn('--prefix must be a filename prefix', result.stderr)
                        self.assertEqual(existing.read_bytes(), b'previous')
                        self.assertEqual(list(output.iterdir()), [])
