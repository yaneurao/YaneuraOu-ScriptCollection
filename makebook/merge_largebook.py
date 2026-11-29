#!/usr/bin/env python3
"""Merge two large YaneuraOu book DB files without loading them fully."""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

from convert_db_to_ybb import (
    DEFAULT_CHUNK_BYTES,
    DEFAULT_MAX_OPEN_RUNS,
    convert_db_to_ybb,
)
from conversion_paths import require_unchanged_source, source_signature

COMMON_LIB_DIR = Path(__file__).resolve().parents[1] / "CommonLib"
if str(COMMON_LIB_DIR) not in sys.path:
    sys.path.insert(0, str(COMMON_LIB_DIR))
from YaneuraOuBookLib import (
    BookMove,
    cleanup_work_dir,
    is_ybb_path,
    read_yaneuraou_book_blocks,
    trim_number,
    write_yaneuraou_header,
    ybb_path_from_output,
)
from sort_largebook import DEFAULT_CHUNK_POSITIONS, atomic_db_output, tmp_root_from_arg, write_base_group


MERGE_SIDE_MODES = {"bw", "wb"}


def choose_moves(lhs: list[BookMove], rhs: list[BookMove]) -> list[BookMove]:
    if not lhs:
        return rhs
    if not rhs:
        return lhs
    if lhs[0].depth > rhs[0].depth:
        return lhs
    if lhs[0].depth < rhs[0].depth:
        return rhs
    if len(lhs) >= len(rhs):
        return lhs
    return rhs


def side_to_move(sfen: str) -> str:
    tokens = sfen.split()
    if tokens and tokens[0] == "sfen":
        tokens = tokens[1:]
    if len(tokens) < 2 or tokens[1] not in ("b", "w"):
        raise ValueError(f"invalid SFEN side to move: {sfen}")
    return tokens[1]


class BlockReader:
    def __init__(self, path: Path, side: str | None, signature: tuple[int, int, int, int] | None = None):
        self.path = path
        self._signature = signature
        if signature is not None:
            require_unchanged_source(path, signature)
        self._blocks = read_yaneuraou_book_blocks(str(path))
        self._side = side
        self._previous_sfen: str | None = None
        self.current: tuple[str, list[BookMove]] | None = None
        try:
            self.advance()
        except BaseException:
            self._blocks.close()
            raise

    def close(self) -> None:
        self._blocks.close()

    def advance(self) -> None:
        while True:
            try:
                self.current = next(self._blocks)
            except StopIteration:
                if self._signature is not None:
                    require_unchanged_source(self.path, self._signature)
                self.current = None
                return
            sfen = self.current[0]
            if self._previous_sfen is not None and sfen <= self._previous_sfen:
                raise ValueError(f"temporary book is not strictly sorted: {self.path}")
            self._previous_sfen = sfen
            if self._side is None or side_to_move(self.current[0]) == self._side:
                return


def run_sort_largebook(
    src: str,
    dst: Path,
    *,
    work_dir: Path,
    chunk_positions: int,
    max_open_runs: int,
    ignore_book_ply: bool,
) -> None:
    script = Path(__file__).resolve().parent / "sort_largebook.py"
    cmd = [
        sys.executable,
        str(script),
        src,
        str(dst),
        "--tmp-dir",
        str(work_dir),
        "--chunk-positions",
        str(chunk_positions),
        "--max-open-runs",
        str(max_open_runs),
        "--preserve-move-order",
    ]
    if ignore_book_ply:
        cmd.append("--ignore-book-ply")
    subprocess.run(cmd, check=True)


def merge_sorted_books(src1: Path, src2: Path, dst: str, mode: str,
                       signatures: tuple[tuple[int, int, int, int], tuple[int, int, int, int]] | None = None
                       ) -> tuple[int, int, int, int, int]:
    side1 = mode[0] if mode else None
    side2 = mode[1] if mode else None
    with ExitStack() as stack:
        reader1 = BlockReader(src1, side1, signatures[0] if signatures else None)
        stack.callback(reader1.close)
        reader2 = BlockReader(src2, side2, signatures[1] if signatures else None)
        stack.callback(reader2.close)
        return merge_open_readers(reader1, reader2, dst)


def merge_open_readers(reader1: BlockReader, reader2: BlockReader, dst: str) -> tuple[int, int, int, int, int]:
    same_nodes = 0
    different_nodes1 = 0
    different_nodes2 = 0
    positions = 0
    entries = 0
    current_base = None
    current_group: dict[str, list[BookMove]] = {}

    with open(dst, "w", encoding="utf-8", newline="\r\n") as out:
        write_yaneuraou_header(out)

        while reader1.current is not None or reader2.current is not None:
            if reader1.current is None:
                sfen, moves = reader2.current  # type: ignore[misc]
                different_nodes2 += 1
                reader2.advance()
            elif reader2.current is None:
                sfen, moves = reader1.current
                different_nodes1 += 1
                reader1.advance()
            else:
                sfen1, moves1 = reader1.current
                sfen2, moves2 = reader2.current
                if sfen1 < sfen2:
                    sfen, moves = sfen1, moves1
                    different_nodes1 += 1
                    reader1.advance()
                elif sfen2 < sfen1:
                    sfen, moves = sfen2, moves2
                    different_nodes2 += 1
                    reader2.advance()
                else:
                    sfen = sfen1
                    moves = choose_moves(moves1, moves2)
                    same_nodes += 1
                    reader1.advance()
                    reader2.advance()

            base = trim_number(sfen)
            if current_base is not None and base != current_base:
                group_positions, group_entries = write_base_group(out, current_group)
                positions += group_positions
                entries += group_entries
                current_group = {}
            current_base = base
            current_group[sfen] = moves

        if current_group:
            group_positions, group_entries = write_base_group(out, current_group)
            positions += group_positions
            entries += group_entries

    return same_nodes, different_nodes1, different_nodes2, positions, entries


