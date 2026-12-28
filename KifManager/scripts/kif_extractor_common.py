#!/usr/bin/env python3
from __future__ import annotations

import argparse
import contextlib
import gc
import html
import itertools
import io
import math
import os
import re
import shutil
import stat
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import BinaryIO, Iterable, Iterator, Sequence, TypeVar

import cshogi
from cshogi import CSA, KIF

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "CommonLib"))
from CsaSafety import iter_csa_statements, remove_pre_move_eval_comments


SUPPORTED_SUFFIXES = {".csa", ".csv", ".kif", ".kifu"}
ARCHIVE_SUFFIXES = {".zip", ".7z"}
CSA_MOVE_LINE_RE = re.compile(r"^([+-])\d{4}[A-Z]{2}(?:$|[,\s]|:P$)")
CSA_BLACK_NAME_RE = re.compile(r"^N\+(.*)$")
CSA_WHITE_NAME_RE = re.compile(r"^N-(.*)$")
CSA_BLACK_RATE_RE = re.compile(r"^'black_rate\s*:\s*(.+)$", re.IGNORECASE)
CSA_WHITE_RATE_RE = re.compile(r"^'white_rate\s*:\s*(.+)$", re.IGNORECASE)
# 盤面図の筋番号（９ ８ … １）は指し手ではない。
KIF_MOVE_LINE_RE = re.compile(r"^\s*(?![９9]\s+[８8]\s+[７7]\s+[６6]\s+[５5]\s+[４4]\s+[３3]\s+[２2]\s+[１1]\s*$)(\d+)\s")
KIF_VARIATION_RE = re.compile(r"^[ \t\u3000]*変化[：:][ \t\u3000]*(\d+)[ \t\u3000]*手[^\r\n]*$", re.MULTILINE)
SEPARATED_DATE_RE = re.compile(r"(20\d{2})[-_/](\d{1,2})[-_/](\d{1,2})")
SEPARATED_DATETIME_RE = re.compile(
    r"(20\d{2})[-_/](\d{1,2})[-_/](\d{1,2})[ T](\d{1,2}):(\d{1,2})(?::(\d{1,2}))?"
)
COMPACT_DATETIME_RE = re.compile(r"(?<!\d)(20\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?!\d)")
COMPACT_DATE_RE = re.compile(r"(?<!\d)(20\d{2})(\d{2})(\d{2})(?:\d{6})?(?!\d)")
INPUT_DATE_RE = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$")
INPUT_YEAR_RE = re.compile(r"^(\d{4})$")
PROGRESS_INTERVAL = 1000
WHITE_TO_MOVE_STARTING_SFEN = cshogi.STARTING_SFEN.replace(" b ", " w ", 1)
FLOODGATE14_RATING_URL_FORMAT = "https://wdoor.c.u-tokyo.ac.jp/shogi/x/rating/players-floodgate14-{date}.html"
FLOODGATE14_RATING_CACHE_DIR = Path("downloaded-kif/floodgate14-rating")
FLOODGATE14_RATING_USER_AGENT = "YaneuraOu-KifManager-Floodgate14-Rating/1.0"
ARCHIVE_WORKDIR_MARKER = ".kif-extractor-workdir"
FLOODGATE14_RATING_LINE_RE = re.compile(
    r"^(?P<name>\S+)\s+(?P<rating>\d+(?:\.\d+)?)\s+\d+\s+\d+\s+\d+(?:\.\d+)?(?:\s|$)"
)


class ParseError(Exception):
    pass


class Floodgate14RatingHtmlParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ratings: dict[str, float] = {}
        self.in_rating_table = False
        self.table_depth = 0
        self.current_row: list[str] | None = None
        self.current_cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_dict = {key.lower(): value or "" for key, value in attrs}
        if tag == "table":
            class_names = set(attrs_dict.get("class", "").split())
            if self.in_rating_table:
                self.table_depth += 1
            elif "player-rating" in class_names:
                self.in_rating_table = True
                self.table_depth = 1
            return

        if not self.in_rating_table:
            return
        if tag == "tr":
            self.current_row = []
        elif tag == "td":
            self.current_cell = []

    def handle_data(self, data: str) -> None:
        if self.current_cell is not None:
            self.current_cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if not self.in_rating_table:
            return

        if tag == "td" and self.current_cell is not None:
            if self.current_row is not None:
                self.current_row.append(" ".join(part.strip() for part in self.current_cell).strip())
            self.current_cell = None
            return

        if tag == "tr":
            self._flush_current_row()
            self.current_row = None
            self.current_cell = None
            return

        if tag == "table":
            self.table_depth -= 1
            if self.table_depth <= 0:
                self.in_rating_table = False
                self.current_row = None
                self.current_cell = None

    def _flush_current_row(self) -> None:
        if self.current_row is None or len(self.current_row) < 2:
            return
        name = self.current_row[0]
        rating = optional_float(self.current_row[1])
        if not name or rating is None:
            return
        self.ratings[normalize_player_name(name)] = rating


@dataclass(frozen=True)
class EvalRecord:
    side: int
    value: int


