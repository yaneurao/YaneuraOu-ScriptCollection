# ペタショック化されたやねうら王形式の定跡から、
# 「次に掘ると良い leaf node までの手順」と sfen を書き出すスクリプト。
#
# 開始局面 (root) は root_sfen.txt のようなテキストで指定する。
#
# 詳細は同フォルダの README.md と、定跡ツリー上での leaf 選出アルゴリズムについては
# やねうら王プロジェクト内の peta-shock 仕様メモを参照。

import argparse
import json
import os
import shlex
import sys
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path

from tqdm import tqdm

COMMON_LIB_DIR = Path(__file__).resolve().parents[1] / "CommonLib"
sys.path.insert(0, str(COMMON_LIB_DIR))

from YaneShogiLib import (
    Sfen, Move, Eval, PositionStr,
    Board,
    flipped_sfen, flipped_move,
    trim_sfen, trim_sfen_ply,
    SFEN_START_PLY1,
)


# YaneShogiLib.Board は内部で cshogi.Board.set_position() を呼ぶが、
# set_position() は素の SFEN 文字列は受け付けず、"startpos" か "sfen <SFEN>" を要求する。
# このスクリプトでは ply 付き SFEN 文字列を多用するので、それ用の薄いヘルパーを用意する。
def board_from_sfen(sfen_with_ply: Sfen) -> Board:
    return Board(f"sfen {sfen_with_ply}")


def checked_push_usi(board: Board, move: str) -> None:
    try:
        move32 = board.board.move_from_usi(move)
    except Exception as exc:
        raise ValueError(f"invalid move {move!r}: {board.sfen()}") from exc
    if not move32 or move32 not in board.legal_moves:
        raise ValueError(f"illegal move {move!r}: {board.sfen()}")
    board.board.push(move32)

# ============================================================
#                     定数
# ============================================================

# やねうら王形式の定跡DBファイルのヘッダー
YANEURAOU_BOOK_HEADER_V1 = "#YANEURAOU-DB2016 1.00"


# ============================================================
#                     型定義
# ============================================================

@dataclass
class MoveInfo:
    move : Move
    # peta_book に書かれている指し手は基本 int の eval を持つ。
    # eval が欠損しているレコードは無視する。
    eval : Eval


@dataclass
class PositionInfo:
    # 注: peta_book では eval 降順で書かれている前提 (やねうら王が出力する形式)。
    # bestmove は moveinfos[0]。
    moveinfos : list[MoveInfo]


@dataclass
class RootPosition:
    # leaf までの手順を書き出すために保持する USI position 文字列。
    position_cmd : PositionStr
    # 探索・定跡DB lookup に使う ply 付き SFEN。
    sfen_with_ply : Sfen


@dataclass
class LeafOutput:
    position_cmd : PositionStr
    sfen_with_ply : Sfen


@dataclass
class PetaNextNode:
    sfen_with_ply : Sfen
    root_best_eval : int
    eval_diff : int


# ============================================================
#                     I/O
# ============================================================

def read_peta_book(path: str, show_progress: bool = True) -> dict[Sfen, PositionInfo]:
    """
    ペタショック化済みのやねうら王形式定跡を読み込み、dict[Sfen(ply無し), PositionInfo] を返す。

    やねうら王形式:
        #YANEURAOU-DB2016 1.00
        sfen <SFEN> <ply>
        <move> <ponder> <eval> <depth>
        ...
    """
    book : dict[Sfen, PositionInfo] = {}

    sfen : Sfen | None = None
    moveinfos : list[MoveInfo] = []

    def flush():
        nonlocal sfen, moveinfos
        if sfen is not None:
            book[sfen] = PositionInfo(moveinfos)
        sfen = None
        moveinfos = []

    total_bytes = os.path.getsize(path)
    # バイトモードで開いて、tqdm でバイト単位の progress を出す。
    # (テキストモードでは f.tell() が改行バッファリングで正確に取れないため)
    with open(path, 'rb') as fb, tqdm(
        total=total_bytes, unit='B', unit_scale=True, desc='read peta_book', disable=not show_progress,
    ) as pbar:
        first = True
        for line_no, raw_line in enumerate(fb, start=1):
            pbar.update(len(raw_line))
            try:
                line = raw_line.decode('utf-8')
            except UnicodeDecodeError as exc:
                raise ValueError(f"invalid UTF-8 in peta book: {path}:{line_no}") from exc
            if first:
                first = False
                # BOM 付きの場合があるので in で判定
                if YANEURAOU_BOOK_HEADER_V1 in line:
                    continue
                if not line.lstrip('\ufeff \t').startswith('sfen '):
                    raise ValueError(f"invalid peta book header: {path}:{line_no}")
                print(f"warning: missing YaneuraOu Book Header: {path}", file=sys.stderr)
                line = line.lstrip('\ufeff \t')
            line = line.rstrip()
            if not line or line.startswith('#'):
                continue
            if line.startswith('sfen '):
                flush()
                sfen = trim_sfen(line)
                moveinfos = []
            else:
                # move ponder eval depth [...]
                parts = line.split()
                if len(parts) < 3:
                    continue
                move_str = parts[0]
                try:
                    eval_v = int(parts[2])
                except ValueError:
                    continue
                moveinfos.append(MoveInfo(move_str, eval_v))
        flush()

    return book


