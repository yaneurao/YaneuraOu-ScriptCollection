#!/usr/bin/env python3
"""Convert CSA game records to an HCPE teacher file.

This converter intentionally does not require engine eval comments in CSA
files.  It writes the played move as bestMove16, a constant eval value, and the
CSA game result to every position.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import stat
import sys
from typing import BinaryIO

import cshogi
from cshogi import CSA
import numpy as np

try:
    from .atomic_output import atomic_binary_output
except ImportError:
    from atomic_output import atomic_binary_output


COMMON_LIB_DIR = Path(__file__).resolve().parents[1] / "CommonLib"
sys.path.insert(0, str(COMMON_LIB_DIR))

from TeacherFormatLib import HCPE  # noqa: E402
from CsaSafety import iter_csa_statements, remove_pre_move_eval_comments  # noqa: E402


CSA_BLACK_RATE_RE = re.compile(r"^'black_rate\s*:\s*(.+)$", re.IGNORECASE)
CSA_WHITE_RATE_RE = re.compile(r"^'white_rate\s*:\s*(.+)$", re.IGNORECASE)
CSA_MOVE_RE = re.compile(r"^[+-][0-9]{4}[A-Z]{2}")
CSA_ENCODINGS = ("utf-8-sig", "utf-8", "cp932", "shift_jis")


@dataclass
class Stats:
    files: int = 0
    games: int = 0
    output_games: int = 0
    positions: int = 0
    skipped_endgame: int = 0
    skipped_moves: int = 0
    skipped_rating: int = 0
    skipped_missing_rating: int = 0
    skipped_duplicate: int = 0
    skipped_error: int = 0


def parse_optional_float(value: object) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in {"?", "-"}:
        return None
    text = text.split()[0].rstrip(",")
    try:
        number = float(text)
        return number if math.isfinite(number) else None
    except ValueError:
        return None


def parse_header_ratings(lines) -> list[tuple[float | None, float | None]]:
    """Read each game's rating comments, including multi-game CSA files."""
    results = []
    black_rating: float | None = None
    white_rating: float | None = None
    in_moves = False

    for raw_line in iter_csa_statements(lines):
        line = raw_line.strip()
        if line == "/":
            results.append((black_rating, white_rating))
            black_rating, white_rating = None, None
            in_moves = False
            continue
        if CSA_MOVE_RE.match(line):
            in_moves = True
        if in_moves:
            continue

        match = CSA_BLACK_RATE_RE.match(line)
        if match:
            black_rating = parse_optional_float(match.group(1))
            continue

        match = CSA_WHITE_RATE_RE.match(line)
        if match:
            white_rating = parse_optional_float(match.group(1))

    results.append((black_rating, white_rating))
    return results


def read_header_ratings(path: Path) -> list[tuple[float | None, float | None]]:
    return parse_header_ratings(read_csa_text(path).splitlines())


def get_game_ratings(kif: object, fallback: tuple[float | None, float | None]) -> tuple[float | None, float | None]:
    ratings = getattr(kif, "ratings", None)
    if ratings is not None and len(ratings) >= 2:
        black_rating = parse_optional_float(ratings[0])
        white_rating = parse_optional_float(ratings[1])
        if (
            black_rating is not None
            and white_rating is not None
            and (black_rating > 0 or white_rating > 0)
        ):
            return black_rating, white_rating

    return fallback


def collect_csa_files(input_path: Path, recursive: bool) -> list[Path]:
    if input_path.is_file():
        if input_path.suffix.lower() != ".csa":
            raise ValueError(f"input file must have .csa extension: {input_path}")
        return [input_path]

    if not input_path.is_dir():
        raise FileNotFoundError(f"input folder not found: {input_path}")

    def raise_scan_error(error: OSError) -> None:
        raise error

    def is_csa_file(path: Path) -> bool:
        if path.suffix.lower() != ".csa":
            return False
        try:
            return stat.S_ISREG(path.stat().st_mode)
        except FileNotFoundError:
            if path.is_symlink():
                return False  # A broken symbolic link is not an input file.
            raise

    if recursive:
        files = sorted(
            path for directory, _subdirs, names in os.walk(input_path, onerror=raise_scan_error)
            for name in names if is_csa_file(path := Path(directory) / name)
        )
    else:
        files = sorted(path for path in input_path.iterdir() if is_csa_file(path))
    if not files:
        raise FileNotFoundError(f"no .csa files found in: {input_path}")
    return files


