#!/usr/bin/env python3
"""Sort and normalize a large YaneuraOu book DB using temporary runs."""

from __future__ import annotations

import argparse
import heapq
import os
import sys
import tempfile
from dataclasses import dataclass
from contextlib import ExitStack, contextmanager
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
    insert_book_move,
    normalize_sfen,
    read_yaneuraou_book_blocks,
    sfen_ply,
    trim_number,
    write_yaneuraou_book_block,
    write_yaneuraou_header,
    ybb_path_from_output,
)


DEFAULT_CHUNK_POSITIONS = 500000


@contextmanager
def atomic_db_output(destination: str):
    """Publish a completed DB only after the writer has succeeded."""
    path = Path(destination)
    fd, name = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=path.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        yield str(temporary)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


@dataclass
class SortStats:
    positions: int = 0
    entries: int = 0
    runs: int = 0


def tmp_root_from_arg(tmp_dir: str | None) -> Path:
    root = Path(tmp_dir) if tmp_dir else Path.cwd() / "tmp"
    root.mkdir(parents=True, exist_ok=True)
    return root


def merge_move_lists(dst: list[BookMove], src: list[BookMove]) -> None:
    for move in src:
        insert_book_move(dst, move)


def flush_run(
    chunk: dict[str, list[BookMove]], run_path: Path, *, run_index: int,
    preserve_move_order: bool = False,
) -> tuple[Path, int, int]:
    normalized: dict[str, list[BookMove]] = {}
    for sfen, moves in chunk.items():
        normalized_sfen = normalize_sfen(sfen)
        dst_moves = normalized.setdefault(normalized_sfen, [])
        merge_move_lists(dst_moves, moves)

    records = sorted(normalized.items(), key=lambda item: item[0])

    entries = 0
    with open(run_path, "w", encoding="utf-8", newline="\r\n") as out:
        write_yaneuraou_header(out)
        for sfen, moves in records:
            entries += write_block(out, sfen, moves, preserve_move_order)

    print(
        f"run {run_index}: positions = {len(records)}, "
        f"entries = {entries}, wrote = {run_path}"
    )
    return run_path, len(records), entries


def make_sorted_runs(
    src: str, work_dir: Path, *, chunk_positions: int, ignore_book_ply: bool,
    preserve_move_order: bool = False,
    run_signatures: dict[Path, tuple[int, int, int, int]] | None = None,
) -> tuple[list[Path], SortStats]:
    chunk: dict[str, list[BookMove]] = {}
    runs: list[Path] = []
    stats = SortStats()
    input_path = Path(src)
    input_signature = source_signature(input_path.stat())

    def flush() -> None:
        if not chunk:
            return
        run_path = work_dir / f"run-{len(runs):06d}.db"
        # Keep first-seen move order until the final output; intermediate sorting
        # would change the stable order of moves that eventually compare equal.
        path, positions, entries = flush_run(chunk, run_path, run_index=len(runs),
                                             preserve_move_order=True)
        if run_signatures is not None:
            run_signatures[path] = source_signature(path.stat())
        runs.append(path)
        stats.positions += positions
        stats.entries += entries
        stats.runs += 1
        chunk.clear()

    for sfen, moves in read_yaneuraou_book_blocks(src, ignore_book_ply=ignore_book_ply):
        sfen = normalize_sfen(sfen)
        dst_moves = chunk.setdefault(sfen, [])
        merge_move_lists(dst_moves, moves)
        if len(chunk) >= chunk_positions:
            flush()

    require_unchanged_source(input_path, input_signature)
    flush()
    return runs, stats


class BlockStream:
    def __init__(self, path: Path, signature: tuple[int, int, int, int] | None = None):
        self.path = path
        self._signature = signature
        if signature is not None:
            require_unchanged_source(path, signature)
        self._blocks = read_yaneuraou_book_blocks(str(path))
        self._previous_sfen: str | None = None

    def next(self) -> tuple[str, list[BookMove]] | None:
        try:
            sfen, moves = next(self._blocks)
        except StopIteration:
            if self._signature is not None:
                require_unchanged_source(self.path, self._signature)
            return None
        if self._previous_sfen is not None and sfen <= self._previous_sfen:
            raise ValueError(f"temporary book is not strictly sorted: {self.path}")
        self._previous_sfen = sfen
        return sfen, moves

    def close(self) -> None:
        self._blocks.close()


def write_block(out, sfen: str, moves: list[BookMove], preserve_move_order: bool) -> int:
    if not preserve_move_order:
        return write_yaneuraou_book_block(out, sfen, moves)
    out.write(f"sfen {sfen}\n")
    for move in moves:
        out.write(f"{move.move} {move.ponder} {move.value} {move.depth} {move.move_count}\n")
    return len(moves)


def write_base_group(
    out,
    group: dict[str, list[BookMove]],
    preserve_move_order: bool = False,
) -> tuple[int, int]:
    nonempty = {sfen: moves for sfen, moves in group.items() if moves}
    if not nonempty:
        return 0, 0
    min_ply = min(sfen_ply(sfen) for sfen in nonempty)
    positions = 0
    entries = 0
    for sfen in sorted(nonempty):
        if sfen_ply(sfen) != min_ply:
            continue
        entries += write_block(out, sfen, nonempty[sfen], preserve_move_order)
        positions += 1
    return positions, entries


