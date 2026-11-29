from pathlib import Path
import contextlib
import io
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import cshogi
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'CommonLib'))
from YaneShogiLib import flipped_sfen, flipped_move
from YaneuraOuBookLib import read_yaneuraou_book, write_ybb_book
sys.path.insert(0, str(ROOT / 'makebook'))
import book_with_master_to_think_sfens as compact
from book_to_think_sfens import checked_push_usi, decode_position_string, normalize_sfen_key

SCRIPT = ROOT / 'makebook' / 'book_with_master_to_think_sfens.py'


def position(moves):
    board = cshogi.Board()
    for move in moves:
        board.push_usi(move)
    return board.sfen()


def write_db(path, entries):
    with path.open('w', encoding='utf8') as f:
        f.write('#YANEURAOU-DB2016 1.00\n')
        for sfen, moves in entries:
            f.write('sfen ' + sfen + '\n')
            for move in moves:
                f.write(f'{move} none 0 0 1\n')


def to_ybb(path):
    target = path.with_suffix('.ybb')
    write_ybb_book(read_yaneuraou_book(str(path)), target)
    return target


def run(master, source, output, mode='bidirectional'):
    return subprocess.run([sys.executable, str(SCRIPT), str(master), str(source), str(output),
                           '--progress-interval', '0', '--search-mode', mode], text=True, capture_output=True)


def assert_no_repeated_positions(test, command):
    tokens = command.split()
    test.assertEqual(tokens[:2], ['startpos', 'moves'])
    board = cshogi.Board()
    seen = {normalize_sfen_key(board.sfen())}
    for move in tokens[2:]:
        checked_push_usi(board, move, context=command)
        key = normalize_sfen_key(board.sfen())
        test.assertNotIn(key, seen, f'repeated position after {move}: {command}')
        seen.add(key)


