import argparse
import datetime
import os
import math
import time
import subprocess
import tempfile
import traceback
import queue
import cshogi
import sys
import re
import random
from pathlib import Path

from dataclasses import dataclass, replace
from typing import TypeAlias, Any, Callable, Generic, TypeVar
from collections import deque
from threading import Condition, Event, Lock, Thread
from itertools import zip_longest
from contextlib import contextmanager

try:
    import json5
except ImportError as exc:
    raise SystemExit("json5 package is required. Install it with: pip install json5") from exc

COMMON_LIB_DIR = Path(__file__).resolve().parent.parent / "CommonLib"
sys.path.insert(0, str(COMMON_LIB_DIR))

import YaneuraOuBookLib as BookLib
from YaneShogiLib import trim_sfen, make_time_stamp, flipped_sfen, flipped_move , trim_sfen_ply, PositionStr, enable_print_log, print_log

print = print_log
enable_print_log()

# ============================================================
#                     定数
# ============================================================

# やねうら王の定跡ファイルを書き出すフォルダ
BOOK_DIR       = "book"
BOOK_BACKUP_DIR= os.path.join(BOOK_DIR, "backup")
             
# このスクリプトの管理定跡ファイル名
BOOK_DB_NAME   = "book_miner"
BOOK_BACKUP_EXTENSION = ".db"

# エンジン設定が書いてあるjson5ファイルのpath
ENGINE_SETTINGS_JSON_PATH    = "settings/engine_settings.json5"

# BookMiner本体設定が書いてあるjson5ファイルのpath
BOOK_MINER_SETTINGS_JSON_PATH = "settings/book_miner_settings.json5"

# peta_nextコマンドの開始局面集合。settings/book_miner_settings.json5 で上書きされる。
PETA_NEXT_START_SFENS_PATH = os.path.join(BOOK_DIR, "peta_start_sfens.txt")

# 開始局面のsfen文字列
SFEN_START      = "lnsgkgsnl/1r5b1/ppppppppp/9/9/9/PPPPPPPPP/1B5R1/LNSGKGSNL b -"
SFEN_START_PLY1 = "lnsgkgsnl/1r5b1/ppppppppp/9/9/9/PPPPPPPPP/1B5R1/LNSGKGSNL b - 1" # 手数つき

# やねうら王定跡DBのheader
YANEURAOU_BOOK_HEADER_V1 = "#YANEURAOU-DB2016 1.00"

# ペタショック化された定跡ファイルのprefix
PETA_BOOK_DB_NAME = "peta_book"
PETA_SHOCK_ENGINE_NAME = "YO-MATERIAL.exe"
PETA_SHOCK_PROGRESS_INTERVAL = 10
BOOK_READ_PROGRESS_INTERVAL = 10000
BOOK_WRITE_PROGRESS_INTERVAL = 10000
TASK_QUEUE_PROGRESS_INTERVAL = 10.0
MINING_PROGRESS_INTERVAL = 60.0
ENGINE_ALIVE_CHECK_INTERVAL = 5.0
DEFAULT_EVAL_LIMIT = 400
DEFAULT_EVAL_REFUTATION_MARGIN = 100
PETA_DEFAULT_INF_EVAL_DIFF = 99999
PETA_DEFAULT_MAX_STEP = 9999
DEFAULT_STEP2_EVAL_DIFF = 30
DEFAULT_STEP2_MAX_STEP = 99999
PETA_UNSOLVED_PROGRESS_INTERVAL = 2.0
PETA_OPPONENT_PROGRESS_INTERVAL = 100000
PETA_OPPONENT_DEFAULT_EVAL_DIFF = 0
PETA_REJOIN_EVAL_DROP_DISABLED = -9999

# think_sfens.txt のファイル名
THINK_SFENS_NAME = "think_sfens.txt"
THINK_UNSOLVED_SFENS_NAME = "think_unsolved_sfens.txt"
BOOK_OPPONENT_DIR = os.path.join(BOOK_DIR, "book_opponent")

# 自動保存の間隔 [s]。settings/book_miner_settings.json5 で上書きされる。
AUTO_SAVE_INTERVAL = 3 * 60 * 60 # 3時間おき

# 定跡の最大手数。settings/book_miner_settings.json5 で上書きされる。
MAX_BOOK_PLY = 200

# VALUE, PLY の -∞
VALUE_MIN      = -(2**31)
PLY_MIN        = -(2**31)

# mate scoreはやねうら王体系に合わせる。score cpの異常値だけ±30000へ丸める。
VALUE_MATE                   =   32000
VALUE_EVAL_CLAMP             =   30000

# 旧BookMiner/やねうら王定跡に残っている MATE_VALUE=100000 体系のmate score。
OLD_BOOK_VALUE_MATE          =  100000
OLD_BOOK_MATE_THRESHOLD      =   99000

# `e`コマンドで、棋譜末端からbest lineを何手分延長して掘るか。
DEFAULT_BOOK_EXTEND_PLY = 6

TASK_RESULT_DONE = "done"
TASK_RESULT_DEFERRED = "deferred"
TASK_DEFER_SLEEP_SECONDS = 0.01

# ============================================================
#                     型定義
# ============================================================

"""
[定跡フォーマット]

Sfen
MoveInfo * : 
    指し手 * :
        eval(評価値)
"""

# 局面文字列。"sfen "は省略してある。また末尾に手数はつかないものとする。(読み込み時にplyを分離)
Sfen    : TypeAlias = str

# 指し手文字列。usi_string。
MoveStr  : TypeAlias = str

# 評価値。不明ならNone。
Eval    : TypeAlias = int | None

# 指し手とその評価値
@dataclass
class MoveInfo:
    # 指し手
    move : MoveStr
    # 評価値
    eval : Eval
    # 定跡のdepth。通常探索直後の定跡では0、peta shock後の定跡では伝播depth。
    depth : int = 0

# 局面情報
@dataclass
class PositionInfo:
    # 指し手の集合
    moveinfos : list[MoveInfo]

    # 手数(初期局面をply=1とする)
    ply : int

    # その他、何か情報があれば…。

# 定跡本体
class Book:
    def __init__(self):

        # 定跡本体
        self.body : dict[Sfen,PositionInfo] = {}

        # 各スレッドが探索中である局面のsfen文字列
        self.searching_sfens : set[Sfen] = set()

        # このメンバーを操作するときのlock object
        self.lock : Lock = Lock()

        # 最後に読み込み/保存した通常book。bookが変更されていなければpeta_shock入力に再利用する。
        self.clean_source_path : str | None = None
        self.clean_revision : int = 0
        self.revision : int = 0

    def mark_modified(self):
        self.revision += 1

    def mark_clean(self, path:str, revision:int|None = None):
        self.clean_source_path = path
        self.clean_revision = self.revision if revision is None else revision

    def clean_source(self)->str|None:
        if self.clean_source_path is not None and self.clean_revision == self.revision:
            return self.clean_source_path
        return None


@dataclass
class TaskResume:
    best_line : bool
    position_cmd : PositionStr
    rest_ply : int
    branch_depth : int
    last_thinking_ply : int
    engine_id : int
    visited : set[Sfen]
    path_visited : set[Sfen]
    branch_extension : bool = False


@dataclass
class Task:
    # 定跡を掘る探索開始sfen
    sfen : Sfen

    # 上記のsfenの手数
    ply : int

    # 掘る範囲の評価値
    eval_limit : int

    # `e`コマンドで指定された position 文字列。Noneなら従来のsfen開始タスク。
    position_cmd : PositionStr | None = None

    # `e`コマンドで積まれたタスクの進捗表示用。
    job_id : int = 0

    # 他workerが同じ局面を探索中だったためにqueue末尾へ戻した回数。
    defer_count : int = 0

    # TaskQueueProgressに計上済みか。
    progress_reported : bool = False

    # このtaskで掘る最大手数。
    max_book_ply : int = MAX_BOOK_PLY

    # 棋譜末端からbest lineを延長して掘る手数。
    book_extend_ply : int = DEFAULT_BOOK_EXTEND_PLY

    # MultiPV上位何手をbranch展開するか。
    branch_width : int = 0

    # branchを何手先まで展開するか。
    branch_depth : int = 0

    # 他workerによる再開時に利用する探索途中の状態。
    resume : TaskResume | None = None


@dataclass
class TaskQueueJobProgress:
    # このjobで投入された対局棋譜数。
    total : int

    # このjobで処理が完了した対局棋譜数。
    taken : int = 0

    # このjobのeval_limit。複数値が混在する場合は"mixed"。
    eval_limit : int | str | None = None

    # このjobのgame_ply_limit。複数値が混在する場合は"mixed"。
    game_ply_limit : int | str | None = None

    # このjobのbook_extend_ply。複数値が混在する場合は"mixed"。
    book_extend_ply : str | None = None

    # このjobのbranch設定。複数値が混在する場合は"mixed"。
    branch : str | None = None

    # このjobの完了ログを出力済みか。
    done_reported : bool = False

    # 最後にTaskQueueProgressへ出力した完了数。
    last_reported_taken : int = 0

    # 最後にTaskQueueProgressへ出力したjob総数。
    last_reported_total : int = 0

    # このjobで、他workerが探索中の局面に当たりqueue末尾へ戻した累計回数。
    deferred : int = 0

    # 最後にTaskQueueProgressへ出力したdeferred数。
    last_reported_deferred : int = 0


@dataclass
class PositionCommandEntry:
    position_cmd : PositionStr
    book_extend_ply : int | None = None
    eval_limit : int | None = None
    max_book_ply : int | None = None


@dataclass
class CommandDefaults:
    eval_diff : int = DEFAULT_STEP2_EVAL_DIFF
    max_step : int = DEFAULT_STEP2_MAX_STEP
    game_ply_limit : int = MAX_BOOK_PLY
    book_extend_ply : int = DEFAULT_BOOK_EXTEND_PLY
    eval_limit : int = DEFAULT_EVAL_LIMIT


@dataclass
class BookMinerSettings:
    # 自動保存の間隔 [s]
    auto_save_interval_seconds : int = AUTO_SAVE_INTERVAL

    # この手数に到達したら、それ以上掘らない。
    max_book_ply : int = MAX_BOOK_PLY
    consecutive_node_ratio : float = 0.8

    # peta_nextで辿り始める開始局面集合ファイル。
    peta_next_start_sfens_path : str = PETA_NEXT_START_SFENS_PATH

    # peta_shock 用エンジンのパスは BookMiner.py のあるフォルダからの相対パス、または絶対パス。
    peta_shock_engine_path : str = PETA_SHOCK_ENGINE_NAME
    peta_shock_threads : int = 4

# ============================================================

T = TypeVar("T")

class ListRingQueue(Generic[T]):
    """固定長リングバッファ（listベース、FIFO）
    - put: 満杯なら sleep(1) で待機
    - get: 空なら IndexError
    """

    def __init__(self, maxsize: int):
        if maxsize <= 0:
            raise ValueError("maxsize must be > 0")
        self._buf: list[T | None] = [None] * maxsize
        self._max = maxsize
        self._head = 0  # 次に取り出す位置
        self._tail = 0  # 次に書き込む位置
        self._count = 0
        self._lock = Lock()

    def put(self, item: T) -> None:
        """満杯なら sleep(1) で空きを待ってから追加"""
        while True:
            with self._lock:
                if self._count < self._max:
                    self._buf[self._tail] = item
                    self._tail = (self._tail + 1) % self._max
                    self._count += 1
                    return
            time.sleep(1)  # 満杯時は待機(バッファはふんだんにあるので1秒ぐらい待っても突然空にはならない)

    def _grow_unlocked(self) -> None:
        new_max = self._max * 2
        new_buf: list[T | None] = [None] * new_max
        for i in range(self._count):
            new_buf[i] = self._buf[(self._head + i) % self._max]
        self._buf = new_buf
        self._max = new_max
        self._head = 0
        self._tail = self._count

    def put_deferred(self, item: T) -> None:
        """worker内からの再投入用。満杯でもworkerを詰まらせないよう必要なら拡張する。"""
        with self._lock:
            if self._count >= self._max:
                self._grow_unlocked()
            self._buf[self._tail] = item
            self._tail = (self._tail + 1) % self._max
            self._count += 1

    def get(self) -> T:
        """空なら sleep(1) で待機してから取得"""
        while True:
            with self._lock:
                if self._count > 0:
                    item = self._buf[self._head]
                    self._buf[self._head] = None  # GCしやすく
                    self._head = (self._head + 1) % self._max
                    self._count -= 1
                    return item  # type: ignore
            time.sleep(1)  # 空のときは待機。そんなに空の状態が続くことはないはずなので…。

    def qsize(self) -> int:
        with self._lock:
            return self._count

    def full(self) -> bool:
        with self._lock:
            return self._count >= self._max

    def empty(self) -> bool:
        with self._lock:
            return self._count == 0

    def clear(self) -> None:
        with self._lock:
            self._buf = [None] * self._max
            self._head = self._tail = self._count = 0


class JobRoundRobinQueue(Generic[T]):
    """job_idごとに公平に取り出すqueue。

    eコマンドはjobごとに大量のtaskを投入するため、単一FIFOだと後続jobが長時間
    進まない。worker側はこのqueueからjobをround-robinで取り出す。
    """

    def __init__(self):
        self._jobs: dict[int, deque[T]] = {}
        self._job_order: deque[int] = deque()
        self._count = 0
        self._condition = Condition()

    def _job_id(self, item: T) -> int:
        return int(getattr(item, "job_id", 0) or 0)

    def put(self, item: T) -> None:
        with self._condition:
            job_id = self._job_id(item)
            queue = self._jobs.get(job_id)
            if queue is None:
                queue = deque()
                self._jobs[job_id] = queue
                self._job_order.append(job_id)
            queue.append(item)
            self._count += 1
            self._condition.notify()

    def put_deferred(self, item: T) -> None:
        self.put(item)

    def get(self) -> T:
        with self._condition:
            while self._count == 0:
                self._condition.wait()

            job_id = self._job_order.popleft()
            queue = self._jobs[job_id]
            item = queue.popleft()
            self._count -= 1

            if queue:
                self._job_order.append(job_id)
            else:
                del self._jobs[job_id]

            return item

    def qsize(self) -> int:
        with self._condition:
            return self._count

# CLI表示用の10分間探索呼び出し回数
CALL_COUNT : int = 0
LAST_REPORT = time.time()

# ============================================================
#                     load/save
# ============================================================

BOOK_SAVE_LOCK = Lock()

def collect_yaneuraou_book_sfens(book:Book, ply_limit:int|None, cancel:Event|None = None)->list[Sfen]:
    with book.lock:
        if cancel is not None:
            sfens = []
            for count, (sfen, position_info) in enumerate(book.body.items(), 1):
                if count % 10000 == 0:
                    check_peta_shock_cancel(cancel)
                if ply_limit is None or position_info.ply <= ply_limit:
                    sfens.append(sfen)
        elif ply_limit is None:
            sfens = list(book.body.keys())
        else:
            sfens = [
                sfen
                for sfen, position_info in book.body.items()
                if position_info.ply <= ply_limit
            ]

    sfens.sort()
    check_peta_shock_cancel(cancel)
    return sfens


def reserve_temp_book_path(path:str)->str:
    directory, filename = os.path.split(path)
    stem, extension = os.path.splitext(filename)
    suffix = extension if extension.lower() in ('.db', '.ybb') else '.tmp'
    fd, name = tempfile.mkstemp(prefix=f'.{stem}-', suffix=suffix, dir=directory or '.')
    os.close(fd)
    return name


def book_progress_total_text(total:int|None)->str:
    return str(total) if total is not None else "?"


def print_book_write_start(path:str, total:int):
    print(f"[BookWriteStart] 0/{total} path={path}")


def print_book_write_progress(count:int, total:int):
    print(f"[BookWriteProgress] {count}/{total}")


def print_book_write_done(path:str, count:int, total:int):
    print(f"[BookWriteDone] {count}/{total} path={path}")


def snapshot_book_position_for_write(book:Book, sfen:Sfen)->tuple[str, list[MoveInfo]]:
    with book.lock:
        position_info = book.body[sfen]
        ply = position_info.ply
        moveinfos = [
            MoveInfo(move_info.move, move_info.eval, move_info.depth)
            for move_info in position_info.moveinfos
        ]
        if not moveinfos or any(move_info.eval is None for move_info in moveinfos):
            raise Exception(f"unconsidered position in book: {sfen}")

    moveinfos.sort(key=lambda x: x.eval, reverse=True) # type:ignore

    if (len(moveinfos) >= 2 and moveinfos[0].eval == moveinfos[1].eval
            and moveinfos[0].eval > -(2**15)):
        besteval = moveinfos[0].eval
        for i in range(1, len(moveinfos)):
            if besteval == moveinfos[i].eval:
                moveinfos[i].eval -= 1 # type:ignore
            else:
                break

    return f"{sfen} {ply}", moveinfos


def write_ybb_book_records(book:Book, path:str, ply_limit:int|None, sfens:list[Sfen]|None = None, cancel:Event|None = None)->int:
    if sfens is None:
        sfens = collect_yaneuraou_book_sfens(book, ply_limit, cancel)

    dirpath = os.path.dirname(path)
    if dirpath:
        os.makedirs(dirpath, exist_ok=True)

    temp_path = reserve_temp_book_path(path)
    total = len(sfens)
    print_book_write_start(path, total)
    try:
        book_for_write : dict[str, list[BookLib.BookMove]] = {}
        for count, sfen in enumerate(sfens, 1):
            if cancel is not None:
                check_peta_shock_cancel(cancel)
            sfen_with_ply, moveinfos = snapshot_book_position_for_write(book, sfen)
            book_for_write[sfen_with_ply] = [
                BookLib.BookMove(move_info.move, "none", move_info.eval, move_info.depth, 1) # type:ignore[arg-type]
                for move_info in moveinfos
            ]

            if count % BOOK_WRITE_PROGRESS_INTERVAL == 0:
                print_book_write_progress(count, total)

        BookLib.write_yaneuraou_book(book_for_write, temp_path)
        check_peta_shock_cancel(cancel)
        os.replace(temp_path, path)
        print_book_write_done(path, total, total)
    except Exception:
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass
        raise

    return len(sfens)


def write_yaneuraou_book_records(book:Book, path:str, ply_limit:int|None, sfens:list[Sfen]|None = None, cancel:Event|None = None)->int:
    if BookLib.is_ybb_path(path):
        return write_ybb_book_records(book, path, ply_limit, sfens, cancel)

    if sfens is None:
        sfens = collect_yaneuraou_book_sfens(book, ply_limit, cancel)

    dirpath = os.path.dirname(path)
    if dirpath:
        os.makedirs(dirpath, exist_ok=True)

    temp_path = reserve_temp_book_path(path)
    total = len(sfens)
    print_book_write_start(path, total)
    try:
        with open(temp_path, 'w', encoding='utf-8') as w:
            w.write(YANEURAOU_BOOK_HEADER_V1 + '\n')
            w.write(f"# NOE:{total}\n")
            for count, sfen in enumerate(sfens, 1):
                if cancel is not None:
                    check_peta_shock_cancel(cancel)
                sfen_with_ply, moveinfos = snapshot_book_position_for_write(book, sfen)

                w.write(f'sfen {sfen_with_ply}\n')

                for move_info in moveinfos:
                    w.write(f'{move_info.move} none {move_info.eval} {move_info.depth}\n')

                if count % BOOK_WRITE_PROGRESS_INTERVAL == 0:
                    print_book_write_progress(count, total)

        check_peta_shock_cancel(cancel)
        os.replace(temp_path, path)
        print_book_write_done(path, total, total)
    except Exception:
        try:
            if os.path.exists(temp_path):
                os.remove(temp_path)
        except OSError:
            pass
        raise

    return len(sfens)


def save_book(book:Book, filepath:str):
    """
    メモリ上の定跡をやねうら王定跡フォーマットで保存する。
    book.body は思考済み局面だけを保持している前提。
    """

    print(f"start save_book , path = {filepath}")
    count = write_yaneuraou_book_records(book, filepath, None)
    print(f"..save_book has done, {count} positions.")
    return count


def save_book_backup(book:Book, save_dir:str, ply_limit:int|None = None, cancel:Event|None = None,
                     *, should_skip:Callable[[], bool]|None = None,
                     on_saved:Callable[[], None]|None = None)->str:
    while not BOOK_SAVE_LOCK.acquire(timeout=0.1):
        check_peta_shock_cancel(cancel)
        if should_skip is not None and should_skip():
            raise AutoBackupSuperseded()
    try:
        check_peta_shock_cancel(cancel)
        if should_skip is not None and should_skip():
            raise AutoBackupSuperseded()
        with book.lock:
            saved_revision = book.revision
        sfens = collect_yaneuraou_book_sfens(book, ply_limit, cancel)
        check_peta_shock_cancel(cancel)
        ply_suffix = "" if ply_limit is None else f"_ply{ply_limit}"
        while True:
            timestamp = make_time_stamp()
            path = os.path.join(
                save_dir,
                f"{BOOK_DB_NAME}-{timestamp}_{len(sfens)}{ply_suffix}{BOOK_BACKUP_EXTENSION}"
            )
            same_second_full = (ply_limit is None and os.path.isdir(save_dir) and any(
                name.startswith(f"{BOOK_DB_NAME}-{timestamp}_") and '_ply' not in name
                and is_supported_peta_book_path(name) and os.path.isfile(os.path.join(save_dir, name))
                for name in os.listdir(save_dir)))
            if not os.path.exists(path) and not same_second_full:
                break
            check_peta_shock_cancel(cancel)
            time.sleep(0.1)
        print(f"start save_book_backup , path = {path}")
        write_yaneuraou_book_records(book, path, ply_limit, sfens, cancel)
        print(f"..save_book_backup has done, {len(sfens)} positions.")
        if ply_limit is None:
            with book.lock:
                if book.revision == saved_revision:
                    book.mark_clean(path, saved_revision)
        if on_saved is not None:
            on_saved()
        return path
    finally:
        BOOK_SAVE_LOCK.release()


def load_book(book:Book, filepath:str, *, fast:bool = False):
    """
    やねうら王定跡フォーマットから、メモリに読み込み。
    bookのbodyはclear()されたあと読み込まれる。
    """

    print(f"start load_book , path = {filepath}, fast = {fast}")

    with book.lock:
        book.body.clear()
        book.revision = 0
        book.clean_revision = 0
        book.clean_source_path = None

    if fast:
        read_bookminer_backup(book, filepath)
    else:
        read_yaneuraou_book(book, filepath)
    with book.lock:
        book.revision = 0
        book.mark_clean(filepath, 0)
    print(f"done..{len(book.body)} positions.")
    return book


def load_book_miner_settings(path:str = BOOK_MINER_SETTINGS_JSON_PATH)->BookMinerSettings:
    settings = BookMinerSettings()

    if not os.path.exists(path):
        print(f"Warning : BookMiner settings file not found. use default settings. path = {path}")
        return settings

    print(f"read BookMiner settings , path = {path}")
    with open(path, "r", encoding="utf-8") as f:
        raw_settings = json5.load(f)

    if not isinstance(raw_settings, dict):
        raise Exception(f"invalid BookMiner settings file. root must be object. path = {path}")

    def read_positive_int(name:str, current_value:int)->int:
        value = raw_settings.get(name, current_value)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise Exception(f"invalid BookMiner setting. {name} must be positive integer. value = {value}")
        return value

    def read_non_empty_str(name:str, current_value:str)->str:
        value = raw_settings.get(name, current_value)
        if not isinstance(value, str) or not value.strip():
            raise Exception(f"invalid BookMiner setting. {name} must be non-empty string. value = {value}")
        return value.strip()

    settings.auto_save_interval_seconds = read_positive_int(
        "auto_save_interval_seconds",
        settings.auto_save_interval_seconds,
    )
    settings.max_book_ply = read_positive_int(
        "max_book_ply",
        settings.max_book_ply,
    )
    ratio = raw_settings.get('consecutive_node_ratio', settings.consecutive_node_ratio)
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not math.isfinite(ratio) or not 0 < ratio <= 100:
        raise ValueError('consecutive_node_ratio must be greater than 0 and at most 100')
    settings.consecutive_node_ratio = float(ratio)
    settings.peta_next_start_sfens_path = read_non_empty_str(
        "peta_next_start_sfens_path",
        settings.peta_next_start_sfens_path,
    )
    settings.peta_shock_engine_path = read_non_empty_str(
        "peta_shock_engine_path", settings.peta_shock_engine_path,
    )
    settings.peta_shock_threads = read_positive_int(
        "peta_shock_threads", settings.peta_shock_threads,
    )
    if settings.peta_shock_threads > (1 << 32) - 1:
        raise Exception("invalid BookMiner setting. peta_shock_threads is too large.")

    print(
        "BookMiner settings : "
        f"auto_save_interval_seconds = {settings.auto_save_interval_seconds}, "
        f"max_book_ply = {settings.max_book_ply}, "
        f"consecutive_node_ratio = {settings.consecutive_node_ratio}, "
        f"peta_next_start_sfens_path = {settings.peta_next_start_sfens_path}, "
        f"peta_shock_engine_path = {settings.peta_shock_engine_path}, "
        f"peta_shock_threads = {settings.peta_shock_threads}"
    )
    return settings


