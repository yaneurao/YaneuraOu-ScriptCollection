import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gensfen  # loads CommonLib into sys.path
from search_psv import SampleManager, RECORD_BYTES


class SearchPsvTest(unittest.TestCase):
    def settings(self, directory):
        return {'NODES': 9000, 'SEARCH_PSV_NODES': 100, 'MAX_GAME_PLY': 320,
                'SEARCH_PSV_POSITIONS_PER_ENGINE': 10, 'SEARCH_PSV_SAMPLE_RATE': .1,
                'SEARCH_PSV_ENGINE_SETTING': [{'path': '/tmp/engine', 'name': 'test', 'multi': 1}],
                'SEARCH_PSV_OUTPUT_DIR': directory, 'SEARCH_PSV_BASE_NAME': 'sample'}

    def test_unique_names_and_record_count(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = SampleManager(self.settings(directory), None)
            self.assertEqual(manager.nodes, 100)
            first = manager.output_path()
            manager.next_number = 1
            second = manager.output_path()
            self.assertNotEqual(first, second)
            self.assertTrue(first.name.endswith('-0001.psv'))
            self.assertTrue(second.name.endswith('-0002.psv'))
            class Engine:
                output = first
            first.write_bytes(b'\0' * (10 * RECORD_BYTES))
            self.assertTrue(manager.reached(Engine()))

    def test_reject_invalid_settings_before_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            for field, value in [('SEARCH_PSV_SAMPLE_RATE', float('nan')),
                                 ('SEARCH_PSV_SAMPLE_RATE', 0),
                                 ('SEARCH_PSV_POSITIONS_PER_ENGINE', 0),
                                 ('SEARCH_PSV_BASE_NAME', '../sample')]:
                settings = self.settings(directory)
                settings[field] = value
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    SampleManager(settings, None)
            settings = self.settings(directory)
            settings['SEARCH_PSV_ENGINE_SETTING'][0]['path'] = 'ssh server engine'
            with self.assertRaisesRegex(ValueError, 'SSH'):
                SampleManager(settings, None)

    def test_loop_allocates_exact_total_files(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = SampleManager(self.settings(directory), None, positions=5, loop_count=3)
            files = [manager.output_path() for _ in range(4)]
            self.assertTrue(all(files[:3]))
            self.assertIsNone(files[3])
            self.assertEqual(len(set(files[:3])), 3)

    def test_search_psv_flag_and_loop(self):
        args = gensfen.parse_args(['--positions', '5000000', '--nodes', '10000',
                                   '--loop', '100', '--search_psv'])
        self.assertTrue(args.search_psv)
        self.assertEqual((args.positions, args.nodes, args.loop), (5000000, 10000, 100))

    def test_command_line_format(self):
        args = gensfen.parse_args(['--output-format', 'search_psv', '--positions', '100'])
        self.assertEqual(args.output_format, 'search_psv')
        self.assertEqual(args.positions, 100)


if __name__ == '__main__':
    unittest.main()