def log_progress(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


class CountProgress:
    def __init__(self, label: str, total: int, *, interval: int = PROGRESS_INTERVAL) -> None:
        self.label = label
        self.total = total
        self.interval = interval
        self.last_reported = 0

    def update(self, count: int, *, force: bool = False) -> None:
        if self.total <= 0:
            return
        if force and self.last_reported == count:
            return
        if force or count == self.total or count - self.last_reported >= self.interval:
            log_progress(f"{self.label} {count}/{self.total}")
            self.last_reported = count


@dataclass
class GameRecord:
    path: Path
    black: str
    white: str
    initial_sfen: str
    moves: list[str]
    black_rating: float | None = None
    white_rating: float | None = None
    eval_records: list[EvalRecord] = field(default_factory=list)
    game_date: date | None = None
    winner: int | None = None
    draw: bool = False
    date_from_csa_game: bool = False
    csa_game_datetime: datetime | None = None
    csa_event: str = ""


@dataclass
class CsaHeader:
    black: str = ""
    white: str = ""
    black_rating: float | None = None
    white_rating: float | None = None
    game_date: date | None = None
    game_datetime: datetime | None = None


@dataclass
class Stats:
    scanned: int = 0
    selected: int = 0
    skipped_year: int = 0
    skipped_date: int = 0
    skipped_finalist: int = 0
    skipped_name: int = 0
    skipped_rating: int = 0
    skipped_reversal: int = 0
    skipped_handicap: int = 0
    skipped_parse: int = 0
    skipped_duplicate: int = 0


@dataclass(frozen=True)
class PlayerFilters:
    both_patterns: Sequence[re.Pattern[str]] | None
    either_patterns: Sequence[re.Pattern[str]] | None


@dataclass(frozen=True)
class YearFilter:
    source_kind: str
    start_year: int | None = None
    end_year: int | None = None


@dataclass(frozen=True)
class DateFilter:
    source_kind: str
    start_date: date | None = None
    end_date: date | None = None
    start_datetime: datetime | None = None
    end_datetime: datetime | None = None


@contextlib.contextmanager
def open_kifu_bytes(path: Path) -> Iterator[BinaryIO]:
    """WCSC6のMacBinary形式では、128バイトのヘッダーに続くデータフォークだけを読む。"""
    with path.open("rb") as file:
        if path.suffix.lower() not in SUPPORTED_SUFFIXES or not file.peek(1).startswith(b"\0"):
            yield file
            return
        header = file.read(128)
        if not (len(header) == 128 and 1 <= header[1] <= 63 and header[65:69] == b"TEXT"
                and header[74] == header[82] == 0):
            file.seek(0)
            yield file
            return
        size = int.from_bytes(header[83:87], "big")
        if size > os.fstat(file.fileno()).st_size - 128:
            raise ParseError(f"truncated MacBinary data fork: {path}")
        data = file.read(size)
        if len(data) != size:
            raise OSError(f"short read of MacBinary data fork: {path}")
        with io.BytesIO(data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")) as body:
            yield body


def read_text(path: Path) -> str:
    with open_kifu_bytes(path) as file:
        data = file.read()
    for encoding in ("utf-8-sig", "cp932", "shift_jis"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            pass
    else:
        text = data.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def decode_http_body(data: bytes, content_type: str | None = None) -> str:
    encoding = "utf-8"
    if content_type:
        match = re.search(r"charset=([^\s;]+)", content_type, re.IGNORECASE)
        if match:
            encoding = match.group(1).strip("\"'")
    try:
        return data.decode(encoding)
    except (LookupError, UnicodeDecodeError):
        return data.decode("utf-8", errors="replace")


def floodgate14_rating_url(rating_date: date) -> str:
    return FLOODGATE14_RATING_URL_FORMAT.format(date=rating_date.strftime("%Y%m%d"))


def floodgate14_rating_cache_path(cache_dir: Path, rating_date: date) -> Path:
    return cache_dir / f"players-floodgate14-{rating_date.strftime('%Y%m%d')}.html"


def parse_floodgate14_rating_text(text: str) -> dict[str, float]:
    parser = Floodgate14RatingHtmlParser()
    parser.feed(text)
    parser.close()
    if parser.in_rating_table:
        raise RuntimeError("floodgate14 ratingの表が途中で切れています")
    if parser.ratings:
        return parser.ratings

    ratings: dict[str, float] = {}
    for raw_line in text.splitlines():
        line = html.unescape(re.sub(r"<[^>]+>", " ", raw_line)).strip()
        if not line or line.startswith("#") or line.lower().startswith("name "):
            continue
        match = FLOODGATE14_RATING_LINE_RE.match(line)
        if not match:
            continue
        rating = optional_float(match.group("rating"))
        if rating is not None:
            ratings[normalize_player_name(match.group("name"))] = rating
    return ratings


def fetch_floodgate14_rating_page(rating_date: date, *, timeout: float = 10.0) -> str:
    request = urllib.request.Request(
        floodgate14_rating_url(rating_date),
        headers={"User-Agent": FLOODGATE14_RATING_USER_AGENT},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return decode_http_body(response.read(), response.headers.get("Content-Type"))


def load_floodgate14_ratings(
    rating_date: date,
    *,
    cache_dir: Path = FLOODGATE14_RATING_CACHE_DIR,
    today: date | None = None,
    verbose: bool = False,
) -> dict[str, float]:
    today = today or date.today()
    cacheable = rating_date < today
    cache_path = floodgate14_rating_cache_path(cache_dir, rating_date)

    def parse_required(text: str, source: str) -> dict[str, float]:
        ratings = parse_floodgate14_rating_text(text)
        if not ratings:
            raise RuntimeError(f"floodgate14 ratingを読み取れません: {source}")
        return ratings

    if cacheable and cache_path.is_file():
        if verbose:
            log_progress(f"floodgate14 rating cache: {cache_path}")
        return parse_required(read_text(cache_path), str(cache_path))

    try:
        text = fetch_floodgate14_rating_page(rating_date)
    except (OSError, urllib.error.URLError) as exc:
        raise RuntimeError(f"floodgate14 rating取得失敗: {rating_date.isoformat()} {exc}") from exc

    ratings = parse_required(text, floodgate14_rating_url(rating_date))
    if cacheable:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(text, encoding="utf-8", newline="\n")
        if verbose:
            log_progress(f"floodgate14 rating saved: {cache_path}")
    elif verbose:
        log_progress(f"floodgate14 rating no-cache: {rating_date.isoformat()}")

    return ratings


def is_archive_workdir(path: Path) -> bool:
    return path.name.startswith("kif-extractor-archives-") and (path / ARCHIVE_WORKDIR_MARKER).is_file()


def input_entry_mode(path: Path) -> int | None:
    """Return the target's mode, ignoring only dangling symlinks."""
    try:
        return path.stat().st_mode
    except FileNotFoundError:
        if path.is_symlink():
            return None
        raise


def iter_kifu_files(
    root: Path,
    *,
    source_kind: str | None = None,
    date_filter: DateFilter | None = None,
    exclude_dirs: frozenset[Path] = frozenset(),
    _ancestors: frozenset[Path] = frozenset(),
    protected_output: Path | None = None,
) -> Iterable[Path]:
    # A failed scan must not be mistaken for an empty directory: callers
    # replace their output after scanning, so silently skipping loses data.
    resolved_root = root.resolve()
    if resolved_root in _ancestors:
        return
    ancestors = _ancestors | {resolved_root}
    children = list(root.iterdir())

    for path in children:
        mode = input_entry_mode(path)
        if mode is None:
            continue
        if stat.S_ISDIR(mode):
            if exclude_dirs and path.resolve() in exclude_dirs:
                continue
            if is_archive_workdir(path):
                continue
            # A dated folder can also contain a multi-game CSA with games
            # from other dates, so filtering must be done at file level.
            yield from iter_kifu_files(path, source_kind=source_kind, date_filter=date_filter,
                                       exclude_dirs=exclude_dirs, _ancestors=ancestors,
                                       protected_output=protected_output)
            continue

        if not stat.S_ISREG(mode) or path.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        if protected_output is not None and path.is_symlink() and os.path.samefile(path, protected_output):
            raise ValueError(f"output must not be a kifu or archive input: {protected_output}")
        if not path_may_pass_date_filter(path, date_filter):
            continue
        yield path


def iter_archive_files(root: Path, *, _ancestors: frozenset[Path] = frozenset()) -> Iterable[Path]:
    resolved_root = root.resolve()
    if resolved_root in _ancestors or is_archive_workdir(root):
        return
    ancestors = _ancestors | {resolved_root}
    for path in root.iterdir():
        mode = input_entry_mode(path)
        if mode is None:
            continue
        if stat.S_ISDIR(mode):
            yield from iter_archive_files(path, _ancestors=ancestors)
        elif stat.S_ISREG(mode) and path.suffix.lower() in ARCHIVE_SUFFIXES:
            yield path


def is_floodgate_daily_folder_name(name: str) -> bool:
    return bool(re.fullmatch(r"\d{8}", name))


def path_may_pass_date_filter(path: Path, date_filter: DateFilter | None) -> bool:
    if date_filter is None:
        return True

    game_datetime = infer_game_datetime_from_path(path)
    if game_datetime is not None:
        passes = date_filter_passes(game_datetime.date(), date_filter, game_datetime)
        return passes or (path.suffix.lower() in {".csa", ".csv"} and csa_has_multiple_games(path))

    game_date = infer_game_date_from_path(path)
    if game_date is None:
        return True
    # パスに日付しかない場合、翌日0時ちょうどかはCSAヘッダーで判定する。
    if (date_filter.end_datetime is not None and game_date == date_filter.end_datetime.date()
            and path.suffix.lower() in {".csa", ".csv"}):
        return True
    passes = date_filter_passes(game_date, date_filter)
    return passes or (path.suffix.lower() in {".csa", ".csv"} and csa_has_multiple_games(path))


def log_kifu_scan_sources(
    paths_by_root: Sequence[tuple[Path, Sequence[Path]]],
    *,
    source_kind: str | None,
) -> None:
    for root, paths in paths_by_root:
        log_progress(f"棋譜走査対象: {root} files={len(paths)}")
        if source_kind != "floodgate":
            continue

        daily_counts: dict[str, int] = {}
        for path in paths:
            try:
                relative = path.relative_to(root)
            except ValueError:
                continue
            if len(relative.parts) < 2:
                continue
            daily_folder = relative.parts[0]
            if is_floodgate_daily_folder_name(daily_folder):
                daily_counts[daily_folder] = daily_counts.get(daily_folder, 0) + 1

        for daily_folder, count in sorted(daily_counts.items()):
            log_progress(f"棋譜走査対象日別フォルダ: {root / daily_folder} files={count}")


def archive_parent_context(input_dir: Path) -> list[str]:
    """Keep ancestor names used to infer tournament, stage, or game date."""
    context: list[str] = []
    for part in input_dir.absolute().parts[:-1]:
        if not Path(part).name:
            continue
        lower = part.lower()
        if (infer_year_from_path(Path(part), "wcsc") is not None
                or infer_wcsc_stage(Path(part)) is not None
                or re.search(r"wdoor20\d{2}", lower)
                or infer_denryu_event_key(Path(part)) is not None
                or infer_denryu_stage_from_path(Path(part)) is not None
                or find_datetime_in_text(part) is not None or find_date_in_text(part) is not None):
            context.append(part)
    return context


def extraction_path(path: Path) -> Path:
    """Windowsでは親プロセスによるキャンセル後の再帰削除にも長いパスを使う。"""
    if os.name != "nt":
        return path
    absolute = os.path.abspath(path)
    if absolute.startswith("\\\\?\\"):
        return Path(absolute)
    if absolute.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + absolute[2:])
    return Path("\\\\?\\" + absolute)


@contextlib.contextmanager
def extracted_archive_roots(
    input_dir: Path,
    *,
    year_filter: YearFilter | None,
    verbose: bool,
    protected_output: Path | None = None,
) -> Iterable[list[Path]]:
    all_archives = list(iter_archive_files(input_dir))
    if protected_output is not None:
        for archive in all_archives:
            if archive.is_symlink() and os.path.samefile(archive, protected_output):
                raise ValueError(f"output must not be a kifu or archive input: {protected_output}")
    def archive_in_range(archive: Path) -> bool:
        if year_filter is None:
            return True
        if year_filter.source_kind == "floodgate":
            # 公式の年次アーカイブ名だけは対象年を示す。任意のzip等は
            # 異なる年の棋譜を含むことがあるので展開してから日付を調べる。
            match = re.fullmatch(r"wdoor(20\d{2})(?:-\d{8})?\.7z", archive.name, re.IGNORECASE)
            if not match:
                return True
            year = int(match.group(1))
            return ((year_filter.start_year is None or year >= year_filter.start_year)
                    and (year_filter.end_year is None or year <= year_filter.end_year))
        return (infer_year_from_path(archive, year_filter.source_kind) is None
                or year_filter_passes(archive, year_filter))

    archives = [archive for archive in all_archives if archive_in_range(archive)]
    if not archives:
        yield []
        return

    tmp_root = extraction_path(Path.cwd() / "tmp")
    tmp_root_exists = tmp_root.exists()
    tmp_root.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="kif-extractor-archives-", dir=tmp_root))
    (work_dir / ARCHIVE_WORKDIR_MARKER).touch()

    roots: list[Path] = []
    try:
        for index, archive in enumerate(archives):
            # Keep source directory names: tournament and date filters use them.
            relative = archive.relative_to(input_dir)
            destination = work_dir / f"{index:04d}"
            for part in archive_parent_context(input_dir):
                destination /= part
            destination = destination / input_dir.absolute().name / relative.parent / archive.stem
            destination.mkdir(parents=True, exist_ok=True)
            log_progress(f"解凍開始 {index + 1}/{len(archives)}: {archive}")
            extract_archive(archive, destination)
            log_progress(f"解凍完了 {index + 1}/{len(archives)}: {archive}")
            roots.append(destination)
            if verbose:
                print(f"extract archive: {archive} -> {destination}", file=sys.stderr)

        yield roots
    finally:
        remove_tree_with_retries(work_dir)
        if not tmp_root_exists:
            remove_empty_directory(tmp_root)


def remove_tree_with_retries(path: Path, *, attempts: int = 5, delay_seconds: float = 0.2) -> bool:
    for attempt in range(attempts):
        try:
            shutil.rmtree(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            gc.collect()
            if attempt + 1 < attempts:
                time.sleep(delay_seconds)
    return False


def remove_empty_directory(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.rmdir()


def extract_archive(archive: Path, destination: Path) -> None:
    suffix = archive.suffix.lower()
    if suffix == ".zip":
        with zipfile.ZipFile(archive) as z:
            safe_extract_zip(z, destination)
        return

    if suffix == ".7z":
        extract_7z_with_py7zr(archive, destination)
        return

    raise RuntimeError(f"unsupported archive suffix: {archive.suffix}")


def safe_extract_zip(archive: zipfile.ZipFile, destination: Path) -> None:
    members = [member for member in archive.infolist() if not member.is_dir()]
    validate_archive_member_paths((member.filename for member in members), destination, "zip")
    validate_unique_archive_member_paths((member.filename for member in members), destination, "zip")
    progress = CountProgress("解凍中", len(members))
    for index, member in enumerate(members, 1):
        target = destination / member.filename
        target.parent.mkdir(parents=True, exist_ok=True)
        with archive.open(member) as src, target.open("wb") as dst:
            shutil.copyfileobj(src, dst)
        progress.update(index)
    progress.update(len(members), force=True)


def extract_7z_with_py7zr(archive: Path, destination: Path) -> None:
    try:
        import py7zr
        from py7zr.callbacks import ExtractCallback
    except ImportError as exc:
        raise RuntimeError(
            ".7zを展開するには py7zr が必要です。"
            "KifManager/README.md の「必要なもの」を確認してください。"
        ) from exc

    try:
        with py7zr.SevenZipFile(archive, mode="r") as z:
            member_names = z.getnames()
            file_names = [info.filename for info in z.list() if getattr(info, "is_file", False)]
            validate_archive_member_paths(member_names, destination, "7z")
            validate_unique_archive_member_paths(file_names, destination, "7z")
            z.extractall(path=destination, callback=make_7z_progress_callback(ExtractCallback, file_names))
    except Exception as exc:
        raise RuntimeError(f".7zの展開に失敗しました: {archive}: {exc}") from exc


def make_7z_progress_callback(extract_callback_type: type, file_names: Sequence[str]) -> object:
    target_files = set(file_names)

    class SevenZipExtractProgress(extract_callback_type):  # type: ignore[misc, valid-type]
        def __init__(self) -> None:
            self.count = 0
            self.progress = CountProgress("解凍中", len(target_files))

        def report_start_preparation(self) -> None:
            pass

        def report_start(self, processing_file_path: str, processing_bytes: str) -> None:
            if processing_file_path not in target_files:
                return
            self.count += 1
            self.progress.update(self.count)

        def report_update(self, decompressed_bytes: str) -> None:
            pass

        def report_end(self, processing_file_path: str, wrote_bytes: str) -> None:
            pass

        def report_warning(self, message: str) -> None:
            log_progress(f"warning: {message}")

        def report_postprocess(self) -> None:
            self.progress.update(self.count, force=True)

    return SevenZipExtractProgress()


def validate_archive_member_paths(member_names: Iterable[str], destination: Path, archive_kind: str) -> None:
    destination_root = destination.resolve()
    for member_name in member_names:
        target = (destination / member_name).resolve()
        if destination_root != target and destination_root not in target.parents:
            raise RuntimeError(f"unsafe {archive_kind} member path: {member_name}")


def validate_unique_archive_member_paths(member_names: Iterable[str], destination: Path, archive_kind: str) -> None:
    targets: set[str] = set()
    for member_name in member_names:
        target = os.path.normcase(str((destination / member_name).resolve()))
        if target in targets:
            raise RuntimeError(f"duplicate {archive_kind} member path: {member_name}")
        targets.add(target)


def load_player_patterns(path: Path | None) -> list[re.Pattern[str]] | None:
    if path is None:
        return None

    text = read_text(path)
    patterns: list[re.Pattern[str]] = []
    for line_no, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            patterns.append(re.compile(line, re.IGNORECASE))
        except re.error as exc:
            raise SystemExit(f"invalid regex at {path}:{line_no}: {line!r}: {exc}") from exc
    return patterns


def player_matches(name: str, patterns: Sequence[re.Pattern[str]]) -> bool:
    return any(pattern.search(name) for pattern in patterns)


def player_filters_pass(black: str, white: str, player_filters: PlayerFilters) -> bool:
    conditions: list[bool] = []

    if player_filters.both_patterns is not None:
        conditions.append(
            player_matches(black, player_filters.both_patterns)
            and player_matches(white, player_filters.both_patterns)
        )

    if player_filters.either_patterns is not None:
        conditions.append(
            player_matches(black, player_filters.either_patterns)
            or player_matches(white, player_filters.either_patterns)
        )

    return not conditions or any(conditions)


def make_year_filter(
    source_kind: str | None,
    start_year: int | None,
    end_year: int | None,
) -> YearFilter | None:
    if start_year is None and end_year is None:
        return None
    if source_kind is None:
        return None
    if start_year is not None and end_year is not None and start_year > end_year:
        raise ValueError("開始年は終了年以下を指定してください。")
    return YearFilter(source_kind, start_year, end_year)


def make_date_filter(
    source_kind: str | None,
    start_date: date | str | None,
    end_date: date | str | None,
) -> DateFilter | None:
    parsed_start = parse_date_value(start_date, "開始日", year_only_month_day=(1, 1))
    parsed_end = parse_date_value(end_date, "終了日", year_only_month_day=(12, 31))
    if parsed_start is None and parsed_end is None:
        return None
    if source_kind != "floodgate":
        return None
    if parsed_start is not None and parsed_end is not None and parsed_start > parsed_end:
        raise ValueError("開始日は終了日以下を指定してください。")
    start_datetime = datetime.combine(parsed_start, datetime.min.time()) if parsed_start is not None else None
    end_datetime = (
        datetime.combine(parsed_end + timedelta(days=1), datetime.min.time()) if parsed_end is not None else None
    )
    return DateFilter(source_kind, parsed_start, parsed_end, start_datetime, end_datetime)


def parse_date_value(
    value: date | str | None,
    label: str,
    *,
    year_only_month_day: tuple[int, int] | None = None,
) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value

    text = value.strip()
    if not text:
        return None
    year_match = INPUT_YEAR_RE.fullmatch(text)
    if year_match is not None and year_only_month_day is not None:
        month, day = year_only_month_day
        parsed = make_date_from_parts(year_match.group(1), str(month), str(day))
        if parsed is None:
            raise ValueError(f"{label} に存在する日付を指定してください: {value}")
        return parsed

    match = INPUT_DATE_RE.fullmatch(text)
    if match is None:
        if year_only_month_day is None:
            raise ValueError(f"{label} は YYYY-MM-DD または YYYY/MM/DD 形式で指定してください(月日1桁可): {value}")
        raise ValueError(
            f"{label} は YYYY、YYYY-MM-DD または YYYY/MM/DD 形式で指定してください(月日1桁可): {value}"
        )
    parsed = make_date_from_parts(match.group(1), match.group(2), match.group(3))
    if parsed is None:
        raise ValueError(f"{label} に存在する日付を指定してください: {value}")
    return parsed


def make_effective_year_filter(
    source_kind: str | None,
    start_year: int | None,
    end_year: int | None,
    date_filter: DateFilter | None,
) -> YearFilter | None:
    if date_filter is None or source_kind != "floodgate":
        return make_year_filter(source_kind, start_year, end_year)

    if date_filter.start_date is not None:
        date_start_year = date_filter.start_date.year
        start_year = date_start_year if start_year is None else max(start_year, date_start_year)
    if date_filter.end_date is not None:
        date_end_year = date_filter.end_datetime.year if date_filter.end_datetime is not None else date_filter.end_date.year
        end_year = date_end_year if end_year is None else min(end_year, date_end_year)

    if start_year is not None and end_year is not None and start_year > end_year:
        raise ValueError("年条件と日付条件が矛盾しています。")
    return make_year_filter(source_kind, start_year, end_year)


def year_filter_passes(path: Path, year_filter: YearFilter) -> bool:
    year = infer_year_from_path(path, year_filter.source_kind)
    if year is None:
        # Floodgate CSA headers may contain the date even if the path does not.
        # Defer the decision until the individual game's date is available.
        return year_filter.source_kind == "floodgate"
    if ((year_filter.start_year is not None and year < year_filter.start_year)
            or (year_filter.end_year is not None and year > year_filter.end_year)):
        return (year_filter.source_kind == "floodgate" and path.suffix.lower() in {".csa", ".csv"}
                and path.is_file() and (infer_game_date_from_path(path) is None
                                        or csa_has_multiple_games(path)))
    return True


def game_year_filter_passes(path: Path, game_date: date | None, year_filter: YearFilter | None,
                            *, use_game_date: bool = False) -> bool:
    if year_filter is None or year_filter.source_kind != "floodgate":
        return True
    year = (game_date.year if use_game_date and game_date is not None
            else infer_year_from_path(path, year_filter.source_kind))
    if year is None and game_date is not None:
        year = game_date.year
    if year is None:
        return False
    return ((year_filter.start_year is None or year >= year_filter.start_year)
            and (year_filter.end_year is None or year <= year_filter.end_year))


def date_filter_passes(
    game_date: date | None,
    date_filter: DateFilter | None,
    game_datetime: datetime | None = None,
) -> bool:
    if date_filter is None:
        return True
    if game_datetime is not None:
        if date_filter.start_datetime is not None and game_datetime <= date_filter.start_datetime:
            return False
        if date_filter.end_datetime is not None and game_datetime > date_filter.end_datetime:
            return False
        return True
    if game_date is None:
        return False
    if date_filter.start_date is not None and game_date < date_filter.start_date:
        return False
    if date_filter.end_date is not None and game_date > date_filter.end_date:
        return False
    return True


def source_path_parts(path: Path) -> tuple[str, ...]:
    # 解凍先のランダム名や出力フォルダ名は大会名・予選/決勝・日付の根拠にしない。
    # 連番の後ろに archive_parent_context と入力側の相対パスが保存されている。
    parts = path.parts
    for index, part in enumerate(parts):
        if (part.startswith("kif-extractor-archives-") and index + 2 < len(parts)
                and re.fullmatch(r"[0-9]{4,}", parts[index + 1])):
            return parts[index + 2:]
    return parts


def infer_year_from_path(path: Path, source_kind: str) -> int | None:
    parts = [part.lower() for part in source_path_parts(path)]
    if source_kind == "floodgate":
        for index in range(len(parts) - 1, -1, -1):
            part = parts[index]
            timestamp = find_datetime_in_text(part)
            if timestamp is not None:
                return timestamp.year
            day = find_date_in_text(part)
            if day is not None:
                return day.year
            day = split_path_date(parts, index)
            if day is not None:
                return day.year
            match = re.search(r"wdoor(20\d{2})", part)
            if match:
                return int(match.group(1))
        # Dates may be split across directory components.
        game_date = infer_game_date_from_path(path)
        return game_date.year if game_date is not None else None

    if source_kind == "wcsc":
        event = infer_wcsc_event_key(path)
        if event == "wcso1":
            return 2020
        if event is not None:
            return wcsc_year_from_number(int(event[4:]))

    return None


def split_path_date(parts: Sequence[str], end_index: int) -> date | None:
    """Recognize a date spanning three complete path components."""
    if end_index < 2:
        return None
    match = SEPARATED_DATE_RE.fullmatch("/".join(parts[end_index - 2:end_index + 1]))
    if match is None:
        return None
    return make_date_from_parts(*match.groups())


def infer_game_time_from_path(path: Path) -> tuple[date | None, datetime | None]:
    # The closest component with a date describes the game more specifically
    # than a dated ancestor. Keep the date and time from the same component.
    parts = source_path_parts(path)
    for index in range(len(parts) - 1, -1, -1):
        part = parts[index]
        timestamp = find_datetime_in_text(part)
        if timestamp is not None:
            return timestamp.date(), timestamp
        day = find_date_in_text(part)
        if day is not None:
            return day, None
        day = split_path_date(parts, index)
        if day is not None:
            return day, None

    # Retain support for dates split across components, such as 2026/01/02.
    text = "/".join(parts)
    timestamp = find_datetime_in_text(text)
    if timestamp is not None:
        return timestamp.date(), timestamp
    return find_date_in_text(text), None


def infer_game_date_from_path(path: Path) -> date | None:
    return infer_game_time_from_path(path)[0]


def infer_game_datetime_from_path(path: Path) -> datetime | None:
    return infer_game_time_from_path(path)[1]


def find_datetime_in_text(text: str) -> datetime | None:
    # floodgateの対局日時は末尾。プレイヤー名に含まれる日時より優先する。
    if text.lower().endswith((".csa", ".csv")) and "+" in text:
        stamp = COMPACT_DATETIME_RE.fullmatch(text.rsplit("+", 1)[1][:-4])
        if stamp is not None:
            parsed = make_datetime_from_parts(*stamp.groups())
            if parsed is not None:
                return parsed

    for match in SEPARATED_DATETIME_RE.finditer(text):
        parsed = make_datetime_from_parts(
            match.group(1),
            match.group(2),
            match.group(3),
            match.group(4),
            match.group(5),
            match.group(6) or "0",
        )
        if parsed is not None:
            return parsed

    for match in COMPACT_DATETIME_RE.finditer(text):
        parsed = make_datetime_from_parts(
            match.group(1),
            match.group(2),
            match.group(3),
            match.group(4),
            match.group(5),
            match.group(6),
        )
        if parsed is not None:
            return parsed

    return None


def find_date_in_text(text: str) -> date | None:
    for match in SEPARATED_DATE_RE.finditer(text):
        parsed = make_date_from_parts(match.group(1), match.group(2), match.group(3))
        if parsed is not None:
            return parsed

    for match in COMPACT_DATE_RE.finditer(text):
        parsed = make_date_from_parts(match.group(1), match.group(2), match.group(3))
        if parsed is not None:
            return parsed

    return None


def make_datetime_from_parts(
    year_text: str,
    month_text: str,
    day_text: str,
    hour_text: str,
    minute_text: str,
    second_text: str,
) -> datetime | None:
    try:
        return datetime(
            int(year_text),
            int(month_text),
            int(day_text),
            int(hour_text),
            int(minute_text),
            int(second_text),
        )
    except ValueError:
        return None


def make_date_from_parts(year_text: str, month_text: str, day_text: str) -> date | None:
    try:
        return date(int(year_text), int(month_text), int(day_text))
    except ValueError:
        return None


def infer_wcsc_event_key(path: Path) -> str | None:
    for part in reversed(source_path_parts(path)):
        part = part.lower()
        if re.match(r"wcso1(?:$|[+_.-])", part):
            return "wcso1"
        # 第12～16回の配布フォルダには回数の代わりに西暦が使われている。
        if part == "csa2002":
            return "wcsc12"
        match = re.search(r"wcsc(\d+)", part)
        if match:
            number = int(match.group(1))
            if 2000 <= number <= 2099:
                number -= 1990
            return f"wcsc{number}"
    return None


def infer_wcsc_stage(path: Path) -> str | None:
    # 棋譜に近い情報を優先する。保存先が final でも U1 の棋譜は予選。
    for part in reversed(source_path_parts(path.with_suffix(""))):
        part = part.lower()
        if part in {"final", "finals", "honsen"}:
            return "F"
        if part in {"upper", "upper_division", "upper-division"}:
            return "U"
        if part in {"lower", "lower_division", "lower-division", "yosen"}:
            return "L"
        match = re.search(r"(?:^|[+_\-])([ful])\d+(?:$|[+_\-.])", part)
        if match:
            return match.group(1).upper()
    return None


def infer_denryu_event_key(path: Path) -> str | None:
    for part in (part.lower() for part in source_path_parts(path)):
        match = re.fullmatch(r"dr(\d+)_(?:production|prd)", part)
        if match:
            return f"dr{int(match.group(1))}_production"

    text = "/".join(part.lower() for part in source_path_parts(path))
    match = re.search(r"dr(\d+)(?:prd|prod)\+", text)
    if match:
        return f"dr{int(match.group(1))}_production"
    return None


def infer_denryu_stage_from_path(path: Path) -> str | None:
    text = "/".join(source_path_parts(path.with_suffix(""))).lower()

    if re.search(r"(?:^|[+_/\-])sr2pa(?:$|[+_/\-.])", text):
        return "F"
    if re.search(r"(?:^|[+_/\-])dr[23]prda(?:$|[+_/\-.\d])", text):
        return "F"
    if re.search(r"(?:^|[+_/\-])dr4a(?:$|[+_/\-.\d])", text):
        return "F"
    if re.search(r"(?:^|[+_/\-])dr5prda0(?:$|[+_/\-.\d])", text):
        return "F"
    if re.search(r"(?:^|[+_/\-])dr\d+prdf\d*(?:$|[+_/\-.\d])", text):
        return "F"
    return None


def infer_denryu_stage(path: Path) -> str | None:
    stage = infer_denryu_stage_from_path(path)
    if stage is not None:
        return stage
    if denryu_header_contains_final(path):
        return "F"
    return None


def denryu_final_event(event: str) -> bool:
    # 第2回の配布KIFでは【A級】にHTMLタグが混ざっている。
    title = re.sub(r"<[^>]*>", "", event)
    return bool(re.search(r"(?<!準)決勝(?!進出|出場|進級)|(?<![A-Za-zＡ-Ｚ])[AＡ]級", title))


def csa_event_title(lines: Iterable[str]) -> str:
    for line in lines:
        if line.startswith("$EVENT:"):
            return line.partition(":")[2].strip()
        if line.startswith(("%", "+", "-")):
            break
    return ""


def denryu_header_contains_final(path: Path) -> bool:
    with open_kifu_bytes(path) as file:
        if path.suffix.lower() in {".csa", ".csv"}:
            return any(denryu_final_event(csa_event_title(decode_lines(section)))
                       for section in iter_csa_sections(file))
        for line in decode_lines(file):
            if KIF_MOVE_LINE_RE.match(line) or line.startswith("手数----"):
                break
            match = re.match(r"^\s*\*?棋戦名?\s*[:：](.*)", line)
            if match and denryu_final_event(match.group(1)):
                return True
    return False


def collect_wcsc_finalist_names(
    input_roots: Sequence[Path],
    year_filter: YearFilter | None,
    *,
    verbose: bool,
    exclude_dirs: frozenset[Path] = frozenset(),
) -> dict[str, set[str]]:
    finalists_by_event: dict[str, set[str]] = {}
    for input_root in input_roots:
        for path in iter_kifu_files(input_root, exclude_dirs=exclude_dirs):
            if year_filter is not None and not year_filter_passes(path, year_filter):
                continue
            if infer_wcsc_stage(path) != "F":
                continue
            event_key = infer_wcsc_event_key(path)
            if event_key is None:
                continue

            try:
                parsed_games = parse_games(path, allow_non_startpos=True)
            except OSError:
                raise
            except Exception as exc:
                if verbose:
                    print(f"skip finalist parse: {path}: {exc}", file=sys.stderr)
                continue

            finalists = finalists_by_event.setdefault(event_key, set())
            for game in parsed_games:
                finalists.add(normalize_player_name(game.black))
                finalists.add(normalize_player_name(game.white))

    return finalists_by_event


def collect_denryu_finalist_names(
    input_roots: Sequence[Path],
    year_filter: YearFilter | None,
    *,
    verbose: bool,
    exclude_dirs: frozenset[Path] = frozenset(),
) -> dict[str, set[str]]:
    finalists_by_event: dict[str, set[str]] = {}
    for input_root in input_roots:
        for path in iter_kifu_files(input_root, exclude_dirs=exclude_dirs):
            if year_filter is not None and not year_filter_passes(path, year_filter):
                continue
            stage = infer_denryu_stage_from_path(path)
            use_csa_event = stage is None and path.suffix.lower() in {".csa", ".csv"}
            if stage is None and not denryu_header_contains_final(path):
                continue
            event_key = infer_denryu_event_key(path)
            if event_key is None:
                continue

            try:
                parsed_games = parse_games(path, allow_non_startpos=True)
            except OSError:
                raise
            except Exception as exc:
                if verbose:
                    print(f"skip finalist parse: {path}: {exc}", file=sys.stderr)
                continue

            finalists = finalists_by_event.setdefault(event_key, set())
            for game in parsed_games:
                if use_csa_event and not denryu_final_event(game.csa_event):
                    continue
                finalists.add(normalize_player_name(game.black))
                finalists.add(normalize_player_name(game.white))

    return finalists_by_event


def normalize_player_name(name: str) -> str:
    return name.strip().lower()


def wcsc_finalist_filter_passes(game: GameRecord, finalists_by_event: dict[str, set[str]]) -> bool:
    event_key = infer_wcsc_event_key(game.path)
    if event_key is None:
        return False
    finalists = finalists_by_event.get(event_key)
    if not finalists:
        return False

    black = normalize_player_name(game.black)
    white = normalize_player_name(game.white)
    return any(finalist and (finalist in black or finalist in white) for finalist in finalists)


def denryu_finalist_filter_passes(game: GameRecord, finalists_by_event: dict[str, set[str]]) -> bool:
    event_key = infer_denryu_event_key(game.path)
    if event_key is None:
        return False
    finalists = finalists_by_event.get(event_key)
    if not finalists:
        return False

    black = normalize_player_name(game.black)
    white = normalize_player_name(game.white)
    return any(finalist and (finalist in black or finalist in white) for finalist in finalists)


def wcsc_year_from_number(number: int) -> int | None:
    if number < 1:
        return None
    if number <= 5:
        return 1989 + number
    return 1990 + number


def rating_passes(game: GameRecord, min_rating: float | None) -> bool:
    if min_rating is None:
        return True
    if game.black_rating is None or game.white_rating is None:
        return False
    return game.black_rating >= min_rating and game.white_rating >= min_rating


def players_in_rating_set(game: GameRecord, players: set[str]) -> bool:
    return normalize_player_name(game.black) in players and normalize_player_name(game.white) in players


def losing_player_in_rating_set(game: GameRecord, players: set[str]) -> bool:
    if game.winner == cshogi.BLACK:
        loser = game.white
    elif game.winner == cshogi.WHITE:
        loser = game.black
    else:
        return False
    return normalize_player_name(loser) in players


def drawing_player_in_rating_set(game: GameRecord, players: set[str]) -> bool:
    if not game.draw:
        return False
    return normalize_player_name(game.black) in players or normalize_player_name(game.white) in players


def floodgate_rating_filter_passes(
    game: GameRecord,
    min_rating_players: set[str] | None,
    losing_player_rating_players: set[str] | None,
    drawing_player_rating_players: set[str] | None,
) -> bool:
    if min_rating_players is None and losing_player_rating_players is None and drawing_player_rating_players is None:
        return True
    if min_rating_players is not None and players_in_rating_set(game, min_rating_players):
        return True
    if losing_player_rating_players is not None and losing_player_in_rating_set(game, losing_player_rating_players):
        return True
    if drawing_player_rating_players is not None and drawing_player_in_rating_set(game, drawing_player_rating_players):
        return True
    return False


def reversal_passes(game: GameRecord, threshold: int | None) -> bool:
    if threshold is None:
        return True
    threshold = abs(threshold)

    seen_positive = {cshogi.BLACK: False, cshogi.WHITE: False}
    seen_negative = {cshogi.BLACK: False, cshogi.WHITE: False}

    for record in game.eval_records:
        if seen_positive[record.side] and record.value < 0:
            return True
        if seen_negative[record.side] and record.value > 0:
            return True

        if record.value >= threshold:
            seen_positive[record.side] = True
        elif record.value <= -threshold:
            seen_negative[record.side] = True

    return False


_Line = TypeVar("_Line", str, bytes)


def iter_csa_sections(lines: Iterable[_Line]) -> Iterable[Iterable[_Line]]:
    """Consume each section before advancing. Ignore empty or comment-only sections."""
    for separator, section in itertools.groupby(iter_csa_statements(lines),
                                                key=lambda line: line.strip() in ("/", b"/")):
        if separator:
            continue
        # Preserve rating comments before the first statement, without buffering moves.
        prefix = []
        for line in section:
            prefix.append(line)
            stripped = line.strip()
            if stripped and stripped[:1] not in ("'", b"'"):
                yield itertools.chain(prefix, section)
                break


def read_csa_header(
    path: Path,
    *,
    require_names: bool = True,
    require_ratings: bool = True,
    require_date: bool = True,
) -> CsaHeader:
    with open_kifu_bytes(path) as f:
        sections = iter_csa_sections(f)
        return scan_csa_header_lines(
            decode_lines(next(sections, ())),
            require_names=require_names,
            require_ratings=require_ratings,
            require_date=require_date,
        )


def iter_csa_headers(path: Path, *, require_date: bool = True) -> Iterable[CsaHeader]:
    """Read each game's header while skipping its move lines without decoding them."""
    with open_kifu_bytes(path) as file:
        for section in iter_csa_sections(file):
            yield scan_csa_header_lines(decode_lines(section), require_date=require_date)


def decode_lines(lines: Iterable[bytes]) -> Iterable[str]:
    for raw_line in iter_csa_statements(lines):
        for encoding in ("utf-8-sig", "utf-8", "cp932", "shift_jis"):
            try:
                yield raw_line.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            yield raw_line.decode("utf-8", errors="replace")


def csa_header_has_required_fields(
    header: CsaHeader,
    *,
    require_names: bool,
    require_ratings: bool,
    require_date: bool,
) -> bool:
    if require_names and (not header.black or not header.white):
        return False
    if require_ratings and (header.black_rating is None or header.white_rating is None):
        return False
    if require_date and header.game_date is None:
        return False
    return True


def scan_csa_header_lines(
    lines: Iterable[str],
    *,
    require_names: bool = True,
    require_ratings: bool = True,
    require_date: bool = True,
) -> CsaHeader:
    header = CsaHeader()
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if line == "/":
            break
        if match := CSA_BLACK_NAME_RE.match(line):
            header.black = match.group(1).strip()
            if csa_header_has_required_fields(
                header,
                require_names=require_names,
                require_ratings=require_ratings,
                require_date=require_date,
            ):
                break
            continue
        if match := CSA_WHITE_NAME_RE.match(line):
            header.white = match.group(1).strip()
            if csa_header_has_required_fields(
                header,
                require_names=require_names,
                require_ratings=require_ratings,
                require_date=require_date,
            ):
                break
            continue
        if match := CSA_BLACK_RATE_RE.match(line):
            header.black_rating = optional_float(match.group(1))
            if csa_header_has_required_fields(
                header,
                require_names=require_names,
                require_ratings=require_ratings,
                require_date=require_date,
            ):
                break
            continue
        if match := CSA_WHITE_RATE_RE.match(line):
            header.white_rating = optional_float(match.group(1))
            if csa_header_has_required_fields(
                header,
                require_names=require_names,
                require_ratings=require_ratings,
                require_date=require_date,
            ):
                break
            continue
        if header.game_date is None and re.match(r"^\$START_TIME\s*:", line, re.IGNORECASE):
            header.game_datetime = find_datetime_in_text(line)
            header.game_date = (header.game_datetime.date() if header.game_datetime is not None
                                else find_date_in_text(line))
        if csa_header_has_required_fields(
            header,
            require_names=require_names,
            require_ratings=require_ratings,
            require_date=require_date,
        ):
            break
        if line.startswith("%") or CSA_MOVE_LINE_RE.match(line):
            break
    return header


def should_skip_by_csa_header(
    path: Path,
    player_filters: PlayerFilters,
    date_filter: DateFilter | None,
    stats: Stats,
) -> bool:
    if path.suffix.lower() not in {".csa", ".csv"}:
        return False
    if (
        player_filters.both_patterns is None
        and player_filters.either_patterns is None
        and date_filter is None
    ):
        return False

    header = read_csa_header(
        path,
        require_names=(player_filters.both_patterns is not None or player_filters.either_patterns is not None),
        require_ratings=False,
        require_date=date_filter is not None,
    )
    if date_filter is not None:
        use_game_date = csa_header_date_is_authoritative(path, header, multiple_games=False)
        game_datetime = header.game_datetime if use_game_date else infer_game_datetime_from_path(path)
        game_date = header.game_date if use_game_date else (infer_game_date_from_path(path) or header.game_date)
        if not date_filter_passes(game_date, date_filter, game_datetime):
            if csa_has_multiple_games(path):
                return False
            stats.skipped_date += 1
            return True

    if header.black and header.white and not player_filters_pass(header.black, header.white, player_filters):
        if csa_has_multiple_games(path):
            return False
        stats.skipped_name += 1
        return True

    return False


def csa_has_multiple_games(path: Path) -> bool:
    with open_kifu_bytes(path) as file:
        return next(itertools.islice(iter_csa_sections(file), 1, 2), None) is not None


def csa_header_date_is_authoritative(path: Path, header: CsaHeader, *, multiple_games: bool) -> bool:
    if header.game_date is None:
        return False
    if multiple_games:
        return True
    day, timestamp = infer_game_time_from_path(path)
    # 1局ファイルではパスの日付を優先し、同日なら不足している時刻を補う。
    return day is None or (day == header.game_date and timestamp is None and header.game_datetime is not None)


def collect_high_rating_players_from_headers(
    paths: Sequence[Path],
    *,
    thresholds: Sequence[float],
    year_filter: YearFilter | None,
    date_filter: DateFilter | None,
    verbose: bool,
    use_floodgate14_rating: bool = False,
    floodgate14_rating_cache_dir: Path = FLOODGATE14_RATING_CACHE_DIR,
) -> dict[float, set[str]]:
    players_by_threshold = {threshold: set() for threshold in thresholds}
    if not thresholds:
        return players_by_threshold

    progress = CountProgress("rating集計中", len(paths))
    for index, path in enumerate(paths, start=1):
        progress.update(index)
        if path.suffix.lower() not in {".csa", ".csv"}:
            continue
        if year_filter is not None and not year_filter_passes(path, year_filter):
            continue

        try:
            headers = list(iter_csa_headers(path, require_date=date_filter is not None or year_filter is not None))
            for header in headers:
                use_game_date = csa_header_date_is_authoritative(path, header, multiple_games=len(headers) > 1)
                game_datetime = header.game_datetime if use_game_date else infer_game_datetime_from_path(path)
                game_date = header.game_date if use_game_date else (infer_game_date_from_path(path) or header.game_date)
                if not game_year_filter_passes(path, game_date, year_filter, use_game_date=use_game_date):
                    continue
                if not date_filter_passes(game_date, date_filter, game_datetime):
                    continue

                for name, rating in ((header.black, header.black_rating), (header.white, header.white_rating)):
                    if not name or rating is None:
                        continue
                    normalized_name = normalize_player_name(name)
                    for threshold in thresholds:
                        if rating >= threshold:
                            players_by_threshold[threshold].add(normalized_name)
        except OSError:
            raise
        except Exception as exc:
            if verbose:
                print(f"skip rating header: {path}: {exc}", file=sys.stderr)
            continue

    progress.update(len(paths), force=True)

    if use_floodgate14_rating:
        rating_date = date.today()
        log_progress(f"floodgate14 rating取得中: {rating_date.isoformat()}")
        added_by_threshold = {threshold: 0 for threshold in thresholds}
        seen_players_by_threshold = {threshold: set(players) for threshold, players in players_by_threshold.items()}
        ratings = load_floodgate14_ratings(
            rating_date,
            cache_dir=floodgate14_rating_cache_dir,
            today=rating_date,
            verbose=verbose,
        )
        for player, rating in ratings.items():
            for threshold in thresholds:
                if rating < threshold or player in seen_players_by_threshold[threshold]:
                    continue
                players_by_threshold[threshold].add(player)
                seen_players_by_threshold[threshold].add(player)
                added_by_threshold[threshold] += 1
        for threshold, count in added_by_threshold.items():
            if count:
                log_progress(f"floodgate14 rating追加: threshold={threshold:g} players={count}")

    return players_by_threshold


def parse_eval_from_comment(line: str) -> int | None:
    if ("**" not in line and "評価値" not in line
            and not re.search(r"score\s+cp\b", line, re.IGNORECASE)):
        return None

    for pattern in (
        r"評価値\s*[:：=]?\s*([-+]?\d+)(?![\w.])",
        r"score\s+cp\s+([-+]?\d+)(?![\w.])",
        r"\*\*\s*[:：=]?\s*([-+]?\d+)(?![\w.])",
    ):
        match = re.search(pattern, line, re.IGNORECASE)
        if match:
            return int(match.group(1))

    # A missing or non-integer score must not fall back to unrelated numbers
    # such as depth, nodes, or mate distance in the same comment.
    return None


def side_from_csa_move_line(line: str) -> int | None:
    match = CSA_MOVE_LINE_RE.match(line)
    if not match:
        return None
    return cshogi.BLACK if match.group(1) == "+" else cshogi.WHITE


def extract_csa_eval_records(path: Path) -> list[EvalRecord]:
    return extract_csa_eval_records_from_lines(read_text(path).splitlines())


def extract_csa_eval_records_from_lines(lines: Iterable[str]) -> list[EvalRecord]:
    records: list[EvalRecord] = []
    pending_eval: int | None = None
    last_side: int | None = None
    last_record: int | None = None

    for raw_line in iter_csa_statements(lines):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith('%') or line == '/':
            break

        side = side_from_csa_move_line(line)
        value = parse_eval_from_comment(line)
        if side is not None:
            last_side = side
            last_record = None
            score = value if value is not None else pending_eval
            if score is not None:
                records.append(EvalRecord(side, score))
                last_record = len(records) - 1
            pending_eval = None
            continue

        if value is not None:
            if last_side is None:
                pending_eval = value
            elif last_record is None:
                records.append(EvalRecord(last_side, value))
                last_record = len(records) - 1
            else:
                records[last_record] = EvalRecord(last_side, value)

    return records


def extract_kif_eval_records_with_ply(
    text: str, *, initial_side: int = cshogi.BLACK, first_move_number: int | None = None,
    last_move_number: int | None = None,
) -> list[tuple[int, EvalRecord]]:
    records: list[tuple[int, EvalRecord]] = []
    current_ply: int | None = None
    current_record: int | None = None

    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        move_match = KIF_MOVE_LINE_RE.match(line)
        if move_match:
            current_ply = int(move_match.group(1))
            current_record = None
            if last_move_number is not None and current_ply > last_move_number:
                break
            if first_move_number is None:
                first_move_number = current_ply
            value = parse_eval_from_comment(line)
            if value is not None:
                side = initial_side ^ ((current_ply - first_move_number) & 1)
                records.append((current_ply, EvalRecord(side, value)))
                current_record = len(records) - 1
            continue
        value = parse_eval_from_comment(line)
        if value is not None and current_ply is not None:
            side = initial_side ^ ((current_ply - first_move_number) & 1)
            record = (current_ply, EvalRecord(side, value))
            if current_record is None:
                records.append(record)
                current_record = len(records) - 1
            else:
                records[current_record] = record
    return records


def extract_kif_eval_records(path: Path) -> list[EvalRecord]:
    return [record for _, record in extract_kif_eval_records_with_ply(read_text(path))]


def extract_eval_records(path: Path) -> list[EvalRecord]:
    suffix = path.suffix.lower()
    if suffix in {".csa", ".csv"}:
        return extract_csa_eval_records(path)
    if suffix in {".kif", ".kifu"}:
        return extract_kif_eval_records(path)
    return []


_START_ROWS = [row.replace("*", " ") for row in cshogi.Board().csa_pos().splitlines()
               if row.startswith("P")]


def prepare_csa_section(lines: list[str]) -> list[str]:
    """旧式CSAを正規化し、ネイティブパーサーが異常終了し得る入力を除外する。"""
    normalized = []
    ended = has_position = has_move = turn_seen = False
    for raw in lines:
        line = raw.strip()
        if "\x00" in line:
            raise ParseError("NUL in CSA input")
        if line.startswith("%"):
            ended = True
        elif line.startswith(("PI", "P1", "P+", "P-")):
            has_position = True
        elif line.startswith("T"):
            # WCSC7の一部の破損棋譜は初手の前に消費時間が現れる。
            if not has_move:
                raise ParseError("time before first CSA move")
            raw = line
        elif line in ("+", "-"):
            turn_seen = True
        elif line.startswith(("+", "-")):
            # WCSC13 矢野将棋では駒打ちの移動元が 00 ではなく 0。
            if len(line) == 6 and re.fullmatch(r"[+-]0[1-9]{2}(?:FU|KY|KE|GI|KI|KA|HI)", line):
                raw = line = line[0] + "0" + line[1:]
            if not CSA_MOVE_LINE_RE.match(line):
                raise ParseError("invalid CSA move")
            if not has_position:
                raise ParseError("missing CSA initial position")
            if ended:
                raise ParseError("CSA move after game end")
            if not has_move and not turn_seen:
                positions = [item for item in normalized if item.startswith("P")]
                rows = [item.replace("*", " ") for item in positions if item not in ("P+", "P-")]
                if positions != ["PI"] and rows != _START_ROWS:
                    raise ParseError("missing CSA turn")
                normalized.append(line[0])
            has_move = True
        normalized.append(raw)

    if not has_move:
        return []
    # 永世名人の末尾の 0000OU は盤上の手ではない。勝敗は不明のままにする。
    last = len(normalized) - 1
    while last >= 0 and (not normalized[last].strip() or normalized[last].startswith(("'", "T"))):
        last -= 1
    if last >= 0 and normalized[last] in ("+0000OU", "-0000OU"):
        del normalized[last:]
    return normalized


def verify_legacy_csa_moves(lines: list[str], parsed) -> bool:
    """補正後は手番・駒種・手数も含めて、全手が元の記録と対応することを確認する。"""
    board = cshogi.Board(parsed.sfen)
    moves = iter(parsed.moves)
    for line in lines:
        line = line.strip()
        if not line.startswith(("+", "-")) or len(line) == 1:
            continue
        move = next(moves, None)
        if move is None or move not in board.legal_moves:
            return False
        if line.removesuffix(":P") != ("+" if board.turn == cshogi.BLACK else "-") + cshogi.move_to_csa(move):
            return False
        board.push(move)
    return next(moves, None) is None


def parse_csa(
    path: Path, *, include_eval_records: bool = False, allow_non_startpos: bool = False,
    require_names: bool = True,
) -> list[GameRecord]:
    text = read_text(path)
    # 終局行の後ろのNULパディングのみ許容し、ヘッダー・手順中のNULは拒否する。
    had_padding = "\x00" in text
    if had_padding:
        text = re.sub(r"(?m)^(%[+A-Z_-]+(?:,T[0-9]+)?(?:,'[^\n\x00]*)?\s*)\x00+\s*\Z", r"\1", text)
    sections = [list(section) for section in iter_csa_sections(text.splitlines())]
    records: list[GameRecord] = []
    skipped_error: ParseError | None = None
    for index, original_lines in enumerate(sections):
        try:
            game_lines = prepare_csa_section(original_lines)
        except ParseError as exc:
            skipped_error = skipped_error or ParseError(f"{exc} in game {index + 1}: {path}")
            continue
        if not game_lines:
            continue
        try:
            parsed, = CSA.Parser.parse_str(remove_pre_move_eval_comments("\n".join(game_lines) + "\n"))
        except (ValueError, IndexError) as exc:
            skipped_error = skipped_error or ParseError(f"invalid CSA game {index + 1}: {path}: {exc}")
            continue
        if (any(move == cshogi.MOVE_NONE for move in parsed.moves)
                or ((had_padding or game_lines != original_lines) and not verify_legacy_csa_moves(game_lines, parsed))):
            skipped_error = skipped_error or ParseError(f"invalid CSA move in game {index + 1}: {path}")
            continue
        moves = moves_to_usi(parsed.moves)
        if not moves:
            continue
        header = scan_csa_header_lines(game_lines)
        eval_records = extract_csa_eval_records_from_lines(game_lines) if include_eval_records else []
        date_from_csa_game = csa_header_date_is_authoritative(path, header, multiple_games=len(sections) > 1)
        game_date = header.game_date if date_from_csa_game else (infer_game_date_from_path(path) or header.game_date)
        try:
            names = read_names(parsed.names, path, required=require_names)
            if not allow_non_startpos:
                ensure_startpos(parsed.sfen)
        except ParseError as exc:
            skipped_error = skipped_error or exc
            continue
        ratings = list(getattr(parsed, "ratings", []) or [])
        records.append(
            GameRecord(
                path,
                names[0],
                names[1],
                parsed.sfen,
                moves,
                optional_float(ratings[0] if len(ratings) >= 1 else None) or header.black_rating,
                optional_float(ratings[1] if len(ratings) >= 2 else None) or header.white_rating,
                eval_records=eval_records,
                game_date=game_date,
                winner=csa_winner_from_game(parsed),
                draw=csa_is_draw(getattr(parsed, "endgame", None), getattr(parsed, "win", None)),
                date_from_csa_game=date_from_csa_game,
                csa_game_datetime=header.game_datetime if date_from_csa_game else None,
                csa_event=csa_event_title(game_lines),
            )
        )
    if not records:
        if skipped_error is not None:
            raise skipped_error
        raise ParseError("no moves found")
    return records


def normalize_amano_kif(text: str) -> str:
    """第6・7回の天野将棋の平手棋譜。左右2列の手順を手数順に並べる。"""
    if not re.match(r"\s*-+\s*天野将棋\s+棋譜ファイル\s*-+", text):
        return text
    rows = re.findall(r"^P (\d):([ 0-9,]+)$", text, re.MULTILINE)
    board = [[int(n) for n in row.rstrip(", ").split(",")] for _, row in rows]
    if [n for n, _ in rows] != list("123456789") or board != [
        [2, 3, 4, 5, 8, 5, 4, 3, 2], [0, 7, 0, 0, 0, 0, 0, 6, 0], [1] * 9,
        [0] * 9, [0] * 9, [0] * 9,
        [17] * 9, [0, 22, 0, 0, 0, 0, 0, 23, 0], [18, 19, 20, 21, 24, 21, 20, 19, 18],
    ] or set(re.findall(r"M([+-])(?: *0,){7} *$", text, re.MULTILINE)) != {"+", "-"}:
        raise ParseError("unsupported Amano initial position")

    result = []
    ply = 1
    move_re = re.compile(r"\s*(\d+)\s*([▲▽])((?:同|[１２３４５６７８９][一二三四五六七八九])"
                         r"(?:成[銀桂香]|[歩香桂銀金角飛玉馬龍と])[成打]?)"
                         r"\s*(\([1-9]{2}\))?\( *\d+/ *\d+\)")
    for line in text.splitlines():
        if match := re.fullmatch(r"\s*([先後])\s*手\s*[:：]?\s*(.+)", line):
            if "持 駒" not in line:
                result.append(f"{match[1]}手：{match[2].strip()}")
            continue
        if not re.match(r"\s*\d", line):
            if ply > 1 and line.strip() and not line.strip().startswith(("まで", "以上", "にて", "\x1a")):
                raise ParseError(f"unexpected line in Amano KIF: {line}")
            continue
        while line.strip():
            m = move_re.match(line)
            if not m or int(m[1]) != ply or m[2] != ("▲" if ply % 2 else "▽"):
                raise ParseError(f"invalid Amano move {ply}: {line}")
            if m[3].endswith("打") == bool(m[4]) or (ply == 1 and m[3].startswith("同")):
                raise ParseError(f"invalid Amano move source: {line}")
            notation = m[3].replace("同", "同　") + (m[4] or "")
            result.append(f"{ply} {notation}")
            line = line[m.end():]
            ply += 1
    return "\n".join(result)


def number_legacy_kif_moves(text: str) -> str:
    """WCSC7の丸山将棋形式。1行1手で、手数の代わりに先後記号が付く。"""
    if "▲" not in text:
        return text
    lines = text.splitlines()
    if any(KIF_MOVE_LINE_RE.match(line) for line in lines):
        return text
    previous = None
    ply = 0
    for index, line in enumerate(lines):
        line = line.strip()
        if not line.startswith(("▲", "△")):
            if ply and line and not line.startswith(("*", "#")):
                raise ParseError(f"unexpected line in unnumbered KIF: {line}")
            continue
        ply += 1
        if line[0] != ("▲" if ply % 2 else "△"):
            raise ParseError(f"unexpected side in unnumbered KIF: {line}")
        notation = line[1:].strip().split(maxsplit=1)
        if not notation or (len(notation) == 2 and not re.fullmatch(r"\([0-9:]+/[0-9:]+\)", notation[1])):
            raise ParseError(f"invalid unnumbered KIF move: {line}")
        move = notation[0]
        if move != "投了":
            match = re.fullmatch(r"([１２３４５６７８９][一二三四五六七八九])(同?)(成?[歩香桂銀金角飛玉王と馬龍竜])"
                                 r"[左右寄引行上直]?(打|(?:不成|成)?\([1-9]{2}\))", move)
            if not match or (match[2] and match[1] != previous):
                raise ParseError(f"invalid unnumbered KIF move: {line}")
            previous = match[1]
            move = match[1] + match[3] + match[4]
        lines[index] = f"{ply} {move}"
    return "\n".join(lines) if ply else text


def parse_kif(
    path: Path, *, include_eval_records: bool = False, allow_non_startpos: bool = False,
    require_names: bool = True,
) -> list[GameRecord]:
    text = number_legacy_kif_moves(normalize_amano_kif(read_text(path)))
    headers = list(KIF_VARIATION_RE.finditer(text))
    mainline_text = text[:headers[0].start()] if headers else text
    parsed, initial_sfen, raw_moves = parse_kif_text(mainline_text)
    names = read_names(parsed.names, path, required=require_names)
    if not allow_non_startpos:
        ensure_startpos(initial_sfen)
    if not raw_moves:
        raise ParseError("no moves found")

    first_move = next(KIF_MOVE_LINE_RE.match(line) for line in mainline_text.splitlines()
                      if KIF_MOVE_LINE_RE.match(line))
    first_move_number = int(first_move.group(1))
    initial_side = cshogi.Board(initial_sfen).turn
    main_evals = (extract_kif_eval_records_with_ply(
        mainline_text, initial_side=initial_side, first_move_number=first_move_number,
        last_move_number=first_move_number + len(raw_moves) - 1)
        if include_eval_records else [])
    lines: list[tuple[list[int], list[tuple[int, EvalRecord]]]] = [(list(raw_moves), main_evals)]
    # 開始手数に届き、変化の手順を辿れる最も近い親を選ぶ。
    branch_stack = [(0, list(raw_moves), main_evals)]
    for index, header in enumerate(headers):
        start_ply = int(header.group(1))
        if start_ply < 1:
            raise ParseError(f"invalid KIF variation move number: {start_ply}")
        end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
        variation = text[header.end():end]
        first_move = next((KIF_MOVE_LINE_RE.match(line) for line in variation.splitlines()
                           if KIF_MOVE_LINE_RE.match(line)), None)
        if first_move is None or int(first_move.group(1)) != start_ply:
            raise ParseError(f"KIF variation has no move at {start_ply}")
        prefix_count = start_ply - first_move_number
        while len(branch_stack) > 1 and (
                branch_stack[-1][0] >= start_ply or len(branch_stack[-1][1]) < prefix_count):
            branch_stack.pop()
        first_error: ParseError | None = None
        while True:
            _, parent_moves, parent_evals = branch_stack[-1]
            if prefix_count < 0 or len(parent_moves) < prefix_count:
                raise ParseError(f"missing parent for KIF variation at {start_ply}")
            prefix = parent_moves[:prefix_count]
            try:
                continuation = parse_kif_moves_with_board(variation, initial_sfen, prefix=prefix)
                if not continuation:
                    raise ParseError(f"KIF variation has no moves at {start_ply}")
                break
            except ParseError as exc:
                if first_error is None:
                    first_error = exc
                if len(branch_stack) == 1:
                    raise first_error
                branch_stack.pop()
        branch_evals = ([item for item in parent_evals if item[0] < start_ply]
                        + extract_kif_eval_records_with_ply(
                            variation, initial_side=initial_side, first_move_number=first_move_number,
                            last_move_number=start_ply + len(continuation) - 1)) if include_eval_records else []
        branch_moves = prefix + continuation
        lines.append((branch_moves, branch_evals))
        branch_stack.append((start_ply, branch_moves, branch_evals))


    return [
        GameRecord(path, names[0], names[1], initial_sfen, moves_to_usi(moves),
                   eval_records=[record for _, record in evals],
                   game_date=infer_game_date_from_path(path))
        for moves, evals in lines
    ]



def parse_kif_text(text: str) -> tuple[object, str, Sequence[int]]:
    # KIFの「変化」は本譜の続きではないため、本譜だけを解析する。
    mainline_text = KIF_VARIATION_RE.split(text, maxsplit=1)[0]
    normalized_text = normalize_kif_text(mainline_text)
    try:
        parsed = KIF.Parser.parse_str(normalized_text)
        return parsed, parsed.sfen, parse_kif_moves_with_board(normalized_text, parsed.sfen)
    except Exception:
        if not has_kif_handicap_label(text, "その他"):
            raise

    fallback_text = replace_kif_handicap_label(normalized_text, "平手")
    parsed = KIF.Parser.parse_str(fallback_text)
    candidate_sfens = [parsed.sfen]
    if parsed.sfen == cshogi.STARTING_SFEN:
        candidate_sfens.append(WHITE_TO_MOVE_STARTING_SFEN)

    for sfen in candidate_sfens:
        try:
            moves = parse_kif_moves_with_board(fallback_text, sfen)
        except ParseError:
            continue
        return parsed, sfen, moves

    raise ParseError('Cannot normalize handycap type "other"')


def normalize_kif_text(text: str) -> str:
    return normalize_kif_move_notation(normalize_kif_handicap_label(text))


def normalize_kif_handicap_label(text: str) -> str:
    return text.replace("手合割：平手x", "手合割：平手")


def normalize_kif_move_notation(text: str) -> str:
    return text.replace("成らず", "").replace("不成り", "").replace("不成", "")


def has_kif_handicap_label(text: str, label: str) -> bool:
    return f"手合割：{label}" in text


def replace_kif_handicap_label(text: str, label: str) -> str:
    return re.sub(r"^手合割：.*$", f"手合割：{label}", text, count=1, flags=re.MULTILINE)


def parse_kif_moves_with_board(text: str, sfen: str, *, prefix: Sequence[int] = ()) -> list[int]:
    board = cshogi.Board(sfen)
    for move in prefix:
        board.push(move)
    moves: list[int] = []
    previous_move_number: int | None = None
    ended = False
    for line in normalize_kif_move_notation(text).splitlines():
        match = KIF_MOVE_LINE_RE.match(line)
        if not match:
            continue
        if ended:
            raise ParseError(f"KIF move after game end: {line}")
        move_number = int(match.group(1))
        if previous_move_number is not None and move_number != previous_move_number + 1:
            raise ParseError(f"non-consecutive KIF move number: expected {previous_move_number + 1}, got {move_number}")
        previous_move_number = move_number

        try:
            move, result, comment = KIF.Parser.parse_move_str(line.strip(), board)
        except Exception as exc:
            raise ParseError(f"cannot parse move line: {line}") from exc

        if move is None:
            if result is not None or comment is not None:
                ended = True
                continue
            raise ParseError(f"cannot parse move line: {line}")

        try:
            legal_move = board.move_from_usi(cshogi.move_to_usi(move))
        except Exception as exc:
            raise ParseError(f"cannot convert move line: {line}") from exc
        if legal_move not in board.legal_moves:
            raise ParseError(f"illegal move line: {line}")
        moves.append(legal_move)
        board.push(legal_move)

    return moves


def read_names(names: Sequence[str | None], path: Path, *, required: bool = True) -> tuple[str, str]:
    if len(names) < 2 or not names[0] or not names[1]:
        if required:
            raise ParseError(f"missing player name: {path}")
        return (str(names[0] or "") if names else "",
                str(names[1] or "") if len(names) > 1 else "")
    return str(names[0]), str(names[1])


def ensure_startpos(sfen: str) -> None:
    if sfen != cshogi.STARTING_SFEN:
        raise ParseError(f"unsupported initial position: {sfen}")


def initial_piece_count(sfen: str) -> int:
    board = cshogi.Board(sfen)
    board_pieces = sum(1 for piece in board.pieces if piece)
    hand_pieces = sum(sum(hand) for hand in board.pieces_in_hand)
    return board_pieces + hand_pieces


def is_handicap_game(game: GameRecord) -> bool:
    return game.initial_sfen != cshogi.STARTING_SFEN and initial_piece_count(game.initial_sfen) < 40


def moves_to_usi(moves: Sequence[int]) -> list[str]:
    return [cshogi.move_to_usi(move) for move in moves]


def optional_float(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        candidates = [text]
        if ":" in text:
            candidates.append(text.rsplit(":", 1)[1].strip())
        for candidate in candidates:
            try:
                parsed = float(candidate)
                if math.isfinite(parsed):
                    return parsed
            except (TypeError, ValueError, OverflowError):
                pass
        return None
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError, OverflowError):
        return None


def csa_winner_side(value: object) -> int | None:
    if value == cshogi.BLACK_WIN:
        return cshogi.BLACK
    if value == cshogi.WHITE_WIN:
        return cshogi.WHITE
    return None


def csa_winner_from_game(parsed: object) -> int | None:
    winner = csa_winner_side(getattr(parsed, "win", None))
    if winner is not None or getattr(parsed, "endgame", None) != "%TSUMI":
        return winner
    board = cshogi.Board(parsed.sfen)
    for move in parsed.moves:
        board.push(move)
    if board.is_check() and not any(board.legal_moves):
        return cshogi.WHITE if board.turn == cshogi.BLACK else cshogi.BLACK
    return None


def csa_is_draw(endgame: object, win: object) -> bool:
    return win == cshogi.DRAW and endgame in {"%SENNICHITE", "%JISHOGI", "%HIKIWAKE"}


def parse_games(
    path: Path, *, include_eval_records: bool = False, allow_non_startpos: bool = False,
    require_names: bool = True,
) -> list[GameRecord]:
    suffix = path.suffix.lower()
    if suffix in {".kif", ".kifu"}:
        return parse_kif(
            path,
            include_eval_records=include_eval_records,
            allow_non_startpos=allow_non_startpos,
            require_names=require_names,
        )
    if suffix in {".csa", ".csv"}:
        return parse_csa(
            path,
            include_eval_records=include_eval_records,
            allow_non_startpos=allow_non_startpos,
            require_names=require_names,
        )
    raise ParseError(f"unsupported suffix: {path.suffix}")


def collect_games_from_roots(
    input_roots: Sequence[Path],
    player_filters: PlayerFilters,
    min_rating: float | None,
    *,
    source_kind: str | None,
    year_filter: YearFilter | None,
    date_filter: DateFilter | None,
    wcsc_finalists_only: bool,
    reversal_threshold: int | None,
    exclude_handicap: bool,
    allow_non_startpos: bool,
    require_rating: bool,
    losing_player_min_rating: float | None,
    drawing_player_min_rating: float | None,
    use_floodgate14_rating: bool,
    log_target_files: bool,
    verbose: bool,
    exclude_dirs: frozenset[Path] = frozenset(),
    protected_output: Path | None = None,
) -> tuple[list[GameRecord], Stats]:
    stats = Stats()
    games: list[GameRecord] = []
    logged_target_files: set[Path] = set()
    finalists_by_event: dict[str, set[str]] = {}
    if wcsc_finalists_only and source_kind == "wcsc":
        finalists_by_event = collect_wcsc_finalist_names(input_roots, year_filter, verbose=verbose, exclude_dirs=exclude_dirs)
    elif wcsc_finalists_only and source_kind == "denryu":
        finalists_by_event = collect_denryu_finalist_names(input_roots, year_filter, verbose=verbose, exclude_dirs=exclude_dirs)

    paths_by_root = [
        (
            input_root,
            list(iter_kifu_files(input_root, source_kind=source_kind, date_filter=date_filter,
                                 exclude_dirs=exclude_dirs, protected_output=protected_output)),
        )
        for input_root in input_roots
    ]
    log_kifu_scan_sources(paths_by_root, source_kind=source_kind)
    paths = [path for _input_root, root_paths in paths_by_root for path in root_paths]
    parse_progress = CountProgress("解析中", len(paths))
    effective_min_rating = min_rating if require_rating else None
    rating_thresholds: list[float] = []
    if source_kind == "floodgate":
        rating_thresholds = list(
            dict.fromkeys(
                threshold
                for threshold in (effective_min_rating, losing_player_min_rating, drawing_player_min_rating)
                if threshold is not None
            )
        )
    rating_players_by_threshold = collect_high_rating_players_from_headers(
        paths,
        thresholds=rating_thresholds,
        year_filter=year_filter,
        date_filter=date_filter,
        use_floodgate14_rating=source_kind == "floodgate" and use_floodgate14_rating,
        verbose=verbose,
    )
    min_rating_players = (
        rating_players_by_threshold.get(effective_min_rating)
        if source_kind == "floodgate" and effective_min_rating is not None
        else None
    )
    losing_player_rating_players = (
        rating_players_by_threshold.get(losing_player_min_rating)
        if source_kind == "floodgate" and losing_player_min_rating is not None
        else None
    )
    drawing_player_rating_players = (
        rating_players_by_threshold.get(drawing_player_min_rating)
        if source_kind == "floodgate" and drawing_player_min_rating is not None
        else None
    )

    for path in paths:
        stats.scanned += 1
        parse_progress.update(stats.scanned)
        if year_filter is not None and not year_filter_passes(path, year_filter):
            stats.skipped_year += 1
            continue

        if should_skip_by_csa_header(path, player_filters, date_filter, stats):
            continue

        try:
            parsed_games = parse_games(
                path,
                include_eval_records=reversal_threshold is not None,
                allow_non_startpos=allow_non_startpos,
                require_names=(source_kind is not None or player_filters.both_patterns is not None
                               or player_filters.either_patterns is not None),
            )
        except OSError:
            raise
        except Exception as exc:
            stats.skipped_parse += 1
            if verbose:
                print(f"skip parse: {path}: {exc}", file=sys.stderr)
            continue

        for game in parsed_games:
            if not game_year_filter_passes(game.path, game.game_date, year_filter, use_game_date=game.date_from_csa_game):
                stats.skipped_year += 1
                continue
            if (
                wcsc_finalists_only
                and source_kind == "wcsc"
                and not wcsc_finalist_filter_passes(game, finalists_by_event)
            ):
                stats.skipped_finalist += 1
                continue

            if (
                wcsc_finalists_only
                and source_kind == "denryu"
                and not denryu_finalist_filter_passes(game, finalists_by_event)
            ):
                stats.skipped_finalist += 1
                continue

            game_datetime = game.csa_game_datetime if game.date_from_csa_game else infer_game_datetime_from_path(game.path)
            if not date_filter_passes(game.game_date, date_filter, game_datetime):
                stats.skipped_date += 1
                continue

            if not player_filters_pass(game.black, game.white, player_filters):
                stats.skipped_name += 1
                continue

            if source_kind == "floodgate":
                rating_ok = floodgate_rating_filter_passes(
                    game,
                    min_rating_players,
                    losing_player_rating_players,
                    drawing_player_rating_players,
                )
            else:
                rating_ok = rating_passes(game, effective_min_rating)
            if not rating_ok:
                stats.skipped_rating += 1
                continue

            if not reversal_passes(game, reversal_threshold):
                stats.skipped_reversal += 1
                continue

            if exclude_handicap and is_handicap_game(game):
                stats.skipped_handicap += 1
                continue

            stats.selected += 1
            games.append(game)
            if log_target_files and game.path not in logged_target_files:
                print(f"target file: {game.path}", file=sys.stderr)
                logged_target_files.add(game.path)

    parse_progress.update(stats.scanned, force=True)

    return games, stats


def collect_games(
    input_dir: Path,
    player_filters: PlayerFilters,
    min_rating: float | None,
    *,
    source_kind: str | None,
    year_filter: YearFilter | None,
    date_filter: DateFilter | None,
    wcsc_finalists_only: bool,
    reversal_threshold: int | None,
    exclude_handicap: bool,
    allow_non_startpos: bool,
    require_rating: bool,
    losing_player_min_rating: float | None,
    drawing_player_min_rating: float | None,
    use_floodgate14_rating: bool,
    log_target_files: bool,
    verbose: bool,
    protected_output: Path | None = None,
) -> tuple[list[GameRecord], Stats]:
    with extracted_archive_roots(input_dir, year_filter=year_filter, verbose=verbose,
                                 protected_output=protected_output) as archive_roots:
        return collect_games_from_roots(
            [input_dir, *archive_roots],
            player_filters,
            min_rating,
            exclude_dirs=frozenset(root.parent.resolve() for root in archive_roots),
            protected_output=protected_output,
            source_kind=source_kind,
            year_filter=year_filter,
            date_filter=date_filter,
            wcsc_finalists_only=wcsc_finalists_only,
            reversal_threshold=reversal_threshold,
            exclude_handicap=exclude_handicap,
            allow_non_startpos=allow_non_startpos,
            require_rating=require_rating,
            losing_player_min_rating=losing_player_min_rating,
            drawing_player_min_rating=drawing_player_min_rating,
            use_floodgate14_rating=use_floodgate14_rating,
            log_target_files=log_target_files,
            verbose=verbose,
        )


def position_line(game: GameRecord) -> str:
    if game.initial_sfen == cshogi.STARTING_SFEN:
        line = "startpos moves"
    else:
        line = f"sfen {game.initial_sfen} moves"
    if game.moves:
        line += " " + " ".join(game.moves)
    return line


def write_position_lines(games: Sequence[GameRecord], output_path: Path) -> tuple[int, int]:
    seen: set[str] = set()
    written = 0
    skipped_duplicate = 0

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{output_path.name}.", suffix=".tmp", dir=output_path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as out:
            for game in games:
                line = position_line(game)
                if line in seen:
                    skipped_duplicate += 1
                    continue
                seen.add(line)
                out.write(line)
                out.write("\n")
                written += 1
        os.replace(temporary, output_path)
    finally:
        temporary.unlink(missing_ok=True)

    return written, skipped_duplicate


def validate_extractor_output(input_dir: Path, output_path: Path, player_lists: Sequence[Path | None]) -> None:
    """Do not replace a kifu, archive, or player-list file used as input."""
    if not output_path.exists():
        return
    for player_list in player_lists:
        if player_list is not None and player_list.exists() and os.path.samefile(output_path, player_list):
            raise ValueError(f"output must not be a player-list input: {output_path}")

    # Ordinary .txt outputs cannot themselves be kifu or archives.  Avoid an
    # additional recursive scan in this common case, including linked names.
    if output_path.suffix.lower() not in SUPPORTED_SUFFIXES | ARCHIVE_SUFFIXES:
        return
    for path in itertools.chain(iter_kifu_files(input_dir), iter_archive_files(input_dir)):
        if os.path.samefile(output_path, path):
            raise ValueError(f"output must not be a kifu or archive input: {output_path}")


def run_extractor(
    input_dir: Path,
    output_path: Path,
    both_player_list: Path | None = None,
    either_player_list: Path | None = None,
    min_rating: float | None = None,
    *,
    source_kind: str | None = None,
    start_year: int | None = None,
    end_year: int | None = None,
    start_date: date | str | None = None,
    end_date: date | str | None = None,
    wcsc_finalists_only: bool = False,
    reversal_threshold: int | None = None,
    exclude_handicap: bool = False,
    allow_non_startpos: bool = False,
    require_rating: bool = False,
    losing_player_min_rating: float | None = None,
    drawing_player_min_rating: float | None = None,
    use_floodgate14_rating: bool = False,
    log_target_files: bool = False,
    verbose: bool = False,
    original_output_path: Path | None = None,
) -> Stats:
    player_lists = (both_player_list, either_player_list)
    validate_extractor_output(input_dir, output_path, player_lists)
    # GUIは一時ファイルへ書いた後に本来の出力を置換する。入力リンクの
    # 参照先が本来の出力と一致する場合も、走査中に検出する。
    if original_output_path is not None:
        validate_extractor_output(input_dir, original_output_path, player_lists)
    protected_output = original_output_path if original_output_path is not None else output_path
    player_filters = PlayerFilters(
        load_player_patterns(both_player_list),
        load_player_patterns(either_player_list),
    )
    date_filter = make_date_filter(source_kind, start_date, end_date)
    year_filter = make_effective_year_filter(source_kind, start_year, end_year, date_filter)
    games, stats = collect_games(
        input_dir,
        player_filters,
        min_rating,
        protected_output=protected_output if protected_output.exists() else None,
        source_kind=source_kind,
        year_filter=year_filter,
        date_filter=date_filter,
        wcsc_finalists_only=wcsc_finalists_only and source_kind in {"wcsc", "denryu"},
        reversal_threshold=reversal_threshold,
        exclude_handicap=exclude_handicap,
        allow_non_startpos=allow_non_startpos,
        require_rating=require_rating,
        losing_player_min_rating=losing_player_min_rating,
        drawing_player_min_rating=drawing_player_min_rating,
        use_floodgate14_rating=use_floodgate14_rating,
        log_target_files=log_target_files,
        verbose=verbose,
    )
    stats.selected, stats.skipped_duplicate = write_position_lines(games, output_path)
    return stats


def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("input_dir", type=Path, help="directory to scan recursively")
    parser.add_argument("output", type=Path, help="output text file")
    parser.add_argument(
        "--both-player-list",
        type=Path,
        default=None,
        help="regex list file. Both player names must match if specified.",
    )
    parser.add_argument(
        "--either-player-list",
        type=Path,
        default=None,
        help="regex list file. At least one player name must match if specified.",
    )
    parser.add_argument(
        "--reversal-threshold",
        type=int,
        default=None,
        help="extract only games where one player's own eval reached abs(X) and later crossed zero",
    )
    parser.add_argument("--verbose", action="store_true", help="print parse errors")


def add_year_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--start-year", type=int, default=None, help="first year to extract")
    parser.add_argument("--end-year", type=int, default=None, help="last year to extract")


def add_date_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--start-date",
        default=None,
        help="first game date to extract; YYYY means YYYY-01-01; also accepts YYYY-MM-DD or YYYY/MM/DD",
    )
    parser.add_argument(
        "--end-date",
        default=None,
        help="last game date to extract; YYYY means YYYY-12-31; also accepts YYYY-MM-DD or YYYY/MM/DD",
    )


def print_stats(stats: Stats) -> None:
    print(
        "scanned={scanned} selected={selected} skipped_year={skipped_year} "
        "skipped_date={skipped_date} skipped_finalist={skipped_finalist} skipped_name={skipped_name} "
        "skipped_rating={skipped_rating} skipped_reversal={skipped_reversal} skipped_handicap={skipped_handicap} "
        "skipped_parse={skipped_parse} "
        "skipped_duplicate={skipped_duplicate}".format(**stats.__dict__)
    )