def merge_largebook(
    src1: str,
    src2: str,
    dst: str,
    *,
    tmp_dir: str | None,
    chunk_positions: int,
    chunk_bytes: int,
    max_open_runs: int,
    ignore_book_ply: bool,
    keep_temp: bool,
    mode: str,
) -> None:
    if chunk_positions <= 0 or chunk_bytes <= 0:
        raise ValueError("chunk_positions and chunk_bytes must be positive")
    if max_open_runs < 2:
        raise ValueError("max_open_runs must be at least 2")
    tmp_root = tmp_root_from_arg(tmp_dir)
    work_dir = Path(tempfile.mkdtemp(prefix="merge_largebook-", dir=tmp_root))

    try:
        sorted1 = work_dir / "src1.sorted.db"
        sorted2 = work_dir / "src2.sorted.db"
        run_sort_largebook(
            src1,
            sorted1,
            work_dir=work_dir,
            chunk_positions=chunk_positions,
            max_open_runs=max_open_runs,
            ignore_book_ply=ignore_book_ply,
        )
        signature1 = source_signature(sorted1.stat())
        run_sort_largebook(
            src2,
            sorted2,
            work_dir=work_dir,
            chunk_positions=chunk_positions,
            max_open_runs=max_open_runs,
            ignore_book_ply=ignore_book_ply,
        )
        signatures = (signature1, source_signature(sorted2.stat()))
        if is_ybb_path(dst):
            output_db = str(work_dir / "merged.db")
            same_nodes, different_nodes1, different_nodes2, positions, entries = merge_sorted_books(
                sorted1, sorted2, output_db, mode, signatures
            )
            convert_db_to_ybb(
                Path(output_db),
                ybb_path_from_output(Path(dst)),
                work_dir,
                chunk_positions,
                chunk_bytes,
                max_open_runs,
                True,
            )
        else:
            with atomic_db_output(dst) as output_db:
                same_nodes, different_nodes1, different_nodes2, positions, entries = merge_sorted_books(
                    sorted1, sorted2, output_db, mode, signatures
                )
        if mode:
            print(f"mode      = {mode}")
        print(f"same nodes = {same_nodes} , different nodes =  {different_nodes1} + {different_nodes2}")
        print(f"positions = {positions}")
        print(f"entries   = {entries}")
        print(f"wrote     = {dst}")
        if keep_temp:
            print(f"temp      = {work_dir}")
    finally:
        if not keep_temp:
            cleanup_work_dir(work_dir, tmp_root, True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Merge two large YaneuraOu book DB files without loading them fully.",
        usage="%(prog)s [bw|wb] src1 src2 dst [options]",
    )
    parser.add_argument(
        "mode_or_src1",
        help="merge mode bw/wb, or first source YaneuraOu book DB",
    )
    parser.add_argument(
        "src1_or_src2",
        help="first source DB when mode is specified, otherwise second source DB",
    )
    parser.add_argument(
        "src2_or_dst",
        help="second source DB when mode is specified, otherwise destination DB",
    )
    parser.add_argument(
        "dst",
        nargs="?",
        help="destination YaneuraOu book DB when mode is specified",
    )
    parser.add_argument(
        "--tmp-dir",
        default=None,
        help="directory for temporary files; defaults to ./tmp",
    )
    parser.add_argument(
        "--chunk-positions",
        type=int,
        default=DEFAULT_CHUNK_POSITIONS,
        help=f"positions per sort run; default {DEFAULT_CHUNK_POSITIONS}",
    )
    parser.add_argument(
        "--chunk-bytes",
        type=int,
        default=DEFAULT_CHUNK_BYTES,
        help=f"bytes per ybb conversion run; default {DEFAULT_CHUNK_BYTES}",
    )
    parser.add_argument(
        "--max-open-runs",
        type=int,
        default=DEFAULT_MAX_OPEN_RUNS,
        help=f"max ybb conversion runs to open at once; default {DEFAULT_MAX_OPEN_RUNS}",
    )
    parser.add_argument(
        "--ignore-book-ply",
        action="store_true",
        help="ignore ply when reading source positions",
    )
    parser.add_argument(
        "--keep-temp",
        action="store_true",
        help="keep temporary files after successful or failed execution",
    )
    args = parser.parse_args()

    if args.chunk_positions <= 0:
        raise SystemExit("--chunk-positions must be positive")
    if args.chunk_bytes <= 0:
        raise SystemExit("--chunk-bytes must be positive")
    if args.max_open_runs < 2:
        raise SystemExit("--max-open-runs must be at least 2")

    if args.mode_or_src1 in MERGE_SIDE_MODES:
        if args.dst is None:
            parser.error("side merge usage: merge_largebook.py bw src1 src2 dst")
        mode = args.mode_or_src1
        src1 = args.src1_or_src2
        src2 = args.src2_or_dst
        dst = args.dst
    else:
        if args.dst is not None:
            parser.error("usage: merge_largebook.py src1 src2 dst")
        mode = ""
        src1 = args.mode_or_src1
        src2 = args.src1_or_src2
        dst = args.src2_or_dst

    merge_largebook(
        src1,
        src2,
        dst,
        tmp_dir=args.tmp_dir,
        chunk_positions=args.chunk_positions,
        chunk_bytes=args.chunk_bytes,
        max_open_runs=args.max_open_runs,
        ignore_book_ply=args.ignore_book_ply,
        keep_temp=args.keep_temp,
        mode=mode,
    )


if __name__ == "__main__":
    main()
