from pathlib import Path
import os
import shlex
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.script_writer import (
    _release_source_setup,
    _write_single_build_script,
    _write_spsa_build_script,
)


@unittest.skipIf(os.name == 'nt', 'integration fixtures execute POSIX shell scripts')
class BuildHelpersTest(unittest.TestCase):
    def fixture(self, root):
        source = root / 'engine checkout/source'
        source.mkdir(parents=True)
        helpers = source.parent / 'tools/build'
        helpers.mkdir(parents=True)
        (helpers / 'pgo.py').write_text('# PGO helper\n')
        (helpers / 'nnue_arch_gen.py').write_text(
            'from pathlib import Path\nimport subprocess, sys\n'
            'subprocess.run([sys.executable, str(Path(__file__).with_name("nnue_dummy_gen.py"))], check=True)\n'
        )
        (helpers / 'nnue_dummy_gen.py').write_text(
            'from pathlib import Path\n'
            'Path("generated.h").write_text(Path(__file__).with_name("template.txt").read_text())\n'
        )
        (helpers / 'template.txt').write_text('generated architecture\n')
        tune = root / 'tune.py'
        tune.write_text('SPSA_VALIDATION_VERSION = 1\nSPSA_PARAMS_PATH_VERSION = 1\n')
        for name in ('ParamLib.py', 'example.tune', 'selected.params'):
            (root / name).write_text('')
        return source, dict(mode='apply', tune_py=str(tune), param_lib=str(root / 'ParamLib.py'),
                            tune_file=str(root / 'example.tune'), params_file=str(root / 'selected.params'))

    def test_release_setup_copies_generators_with_and_without_pgo_or_spsa(self):
        for pgo in (False, True):
            for spsa in (False, True):
                with self.subTest(pgo=pgo, spsa=spsa), tempfile.TemporaryDirectory(prefix='build helpers ') as directory:
                    root = Path(directory)
                    source, tuning = self.fixture(root)
                    stale = root / 'build/tools/build/stale.py'
                    stale.parent.mkdir(parents=True)
                    stale.write_text('old checkout helper')
                    recipe = dict(pgo=dict(enabled=pgo), spsa=tuning if spsa else {})
                    script = '\n'.join([
                        'set -eu', f'SOURCE_DIR={shlex.quote(str(source))}',
                        f'PYTHON_CMD={shlex.quote(sys.executable)}',
                        *_release_source_setup(recipe),
                        '"$PYTHON_CMD" ../tools/build/nnue_arch_gen.py',
                    ])
                    subprocess.run(['bash', '-c', script], cwd=root, check=True, capture_output=True, text=True)
                    self.assertEqual((root / 'build/source/generated.h').read_text(), 'generated architecture\n')
                    self.assertTrue((root / 'build/tools/build/pgo.py').exists())
                    self.assertFalse(stale.exists())
                    self.assertFalse((source / 'generated.h').exists())

    def test_single_and_spsa_build_scripts_copy_helpers(self):
        for spsa in (False, True):
            for pgo in (False, True):
                with self.subTest(spsa=spsa, pgo=pgo), tempfile.TemporaryDirectory(prefix='builder helpers ') as directory:
                    root = Path(directory)
                    source, tuning = self.fixture(root)
                    fake_bin = root / 'bin'
                    fake_bin.mkdir()
                    make = fake_bin / 'make'
                    make.write_text(
                        '#!/bin/sh\n'
                        '[ "$1" = clean ] && exit 0\n'
                        f'{shlex.quote(sys.executable)} ../tools/build/nnue_arch_gen.py || exit $?\n'
                        'printf executable > YaneuraOu-by-gcc\n'
                    )
                    make.chmod(0o755)
                    job = dict(source_dir=str(source), work_dir=str(root / 'work folder'),
                               output_path=str(root / 'output/engine'), edition='NNUE', command='make',
                               pgo=pgo, tune_mode='apply', **{k: v for k, v in tuning.items() if k != 'mode'})
                    writer = _write_spsa_build_script if spsa else _write_single_build_script
                    writer({'name': 'fixture'}, job, root)
                    env = dict(os.environ, PATH=str(fake_bin) + os.pathsep + os.environ.get('PATH', ''))
                    subprocess.run(['bash', str(root / 'fixture.sh')], env=env, check=True,
                                   capture_output=True, text=True)
                    self.assertEqual((root / 'work folder/source/generated.h').read_text(), 'generated architecture\n')
                    self.assertEqual((root / 'output/engine').read_text(), 'executable')
                    self.assertFalse((source / 'generated.h').exists())

    def test_old_checkout_without_helpers_still_supports_non_pgo_setup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'engine/source'
            source.mkdir(parents=True)
            script = '\n'.join(['set -eu', f'SOURCE_DIR={shlex.quote(str(source))}',
                                *_release_source_setup({})])
            subprocess.run(['bash', '-c', script], cwd=root, check=True, capture_output=True, text=True)
            self.assertTrue((root / 'build/source').is_dir())


if __name__ == '__main__':
    unittest.main()