def dump_position(sfen:Sfen, position_info:PositionInfo, move: MoveStr | None = None):
    """
    定跡の局面を1つdumpする。
    """

    moveinfos = position_info.moveinfos
    print(f"{sfen} {position_info.ply}")

    if move:
        # 指し手が指定されているなら、この指し手が登録されているかだけ出力
        for moveinfo in moveinfos:
            if moveinfo.move == move:
                print(f"  {moveinfo.move},{moveinfo.eval}")
                break

    else:
        for moveinfo in moveinfos:
            print(f"  {moveinfo.move},{moveinfo.eval}")


def dump_book(book:Book):
    """
    定跡をdumpする。
    """
    with book.lock:
        items = list(book.body.items())
    for sfen, position_info in items:
        dump_position(sfen, position_info)

# ============================================================
#                     USI Engine
# ============================================================

def parse_position_string(s:PositionStr)->tuple[Sfen, list[MoveStr]]:
    """
    positionコマンドで指定する文字列を、開始sfen(手数つき)とmovesに分解する。
    """
    tokens = s.split()
    if tokens and tokens[0] == 'position':
        tokens = tokens[1:]
    if 'moves' in tokens:
        move_index = tokens.index('moves')
        sfen, moves = ' '.join(tokens[:move_index]), tokens[move_index + 1:]
    else:
        sfen, moves = ' '.join(tokens), []
    if sfen == 'startpos':
        sfen = SFEN_START_PLY1
    elif sfen.startswith('sfen '):
        sfen = sfen[len('sfen '):].strip()

    return sfen, moves


def checked_push_usi(board:cshogi.Board, move:MoveStr, *, context:str = ""):
    """
    cshogi.Board.push_usi() は非合法手で例外を投げず 0 を返す場合がある。
    think_sfens.txt 由来の手順はここで明示的に合法手チェックしてから進める。
    """
    try:
        move32 = board.move_from_usi(move)
    except Exception as exc:
        detail = f"invalid usi move: {move}"
        if context:
            detail += f" / {context}"
        detail += f" / {board.sfen()}"
        raise ValueError(detail) from exc

    if not move32 or move32 not in board.legal_moves:
        detail = f"illegal usi move: {move}"
        if context:
            detail += f" / {context}"
        detail += f" / {board.sfen()}"
        raise ValueError(detail)

    board.push(move32)


def append_position_move(position_cmd:PositionStr, move:MoveStr)->PositionStr:
    position_cmd = position_cmd.strip()
    if any(ch in position_cmd for ch in '\t\n\r\f\v'):
        position_cmd = ' '.join(position_cmd.split())
    if ' moves ' in position_cmd or position_cmd.endswith(' moves'):
        return f"{position_cmd} {move}"
    return f"{position_cmd} moves {move}"


def base_position_command(position_cmd:PositionStr)->PositionStr:
    """
    position commandのうち、movesより前だけをBookMiner内部の形式で返す。
    `position startpos moves ...` は `startpos` に正規化する。
    """
    tokens = position_cmd.split()
    if tokens and tokens[0] == 'position':
        tokens = tokens[1:]
    if 'moves' in tokens:
        tokens = tokens[:tokens.index('moves')]
    return ' '.join(tokens)


def iter_position_prefixes(position_cmd:PositionStr):
    """
    position commandの各prefixを `(position_cmd, sfen_with_ply)` として列挙する。
    例: startpos moves 7g7f 3c3d なら startpos, startpos moves 7g7f, ...
    """
    base_cmd = base_position_command(position_cmd)
    sfen, moves = parse_position_string(position_cmd)
    board = cshogi.Board(sfen) # type:ignore
    current_cmd = base_cmd
    yield current_cmd, board.sfen()

    for move in moves:
        checked_push_usi(board, move, context=position_cmd)
        current_cmd = append_position_move(current_cmd, move)
        yield current_cmd, board.sfen()


def iter_unsolved_position_prefixes(position_cmd:PositionStr, path:str, line_no:int):
    try:
        yield from iter_position_prefixes(position_cmd)
    except (ValueError, TypeError, RuntimeError) as exc:
        raise ValueError(f"invalid game at {path}:{line_no}: {exc}") from exc


def decode_position_string(s : PositionStr)->Sfen:
    """
    positionコマンドで指定する文字列
        startpos
        startpos moves ..
        SFEN文字列
        SFEN文字列 moves..
    をdecodeして、通常のSfen文字列(plyつき)に変換する。
    """
    sfen, moves = parse_position_string(s)

    board = cshogi.Board(sfen) # type:ignore
    for move in moves:
        checked_push_usi(board, move, context=s)
    
    return board.sfen()


def legal_move_count_for_position(s:PositionStr)->int:
    """
    positionコマンドで指定できる局面を展開し、その局面の合法手数を返す。
    """
    sfen, moves = parse_position_string(s)

    board = cshogi.Board(sfen) # type:ignore
    for move in moves:
        checked_push_usi(board, move, context=s)

    return len(board.legal_moves) # type:ignore


def index_of(a:list[Any] | str, x:Any):
    ''' 配列 a から xを探し、何番目の要素であるかを返す。見つからなければ-1が返る。'''
    if x in a:
        return a.index(x)
    return -1


def is_none_argument(value:str)->bool:
    return value.strip().lower() == "none"


def parse_int_argument(args:list[str], index:int, default:int)->int:
    if len(args) <= index or is_none_argument(args[index]):
        return default
    return int(args[index])


def parse_optional_int_argument(args:list[str], index:int)->int|None:
    if len(args) <= index or is_none_argument(args[index]):
        return None
    return int(args[index])


def parse_float_argument(args:list[str], index:int, default:float)->float:
    if len(args) <= index or is_none_argument(args[index]):
        return default
    return float(args[index])


def parse_position_command_entry(line:PositionStr)->PositionCommandEntry:
    """
    think_sfens.txt の1行を、局面コマンド本体とメタ情報に分解する。

    例:
      startpos moves 7g7f
      startpos moves 7g7f, book_extend_ply=20
      startpos moves 7g7f, book_extend_ply=20, eval_limit=400, game_ply_limit=200

    メタ情報が無い、または None の場合は e コマンド側のデフォルト値を使う。
    """
    parts = line.split(',')
    position_cmd = parts[0].strip()
    book_extend_ply : int | None = None
    eval_limit : int | None = None
    max_book_ply : int | None = None

    for raw_meta in parts[1:]:
        meta = raw_meta.strip()
        if not meta:
            continue
        if '=' not in meta:
            raise ValueError(f"invalid metadata: {meta}")
        key, value = [x.strip() for x in meta.split('=', 1)]
        if key == "book_extend_ply":
            if is_none_argument(value):
                book_extend_ply = None
            else:
                book_extend_ply = int(value)
                if book_extend_ply < 0:
                    raise ValueError("book_extend_ply must be non-negative integer or None")
        elif key == "eval_limit":
            if is_none_argument(value):
                eval_limit = None
            else:
                eval_limit = int(value)
                if eval_limit < 0:
                    raise ValueError("eval_limit must be non-negative integer or None")
        elif key == "game_ply_limit":
            if is_none_argument(value):
                max_book_ply = None
            else:
                max_book_ply = int(value)
                if max_book_ply <= 0:
                    raise ValueError("game_ply_limit must be positive integer or None")
        else:
            raise ValueError(f"unknown metadata: {key}")

    return PositionCommandEntry(position_cmd, book_extend_ply, eval_limit, max_book_ply)


def format_position_command_entry(entry:PositionCommandEntry)->str:
    metadata : list[str] = []
    if entry.book_extend_ply is not None:
        metadata.append(f"book_extend_ply={entry.book_extend_ply}")
    if entry.eval_limit is not None:
        metadata.append(f"eval_limit={entry.eval_limit}")
    if entry.max_book_ply is not None:
        metadata.append(f"game_ply_limit={entry.max_book_ply}")
    if not metadata:
        return entry.position_cmd
    return f"{entry.position_cmd}, " + ", ".join(metadata)


def book_extend_ply_rank(book_extend_ply:int|None)->int:
    return -1 if book_extend_ply is None else book_extend_ply


def optional_int_rank(value:int|None)->int:
    return -1 if value is None else value


def merge_position_command_entries(old:PositionCommandEntry|None, new:PositionCommandEntry)->PositionCommandEntry:
    if old is None:
        return new
    return PositionCommandEntry(
        new.position_cmd,
        max(old.book_extend_ply, new.book_extend_ply, key=optional_int_rank),
        max(old.eval_limit, new.eval_limit, key=optional_int_rank),
        max(old.max_book_ply, new.max_book_ply, key=optional_int_rank),
    )


def add_position_command_entry(
    entries:dict[PositionStr, PositionCommandEntry],
    position_cmd:PositionStr,
    book_extend_ply:int|None = None,
    eval_limit:int|None = None,
    max_book_ply:int|None = None,
):
    new_entry = PositionCommandEntry(position_cmd, book_extend_ply, eval_limit, max_book_ply)
    entries[position_cmd] = merge_position_command_entries(entries.get(position_cmd), new_entry)


@contextmanager
def atomic_position_output(path:str, cancel:Event|None = None):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n',
                                         dir=os.path.dirname(path) or '.', delete=False) as output:
            temporary = output.name
            yield output
        check_peta_next_cancel(cancel)
        os.replace(temporary, path)
    finally:
        if temporary is not None and os.path.exists(temporary):
            os.remove(temporary)


class PetaNextCancelled(Exception):
    pass

class PetaShockCancelled(Exception):
    pass

class AutoBackupSuperseded(Exception):
    pass

def check_peta_shock_cancel(cancel:Event|None):
    if cancel is not None and cancel.is_set():
        raise PetaShockCancelled()

def check_peta_next_cancel(cancel:Event|None):
    if cancel is not None and cancel.is_set():
        raise PetaNextCancelled()

def write_position_command_entries(path:str, entries:dict[PositionStr, PositionCommandEntry], cancel:Event|None = None,
                                   on_written:Callable[[], None]|None = None):
    with atomic_position_output(path, cancel) as w:
        for entry in entries.values():
            check_peta_next_cancel(cancel)
            w.write(format_position_command_entry(entry) + '\n')
            if on_written is not None:
                on_written()
        check_peta_next_cancel(cancel)


def merge_position_command_files(black_path:str, white_path:str, output_path:str, cancel:Event|None = None)->int:
    count = 0
    seen : set[str] = set()
    with open(black_path, 'r', encoding='utf-8') as black, \
         open(white_path, 'r', encoding='utf-8') as white, \
         atomic_position_output(output_path, cancel) as output:
        for line_a, line_b in zip_longest(black, white, fillvalue=''):
            check_peta_next_cancel(cancel)
            for line in (line_a, line_b):
                if line and (entry := line.rstrip('\r\n')) not in seen:
                    seen.add(entry)
                    output.write(entry + '\n')
                    count += 1
        check_peta_next_cancel(cancel)
    return count


def clamp_eval(x:int)->int:
    return min(VALUE_EVAL_CLAMP, max(-VALUE_EVAL_CLAMP, x))


def usi_mate_to_yaneuraou_eval(mate_ply_str:str)->Eval:
    if mate_ply_str == '+' or mate_ply_str == '-':
        return VALUE_MATE - 1 if mate_ply_str == '+' else -VALUE_MATE + 1
    if mate_ply_str == '-0':
        return -VALUE_MATE

    mate_ply = int(mate_ply_str)
    if mate_ply > 0:
        return VALUE_MATE - mate_ply
    if mate_ply < 0:
        return -VALUE_MATE - mate_ply

    return VALUE_MATE


def evalstr_to_int(s1:str,s2:str)->Eval:
    ''' cp 100 なら 100。mate 1 なら 31999 を返す。'''
    if s1 == 'cp':
        return clamp_eval(int(s2))
    if s1 == "mate":
        return usi_mate_to_yaneuraou_eval(s2)
    raise Exception(f"Error! : parse error {s1},{s2}")


def is_engine_error_line(line:str)->bool:
    # These YaneuraOu messages describe loading and include user paths.
    if line.startswith(('info string read engine options, path = ',
                        'info string loading eval file : ',
                        'info string loading progress file : ',
                        'info string read book file : ',
                        'info string book file fallback : ',
                        'info string priority book file exists twice. use : ',
                        'info string serialized filename = ',
                        'info string Start loading the model file, path = ',
                        'info string The model file has been loaded, path = ')):
        return False
    return 'Error' in line or line.startswith('info string CRITICAL ERROR:')


@dataclass
class GlobalSettings:
    '''探索関係の共通設定を集めた構造体'''

    # エンジン設定(settings/engine_settings.json5をdeserializeしたもの)
    engine_settings : Any

    # エンジンからの出力をデバッグのための標準出力に出してみるモード
    debug_engine : bool

    # 思考する時の最初のMultiPVの数。
    multipv : int

    # MultiPV Nで思考し、bestとN番目の指し手の評価値の差がこの範囲になければ、Nを広げて再探索する。
    multipv_delta : int

    # 全スレッドを停止させるかのフラグ
    quit : bool

    # GUI経由で起動されているか。
    from_gui : bool = False

@dataclass
class ThreadSettings:
    '''探索スレッド固有の設定を集めた構造体'''

    # スレッドID
    thread_id : int

    # エンジンのpath
    engine_path : str

    # エンジンの探索node数
    engine_nodes : int

    # エンジン側からreadyokを受け取ったか。(これが来るまで次のエンジンの起動をしない)
    readyok : bool

    # エンジンprocessがまだ生きているか。
    alive : bool = True

    # readyokを待つ間にエンジンが失敗した場合の詳細。
    ready_error : str|None = None

    # 各エンジンに指定するMultiPVと再探索の評価値差。
    engine_multipv : int = 4
    engine_multipv_delta : int = 100