def decode_position_string(s: PositionStr) -> Sfen:
    """
    入力を ply 付き SFEN に変換する。受け付ける形式:
      - "startpos"
      - "startpos moves <move> <move> ..."
      - "sfen <SFEN>"  (SFEN は board+turn+hand、末尾 ply は任意)
      - "sfen <SFEN> moves <move> ..."
      - 先頭に "position " が付いていてもよい
      - 直接 SFEN 文字列のみでもよい (board+turn+hand[+ply])
    """
    s = s.strip()
    if not s:
        return SFEN_START_PLY1

    if s.startswith('position '):
        s = s[len('position '):].strip()

    if ' moves' in s or s.endswith(' moves'):
        head, _, moves_part = s.partition('moves')
        head = head.strip()
        moves = moves_part.split()
    else:
        head = s
        moves = []

    if head.startswith('sfen '):
        head = head[len('sfen '):].strip()

    if head == '' or head == 'startpos':
        head = SFEN_START_PLY1

    board = board_from_sfen(head)
    for m in moves:
        checked_push_usi(board, m)
    return board.sfen()


def normalize_position_command(s: PositionStr, sfen_with_ply: Sfen) -> PositionStr:
    """leaf 出力用の USI position 文字列へ正規化する。"""
    s = s.strip()
    if s.startswith('position '):
        s = s[len('position '):].strip()
    if not s:
        return "startpos"
    if s == "startpos" or s.startswith("startpos moves"):
        return s
    if s.startswith("sfen "):
        return s
    return f"sfen {sfen_with_ply}"


def append_position_move(position_cmd: PositionStr, move: Move) -> PositionStr:
    if ' moves ' in position_cmd or position_cmd.endswith(' moves'):
        return f"{position_cmd} {move}"
    return f"{position_cmd} moves {move}"


def read_root_positions(path: str) -> list[RootPosition]:
    """root ファイルを読み、手順文字列と ply 付き SFEN のペアにして返す。"""
    roots : list[RootPosition] = []
    with open(path, 'r', encoding='utf-8-sig') as f:
        for line_no, line in enumerate(f, start=1):
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            try:
                sfen_with_ply = decode_position_string(line)
            except Exception as exc:
                raise ValueError(f"invalid root position at {path}:{line_no}: {line}") from exc
            roots.append(RootPosition(normalize_position_command(line, sfen_with_ply), sfen_with_ply))
    if not roots:
        raise ValueError(f"root position file contains no positions: {path}")
    return roots


# ============================================================
#                     コアアルゴリズム
# ============================================================

def lookup(peta_book: dict[Sfen, PositionInfo], sfen: Sfen) -> tuple[PositionInfo | None, bool]:
    """
    peta_book を sfen で引く。無ければ flipped_sfen を引く。
    返り値は (PositionInfo or None, flipped で hit したか)。
    """
    if sfen in peta_book:
        return peta_book[sfen], False
    sfen_f = flipped_sfen(sfen)
    if sfen_f in peta_book:
        return peta_book[sfen_f], True
    return None, False


def get_best_eval(pos: PositionInfo) -> int | None:
    """先頭の eval。空またはNoneならNone。"""
    if not pos.moveinfos:
        return None
    e = pos.moveinfos[0].eval
    return e if isinstance(e, int) else None


