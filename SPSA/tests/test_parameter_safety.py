import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tune
import BloodgateSPSA
from ParamLib import Entry, read_parameters, round_parameter_int, write_parameters


class ParameterSafetyTests(unittest.TestCase):
    def test_parameter_save_failure_preserves_original(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.params'
            original = 'X_1,int,8,0,20,1,0.002\n'
            path.write_text(original, encoding='utf-8')
            parameter = Entry('X_1', 'int', 9, 0, 20, 1, 0.002, '', False)
            with patch('ParamLib.os.replace', side_effect=OSError('save failed')):
                with self.assertRaisesRegex(OSError, 'save failed'):
                    write_parameters(str(path), [parameter])
            self.assertEqual(path.read_text(encoding='utf-8'), original)
            self.assertEqual(list(Path(directory).iterdir()), [path])
            write_parameters(str(path), [parameter])
            self.assertEqual(read_parameters(str(path))[0].v, 9)

    def test_parameter_type_is_validated_before_apply(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.params'
            for type_name in ('integer', 'INT', ''):
                with self.subTest(type_name=type_name):
                    path.write_text(f'X_1,{type_name},8,0,20,1,0.002\n', encoding='utf-8')
                    with patch.object(tune, 'read_tune_file') as read_tune:
                        with self.assertRaisesRegex(ValueError, 'X_1.*int.*float'):
                            tune.apply_parameters('unused.tune', str(path), directory)
                        read_tune.assert_not_called()
            path.write_text('X_1,float,8.5,0,20,1,0.002\n', encoding='utf-8')
            self.assertEqual(read_parameters(str(path))[0].type, 'float')

    def test_rounding_negative_and_positive_integers(self):
        for value, expected in ((-5.5, -6), (-5.2, -5), (-5.0, -5),
                                (-0.5, -1), (0.5, 1), (5.2, 5), (5.5, 6)):
            with self.subTest(value=value):
                self.assertEqual(round_parameter_int(value), expected)

    def test_engine_receives_rounded_negative_value(self):
        match = BloodgateSPSA.ShogiMatch.__new__(BloodgateSPSA.ShogiMatch)
        engine = Mock()
        match.engines = [None, engine]
        param = Entry('test', 'int', -5, -10, 10, 1, 0.1, '', False)
        match.set_engine_options([param], [-5.2])
        engine.send_usi.assert_called_once_with('setoption name test value -5')

    def test_apply_preserves_negative_integer(self):
        param = Entry('test', 'int', -5, -10, 10, 1, 0.1, '', False)
        block = tune.TuneBlock(setblock={'file': 'unused'},
                               context_block=tune.Block(params=['test'], content=['old']))
        with patch.object(tune, 'read_parameters', return_value=[param]), \
             patch.object(tune, 'parse_tune_file', return_value=[]), \
             patch.object(tune, 'read_tune_file', return_value=[block]), \
             patch.object(tune, 'parse_content_block', return_value=(['test'], [], ['test'])), \
             patch.object(tune, 'validate_context_replacements'), \
             patch.object(tune, 'replace_context') as replace:
            tune.apply_parameters('unused.tune', 'unused.params', 'unused')
        self.assertEqual(replace.call_args.args[2], ['-5'])

    def test_invalid_existing_parameters_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.params'
            path.write_text('broken parameter line\n', encoding='utf-8')
            with patch.object(tune, 'parse_tune_file', return_value=[]), \
                 patch.object(tune, 'read_explicit_params', return_value=[]), \
                 patch.object(tune, 'read_tune_file', return_value=[]):
                with self.assertRaisesRegex(Exception, 'insufficient params'):
                    tune.tune_parameters('unused.tune', str(path), directory)
            self.assertEqual(path.read_text(encoding='utf-8'), 'broken parameter line\n')

    def test_invalid_parameters_fail_before_apply(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.params'
            path.write_text('broken parameter line\n', encoding='utf-8')
            with patch.object(tune, 'read_tune_file', return_value=[]) as read_tune:
                with self.assertRaisesRegex(Exception, 'insufficient params'):
                    tune.apply_parameters('unused.tune', str(path), directory)
                read_tune.assert_not_called()

    def test_global_parameter_copy_requires_refresh(self):
        context = tune.Block(params=['test'], content=['const int k = 5@;'])
        declaration = tune.Block(params=['%%TUNE_DECLARATION%%'], content=['int k = @;'])
        block = tune.TuneBlock(context_block=context, add_blocks=[declaration])
        with self.assertRaisesRegex(ValueError, 'k.*起動時'):
            tune.validate_tune_sync([block])
        block.add_blocks.append(tune.Block(params=['%%TUNE_ISREADY%%'], content=['k = @;']))
        tune.validate_tune_sync([block])
        block.add_blocks = [tune.Block(params=['%%TUNE_DECLARATION%%'], content=['int& k = @;'])]
        tune.validate_tune_sync([block])

    def test_apply_skips_explicit_option_and_applies_context(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'x.cpp'
            source.write_text('int x = 6;\n')
            (root / 'x.tune').write_text('#param FV_SCALE int 24 16 64 1 0.002\n'
                                         '#set file x.cpp\n#context X\nint x = 6@;\n')
            params = root / 'x.params'
            original = 'FV_SCALE,int,24.090369020902383,16,64,1,0.002\nX_1,int,8,0,20,1,0.002\n'
            params.write_text(original)
            with patch.object(tune, 'target_dir', str(root), create=True):
                tune.apply_parameters(str(root / 'x.tune'), str(params), d)
            self.assertEqual(source.read_text().strip(), 'int x = 8;')
            self.assertEqual(params.read_text(), original)

    def test_apply_rejects_explicit_and_context_name_collision(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'x.cpp'
            source.write_text('int x = 6;\n')
            (root / 'x.tune').write_text('#param X_1 int 6 0 20 1 0.002\n'
                                         '#set file x.cpp\n#context X\nint x = 6@;\n')
            (root / 'x.params').write_text('X_1,int,8,0,20,1,0.002\n')
            with patch.object(tune, 'target_dir', str(root), create=True):
                with self.assertRaisesRegex(ValueError, 'X_1'):
                    tune.apply_parameters(str(root / 'x.tune'), str(root / 'x.params'), d)
            self.assertEqual(source.read_text(), 'int x = 6;\n')

    def test_tune_rejects_explicit_and_context_name_collision_before_writing(self):
        for explicit_name in ('X_1', 'x_1'):
            with self.subTest(name=explicit_name), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                source = root / 'x.cpp'
                source.write_text('int x = 6;\n')
                config = root / 'x.tune'
                config.write_text(f'#param {explicit_name} int 6 0 20 1 0.002\n'
                                  '#set file x.cpp\n#context X\nint x = 6@;\n')
                params = root / 'x.params'
                with patch.object(tune, 'target_dir', str(root), create=True):
                    with self.assertRaisesRegex(ValueError, '#param.*#context'):
                        tune.tune_parameters(str(config), str(params), d)
                self.assertEqual(source.read_text(), 'int x = 6;\n')
                self.assertFalse(params.exists())

    def test_apply_missing_later_parameter_does_not_change_earlier_context(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'x.cpp'
            original = 'int x = 6;\nint y = 7;\n'
            source.write_text(original)
            config = root / 'x.tune'
            config.write_text('#set file x.cpp\n#context X\nint x = 6@;\n'
                              '#context Y\nint y = 7@;\n')
            params = root / 'x.params'
            params.write_text('X_1,int,8,0,20,1,0.002\n')
            with patch.object(tune, 'target_dir', str(root), create=True):
                with self.assertRaisesRegex(Exception, 'Y_1'):
                    tune.apply_parameters(str(config), str(params), d)
            self.assertEqual(source.read_text(), original)

    def test_apply_missing_later_context_keeps_all_source_files(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            first, second = root / 'first.cpp', root / 'second.cpp'
            first.write_text('int x = 6;\n')
            second.write_text('int z = 9;\n')
            config = root / 'x.tune'
            config.write_text('#set file first.cpp\n#context X\nint x = 6@;\n'
                              '#set file second.cpp\n#context Y\nint y = 7@;\n')
            params = root / 'x.params'
            params.write_text('X_1,int,8,0,20,1,0.002\nY_1,int,10,0,20,1,0.002\n')
            with self.assertRaisesRegex(Exception, 'replaced count = 0'):
                tune.apply_parameters(str(config), str(params), d)
            self.assertEqual(first.read_text(), 'int x = 6;\n')
            self.assertEqual(second.read_text(), 'int z = 9;\n')

    def test_apply_preflight_uses_results_of_previous_replacements(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'x.cpp'
            source.write_text('int x = 6; int y = 7;\n')
            config = root / 'x.tune'
            config.write_text('#set file x.cpp\n#context X\nint x = 6@;\n'
                              '#context Y\nint x = 8; int y = 7@;\n')
            params = root / 'x.params'
            params.write_text('X_1,int,8,0,20,1,0.002\nY_1,int,9,0,20,1,0.002\n')
            tune.apply_parameters(str(config), str(params), d)
            self.assertEqual(source.read_text().strip(), 'int x = 8; int y = 9;')

    def test_tune_missing_later_marker_keeps_sources_and_params(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'x.cpp'
            original_source = 'int x = 6;\nint y = 7;\n'
            source.write_text(original_source)
            config = root / 'x.tune'
            config.write_text('#set file x.cpp\n#context X\nint x = 6@;\n'
                              '#context Y\nint y = 7@;\n#add MISSING_MARKER\nint extra = 1;\n')
            params = root / 'x.params'
            original_params = 'X_1,int,8,0,20,1,0.002\nY_1,int,9,0,20,1,0.002\n'
            params.write_text(original_params)
            with self.assertRaisesRegex(Exception, 'marker not found'):
                tune.tune_parameters(str(config), str(params), d)
            self.assertEqual(source.read_text(), original_source)
            self.assertEqual(params.read_text(), original_params)

    def test_api_uses_requested_target_even_if_global_points_elsewhere(self):
        for command in (tune.apply_parameters, tune.tune_parameters):
            with self.subTest(command=command.__name__), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                wrong, target = root / 'wrong', root / 'target'
                wrong.mkdir()
                target.mkdir()
                for folder in (wrong, target):
                    (folder / 'x.cpp').write_text('int x = 6;\n')
                config = root / 'x.tune'
                config.write_text('#set file x.cpp\n#context X\nint x = 6@;\n')
                params = root / 'x.params'
                params.write_text('X_1,int,8,0,20,1,0.002\n')
                with patch.object(tune, 'target_dir', str(wrong), create=True):
                    command(str(config), str(params), str(target))
                self.assertEqual((wrong / 'x.cpp').read_text(), 'int x = 6;\n')
                self.assertEqual((target / 'x.cpp').read_text().strip(),
                                 'int x = 8;' if command is tune.apply_parameters else 'int x = X_1;')

    def test_cli_uses_requested_target(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'x.cpp'
            source.write_text('int x = 6;\n')
            config = root / 'x.tune'
            config.write_text('#set file x.cpp\n#context X\nint x = 6@;\n')
            params = root / 'x.params'
            params.write_text('X_1,int,8,0,20,1,0.002\n')
            result = subprocess.run([sys.executable, tune.__file__, 'apply', str(config), d, str(params)],
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertEqual(source.read_text().strip(), 'int x = 8;')

    def test_explicit_options_validate_duplicates_and_values(self):
        for directives in (
                '#param X int 5 0 10 1 0.1\n#param x int 5 0 10 1 0.1\n',
                '#param X int nan 0 10 1 0.1\n',
                '#param X int 5 10 0 1 0.1\n',
                '#param X int 11 0 10 1 0.1\n',
                '#param X int 5 0 10 0 0.1\n',
                '#param X int 5 0 10 1 -0.1\n'):
            with self.subTest(directives=directives), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                config, params = root / 'x.tune', root / 'x.params'
                config.write_text(directives)
                with self.assertRaises(ValueError):
                    tune.tune_parameters(str(config), str(params), d)
                self.assertFalse(params.exists())

    def test_rejects_duplicate_and_nonfinite_parameters(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / 'x.params'
            path.write_text('X,int,1,0,10,1,0.1\nx,int,2,0,10,1,0.1\n')
            with self.assertRaisesRegex(ValueError, '重複'):
                tune.read_parameters(str(path))
            path.write_text('X,int,nan,0,10,1,0.1\n')
            with self.assertRaisesRegex(ValueError, '有限数'):
                tune.read_parameters(str(path))

    def test_apply_rejects_unused_active_parameter_before_writing(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root/'x.tune').write_text('')
            (root/'x.params').write_text('Extra,int,2,0,10,1,0.1\n')
            with self.assertRaisesRegex(ValueError, 'Extra'):
                tune.apply_parameters(str(root/'x.tune'), str(root/'x.params'), d)
            (root/'x.params').write_text('Extra,int,2,0,10,1,0.1 [[NOT USED]]\n')
            tune.apply_parameters(str(root/'x.tune'), str(root/'x.params'), d)

    def test_missing_parameters_can_be_created(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'new.params'
            with patch.object(tune, 'parse_tune_file', return_value=[]), \
                 patch.object(tune, 'read_explicit_params', return_value=[]), \
                 patch.object(tune, 'read_tune_file', return_value=[]):
                tune.tune_parameters('unused.tune', str(path), directory)
            self.assertEqual(path.read_text(encoding='utf-8'), '')


if __name__ == '__main__':
    unittest.main()
