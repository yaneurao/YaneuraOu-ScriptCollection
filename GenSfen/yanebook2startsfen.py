# やねうら王の定跡ファイルから、開始局面のSFENを書いたテキストフォーマットに変換します。

import sys
import argparse
import itertools
import multiprocessing
from multiprocessing import shared_memory
import os
import re
import tempfile
import struct
import time
import shutil
from collections import deque
from pathlib import Path
import cshogi
import numpy as np
from tqdm import tqdm

COMMON_LIB_DIR = Path(__file__).resolve().parents[1] / "CommonLib"
sys.path.insert(0, str(COMMON_LIB_DIR))

from YaneShogiLib import *
from YaneuraOuBookLib import (BookMove, YBB_HEADER_STRUCT, YBB_INDEX_STRUCT, YBB_MAGIC,
                              YBB_KNOWN_FLAGS, YBB_FLAG_MOVE_DEPTH, YBB_MOVE_STRUCT,
                              YBB_MOVE_DEPTH_STRUCT, board_from_packed_sfen, insert_book_move,
                              move16_to_usi, pack_sfen, sorted_book_moves)

# やねうら王定跡DBのheader
YANEURAOU_BOOK_HEADER_V1 = "#YANEURAOU-DB2016 1.00"


def flipped_start_sfen(sfen: str) -> str:
    # cshogi.rotate_sfen は二桁の持駒数を正しく反転できない版がある。
    hands = sfen.rsplit(' ', 1)[-1]
    rotate = getattr(cshogi, 'rotate_sfen', None)
    if rotate is None or re.search(r'\d{2}', hands):
        return flipped_sfen(sfen)
    return rotate(sfen).strip()


class InMemoryYbb:
    """YBB全体を読み込み、元の索引をコピーせず参照する。"""
    def __init__(self, path: Path, *, shared: bool = False):
        self.shared = None
        self.owner = False
        with path.open('rb') as source:
            initial = os.fstat(source.fileno())
            print(f'YBB入力: {path.resolve()} ({initial.st_size:,} bytes)', flush=True)
            started = time.monotonic()
            if initial.st_size < YBB_HEADER_STRUCT.size:
                raise ValueError(f'broken ybb header: {path}')
            if shared:
                if sys.platform.startswith('linux') and Path('/dev/shm').is_dir():
                    if shutil.disk_usage('/dev/shm').free < initial.st_size:
                        raise ValueError('共有メモリが不足しています。--workers 1 を指定するか /dev/shm を増やしてください。')
                self.shared = shared_memory.SharedMemory(create=True, size=initial.st_size)
                self.owner = True
                self.data = self.shared.buf
            else:
                self.data = bytearray(initial.st_size)
            view = memoryview(self.data)
            try:
                with tqdm(total=len(view), desc='YBB読込', unit='B', unit_scale=True) as progress:
                    offset = 0
                    while offset < len(view):
                        count = source.readinto(view[offset:min(offset + 8 * 1024 * 1024, len(view))])
                        if not count:
                            raise ValueError(f'YBB changed or was truncated while reading: {path}')
                        offset += count
                        progress.update(count)
                if source.read(1) or os.fstat(source.fileno()).st_mtime_ns != initial.st_mtime_ns:
                    raise ValueError(f'YBB changed while reading: {path}')
            except BaseException:
                view.release()
                self.close()
                raise
            else:
                view.release()
        try:
            self.init_index(path)
        except BaseException:
            self.close()
            raise
        elapsed = time.monotonic() - started
        print(f'YBB読込完了: {len(self.data):,} bytes, {self.count:,} 局面, {elapsed:.2f} 秒', flush=True)

    @classmethod
    def attach(cls, name: str):
        book = cls.__new__(cls)
        book.shared = shared_memory.SharedMemory(name=name)
        book.owner = False
        book.data = book.shared.buf
        try:
            book.init_index(Path(name))
        except BaseException:
            book.close()
            raise
        return book

    def init_index(self, path: Path):
        magic, self.count, flags = YBB_HEADER_STRUCT.unpack_from(self.data)
        if magic != YBB_MAGIC or flags & ~YBB_KNOWN_FLAGS:
            raise ValueError(f'invalid ybb header: {path}')
        self.move_struct = YBB_MOVE_DEPTH_STRUCT if flags & YBB_FLAG_MOVE_DEPTH else YBB_MOVE_STRUCT
        self.moves_base = YBB_HEADER_STRUCT.size + self.count * YBB_INDEX_STRUCT.size
        if self.moves_base > len(self.data):
            raise ValueError(f'broken ybb index area: {path}')
        self.keys = np.ndarray((self.count,), dtype='V32', buffer=self.data,
                               offset=YBB_HEADER_STRUCT.size, strides=(YBB_INDEX_STRUCT.size,))

    def close(self):
        if hasattr(self, 'keys'):
            del self.keys
        if self.shared is not None:
            self.data.release()
            self.shared.close()
            if self.owner:
                self.shared.unlink()
            self.shared = None

    def contains(self, packed: bytes) -> bool:
        key = np.void(packed)
        index = int(self.keys.searchsorted(key))
        return index < self.count and self.keys[index] == key

    def blocks(self, start: int = 0, stop: int | None = None):
        stop = self.count if stop is None else min(stop, self.count)
        previous = bytes(self.keys[start - 1]) if start else None
        for index in range(start, stop):
            offset = YBB_HEADER_STRUCT.size + index * YBB_INDEX_STRUCT.size
            key, move_offset, ply, move_count = YBB_INDEX_STRUCT.unpack_from(self.data, offset)
            if previous is not None and key <= previous:
                raise ValueError(f'ybb index is not strictly sorted at record {index}')
            previous = key
            start = self.moves_base + move_offset
            end = start + move_count * self.move_struct.size
            if end > len(self.data):
                raise ValueError(f'moves offset is out of range at record {index}')
            board = board_from_packed_sfen(key)
            board.move_number = max(1, ply)
            moves = []
            for move_index in range(move_count):
                record = self.move_struct.unpack_from(self.data, start + move_index * self.move_struct.size)
                move16, value = record[:2]
                depth = record[2] if len(record) == 3 else 0
                insert_book_move(moves, BookMove(move16_to_usi(board, move16), 'none', value, depth, 0))
            yield board.sfen(), sorted_book_moves(moves)


