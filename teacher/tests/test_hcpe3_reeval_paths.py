import os
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

SCRIPT = Path(__file__).resolve().parents[1] / 'hcpe3_re_eval_from_hcpe.py'


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('onnxruntime', 'numpy', 'cshogi', 'tqdm')),
                     'requires the HCPE re-evaluation dependencies')
class ReevalPathTests(unittest.TestCase):
    def test_value_to_score_is_accurate_near_probability_limits(self):
        import numpy as np
        import math
        sys.path.insert(0, str(SCRIPT.parent))
        import hcpe3_re_eval_from_hcpe as module
        values = np.array([0.0, 1e-40, 0.5, 0.99999994, 1.0], dtype=np.float32)
        with np.errstate(all='raise'):
            actual = module.value_to_score(values, 756.0864962951762)
        expected = [-30000.0]
        for value in values[1:-1]:
            probability = float(value)
            score = 756.0864962951762 * (math.log(probability) - math.log1p(-probability))
            expected.append(max(-30000.0, min(30000.0, score)))
        expected.append(30000.0)
        np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-9)

    def test_nonfinite_policy_and_invalid_value_preserve_output(self):
        import numpy as np
        import cshogi
        sys.path.insert(0, str(SCRIPT.parent))
        import hcpe3_re_eval_from_hcpe as module
        for policy_value, value, message in ((float('nan'), 0.5, 'model policy'),
                                             (0.0, float('nan'), 'model value'),
                                             (0.0, 1.1, 'model value')):
            with self.subTest(policy=policy_value, value=value), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                model, source, output = root / 'model.onnx', root / 'input.hcpe', root / 'output.hcpe3'
                model.write_bytes(b'model')
                hcpe = np.zeros(1, dtype=module.HCPE)
                cshogi.Board().to_hcp(hcpe['hcp'])
                source.write_bytes(hcpe.tobytes())
                output.write_bytes(b'previous')
                binding = Mock()
                binding.copy_outputs_to_cpu.return_value = (
                    np.full((1, 27 * 81), policy_value, dtype=np.float32),
                    np.array([[value]], dtype=np.float32),
                )
                session = SimpleNamespace(io_binding=Mock(return_value=binding),
                                          run_with_iobinding=Mock())
                with patch.object(sys, 'argv', [str(SCRIPT), str(model), str(source), str(output)]), \
                     patch.object(module.onnxruntime, 'InferenceSession', return_value=session), \
                     patch.object(module, 'select_feature_decoder', return_value=([62, 57], None)):
                    with self.assertRaisesRegex(ValueError, message):
                        module.main()
                self.assertEqual(output.read_bytes(), b'previous')
                self.assertFalse(list(root.glob('.output.hcpe3.*.tmp')))

    def test_inference_failure_preserves_existing_output(self):
        sys.path.insert(0, str(SCRIPT.parent))
        import hcpe3_re_eval_from_hcpe as module
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            model, source, output = root / 'model.onnx', root / 'input.hcpe', root / 'output.hcpe3'
            model.write_bytes(b'model')
            source.write_bytes(bytes(module.HCPE_SIZE))
            output.write_bytes(b'previous')
            board = Mock()
            board.is_ok.return_value = True
            board.legal_moves = []
            session = SimpleNamespace(io_binding=Mock(side_effect=RuntimeError('inference failed')))
            with patch.object(sys, 'argv', [str(SCRIPT), str(model), str(source), str(output)]), \
                 patch.object(module.onnxruntime, 'InferenceSession', return_value=session), \
                 patch.object(module, 'select_feature_decoder', return_value=([62, 57], None)), \
                 patch.object(module, 'Board', return_value=board), \
                 patch.object(module, 'make_input_features'):
                with self.assertRaisesRegex(RuntimeError, 'inference failed'):
                    module.main()
            self.assertEqual(output.read_bytes(), b'previous')
            self.assertFalse(list(root.glob('.output.hcpe3.*.tmp')))

    def test_output_alias_does_not_destroy_input_or_model(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            model, source, alias = root / 'model.onnx', root / 'input.hcpe', root / 'output.hcpe3'
            model.write_bytes(b'model')
            source.write_bytes(b'input')
            for target in (source, model):
                for kind in ('same', 'hardlink'):
                    with self.subTest(target=target.name, kind=kind):
                        if alias.exists():
                            alias.unlink()
                        if kind == 'hardlink':
                            os.link(target, alias)
                        output = target if kind == 'same' else alias
                        result = subprocess.run([sys.executable, str(SCRIPT), str(model), str(source), str(output)],
                                                capture_output=True, text=True)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn('output must not be the same file', result.stderr)
                        self.assertEqual(source.read_bytes(), b'input')
                        self.assertEqual(model.read_bytes(), b'model')

    def test_zero_batch_size_is_rejected_before_output_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / 'output.hcpe3'
            result = subprocess.run([sys.executable, str(SCRIPT), 'model', 'input', str(output), '--batch-size', '0'],
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('--batch-size must be positive', result.stderr)
            self.assertFalse(output.exists())