def read_csa_text(path: Path) -> str:
    data = path.read_bytes()
    for encoding in CSA_ENCODINGS:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def parse_csa_games(path: Path, *, text: str | None = None) -> list[object]:
    if text is None:
        text = read_csa_text(path)
    normalized = "\n".join(iter_csa_statements(text.splitlines())) + "\n"
    return CSA.Parser.parse_str(remove_pre_move_eval_comments(normalized))


def duplicate_key(kif: object) -> str:
    moves = getattr(kif, "moves", [])
    sfen = getattr(kif, "sfen", cshogi.STARTING_SFEN)
    return sfen + " " + " ".join(cshogi.move_to_usi(move) for move in moves)


def write_game_hcpe(kif: object, output: BinaryIO, teacher_eval: int) -> int:
    moves = getattr(kif, "moves", [])
    if not moves:
        return 0

    board = cshogi.Board()
    board.set_sfen(getattr(kif, "sfen", cshogi.STARTING_SFEN))

    records = np.zeros(len(moves), dtype=HCPE)
    p = 0
    for move in moves:
        if move not in board.legal_moves:
            raise ValueError(f"illegal move: {cshogi.move_to_usi(move)}")

        record = records[p]
        board.to_hcp(record["hcp"])
        record["eval"] = teacher_eval
        record["bestMove16"] = cshogi.move16(move)
        record["gameResult"] = int(getattr(kif, "win", 0))
        p += 1
        board.push(move)

    records[:p].tofile(output)
    return p


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Convert CSA format game records to one HCPE file. "
            "The converter does not require eval comments."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("paths", nargs="*", help="optional positional input and output paths")
    parser.add_argument("--input", "-i", type=Path, help="input .csa file or folder")
    parser.add_argument("--output", "-o", type=Path, help="output .hcpe file")
    parser.add_argument(
        "--filter_rating", "--filter-rating",
        dest="filter_rating",
        type=float,
        default=0.0,
        help="only output games where both players have at least this rating; 0 disables the filter",
    )
    parser.add_argument(
        "--filter_moves", "--filter-moves", "--min-moves",
        dest="filter_moves",
        type=int,
        default=16,
        help="skip games with fewer moves than this value",
    )
    draw_group = parser.add_mutually_exclusive_group()
    draw_group.add_argument(
        "--no-draw",
        dest="include_draw",
        action="store_false",
        default=argparse.SUPPRESS,
        help="exclude senichite draw games; draw games are included by default",
    )
    draw_group.add_argument(
        "--out_draw",
        dest="include_draw",
        action="store_true",
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--out_maxmove", action="store_true", help="include jishogi/max-move games")
    parser.add_argument("--uniq", action="store_true", help="skip duplicated game move sequences")
    parser.add_argument(
        "--teacher-eval",
        type=int,
        default=0,
        help="constant eval value written to HCPE records",
    )
    parser.add_argument(
        "--no-recursive",
        action="store_true",
        help="do not scan input folders recursively",
    )
    parser.add_argument(
        "--progress-interval",
        type=int,
        default=1000,
        help="print progress every N input files; 0 disables progress",
    )
    args = parser.parse_args()

    paths = list(args.paths)
    if args.input is None and paths:
        args.input = Path(paths.pop(0))
    if args.output is None and paths:
        args.output = Path(paths.pop(0))
    if paths:
        parser.error(f"too many positional arguments: {' '.join(paths)}")
    if args.input is None:
        parser.error("--input/-i is required")
    if args.output is None:
        parser.error("--output/-o is required")
    if args.filter_moves < 0:
        parser.error("--filter_moves must be non-negative")
    if not math.isfinite(args.filter_rating) or args.filter_rating < 0:
        parser.error("--filter_rating must be finite and non-negative")
    if not -32768 <= args.teacher_eval <= 32767:
        parser.error("--teacher-eval must fit in a signed 16-bit integer")
    if args.progress_interval < 0:
        parser.error("--progress-interval must be non-negative")
    if not hasattr(args, "include_draw"):
        args.include_draw = True
    return args


def main() -> None:
    args = parse_args()

    csa_files = collect_csa_files(args.input, recursive=not args.no_recursive)
    if args.output.exists():
        output_stat = args.output.stat()
        for source in csa_files:
            source_stat = source.stat()
            if (output_stat.st_dev, output_stat.st_ino) == (source_stat.st_dev, source_stat.st_ino):
                raise ValueError(f"output must not be the same file as input CSA: {source}")
    args.output.parent.mkdir(parents=True, exist_ok=True)

    endgames = {"%TORYO", "%KACHI"}
    if args.include_draw:
        endgames.add("%SENNICHITE")
    if args.out_maxmove:
        endgames.update({"%JISHOGI", "%MAX_MOVES"})

    stats = Stats(files=len(csa_files))
    duplicates: set[str] = set()

    with atomic_binary_output(args.output) as output:
        for index, path in enumerate(csa_files, start=1):
            if args.progress_interval and (
                index == 1 or index == len(csa_files) or index % args.progress_interval == 0
            ):
                print(
                    f"processed {index}/{len(csa_files)} files, "
                    f"games={stats.output_games}, positions={stats.positions}",
                    file=sys.stderr,
                    flush=True,
                )

            try:
                text = read_csa_text(path)
                games = parse_csa_games(path, text=text)
            except OSError:
                # A missing or unreadable input would make the published output incomplete.
                raise
            except Exception as exc:  # noqa: BLE001
                stats.skipped_error += 1
                print(f"skip parse error: {path}: {exc}", file=sys.stderr)
                continue

            header_ratings = parse_header_ratings(text.splitlines()) if args.filter_rating > 0 else []
            for game_index, kif in enumerate(games):
                stats.games += 1

                if getattr(kif, "endgame", None) not in endgames:
                    stats.skipped_endgame += 1
                    continue

                if len(getattr(kif, "moves", [])) < args.filter_moves:
                    stats.skipped_moves += 1
                    continue

                if args.filter_rating > 0:
                    fallback = header_ratings[game_index] if game_index < len(header_ratings) else (None, None)
                    black_rating, white_rating = get_game_ratings(kif, fallback)
                    if black_rating is None or white_rating is None:
                        stats.skipped_missing_rating += 1
                        continue
                    if black_rating < args.filter_rating or white_rating < args.filter_rating:
                        stats.skipped_rating += 1
                        continue

                key = duplicate_key(kif) if args.uniq else None
                if key is not None:
                    if key in duplicates:
                        stats.skipped_duplicate += 1
                        continue

                try:
                    positions = write_game_hcpe(kif, output, args.teacher_eval)
                except OSError:
                    # A partial write can leave the output corrupt; never
                    # continue as if only this game's conversion failed.
                    raise
                except Exception as exc:  # noqa: BLE001
                    stats.skipped_error += 1
                    print(f"skip convert error: {path}: {exc}", file=sys.stderr)
                    continue

                if positions == 0:
                    stats.skipped_moves += 1
                    continue

                if key is not None:
                    duplicates.add(key)
                stats.output_games += 1
                stats.positions += positions

    print(f"files {stats.files}")
    print(f"games {stats.games}")
    print(f"output_games {stats.output_games}")
    print(f"positions {stats.positions}")
    print(f"skipped_endgame {stats.skipped_endgame}")
    print(f"skipped_moves {stats.skipped_moves}")
    print(f"skipped_rating {stats.skipped_rating}")
    print(f"skipped_missing_rating {stats.skipped_missing_rating}")
    print(f"skipped_duplicate {stats.skipped_duplicate}")
    print(f"skipped_error {stats.skipped_error}")


if __name__ == "__main__":
    main()