_worker_book: InMemoryYbb | None = None


def init_leaf_worker(shared_name: str) -> None:
    global _worker_book
    _worker_book = InMemoryYbb.attach(shared_name)


def extract_leaf_batch(arguments):
    start, stop, eval_min, eval_max = arguments
    book = _worker_book
    if book is None:
        raise RuntimeError('YBB worker is not initialized')
    leaves: dict[str, int] = {}
    for sfen_with_ply, moves in book.blocks(start, stop):
        board = cshogi.Board(sfen_with_ply)
        for item in moves:
            if item.move in ('none', 'None', 'null', '0000', 'pass', 'resign', 'win'):
                continue
            black_eval = item.value if board.turn == cshogi.BLACK else -item.value
            if ((eval_min is not None and black_eval < eval_min)
                    or (eval_max is not None and black_eval > eval_max)):
                continue
            move = board.move_from_usi(item.move)
            if not move or move not in board.legal_moves:
                raise ValueError(f'illegal book move {item.move!r}: {board.sfen()}')
            board.push(move)
            if book.contains(pack_sfen(board)):
                board.pop()
                continue
            sfen, ply = trim_sfen_ply(board.sfen())
            board.pop()
            flipped = flipped_start_sfen(sfen)
            if book.contains(pack_sfen(cshogi.Board(flipped))):
                continue
            existing = sfen if sfen in leaves else flipped
            if existing in leaves:
                leaves[existing] = min(leaves[existing], ply)
            else:
                leaves[sfen] = ply
    return leaves


def extract_ybb_parallel(book: InMemoryYbb, workers: int, eval_min: int | None,
                         eval_max: int | None, leaves: dict[str, int]) -> None:
    # 実行待ちと結果を最大2バッチ/workerに制限し、巨大な棋譜でもIPCを溜め込まない。
    batch_size = 2048
    batches = iter((start, min(start + batch_size, book.count), eval_min, eval_max)
                   for start in range(0, book.count, batch_size))
    pending = deque()
    with multiprocessing.get_context('spawn').Pool(
            workers, initializer=init_leaf_worker, initargs=(book.shared.name,)) as pool:
        def submit():
            args = next(batches, None)
            if args is None:
                return False
            pending.append((args, pool.apply_async(extract_leaf_batch, (args,))))
            return True

        for _ in range(workers * 2):
            if not submit():
                break
        with tqdm(total=book.count, desc='末端判定', unit='局面') as progress:
            while pending:
                args, result = pending.popleft()
                for sfen, ply in result.get().items():
                    flipped = flipped_start_sfen(sfen)
                    existing = sfen if sfen in leaves else flipped
                    if existing in leaves:
                        leaves[existing] = min(leaves[existing], ply)
                    else:
                        leaves[sfen] = ply
                progress.update(args[1] - args[0])
                submit()


