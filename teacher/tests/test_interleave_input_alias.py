import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'interleave_teacher_files.py'
sys.path.insert(0, str(SCRIPT.parent))
import interleave_teacher_files as interleave


class InterleaveInputAliasTests(unittest.TestCase):
    def test_copy_failure_preserves_output_and_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_dir, output_dir = root / 'source', root / 'output'
            source_dir.mkdir()
            output_dir.mkdir()
            (source_dir / 'input.hcpe3').write_bytes(b'input')
            output = output_dir / '0001-input.hcpe3'
            manifest = output_dir / 'interleaved-manifest.tsv'
            output.write_bytes(b'old output')
            manifest.write_bytes(b'old manifest')

            def fail_copy(src, dst):
                dst.write_bytes(b'partial')
                raise OSError('disk full')

            with patch.object(sys, 'argv', [str(SCRIPT), '-s', str(source_dir),
                                           '-o', str(output_dir), '--force']), \
                 patch.object(interleave.shutil, 'copy2', side_effect=fail_copy):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    interleave.main()
            self.assertEqual(output.read_bytes(), b'old output')
            self.assertEqual(manifest.read_bytes(), b'old manifest')
            self.assertEqual({p.name for p in output_dir.iterdir()}, {output.name, manifest.name})

    def test_hardlink_success_replaces_previous_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source.hcpe3'
            output = root / 'output.hcpe3'
            source.write_bytes(b'input')
            output.write_bytes(b'old output')
            item = interleave.OutputItem(1, 1, source, output)
            interleave.copy_item(item, 'hardlink')
            self.assertTrue(os.path.samefile(source, output))
            self.assertEqual(output.read_bytes(), b'input')

    def test_manifest_must_not_collide_with_output(self):
        for hardlink in (False, True):
            with self.subTest(hardlink=hardlink), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source_dir, output_dir = root / 'source', root / 'output'
                source_dir.mkdir()
                output_dir.mkdir()
                source = source_dir / 'input.hcpe3'
                source.write_bytes(b'original')
                output = output_dir / '0001-input.hcpe3'
                manifest = output if not hardlink else output_dir / 'manifest.tsv'
                if hardlink:
                    output.write_bytes(b'old output')
                    os.link(output, manifest)
                result = subprocess.run([sys.executable, str(SCRIPT), '-s', str(source_dir), '-o', str(output_dir),
                                         '--manifest', manifest.name, '--force'], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('manifest must not be the same file as an output', result.stderr)
                self.assertEqual(source.read_bytes(), b'original')
                if hardlink:
                    self.assertEqual(output.read_bytes(), b'old output')
                    self.assertEqual(manifest.read_bytes(), b'old output')
                else:
                    self.assertFalse(output.exists())

    def test_manifest_hardlink_to_input_is_not_truncated(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_dir, output_dir = root / 'source', root / 'output'
            source_dir.mkdir()
            output_dir.mkdir()
            source = source_dir / 'input.hcpe3'
            source.write_bytes(b'original')
            os.link(source, output_dir / 'interleaved-manifest.tsv')
            result = subprocess.run([sys.executable, str(SCRIPT), '-s', str(source_dir), '-o', str(output_dir),
                                     '--force'], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('manifest must not be the same file as an input', result.stderr)
            self.assertEqual(source.read_bytes(), b'original')