def merge_runs(runs: list[Path], dst: str, preserve_move_order: bool = False,
               run_signatures: dict[Path, tuple[int, int, int, int]] | None = None) -> tuple[int, int]:
    with ExitStack() as stack:
        streams = []
        for path in runs:
            stream = BlockStream(path, run_signatures.get(path) if run_signatures is not None else None)
            stack.callback(stream.close)
            streams.append(stream)
        return merge_open_streams(streams, dst, preserve_move_order)


def merge_open_streams(streams: list[BlockStream], dst: str,
                       preserve_move_order: bool = False) -> tuple[int, int]:
    heap: list[tuple[str, int, list[BookMove]]] = []

    for index, stream in enumerate(streams):
        block = stream.next()
        if block is not None:
            sfen, moves = block
            heapq.heappush(heap, (sfen, index, moves))

    positions = 0
    entries = 0
    current_base = ""
    current_group: dict[str, list[BookMove]] = {}

    with open(dst, "w", encoding="utf-8", newline="\r\n") as out:
        write_yaneuraou_header(out)

        while heap:
            sfen, index, moves = heapq.heappop(heap)
            base = trim_number(sfen)

            if current_base != "" and base != current_base:
                p, e = write_base_group(out, current_group, preserve_move_order)
                positions += p
                entries += e
                current_group = {}

            current_base = base
            dst_moves = current_group.setdefault(sfen, [])
            merge_move_lists(dst_moves, moves)

            block = streams[index].next()
            if block is not None:
                next_sfen, next_moves = block
                heapq.heappush(heap, (next_sfen, index, next_moves))

        if current_group:
            p, e = write_base_group(out, current_group, preserve_move_order)
            positions += p
            entries += e

    return positions, entries


def merge_runs_bounded(runs: list[Path], dst: str, work_dir: Path, max_open_runs: int,
                       preserve_move_order: bool = False,
                       run_signatures: dict[Path, tuple[int, int, int, int]] | None = None) -> tuple[int, int]:
    """Merge in passes so the number of simultaneously open runs is bounded."""
    if max_open_runs < 2:
        raise ValueError("max_open_runs must be at least 2")
    pass_number = 0
    while len(runs) > max_open_runs:
        next_runs = []
        for start in range(0, len(runs), max_open_runs):
            group = runs[start:start + max_open_runs]
            if len(group) == 1:
                next_runs.append(group[0])
                continue
            path = work_dir / f'merge-{pass_number:04d}-{len(next_runs):06d}.db'
            merge_runs(group, str(path), True, run_signatures)
            if run_signatures is not None:
                run_signatures[path] = source_signature(path.stat())
            next_runs.append(path)
        runs = next_runs
        pass_number += 1
    return merge_runs(runs, dst, preserve_move_order, run_signatures)


def sort_largebook(
    src: str,
    dst: str,
    *,
    tmp_dir: str | None,
    chunk_positions: int,
    chunk_bytes: int,
    max_open_runs: int,
    ignore_book_ply: bool,
    keep_temp: bool,
    preserve_move_order: bool = False,
) -> None:
    if chunk_positions <= 0 or chunk_bytes <= 0:
        raise ValueError("chunk_positions and chunk_bytes must be positive")
    if max_open_runs < 2:
        raise ValueError("max_open_runs must be at least 2")
    tmp_root = tmp_root_from_arg(tmp_dir)
    work_dir = Path(tempfile.mkdtemp(prefix="sort_largebook-", dir=tmp_root))

    try:
        run_signatures: dict[Path, tuple[int, int, int, int]] = {}
        runs, run_stats = make_sorted_runs(
            src, work_dir, chunk_positions=chunk_positions, ignore_book_ply=ignore_book_ply,
            preserve_move_order=preserve_move_order, run_signatures=run_signatures,
        )
        if is_ybb_path(dst):
            output_db = str(work_dir / "sorted.db")
            positions, entries = merge_runs_bounded(runs, output_db, work_dir, max_open_runs,
                                                    preserve_move_order, run_signatures)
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
                positions, entries = merge_runs_bounded(runs, output_db, work_dir, max_open_runs,
                                                        preserve_move_order, run_signatures)
        print(f"runs      = {run_stats.runs}")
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
        description="Sort and normalize a large YaneuraOu book DB using temporary runs."
    )
    parser.add_argument("src", help="source YaneuraOu book DB")
    parser.add_argument("dst", help="destination YaneuraOu book DB")
    parser.add_argument(
        "--tmp-dir",
        default=None,
        help="directory for temporary files; defaults to ./tmp",
    )
    parser.add_argument(
        "--chunk-positions",
        type=int,
        default=DEFAULT_CHUNK_POSITIONS,
        help=f"positions per temporary run; default {DEFAULT_CHUNK_POSITIONS}",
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
        help=f"max temporary runs to open at once; default {DEFAULT_MAX_OPEN_RUNS}",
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
    parser.add_argument("--preserve-move-order", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.chunk_positions <= 0:
        raise SystemExit("--chunk-positions must be positive")
    if args.chunk_bytes <= 0:
        raise SystemExit("--chunk-bytes must be positive")
    if args.max_open_runs < 2:
        raise SystemExit("--max-open-runs must be at least 2")

    sort_largebook(
        args.src,
        args.dst,
        tmp_dir=args.tmp_dir,
        chunk_positions=args.chunk_positions,
        chunk_bytes=args.chunk_bytes,
        max_open_runs=args.max_open_runs,
        ignore_book_ply=args.ignore_book_ply,
        keep_temp=args.keep_temp,
        preserve_move_order=args.preserve_move_order,
    )


if __name__ == "__main__":
    main()