def retrieve_yanebook(yanebook_path: str, startsfens_path: str, eval_limit: int | None = None,
                      *, eval_min: int | None = None, eval_max: int | None = None,
                      workers: int = 1):
    if workers < 1:
        raise ValueError('workers must be positive')
    if eval_limit is not None and eval_limit < 0:
        raise ValueError('eval_limit must be non-negative')
    if eval_limit is not None and (eval_min is not None or eval_max is not None):
        raise ValueError('eval_limit cannot be combined with eval_min or eval_max')
    if eval_limit is not None:
        eval_min, eval_max = -eval_limit, eval_limit
    if eval_min is not None and eval_max is not None and eval_min > eval_max:
        raise ValueError('eval_min must not exceed eval_max')
    filter_eval = eval_min is not None or eval_max is not None
    source_path = Path(yanebook_path)
    output_path = Path(startsfens_path)
    if workers > 1 and source_path.suffix.lower() != '.ybb':
        raise ValueError('parallel extraction currently supports YBB input only')
    if source_path.resolve() == output_path.resolve() or (
        source_path.exists() and output_path.exists() and os.path.samefile(source_path, output_path)
    ):
        raise ValueError('input book and output must be different files')

    # 先端局面
    startsfens : dict[str, int] = {}

    # 定跡局面
    book : set[str] = set()
    memory_book: InMemoryYbb | None = None

    # 現在のparse中の局面と手数
    sfen : str | None = None
    ply : int | None = None

    moves : list[tuple[str, int | None]] = []

    def append_to_book():
        nonlocal sfen, ply, moves

        if sfen == None:
            return

        if memory_book is None:
            # テキスト定跡は従来通り逐次処理する。
            sfen_f = flipped_sfen(sfen)
            startsfens.pop(sfen, None)
            startsfens.pop(sfen_f, None)
            book.add(sfen)
        board = cshogi.Board(sfen)
        board.move_number = ply
        for move, value in moves:
            if move in ("none", "None", "null", "0000", "pass", "resign", "win"):
                continue
            if filter_eval:
                if value is None:
                    continue
                black_eval = value if board.turn == cshogi.BLACK else -value
                if ((eval_min is not None and black_eval < eval_min)
                        or (eval_max is not None and black_eval > eval_max)):
                    continue
            move32 = board.move_from_usi(move)
            if not move32 or move32 not in board.legal_moves:
                raise ValueError(f"illegal book move {move!r}: {board.sfen()}")
            board.push(move32)
            # 多くの手は定跡中の局面に到達する。その場合はSFEN文字列化や
            # 先後反転を行わず、メモリ上の索引への1回の検索だけで判定する。
            if memory_book is not None and memory_book.contains(pack_sfen(board)):
                board.pop()
                continue
            next_sfen, next_ply = trim_sfen_ply(board.sfen())
            board.pop()
            next_sfen_f = flipped_start_sfen(next_sfen) if memory_book is not None else flipped_sfen(next_sfen)
            if memory_book is not None:
                if memory_book.contains(pack_sfen(cshogi.Board(next_sfen_f))):
                    continue
            elif next_sfen in book or next_sfen_f in book:
                continue
            existing = next_sfen if next_sfen in startsfens else next_sfen_f
            if existing in startsfens:
                startsfens[existing] = min(startsfens[existing], next_ply)
            else:
                startsfens[next_sfen] = next_ply

        sfen = None
        moves = []

    def read_db_blocks():
        with open(yanebook_path, 'r', encoding='utf-8-sig') as source:
            first_line = source.readline()
            if not first_line:
                raise ValueError(f"empty YaneuraOu book: {yanebook_path}")
            if YANEURAOU_BOOK_HEADER_V1 in first_line:
                lines = source
            elif first_line.lstrip().startswith('sfen '):
                print("warning : missing YaneuraOu Book Header")
                lines = itertools.chain((first_line,), source)
            else:
                raise ValueError(f"invalid YaneuraOu book header: {yanebook_path}")
            current_sfen = None
            current_moves = []
            for line in lines:
                line = line.strip()
                if not line or line.startswith(('#', '//')):
                    continue
                if line.startswith('sfen '):
                    if current_sfen is not None:
                        yield current_sfen, current_moves
                    current_sfen = line
                    current_moves = []
                else:
                    if current_sfen is None:
                        raise ValueError(f'book move before first sfen: {line}')
                    if ',' in line:
                        fields = [field.strip() for field in line.split(',')]
                        move_str = fields[0]
                        value_text = fields[1] if len(fields) > 1 else ''
                    else:
                        fields = line.split()
                        move_str = fields[0]
                        value_text = fields[2] if len(fields) > 2 else ''
                    if filter_eval and value_text and value_text.lower() != 'none':
                        try:
                            value = int(value_text)
                        except ValueError as exc:
                            raise ValueError(f'invalid move evaluation: {line}') from exc
                    else:
                        value = None
                    current_moves.append((move_str, value))
            if current_sfen is not None:
                yield current_sfen, current_moves

    if source_path.suffix.lower() == '.ybb':
        memory_book = InMemoryYbb(source_path, shared=workers > 1)
        total = memory_book.count
        blocks = ((s, [(m.move, m.value) for m in ms]) for s, ms in memory_book.blocks()) if workers == 1 else None
    else:
        total = None
        blocks = read_db_blocks()
    try:
        if memory_book is not None and workers > 1:
            print(f'末端判定: {workers} プロセス', flush=True)
            extract_ybb_parallel(memory_book, workers, eval_min, eval_max, startsfens)
        else:
            with tqdm(total=total, desc='末端判定' if memory_book is not None else '読込・末端判定', unit='局面') as progress:
                for sfen_with_ply, moves in blocks:
                    sfen, ply = trim_sfen_ply(sfen_with_ply)
                    ply = max(1, ply)
                    append_to_book()
                    progress.update(1)
    finally:
        del blocks
        if memory_book is not None:
            memory_book.close()
        memory_book = None
    print(f'末端局面: {len(startsfens):,}', flush=True)

    # ファイルに書き出す。
    if output_path.suffix.lower() == '.ybb':
        write_leaf_ybb(output_path, startsfens)
        return

    temporary = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', newline='\n',
                                         dir=output_path.parent, delete=False,
                                         prefix=f'.{output_path.name}.', suffix='.tmp') as f:
            temporary = Path(f.name)
            for sfen, ply in tqdm(startsfens.items(), total=len(startsfens), desc='テキスト書出', unit='局面'):
                f.write(f"{sfen} {ply} \n")
        os.replace(temporary, output_path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_leaf_ybb(output_path: Path, startsfens: dict[str, int]) -> None:
    # 開始局面集は指し手0個の通常のYBBレコードとして保存する。
    records = []
    for sfen, ply in tqdm(startsfens.items(), total=len(startsfens), desc='YBB変換', unit='局面'):
        if not 0 <= ply <= 65535:
            raise ValueError(f'ply is out of uint16 range: {ply}')
        records.append(pack_sfen(cshogi.Board(sfen)) + struct.pack('<H', ply))
    print('YBBの局面をソート中...', flush=True)
    records.sort()
    print('YBBの局面をソートしました。', flush=True)
    fd, name = tempfile.mkstemp(dir=output_path.parent, prefix=f'.{output_path.name}.', suffix='.tmp')
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'wb') as output:
            output.write(YBB_HEADER_STRUCT.pack(YBB_MAGIC, len(records), 0))
            previous = None
            for record in tqdm(records, desc='YBB書出', unit='局面'):
                key = record[:32]
                if key == previous:
                    raise ValueError('duplicate packed sfen in output')
                output.write(YBB_INDEX_STRUCT.pack(key, 0, struct.unpack('<H', record[32:])[0], 0))
                previous = key
        os.replace(temporary, output_path)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="2つのファイルパスを表示します（2つ目は省略可）。")
    parser.add_argument("path1", nargs="?", help="やねうら王の定跡ファイルのファイルのパス")
    parser.add_argument("path2", nargs="?", default=None, help="書き出すファイルパス（省略可）")
    parser.add_argument('--eval-limit', type=int, default=None,
                        help='末端へ進む指し手の評価値の絶対値の上限（省略時は制限なし）')
    parser.add_argument('--eval-min', type=int, default=None, help='先手から見た評価値の下限（含む）')
    parser.add_argument('--eval-max', type=int, default=None, help='先手から見た評価値の上限（含む）')
    parser.add_argument('--workers', type=int, default=1, help='YBB末端判定の並列プロセス数（既定: 1）')

    args = parser.parse_args()

    yanebook_path   = args.path1
    startsfens_path = args.path2

    # yanebook_path = "yanebook.txt"
    # yanebook_path = r"C:\Users\yaneen\largefile\Shogi\Shogidokoro\Engine\tanuki-dr5_with_petabook\book\user_book1.db"

    # file1 が指定されていない場合 → help を表示して終了
    if yanebook_path is None:
        parser.print_help(sys.stderr)
        return

    if startsfens_path is None:
        # 変換後のファイルpathが指定されていないので、変換前のファイルに".hcpe"を付加したものにする。
        startsfens_path = yanebook_path + "-startsfens.txt"

    print("yanebook_path   : ", yanebook_path)
    print("startsfens_path : ", startsfens_path)

    retrieve_yanebook(yanebook_path, startsfens_path, args.eval_limit,
                      eval_min=args.eval_min, eval_max=args.eval_max, workers=args.workers)

if __name__ == "__main__":
    main()
    # game_data_read_write_test()

