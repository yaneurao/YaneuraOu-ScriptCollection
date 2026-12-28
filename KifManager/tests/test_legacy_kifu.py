from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import kif_extractor_common as extractor


def macbinary(data):
    header = bytearray(128)
    header[1:10] = b'\x08GAME.CSA'
    header[65:73] = b'TEXTdosa'
    header[83:87] = len(data).to_bytes(4, 'big')
    return bytes(header) + data + bytes(-len(data) % 128)


class LegacyKifuTests(unittest.TestCase):
    def test_macbinary_csa_headers_and_moves_use_only_data_fork(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'game.csa'
            game = "N+先手\rN-後手\r'black_rate: 4000\r'white_rate: 4100\rPI\r+\r+7776FU\r%TORYO\r/\r"
            original = macbinary(game.encode('cp932')) + b'N+Other\nN-Player\n'
            source.write_bytes(original)
            self.assertEqual(extractor.read_csa_header(source).black, '先手')
            self.assertFalse(extractor.csa_has_multiple_games(source))
            output = root / 'out.txt'
            stats = extractor.run_extractor(root, output, source_kind='floodgate',
                                            min_rating=3900, require_rating=True)
            self.assertEqual(stats.selected, 1)
            self.assertEqual(output.read_text().strip(), 'startpos moves 7g7f')
            self.assertEqual(source.read_bytes(), original)

    def test_macbinary_kif_and_truncated_body(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'game.kif'
            data = '先手：Alice\r後手：Bob\r1 ７六歩(77)\r2 ３四歩(33)\r'.encode('cp932')
            path.write_bytes(macbinary(data))
            self.assertEqual(extractor.parse_games(path)[0].moves, ['7g7f', '3c3d'])
            path.write_bytes(macbinary(data)[:128 + len(data) - 1])
            with self.assertRaisesRegex(extractor.ParseError, 'truncated MacBinary'):
                extractor.parse_games(path)