class BookWithMasterTest(unittest.TestCase):
    def test_position_loop_keys_include_turn_and_hand(self):
        board = '4k4/9/9/9/9/9/9/9/4K4'
        black = compact.pack_sfen(cshogi.Board(f'{board} b - 1'))
        white = compact.pack_sfen(cshogi.Board(f'{board} w - 1'))
        black_with_pawn = compact.pack_sfen(cshogi.Board(f'{board} b P 1'))
        self.assertNotEqual(black, white)
        self.assertNotEqual(black, black_with_pawn)

    def test_acyclic_input_removes_overlap_with_master_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            master, source, output = root / 'master.db', root / 'source.db', root / 'out.txt'
            source_root = ['7g7f', '3c3d']
            master_moves = ['5i5h', '3c3d', '7g7f', '5a6b', '5h5i', '6b5a']
            write_db(master, [(position(master_moves[:i]), [move]) for i, move in enumerate(master_moves)])
            leaf = position(source_root + ['5i5h'])
            write_db(source, [(position(source_root), ['5i5h']), (leaf, [])])
            for mode in ('forward', 'bidirectional'):
                with self.subTest(mode=mode):
                    result = run(master, source, output, mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    line = output.read_text().strip()
                    assert_no_repeated_positions(self, line)
                    self.assertEqual(normalize_sfen_key(decode_position_string(line)), normalize_sfen_key(leaf))

    def test_overlap_detection_distinguishes_flipped_positions(self):
        class Book:
            def __init__(self, keys):
                self.keys = np.array(keys, dtype='V32')
            def __len__(self):
                return len(self.keys)
        source = Book([b'root', b'leaf'])
        master = Book([b'leaf', b'root'])
        source_parents = np.array([0, 0], dtype=np.uint32)
        master_parents = np.array([0, 0], dtype=np.uint32)
        source_orientation = np.array([False, False])
        self.assertFalse(compact.source_tail_overlaps_master(
            source, master, 0, 1, source_parents, source_orientation,
            1, master_parents, np.array([True, False]), False))
        self.assertTrue(compact.source_tail_overlaps_master(
            source, master, 0, 1, source_parents, source_orientation,
            1, master_parents, np.array([False, False]), False))

    def test_cycle_connection_removes_overlap_with_master_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            master, source, output = root / 'master.db', root / 'source.db', root / 'out.txt'
            prefix = ['7g7f', '3c3d']
            cycle = ['5i6h', '5a6b', '6h5i', '6b5a']
            master_moves = ['5i5h', '3c3d', '7g7f', '5a6b', '5h5i', '6b5a']
            write_db(master, [(position(master_moves[:i]), [move]) for i, move in enumerate(master_moves)])
            entries = [(position(prefix + cycle[:i]), [move] + (['5i5h'] if i == 0 else []))
                       for i, move in enumerate(cycle)]
            leaf = position(prefix + ['5i5h'])
            entries.append((leaf, []))
            write_db(source, entries)
            for mode in ('forward', 'bidirectional'):
                with self.subTest(mode=mode):
                    result = run(master, source, output, mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    line = output.read_text().strip()
                    assert_no_repeated_positions(self, line)
                    self.assertEqual(normalize_sfen_key(decode_position_string(line)), normalize_sfen_key(leaf))

    def test_position_loop_removal_preserves_nonloop_suffix(self):
        moves = ['5i5h', '5a5b', '5h5i', '5b5a', '7g7f']
        self.assertEqual(compact.remove_position_loops(moves), ['7g7f'])

    def test_leafless_book_skips_loading_master_and_writes_empty_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            master, source, output = root / 'master.db', root / 'source.db', root / 'out.txt'
            write_db(master, [(position([]), ['7g7f'])])
            prefix = ['7g7f', '3c3d']
            cycle = ['5i6h', '5a6b', '6h5i', '6b5a']
            write_db(source, [(position(prefix + cycle[:i]), [move]) for i, move in enumerate(cycle)])
            for mode in ('forward', 'bidirectional'):
                with self.subTest(mode=mode):
                    output.write_text('previous output')
                    result = run(master, source, output, mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('no input leaves; master contents and search skipped', result.stdout)
                    self.assertNotIn(f'loading book: {master}', result.stdout)
                    self.assertEqual(output.read_text(), '')
            master.unlink()
            output.write_text('previous output')
            result = run(master, source, output)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output.read_text(), 'previous output')

    def test_empty_output_replace_failure_preserves_previous_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / 'out.txt'
            output.write_text('previous output')
            with patch.object(compact.os, 'replace', side_effect=OSError('disk full')):
                with self.assertRaisesRegex(OSError, 'disk full'):
                    compact.write_empty_results(output)
            self.assertEqual(output.read_text(), 'previous output')
            self.assertEqual(list(root.iterdir()), [output])

    def test_cycles_without_owned_leaves_do_not_build_reverse_index(self):
        from array import array
        class Book:
            def __len__(self):
                return 4
        # Nodes 0 and 1 are a leafless cycle; root 2 reaches leaf 3.
        parents = np.array([0, 0, 2, 2], dtype=np.uint32)
        roots = array('I', [2, 0])
        for leaves in (array('I'), array('I', [3])):
            with self.subTest(leaves=list(leaves)), \
                 patch.object(compact, 'reverse_index', side_effect=AssertionError('unnecessary reverse index')):
                result = compact.cycle_root_candidates(Book(), np.array([], dtype=np.uint32),
                                                       roots, 1, parents, leaves=leaves)
                self.assertEqual(list(result[0]), [])
                self.assertEqual(result[1:], (None, None, None))

    def test_cycle_candidates_match_brute_force_on_small_graphs(self):
        rng = random.Random(763)
        for case in range(80):
            n = rng.randrange(2, 16)
            adjacency = [[j for j in range(n) if rng.random() < 0.14] for _ in range(n)]
            offsets = [0]
            flat = []
            for children in adjacency:
                flat.extend(children)
                offsets.append(len(flat))
            class Book:
                def __len__(self):
                    return n
            book = Book()
            book.offsets = np.array(offsets, dtype=np.uint32)
            book.moves = np.arange(len(flat), dtype=np.uint16)
            book.original_flip = np.zeros(n, dtype=np.bool_)
            edges = np.array(flat, dtype=np.uint32)
            with contextlib.redirect_stdout(io.StringIO()):
                roots, _, parents, _, _, ordinary = compact.input_search(book, edges, 0)
                candidates, owner, links, _ = compact.cycle_root_candidates(book, edges, roots, ordinary, parents)
            def reachable(start):
                seen, pending = {start}, [start]
                while pending:
                    for child in adjacency[pending.pop()]:
                        if child not in seen:
                            seen.add(child)
                            pending.append(child)
                return seen
            for root in roots[ordinary:]:
                expected = {node for node in reachable(root) if root in reachable(node)} - {root}
                actual = {node for node in candidates if owner[node] == root}
                self.assertEqual(actual, expected, f'case={case}, root={root}, graph={adjacency}')
                for node in actual:
                    current = node
                    for _ in range(n):
                        current = int(links[current]) & compact.MASK
                        if current == root:
                            break
                    else:
                        self.fail(f'cycle candidate does not reach root: case={case}, node={node}')

    def test_cycle_candidates_exclude_one_way_descendants(self):
        from array import array
        class Book:
            offsets = np.array([0, 1, 3, 3], dtype=np.uint32)
            moves = np.array([11, 22, 33], dtype=np.uint16)
            def __len__(self):
                return 3
        # 0 -> 1 -> 0, with a one-way branch 1 -> 2.
        edges = np.array([1, 0, 2], dtype=np.uint32)
        parents = np.array([0, 0, 1], dtype=np.uint32)
        candidates, owner, next_edge, next_move = compact.cycle_root_candidates(
            Book(), edges, array('I', [0]), 0, parents, leaves=array('I', [2]))
        self.assertEqual(list(candidates), [1])
        self.assertEqual(int(owner[1]), 0)
        self.assertEqual(int(next_edge[1]), 0)
        self.assertEqual(int(next_move[1]), 22)
        self.assertEqual(next_edge[2], compact.EMPTY)

    def test_flipped_cycle_can_connect_through_a_nonrepresentative(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            master, source, output = root / 'master.db', root / 'source.db', root / 'out.txt'
            prefix = ['7g7f', '3c3d']
            cycle = ['5i6h', '5a6b', '6h5i', '6b5a']
            write_db(master, [(position([]), [prefix[0]]), (position(prefix[:1]), [prefix[1]])])
            entries = []
            for i, move in enumerate(cycle):
                sfen = position(prefix + cycle[:i])
                flipped = flipped_sfen(sfen) + ' ' + sfen.split()[-1]
                moves = [move] + (['9i9h'] if i == 0 else [])
                entries.append((flipped, [flipped_move(item) for item in moves]))
            leaf = position(prefix + ['9i9h'])
            entries.append((flipped_sfen(leaf) + ' ' + leaf.split()[-1], []))
            write_db(source, entries)
            for mode in ('forward', 'bidirectional'):
                with self.subTest(mode=mode):
                    result = run(master, source, output, mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    lines = output.read_text().splitlines()
                    self.assertEqual(len(lines), 1)
                    self.assertTrue(lines[0].startswith('startpos moves '), lines)
                    assert_no_repeated_positions(self, lines[0])
                    self.assertEqual(normalize_sfen_key(decode_position_string(lines[0])), normalize_sfen_key(leaf))

    def test_multiple_cyclic_roots_connect_independently(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            master, source, output = root / 'master.db', root / 'source.db', root / 'out.txt'
            prefixes = [['7g7f', '3c3d'], ['2g2f', '8c8d']]
            cycle = ['5i6h', '5a6b', '6h5i', '6b5a']
            write_db(master, [(position([]), [prefixes[0][0], prefixes[1][0]])] +
                     [(position(prefix[:1]), [prefix[1]]) for prefix in prefixes])
            entries = []
            expected = set()
            for prefix in prefixes:
                entries.extend((position(prefix + cycle[:i]), [move] + (['9i9h'] if i == 0 else []))
                               for i, move in enumerate(cycle))
                leaf = position(prefix + ['9i9h'])
                entries.append((leaf, []))
                expected.add(normalize_sfen_key(leaf))
            write_db(source, entries)
            for mode in ('forward', 'bidirectional'):
                with self.subTest(mode=mode):
                    result = run(master, source, output, mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    lines = output.read_text().splitlines()
                    self.assertEqual(len(lines), 2)
                    self.assertTrue(all(line.startswith('startpos moves ') for line in lines), lines)
                    for line in lines:
                        assert_no_repeated_positions(self, line)
                    self.assertEqual({normalize_sfen_key(decode_position_string(line)) for line in lines}, expected)

    def test_master_can_connect_through_any_position_in_a_root_cycle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            master, source, output = root / 'master.db', root / 'source.db', root / 'out.txt'
            prefix = ['7g7f', '3c3d']
            cycle = ['5i6h', '5a6b', '6h5i', '6b5a']
            write_db(master, [(position([]), [prefix[0]]),
                              (position(prefix[:1]), [prefix[1]])])
            entries = [(position(prefix + cycle[:i]), [move] + (['9i9h'] if i == 0 else []))
                       for i, move in enumerate(cycle)]
            entries.append((position(prefix + ['9i9h']), ['8c8d']))
            write_db(source, entries)
            for master_path in (master, to_ybb(master)):
                for source_path in (source, to_ybb(source)):
                    for mode in ('forward', 'bidirectional'):
                        with self.subTest(master=master_path.suffix, source=source_path.suffix, mode=mode):
                            result = run(master_path, source_path, output, mode)
                            self.assertEqual(result.returncode, 0, result.stderr)
                            lines = output.read_text().splitlines()
                            self.assertEqual(len(lines), 1)
                            self.assertTrue(lines[0].startswith('startpos moves '), lines)
                            assert_no_repeated_positions(self, lines[0])
                            self.assertEqual(normalize_sfen_key(decode_position_string(lines[0])),
                                             normalize_sfen_key(position(prefix + ['9i9h'])))

    def test_unmatched_duplicate_position_uses_earliest_ply(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            master, source, output = root / 'master.db', root / 'source.db', root / 'out.txt'
            write_db(master, [])
            board = cshogi.Board()
            board.push_usi('7g7f')
            base = board.sfen().rsplit(' ', 1)[0]
            write_db(source, [(base + ' 201', []), (base + ' 5', [])])
            for mode in ('forward', 'bidirectional'):
                with self.subTest(mode=mode):
                    result = run(master, source, output, mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(output.read_text().strip(), 'sfen ' + base + ' 5')

    def test_cycle_with_downstream_leaf_connects_to_master(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            master, source, output = root / 'master.db', root / 'source.db', root / 'out.txt'
            prefix = ['7g7f', '3c3d']
            cycle = ['5i6h', '5a6b', '6h5i', '6b5a']
            master_entries = [(position([]), [prefix[0]]),
                              (position(prefix[:1]), [prefix[1]])]
            master_entries.extend((position(prefix + cycle[:i]), [move])
                                  for i, move in enumerate(cycle))
            write_db(master, master_entries)
            entries = []
            for i, move in enumerate(cycle):
                moves = [move, '9i9h'] if i == 0 else [move]
                entries.append((position(prefix + cycle[:i]), moves))
            entries.append((position(prefix + ['9i9h']), []))
            write_db(source, entries)
            for mode in ('forward', 'bidirectional'):
                with self.subTest(mode=mode):
                    result = run(master, source, output, mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    lines = output.read_text().splitlines()
                    self.assertEqual(len(lines), 1)
                    self.assertTrue(lines[0].startswith('startpos moves '), lines)
                    assert_no_repeated_positions(self, lines[0])
                    self.assertEqual(normalize_sfen_key(decode_position_string(lines[0])),
                                     normalize_sfen_key(position(prefix + ['9i9h'])))

    def test_cycle_seed_is_upstream_of_its_leaf(self):
        class Book:
            offsets = np.array([0, 0, 1, 3], dtype=np.uint32)
            moves = np.array([1, 2, 3], dtype=np.uint16)
            original_flip = np.zeros(3, dtype=np.bool_)

            def __len__(self):
                return 3

        # Node 0 is a leaf, nodes 1 and 2 form a cycle, and 2 reaches 0.
        # All nodes have incoming edges, so the graph has no ordinary root.
        edges = np.array([2, 1, 0], dtype=np.uint32)
        roots, leaves, parents, _, _, ordinary_roots = compact.input_search(Book(), edges, 0)
        self.assertEqual(list(roots), [1])
        self.assertEqual(ordinary_roots, 0)
        self.assertEqual(list(leaves), [0])
        self.assertEqual(parents.tolist(), [2, 1, 1])

    def test_promotion_legality_and_optional_nonpromotion(self):
        board = cshogi.Board()
        with self.assertRaisesRegex(ValueError, 'illegal move'):
            checked_push_usi(board, '7g7f+', context='test')
        board.set_sfen('k8/4P4/9/9/9/9/9/9/K8 b - 1')
        with self.assertRaisesRegex(ValueError, 'illegal move'):
            checked_push_usi(board, '5b5a', context='test')
        for move in ('5d5c', '5d5c+'):
            with self.subTest(move=move):
                board.set_sfen('k8/9/9/4P4/9/9/9/9/K8 b - 1')
                checked_push_usi(board, move, context='test')

    def test_illegal_promotion_is_rejected_without_overwriting_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            master, source, output = root / 'master.db', root / 'source.db', root / 'out.txt'
            write_db(master, [(position([]), [])])
            write_db(source, [(position([]), ['7g7f+'])])
            output.write_text('old output')
            result = run(master, source, output)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output.read_text(), 'old output')

    def test_reverse_index_handles_empty_nodes_and_flipped_edges(self):
        class Book:
            offsets = np.array([0, 0, 2, 2, 3], dtype=np.uint32)
        edges = np.array([2, compact.FLIP | 3, 3], dtype=np.uint32)
        offsets, parents = compact.reverse_index(Book(), edges, 4)
        self.assertEqual(offsets.tolist(), [0, 0, 0, 1, 3])
        self.assertEqual(parents[offsets[2]:offsets[3]].tolist(), [1])
        self.assertEqual(sorted(parents[offsets[3]:offsets[4]].tolist()), [1, 3])

    def test_formats_and_master_connection_and_unmatched(self):
        with tempfile.TemporaryDirectory(prefix='master book ') as folder:
            root = Path(folder)
            master = root / 'master.db'
            source = root / 'input.db'
            write_db(master, [(position([]), ['7g7f'])])
            write_db(source, [(position(['7g7f']), ['3c3d']),
                              (position(['7g7f', '3c3d']), ['2g2f']),
                              (position(['2g2f']), ['8c8d']),
                              (position(['2g2f', '8c8d']), ['7g7f'])])
            master_ybb, source_ybb = to_ybb(master), to_ybb(source)
            for m in (master, master_ybb):
                for s in (source, source_ybb):
                    with self.subTest(master=m.suffix, source=s.suffix):
                        output = root / 'result.txt'
                        result = run(m, s, output)
                        self.assertEqual(result.returncode, 0, result.stderr)
                        lines = output.read_text(encoding='utf8').splitlines()
                        self.assertEqual(len(lines), 2, result.stdout)
                        self.assertIn('startpos moves 7g7f 3c3d', lines)
                        self.assertTrue(any(line.startswith('sfen ') and line.endswith(' moves 8c8d') for line in lines), lines)
                        self.assertIn('roots matched=1, unmatched=1', result.stdout)
                        forward = root / 'forward.txt'
                        forward_result = run(m, s, forward, 'forward')
                        self.assertEqual(forward_result.returncode, 0, forward_result.stderr)
                        self.assertEqual(set(lines), set(forward.read_text(encoding='utf8').splitlines()))

    def test_flipped_root_converts_suffix_moves(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            master, source, output = root/'master.db', root/'source.db', root/'output.txt'
            black_root = position(['7g7f'])
            next_position = position(['7g7f', '3c3d'])
            flipped_root = flipped_sfen(black_root) + ' 2'
            flipped_next = flipped_sfen(next_position) + ' 3'
            write_db(master, [(position([]), ['7g7f'])])
            write_db(source, [(flipped_root, [flipped_move('3c3d')]), (flipped_next, [flipped_move('2g2f')])])
            for mode in ('forward', 'bidirectional'):
                with self.subTest(mode=mode):
                    result = run(master, source, output, mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(output.read_text().splitlines(), ['startpos moves 7g7f 3c3d'])

    def test_both_orientations_merge_their_distinct_moves(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            master, source, output = root/'master.db', root/'source.db', root/'output.txt'
            initial = position(['7g7f'])
            reversed_initial = flipped_sfen(initial) + ' 2'
            write_db(master, [(position([]), ['7g7f'])])
            write_db(source, [(initial, ['3c3d']), (reversed_initial, [flipped_move('8c8d')]),
                              (position(['7g7f', '3c3d']), []),
                              (position(['7g7f', '8c8d']), [])])
            for mode in ('forward', 'bidirectional'):
                with self.subTest(mode=mode):
                    result = run(master, source, output, mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(set(output.read_text().splitlines()), {
                        'startpos moves 7g7f 3c3d', 'startpos moves 7g7f 8c8d'})

    def test_shared_master_prefix_connects_all_input_roots(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            master, source, output = root/'master.db', root/'source.db', root/'output.txt'
            write_db(master, [(position([]), ['7g7f']),
                              (position(['7g7f']), ['3c3d', '8c8d'])])
            write_db(source, [(position(['7g7f', '3c3d']), ['2g2f']),
                              (position(['7g7f', '8c8d']), ['2g2f'])])
            for mode in ('forward', 'bidirectional'):
                with self.subTest(mode=mode):
                    result = run(master, source, output, mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(set(output.read_text().splitlines()), {
                        'startpos moves 7g7f 3c3d', 'startpos moves 7g7f 8c8d'})
                    self.assertIn('roots matched=2, unmatched=0', result.stdout)

    def test_master_reaching_non_root_does_not_create_false_match(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            master, source, output = root/'master.db', root/'source.db', root/'output.txt'
            master_path = ['2g2f', '8c8d', '7g7f', '3c3d']
            write_db(master, [(position(master_path[:i]), [move])
                              for i, move in enumerate(master_path)])
            source_path = ['7g7f', '3c3d', '2g2f']
            write_db(source, [(position(source_path), ['8c8d']),
                              (position(source_path + ['8c8d']), ['2f2e'])])
            for mode in ('forward', 'bidirectional'):
                with self.subTest(mode=mode):
                    result = run(master, source, output, mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn('roots matched=0, unmatched=1', result.stdout)
                    self.assertTrue(output.read_text().startswith('sfen '))

    def test_cycle_component_and_bad_input_preserves_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            master, source, output = root/'master.db', root/'source.db', root/'output.txt'
            write_db(master, [(position([]), [])])
            prefix = ['7g7f', '3c3d']
            cycle = ['5i6h', '5a6b', '6h5i', '6b5a']
            entries = [(position(prefix + cycle[:i]), [move] + (['2g2f'] if i == 0 else []))
                       for i, move in enumerate(cycle)]
            entries.append((position(prefix + ['2g2f']), ['8c8d']))
            write_db(source, entries)
            result = run(master, source, output)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('cycle seeds=1', result.stdout)
            self.assertIn('cyclic input roots were not matched', result.stderr)
            self.assertEqual(len(output.read_text().splitlines()), 1)
            output.write_text('preserve me', encoding='utf8')
            write_db(source, [(position([]), ['not-a-move'])])
            result = run(master, source, output)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(output.read_text(), 'preserve me')

    def test_empty_master_keeps_unmatched_root(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            master, source, output = root/'empty.db', root/'source.db', root/'output.txt'
            write_db(master, [])
            write_db(source, [(position(['7g7f']), ['3c3d'])])
            for mode in ('forward', 'bidirectional'):
                with self.subTest(mode=mode):
                    result = run(master, source, output, mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertTrue(output.read_text().startswith('sfen '))
                    self.assertIn('roots matched=0, unmatched=1', result.stdout)

    def test_drop_and_promotion_paths_are_preserved(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            master, source, output = root/'empty.db', root/'source.db', root/'output.txt'
            write_db(master, [])
            board = cshogi.Board()
            board.set_sfen('4k4/9/4P4/9/9/9/9/9/4K4 b P 1')
            source_root = board.sfen()
            expected = set()
            entries = [(source_root, ['5c5b+', 'P*1e'])]
            for move in ('5c5b+', 'P*1e'):
                child = cshogi.Board(source_root)
                child.push_usi(move)
                expected.add(normalize_sfen_key(child.sfen()))
                entries.append((child.sfen(), []))
            write_db(source, entries)
            for mode in ('forward', 'bidirectional'):
                with self.subTest(mode=mode):
                    result = run(master, source, output, mode)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    actual = {normalize_sfen_key(decode_position_string(line))
                              for line in output.read_text().splitlines()}
                    self.assertEqual(actual, expected)


if __name__ == '__main__':
    unittest.main()
