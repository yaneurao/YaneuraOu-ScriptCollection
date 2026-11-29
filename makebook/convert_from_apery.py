#!/usr/bin/env python3
"""Convert an Apery book to a YaneuraOu book DB."""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from collections import defaultdict
from pathlib import Path

import cshogi  # type: ignore
import numpy as np
from conversion_paths import require_unchanged_source, source_signature

COMMON_LIB_DIR = Path(__file__).resolve().parents[1] / "CommonLib"
if str(COMMON_LIB_DIR) not in sys.path:
    sys.path.insert(0, str(COMMON_LIB_DIR))
import YaneuraOuBookLib as BookLib


SQ_NB = 81
APERY_PROMOTE = 1 << 14

INT_TO_PIECE = {
    1: "P",
    2: "L",
    3: "N",
    4: "S",
    5: "B",
    6: "R",
    7: "G",
}


@dataclass
class BookMove:
    move: int
    ponder: int
    value: int
    depth: int
    move_count: int


def square_to_usi(sq: int) -> str:
    return f"{sq // 9 + 1}{chr(ord('a') + sq % 9)}"


def apery_move16_to_usi(move: int) -> str:
    move &= 0xFFFF
    if move == 0:
        return "none"

    to_sq = move & 0x7F
    from_sq = (move >> 7) & 0x7F
    promote = (move & APERY_PROMOTE) != 0

    if from_sq >= SQ_NB:
        piece = from_sq - SQ_NB + 1
        return f"{INT_TO_PIECE.get(piece, '')}*{square_to_usi(to_sq)}"

    suffix = "+" if promote else ""
    return f"{square_to_usi(from_sq)}{square_to_usi(to_sq)}{suffix}"


def sorted_book_moves(moves: list[BookMove]) -> list[BookMove]:
    return sorted(moves, key=lambda m: (-m.move_count, -m.value))


def insert_book_move(book: dict[str, list[BookMove]], sfen: str, new_move: BookMove) -> None:
    moves = book.setdefault(sfen, [])
    for i, old in enumerate(moves):
        if old.move == new_move.move:
            new_move.move_count += old.move_count
            moves[i] = new_move
            return
    moves.append(new_move)


def read_apery_entries(path: str) -> dict[int, list[BookMove]]:
    source = Path(path)
    info = source.stat()
    signature = source_signature(info)
    size = info.st_size
    record_size = np.dtype(cshogi.BookEntry).itemsize
    if size % record_size:
        raise ValueError(f"truncated Apery book: {path} ({size} bytes, record size {record_size})")
    with source.open('rb') as stream:
        require_unchanged_source(source, signature, stream)
        entries = np.fromfile(stream, dtype=cshogi.BookEntry)
        require_unchanged_source(source, signature, stream)
    by_key: dict[int, list[BookMove]] = defaultdict(list)
    for entry in entries:
        by_key[int(entry["key"])].append(
            BookMove(
                move=int(entry["fromToPro"]) & 0xFFFF,
                ponder=0,
                value=int(entry["score"]),
                depth=256,
                move_count=int(entry["count"]),
            )
        )
    return dict(by_key)


def board_move_from_move16(board: cshogi.Board, move16: int) -> int:
    return int(board.move_from_move16(move16 & 0xFFFF))


def is_legal_move16(board: cshogi.Board, move16: int) -> bool:
    move = board_move_from_move16(board, move16)
    return move != 0 and move in board.legal_moves


def convert_from_apery(src: str, dst: str, unreg_depth: int) -> None:
    if unreg_depth < 0:
        raise ValueError("unreg_depth must be nonnegative")
    source, destination = Path(src), Path(dst)
    if source.resolve() == destination.resolve() or (
        source.exists() and destination.exists() and os.path.samefile(source, destination)
    ):
        raise ValueError("source and destination must be different files")
    sys.setrecursionlimit(max(10000, sys.getrecursionlimit()))

    apery_book = read_apery_entries(src)
    book: dict[str, list[BookMove]] = {}
    seen: dict[str, int] = {}
    book_positions: dict[str, str] = {}
    collisions = 0

    def report() -> None:
        print(
            f"# seen positions = {len(seen)}, "
            f"size of converted book = {len(book)}, "
            f"# hash collisions detected = {collisions}"
        )

    def search(board: cshogi.Board, unreg_depth_current: int) -> None:
        nonlocal collisions

        sfen = board.sfen()
        sfen_for_key = BookLib.trim_number(sfen)
        ply = int(sfen.rsplit(' ', 1)[1])

        def visit() -> bool:
            old_ply = seen.get(sfen_for_key)
            if old_ply is not None and old_ply <= ply:
                return False
            seen[sfen_for_key] = ply
            if len(seen) % 100000 == 0:
                report()
            return True

        if unreg_depth == unreg_depth_current:
            if not visit():
                return

        entries = apery_book.get(int(board.book_key()), [])
        if not entries:
            if unreg_depth_current < 1:
                return
        else:
            if unreg_depth != unreg_depth_current:
                if not visit():
                    return

            if any(not is_legal_move16(board, entry.move) for entry in entries):
                collisions += 1
                return

        for move in sorted(board.legal_moves, key=cshogi.move_to_usi):
            board.push(move)
            search(board, unreg_depth_current - 1 if not entries else unreg_depth)
            board.pop()

        if not entries:
            return

        previous_sfen = book_positions.get(sfen_for_key)
        if previous_sfen is not None and previous_sfen != sfen:
            del book[previous_sfen]
        book_positions[sfen_for_key] = sfen
        for entry in entries:
            insert_book_move(
                book,
                sfen,
                BookMove(entry.move, 0, entry.value, 256, entry.move_count),
            )

        book[sfen] = sorted_book_moves(book[sfen])

    board = cshogi.Board()
    search(board, unreg_depth)
    report()

    # Fill ponder after traversal, including transpositions at different plies
    # and edges back to positions that were still being traversed.
    positions = {BookLib.trim_number(sfen): moves for sfen, moves in book.items()}
    for sfen, moves in book.items():
        board.set_sfen(sfen)
        for book_move in moves:
            board.push(board_move_from_move16(board, book_move.move))
            child_moves = positions.get(BookLib.trim_number(board.sfen()))
            if child_moves:
                book_move.ponder = child_moves[0].move
            board.pop()

    write_yaneuraou_book(book, dst)


def write_yaneuraou_book(book: dict[str, list[BookMove]], dst: str) -> None:
    converted: dict[str, list[BookLib.BookMove]] = {}
    for sfen, moves in book.items():
        converted[sfen] = [
            BookLib.BookMove(
                apery_move16_to_usi(move.move),
                apery_move16_to_usi(move.ponder),
                move.value,
                move.depth,
                move.move_count,
            )
            for move in moves
        ]
    BookLib.write_yaneuraou_book(converted, dst)
    print(f"wrote = {dst}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Convert an Apery book to a YaneuraOu book DB."
    )
    parser.add_argument("src", help="source Apery book")
    parser.add_argument("dst", help="destination YaneuraOu book DB")
    parser.add_argument(
        "--unreg-depth",
        type=int,
        default=1,
        help="depth to search below unregistered positions, matching YaneuraOu default",
    )
    args = parser.parse_args()
    if args.unreg_depth < 0:
        parser.error("--unreg-depth must be nonnegative")

    convert_from_apery(args.src, args.dst, args.unreg_depth)


if __name__ == "__main__":
    main()