def peta_next_one_turn(
    peta_book: dict[Sfen, PositionInfo],
    root_positions: list[RootPosition],
    peta_eval_diff: int,
    max_ply: int,
    turn: int,
    verbose: bool = True,
) -> list[LeafOutput]:
    """
    指定された turn (1=先手定跡, 0=後手定跡) について、leaf node 一覧を返す。

    アルゴリズム:
      - 各 root から BFS で展開する。
      - 定跡側の手番では bestmove のみを辿る。
      - 非手番側では (現在局面の手番側から見た) root_best_eval - peta_eval_diff 以上の eval の指し手を辿る。
      - peta_book に存在しない局面に出たら leaf として記録する。
      - root_best_eval は手番側視点で持ち回るため、1手進めるごとに符号を反転する。
      - 局面の ply (手数) が max_ply を超えたらその局面は掘らない (leaf にも記録しない)。

    root_best_eval を絶対基準として持つことで、BFS 深さ方向に累積で評価値が下がり続けて
    現実的でない leaf に到達することを防ぐ (Discord の説明にある 2a の制限)。
    """
    # 順序を保つために dict をセット代わりに使う
    leafs : dict[Sfen, LeafOutput] = {}

    def add_leaf(position_cmd: PositionStr, sfen_with_ply: Sfen) -> None:
        sfen, _ = trim_sfen_ply(sfen_with_ply)
        leafs.setdefault(min(sfen, flipped_sfen(sfen)), LeafOutput(position_cmd, sfen_with_ply))

    # 開始局面ごとに評価値の基準が異なる。局面だけで重複排除すると、
    # 別の基準では辿れる手を見落とす。
    visited : dict[tuple[Sfen, bool, int, int], int] = {}

    # 現周の局面集合: position文字列 -> 探索状態
    current_positions : dict[PositionStr, PetaNextNode] = {}

    for root in root_positions:
        sfen_trim, root_ply = trim_sfen_ply(root.sfen_with_ply)
        if root_ply > max_ply:
            continue
        pos, _flipped = lookup(peta_book, sfen_trim)
        if pos is None:
            # root 自体が定跡に無い。これも leaf として記録する。
            add_leaf(root.position_cmd, root.sfen_with_ply)
            continue
        root_best = get_best_eval(pos)
        if root_best is None:
            add_leaf(root.position_cmd, root.sfen_with_ply)
            continue
        current_positions[root.position_cmd] = PetaNextNode(root.sfen_with_ply, root_best, peta_eval_diff)
        if verbose:
            print(f"root sfen: {root.sfen_with_ply}  root_best = {root_best}")

    step = 1
    while current_positions:
        next_positions : dict[PositionStr, PetaNextNode] = {}

        # この step で実際に展開対象になった局面の ply を集めて表示用に使う。
        # (root_positions に異なる ply の局面が混在しうるので、min/max を出す)
        plys_this_step : list[int] = []

        for position_cmd, node in current_positions.items():
            sfen_trim, ply = trim_sfen_ply(node.sfen_with_ply)

            # max_ply を超えたら掘らない (leaf にも記録しない)
            if ply > max_ply:
                continue

            is_my_turn = (sfen_trim.split()[1] == 'b') == (turn == 1)
            sfen_f = flipped_sfen(sfen_trim)
            visit_key = (min(sfen_trim, sfen_f), is_my_turn, node.root_best_eval, node.eval_diff)
            if visit_key in visited and visited[visit_key] <= ply:
                continue
            visited[visit_key] = ply
            plys_this_step.append(ply)

            pos, flipped_hit = lookup(peta_book, sfen_trim)
            if pos is None:
                # 定跡ツリーを出た -> leaf
                add_leaf(position_cmd, node.sfen_with_ply)
                continue

            moveinfos = pos.moveinfos
            if not moveinfos:
                add_leaf(position_cmd, node.sfen_with_ply)
                continue
            best_eval = moveinfos[0].eval
            if not isinstance(best_eval, int):
                continue

            # 手番側: bestmove のみ。非手番側: root_best_eval - eval_diff 以上の eval を持つ手すべて。
            eval_low = best_eval if is_my_turn else (node.root_best_eval - node.eval_diff)

            for mi in (moveinfos[:1] if is_my_turn else moveinfos):
                if not isinstance(mi.eval, int):
                    continue
                if mi.eval < eval_low:
                    # 既に eval 降順なので、ここで break しても良いが、None 混在の保険で continue にしておく。
                    continue

                # peta_book は先手局面に統一されている前提なので、flipped_hit のときは move も flip して戻す。
                move = flipped_move(mi.move) if flipped_hit else mi.move

                board = board_from_sfen(node.sfen_with_ply)
                checked_push_usi(board, move)
                next_sfen_with_ply = board.sfen()
                next_position_cmd = append_position_move(position_cmd, move)

                # 次局面では root_best_eval を符号反転 (手番側視点で持つため)
                next_positions[next_position_cmd] = PetaNextNode(
                    next_sfen_with_ply,
                    -node.root_best_eval,
                    node.eval_diff,
                )

        if plys_this_step:
            pmin, pmax = min(plys_this_step), max(plys_this_step)
            ply_str = f"{pmin}" if pmin == pmax else f"{pmin}..{pmax}"
        else:
            ply_str = "-"
        if verbose:
            print(f"step={step}  ply={ply_str}  next={len(next_positions)}  leaf={len(leafs)}")

        current_positions = next_positions
        step += 1

    return list(leafs.values())