class Engine:
    '''エンジン操作クラス'''
    def __init__(self, global_settings:GlobalSettings, thread_settings:ThreadSettings):
        '''
        global_settings : 全体設定
        thread_settings : スレッド設定
        '''
        self.global_settings = global_settings
        self.thread_settings = thread_settings

        # 探索中のsfen
        self.search_sfen = ""
        self.last_go_searched_nodes = 0
        self.connection_broken = False

        path : str = thread_settings.engine_path

        # 思考エンジンのprocessの起動。
        # sshしたいなら、pathに"ssh 2698a suisho6"のようなsshコマンドを書いておけば良い。
        if path.startswith("ssh"):
            # この場合、コマンドはlistで渡してやらないといけないらしい。
            self.engine = subprocess.Popen(path.split(), stdin=subprocess.PIPE,
                                                stdout=subprocess.PIPE,
                                                encoding="UTF-8",
                                                errors="replace")

        else:
            # 相対pathで呼び出すと評価関数を読み込めない問題があるっぽい..(やねうら王V9.00系で発覚)
            # cwdを変更しているから、cwd相対になったときにnn.binがそこにはなくてまずいのか…。そうか…。
            path = os.path.abspath(os.path.normpath(path))

            if not os.path.isfile(path):
                self.raise_exception(f"Engine not Found")

            # 思考エンジンの実行ファイルが存在するフォルダをworking directoryとして
            # 指定しておかないと評価関数ファイルなど、実行ファイル相対で配置するファイルが
            # 思考エンジンから読み込めなくてエラーになるのでworking directorを指定する。
            working_directory = os.path.dirname(path)

            self.engine = subprocess.Popen(path, stdin=subprocess.PIPE,
                                                stdout=subprocess.PIPE,
                                                cwd=working_directory,
                                                encoding="UTF-8",
                                                errors="replace")


    def isready(self):
        # 思考エンジンに対してisreadyコマンドを送信して、
        # エンジン側からreadyokが返ってくるのを待つ。
        self.send_usi("isready")

        # 別スレッドで実行して待機する
        def wait_readyok():
            try:
                self.wait_usi("readyok") # readyokを待つ
                self.thread_settings.readyok = True
            except Exception as exc:
                self.thread_settings.ready_error = str(exc)

        Thread(target=wait_readyok, daemon=True).start()

        # Debug用に実際に探索させてみる。
        # print_log(self.go("startpos"))

    # 新しいゲーム(置換表等をクリアして欲しいので…)
    def send_newgame(self):
        self.send_usi("usinewgame")
        self.send_usi("isready")
        self.wait_usi("readyok") # readyokを待つ

    def send_usi(self, command:str):
        ''' 思考エンジンに対してUSIコマンドを送信する。 '''

        # デバッグモードならエンジンへの入出力をすべて標準出力へ。
        if self.global_settings.debug_engine:
            print(f'[{self.thread_settings.thread_id}]<{command}')

        try:
            self.engine.stdin.write(command+"\n") # type:ignore
            self.engine.stdin.flush()             # type:ignore
        except (OSError, ValueError):
            self.connection_broken = True
            raise

        # print_log(f"{self.thread_settings.thread_id} < {command}")

    def receive_usi(self)->str:
        ''' 思考エンジンから1行もらう。改行は取り除いて返す。'''
        raw = self.engine.stdout.readline() # type:ignore
        if raw == '':
            self.connection_broken = True
            self.raise_exception("Engine output is closed.")
        mes = raw.strip()

        # デバッグモードならエンジンへの入出力をすべて標準出力へ。
        if self.global_settings.debug_engine:
            print(f'[{self.thread_settings.thread_id}]>{mes}')

        # print_log(f"{self.thread_settings.thread_id} > {mes}")

        return mes

    def is_process_alive(self)->bool:
        return self.engine.poll() is None

    def return_code(self)->int|None:
        return self.engine.poll()

    def wait_usi(self,wait_text:str):
        ''' 指定したコマンドが来るまで待つ '''
        while True:
            mes = self.receive_usi()
            # エンジンがエラーを報告した場合は例外を出して終了。
            if is_engine_error_line(mes):
                self.connection_broken = True
                self.raise_exception(f"Engine Error! : {mes}")
            if mes==wait_text:
                break

    def go(self, sfen:Sfen, node_ratio:float, ply:int|None = None)->list[MoveInfo]:
        """Search one position and return the scored MultiPV moves."""
        self.last_go_searched_nodes = 0
        start_sfen, position_moves = parse_position_string(sfen)
        board = cshogi.Board(start_sfen)
        for move in position_moves:
            checked_push_usi(board, move, context=sfen)
        actual_sfen, board_ply = trim_sfen_ply(board.sfen())
        search_ply = board_ply if ply is None else ply
        multipv_step = max(1, getattr(self.thread_settings, 'engine_multipv', self.global_settings.multipv))
        multipv_limit = max(1, len(board.legal_moves))
        multipv = min(multipv_step, multipv_limit)
        multipv_delta = max(0, getattr(self.thread_settings, 'engine_multipv_delta', self.global_settings.multipv_delta))

        self.search_sfen = actual_sfen
        self.send_usi(f"setoption name MultiPV value {multipv}")
        self.send_usi(f"position sfen {actual_sfen} {search_ply}")
        nodes = max(1, int(self.thread_settings.engine_nodes * node_ratio))
        half_nodes = max(1, nodes // 2)
        searched_nodes = 0
        reported_nodes = None
        self.send_usi(f"go nodes {nodes}")
        moves : dict[int, MoveInfo] = {}
        previous_node : list[MoveInfo] = []

        while True:
            line = self.receive_usi()
            if is_engine_error_line(line):
                self.connection_broken = True
                self.raise_exception(f"Engine Error! : {line}")
            tokens = line.split()
            if not tokens:
                continue
            if tokens[0] == 'bestmove':
                searched_nodes += nodes if reported_nodes is None else reported_nodes
                node : list[MoveInfo] = []
                rank = 1
                seen : set[MoveStr] = set()
                while rank in moves:
                    moveinfo = moves[rank]
                    if moveinfo.move not in seen:
                        node.append(moveinfo)
                        seen.add(moveinfo.move)
                    rank += 1
                if len(tokens) < 2:
                    self.raise_exception(f"engine returned invalid bestmove: {line}")
                bestmove = tokens[1]
                if bestmove in ('win', 'none', '0000'):
                    self.last_go_searched_nodes = searched_nodes
                    return []
                if previous_node and len(node) < multipv:
                    print("[EngineWarning] Re-search returned incomplete MultiPV; using the previous search result.")
                    self.last_go_searched_nodes = searched_nodes
                    return previous_node
                if bestmove == 'resign':
                    self.last_go_searched_nodes = searched_nodes
                    return node
                if not node:
                    self.raise_exception(f"engine returned bestmove without a score and PV: {line}")
                if bestmove != node[0].move:
                    self.raise_exception(f"engine bestmove does not match the last PV: {line}")
                if len(node) == multipv and abs(node[0].eval - node[-1].eval) <= multipv_delta:
                    if multipv >= multipv_limit:
                        self.last_go_searched_nodes = searched_nodes
                        return node
                    previous_node = node
                    moves.clear()
                    multipv = min(multipv + multipv_step, multipv_limit)
                    nodes = half_nodes
                    reported_nodes = None
                    self.send_usi(f"setoption name MultiPV value {multipv}")
                    self.send_usi(f"go nodes {nodes}")
                    continue
                self.last_go_searched_nodes = searched_nodes
                return node

            if tokens[0] != 'info' or (len(tokens) > 1 and tokens[1] == 'string'):
                continue
            # nodes is cumulative within one go, including repeated MultiPV lines.
            for i in range(1, len(tokens) - 1):
                if tokens[i] in ('pv', 'string'):
                    break
                if tokens[i] == 'nodes':
                    value = tokens[i + 1]
                    if value.isascii() and value.isdecimal():
                        count = int(value)
                        if count <= (1 << 64) - 1:
                            reported_nodes = max(reported_nodes or 0, count)
                    break
            mpv_index = index_of(tokens, 'multipv')
            try:
                mpv = 1 if mpv_index == -1 else int(tokens[mpv_index + 1])
            except (IndexError, ValueError):
                continue
            if not 1 <= mpv <= multipv:
                continue
            score_index, pv_index = index_of(tokens, 'score'), index_of(tokens, 'pv')
            if score_index == -1 or pv_index == -1 or pv_index < score_index + 3:
                continue
            if score_index + 2 >= len(tokens) or pv_index + 1 >= len(tokens):
                continue
            move = tokens[pv_index + 1]
            if move in ('win', 'resign'):
                continue
            try:
                value = evalstr_to_int(tokens[score_index + 1], tokens[score_index + 2])
            except Exception:
                print(f"[EngineWarning] Invalid score in engine output: {line}")
                continue
            moves[mpv] = MoveInfo(move, value)

    def raise_exception(self, error_message:str):
        ''' 例外を発生させる。エンジンの詳細を出力する。'''
        t = self.thread_settings
        raise Exception(f"{error_message} , engine_thread_id = {t.thread_id} , search_sfen : {self.search_sfen}")


# ============================================================
#                     USI Engine Manager
# ============================================================

class EngineManager:

    def __init__(self, book_miner_settings:BookMinerSettings, from_gui:bool = False):

        print("initialize the engines..")
        print("[StartupStage] stage=engine_init message=エンジン起動中")
        self.book_miner_settings = book_miner_settings

        # エンジン設定の読み込み    
        with open(ENGINE_SETTINGS_JSON_PATH,"r",encoding="utf-8") as f:
            engine_settings : list[Any] = json5.load(f)
        total_engines = sum(int(engine_setting["multi"]) for engine_setting in engine_settings)
        print(f"[EngineInitStart] 0/{total_engines}")

        global_settings = GlobalSettings(
            engine_settings       = engine_settings,
            multipv               = 4,
            multipv_delta         = 100,
            quit                  = False,
            debug_engine          = False,
            from_gui              = from_gui,
        )
        self.global_settings = global_settings
        self.task_progress_lock = Lock()
        self.task_progress_total = 0
        self.task_progress_taken = 0
        self.task_progress_last_report = 0.0
        self.task_progress_jobs : dict[int, TaskQueueJobProgress] = {}
        self.task_progress_reporter_thread = Thread(target=self.task_queue_progress_reporter, daemon=True)
        self.task_progress_reporter_thread.start()
        self.mining_progress_lock = Lock()
        self.mining_progress_last_report = 0.0
        self.mining_searched_positions = 0
        self.mining_total_nodes = 0
        self.engine_alive_lock = Lock()
        self.engine_alive_total = total_engines
        self.engine_alive_last_reported = total_engines

        engines : list[Engine] = []
        last_started_count = 0

        def ready_engine_count()->int:
            return sum(1 for engine in engines if engine.thread_settings.readyok)

        def report_engine_launch_progress():
            nonlocal last_started_count
            started_count = len(engines)
            if started_count == last_started_count:
                return
            last_started_count = started_count
            print(
                f"[EngineInitProgress] {started_count}/{total_engines} "
                f"ready={ready_engine_count()}"
            )

        try:
            id = 0
            for engine_setting in engine_settings:

                for _ in range(engine_setting['multi']):

                    thread_settings = ThreadSettings(
                        thread_id              = id,
                        engine_path            = engine_setting["path"],
                        engine_nodes           = engine_setting['nodes'],
                        readyok                = False,
                        engine_multipv         = max(1, int(engine_setting.get('multipv', global_settings.multipv))),
                        engine_multipv_delta   = max(0, int(engine_setting.get('multipv_delta', global_settings.multipv_delta))),
                    )
                    id += 1

                    print(f"  engine {id} , start .. path = {thread_settings.engine_path}")
                    engine = Engine(global_settings, thread_settings)
                    engines.append(engine)
                    engine.isready()

                    # ここでsleepしとかないと、ssh接続が切断されうる。
                    time.sleep(0.3)
                    report_engine_launch_progress()

            # 全エンジンがreadyokになるのを待つ
            last_ready_count = -1
            while True:
                for engine in engines:
                    if engine.thread_settings.ready_error is not None or not engine.is_process_alive():
                        detail = engine.thread_settings.ready_error or f"process exited: {engine.return_code()}"
                        raise RuntimeError(f"engine initialization failed: {detail}")
                ready_count = ready_engine_count()
                if ready_count != last_ready_count:
                    if ready_count == total_engines:
                        print(f"[EngineInitDone] {ready_count}/{total_engines}")
                    else:
                        print(f"[EngineReadyProgress] {ready_count}/{total_engines}")
                    last_ready_count = ready_count
                if ready_count == total_engines:
                    break
                time.sleep(1)

        except Exception:
            global_settings.quit = True
            for engine in engines:
                if engine.is_process_alive():
                    try:
                        engine.engine.terminate()
                    except OSError:
                        pass
            for engine in engines:
                try:
                    engine.engine.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    engine.engine.kill()
                    engine.engine.wait()
                if engine.engine.stdin:
                    engine.engine.stdin.close()
                if engine.engine.stdout:
                    engine.engine.stdout.close()
            raise

        print("all engines are ready.")

        self.engines = engines
        print(f"[EngineAlive] {total_engines}/{total_engines}")
        self.engine_alive_monitor_thread = Thread(target=self.engine_alive_monitor, daemon=True)
        self.engine_alive_monitor_thread.start()

    def engine_alive_count(self)->int:
        return sum(1 for engine in self.engines if engine.thread_settings.alive)

    def report_engine_alive(self, dead_engine:Engine|None = None):
        details : list[str] = []
        with self.engine_alive_lock:
            for engine in self.engines:
                if engine.thread_settings.alive and not engine.is_process_alive():
                    engine.thread_settings.alive = False
                    details.append(
                        f"dead={engine.thread_settings.thread_id} "
                        f"return_code={engine.return_code()}"
                    )

            alive = self.engine_alive_count()
            if alive == self.engine_alive_last_reported and not details:
                return
            self.engine_alive_last_reported = alive

        if dead_engine is not None and not details:
            details.append(
                f"dead={dead_engine.thread_settings.thread_id} "
                f"return_code={dead_engine.return_code()}"
            )
        detail_text = "" if not details else " " + " ".join(details)
        print(f"[EngineAlive] {alive}/{self.engine_alive_total}{detail_text}")

    def engine_alive_monitor(self):
        while not self.global_settings.quit:
            self.report_engine_alive()
            time.sleep(ENGINE_ALIVE_CHECK_INTERVAL)

    def reached_max_book_ply(self, ply:int, max_book_ply:int|None = None)->bool:
        limit = self.book_miner_settings.max_book_ply if max_book_ply is None else max_book_ply
        return ply >= limit

    def print_reached_max_book_ply(self, sfen:Sfen, ply:int, max_book_ply:int|None = None):
        limit = self.book_miner_settings.max_book_ply if max_book_ply is None else max_book_ply
        print(
            "max_book_ply reached. "
            f"ply = {ply}, max_book_ply = {limit}, "
            f"sfen = {sfen}"
        )

    def engine_test(self):
        """
        エンジンのテストコード
        """
        engine = self.engines[0]
        engine.send_newgame()
        moveinfos = engine.go(SFEN_START, 1.0)
        position_info = PositionInfo( moveinfos , 1)
        dump_position(SFEN_START, position_info)


    def think_sfen_once(self, book:Book, engine:Engine, sfen:Sfen, ply:int, last_thinking_ply:int, visited:set[Sfen], max_book_ply:int|None = None):
        """
        1局面について、未思考なら思考してbookにマージする。
        """
        global CALL_COUNT, LAST_REPORT

        current_sfen = sfen
        current_sfen_f = flipped_sfen(current_sfen)
        limit = self.book_miner_settings.max_book_ply if max_book_ply is None else max_book_ply

        if self.reached_max_book_ply(ply, limit):
            self.print_reached_max_book_ply(current_sfen, ply, limit)
            return None, current_sfen, last_thinking_ply, TASK_RESULT_DONE, False

        with book.lock:
            if current_sfen in visited:
                known = book.body.get(current_sfen) or book.body.get(current_sfen_f)
                if known is not None and ply < known.ply:
                    known.ply = ply
                    book.mark_modified()
                return None, current_sfen, last_thinking_ply, TASK_RESULT_DONE, False

            if current_sfen in book.searching_sfens or current_sfen_f in book.searching_sfens:
                # 他のスレッドが探索中なので、このtaskはqueue末尾へ戻して後で再試行する。
                return None, current_sfen, last_thinking_ply, TASK_RESULT_DEFERRED, False

            visited.add(current_sfen)
            position_info, flipped = find_considered_book_position_with_flip(book, current_sfen)
            if flipped:
                current_sfen = current_sfen_f

            if position_info is not None and ply < position_info.ply:
                position_info.ply = ply
                book.mark_modified()

            book.searching_sfens.add(current_sfen)

        try:
            searched = False
            if not position_info or not has_considered(position_info):
                searched = True
                # 同じエンジンが1手前を探索していれば設定した倍率を使う。
                # ⇨ 途中で合流した場合、1手前で探索してるとは限らない。last_thinking_plyを用いるように変更する。
                node_ratio = self.book_miner_settings.consecutive_node_ratio if last_thinking_ply + 1 == ply else 1.0

                # この局面について探索するのでこれをログに出力しておく。
                print(f"[{engine.thread_settings.thread_id}] {current_sfen} {ply} , {node_ratio}")

                position_info_new = engine.go(current_sfen, node_ratio, ply)
                searched_nodes = engine.last_go_searched_nodes
                last_thinking_ply = ply # この局面で思考したので更新する。
                if not position_info_new:
                    if self.global_settings.from_gui:
                        with book.lock:
                            book_position_count = len(book.body)
                        self.report_mining_progress(book_position_count, searched_nodes=searched_nodes)
                    return None, current_sfen, last_thinking_ply, TASK_RESULT_DONE, True
                book_position_count = None

                with book.lock:
                    changed = False
                    if position_info:
                        # 新規局面ではないので、マージ。
                        for moveinfo_new in position_info_new:
                            for moveinfo in position_info.moveinfos:
                                if moveinfo_new.move == moveinfo.move:
                                    if moveinfo.eval != moveinfo_new.eval or moveinfo.depth != moveinfo_new.depth:
                                        moveinfo.eval = moveinfo_new.eval
                                        moveinfo.depth = moveinfo_new.depth
                                        changed = True
                                    break
                            else:
                                position_info.moveinfos.append(moveinfo_new)
                                changed = True
                    else:
                        # 新規局面なので定跡にそのまま追加
                        position_info = PositionInfo(position_info_new, ply)
                        book.body[current_sfen] = position_info
                        changed = True

                    # できればbestな順で掘りたいので、evalで降順に並び替える。
                    # valueがないところは、VALUE_MIN扱い。
                    position_info.moveinfos.sort(key=lambda x: x.eval if x.eval is not None else VALUE_MIN, reverse=True)
                    if changed:
                        book.mark_modified()
                    book_position_count = len(book.body)

                    if not self.global_settings.from_gui:
                        # CLIでは従来通り、探索呼び出し回数を10分ごとに出力する。
                        CALL_COUNT += 1
                        now = time.time()
                        if now - LAST_REPORT >= 600:
                            print(f"過去10分の呼び出し回数: {CALL_COUNT}")
                            CALL_COUNT = 0
                            LAST_REPORT = now

                if self.global_settings.from_gui and book_position_count is not None:
                    self.report_mining_progress(book_position_count, searched_nodes=searched_nodes)

            return position_info, current_sfen, last_thinking_ply, TASK_RESULT_DONE, searched

        finally:
            with book.lock:
                book.searching_sfens.discard(current_sfen)

    def get_book_position_info(self, book:Book, sfen:Sfen, ply:int|None = None)->tuple[PositionInfo | None, bool]:
        """
        book上の局面情報を返す。flip側でhitしたときは第2戻り値をTrueにする。
        """
        with book.lock:
            position, flipped = find_considered_book_position_with_flip(book, sfen)
            if position is None:
                return None, False
            if ply is not None and ply < position.ply:
                position.ply = ply
                book.mark_modified()
            return position, flipped

    def get_book_move_eval(self, book:Book, sfen:Sfen, move:MoveStr)->Eval:
        """
        book上でsfenからmoveを指したときの評価値を返す。
        moveがbookに無い、または評価値が無い場合はNoneを返す。
        """
        position_info, flipped_bookhit = self.get_book_position_info(book, sfen)
        if position_info is None:
            return None

        book_move = flipped_move(move) if flipped_bookhit else move
        for moveinfo in position_info.moveinfos:
            if moveinfo.move == book_move:
                return moveinfo.eval

        return None

    def position_command_hits_searching_sfen(self, book:Book, position_cmd:PositionStr, max_book_ply:int,
                                            previous_path:set[Sfen]|None = None)->bool:
        """
        `startpos moves ...` の明示手順上に、他workerが探索中の局面があるかを先読みする。
        ここで検出できてもraceは残るので、到達時の探索中判定も残す。
        """
        sfen, moves = parse_position_string(position_cmd)
        board = cshogi.Board(sfen) # type:ignore
        sfens : list[Sfen] = []
        path_visited : set[Sfen] = set(previous_path or ())

        for move in moves:
            current_sfen, ply = trim_sfen_ply(board.sfen())
            if current_sfen in path_visited:
                break
            path_visited.add(current_sfen)
            if self.reached_max_book_ply(ply, max_book_ply):
                break
            sfens.append(current_sfen)
            checked_push_usi(board, move, context=position_cmd)
        else:
            leaf_sfen, leaf_ply = trim_sfen_ply(board.sfen())
            if leaf_sfen not in path_visited and not self.reached_max_book_ply(leaf_ply, max_book_ply):
                sfens.append(leaf_sfen)

        with book.lock:
            for current_sfen in sfens:
                current_sfen_f = flipped_sfen(current_sfen)
                if current_sfen in book.searching_sfens or current_sfen_f in book.searching_sfens:
                    return True

        return False

    def start_thinking(self, book:Book, engine:Engine, task:Task):
        """
        スレッドを生成して呼び出される。
        engineを用いて、sfenの局面から開始して思考していく。
        """
        sfen        = task.sfen
        ply         = task.ply
        eval_limit  = task.eval_limit
        max_book_ply = task.max_book_ply

        engine.send_newgame()

        # 開始時の手数を保存しておく。開始局面の次以降は探索nodeを減らす。
        last_thinking_ply = PLY_MIN

        # `e`コマンドでbest lineを延長して掘る時の残り手数
        rest_ply = task.book_extend_ply

        # `eb`コマンドでMultiPV上位手をbranch展開する残り手数。
        branch_width = task.branch_width
        branch_depth = task.branch_depth
        branch_task = branch_width > 0
        branch_extension = False

        # 現在探索中の局面
        current_sfen = sfen

        # 千日手を防ぐために自分が訪問した局面だけ持っておく。
        visited : set[Sfen] = set()
        path_visited : set[Sfen] = set()

        if task.resume is not None and task.resume.best_line:
            resume = task.resume
            current_sfen, ply = trim_sfen_ply(resume.position_cmd)
            rest_ply = resume.rest_ply
            branch_depth = resume.branch_depth
            last_thinking_ply = (resume.last_thinking_ply
                                 if resume.engine_id == engine.thread_settings.thread_id else PLY_MIN)
            branch_extension = resume.branch_extension
            if branch_extension:
                branch_task = False
            visited = resume.visited
            path_visited = resume.path_visited
            task.resume = None

        while True:

            if branch_task and branch_depth <= 0:
                branch_task = False
                branch_extension = True
                rest_ply = task.book_extend_ply

            if not branch_task and rest_ply == 0:
                break

            # 棋譜で通った局面への再到達も千日手として打ち切る。
            if current_sfen in path_visited:
                return TASK_RESULT_DONE
            original_sfen = current_sfen

            # 現局面を必要なら思考する。
            try:
                position_info, current_sfen, last_thinking_ply, status, searched = self.think_sfen_once(book, engine, current_sfen, ply, last_thinking_ply, visited, max_book_ply)
            except Exception:
                if engine.connection_broken or not engine.is_process_alive():
                    visited.discard(current_sfen)
                    task.resume = TaskResume(True, f"sfen {current_sfen} {ply}", rest_ply, branch_depth,
                                             last_thinking_ply, engine.thread_settings.thread_id, visited, path_visited, branch_extension)
                raise
            if status == TASK_RESULT_DEFERRED:
                task.resume = TaskResume(True, f"sfen {current_sfen} {ply}", rest_ply, branch_depth,
                                         last_thinking_ply, engine.thread_settings.thread_id, visited, path_visited, branch_extension)
                return TASK_RESULT_DEFERRED
            if position_info is None:
                return TASK_RESULT_DONE
            if current_sfen != original_sfen:
                visited = {flipped_sfen(sfen) for sfen in visited}
                path_visited = {flipped_sfen(sfen) for sfen in path_visited}
            # 次の局面を辿る。
            # ここから先は棋譜で指定された経路ではなく、BookMinerがbest lineを伸ばす。
            # そのため、bestがeval_limitを超えていたら、ここで延長を止める。
            candidate_moves = self.get_thinking_candidate_moves(
                position_info,
                eval_limit,
                branch_width if branch_task else None,
                book, f"{current_sfen} {ply}",
            )

            if not candidate_moves:
                # 条件に当てはまる指し手が見つからなかったので、これ以上掘り進めない。
                return TASK_RESULT_DONE

            if branch_task:
                next_branch_depth = branch_depth - 1
                self.put_branch_tasks(
                    task,
                    current_sfen,
                    ply,
                    candidate_moves[1:],
                    next_branch_depth,
                )

                move = candidate_moves[0]
                board = cshogi.Board(current_sfen)
                checked_push_usi(board, move, context=current_sfen)
                current_sfen = trim_sfen(board.sfen())
                branch_depth = next_branch_depth
                ply += 1
                continue

            board = cshogi.Board(current_sfen)
            for move in candidate_moves:

                checked_push_usi(board, move, context=current_sfen)
                next_sfen = trim_sfen(board.sfen())

                current_sfen = next_sfen
                rest_ply -= 1
                break # best_moveがeval_limitの範囲である限り辿っていくだけ
            else:
                # 条件に当てはまる指し手が見つからなかったので、これ以上掘り進めない。
                return TASK_RESULT_DONE
            
            ply += 1

        return TASK_RESULT_DONE


    def start_thinking_position(self, book:Book, engine:Engine, task:Task):
        """
        `startpos moves ...` 形式の1行を、棋譜の指し手通りに辿って掘る。
        DB上の定跡木から外へ出る枝ではeval_limitを見て、条件を満たす場合だけ先へ進む。
        棋譜末端まで到達できたら、そこからtask.book_extend_plyだけbest lineを掘る。
        """
        if task.position_cmd is None:
            return TASK_RESULT_DONE
        if task.resume is not None and task.resume.best_line:
            return self.start_thinking(book, engine, task)

        eval_limit = task.eval_limit
        max_book_ply = task.max_book_ply
        branch_width = task.branch_width
        branch_depth = task.branch_depth
        branch_task = branch_width > 0
        position_cmd = task.resume.position_cmd if task.resume is not None else task.position_cmd
        if self.position_command_hits_searching_sfen(
                book, position_cmd, max_book_ply, task.resume.path_visited if task.resume is not None else None):
            return TASK_RESULT_DEFERRED

        sfen, moves = parse_position_string(position_cmd)
        board = cshogi.Board(sfen) # type:ignore

        engine.send_newgame()

        visited : set[Sfen] = set()
        path_visited : set[Sfen] = set()
        last_thinking_ply = PLY_MIN
        if task.resume is not None:
            resume = task.resume
            branch_depth = resume.branch_depth
            last_thinking_ply = (resume.last_thinking_ply
                                 if resume.engine_id == engine.thread_settings.thread_id else PLY_MIN)
            visited = resume.visited
            path_visited = resume.path_visited
            task.resume = None

        for move_index, move in enumerate(moves):
            current_sfen, ply = trim_sfen_ply(board.sfen())
            if current_sfen in path_visited:
                return TASK_RESULT_DONE
            path_visited.add(current_sfen)

            if self.reached_max_book_ply(ply, max_book_ply):
                self.print_reached_max_book_ply(current_sfen, ply, max_book_ply)
                return TASK_RESULT_DONE

            # 現局面が未思考なら、棋譜上の局面としてbookに取り込む。
            position_info, _ = self.get_book_position_info(book, current_sfen, ply)
            searched = False
            branch_sfen = current_sfen
            if position_info is None or not has_considered(position_info):
                try:
                    position_info, branch_sfen, last_thinking_ply, status, searched = self.think_sfen_once(book, engine, current_sfen, ply, last_thinking_ply, visited, max_book_ply)
                except Exception:
                    if engine.connection_broken or not engine.is_process_alive():
                        visited.discard(current_sfen)
                        path_visited.discard(current_sfen)
                        remaining = f"sfen {board.sfen()} moves {' '.join(moves[move_index:])}"
                        task.resume = TaskResume(False, remaining, 0, branch_depth, last_thinking_ply,
                                                 engine.thread_settings.thread_id, visited, path_visited)
                    raise
                if status == TASK_RESULT_DEFERRED:
                    path_visited.discard(current_sfen)
                    remaining = f"sfen {board.sfen()} moves {' '.join(moves[move_index:])}"
                    task.resume = TaskResume(False, remaining, 0, branch_depth, last_thinking_ply,
                                             engine.thread_settings.thread_id, visited, path_visited)
                    return TASK_RESULT_DEFERRED
                if position_info is None:
                    return TASK_RESULT_DONE

                if branch_task and searched and branch_depth > 0:
                    candidate_moves = self.get_thinking_candidate_moves(
                        position_info,
                        eval_limit,
                        branch_width,
                        book, f"{branch_sfen} {ply}",
                    )
                    if not candidate_moves:
                        branch_depth = 0
                    else:
                        inline_move = flipped_move(move) if branch_sfen != current_sfen else move
                        next_branch_depth = branch_depth - 1
                        side_moves = [
                            candidate_move
                            for candidate_move in candidate_moves
                            if candidate_move != inline_move
                        ]
                        self.put_branch_tasks(
                            task,
                            branch_sfen,
                            ply,
                            side_moves,
                            next_branch_depth,
                        )
                        branch_depth = next_branch_depth if inline_move in candidate_moves else 0

            lookahead_board = cshogi.Board(board.sfen()) # type:ignore
            checked_push_usi(lookahead_board, move, context=task.position_cmd)
            next_sfen = trim_sfen(lookahead_board.sfen())
            with book.lock:
                next_position_info, _ = find_considered_book_position_with_flip(book, next_sfen)

            # 定跡木から外に出る場合は、bestmoveの先が掘れているかで判定する。
            if next_position_info is None or not has_considered(next_position_info):
                current_position, current_flipped = self.get_book_position_info(book, current_sfen)
                if current_position is not None and peta_cut_by_eval_limit(
                        current_position, current_flipped, board.sfen(), eval_limit, book, True):
                    return TASK_RESULT_DONE

            checked_push_usi(board, move, context=task.position_cmd)

        leaf_sfen, leaf_ply = trim_sfen_ply(board.sfen())
        if leaf_sfen in path_visited:
            return TASK_RESULT_DONE
        self.get_book_position_info(book, leaf_sfen, leaf_ply)
        leaf_task = Task(
                leaf_sfen,
                leaf_ply,
                eval_limit,
                max_book_ply=max_book_ply,
                book_extend_ply=task.book_extend_ply,
                job_id=task.job_id,
                branch_width=task.branch_width,
                branch_depth=branch_depth,
            )
        leaf_task.resume = TaskResume(True, f"sfen {leaf_sfen} {leaf_ply}", task.book_extend_ply,
                                      branch_depth, PLY_MIN, engine.thread_settings.thread_id, set(), path_visited)
        try:
            return self.start_thinking(book, engine, leaf_task)
        finally:
            if leaf_task.resume is not None:
                task.resume = leaf_task.resume

    def get_thinking_candidate_moves(
        self,
        position_info:PositionInfo,
        eval_limit:int,
        move_limit:int | None = None,
        book:Book|None = None,
        sfen_with_ply:Sfen|None = None,
    )->list[MoveStr]:
        """
        best line/branchで辿ってよい候補手を、評価値条件つきで返す。
        """
        playable = [move for move in position_info.moveinfos
                    if move.move not in OPPONENT_NON_BOARD_MOVES and isinstance(move.eval, int)]
        if not playable:
            return []
        playable_position = PositionInfo(playable, position_info.ply)
        besteval, bestmove = get_best(playable_position)
        if besteval is None:
            return []
        if abs(besteval) > eval_limit and (
                book is None or sfen_with_ply is None or
                peta_cut_by_eval_limit(playable_position, False, sfen_with_ply, eval_limit, book, True)):
            return []

        moveinfos = playable if move_limit is None else playable[:move_limit]
        candidate_moves : list[MoveStr] = []
        for moveinfo in moveinfos:
            eval = moveinfo.eval
            if eval is None or (abs(eval) > eval_limit and moveinfo.move != bestmove):
                continue
            candidate_moves.append(moveinfo.move)

        return candidate_moves

    def put_branch_tasks(
        self,
        parent:Task,
        current_sfen:Sfen,
        ply:int,
        moves:list[MoveStr],
        branch_depth:int,
    ):
        for move in moves:
            side_board = cshogi.Board(current_sfen)
            checked_push_usi(side_board, move, context=current_sfen)
            side_sfen = trim_sfen(side_board.sfen())
            self.put_branch_task(
                parent,
                Task(
                    side_sfen,
                    ply + 1,
                    parent.eval_limit,
                    job_id=parent.job_id,
                    max_book_ply=parent.max_book_ply,
                    book_extend_ply=parent.book_extend_ply,
                    branch_width=parent.branch_width,
                    branch_depth=branch_depth,
                ),
            )

    """
    def parallel_think(self, book:Book, think_sfens:list[Sfen]):
        # N並列で思考対象局面を縦型探索していく。
        
        task_queue : queue.Queue[Sfen | None] = queue.Queue()
        for sfen in think_sfens:
            task_queue.put(sfen)

        def thread_func(book:Book, id:int):
            while True:
                task = task_queue.get()
                if task is None:
                    break
                self.start_thinking(book, id, task)
                task_queue.task_done()

        # 生成するスレッド数
        N = len(self.engines)

        # スレッドのリスト
        threads : list[Thread] = []
        for i in range(N):
            t = Thread(target=thread_func, args=(book, i))
            t.start()
            threads.append(t)

        task_queue.join()

        # スレッドに終了を伝える（None を N 個投入）
        for _ in range(N):
            task_queue.put(None)

        for t in threads:
            t.join()

        print("All tasks completed.")
    """

    # ============================================================
    #               Task Worker
    # ============================================================

    # 1. start_task_workers()でworker()を開始させる
    # 2. put_task()でTaskを積む
    # 3. join_task()でworkerの終了を待つ

    def start_task_workers(self, book:Book):
        # このqueueにtaskを積むとそれが処理されていく。
        self.task_queue : JobRoundRobinQueue[Task] = JobRoundRobinQueue()

        threads : list[Thread] = []
        for engine in self.engines:
            thread = Thread(target=self.worker, args = (book, engine), daemon=True)
            thread.start()
            threads.append(thread)
        self.threads = threads

    def worker(self, book:Book, engine:Engine):
        # start_task_workers()で開始されたworker

        while True:
            task : Task | None = None
            try:
                task = self.task_queue.get()

                # 局面を掘っていく。
                if task.position_cmd is not None:
                    result = self.start_thinking_position(book, engine, task)
                else:
                    result = self.start_thinking(book, engine, task)

                if result == TASK_RESULT_DEFERRED:
                    self.defer_task(task)
                    continue

                self.report_task_queue_progress(task)

            except Exception as e:
                print(f"[TaskWorkerError] Exception :{type(e).__name__}{e}\n{traceback.format_exc()}")
                engine_unavailable = engine.connection_broken or not engine.is_process_alive()
                if engine_unavailable:
                    if task is not None and not self.global_settings.quit:
                        self.task_queue.put_deferred(task)
                    engine.thread_settings.alive = False
                    self.report_engine_alive(engine)
                    break
                if task is not None:
                    self.report_task_queue_progress(task)


    def put_task(self, task:Task):
        # (taskがなければ)taskを積む
        self.task_queue.put(task)  # 満杯ならここでブロック

    def add_task_queue_progress_total(self, task:Task, added_count:int):
        if task.job_id <= 0 or added_count <= 0:
            return
        with self.task_progress_lock:
            self.task_progress_total += added_count
            job_progress = self.task_progress_jobs.get(task.job_id)
            if job_progress is not None:
                job_progress.total += added_count

    def put_branch_task(self, parent:Task, child:Task):
        self.add_task_queue_progress_total(parent, 1)
        self.put_task(child)

    def defer_task(self, task:Task):
        task.defer_count += 1
        with self.task_progress_lock:
            job_progress = self.task_progress_jobs.get(task.job_id)
            if job_progress is not None:
                job_progress.deferred += 1

        if self.global_settings.quit:
            return

        time.sleep(TASK_DEFER_SLEEP_SECONDS)
        if not self.global_settings.quit:
            self.task_queue.put_deferred(task)

    def join_task(self):
        # 全task queueのjoin待ち
        pass
        # これ実装できない。

    def start_task_queue_progress(
        self,
        job_id:int,
        added_count:int,
        path:str,
        eval_limit:int|str,
        game_ply_limit:int|str,
        book_extend_ply:str|int = DEFAULT_BOOK_EXTEND_PLY,
        branch:str = "0-0",
    ):
        book_extend_ply = str(book_extend_ply)
        with self.task_progress_lock:
            self.task_progress_total += added_count
            self.task_progress_jobs[job_id] = TaskQueueJobProgress(
                total=added_count,
                eval_limit=eval_limit,
                game_ply_limit=game_ply_limit,
                book_extend_ply=book_extend_ply,
                branch=branch,
                done_reported=added_count == 0,
                last_reported_total=added_count,
            )
            total = self.task_progress_total
            taken = self.task_progress_taken
            remaining = max(total - taken, 0)
            self.task_progress_last_report = time.time()

        print(
            f"[TaskQueueStart] {taken}/{total} "
            f"job={job_id} job_progress=0/{added_count} job_remaining={added_count} "
            f"added={added_count} remaining={remaining} path={path} "
            f"deferred=0 eval_limit={eval_limit} "
            f"game_ply_limit={game_ply_limit} book_extend_ply={book_extend_ply} "
            f"branch={branch}"
        )
        if added_count == 0:
            print(
                f"[TaskQueueJobDone] {taken}/{total} "
                f"job={job_id} job_progress=0/0 job_remaining=0 remaining={remaining} "
                f"deferred=0 eval_limit={eval_limit} "
                f"game_ply_limit={game_ply_limit} book_extend_ply={book_extend_ply} "
                f"branch={branch}"
            )
        if remaining == 0:
            print(
                f"[TaskQueueDone] {taken}/{total} "
                f"job={job_id} job_progress=0/{added_count} job_remaining=0 remaining=0 "
                f"deferred=0 eval_limit={eval_limit} "
                f"game_ply_limit={game_ply_limit} book_extend_ply={book_extend_ply} "
                f"branch={branch}"
            )

    def report_task_queue_progress(self, task:Task):
        if task.job_id <= 0:
            return
        if task.progress_reported:
            return
        task.progress_reported = True

        with self.task_progress_lock:
            self.task_progress_taken += 1
            taken = self.task_progress_taken
            total = self.task_progress_total
            job_progress = self.task_progress_jobs.get(task.job_id)
            if job_progress is None:
                job_progress = TaskQueueJobProgress(
                    total=0,
                    eval_limit=task.eval_limit,
                    game_ply_limit=task.max_book_ply,
                    book_extend_ply=str(task.book_extend_ply),
                    branch=f"{task.branch_width}-{task.branch_depth}",
                )
                self.task_progress_jobs[task.job_id] = job_progress
            job_progress.taken += 1
            if job_progress.eval_limit is None:
                job_progress.eval_limit = task.eval_limit
            if job_progress.game_ply_limit is None:
                job_progress.game_ply_limit = task.max_book_ply
            if job_progress.book_extend_ply is None:
                job_progress.book_extend_ply = str(task.book_extend_ply)
            if job_progress.branch is None:
                job_progress.branch = f"{task.branch_width}-{task.branch_depth}"
            job_taken = job_progress.taken
            job_total = job_progress.total
            job_eval_limit = job_progress.eval_limit
            job_game_ply_limit = job_progress.game_ply_limit
            job_book_extend_ply = job_progress.book_extend_ply
            job_branch = job_progress.branch
            job_deferred = job_progress.deferred
            remaining = max(total - taken, 0)
            job_remaining = max(job_total - job_taken, 0)
            should_report_job_done = (
                job_total > 0
                and job_taken >= job_total
                and not job_progress.done_reported
            )
            if should_report_job_done:
                job_progress.done_reported = True
            should_report = remaining == 0 or should_report_job_done
            if not should_report:
                return
            job_progress.last_reported_taken = job_taken
            job_progress.last_reported_total = job_total
            job_progress.last_reported_deferred = job_deferred
            self.task_progress_last_report = time.time()

        tag = "TaskQueueDone" if remaining == 0 else "TaskQueueProgress"
        print(
            f"[{tag}] {taken}/{total} "
            f"job={task.job_id} job_progress={job_taken}/{job_total} "
            f"job_remaining={job_remaining} remaining={remaining} "
            f"deferred={job_deferred} eval_limit={job_eval_limit} "
            f"game_ply_limit={job_game_ply_limit} book_extend_ply={job_book_extend_ply} "
            f"branch={job_branch}"
        )
        if should_report_job_done:
            print(
                f"[TaskQueueJobDone] {taken}/{total} "
                f"job={task.job_id} job_progress={job_taken}/{job_total} "
                f"job_remaining=0 remaining={remaining} "
                f"deferred={job_deferred} eval_limit={job_eval_limit} "
                f"game_ply_limit={job_game_ply_limit} book_extend_ply={job_book_extend_ply} "
                f"branch={job_branch}"
            )

    def task_queue_progress_reporter(self):
        while True:
            time.sleep(TASK_QUEUE_PROGRESS_INTERVAL)
            if getattr(self.global_settings, "quit", False):
                return
            self.report_periodic_task_queue_progress()

    def report_periodic_task_queue_progress(self):
        reports : list[tuple[int, int, int, int, int, int, int, int, int|str|None, int|str|None, str|None, str|None]] = []
        with self.task_progress_lock:
            total = self.task_progress_total
            taken = self.task_progress_taken
            remaining = max(total - taken, 0)
            for job_id, job_progress in self.task_progress_jobs.items():
                if job_progress.done_reported:
                    continue
                if (
                    job_progress.taken == job_progress.last_reported_taken
                    and job_progress.total == job_progress.last_reported_total
                    and job_progress.deferred == job_progress.last_reported_deferred
                ):
                    continue
                job_taken = job_progress.taken
                job_total = job_progress.total
                job_remaining = max(job_total - job_taken, 0)
                job_deferred = job_progress.deferred
                reports.append(
                    (
                        job_id,
                        taken,
                        total,
                        job_taken,
                        job_total,
                        job_remaining,
                        remaining,
                        job_deferred,
                        job_progress.eval_limit,
                        job_progress.game_ply_limit,
                        job_progress.book_extend_ply,
                        job_progress.branch,
                    )
                )
                job_progress.last_reported_taken = job_taken
                job_progress.last_reported_total = job_total
                job_progress.last_reported_deferred = job_deferred
            if reports:
                self.task_progress_last_report = time.time()

        for (
            job_id,
            taken,
            total,
            job_taken,
            job_total,
            job_remaining,
            remaining,
            job_deferred,
            job_eval_limit,
            job_game_ply_limit,
            job_book_extend_ply,
            job_branch,
        ) in reports:
            print(
                f"[TaskQueueProgress] {taken}/{total} "
                f"job={job_id} job_progress={job_taken}/{job_total} "
                f"job_remaining={job_remaining} remaining={remaining} "
                f"deferred={job_deferred} eval_limit={job_eval_limit} "
                f"game_ply_limit={job_game_ply_limit} book_extend_ply={job_book_extend_ply} "
                f"branch={job_branch}"
            )

    def report_mining_progress(self, position_count:int, searched_nodes:int = 0, force:bool = False):
        now = time.time()
        with self.mining_progress_lock:
            if searched_nodes > 0:
                self.mining_searched_positions += 1
                self.mining_total_nodes += searched_nodes
            searched_positions = self.mining_searched_positions
            total_nodes = self.mining_total_nodes
            if not force and now - self.mining_progress_last_report < MINING_PROGRESS_INTERVAL:
                return
            self.mining_progress_last_report = now

        if searched_positions > 0:
            avg_nodes = round(total_nodes / searched_positions)
            print(
                f"[MiningProgress] positions={position_count} "
                f"searched_positions={searched_positions} nodes={total_nodes} avg_nodes={avg_nodes}"
            )
        else:
            print(f"[MiningProgress] positions={position_count}")

# ============================================================
#                     helper functions
# ============================================================

# eコマンドのtask番号。(連番で増えていく)
job_counter : int = 0
job_counter_lock = Lock()

def get_job_counter()->int:
    global job_counter
    with job_counter_lock:
        job_counter += 1
        return job_counter


def get_best(infos:PositionInfo)->tuple[Eval, MoveStr]:
    """
    最善手のevalを返す。evalがすべてNoneであればNoneを返す。
    """
    bestEval : int = VALUE_MIN
    bestMove : MoveStr = "none"
    for info in infos.moveinfos:
        if info.eval is not None and bestEval < info.eval:
            bestEval = info.eval
            bestMove = info.move

    return (bestEval, bestMove) if bestEval != VALUE_MIN else (None , "none")


def has_considered(infos:PositionInfo)->bool:
    """
    思考済みの局面であるかを判定して返す。
    """
    return get_best(infos)[0] is not None

def write_to_yaneuraou_book(book:Book, save_dir:str, ply_limit:int|None = None, cancel:Event|None = None,
                            *, on_saved:Callable[[], None]|None = None)->str:
    """
    やねうら王 定跡形式で書き出す。
    """
    print(f"write yaneuraou book , save_dir = {save_dir} , ply_limit = {ply_limit if ply_limit is not None else 'all'} , sorting..")

    # C++でsortしたほうがいいわ。ここでsortするの時間かかる。
    # print("sorting..")
    # sorted_book = dict(sorted(book.items()))  # キーの昇順
    # print("..finish.")
    # ⇨ sort済みにして、NOEつけて書き出すことも考えられるか…。まあいいや。
	#					// 2行目には
	#					// # NOE:258
    # のようにレコード数を書き出す。

    path = (save_book_backup(book, save_dir, ply_limit, cancel) if on_saved is None
            else save_book_backup(book, save_dir, ply_limit, cancel, on_saved=on_saved))
    print(f"write path = {path}")
    print(f"..w command write has done. path = {path}")
    return path


def bfs_for_ply(book:Book):
    """
    bfsして手数を記入していく。
    """
    print("bfs for ply")

    visited : set[Sfen] = set()
    next_queue : list[Sfen] = [SFEN_START]

    ply = 1
    # 書き出した局面数
    c = 0

    while next_queue:
        # 訪問済みの局面を除外して重複を除去しておく。
        next_queue = list({sfen for sfen in next_queue if sfen not in visited})

        print(f"bfs ply = {ply} , num = {len(next_queue)}")

        sfen_queue = next_queue
        next_queue = []

        for sfen in sfen_queue:
            with book.lock:
                position_info = book.body.get(sfen)
                if position_info is None:
                    continue
                if position_info.ply != ply:
                    position_info.ply = ply
                    book.mark_modified()
            visited.add(sfen)
            c += 1

            # 指し手を辿る。
            board = cshogi.Board(sfen)

            # すべての合法手を辿る。
            for move in board.legal_moves:

                board.push(move)

                # 1手進めた局面が定跡本体に存在しないなら駄目っぽ。
                next_sfen = trim_sfen(board.sfen())

                with book.lock:
                    if next_sfen in book.body:
                        if next_sfen not in visited:
                            next_queue.append(next_sfen)
                    else:
                        next_sfen_f = flipped_sfen(next_sfen)
                        if next_sfen_f in book.body and next_sfen_f not in visited:
                            next_queue.append(next_sfen_f)
                board.pop()

        ply += 1

    print(f"..bsf for ply done. {c} positions.")


def parse_book_move_line(line:str, normalize_eval:bool = True)->MoveInfo:
    if ',' in line:
        parts = [part.strip() for part in line.split(',')]
        move, eval_str = parts[:2]
        depth = int(parts[2]) if len(parts) >= 3 and eval_str.lower() != 'none' else 0
    else:
        parts = line.split()
        move = parts[0]
        eval_str = parts[2]
        depth = int(parts[3]) if len(parts) >= 4 and eval_str.lower() != 'none' else 0

    if eval_str.lower() == 'none':
        eval = None
    else:
        eval_raw = int(eval_str)
        eval = normalize_book_eval(eval_raw) if normalize_eval else eval_raw
    return MoveInfo(move, eval, depth)


def normalize_book_eval(eval:int)->int:
    abs_eval = abs(eval)
    sign = 1 if eval >= 0 else -1

    if abs_eval > OLD_BOOK_MATE_THRESHOLD:
        mate_distance = OLD_BOOK_VALUE_MATE - abs_eval
        return sign * (VALUE_MATE - mate_distance)

    if abs_eval > VALUE_EVAL_CLAMP:
        return sign * VALUE_MATE

    return eval


def parse_noe_line(line:str)->int|None:
    """やねうら王定跡ヘッダーの # NOE:<positions> を読む。"""
    if not line.startswith('#'):
        return None
    body = line[1:].strip()
    if not body.startswith('NOE:'):
        return None
    try:
        return int(body.split(':', 1)[1].strip())
    except ValueError:
        return None


def estimate_book_position_count_from_name(path:str)->int|None:
    """BookMiner backup / peta book のファイル名末尾の _N.db / _N.ybb から局面数を読む。"""
    filename = os.path.basename(path)
    for prefix in (BOOK_DB_NAME, PETA_BOOK_DB_NAME):
        pattern = rf"^{re.escape(prefix)}-\d{{14}}_(\d+)(?:\.db|\.ybb)$"
        match = re.fullmatch(pattern, filename)
        if match is not None:
            return int(match.group(1))
    return None


def print_book_read_start(path:str, total:int|None):
    print(f"[BookReadStart] 0/{book_progress_total_text(total)} path={path}")


def print_book_read_progress(count:int, total:int|None):
    print(f"[BookReadProgress] {count}/{book_progress_total_text(total)}")


def print_book_read_done(path:str, count:int, total:int|None):
    print(f"[BookReadDone] {count}/{book_progress_total_text(total)} path={path}")


def read_yaneuraou_book_file(
    path:str,
    on_position:Callable[[Sfen, int, list[MoveInfo]], None],
    *,
    normalize_eval:bool = True,
    copy_moveinfos:bool = True,
    cancel:Event|None = None,
)->int:
    """
    やねうら王定跡フォーマットを読み込み、1局面ごとに on_position() を呼ぶ。
    """
    if BookLib.is_ybb_path(path):
        return read_ybb_book_file(
            path,
            on_position,
            normalize_eval=normalize_eval,
            copy_moveinfos=copy_moveinfos,
            cancel=cancel,
        )

    sfen : Sfen|None = None
    moveinfos : list[MoveInfo] = []
    ply = 0
    count = 0
    total_positions : int|None = estimate_book_position_count_from_name(path)

    print_book_read_start(path, total_positions)

    def append_to_book():
        nonlocal sfen, moveinfos, ply
        if sfen is None:
            return
        if copy_moveinfos:
            considered_moveinfos = [
                MoveInfo(moveinfo.move, moveinfo.eval, moveinfo.depth)
                for moveinfo in moveinfos
                if moveinfo.eval is not None
            ]
        else:
            # C++版と同様、未評価手は定跡の思考済みデータとして保持しない。
            considered_moveinfos = ([moveinfo for moveinfo in moveinfos if moveinfo.eval is not None]
                                    if any(moveinfo.eval is None for moveinfo in moveinfos) else moveinfos)
        if considered_moveinfos:
            on_position(sfen, ply, considered_moveinfos)
        sfen = None
        moveinfos = []
        ply = 0

    first = True
    with open(path, 'r', encoding='utf-8') as source:
        for raw_line in source:
            if cancel is not None:
                check_peta_shock_cancel(cancel)
            line = raw_line.strip()
            if not line:
                continue

            line = line.lstrip('\ufeff').lstrip()
            if not line:
                continue
            if YANEURAOU_BOOK_HEADER_V1 in line:
                first = False
                continue

            if line.startswith('//'):
                continue
            if line.startswith('#'):
                parsed_total_positions = parse_noe_line(line)
                if parsed_total_positions is not None and parsed_total_positions != total_positions:
                    total_positions = parsed_total_positions
                    print_book_read_start(path, total_positions)
                first = False
                continue

            if first:
                if not line.startswith('sfen '):
                    print("warning : illegal YaneuraOu Book Header")
                first = False

            if line.startswith('sfen '):
                append_to_book()
                count += 1
                if count % BOOK_READ_PROGRESS_INTERVAL == 0:
                    print_book_read_progress(count, total_positions)
                sfen, ply = trim_sfen_ply(line)
            else:
                if sfen is None:
                    raise ValueError(f"book move before first sfen: {path}: {line}")
                moveinfos.append(parse_book_move_line(line, normalize_eval))

    append_to_book()
    print_book_read_done(path, count, total_positions)
    return count


def read_ybb_book_file(
    path:str,
    on_position:Callable[[Sfen, int, list[MoveInfo]], None],
    *,
    normalize_eval:bool = True,
    copy_moveinfos:bool = True,
    cancel:Event|None = None,
)->int:
    """
    CommonLib の .ybb reader から BookMiner 内部形式へ変換して読み込む。
    .db は旧フォーマット互換のため BookMiner 側の既存パーサを使う。
    """
    total_positions, _flags = BookLib.read_ybb_header(Path(path))
    count = 0
    print_book_read_start(path, total_positions)

    for sfen_with_ply, book_moves in BookLib.read_yaneuraou_book_blocks(path):
        if cancel is not None:
            check_peta_shock_cancel(cancel)
        count += 1
        if count % BOOK_READ_PROGRESS_INTERVAL == 0:
            print_book_read_progress(count, total_positions)

        sfen, ply = trim_sfen_ply(sfen_with_ply)
        moveinfos = [
            MoveInfo(
                book_move.move,
                normalize_book_eval(book_move.value) if normalize_eval else book_move.value,
                book_move.depth,
            )
            for book_move in book_moves
        ]
        if not moveinfos:
            continue
        on_position(
            sfen,
            ply,
            [
                MoveInfo(moveinfo.move, moveinfo.eval, moveinfo.depth)
                for moveinfo in moveinfos
            ] if copy_moveinfos else moveinfos,
        )

    print_book_read_done(path, count, total_positions)
    return count


def merge_moveinfos(position_info:PositionInfo, moveinfos:list[MoveInfo]):
    for moveinfo_new in moveinfos:
        for move_info in position_info.moveinfos:
            if move_info.move == moveinfo_new.move:
                if moveinfo_new.eval is not None:
                    move_info.eval = moveinfo_new.eval
                    move_info.depth = moveinfo_new.depth
                break
        else:
            position_info.moveinfos.append(MoveInfo(moveinfo_new.move, moveinfo_new.eval, moveinfo_new.depth))
    position_info.moveinfos.sort(key=lambda move: move.eval if move.eval is not None else float('-inf'), reverse=True)


def unique_loaded_moveinfos(moveinfos:list[MoveInfo], ply:int)->list[MoveInfo]:
    if len(moveinfos) < 2:
        return moveinfos
    if len({move.move for move in moveinfos}) == len(moveinfos):
        moveinfos.sort(key=lambda move: move.eval if move.eval is not None else float('-inf'), reverse=True)
        return moveinfos
    position = PositionInfo([], ply)
    merge_moveinfos(position, moveinfos)
    return position.moveinfos


def flip_book_move(move:MoveStr)->MoveStr:
    # 特殊手は盤面上の移動ではないため、先後を反転しても変わらない。
    return move if move in OPPONENT_NON_BOARD_MOVES else flipped_move(move)


def read_yaneuraou_book(book:Book, path:str):
    """
    やねうら王 定跡形式を読み込む。
    """
    print(f"read yaneuraou book , path = {path}")

    def append_position(sfen:Sfen, ply:int, moveinfos:list[MoveInfo]):
        if sfen in book.body:
            # 定跡本体に見つかったので、指し手のみ追加登録する。
            merge_moveinfos(book.body[sfen], moveinfos)
            book.body[sfen].ply = min(book.body[sfen].ply, ply)
        else:
            # flipped sfenのほうも調べる。
            sfen_f = flipped_sfen(sfen)
            if sfen_f in book.body:
                moveinfos_f = [MoveInfo(flip_book_move(moveinfo.move), moveinfo.eval, moveinfo.depth) for moveinfo in moveinfos]
                merge_moveinfos(book.body[sfen_f], moveinfos_f)
                book.body[sfen_f].ply = min(book.body[sfen_f].ply, ply)
            else:
                # 定跡本体に見つからなかったので、新規局面として登録する。
                copied = [MoveInfo(moveinfo.move, moveinfo.eval, moveinfo.depth) for moveinfo in moveinfos]
                book.body[sfen] = PositionInfo(unique_loaded_moveinfos(copied, ply), ply)

    with book.lock:
        read_yaneuraou_book_file(path, append_position)

    print(f"..read yaneuraou book done..len(book) = {len(book.body)}.")


def read_bookminer_backup(book:Book, path:str):
    """
    BookMiner自身が book/backup/ に書き出した通常定跡DBを高速に読み込む。
    正規形と仮定し、flip merge と評価値の旧形式補正は行わない。
    """
    read_regular_book_fast(book, path, "BookMiner backup book")


def read_regular_book_fast(book:Book, path:str, label:str, cancel:Event|None = None):
    """
    正規形と仮定できる通常定跡DBを高速に読み込む。
    flip merge と評価値の旧形式補正は行わない。
    """
    print(f"read {label} , path = {path}")

    def append_position(sfen:Sfen, ply:int, moveinfos:list[MoveInfo]):
        if cancel is not None:
            check_peta_shock_cancel(cancel)
        position = book.body.get(sfen)
        if position is None:
            book.body[sfen] = PositionInfo(unique_loaded_moveinfos(moveinfos, ply), ply)
        else:
            merge_moveinfos(position, moveinfos)
            position.ply = min(position.ply, ply)

    with book.lock:
        kwargs = {'normalize_eval': False, 'copy_moveinfos': False}
        if cancel is not None:
            kwargs['cancel'] = cancel
        read_yaneuraou_book_file(path, append_position, **kwargs)

    print(f"..read {label} done..len(book) = {len(book.body)}.")


# `peta_read`コマンドで読み込まれた定跡ファイル
peta_book = Book()


def sort_timestamped_backup_paths(paths:list[str], prefix:str):
    def backup_order(path:str):
        filename = os.path.basename(path)
        prefix_length = len(prefix) + 1
        timestamp = filename[prefix_length:prefix_length + 14]
        if (len(timestamp) == 14 and timestamp.isascii() and timestamp.isdigit()
                and filename[prefix_length + 14:prefix_length + 15] in ('_', '.')):
            try:
                modified = os.stat(path).st_mtime_ns
            except OSError:
                modified = 0
            return filename[:prefix_length + 14], modified, filename
        return filename, 0, filename

    paths.sort(key=backup_order)


def collect_book_backup_paths()->list[str]:
    paths : list[str] = []
    if not os.path.isdir(BOOK_BACKUP_DIR):
        return paths

    for filename in os.listdir(BOOK_BACKUP_DIR):
        if not filename.startswith(f"{BOOK_DB_NAME}-"):
            continue
        if not is_supported_peta_book_path(filename):
            continue
        if "_ply" in filename:
            continue
        path = os.path.join(BOOK_BACKUP_DIR, filename)
        if os.path.isfile(path):
            paths.append(path)

    sort_timestamped_backup_paths(paths, BOOK_DB_NAME)
    return paths


def legacy_book_backup_path()->str:
    return os.path.join(BOOK_BACKUP_DIR, f"{BOOK_DB_NAME}.db")


def get_latest_book_backup_or_none()->str|None:
    """
    book/backup/ にある最新の通常バックアップを返す。
    ply制限つきの `*_plyN` は、部分書き出しなので自動選択から除外する。
    `book/backup/book_miner.db` は、通常バックアップが1つも無いときだけ読む。
    """
    paths = collect_book_backup_paths()
    if paths:
        return paths[-1]

    legacy_path = legacy_book_backup_path()
    if os.path.isfile(legacy_path):
        return legacy_path

    return None


def get_latest_book_backup()->str:
    path = get_latest_book_backup_or_none()
    if path is None:
        raise Exception(f"book backup file not found : {BOOK_BACKUP_DIR}/{BOOK_DB_NAME}-*.db or *.ybb")
    return path


def collect_peta_book_paths()->list[str]:
    paths : list[str] = []
    if not os.path.isdir(BOOK_BACKUP_DIR):
        return paths

    for filename in os.listdir(BOOK_BACKUP_DIR):
        if not filename.startswith(f"{PETA_BOOK_DB_NAME}-"):
            continue
        if not is_supported_peta_book_path(filename):
            continue
        path = os.path.join(BOOK_BACKUP_DIR, filename)
        if os.path.isfile(path):
            paths.append(path)

    sort_timestamped_backup_paths(paths, PETA_BOOK_DB_NAME)
    return paths


def get_latest_peta_book()->str:
    paths = collect_peta_book_paths()
    if not paths:
        raise Exception(f"peta book file not found : {BOOK_BACKUP_DIR}/{PETA_BOOK_DB_NAME}-*.db or *.ybb")
    return paths[-1]


def is_supported_peta_book_path(path:str)->bool:
    return os.path.splitext(path)[1].lower() in (".db", ".ybb")


def ensure_supported_peta_book_path(path:str, label:str):
    if not is_supported_peta_book_path(path):
        raise Exception(f"{label} must be .db or .ybb : {path}")


def load_latest_book_backup(book:Book):
    path = get_latest_book_backup_or_none()
    if path is None:
        print(f"book backup file not found. start with empty book. dir = {BOOK_BACKUP_DIR}")
        return

    load_book(book, path, fast=True)


def resolve_peta_source_book_path(path:str|None)->str:
    """
    peta_shockの変換元となる通常のやねうら王定跡DBを返す。
    path省略時は、最新の通常バックアップを用いる。
    """
    if path is None:
        latest = get_latest_book_backup()
        ensure_supported_peta_book_path(latest, "peta source book")
        return latest

    candidates = [
        path,
        os.path.join(BOOK_DIR, path),
    ]

    for candidate in candidates:
        if os.path.isfile(candidate):
            ensure_supported_peta_book_path(candidate, "peta source book")
            return candidate

    raise Exception(f"peta source book not found : {path}")


def resolve_peta_book_path(path:str|None)->str:
    """
    peta_readで読み込むpeta_shock済み定跡DBを返す。
    path省略時は、book/backup/ の最新 peta_book を用いる。
    """
    if path is None:
        latest = get_latest_peta_book()
        ensure_supported_peta_book_path(latest, "peta book")
        return latest

    candidates = [
        path,
        os.path.join(BOOK_DIR, path),
    ]

    for candidate in candidates:
        if os.path.isfile(candidate):
            ensure_supported_peta_book_path(candidate, "peta book")
            return candidate

    raise Exception(f"peta book not found : {path}")


def parse_regular_book_backup_name(path:str)->tuple[str,int]|None:
    """
    book_miner-YYYYMMDDHHMMSS_N.db / .ybb から timestamp と局面数を取り出す。
    peta book はこの2つを引き継いだ名前にする。
    """
    filename = os.path.basename(path)
    pattern = rf"^{re.escape(BOOK_DB_NAME)}-(\d{{14}})_(\d+)(?:\.db|\.ybb)$"
    match = re.fullmatch(pattern, filename, flags=re.IGNORECASE)
    if match is None:
        return None
    return match.group(1), int(match.group(2))


def peta_book_backup_path_from_source(source_book_path:str)->str:
    extension = os.path.splitext(source_book_path)[1].lower()
    if extension not in (".db", ".ybb"):
        extension = BOOK_BACKUP_EXTENSION

    parsed = parse_regular_book_backup_name(source_book_path)
    if parsed is None:
        return os.path.join(BOOK_BACKUP_DIR, f"{PETA_BOOK_DB_NAME}-{make_time_stamp()}{extension}")

    timestamp, position_count = parsed
    return os.path.join(BOOK_BACKUP_DIR, f"{PETA_BOOK_DB_NAME}-{timestamp}_{position_count}{extension}")


def to_book_dir_relative_path(path:str)->str:
    """
    makebook peta_shock は BookDir からの相対pathを受け取るので、
    Python側の `book/` 配下の実ファイルを BookDir 相対pathへ変換する。
    """
    book_dir_abs = os.path.abspath(BOOK_DIR)
    path_abs = os.path.abspath(path)
    rel = os.path.relpath(path_abs, book_dir_abs)
    if rel == os.pardir or rel.startswith(os.pardir + os.sep):
        raise Exception(f"peta source book must be under {BOOK_DIR} : {path}")
    return rel.replace(os.sep, '/')


def is_yaneuraou_progress_bar_line(line:str)->bool:
    line = line.strip()
    if not line.startswith("0% [") or not line.endswith("] 100%"):
        return False

    bar = line[len("0% ["):-len("] 100%")]
    return bool(bar) and all(ch == "." for ch in bar)


def run_peta_shock_makebook(source_book_path:str, settings:BookMinerSettings|None = None, cancel:Event|None = None)->str:
    extension = os.path.splitext(source_book_path)[1]
    normalized_extension = extension.lower()
    if extension != normalized_extension and normalized_extension in ('.db', '.ybb'):
        to_book_dir_relative_path(source_book_path)
        check_peta_shock_cancel(cancel)
        # やねうら王の形式判定は小文字拡張子を要求する。巨大な定跡をコピーせず渡す。
        with tempfile.TemporaryDirectory(prefix='.peta-source-', dir=os.path.dirname(os.path.abspath(source_book_path))) as directory:
            alias = os.path.join(directory, 'source' + normalized_extension)
            try:
                os.link(source_book_path, alias)
            except OSError as exc:
                raise RuntimeError(f'cannot create peta source hard link; rename the source extension to lowercase: {source_book_path}') from exc
            return _run_peta_shock_makebook(source_book_path, settings, cancel, engine_source_path=alias)
    return _run_peta_shock_makebook(source_book_path, settings, cancel)


def _run_peta_shock_makebook(source_book_path:str, settings:BookMinerSettings|None = None, cancel:Event|None = None, *, engine_source_path:str|None = None)->str:
    peta_path = peta_book_backup_path_from_source(source_book_path)
    os.makedirs(BOOK_BACKUP_DIR, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='peta-tmp-', dir=BOOK_BACKUP_DIR) as directory:
        temporary = os.path.join(directory, 'result' + os.path.splitext(peta_path)[1])
        return _run_peta_shock_with_output(source_book_path, settings, cancel, engine_source_path, peta_path, temporary)


def _run_peta_shock_with_output(source_book_path:str, settings:BookMinerSettings|None, cancel:Event|None,
                                engine_source_path:str|None, peta_path:str, peta_temp_path:str)->str:
    """
    YO-MATERIAL.exe を子プロセスとして起動し、
    makebook peta_shock で source_book_path と同じ拡張子の book/backup/peta_book-* に変換する。
    """
    script_dir = os.path.dirname(os.path.abspath(__file__))
    settings = settings or BookMinerSettings()
    engine_path = os.path.abspath(os.path.join(script_dir, settings.peta_shock_engine_path))
    if not os.path.isfile(engine_path):
        raise Exception(f"peta shock engine not found : {engine_path}")

    source_book_rel = to_book_dir_relative_path(engine_source_path or source_book_path)
    peta_temp_rel = to_book_dir_relative_path(peta_temp_path)

    makebook_command = f"makebook peta_shock {source_book_rel} {peta_temp_rel}"
    if settings.peta_shock_threads != 1:
        makebook_command += f" threads {settings.peta_shock_threads}"
    commands = [
        "setoption name BookDir value book",
        "setoption name BookFile value no_book",
        "setoption name FlippedBook value true",
        "setoption name USI_Hash value 1",
        makebook_command,
        "quit",
    ]

    print(f"start peta_shock makebook")
    print(f"engine path = {engine_path}")
    print(f"source book = {source_book_path}")
    print(f"peta book   = {peta_path}")
    print(f"command     = {makebook_command}")

    check_peta_shock_cancel(cancel)
    process = subprocess.Popen(
        [engine_path],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=script_dir,
        encoding="UTF-8",
        errors="replace",
        bufsize=1,
    )

    output_queue = queue.Queue()

    def read_output():
        try:
            assert process.stdout is not None
            for line in process.stdout:
                output_queue.put(line)
        finally:
            if process.stdout is not None:
                process.stdout.close()
            output_queue.put(None)

    Thread(target=read_output, daemon=True).start()

    def stop_process():
        if process.poll() is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                process.wait()

    assert process.stdin is not None
    try:
        for command in commands:
            process.stdin.write(command + "\n")
        process.stdin.flush()
        process.stdin.close()
    except Exception:
        try:
            process.stdin.close()
        except OSError:
            pass
        stop_process()
        if os.path.exists(peta_temp_path):
            os.remove(peta_temp_path)
        check_peta_shock_cancel(cancel)
        raise

    start_time = time.time()
    last_progress_time = start_time
    output_done = False
    reported_completion = False
    reported_error = False

    while True:
        if cancel is not None and cancel.is_set():
            stop_process()
            if os.path.exists(peta_temp_path):
                os.remove(peta_temp_path)
            raise PetaShockCancelled()
        try:
            line = output_queue.get(timeout=0.2 if cancel is not None else 1)
            if line is None:
                output_done = True
            else:
                line = line.rstrip()
                if "Making a peta-shock book has been completed." in line:
                    reported_completion = True
                if "Error!" in line:
                    reported_error = True
                if line and not is_yaneuraou_progress_bar_line(line):
                    print(f"[peta_shock] {line}")
        except queue.Empty:
            pass

        now = time.time()
        if now - last_progress_time >= PETA_SHOCK_PROGRESS_INTERVAL:
            elapsed = int(now - start_time)
            print(f"[peta_shock] running... elapsed {elapsed}s")
            last_progress_time = now

        if process.poll() is not None and output_done and output_queue.empty():
            break

    return_code = process.wait()
    if cancel is not None and cancel.is_set():
        if os.path.exists(peta_temp_path):
            os.remove(peta_temp_path)
        raise PetaShockCancelled()
    if return_code != 0 or reported_error or not reported_completion:
        if os.path.exists(peta_temp_path):
            os.remove(peta_temp_path)
        raise Exception(f"peta_shock makebook failed or did not report completion. return code = {return_code}")

    if not os.path.isfile(peta_temp_path) or os.path.getsize(peta_temp_path) == 0:
        if os.path.exists(peta_temp_path):
            os.remove(peta_temp_path)
        raise Exception(f"peta_shock makebook failed. output file was not created : {peta_temp_path}")

    os.replace(peta_temp_path, peta_path)
    print(f"..peta_shock makebook has done, path = {peta_path}")
    return peta_path


def read_peta_book(peta_book_path:str|None = None, cancel:Event|None = None):
    """
    最新または指定されたpeta_shock済み定跡DBを peta_book に読み込む。
    """
    peta_path = resolve_peta_book_path(peta_book_path)

    print(f"prepare to read peta shocked book , path = {peta_path}")
    global peta_book
    previous = peta_book
    target = Book()
    if cancel is None:
        peta_book = target
    try:
        check_peta_shock_cancel(cancel)
        if cancel is None:
            read_regular_book_fast(target, peta_path, "peta shocked book")
        else:
            read_regular_book_fast(target, peta_path, "peta shocked book", cancel)
        check_peta_shock_cancel(cancel)
    except Exception:
        peta_book = previous if cancel is not None else Book()
        print(f"[PetaBookPositions] positions={len(peta_book.body)}")
        raise
    peta_book = target
    print(f"[PetaBookPositions] positions={len(peta_book.body)}")
    print("reading the peta_book has done.")


def make_and_read_peta_book(source_book_path:str|None = None, settings:BookMinerSettings|None = None, cancel:Event|None = None):
    """
    最新または指定された通常定跡DBをpeta_shock化し、生成されたpeta_bookを読み込む。
    """
    source_book_path = resolve_peta_source_book_path(source_book_path)
    peta_path = (run_peta_shock_makebook(source_book_path, settings) if cancel is None
                 else run_peta_shock_makebook(source_book_path, settings, cancel))
    check_peta_shock_cancel(cancel)
    if cancel is None:
        read_peta_book(peta_path)
    else:
        read_peta_book(peta_path, cancel)


def write_and_read_peta_book(book:Book, reset_auto_backup_timer:Callable[[], None]|None = None, settings:BookMinerSettings|None = None, cancel:Event|None = None, emit_done:bool = True):
    """
    現在の定跡DBを書き出し、その書き出したファイルをpeta_shock化して読み込む。
    周回作業で現在のDBをpeta_bookへ反映するための一括コマンド。
    """
    print("start p command : write backup, peta_shock, and read peta book.")
    with book.lock:
        clean_source_path = book.clean_source()

    if clean_source_path is not None and os.path.isfile(clean_source_path):
        source_book_path = clean_source_path
        print(f"p command source book reused = {source_book_path}")
    else:
        source_book_path = write_to_yaneuraou_book(book, BOOK_BACKUP_DIR, cancel=cancel,
                                                   on_saved=reset_auto_backup_timer)
    print(f"p command source book = {source_book_path}")
    if cancel is None:
        make_and_read_peta_book(source_book_path, settings)
    else:
        make_and_read_peta_book(source_book_path, settings, cancel)
    print("..p command has done.")
    if emit_done:
        print("[PetaCommandDone]")


def is_refuted_move_by_peta_impact(
    source_book:Book,
    peta_position:PositionInfo,
    peta_flipped:bool,
    sfen:Sfen,
    move:MoveStr,
    peta_move_eval:int,
    eval_refutation_margin:int,
    cancel:Event|None = None,
)->bool:
    while not source_book.lock.acquire(timeout=0.01):
        check_peta_next_cancel(cancel)
    try:
        check_peta_next_cancel(cancel)
        old_position, old_flipped = find_playable_peta_position_with_flip(source_book, sfen)
        if old_position is None or not old_position.moveinfos:
            return False
        old_best, old_best_move = best_moveinfo_in_sfen_orientation(old_position, old_flipped)
        if old_best is None or find_moveinfo_by_sfen_move(old_position, move, old_flipped) is None:
            return False
    finally:
        source_book.lock.release()
    peta_old_best = find_moveinfo_by_sfen_move(peta_position, old_best_move, peta_flipped)

    if peta_old_best is None:
        return False
    if old_best_move == move:
        return False
    if not isinstance(peta_old_best.eval, int):
        return False

    return peta_move_eval - peta_old_best.eval >= eval_refutation_margin


def find_peta_next_position(peta:Book, fallback:Book|None, sfen:Sfen,
                            cancel:Event|None = None)->tuple[PositionInfo|None, bool]:
    position, flipped = find_playable_peta_position_with_flip(peta, sfen)
    if position is not None:
        return position, flipped
    if fallback is not None:
        # 掘削スレッドが更新する通常DBは、ロック中に局面単位でコピーする。
        while not fallback.lock.acquire(timeout=0.01):
            check_peta_next_cancel(cancel)
        try:
            check_peta_next_cancel(cancel)
            normal, normal_flipped = find_playable_peta_position_with_flip(fallback, sfen)
            if normal is not None:
                moves = [MoveInfo(m.move, m.eval, m.depth) for m in normal.moveinfos
                         if m.move not in OPPONENT_NON_BOARD_MOVES and isinstance(m.eval, int)]
                moves.sort(key=lambda m: m.eval if isinstance(m.eval, int) else -float('inf'), reverse=True)
                if moves:
                    return PositionInfo(moves, normal.ply), normal_flipped
        finally:
            fallback.lock.release()
    return position, flipped


def peta_cut_by_eval_limit(position:PositionInfo, flipped:bool, sfen_with_ply:Sfen,
                           eval_limit:int|None, normal_book:Book|None = None,
                           normal_position:bool = False, cancel:Event|None = None)->bool:
    if eval_limit is None:
        return False
    scored = [move for move in position.moveinfos if isinstance(move.eval, int)]
    if not scored:
        return False
    playable = [move for move in scored if move.move not in OPPONENT_NON_BOARD_MOVES]
    best = max(playable or scored, key=lambda move: move.eval)
    if abs(best.eval) <= eval_limit:
        return False
    if not normal_position and best.depth != 0:
        return False
    if best.move in OPPONENT_NON_BOARD_MOVES:
        return True
    if normal_book is not None:
        board = cshogi.Board(sfen_with_ply)
        checked_push_usi(board, moveinfo_move_in_sfen_orientation(best, flipped), context=sfen_with_ply)
        while not normal_book.lock.acquire(timeout=0.01):
            check_peta_next_cancel(cancel)
        try:
            check_peta_next_cancel(cancel)
            child, _ = find_playable_peta_position_with_flip(normal_book, trim_sfen(board.sfen()))
            if child is not None:
                return False
        finally:
            normal_book.lock.release()
    return True


def peta_is_own_turn(sfen:Sfen, turn:int)->bool:
    parts = sfen.split()
    if len(parts) < 2 or parts[1] not in ('b', 'w'):
        raise ValueError(f"invalid SFEN side to move: {sfen}")
    return (parts[1] == 'b') == (turn == 1)


def peta_root_ancestors(position_cmd:PositionStr)->frozenset[Sfen]:
    sfen, moves = parse_position_string(position_cmd)
    board = cshogi.Board(sfen)
    ancestors = set()
    for move in moves:
        ancestors.add(trim_sfen(board.sfen()))
        board.push_usi(move)
    return frozenset(ancestors)


def add_unique_peta_leaf(entries:dict[PositionStr, PositionCommandEntry], seen:dict[Sfen, tuple[int, PositionStr]],
                         position_cmd:PositionStr, sfen:Sfen, ply:int, book_extend_ply:int|None,
                         eval_limit:int|None, max_book_ply:int)->bool:
    previous = seen.get(sfen)
    if previous is not None:
        if ply < previous[0]:
            entries.pop(previous[1], None)
            seen[sfen] = (ply, position_cmd)
            add_position_command_entry(entries, position_cmd, book_extend_ply, eval_limit, max_book_ply)
        return False
    seen[sfen] = (ply, position_cmd)
    add_position_command_entry(entries, position_cmd, book_extend_ply, eval_limit, max_book_ply)
    return True


def peta_next(
    peta_eval_diff:int,
    max_step:int,
    max_book_ply:int,
    start_sfens_path:str,
    book_extend_ply:int|None = None,
    refutation_book:Book|None = None,
    eval_refutation_margin:int|None = None,
    eval_limit:int|None = None,
    fallback_book:Book|None = None,
    cancel:Event|None = None,
    before_done:Callable[[], None]|None = None,
):
    with tempfile.TemporaryDirectory(prefix='.peta-next-', dir=BOOK_DIR) as staging_dir:
        return _peta_next_staged(peta_eval_diff, max_step, max_book_ply, start_sfens_path,
                                 book_extend_ply, refutation_book, eval_refutation_margin,
                                 eval_limit, fallback_book, cancel, before_done, staging_dir)


def _peta_next_staged(
    peta_eval_diff:int,
    max_step:int,
    max_book_ply:int,
    start_sfens_path:str,
    book_extend_ply:int|None,
    refutation_book:Book|None,
    eval_refutation_margin:int|None,
    eval_limit:int|None,
    fallback_book:Book|None,
    cancel:Event|None,
    before_done:Callable[[], None]|None,
    staging_dir:str,
):
    """
    r/pコマンドでメモリに読み込まれたpeta_book(peta_shock化された定跡)を
    読み込み、掘れていない局面を`book/think_sfens.txt`に書き出します。

    rootのbestmoveのscoreをroot_bestとする。
    root_best ± eval_diffの範囲の枝を展開していき、末端の局面を書き出す。

    展開していくとき、先手番の定跡について考えるときは、先手の局面ならbestmoveのみ、後手の局面ならroot_best - eval_diff 以上の指し手を延長していき、未展開のleaf nodeを`book/think_sfens-black.txt`に書き出します。

    後手番の定跡について考えるときも、同様に、後手の局面ならbestmoveのみ、先手の局面なら、root_best - eval_diff以上の指し手を延長していきます。`book/think_sfens-white.txt`に書き出します。

    開始局面集合は、settings/book_miner_settings.json5 の peta_next_start_sfens_path で指定できます。
    このファイルがなければ平手の開始局面から辿ります。
    このファイルは、startpos moves .. のようなPositionコマンドで指定するposition stringに対応しています。
    """

    global peta_book

    next_name = "peta_refutation" if refutation_book is not None else "peta_next"
    print(
        f"{next_name}, default_eval_diff = {peta_eval_diff}, "
        f"max_step = {max_step}, max_book_ply = {max_book_ply}, "
        f"book_extend_ply = {'None' if book_extend_ply is None else book_extend_ply}, "
        f"eval_limit = {'None' if eval_limit is None else eval_limit}, "
        f"start_sfens_path = {start_sfens_path}, normal_book_fallback = {'on' if fallback_book is not None else 'off'}"
        + (
            ""
            if refutation_book is None
            else f", eval_refutation_margin = {eval_refutation_margin}"
        )
    )

    # 先手の定跡を考えるのか？
    # turn == 1 なら 先手、0なら後手
    root_positions = load_peta_root_positions(start_sfens_path, cancel)
    check_peta_next_cancel(cancel)
    for turn in [1, 0]:

        think_sfens : dict[PositionStr, PositionCommandEntry] = {}
        leaf_sfens : dict[Sfen, tuple[int, PositionStr]] = {}

        # 手番文字列
        turn_str = ['white','black'][turn]

        print(f"--- {next_name} {turn_str} ---")

        # 訪問済み局面
        visited : dict[tuple[Sfen, int, int], int] = {}

        # bfs

        # 今回辿る局面集合。(position文字列, plyつきsfen)
        # PositionStr -> Sfen with ply,RootBest,EvalDiffが並んでいる。
        current_positions : dict[PositionStr, tuple[Sfen,int,int,frozenset[Sfen],PositionStr|None]] = {}

        # root_positionsのroot_bestを調べてcurrent_positionsに突っ込む。
        for position_cmd, sfen_with_ply, root_eval_diff in root_positions:
            check_peta_next_cancel(cancel)
            sfen, ply = trim_sfen_ply(sfen_with_ply)

            if ply >= max_book_ply:
                continue

            position_info, _ = find_peta_next_position(peta_book, fallback_book, sfen, cancel)
            if position_info is None:
                if refutation_book is None:
                    add_unique_peta_leaf(think_sfens, leaf_sfens, position_cmd, sfen, ply, book_extend_ply, eval_limit, max_book_ply)
                continue

            # root_bestは手番側から見たスコアなのでflip hitでも気にしなくて良い。
            root_best, _ = get_best(position_info)
            if root_best is None:
                if refutation_book is None:
                    add_unique_peta_leaf(think_sfens, leaf_sfens, position_cmd, sfen, ply, book_extend_ply, eval_limit, max_book_ply)
                continue

            effective_diff = peta_eval_diff if root_eval_diff is None else root_eval_diff
            if position_cmd in current_positions:
                effective_diff = max(effective_diff, current_positions[position_cmd][2])
            current_positions[position_cmd] = (sfen_with_ply, root_best, effective_diff, peta_root_ancestors(position_cmd), None)
            print(f"root sfen : {sfen_with_ply} , root_best = {root_best} , eval_diff = {effective_diff}")

        # 何回目のwhileループか。
        step = 1

        while current_positions:

            if step > max_step:
                break

            # 次回のwhileで辿る局面集合
            # PositionStr -> Sfen,RootBest,EvalDiffが並んでいる。
            next_positions : dict[PositionStr, tuple[Sfen, int, int, frozenset[Sfen], PositionStr|None]] = {}

            for position_cmd, (sfen_with_ply, root_best_eval, peta_eval_diff0, ancestors, output_cmd) in current_positions.items():
                check_peta_next_cancel(cancel)
                sfen, ply = trim_sfen_ply(sfen_with_ply)

                if ply >= max_book_ply:
                    continue

                # 同じ評価基準で同じ局面に再訪したら千日手として扱う。
                visit_key = (sfen, root_best_eval, peta_eval_diff0)
                if visit_key in visited and visited[visit_key] <= ply:
                    continue
                visited[visit_key] = ply

                # 定跡DB上のsfenは、flipしたものがhitしているのか？
                flipped_bookhit : bool
                
                position_info, flipped_bookhit = find_peta_next_position(peta_book, fallback_book, sfen, cancel)
                if position_info is None or not position_info.moveinfos:
                    # 元の定跡ツリーに存在しない局面なので定跡ツリーが出たということで
                    # ここを思考対象局面に追加してやる。
                    if refutation_book is None:
                        add_unique_peta_leaf(think_sfens, leaf_sfens, output_cmd or position_cmd, sfen, ply, book_extend_ply, eval_limit, max_book_ply)
                    continue

                moveinfos = position_info.moveinfos
                if len(moveinfos)==0:
                    # なぜ指し手が登録されていない局面が定跡に書き出されているのであろうか…。
                    continue

                peta_position, _ = find_playable_peta_position_with_flip(peta_book, sfen)
                normal_position = peta_position is None
                if peta_cut_by_eval_limit(position_info, flipped_bookhit, sfen_with_ply, eval_limit,
                                          fallback_book, normal_position, cancel):
                    continue

                # scoreの降順のはずなので..
                besteval = moveinfos[0].eval
                if not isinstance(besteval, int):
                    continue

                # この局面の手番が turn と一致するなら(手番側)、bestmoveだけを辿る。
                # さもなくば(非手番側)、root_best_eval - peta_eval_diff2 の指し手までなら辿る。
                eval_low = besteval if peta_is_own_turn(sfen, turn) else root_best_eval - peta_eval_diff0

                for move_index, moveinfo in enumerate(moveinfos):
                    # 評価値を持っている枝でなければskip
                    # peta shock化したので、すべての枝は評価値を持っているはずなのだが。
                    if not isinstance(moveinfo.eval, int):
                        continue

                    if eval_low <= moveinfo.eval:
                        # この枝は辿る。
                        # この指し手で進めた局面を次周調べる。

                        # peta_bookは先手局面しか登録されていないので、book_sfenは先手局面となっている。
                        # それだと好ましくないので、sfenのほうを用いる。
                        board = cshogi.Board(sfen_with_ply)
                        move = flipped_move(moveinfo.move) if flipped_bookhit else moveinfo.move
                        checked_push_usi(board, move, context=position_cmd)
                        next_sfen = board.sfen()
                        next_sfen_trimmed, next_ply = trim_sfen_ply(next_sfen)
                        if next_ply >= max_book_ply:
                            continue

                        next_position_cmd = append_position_move(position_cmd, move)
                        next_ancestors = ancestors
                        next_output = append_position_move(output_cmd, move) if output_cmd is not None else None
                        if next_sfen_trimmed in ancestors:
                            next_output, next_ancestors = f'sfen {next_sfen}', frozenset()

                        if refutation_book is not None:
                            next_position_info, _ = find_playable_peta_position_with_flip(peta_book, next_sfen_trimmed)
                            if next_position_info is None or not next_position_info.moveinfos:
                                if (
                                    move_index == 0
                                    and moveinfo.depth == 0
                                    and eval_refutation_margin is not None
                                    and isinstance(moveinfo.eval, int)
                                    and is_refuted_move_by_peta_impact(
                                        refutation_book,
                                        position_info,
                                        flipped_bookhit,
                                        sfen,
                                        move,
                                        moveinfo.eval,
                                        eval_refutation_margin,
                                        cancel,
                                    )
                                ):
                                    add_unique_peta_leaf(think_sfens, leaf_sfens, next_output or next_position_cmd, next_sfen_trimmed, next_ply,
                                                         book_extend_ply, eval_limit, max_book_ply)
                                continue

                        # 次の局面では、root_best_evalは反転する。(手番側から見たevalで管理しているため)
                        next_positions[next_position_cmd] = (next_sfen, - root_best_eval, peta_eval_diff0, next_ancestors, next_output)

            print(f"step = {step} , len(next_positions) = {len(next_positions)}, think_sfens = {len(think_sfens)}")

            current_positions = next_positions
            step += 1


        path = os.path.join(staging_dir, f"think_sfens-{turn_str}.txt")
        print(f"write book path = {os.path.join(BOOK_DIR, f'think_sfens-{turn_str}.txt')}, len(think_sfens) = {len(think_sfens)}.")
        write_position_command_entries(path, think_sfens, cancel)


    # 先後のthink_sfensを合体させたファイル。
    # 2つのファイルの内容を交互に書き出す。

    bw_path = os.path.join(staging_dir, "think_sfens.txt")
    b_path  = os.path.join(staging_dir, "think_sfens-black.txt")
    w_path  = os.path.join(staging_dir, "think_sfens-white.txt")
    bw_count = merge_position_command_files(b_path, w_path, bw_path, cancel)
    check_peta_next_cancel(cancel)
    for staged in (b_path, w_path, bw_path):
        os.replace(staged, os.path.join(BOOK_DIR, os.path.basename(staged)))
    bw_path = os.path.join(BOOK_DIR, "think_sfens.txt")

    print(f"{next_name} done.")
    done_tag = "PetaRefutationDone" if refutation_book is not None else "PetaNextDone"
    if before_done is not None:
        before_done()
    print(f"[{done_tag}] path={bw_path} count={bw_count}")


def find_book_position_with_flip(book:Book, sfen:Sfen)->tuple[PositionInfo|None, bool]:
    if sfen in book.body:
        return book.body[sfen], False

    sfen_f = flipped_sfen(sfen)
    if sfen_f in book.body:
        return book.body[sfen_f], True

    return None, False


def find_peta_position_with_flip(book:Book, sfen:Sfen)->tuple[PositionInfo|None, bool]:
    direct = book.body.get(sfen)
    if direct is not None and direct.moveinfos:
        return direct, False
    flipped = book.body.get(flipped_sfen(sfen))
    if flipped is not None and flipped.moveinfos:
        return flipped, True
    return (direct, False) if direct is not None else (flipped, flipped is not None)


def find_considered_book_position_with_flip(book:Book, sfen:Sfen)->tuple[PositionInfo|None, bool]:
    """探索済みの直向き・反転局面を優先する。呼び出し側で必要に応じてlockする。"""
    direct = book.body.get(sfen)
    def has_board_move(position:PositionInfo|None)->bool:
        return position is not None and any(
            move.move not in OPPONENT_NON_BOARD_MOVES and isinstance(move.eval, int)
            for move in position.moveinfos)
    if has_board_move(direct):
        return direct, False
    flipped = book.body.get(flipped_sfen(sfen))
    if has_board_move(flipped):
        return flipped, True
    if direct is not None and has_considered(direct):
        return direct, False
    if flipped is not None and has_considered(flipped):
        return flipped, True
    return (direct, False) if direct is not None else (flipped, flipped is not None)


def moveinfo_move_in_sfen_orientation(moveinfo:MoveInfo, flipped_bookhit:bool)->MoveStr:
    return flipped_move(moveinfo.move) if flipped_bookhit else moveinfo.move


def find_moveinfo_by_sfen_move(position_info:PositionInfo, move:MoveStr, flipped_bookhit:bool)->MoveInfo|None:
    for moveinfo in position_info.moveinfos:
        if moveinfo.move not in OPPONENT_NON_BOARD_MOVES and moveinfo_move_in_sfen_orientation(moveinfo, flipped_bookhit) == move:
            return moveinfo
    return None


def best_moveinfo_in_sfen_orientation(position_info:PositionInfo, flipped_bookhit:bool)->tuple[MoveInfo|None, MoveStr]:
    best_info : MoveInfo|None = None
    best_eval = VALUE_MIN
    for moveinfo in position_info.moveinfos:
        if moveinfo.move not in OPPONENT_NON_BOARD_MOVES and isinstance(moveinfo.eval, int) and best_eval < moveinfo.eval:
            best_eval = moveinfo.eval
            best_info = moveinfo

    if best_info is None:
        return None, "none"
    return best_info, moveinfo_move_in_sfen_orientation(best_info, flipped_bookhit)


def peta_best_moveinfo_for_sfen(sfen:Sfen)->tuple[MoveInfo|None, MoveStr]:
    global peta_book

    position_info, flipped_bookhit = find_peta_position_with_flip(peta_book, sfen)
    if position_info is None or not position_info.moveinfos:
        return None, "none"

    best, best_move = best_moveinfo_in_sfen_orientation(position_info, flipped_bookhit)
    if best is None or not isinstance(best.eval, int):
        return None, "none"

    return best, best_move


def load_peta_root_positions(start_sfens_path:str, cancel:Event|None = None)->list[tuple[PositionStr, Sfen, int|None]]:
    root_positions : list[tuple[PositionStr, Sfen, int|None]] = []
    if os.path.exists(start_sfens_path):
        print(f"read start sfens , path = {start_sfens_path}")
        with open(start_sfens_path, 'r', encoding='utf-8-sig', errors='replace') as source:
            for line_number, line in enumerate(source, 1):
                check_peta_next_cancel(cancel)
                position_cmd = line.split('//', 1)[0].strip()
                if not position_cmd or position_cmd.startswith('#'):
                    continue
                root_eval_diff = None
                if ',' in position_cmd:
                    position_cmd, raw_diff = (part.strip() for part in position_cmd.split(',', 1))
                    if not position_cmd or not re.fullmatch(r'[0-9]+', raw_diff) or int(raw_diff) > 2147483647:
                        raise ValueError(f"{start_sfens_path}:{line_number}: eval_diff must be a non-negative integer")
                    root_eval_diff = int(raw_diff)
                sfen_with_ply = decode_position_string(position_cmd)
                position_cmd = unsolved_rebase_repeated_path(position_cmd, cancel)
                print(f"start sfen = {sfen_with_ply}" + (f" , eval_diff = {root_eval_diff}" if root_eval_diff is not None else ''))
                root_positions.append((position_cmd, sfen_with_ply, root_eval_diff))
    else:
        root_positions.append(('startpos', SFEN_START_PLY1, None))

    return root_positions


def find_playable_peta_position_with_flip(book:Book, sfen:Sfen)->tuple[PositionInfo|None, bool]:
    for flipped in (False, True):
        key = flipped_sfen(sfen) if flipped else sfen
        position = book.body.get(key)
        if position is None:
            continue
        playable = [move for move in position.moveinfos
                    if move.move not in OPPONENT_NON_BOARD_MOVES and isinstance(move.eval, int)]
        if playable:
            return PositionInfo(playable, position.ply), flipped
    return None, False


def peta_leaf_rejoins_peta_book(
    sfen_with_ply:Sfen,
    leaf_eval:int|None = None,
    eval_drop:int|None = None,
)->bool:
    global peta_book

    filter_by_eval_drop = (
        eval_drop is not None and eval_drop > PETA_REJOIN_EVAL_DROP_DISABLED
    )
    board = cshogi.Board(sfen_with_ply)
    for move32 in list(board.legal_moves):
        next_board = cshogi.Board(sfen_with_ply)
        next_board.push(move32)
        next_sfen, _ = trim_sfen_ply(next_board.sfen())
        position_info, _ = find_playable_peta_position_with_flip(peta_book, next_sfen)
        if position_info is None:
            continue

        if not filter_by_eval_drop:
            return True

        if leaf_eval is None:
            continue

        best_info = max(position_info.moveinfos, key=lambda move: move.eval)
        if leaf_eval - best_info.eval >= eval_drop:
            return True

    return False


def peta_rejoin(
    peta_eval_diff:int,
    max_step:int,
    max_book_ply:int,
    start_sfens_path:str,
    book_extend_ply:int|None = None,
    eval_limit:int|None = None,
    eval_drop:int|None = None,
):
    with tempfile.TemporaryDirectory(prefix='.peta-rejoin-', dir=BOOK_DIR) as staging_dir:
        return _peta_rejoin_staged(peta_eval_diff, max_step, max_book_ply, start_sfens_path,
                                   book_extend_ply, eval_limit, eval_drop, staging_dir)


def _peta_rejoin_staged(
    peta_eval_diff:int, max_step:int, max_book_ply:int, start_sfens_path:str,
    book_extend_ply:int|None, eval_limit:int|None, eval_drop:int|None, staging_dir:str,
):
    """
    peta_bookをrootから辿り、peta_book外へ抜けたleaf局面Xを見つける。
    Xから合法手を1手進めてpeta_bookへ再合流できる場合、Xをthink_sfens.txtに書き出す。
    """

    global peta_book

    print(
        f"peta_rejoin, default_eval_diff = {peta_eval_diff}, "
        f"max_step = {max_step}, max_book_ply = {max_book_ply}, "
        f"eval_drop = {'None' if eval_drop is None else eval_drop}, "
        f"book_extend_ply = {'None' if book_extend_ply is None else book_extend_ply}, "
        f"eval_limit = {'None' if eval_limit is None else eval_limit}, "
        f"start_sfens_path = {start_sfens_path}"
    )

    total_processed_nodes = 0
    total_leaf_nodes = 0
    total_rejoin_nodes = 0

    root_positions = load_peta_root_positions(start_sfens_path)
    for turn in [1, 0]:
        think_sfens : dict[PositionStr, PositionCommandEntry] = {}
        leaf_sfens : dict[Sfen, tuple[int, PositionStr]] = {}
        turn_str = ['white','black'][turn]
        print(f"--- peta_rejoin {turn_str} ---")

        visited : dict[tuple[Sfen, int, int|None, int], int] = {}
        current_positions : dict[PositionStr, tuple[Sfen,int,int,int|None,frozenset[Sfen],PositionStr|None]] = {}

        for position_cmd, sfen_with_ply, root_eval_diff in root_positions:
            sfen, ply = trim_sfen_ply(sfen_with_ply)

            if ply >= max_book_ply:
                continue

            position_info, _ = find_playable_peta_position_with_flip(peta_book, sfen)
            if position_info is None or not position_info.moveinfos:
                total_leaf_nodes += 1
                if peta_leaf_rejoins_peta_book(sfen_with_ply, None, eval_drop) and add_unique_peta_leaf(
                        think_sfens, leaf_sfens, position_cmd, sfen, ply, book_extend_ply, eval_limit, max_book_ply):
                    total_rejoin_nodes += 1
                continue

            root_best, _ = get_best(position_info)
            if root_best is None:
                total_leaf_nodes += 1
                if peta_leaf_rejoins_peta_book(sfen_with_ply, None, eval_drop) and add_unique_peta_leaf(
                        think_sfens, leaf_sfens, position_cmd, sfen, ply, book_extend_ply, eval_limit, max_book_ply):
                    total_rejoin_nodes += 1
                continue

            effective_diff = peta_eval_diff if root_eval_diff is None else root_eval_diff
            if position_cmd in current_positions:
                effective_diff = max(effective_diff, current_positions[position_cmd][2])
            current_positions[position_cmd] = (sfen_with_ply, root_best, effective_diff, None, peta_root_ancestors(position_cmd), None)
            print(f"root sfen : {sfen_with_ply} , root_best = {root_best} , eval_diff = {effective_diff}")

        step = 1
        while current_positions:
            if step > max_step:
                break

            next_positions : dict[PositionStr, tuple[Sfen, int, int, int|None, frozenset[Sfen], PositionStr|None]] = {}

            for position_cmd, (sfen_with_ply, root_best_eval, peta_eval_diff0, leaf_eval, ancestors, output_cmd) in current_positions.items():
                total_processed_nodes += 1

                sfen, ply = trim_sfen_ply(sfen_with_ply)

                if ply >= max_book_ply:
                    continue

                position_info, flipped_bookhit = find_playable_peta_position_with_flip(peta_book, sfen)
                is_leaf = position_info is None or not position_info.moveinfos
                needs_leaf_eval = is_leaf and eval_drop is not None and eval_drop > PETA_REJOIN_EVAL_DROP_DISABLED
                visit_key = (sfen, root_best_eval, leaf_eval if needs_leaf_eval else None, peta_eval_diff0)
                if visit_key in visited and visited[visit_key] <= ply:
                    continue
                visited[visit_key] = ply
                if position_info is None or not position_info.moveinfos:
                    total_leaf_nodes += 1
                    if peta_leaf_rejoins_peta_book(sfen_with_ply, leaf_eval, eval_drop) and add_unique_peta_leaf(
                            think_sfens, leaf_sfens, output_cmd or position_cmd, sfen, ply, book_extend_ply, eval_limit, max_book_ply):
                        total_rejoin_nodes += 1
                    continue

                if peta_cut_by_eval_limit(position_info, flipped_bookhit, sfen_with_ply, eval_limit):
                    continue

                moveinfos = position_info.moveinfos
                besteval = moveinfos[0].eval
                if not isinstance(besteval, int):
                    continue

                eval_low = besteval if peta_is_own_turn(sfen, turn) else root_best_eval - peta_eval_diff0

                for moveinfo in moveinfos:
                    if not isinstance(moveinfo.eval, int):
                        continue

                    if eval_low <= moveinfo.eval:
                        board = cshogi.Board(sfen_with_ply)
                        move = flipped_move(moveinfo.move) if flipped_bookhit else moveinfo.move
                        checked_push_usi(board, move, context=position_cmd)
                        next_sfen = board.sfen()
                        next_sfen_trimmed, next_ply = trim_sfen_ply(next_sfen)
                        if next_ply >= max_book_ply:
                            continue

                        next_position_cmd = append_position_move(position_cmd, move)
                        next_ancestors = ancestors
                        next_output = append_position_move(output_cmd, move) if output_cmd is not None else None
                        if next_sfen_trimmed in ancestors:
                            next_output, next_ancestors = f'sfen {next_sfen}', frozenset()
                        next_positions[next_position_cmd] = (next_sfen, - root_best_eval, peta_eval_diff0, moveinfo.eval, next_ancestors, next_output)

            print(
                f"step = {step} , len(next_positions) = {len(next_positions)}, "
                f"think_sfens = {len(think_sfens)}"
            )

            current_positions = next_positions
            step += 1

        path = os.path.join(staging_dir, f"think_sfens-{turn_str}.txt")
        print(f"write book path = {os.path.join(BOOK_DIR, f'think_sfens-{turn_str}.txt')}, len(think_sfens) = {len(think_sfens)}.")
        write_position_command_entries(path, think_sfens)

    bw_path = os.path.join(staging_dir, "think_sfens.txt")
    b_path  = os.path.join(staging_dir, "think_sfens-black.txt")
    w_path  = os.path.join(staging_dir, "think_sfens-white.txt")
    bw_count = merge_position_command_files(b_path, w_path, bw_path)
    for staged in (b_path, w_path, bw_path):
        os.replace(staged, os.path.join(BOOK_DIR, os.path.basename(staged)))
    bw_path = os.path.join(BOOK_DIR, "think_sfens.txt")

    print("peta_rejoin done.")
    print(
        f"[PetaRejoinDone] path={bw_path} count={bw_count} "
        f"processed_nodes={total_processed_nodes} leaf_nodes={total_leaf_nodes} "
        f"rejoin_nodes={total_rejoin_nodes}"
    )


def unsolved_ranked_moves(position:PositionInfo)->list[MoveInfo]:
    # 同評価ならdepthの短い手を優先し、同depthなら元の順序を保つ。
    return sorted(position.moveinfos,
                  key=lambda move: (-(move.eval if isinstance(move.eval, int) else float('-inf')), move.depth))


def unsolved_best_move(position:PositionInfo)->MoveInfo:
    return max(position.moveinfos,
               key=lambda move: (move.eval if isinstance(move.eval, int) else float('-inf'), -move.depth))


def unsolved_normal_eval_exceeds(sfen:Sfen, eval_limit:int|None, normal_book:Book|None,
                                 cancel:Event|None = None, progress:Callable[[int], None]|None = None)->bool:
    if eval_limit is None or normal_book is None:
        return False
    waited = False
    while not normal_book.lock.acquire(timeout=0.01):
        check_peta_next_cancel(cancel)
        waited = True
        if progress is not None:
            progress(-2)
    try:
        check_peta_next_cancel(cancel)
        if waited and progress is not None:
            progress(-3)
        position, _ = find_playable_peta_position_with_flip(normal_book, sfen)
        if position is None:
            return False
        values = [move.eval for move in position.moveinfos if isinstance(move.eval, int)]
        return bool(values) and abs(max(values)) > eval_limit
    finally:
        normal_book.lock.release()


def unsolved_normal_cut_by_eval_limit(sfen:Sfen, peta_position:PositionInfo|None,
                                      eval_limit:int|None, normal_book:Book|None, cancel:Event|None = None,
                                      progress:Callable[[int], None]|None = None)->bool:
    # PV上ではpetaの最善手がdepth 0のときだけ通常DBの評価値を判定する。
    if peta_position is not None:
        playable = [move for move in peta_position.moveinfos
                    if move.move not in OPPONENT_NON_BOARD_MOVES and isinstance(move.eval, int)]
        if playable and unsolved_best_move(PositionInfo(playable, peta_position.ply)).depth != 0:
            return False
    return unsolved_normal_eval_exceeds(sfen, eval_limit, normal_book, cancel, progress)


def peta_pv_leaf_position_cmd(
    position_cmd:PositionStr,
    sfen_with_ply:Sfen,
    first_move:MoveStr|None,
    max_book_ply:int,
    max_step:int = PETA_DEFAULT_MAX_STEP,
    eval_limit:int|None = None,
    normal_book:Book|None = None,
    cancel:Event|None = None,
    progress:Callable[[int], None]|None = None,
    on_cycle:Callable[[], None]|None = None,
)->PositionStr|None:
    """
    peta DBだけでbest PVを辿る。通常DBはeval_limit判定にだけ使う。
    first_moveがNoneなら指定局面から、そうでなければその手を指した先から開始する。
    """

    global peta_book

    if max_step <= 0:
        return None

    board = cshogi.Board(sfen_with_ply)
    if first_move in OPPONENT_NON_BOARD_MOVES:
        return None
    if first_move is not None:
        checked_push_usi(board, first_move, context=position_cmd)
    next_sfen_with_ply = board.sfen()
    _, next_ply = trim_sfen_ply(next_sfen_with_ply)
    if next_ply >= max_book_ply:
        return None

    leaf_position_cmd = append_position_move(position_cmd, first_move) if first_move is not None else position_cmd
    visited : set[Sfen] = set()
    step = 1 if first_move is not None else 0

    while True:
        check_peta_next_cancel(cancel)
        if progress is not None:
            progress(step)
        current_sfen, current_ply = trim_sfen_ply(next_sfen_with_ply)
        if current_ply >= max_book_ply:
            return None

        if current_sfen in visited:
            if on_cycle is not None:
                on_cycle()
            return None
        visited.add(current_sfen)

        position_info, flipped_bookhit = find_playable_peta_position_with_flip(peta_book, current_sfen)
        if unsolved_normal_cut_by_eval_limit(current_sfen, position_info, eval_limit, normal_book, cancel, progress):
            return None
        if position_info is None or not position_info.moveinfos:
            return leaf_position_cmd

        best = unsolved_best_move(position_info)
        if step >= max_step:
            return None
        move = moveinfo_move_in_sfen_orientation(best, flipped_bookhit)
        board = cshogi.Board(next_sfen_with_ply)
        checked_push_usi(board, move, context=leaf_position_cmd)
        next_sfen_with_ply = board.sfen()
        _, next_ply = trim_sfen_ply(next_sfen_with_ply)
        if next_ply >= max_book_ply:
            return None

        leaf_position_cmd = append_position_move(leaf_position_cmd, move)
        step += 1


def unsolved_rebase_repeated_path(position_cmd:PositionStr, cancel:Event|None = None,
                                  progress:Callable[[int], None]|None = None)->PositionStr:
    """重複局面より後の候補は、その局面を開始点にして到達可能にする。"""
    sfen, moves = parse_position_string(position_cmd)
    board = cshogi.Board(sfen)
    seen = {trim_sfen(board.sfen())}
    rebased : PositionStr | None = None
    for move in moves:
        check_peta_next_cancel(cancel)
        if progress is not None:
            progress(-1)
        # この手順は棋譜・PVを生成する際に合法性を検証済み。
        board.push_usi(move)
        key = trim_sfen(board.sfen())
        if key in seen:
            rebased = f"sfen {board.sfen()}"
            seen = {key}
        else:
            seen.add(key)
            if rebased is not None:
                rebased = append_position_move(rebased, move)
    return rebased if rebased is not None else position_cmd


def peta_unsolved(
    min_depths:tuple[int, ...] = (10, 8, 6, 4),
    max_book_ply:int = MAX_BOOK_PLY,
    max_step:int = PETA_DEFAULT_MAX_STEP,
    book_extend_ply:int|None = None,
    unsolved_sfens_path:str|None = None,
    eval_limit:int|None = None,
    normal_book:Book|None = None,
    cancel:Event|None = None,
    before_done:Callable[[], None]|None = None,
):
    """棋譜の各局面で最低depthに満たない指し手のPV leafを列挙する。"""
    if not min_depths or any(depth < 0 for depth in min_depths):
        raise ValueError("min_depths must be non-empty non-negative integers")

    if unsolved_sfens_path is None:
        unsolved_sfens_path = os.path.join(BOOK_DIR, THINK_UNSOLVED_SFENS_NAME)

    print(
        f"peta_unsolved, min_depths = {min_depths}, "
        f"max_book_ply = {max_book_ply}, max_step = {max_step}, "
        f"book_extend_ply = {'None' if book_extend_ply is None else book_extend_ply}, "
        f"eval_limit = {'None' if eval_limit is None else eval_limit}, "
        f"normal_book_eval_limit = {'on' if normal_book is not None else 'off'}, "
        f"unsolved_sfens_path = {unsolved_sfens_path}"
    )

    if not os.path.exists(unsolved_sfens_path):
        raise Exception(f"think_unsolved_sfens file not found : {unsolved_sfens_path}")

    think_sfens : dict[PositionStr, PositionCommandEntry] = {}
    processed_prefixes = 0
    input_games = 0
    candidates = 0
    game_positions = 0
    pv_walks = 0
    cycles = 0
    stopped_by_eval_limit = 0
    skipped_by_ply = 0
    missing_peta = 0
    skipped_no_leaf = 0
    input_lines = 0
    current_pv_step = 0
    written = 0
    phase = "scan"
    started = last_progress = time.monotonic()
    def progress(pv_step:int = -1):
        nonlocal last_progress, current_pv_step, phase
        check_peta_next_cancel(cancel)
        if pv_step >= 0:
            current_pv_step = pv_step
        elif pv_step == -2:
            phase = "normal_db_wait"
        elif pv_step == -3:
            phase = "scan"
        now = time.monotonic()
        if now - last_progress < PETA_UNSOLVED_PROGRESS_INTERVAL:
            return
        last_progress = now
        print(f"[PetaUnsolvedProgress] phase={phase} lines={input_lines} games={input_games} "
              f"prefixes={processed_prefixes} ranked_candidates={candidates} game_positions={game_positions} "
              f"pv_walks={pv_walks} cycles={cycles} output={len(think_sfens)} written={written} pv_step={current_pv_step} elapsed_seconds={int(now - started)}")
    print("[PetaUnsolvedProgress] phase=scan lines=0 games=0 prefixes=0 ranked_candidates=0 game_positions=0 pv_walks=0 cycles=0 output=0 written=0 pv_step=0 elapsed_seconds=0")
    def on_cycle():
        nonlocal cycles
        cycles += 1

    with open(unsolved_sfens_path, 'r', encoding='utf-8-sig') as f:
        for line_no, line in enumerate(f, start=1):
            input_lines = line_no
            progress()
            position_line = line.strip()
            if not position_line or position_line.startswith('#'):
                continue

            input_games += 1
            for prefix_index, (prefix_position_cmd, prefix_sfen_with_ply) in enumerate(
                    iter_unsolved_position_prefixes(position_line, unsolved_sfens_path, line_no)):
                processed_prefixes += 1
                if prefix_index > 0:
                    game_positions += 1
                current_pv_step = 0
                progress()

                prefix_sfen, prefix_ply = trim_sfen_ply(prefix_sfen_with_ply)
                # 棋譜上の局面はpetaのdepthに関係なく通常DBの評価値で打ち切る。
                if unsolved_normal_eval_exceeds(prefix_sfen, eval_limit, normal_book, cancel, progress):
                    stopped_by_eval_limit += 1
                    break
                if prefix_ply >= max_book_ply:
                    skipped_by_ply += 1
                    break

                position, flipped = find_playable_peta_position_with_flip(peta_book, prefix_sfen)
                if position is None or not position.moveinfos:
                    missing_peta += 1
                    add_position_command_entry(think_sfens, unsolved_rebase_repeated_path(prefix_position_cmd, cancel, progress), book_extend_ply, eval_limit, max_book_ply)
                else:
                    for moveinfo, minimum in zip(unsolved_ranked_moves(position), min_depths):
                        progress()
                        move = moveinfo_move_in_sfen_orientation(moveinfo, flipped)
                        if moveinfo.depth >= minimum:
                            continue
                        candidates += 1
                        pv_walks += 1
                        leaf = peta_pv_leaf_position_cmd(
                            prefix_position_cmd, prefix_sfen_with_ply, move,
                            max_book_ply, max_step, eval_limit, normal_book, cancel, progress, on_cycle,
                        )
                        if leaf is None:
                            skipped_no_leaf += 1
                        else:
                            add_position_command_entry(think_sfens, unsolved_rebase_repeated_path(leaf, cancel, progress), book_extend_ply, eval_limit, max_book_ply)

    check_peta_next_cancel(cancel)
    path = os.path.join(BOOK_DIR, THINK_SFENS_NAME)
    print(f"write book path = {path}, len(think_sfens) = {len(think_sfens)}.")
    phase = "write"
    def on_written():
        nonlocal written
        written += 1
        progress()
    write_position_command_entries(path, think_sfens, cancel, on_written)

    if before_done is not None:
        before_done()
    print("peta_unsolved done.")
    print(
        f"[PetaUnsolvedDone] path={path} count={len(think_sfens)} "
        f"input_games={input_games} processed_prefixes={processed_prefixes} "
        f"candidates={candidates} game_positions={game_positions} pv_walks={pv_walks} cycles={cycles} stopped_by_eval_limit={stopped_by_eval_limit} "
        f"skipped_by_ply={skipped_by_ply} missing_peta={missing_peta} "
        f"skipped_no_leaf={skipped_no_leaf}"
    )


def collect_opponent_book_paths()->list[str]:
    if not os.path.isdir(BOOK_OPPONENT_DIR):
        return []

    paths : list[str] = []
    for filename in os.listdir(BOOK_OPPONENT_DIR):
        path = os.path.join(BOOK_OPPONENT_DIR, filename)
        if os.path.isfile(path) and is_supported_peta_book_path(path):
            paths.append(path)
    paths.sort(key=lambda path: os.path.basename(path))
    return paths


OPPONENT_NON_BOARD_MOVES = frozenset(('none', 'None', '0000', 'null', 'pass', 'resign', 'win'))


def candidate_best_moves_from_moveinfos(moveinfos:list[MoveInfo], flipped_bookhit:bool, eval_diff:int)->list[tuple[MoveStr, int]]:
    moveinfos = [moveinfo for moveinfo in moveinfos if moveinfo.move not in OPPONENT_NON_BOARD_MOVES]
    if not moveinfos:
        return []

    best_eval : int | None = None
    for moveinfo in moveinfos:
        if isinstance(moveinfo.eval, int) and (best_eval is None or moveinfo.eval > best_eval):
            best_eval = moveinfo.eval
    if best_eval is None:
        return []

    moves : list[tuple[MoveStr, int]] = []
    eval_low = best_eval - eval_diff
    for moveinfo in moveinfos:
        if not isinstance(moveinfo.eval, int):
            continue
        if moveinfo.eval < eval_low:
            continue
        move = flipped_move(moveinfo.move) if flipped_bookhit else moveinfo.move
        moves.append((move, moveinfo.eval))
    return moves


def candidate_best_moves_for_sfen(book:Book, sfen:Sfen, eval_diff:int)->list[tuple[MoveStr, int]]:
    direct = book.body.get(sfen)
    if direct is not None:
        moves = candidate_best_moves_from_moveinfos(direct.moveinfos, False, eval_diff)
        if moves:
            return moves
    flipped = book.body.get(flipped_sfen(sfen))
    if flipped is None:
        return []
    return candidate_best_moves_from_moveinfos(flipped.moveinfos, True, eval_diff)


def opponent_peta_cut_by_eval_limit(book:Book, sfen:Sfen, sfen_with_ply:Sfen,
                                    eval_limit:int|None)->bool:
    if eval_limit is None:
        return False
    for flipped in (False, True):
        key = flipped_sfen(sfen) if flipped else sfen
        position = book.body.get(key)
        if position is None:
            continue
        moves = [move for move in position.moveinfos
                 if move.move not in OPPONENT_NON_BOARD_MOVES and isinstance(move.eval, int)]
        if moves:
            return peta_cut_by_eval_limit(PositionInfo(moves, position.ply), flipped, sfen_with_ply, eval_limit)
    return False


def find_probe_moves_with_flip(probe:BookLib.BookProbe, sfen:Sfen)->tuple[list[BookLib.BookMove] | None, bool]:
    moves = probe.probe(sfen)
    if moves and any(move.move not in OPPONENT_NON_BOARD_MOVES for move in moves):
        return moves, False

    flipped = probe.probe(flipped_sfen(sfen))
    if flipped and any(move.move not in OPPONENT_NON_BOARD_MOVES for move in flipped):
        return flipped, True
    return (moves, False) if moves is not None else (flipped, flipped is not None)


def candidate_best_moves_for_probe(probe:BookLib.BookProbe, sfen:Sfen, eval_diff:int)->list[tuple[MoveStr, int]]:
    book_moves, flipped_bookhit = find_probe_moves_with_flip(probe, sfen)
    if book_moves is None or not book_moves:
        return []

    # YBB probes may contain repeated moves; the last value is authoritative.
    book_moves = list({move.move: move for move in book_moves}.values())
    book_moves = [move for move in book_moves if move.move not in OPPONENT_NON_BOARD_MOVES]

    best_eval : int | None = None
    for book_move in book_moves:
        if best_eval is None or book_move.value > best_eval:
            best_eval = book_move.value
    if best_eval is None:
        return []

    moves : list[tuple[MoveStr, int]] = []
    eval_low = best_eval - eval_diff
    for book_move in book_moves:
        if book_move.value < eval_low:
            continue
        move = flipped_move(book_move.move) if flipped_bookhit else book_move.move
        moves.append((move, book_move.value))
    return moves


def choose_random_candidate_move(
    moves:list[tuple[MoveStr, int]],
    rng:random.Random,
)->tuple[MoveStr, int] | None:
    if not moves:
        return None
    return rng.choice(moves)


def peta_pv_leaf_position_cmd_from_position_random(
    position_cmd:PositionStr,
    sfen_with_ply:Sfen,
    max_book_ply:int,
    max_step:int,
    eval_diff:int,
    rng:random.Random,
    eval_limit:int|None = None,
)->PositionStr|None:
    if max_step <= 0:
        return None

    current_cmd = position_cmd
    current_sfen_with_ply = sfen_with_ply
    visited : set[Sfen] = set()
    step = 0

    while True:
        current_sfen, current_ply = trim_sfen_ply(current_sfen_with_ply)
        if current_ply >= max_book_ply:
            return None
        if current_sfen in visited:
            return None
        visited.add(current_sfen)

        if opponent_peta_cut_by_eval_limit(peta_book, current_sfen, current_sfen_with_ply, eval_limit):
            return None
        moves = candidate_best_moves_for_sfen(peta_book, current_sfen, eval_diff)
        if not moves:
            return current_cmd
        if step >= max_step:
            return None
        selected = choose_random_candidate_move(moves, rng)
        if selected is None:
            return current_cmd

        move, _eval = selected
        board = cshogi.Board(current_sfen_with_ply)
        checked_push_usi(board, move, context=current_cmd)
        current_sfen_with_ply = board.sfen()
        _next_sfen, next_ply = trim_sfen_ply(current_sfen_with_ply)
        if next_ply >= max_book_ply:
            return None
        current_cmd = append_position_move(current_cmd, move)
        step += 1


def peta_opponent(
    eval_diff:int = PETA_OPPONENT_DEFAULT_EVAL_DIFF,
    max_book_ply:int = MAX_BOOK_PLY,
    max_step:int = PETA_DEFAULT_MAX_STEP,
    book_extend_ply:int|None = None,
    eval_limit:int|None = None,
):
    """
    book/book_opponent/ に置いた過去配布bookと、現在読み込んでいるpeta_bookを仮想対局させる。
    双方が自分の手番でbest候補を指し、どちらかのbookが切れた地点から現在peta_bookのPV leafまで辿って
    book/think_sfens.txt に書き出す。
    """

    print(
        f"peta_opponent, eval_diff = {eval_diff}, max_book_ply = {max_book_ply}, "
        f"max_step = {max_step}, book_extend_ply = {'None' if book_extend_ply is None else book_extend_ply}, "
        f"eval_limit = {'None' if eval_limit is None else eval_limit}, "
        f"opponent_dir = {BOOK_OPPONENT_DIR}"
    )

    opponent_paths = collect_opponent_book_paths()
    if not opponent_paths:
        raise Exception(f"opponent peta book file not found : {BOOK_OPPONENT_DIR}/*.db or *.ybb")

    random_seed = time.time_ns()
    rng = random.Random(random_seed)
    print(f"[PetaOpponentRandomSeed] seed={random_seed}")

    think_sfens : dict[PositionStr, PositionCommandEntry] = {}
    processed_nodes = 0
    cut_nodes = 0
    leaf_nodes = 0
    skipped_by_ply = 0
    retired_repetition = 0
    retired_max_step = 0

    # The current peta book is the in-memory snapshot shown by the GUI.
    for opponent_path in opponent_paths:
        print(f"peta_opponent open opponent book probe : {opponent_path}")

        with BookLib.open_book_probe(opponent_path) as opponent_probe:
            # current_side: 1なら現行bookが先手、0なら現行bookが後手。
            for current_side in [1, 0]:
                side_name = "black" if current_side == 1 else "white"
                print(f"--- peta_opponent {os.path.basename(opponent_path)} current={side_name} ---")
                position_cmd = "startpos"
                sfen_with_ply = SFEN_START_PLY1
                visited : set[Sfen] = set()
                step = 0

                while True:
                    processed_nodes += 1
                    if processed_nodes % PETA_OPPONENT_PROGRESS_INTERVAL == 0:
                        print(
                            f"opponent progress nodes = {processed_nodes} , "
                            f"cuts = {cut_nodes} , think_sfens = {len(think_sfens)}"
                        )

                    sfen, ply = trim_sfen_ply(sfen_with_ply)
                    if ply >= max_book_ply:
                        skipped_by_ply += 1
                        break
                    if sfen in visited:
                        retired_repetition += 1
                        break
                    visited.add(sfen)

                    if opponent_peta_cut_by_eval_limit(peta_book, sfen, sfen_with_ply, eval_limit):
                        break

                    if ply % 2 == current_side:
                        moves = candidate_best_moves_for_sfen(peta_book, sfen, eval_diff)
                    else:
                        moves = candidate_best_moves_for_probe(opponent_probe, sfen, eval_diff)

                    if not moves:
                        cut_nodes += 1
                        leaf_position_cmd = peta_pv_leaf_position_cmd_from_position_random(
                            position_cmd,
                            sfen_with_ply,
                            max_book_ply,
                            max_step,
                            eval_diff,
                            rng,
                            eval_limit,
                        )
                        if leaf_position_cmd is not None:
                            add_position_command_entry(think_sfens, unsolved_rebase_repeated_path(leaf_position_cmd), book_extend_ply, eval_limit, max_book_ply)
                            leaf_nodes += 1
                        break

                    if step >= max_step:
                        retired_max_step += 1
                        break
                    selected = choose_random_candidate_move(moves, rng)
                    if selected is None:
                        break

                    move, _eval = selected
                    board = cshogi.Board(sfen_with_ply)
                    checked_push_usi(board, move, context=position_cmd)
                    sfen_with_ply = board.sfen()
                    _next_sfen, next_ply = trim_sfen_ply(sfen_with_ply)
                    if next_ply >= max_book_ply:
                        skipped_by_ply += 1
                        break
                    position_cmd = append_position_move(position_cmd, move)
                    step += 1

    path = os.path.join(BOOK_DIR, THINK_SFENS_NAME)
    print(f"write book path = {path}, len(think_sfens) = {len(think_sfens)}.")
    write_position_command_entries(path, think_sfens)

    print("peta_opponent done.")
    print(
        f"[PetaOpponentDone] path={path} count={len(think_sfens)} "
        f"opponent_books={len(opponent_paths)} processed_nodes={processed_nodes} "
        f"cut_nodes={cut_nodes} leaf_nodes={leaf_nodes} skipped_by_ply={skipped_by_ply} "
        f"retired_repetition={retired_repetition} retired_max_step={retired_max_step}"
    )


def scheduled_time_text(timestamp:float)->str:
    return datetime.datetime.fromtimestamp(timestamp).strftime("%Y/%m/%d_%H:%M:%S")


def put_position_commands(
    book:Book,
    path:str,
    engine_manager:EngineManager,
    eval_limit:int,
    max_book_ply:int,
    book_extend_ply:int,
    branch_width:int = 0,
    branch_depth:int = 0,
):
    job_counter_local = get_job_counter()
    branch_text = f"{branch_width}-{branch_depth}"

    print(
        f"({job_counter_local}) put position commands , path = {path} , "
        f"eval_limit = {eval_limit}, max_book_ply = {max_book_ply}, "
        f"book_extend_ply = {book_extend_ply}, branch = {branch_text}"
    )
    if engine_manager.engine_alive_count() == 0:
        print(f"({job_counter_local}) put position commands Error : no search engines are available")
        return
    if not os.path.exists(path):
        print(f"({job_counter_local}) put position commands Error : file not found, path = {path}")
        return

    entries : dict[PositionStr, PositionCommandEntry] = {}
    skipped = 0
    with open(path, 'r', encoding='utf-8-sig') as r:
        for line_number, raw_line in enumerate(r, 1):
            line = raw_line.strip()
            if not line or line.startswith('#'):
                continue
            try:
                entry = parse_position_command_entry(line)
                decode_position_string(entry.position_cmd)
            except Exception as exc:
                skipped += 1
                print(f"({job_counter_local}) skip illegal position command line {line_number}: {line} : {exc}")
                continue
            add_position_command_entry(
                entries,
                entry.position_cmd,
                book_extend_ply if entry.book_extend_ply is None else entry.book_extend_ply,
                eval_limit if entry.eval_limit is None else entry.eval_limit,
                max_book_ply if entry.max_book_ply is None else entry.max_book_ply,
            )

    total = len(entries)
    print(f'({job_counter_local}) read {total} position commands.')
    if skipped:
        print(f'({job_counter_local}) skipped {skipped} illegal position commands.')
    effective_eval_limit_values = {
        eval_limit if entry.eval_limit is None else entry.eval_limit
        for entry in entries.values()
    }
    if len(effective_eval_limit_values) <= 1:
        job_eval_limit : int | str = next(iter(effective_eval_limit_values), eval_limit)
    else:
        job_eval_limit = "mixed"

    effective_game_ply_limit_values = {
        max_book_ply if entry.max_book_ply is None else entry.max_book_ply
        for entry in entries.values()
    }
    if len(effective_game_ply_limit_values) <= 1:
        job_game_ply_limit : int | str = next(iter(effective_game_ply_limit_values), max_book_ply)
    else:
        job_game_ply_limit = "mixed"

    effective_book_extend_values = {
        book_extend_ply if entry.book_extend_ply is None else entry.book_extend_ply
        for entry in entries.values()
    }
    if len(effective_book_extend_values) <= 1:
        job_book_extend_ply = str(next(iter(effective_book_extend_values), book_extend_ply))
    else:
        job_book_extend_ply = "mixed"
    engine_manager.start_task_queue_progress(
        job_counter_local,
        total,
        path,
        job_eval_limit,
        job_game_ply_limit,
        job_book_extend_ply,
        branch_text,
    )

    for entry in entries.values():
        task_eval_limit = eval_limit if entry.eval_limit is None else entry.eval_limit
        task_max_book_ply = max_book_ply if entry.max_book_ply is None else entry.max_book_ply
        task_book_extend_ply = book_extend_ply if entry.book_extend_ply is None else entry.book_extend_ply
        engine_manager.put_task(
            Task(
                SFEN_START,
                1,
                task_eval_limit,
                entry.position_cmd,
                job_counter_local,
                max_book_ply=task_max_book_ply,
                book_extend_ply=task_book_extend_ply,
                branch_width=branch_width,
                branch_depth=branch_depth,
            )
        )

    print(f"({job_counter_local}) put position commands , done.")


def enqueue_position_commands_async(book:Book, path:str, engine_manager:EngineManager,
                                    eval_limit:int, max_book_ply:int, book_extend_ply:int,
                                    branch_width:int = 0, branch_depth:int = 0):
    Thread(target=put_position_commands,
           args=(book, path, engine_manager, eval_limit, max_book_ply, book_extend_ply,
                 branch_width, branch_depth), daemon=True).start()


def perform_auto_backup(book:Book, save_dir:str, should_skip:Callable[[], bool]|None = None)->bool:
    print('[BackupStart]')
    try:
        if should_skip is None:
            save_book_backup(book, save_dir)
        else:
            save_book_backup(book, save_dir, should_skip=should_skip)
    except AutoBackupSuperseded:
        print('[BackupSkipped] reason=timer-reset')
        return False
    except Exception as exc:
        print(f'Exception : auto save failed: {exc}')
        return False
    print('[BackupDone]')
    return True


def merge_flipped_positions(book:Book):
    """
    flipした局面を削除する。
    後手の局面が削除される。
    """

    if not BOOK_SAVE_LOCK.acquire(blocking=False):
        print("merge flipped positions skipped: book save is in progress; run m again after it finishes.")
        return

    try:

        print("merge_flipped_positions start.")

        with book.lock:

            c = 0
            skipped_searching = 0
            keys : list[Sfen] = list(book.body.keys())

            for sfen in keys:

                # 削除済みkeyであるならskipする。
                if sfen not in book.body:
                    continue

                sfen_f = flipped_sfen(sfen)
                if sfen_f in book.body:
                    if sfen in book.searching_sfens or sfen_f in book.searching_sfens:
                        if sfen < sfen_f:
                            skipped_searching += 1
                        continue

                    # 反転させた局面が定跡本体に存在する。このレコードをmergeする必要がある。
                    position   = book.body[sfen]

                    print(f"merge : {sfen} {position.ply}")

                    # 反転できない指し手があっても、元の局面を失わないよう先に変換する。
                    position_f = book.body[sfen_f]
                    flipped_moves = [(flip_book_move(info.move), info) for info in position_f.moveinfos]
                    book.body.pop(sfen_f)
                    book.mark_modified()
                    position.ply = min(position.ply, position_f.ply)

                    for move, moveinfo_f in flipped_moves:
                        eval = moveinfo_f.eval
                        # これをmergeする。
                        for moveinfo in position.moveinfos:
                            if moveinfo.move == move:
                                # 見つかった
                                if moveinfo.eval is None and eval is not None:
                                    # evalは、Noneのときだけ上書き
                                    moveinfo.eval = eval
                                    moveinfo.depth = moveinfo_f.depth
                                break
                        else:
                            # 見つからなかったのでレコード丸ごと追加。
                            position.moveinfos.append(MoveInfo(move, eval, moveinfo_f.depth))

                    position.moveinfos.sort(key=lambda item: item.eval if item.eval is not None else float('-inf'), reverse=True)

                    c += 1

        print(f"merge flipped positions done, merged {c} positions")
        if skipped_searching:
            print(f"merge flipped positions skipped {skipped_searching} positions being searched; run m again after they finish.")

    except Exception as e:
        print(f"Exception :{type(e).__name__}{e}\n{traceback.format_exc()}")
    finally:
        BOOK_SAVE_LOCK.release()


def dump_sfen(book:Book, sfen:Sfen, move : MoveStr|None):
    if sfen == 'startpos':
        sfen = SFEN_START

    board = cshogi.Board(sfen)
    sfen = trim_sfen(board.sfen())

    if sfen in book.body:
        position_info = book.body[sfen]
    else:
        sfen_f = flipped_sfen(sfen)
        if sfen_f in book.body:
            # print("found a flipped sfen in the book")
            position_info = book.body[sfen_f]
            if move:
                move = flipped_move(move)
        else:
            position_info = None

    if position_info:
        dump_position(sfen, position_info, move)
        print(f"get_best = {get_best(position_info)}")
    else:
        print("sfen not found in the book")


def inquire_position(book:Book, position_cmd:str):
    """
    positionコマンドを与えて、その経路すべてを調査する。
    """
    print("--- start inqure ---")

    cmd = position_cmd.split('moves')
    sfen = cmd[0].strip()
    if sfen == 'startpos':
        sfen = SFEN_START
    board = cshogi.Board(sfen)
    sfen = trim_sfen(board.sfen())

    if len(cmd) >= 2:
        moves = cmd[1].split()
    else:
        moves = []

    dump_sfen(book, sfen, moves[0] if moves else None)

    # 指し手で進めていく。
    for move , next_move in zip(moves , moves[1:] + [None]):
        print(f"move = {move}")
        checked_push_usi(board, move, context=position_cmd) # type:ignore
        sfen = trim_sfen(board.sfen())
        dump_sfen(book, sfen, next_move)

    print("--- end inqure ---")


# ============================================================
#                             main
# ============================================================

def user_input(from_gui:bool = False):
    """
    ユーザーからの入力受付。
    """
    book : Book = Book()
    book_miner_settings = load_book_miner_settings()
    command_defaults = CommandDefaults(game_ply_limit=book_miner_settings.max_book_ply)
    print("[StartupStage] stage=book_read message=定跡DBを読み込み中")
    load_latest_book_backup(book)
    print("[StartupStage] stage=book_read_done message=定跡DB読み込み完了")

    engine_manager = EngineManager(book_miner_settings, from_gui=from_gui)
    if from_gui:
        with book.lock:
            engine_manager.report_mining_progress(len(book.body), force=True)

    # 局面について思考するtask workerの開始
    print("[StartupStage] stage=task_worker message=探索worker起動中")
    engine_manager.start_task_workers(book)
    print("[StartupStage] stage=task_worker_done message=探索worker起動完了")

    def save_book_main():
        # lockは呼び出し元で行っているものとする。
        nonlocal book
        save_book_backup(book, BOOK_BACKUP_DIR)

    backup_condition = Condition()
    next_backup_timestamp = time.time() + book_miner_settings.auto_save_interval_seconds

    def reset_auto_backup_timer():
        nonlocal next_backup_timestamp
        with backup_condition:
            next_backup_timestamp = time.time() + book_miner_settings.auto_save_interval_seconds
            backup_condition.notify_all()

    def backup_worker():
        nonlocal next_backup_timestamp
        print("start backup worker..")
        while True:
            with backup_condition:
                next_backup_snapshot = next_backup_timestamp
                next_backup_time = scheduled_time_text(next_backup_snapshot)
                print(
                    f"[BackupNext] next={next_backup_time} "
                    f"interval={book_miner_settings.auto_save_interval_seconds}"
                )
                while True:
                    wait_seconds = next_backup_snapshot - time.time()
                    if wait_seconds <= 0:
                        break
                    backup_condition.wait(wait_seconds)
                    if next_backup_timestamp != next_backup_snapshot:
                        break
                if next_backup_timestamp != next_backup_snapshot:
                    continue

            def superseded():
                with backup_condition:
                    return next_backup_timestamp != next_backup_snapshot
            perform_auto_backup(book, BOOK_BACKUP_DIR, superseded)
            with backup_condition:
                if next_backup_timestamp == next_backup_snapshot:
                    next_backup_timestamp = time.time() + book_miner_settings.auto_save_interval_seconds
                backup_condition.notify_all()

    # backup用のタスクを開始。
    next_backup_time = scheduled_time_text(next_backup_timestamp)
    print("[StartupStage] stage=backup_service message=自動保存サービス起動中")
    Thread(target=backup_worker, daemon=True).start()
    print(
        f"[BackupServiceStarted] next={next_backup_time} "
        f"interval={book_miner_settings.auto_save_interval_seconds}"
    )

    time.sleep(2)
    print("[CommandReady] message=コマンド受付を開始しました。")

    # enable_print_log()

    peta_next_cancel = Event()
    peta_next_active = Event()
    peta_next_thread : Thread|None = None
    peta_unsolved_cancel = Event()
    peta_unsolved_active = Event()
    peta_unsolved_thread : Thread|None = None
    peta_shock_cancel = Event()
    peta_shock_active = Event()
    peta_shock_thread : Thread|None = None
    concurrent_manual_backup : Thread|None = None
    concurrent_manual_backup_active = Event()
    manual_backup_cancel = Event()
    while True:
        try:
            if not from_gui:
                print("[Q]uit [E]nqueue [H]elp> ", end='')
            inp = input().split()
            if not inp:
                continue
            i = inp[0].lower()
            if i == 'cancel-manual-backup':
                if concurrent_manual_backup_active.is_set():
                    manual_backup_cancel.set()
                else:
                    print('[ManualBackupCancelIgnored] no manual backup is running')
                continue
            if i == 'cancel-peta-shock':
                if peta_shock_active.is_set():
                    peta_shock_cancel.set()
                else:
                    print('[PetaShockCancelIgnored] no peta shock is running')
                continue
            if i == 'cancel-peta-unsolved':
                if peta_unsolved_active.is_set():
                    peta_unsolved_cancel.set()
                else:
                    print('[PetaUnsolvedCancelIgnored] no peta unsolved is running')
                continue
            if i == 'cancel-peta-next':
                if peta_next_active.is_set():
                    peta_next_cancel.set()
                else:
                    print('[PetaNextCancelIgnored] no peta next is running')
                continue
            if ((peta_next_active.is_set() or peta_unsolved_active.is_set())
                    and i in {'p', 'pl', 'peta_shock_latest', 'r', 'pn', 'pr', 'pj', 'peta_rejoin',
                              'peta-rejoin', 'pu', 'peta_unsolved', 'po', 'peta_opponent'}):
                print('Error : peta command is running. wait for peta command completion.')
                continue
            if (peta_shock_active.is_set()
                    and i in {'p', 'pl', 'peta_shock_latest', 'r', 'pn', 'pr', 'pj', 'peta_rejoin',
                              'peta-rejoin', 'pu', 'peta_unsolved', 'po', 'peta_opponent'}):
                print('Error : peta book is loading. wait for peta read completion.')
                continue
            if i == 'h':
                print("Help : ")
                print("  Q : quit")
                print("  ! : quit without saving")
                print("  W : write book backup        , w (ply_limit)")
                print("  cancel-manual-backup : cancel the running manual backup")
                print("  cancel-peta-unsolved : cancel the running peta unsolved")
                print("  E : enqueue positions        , e")
                print("  EB : enqueue branch positions , eb branch_width branch_depth")
                print("  SD  : set defaults           , sd eval_diff max_step game_ply_limit book_extend_ply eval_limit")
                print("  I : inquire                  , i [sfen]")
                print("  M : merge flipped positions")
                print("  B : bfs for ply")
                print("  R    : read peta shocked book , r (peta book path)")
                print("  P    : write backup, make and read peta shocked book")
                print("  PL   : make and read peta shocked book from latest backup")
                print("  cancel-peta-shock : cancel the running peta shock")
                print("  PN   : peta_shock next , pn (peta_eval_diff) (max_step) (game_ply_limit) (book_extend_ply) (eval_limit)")
                print("  PR  : peta refutation , pr (eval_refutation_margin) (peta_eval_diff) (max_step) (game_ply_limit) (book_extend_ply) (eval_limit)")
                print("  PJ   : peta rejoin , pj (eval_drop) (peta_eval_diff) (max_step) (game_ply_limit) (book_extend_ply) (eval_limit)")
                print("  PU   : peta unsolved , pu (min_depths) (max_step) (game_ply_limit) (book_extend_ply) (eval_limit)")
                print("  PO   : peta opponent , po (eval_diff) (max_step) (game_ply_limit) (book_extend_ply) (eval_limit)")
                print("  H : Help")

                # --- 削除したコマンド

                # print("  peta_check : check peta shocked book")
                # print("  peta_flood    : peta shocked book on floodgate , peta_flood [folder_path]")

            elif i == 'q':
                print("quit")
                engine_manager.global_settings.quit = True
                peta_next_cancel.set()
                peta_unsolved_cancel.set()
                if peta_next_thread is not None:
                    peta_next_thread.join()
                if peta_unsolved_thread is not None:
                    peta_unsolved_thread.join()
                if peta_shock_thread is not None and peta_shock_thread.is_alive():
                    peta_shock_cancel.set()
                    peta_shock_thread.join()
                if concurrent_manual_backup is not None:
                    concurrent_manual_backup.join()
                save_book_main()
                break

            elif i == '!':
                print("quit without saving")
                engine_manager.global_settings.quit = True
                peta_next_cancel.set()
                peta_unsolved_cancel.set()
                if peta_next_thread is not None:
                    peta_next_thread.join()
                if peta_unsolved_thread is not None:
                    peta_unsolved_thread.join()
                if peta_shock_thread is not None and peta_shock_thread.is_alive():
                    peta_shock_cancel.set()
                    peta_shock_thread.join()
                if concurrent_manual_backup is not None:
                    concurrent_manual_backup.join()
                break

            elif i == 'w':
                if concurrent_manual_backup_active.is_set():
                    print('Exception : command failed, command=w : manual backup is already running')
                    continue
                # 手数を指定して、その手数まで書き出す。
                # (peta_shock_nextのため)
                if len(inp) < 2:
                    ply_limit = None
                else:
                    ply_limit = int(inp[1])

                if concurrent_manual_backup is not None:
                    concurrent_manual_backup.join()
                manual_backup_cancel.clear()
                concurrent_manual_backup_active.set()
                def run_concurrent_backup(limit=ply_limit):
                    try:
                        path = write_to_yaneuraou_book(book, BOOK_BACKUP_DIR, limit, manual_backup_cancel,
                                                      on_saved=reset_auto_backup_timer if limit is None else None)
                        result = f'[ManualBackupDone] path={path}'
                    except PetaShockCancelled:
                        result = '[ManualBackupCancelled]'
                    except Exception as exc:
                        result = f'Exception : command failed, command=w : {exc}'
                    concurrent_manual_backup_active.clear()
                    print(result)
                concurrent_manual_backup = Thread(target=run_concurrent_backup, daemon=True)
                try:
                    concurrent_manual_backup.start()
                except Exception as exc:
                    concurrent_manual_backup_active.clear()
                    print(f"Exception : command failed, command=w : {exc}")

            elif i == 'reload-settings':
                try:
                    updated = load_book_miner_settings()
                except Exception as exc:
                    print(f"Exception : command failed, command=reload-settings : {exc}")
                    continue
                interval_changed = book_miner_settings.auto_save_interval_seconds != updated.auto_save_interval_seconds
                book_miner_settings.__dict__.update(updated.__dict__)
                command_defaults.game_ply_limit = updated.max_book_ply
                if interval_changed:
                    reset_auto_backup_timer()
                print('[SettingsApplied]')

            elif i == 'sd' or i == 'set-default':
                if len(inp) != 6:
                    print("Usage : sd eval_diff max_step game_ply_limit book_extend_ply eval_limit")
                    continue
                new_defaults = CommandDefaults(
                    eval_diff=int(inp[1]),
                    max_step=int(inp[2]),
                    game_ply_limit=int(inp[3]),
                    book_extend_ply=int(inp[4]),
                    eval_limit=int(inp[5]),
                )
                if new_defaults.eval_diff < 0:
                    print("Error : default eval_diff must be non-negative integer.")
                elif new_defaults.max_step <= 0:
                    print("Error : default max_step must be positive integer.")
                elif new_defaults.game_ply_limit <= 0:
                    print("Error : default game_ply_limit must be positive integer.")
                elif new_defaults.book_extend_ply < 0:
                    print("Error : default book_extend_ply must be non-negative integer.")
                elif new_defaults.eval_limit < 0:
                    print("Error : default eval_limit must be non-negative integer.")
                else:
                    command_defaults = new_defaults
                    print(
                        f"[DefaultSettings] eval_diff={command_defaults.eval_diff} "
                        f"max_step={command_defaults.max_step} "
                        f"game_ply_limit={command_defaults.game_ply_limit} "
                        f"book_extend_ply={command_defaults.book_extend_ply} "
                        f"eval_limit={command_defaults.eval_limit}"
                    )

            elif i == 'e':
                path = os.path.join(BOOK_DIR, THINK_SFENS_NAME)
                eval_limit = command_defaults.eval_limit
                max_book_ply = command_defaults.game_ply_limit
                book_extend_ply = command_defaults.book_extend_ply

                if len(inp) > 1:
                    print("Usage : e")
                else:
                    enqueue_position_commands_async(book, path, engine_manager,
                                                    eval_limit, max_book_ply, book_extend_ply)

            elif i == 'eb':
                path = os.path.join(BOOK_DIR, THINK_SFENS_NAME)
                eval_limit = command_defaults.eval_limit
                max_book_ply = command_defaults.game_ply_limit
                book_extend_ply = command_defaults.book_extend_ply

                if len(inp) != 3:
                    print("Usage : eb branch_width branch_depth")
                else:
                    branch_width = int(inp[1])
                    branch_depth = int(inp[2])
                    if branch_width <= 0:
                        print("Error : branch_width must be positive integer.")
                    elif branch_depth <= 0:
                        print("Error : branch_depth must be positive integer.")
                    else:
                        enqueue_position_commands_async(book, path, engine_manager,
                                                        eval_limit, max_book_ply, book_extend_ply,
                                                        branch_width, branch_depth)

            elif i == 'i':
                if len(inp) < 2:
                    sfen = 'startpos'
                else:
                    sfen = trim_sfen(' '.join(inp[1:]))

                inquire_position(book, sfen)

            elif i == 'm':
                merge_flipped_positions(book)
            
            elif i == 'b':
                Thread(target=lambda : bfs_for_ply(book), daemon=True).start()

            elif i == 'r':
                # peta_read
                peta_book_path = inp[1] if len(inp) >= 2 else None
                read_peta_book(peta_book_path)
                print("[PetaReadDone]")

            elif i == 'p':
                peta_shock_cancel.clear()
                peta_shock_active.set()
                settings_snapshot = replace(book_miner_settings)
                def run_shock():
                    try:
                        write_and_read_peta_book(book, reset_auto_backup_timer, settings_snapshot, peta_shock_cancel, emit_done=False)
                    except PetaShockCancelled:
                        result = '[PetaShockCancelled]'
                    except Exception as exc:
                        result = f'Exception : peta shock failed: {exc}'
                    else:
                        result = '[PetaCommandDone]'
                    peta_shock_active.clear()
                    print(result)
                peta_shock_thread = Thread(target=run_shock, daemon=True)
                try:
                    peta_shock_thread.start()
                except Exception:
                    peta_shock_active.clear()
                    raise

            elif i == 'pl' or i == 'peta_shock_latest':
                # latest regular backup -> peta_read
                print("start pl command : peta_shock latest backup, and read peta book.")
                peta_shock_cancel.clear()
                peta_shock_active.set()
                settings_snapshot = replace(book_miner_settings)
                def run_shock_latest():
                    try:
                        make_and_read_peta_book(None, settings_snapshot, peta_shock_cancel)
                        print("..pl command has done.")
                    except PetaShockCancelled:
                        result = '[PetaShockCancelled]'
                    except Exception as exc:
                        result = f'Exception : peta shock failed: {exc}'
                    else:
                        result = '[PetaCommandDone]'
                    peta_shock_active.clear()
                    print(result)
                peta_shock_thread = Thread(target=run_shock_latest, daemon=True)
                try:
                    peta_shock_thread.start()
                except Exception:
                    peta_shock_active.clear()
                    raise
            
            elif i == 'pn':
                # peta_next
                peta_eval_diff = parse_int_argument(inp, 1, command_defaults.eval_diff)
                max_step = parse_int_argument(inp, 2, command_defaults.max_step)
                max_book_ply = parse_int_argument(inp, 3, command_defaults.game_ply_limit)
                book_extend_ply = parse_int_argument(inp, 4, command_defaults.book_extend_ply)
                eval_limit = parse_int_argument(inp, 5, command_defaults.eval_limit)
                normal_fallback = parse_int_argument(inp, 6, 0)
                if normal_fallback not in (0, 1):
                    print("Error : normal book fallback must be 0 or 1.")
                    continue
                if peta_eval_diff < 0:
                    print("Error : peta_eval_diff must be non-negative integer.")
                    continue
                if max_book_ply <= 0:
                    print("Error : max_book_ply must be positive integer.")
                    continue
                if max_step <= 0:
                    print("Error : max_step must be positive integer.")
                    continue
                if book_extend_ply < 0:
                    print("Error : book_extend_ply must be non-negative integer.")
                    continue
                if eval_limit < 0:
                    print("Error : eval_limit must be non-negative integer.")
                    continue
                start_path = book_miner_settings.peta_next_start_sfens_path
                peta_next_cancel = Event()
                peta_next_active = Event()
                peta_next_active.set()
                def run_peta_next(diff=peta_eval_diff, steps=max_step, ply=max_book_ply,
                                  path=start_path, extend=book_extend_ply, limit=eval_limit,
                                  fallback=normal_fallback, cancel=peta_next_cancel, active=peta_next_active):
                    try:
                        peta_next(diff, steps, ply, path, extend, eval_limit=limit,
                                  fallback_book=book if fallback else None, cancel=cancel,
                                  before_done=active.clear)
                    except PetaNextCancelled:
                        active.clear()
                        print('[PetaNextCancelled]')
                    except Exception as exc:
                        active.clear()
                        print(f'Exception : peta command failed: {exc}')
                peta_next_thread = Thread(target=run_peta_next, daemon=True)
                try:
                    peta_next_thread.start()
                except Exception:
                    peta_next_active.clear()
                    raise

            elif i == 'pj' or i == 'peta_rejoin':
                # peta_rejoin
                has_eval_drop = len(inp) >= 7
                eval_drop = (
                    parse_int_argument(inp, 1, PETA_REJOIN_EVAL_DROP_DISABLED)
                    if has_eval_drop
                    else None
                )
                base_index = 2 if has_eval_drop else 1
                peta_eval_diff = parse_int_argument(inp, base_index, command_defaults.eval_diff)
                max_step = parse_int_argument(inp, base_index + 1, command_defaults.max_step)
                max_book_ply = parse_int_argument(inp, base_index + 2, command_defaults.game_ply_limit)
                book_extend_ply = parse_int_argument(inp, base_index + 3, command_defaults.book_extend_ply)
                eval_limit = parse_int_argument(inp, base_index + 4, command_defaults.eval_limit)
                if peta_eval_diff < 0:
                    print("Error : peta_eval_diff must be non-negative integer.")
                    continue
                if max_book_ply <= 0:
                    print("Error : max_book_ply must be positive integer.")
                    continue
                if max_step <= 0:
                    print("Error : max_step must be positive integer.")
                    continue
                if book_extend_ply < 0:
                    print("Error : book_extend_ply must be non-negative integer.")
                    continue
                if eval_limit < 0:
                    print("Error : eval_limit must be non-negative integer.")
                    continue
                peta_rejoin(
                    peta_eval_diff,
                    max_step,
                    max_book_ply,
                    book_miner_settings.peta_next_start_sfens_path,
                    book_extend_ply,
                    eval_limit=eval_limit,
                    eval_drop=eval_drop,
                )

            elif i == 'pr':
                # peta_refutation
                eval_refutation_margin = parse_int_argument(inp, 1, DEFAULT_EVAL_REFUTATION_MARGIN)
                peta_eval_diff = parse_int_argument(inp, 2, command_defaults.eval_diff)
                max_step = parse_int_argument(inp, 3, command_defaults.max_step)
                max_book_ply = parse_int_argument(inp, 4, command_defaults.game_ply_limit)
                book_extend_ply = parse_int_argument(inp, 5, command_defaults.book_extend_ply)
                eval_limit = parse_int_argument(inp, 6, command_defaults.eval_limit)
                if peta_eval_diff < 0:
                    print("Error : peta_eval_diff must be non-negative integer.")
                    continue
                if max_book_ply <= 0:
                    print("Error : max_book_ply must be positive integer.")
                    continue
                if max_step <= 0:
                    print("Error : max_step must be positive integer.")
                    continue
                if eval_refutation_margin < 0:
                    print("Error : eval_refutation_margin must be non-negative integer.")
                    continue
                if book_extend_ply < 0:
                    print("Error : book_extend_ply must be non-negative integer.")
                    continue
                if eval_limit < 0:
                    print("Error : eval_limit must be non-negative integer.")
                    continue
                peta_next(
                    peta_eval_diff,
                    max_step,
                    max_book_ply,
                    book_miner_settings.peta_next_start_sfens_path,
                    book_extend_ply,
                    book,
                    eval_refutation_margin,
                    eval_limit=eval_limit,
                )

            elif i == 'pu':
                # peta_unsolved
                depth_text = inp[1] if len(inp) > 1 and inp[1].lower() != 'none' else '10,8,6,4'
                depth_parts = depth_text.split(',')
                if not all(part.isascii() and part.isdecimal() for part in depth_parts):
                    print("Error : min_depths must be comma-separated non-negative integers.")
                    continue
                min_depths = tuple(int(part) for part in depth_parts)
                if any(depth > 2147483647 for depth in min_depths):
                    print("Error : min_depths must be comma-separated non-negative integers.")
                    continue
                max_step = parse_int_argument(inp, 2, command_defaults.max_step)
                max_book_ply = parse_int_argument(inp, 3, command_defaults.game_ply_limit)
                book_extend_ply = parse_int_argument(inp, 4, command_defaults.book_extend_ply)
                eval_limit = parse_int_argument(inp, 5, command_defaults.eval_limit)
                if max_book_ply <= 0:
                    print("Error : max_book_ply must be positive integer.")
                elif max_step <= 0:
                    print("Error : max_step must be positive integer.")
                elif book_extend_ply < 0:
                    print("Error : book_extend_ply must be non-negative integer.")
                elif eval_limit < 0:
                    print("Error : eval_limit must be non-negative integer.")
                else:
                    peta_unsolved_cancel = Event()
                    peta_unsolved_active = Event()
                    peta_unsolved_active.set()
                    def run_peta_unsolved(depths=min_depths, ply=max_book_ply, steps=max_step,
                                          extend=book_extend_ply, limit=eval_limit,
                                          cancel=peta_unsolved_cancel, active=peta_unsolved_active):
                        try:
                            peta_unsolved(depths, ply, steps, extend, eval_limit=limit, normal_book=book,
                                          cancel=cancel, before_done=active.clear)
                        except PetaNextCancelled:
                            active.clear()
                            print('[PetaUnsolvedCancelled]')
                        except Exception as exc:
                            active.clear()
                            print(f'Exception : peta command failed: {exc}')
                    peta_unsolved_thread = Thread(target=run_peta_unsolved, daemon=True)
                    try:
                        peta_unsolved_thread.start()
                    except Exception:
                        peta_unsolved_active.clear()
                        raise

            elif i == 'po':
                # peta_opponent
                eval_diff = parse_int_argument(inp, 1, command_defaults.eval_diff)
                max_step = parse_int_argument(inp, 2, command_defaults.max_step)
                max_book_ply = parse_int_argument(inp, 3, command_defaults.game_ply_limit)
                book_extend_ply = parse_int_argument(inp, 4, command_defaults.book_extend_ply)
                eval_limit = parse_int_argument(inp, 5, command_defaults.eval_limit)
                if eval_diff < 0:
                    print("Error : eval_diff must be non-negative integer.")
                elif max_book_ply <= 0:
                    print("Error : max_book_ply must be positive integer.")
                elif max_step <= 0:
                    print("Error : max_step must be positive integer.")
                elif book_extend_ply < 0:
                    print("Error : book_extend_ply must be non-negative integer.")
                elif eval_limit < 0:
                    print("Error : eval_limit must be non-negative integer.")
                else:
                    peta_opponent(
                        eval_diff,
                        max_book_ply,
                        max_step,
                        book_extend_ply,
                        eval_limit=eval_limit,
                    )

        except EOFError:
            engine_manager.global_settings.quit = True
            peta_next_cancel.set()
            peta_unsolved_cancel.set()
            if peta_next_thread is not None:
                peta_next_thread.join()
            if peta_unsolved_thread is not None:
                peta_unsolved_thread.join()
            if peta_shock_thread is not None and peta_shock_thread.is_alive():
                peta_shock_cancel.set()
                peta_shock_thread.join()
            if concurrent_manual_backup is not None:
                concurrent_manual_backup.join()
            break
        except Exception as e:
            print(f"Exception :{type(e).__name__}{e}\n{traceback.format_exc()}")


def parse_args()->argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--from_gui",
        action="store_true",
        help="suppress interactive prompts for BookMiner-gui.py",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    user_input(from_gui=args.from_gui)

if __name__ == '__main__':
    main()
