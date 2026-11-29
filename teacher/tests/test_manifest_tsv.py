import csv
import io
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import concat_hcpe3 as grouped
import concat_hcpe3_round_robin as mixed


class ManifestTsvTest(unittest.TestCase):
    def test_grouped_manifest_quotes_paths(self):
        output = Path('out\t"line\nname.hcpe3')
        source = Path('source\t"line\nname.hcpe3')
        stream = io.StringIO(newline='')
        grouped.write_manifest_header(stream, 1)
        grouped.write_manifest_row(stream, output, 12, [source], 1)
        rows = list(csv.reader(io.StringIO(stream.getvalue(), newline=''), delimiter='\t'))
        self.assertEqual(rows[1], [str(output), '12', '1', str(source)])

    def test_round_robin_manifests_quote_output_path(self):
        output = Path('out\t"line\nname.hcpe3')
        for mode in ('games', 'positions'):
            with self.subTest(mode=mode):
                stream = io.StringIO(newline='')
                if mode == 'games':
                    mixed.write_manifest_header(stream, [])
                    mixed.write_manifest_row(stream, mixed.OutputStats(output, [], games=2, bytes=12))
                else:
                    mixed.write_position_manifest_header(stream)
                    mixed.write_position_manifest_row(stream, mixed.PositionOutputStats(output, positions=2, bytes=12))
                rows = list(csv.reader(io.StringIO(stream.getvalue(), newline=''), delimiter='\t'))
                self.assertEqual(rows[1], [str(output), '12', '2'])


if __name__ == '__main__':
    unittest.main()