# ============================================================
#                     実行補助
# ============================================================

def selected_sides(args) -> list[tuple[str, int]]:
    """先手定跡 = turn 1, 後手定跡 = turn 0"""
    sides : list[tuple[str, int]] = []
    if not args.white_only:
        sides.append(('black', 1))
    if not args.black_only:
        sides.append(('white', 0))
    return sides


def load_roots(args, verbose: bool = True) -> list[RootPosition]:
    if args.root_sfen is None:
        if verbose:
            print("no --root-sfen specified, using startpos as the only root")
        return [RootPosition("startpos", SFEN_START_PLY1)]

    root_positions = read_root_positions(args.root_sfen)
    if verbose:
        print(f"loaded {len(root_positions)} root positions from {args.root_sfen}")
    return root_positions


def build_outputs(
    peta_book: dict[Sfen, PositionInfo],
    root_positions: list[RootPosition],
    peta_eval_diff: int,
    max_ply: int,
    sides: list[tuple[str, int]],
    verbose: bool = True,
) -> dict[str, list[LeafOutput]]:
    outputs : dict[str, list[LeafOutput]] = {}
    for label, turn in sides:
        if verbose:
            print(f"--- {label} (turn={turn}) ---")
        outputs[label] = peta_next_one_turn(
            peta_book,
            root_positions,
            peta_eval_diff,
            max_ply,
            turn,
            verbose=verbose,
        )
    return outputs


def write_merged_leafs(
    output_path: str,
    black: list[LeafOutput],
    white: list[LeafOutput],
    attr: str,
) -> int:
    seen = set()
    with open(output_path, 'w', encoding='utf-8') as fbw:
        for lb, lw in zip_longest(black, white, fillvalue=None):
            for leaf in (lb, lw):
                if leaf is None:
                    continue
                value = getattr(leaf, attr)
                if value not in seen:
                    seen.add(value)
                    fbw.write(value + '\n')
    return len(seen)


def write_outputs(outputs: dict[str, list[LeafOutput]], out_dir: str, verbose: bool = True) -> dict[str, str]:
    os.makedirs(out_dir, exist_ok=True)
    paths: dict[str, str] = {}

    for label, leafs in outputs.items():
        out_path = os.path.join(out_dir, f"think_sfens-{label}.txt")
        with open(out_path, 'w', encoding='utf-8') as w:
            for leaf in leafs:
                w.write(leaf.position_cmd + '\n')
        paths[f"{label}_path"] = out_path
        if verbose:
            print(f"write {out_path}, {len(leafs)} leaf position commands")

        sfen_path = os.path.join(out_dir, f"think_sfens-{label}-sfen.txt")
        with open(sfen_path, 'w', encoding='utf-8') as w:
            for leaf in leafs:
                w.write(leaf.sfen_with_ply + '\n')
        paths[f"{label}_sfen_path"] = sfen_path
        if verbose:
            print(f"write {sfen_path}, {len(leafs)} leaf sfens")

    # 先手・後手両方ある場合のみ、交互マージした合体ファイルを作る。
    if 'black' in outputs and 'white' in outputs:
        bw_path = os.path.join(out_dir, "think_sfens.txt")
        b = outputs.get('black', [])
        w = outputs.get('white', [])
        merged_count = write_merged_leafs(bw_path, b, w, "position_cmd")
        paths["merged_path"] = bw_path
        if verbose:
            print(f"write {bw_path}, {merged_count} leaf position commands (merged)")

        bw_sfen_path = os.path.join(out_dir, "think_sfens-sfen.txt")
        merged_sfen_count = write_merged_leafs(bw_sfen_path, b, w, "sfen_with_ply")
        paths["merged_sfen_path"] = bw_sfen_path
        if verbose:
            print(f"write {bw_sfen_path}, {merged_sfen_count} leaf sfens (merged)")

    return paths


