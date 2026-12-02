# やねうら王の定跡ファイルから、開始局面のSFENを書いたテキストフォーマットに変換します。

import sys
import argparse
import itertools
import os
import tempfile
import struct
from pathlib import Path
import cshogi
from tqdm import tqdm

COMMON_LIB_DIR = Path(__file__).resolve().parents[1] / "CommonLib"
sys.path.insert(0, str(COMMON_LIB_DIR))

from YaneShogiLib import *
from YaneuraOuBookLib import (YBB_HEADER_STRUCT, YBB_INDEX_STRUCT, YBB_MAGIC,
                              pack_sfen, read_ybb_book_blocks, read_ybb_header)

# やねうら王定跡DBのheader
YANEURAOU_BOOK_HEADER_V1 = "#YANEURAOU-DB2016 1.00"


def retrieve_yanebook(yanebook_path: str, startsfens_path: str, eval_limit: int | None = None,
                      *, eval_min: int | None = None, eval_max: int | None = None):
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
    if source_path.resolve() == output_path.resolve() or (
        source_path.exists() and output_path.exists() and os.path.samefile(source_path, output_path)
    ):
        raise ValueError('input book and output must be different files')

    # 先端局面
    startsfens : dict[str, int] = {}

    # 定跡局面
    book : set[str] = set()

    # 現在のparse中の局面と手数
    sfen : str | None = None
    ply : int | None = None

    moves : list[tuple[str, int | None]] = []

    def append_to_book():
        nonlocal sfen, ply, moves

        if sfen == None:
            return

        # A frontier found earlier may later appear as a book position.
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
            next_sfen, next_ply = trim_sfen_ply(board.sfen())
            board.pop()
            next_sfen_f = flipped_sfen(next_sfen)
            if next_sfen in book or next_sfen_f in book:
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
        total, _flags = read_ybb_header(source_path)
        blocks = ((s, [(m.move, m.value) for m in ms]) for s, ms in read_ybb_book_blocks(source_path))
    else:
        total = None
        blocks = read_db_blocks()
    with tqdm(total=total, desc='読込・末端判定', unit='局面') as progress:
        for sfen_with_ply, moves in blocks:
            sfen, ply = trim_sfen_ply(sfen_with_ply)
            ply = max(1, ply)
            append_to_book()
            progress.update(1)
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
                      eval_min=args.eval_min, eval_max=args.eval_max)

if __name__ == "__main__":
    main()
    # game_data_read_write_test()

