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

    def test_diagram_file_numbers_are_not_moves(self):
        for numbers in ('９ ８ ７ ６ ５ ４ ３ ２ １', '9 8 7 6 5 4 3 2 1'):
            with self.subTest(numbers=numbers), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'diagram.kif'
                path.write_text(f'先手：Alice\n後手：Bob\n  {numbers}\n手数----指手---------消費時間--\n'
                                '1 ７六歩(77)\n2 ３四歩(33)\n', encoding='utf-8')
                self.assertEqual(extractor.parse_games(path)[0].moves, ['7g7f', '3c3d'])

    def test_unnumbered_moves_with_explicit_source_and_same_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'legacy.kif'
            text = ('先手：Alice\n後手：Bob\n▲７六歩(77)  (00:00:02/00:00:02)\n'
                    '△３四歩(33)\n▲２二角成(88)\n△２二同銀(31)\n▲投了\n')
            path.write_text(text, encoding='utf-8')
            self.assertEqual(extractor.parse_games(path)[0].moves, ['7g7f', '3c3d', '8h2b+', '3a2b'])
            for wrong in ('▲２二同銀(31)', '△４二同銀(31)', '△２二同銀(31) ▲投了', '不明'):
                with self.subTest(wrong=wrong):
                    path.write_text(text.replace('△２二同銀(31)', wrong), encoding='utf-8')
                    with self.assertRaises(extractor.ParseError):
                        extractor.parse_games(path)

    def test_amano_two_columns_are_replayed_in_order_only_from_startpos(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'amano.kif'
            text = (
                ' ----  天野将棋  棋譜ファイル  ----\n 先      手 ：Alice\n 後手 Bob\n'
                'P 1: 2, 3, 4, 5, 8, 5, 4, 3, 2,\nP 2: 0, 7, 0, 0, 0, 0, 0, 6, 0,\n'
                'P 3: 1, 1, 1, 1, 1, 1, 1, 1, 1,\n'
                'P 4: 0, 0, 0, 0, 0, 0, 0, 0, 0,\nP 5: 0, 0, 0, 0, 0, 0, 0, 0, 0,\n'
                'P 6: 0, 0, 0, 0, 0, 0, 0, 0, 0,\nP 7:17,17,17,17,17,17,17,17,17,\n'
                'P 8: 0,22, 0, 0, 0, 0, 0,23, 0,\nP 9:18,19,20,21,24,21,20,19,18,\n'
                '先 手 持 駒：M+ 0, 0, 0, 0, 0, 0, 0,\n後 手 持 駒：M- 0, 0, 0, 0, 0, 0, 0,\n'
                '  1 ▲７六歩 (77)(00002/00002)   2▽３四歩 (33)( 1/ 1)\n'
                '  3▲２二角成 (88)( 2/ 4)    4▽同銀 (31)( 1/ 2)\n'
                '  5▲４五角打 ( 2/ 6)\n 以上５手にて先手の勝ち\n')
            path.write_text(text, encoding='cp932')
            game, = extractor.parse_games(path)
            self.assertEqual((game.black, game.white), ('Alice', 'Bob'))
            self.assertEqual(game.moves, ['7g7f', '3c3d', '8h2b+', '3a2b', 'B*4e'])
            for old, new in [('0,22', '0, 0'), ('2▽', '3▽'), ('4▽', '4▲'), ('(77)', '')]:
                path.write_text(text.replace(old, new), encoding='cp932')
                with self.assertRaises(extractor.ParseError):
                    extractor.parse_games(path)

    def test_legacy_csa_drop_and_final_placeholder(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'legacy.csa'
            opening = 'N+Alice\nN-Bob\nPI\n+\n+7776FU, T1\n-3334FU\n+8822UM\n-3122GI\n'
            path.write_text(opening + '+045KA\n-0000OU\nT0\n')
            game, = extractor.parse_csa(path)
            self.assertEqual(game.moves, ['7g7f', '3c3d', '8h2b+', '3a2b', 'B*4e'])
            self.assertIsNone(game.winner)
            self.assertFalse(game.draw)
            for invalid in ('+045HI', '-045KA', '+0000OU\n-8384FU'):
                path.write_text(opening + invalid + '\n%TORYO\n')
                with self.assertRaises(extractor.ParseError):
                    extractor.parse_csa(path)

    def test_legacy_csa_missing_turn_requires_known_position(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'game.csa'
            board = extractor.cshogi.Board().csa_pos().splitlines()[:-1]
            for position in ('PI', '\n'.join(board).replace('*', ' ') + '\nP+\nP-'):
                path.write_text(f'N+Alice\nN-Bob\n{position}\n+7776FU\n-3334FU\n%TORYO\n')
                game, = extractor.parse_csa(path)
                self.assertEqual(game.moves, ['7g7f', '3c3d'])
            path.write_text('N+Alice\nN-Bob\nPI82HI\n+7776FU\n%TORYO\n')
            with self.assertRaisesRegex(extractor.ParseError, 'missing CSA turn'):
                extractor.parse_csa(path, allow_non_startpos=True)

    def test_legacy_csa_nul_padding_is_only_removed_after_terminal(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'game.csa'
            opening = 'N+Alice\nN-Bob\nPI\n+\n+7776FU\n'
            for ending in ('%TORYO\x00\n', "%TORYO,T51,'\n\x00\x00"):
                path.write_text(opening + ending)
                game, = extractor.parse_csa(path)
                self.assertEqual(game.moves, ['7g7f'])
            path.write_text(opening + '\x00\n%TORYO\n')
            with self.assertRaisesRegex(extractor.ParseError, 'NUL'):
                extractor.parse_csa(path)

    def test_legacy_csa_promotion_suffix_is_a_move(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'game.csa'
            path.write_text('N+Alice\nN-Bob\nPI\n+\n+7776FU\n-3334FU\n+8822UM:P\n%TORYO\n')
            game, = extractor.parse_csa(path)
            self.assertEqual(game.moves, ['7g7f', '3c3d', '8h2b+'])