def print_summary(outputs: dict[str, list[LeafOutput]], peta_eval_diff: int, max_ply: int) -> None:
    black = len(outputs.get('black', []))
    white = len(outputs.get('white', []))
    total = sum(len(v) for v in outputs.values())
    print(f"result: peta_eval_diff={peta_eval_diff} max_ply={max_ply}")
    if 'black' in outputs:
        print(f"  black: {black}")
    if 'white' in outputs:
        print(f"  white: {white}")
    if 'black' in outputs and 'white' in outputs:
        print(f"  merged: {total}")
    else:
        print(f"  total: {total}")


def output_counts(outputs: dict[str, list[LeafOutput]]) -> dict[str, int]:
    return {
        "black": len(outputs.get('black', [])),
        "white": len(outputs.get('white', [])),
        "positions": sum(len(v) for v in outputs.values()),
    }


def interactive_loop(args, peta_book: dict[Sfen, PositionInfo], root_positions: list[RootPosition]) -> None:
    sides = selected_sides(args)
    current_eval_diff = args.peta_eval_diff
    current_max_ply = args.max_ply
    last_outputs : dict[str, list[LeafOutput]] | None = None

    print("interactive mode")
    print("commands: n [peta_eval_diff] [max_ply], w, status, h, q")

    while True:
        try:
            line = input("PetaNext> ").strip()
        except EOFError:
            print()
            break

        if not line:
            continue

        try:
            tokens = shlex.split(line)
        except ValueError as e:
            print(f"parse error: {e}")
            continue

        if not tokens:
            continue

        cmd = tokens[0].lower()
        params = tokens[1:]

        if cmd in ("q", "quit", "exit"):
            break

        if cmd in ("h", "help", "?"):
            print("commands:")
            print("  n [peta_eval_diff] [max_ply]  候補を列挙して件数を表示する。ファイルには書かない。")
            print("  w                             直近の n の結果を think_sfens*.txt に書き出す。")
            print("  status                        読み込み済みbookと現在値を表示する。")
            print("  q                             終了する。")
            continue

        if cmd == "status":
            print(f"peta_book positions: {len(peta_book)}")
            print(f"root positions: {len(root_positions)}")
            print(f"out_dir: {args.out_dir}")
            print(f"current peta_eval_diff: {current_eval_diff}")
            print(f"current max_ply: {current_max_ply}")
            print("sides: " + ",".join(label for label, _turn in sides))
            if last_outputs is None:
                print("last result: none")
            else:
                print_summary(last_outputs, current_eval_diff, current_max_ply)
            continue

        if cmd in ("w", "write"):
            if last_outputs is None:
                print("no result. run 'n' first.")
                continue
            write_outputs(last_outputs, args.out_dir)
            continue

        if cmd in ("n", "next"):
            if len(params) >= 3:
                print("usage: n [peta_eval_diff] [max_ply]")
                continue
            try:
                if len(params) >= 1:
                    current_eval_diff = int(params[0])
                if len(params) >= 2:
                    current_max_ply = int(params[1])
            except ValueError:
                print("usage: n [peta_eval_diff] [max_ply]")
                continue

            last_outputs = build_outputs(
                peta_book,
                root_positions,
                current_eval_diff,
                current_max_ply,
                sides,
                verbose=args.verbose,
            )
            print_summary(last_outputs, current_eval_diff, current_max_ply)
            print("not written. use 'w' to write think_sfens*.txt")
            continue

        print(f"unknown command: {cmd}. type 'h' for help.")


