import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'concat_hcpe3.py'
sys.path.insert(0, str(SCRIPT.parent))
import concat_hcpe3 as concat


class ConcatInputAliasTests(unittest.TestCase):
    def test_copy_failure_preserves_output_and_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_dir, output_dir = root / 'source', root / 'output'
            source_dir.mkdir()
            output_dir.mkdir()
            (source_dir / 'input.hcpe3').write_bytes(b'input')
            output = output_dir / 'merged-00001.hcpe3'
            manifest = output_dir / 'merged-manifest.tsv'
            output.write_bytes(b'old output')
            manifest.write_bytes(b'old manifest')

            def fail_copy(src, dst, **kwargs):
                dst.write(b'partial')
                raise OSError('disk full')

            with patch.object(sys, 'argv', [str(SCRIPT), '-s', str(source_dir), '1',
                                           '-o', str(output_dir), '--force']), \
                 patch.object(concat.shutil, 'copyfileobj', side_effect=fail_copy):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    concat.main()
            self.assertEqual(output.read_bytes(), b'old output')
            self.assertEqual(manifest.read_bytes(), b'old manifest')
            self.assertEqual({p.name for p in output_dir.iterdir()}, {output.name, manifest.name})

    def test_manifest_hardlinked_to_output_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_dir, output_dir = root / 'source', root / 'output'
            source_dir.mkdir()
            output_dir.mkdir()
            (source_dir / 'input.hcpe3').write_bytes(b'input')
            output = output_dir / 'merged-00001.hcpe3'
            output.write_bytes(b'old output')
            os.link(output, output_dir / 'merged-manifest.tsv')
            result = subprocess.run([sys.executable, str(SCRIPT), '-s', str(source_dir), '1',
                                     '-o', str(output_dir), '--force'], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('manifest must not be the same file as an output', result.stderr)
            self.assertEqual(output.read_bytes(), b'old output')

    def test_force_rejects_output_or_manifest_linked_to_input(self):
        for name in ('merged-00001.hcpe3', 'merged-manifest.tsv'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source_dir, output_dir = root / 'source', root / 'output'
                source_dir.mkdir()
                output_dir.mkdir()
                source = source_dir / 'input.hcpe3'
                source.write_bytes(b'original')
                os.link(source, output_dir / name)
                result = subprocess.run([sys.executable, str(SCRIPT), '-s', str(source_dir), '1',
                                         '-o', str(output_dir), '--force'], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('output must not be the same file as an input', result.stderr)
                self.assertEqual(source.read_bytes(), b'original')