def json_dumps(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def emit_json(payload: dict) -> None:
    print(json_dumps(payload), flush=True)


def json_lines_loop(args, peta_book: dict[Sfen, PositionInfo], root_positions: list[RootPosition]) -> None:
    sides = selected_sides(args)
    current_eval_diff = args.peta_eval_diff
    current_max_ply = args.max_ply
    last_outputs : dict[str, list[LeafOutput]] | None = None

    emit_json({
        "event": "ready",
        "positions": len(peta_book),
        "root_sfens": len(root_positions),
        "root_positions": len(root_positions),
        "out_dir": args.out_dir,
        "peta_eval_diff": current_eval_diff,
        "max_ply": current_max_ply,
        "sides": [label for label, _turn in sides],
    })

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
            if not isinstance(msg, dict):
                raise ValueError("message must be a JSON object")
            cmd = str(msg.get("command", "")).lower()

            if cmd in ("q", "quit", "exit"):
                emit_json({"event": "bye"})
                break

            if cmd == "status":
                payload = {
                    "event": "status",
                    "positions": len(peta_book),
                    "root_sfens": len(root_positions),
                    "root_positions": len(root_positions),
                    "out_dir": args.out_dir,
                    "peta_eval_diff": current_eval_diff,
                    "max_ply": current_max_ply,
                    "sides": [label for label, _turn in sides],
                    "has_result": last_outputs is not None,
                }
                if last_outputs is not None:
                    payload.update(output_counts(last_outputs))
                emit_json(payload)
                continue

            if cmd in ("n", "next"):
                if "peta_eval_diff" in msg:
                    current_eval_diff = int(msg["peta_eval_diff"])
                if "max_ply" in msg:
                    current_max_ply = int(msg["max_ply"])
                last_outputs = build_outputs(
                    peta_book,
                    root_positions,
                    current_eval_diff,
                    current_max_ply,
                    sides,
                    verbose=False,
                )
                payload = {
                    "event": "peta_next_done",
                    "peta_eval_diff": current_eval_diff,
                    "max_ply": current_max_ply,
                    "written": False,
                }
                payload.update(output_counts(last_outputs))
                emit_json(payload)
                continue

            if cmd in ("w", "write"):
                if last_outputs is None:
                    emit_json({"event": "error", "message": "no result. run n first."})
                    continue
                paths = write_outputs(last_outputs, args.out_dir, verbose=False)
                payload = {
                    "event": "peta_next_written",
                    "peta_eval_diff": current_eval_diff,
                    "max_ply": current_max_ply,
                    "written": True,
                    **paths,
                }
                payload.update(output_counts(last_outputs))
                emit_json(payload)
                continue

            emit_json({"event": "error", "message": f"unknown command: {cmd}"})

        except Exception as e:
            emit_json({"event": "error", "message": f"{type(e).__name__}: {e}"})


# ============================================================
#                     main
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="ペタショック化されたやねうら王定跡から、次に掘ると良い leaf node までの手順と sfen を書き出す。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument('--peta-book', default='peta_book.db',
                        help="ペタショック化済みのやねうら王形式定跡DBファイル。default=peta_book.db")
    parser.add_argument('--root-sfen', default=None,
                        help="開始局面ファイル。各行は USI position 形式 (startpos / startpos moves ... / sfen ...) か SFEN 文字列。指定しない場合は startpos (平手の開始局面) のみを root とする。")
    parser.add_argument('--out-dir', default='.',
                        help="出力ディレクトリ。default=カレント")
    parser.add_argument('--peta-eval-diff', type=int, default=10,
                        help="BookEvalDiff (cp)。root の bestmove の評価値からこの幅まで非手番側の指し手を辿る (下限のみ)。default=10")
    parser.add_argument('--max-ply', type=int, default=200,
                        help="BFS で掘る最大手数 (ply)。これを超える局面は展開しない。default=200")
    parser.add_argument('--interactive', action='store_true',
                        help="対話モードで起動する。peta_book を一度だけ読み込み、n コマンドを繰り返し実行できる。")
    parser.add_argument('--json-lines', action='store_true',
                        help="対話モードをJSON Linesプロトコルで実行する。BookMinerからの制御用。")
    parser.add_argument('--verbose', action='store_true',
                        help="対話モードで root/step ログを表示する。通常実行では従来通り表示する。")

    side_group = parser.add_mutually_exclusive_group()
    side_group.add_argument('--black-only', action='store_true',
                            help="先手定跡 (turn=1) のみ出力する。")
    side_group.add_argument('--white-only', action='store_true',
                            help="後手定跡 (turn=0) のみ出力する。")

    args = parser.parse_args()

    if args.json_lines and not args.interactive:
        parser.error("--json-lines requires --interactive")

    if not args.json_lines:
        print(f"reading peta book: {args.peta_book}")
    peta_book = read_peta_book(args.peta_book, show_progress=not args.json_lines)
    if not args.json_lines:
        print(f"loaded {len(peta_book)} positions")

    root_positions = load_roots(args, verbose=not args.json_lines)
    sides = selected_sides(args)

    if args.interactive:
        if args.json_lines:
            json_lines_loop(args, peta_book, root_positions)
            return
        interactive_loop(args, peta_book, root_positions)
        return

    outputs = build_outputs(
        peta_book,
        root_positions,
        args.peta_eval_diff,
        args.max_ply,
        sides,
        verbose=True,
    )
    write_outputs(outputs, args.out_dir)


if __name__ == '__main__':
    main()
