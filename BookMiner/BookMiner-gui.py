#!/usr/bin/env python3
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import json
import math
import os
import pickle
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tempfile
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

import json5


BASE_DIR = Path(__file__).resolve().parent
BOOK_MINER_SCRIPT = BASE_DIR / "BookMiner.py"
BOOK_MINER_CPP_EXE = BASE_DIR / "BookMinerCpp.exe"
BOOK_MINER_CPP_MIN_GUI_PROTOCOL = 1
BOOK_MINER_SETTINGS_PATH = BASE_DIR / "settings" / "book_miner_settings.json5"
BOOK_MINER_CPP_SETTINGS_PATH = BASE_DIR / "settings" / "book_miner_cpp_settings.json5"
KIF_MANAGER_SCRIPT = BASE_DIR.parent / "KifManager" / "kif-manager.py"
GUI_SETTINGS_PATH = BASE_DIR / "BookMiner-gui.pickle"
THINK_SFENS_COMMAND_PATH = "book/think_sfens.txt"
AUTO_THINK_SFENS_COMMAND_PATH = "book/think_sfens-tmp.txt"
THINK_SFENS_PATH = BASE_DIR / THINK_SFENS_COMMAND_PATH
AUTO_THINK_SFENS_PATH = BASE_DIR / AUTO_THINK_SFENS_COMMAND_PATH
MINING_SETTING_DEFAULTS = {
    "auto_save_interval_seconds": 10800,
    "auto_peta_shock_every_n_saves": 3,
    "peta_next_start_sfens_path": "book/peta_start_sfens.txt",
    "max_book_ply": 200,
    "peta_shock_threads": 4,
    "consecutive_node_ratio": 0.8,
}


def check_bookminer_cpp_protocol(executable: Path) -> int:
    """Check a copy in an empty directory so an old binary cannot load the real book."""
    with tempfile.TemporaryDirectory(prefix="bookminer-version-") as directory:
        isolated = Path(directory)
        candidate = isolated / executable.name
        shutil.copy2(executable, candidate)
        # Dynamic Windows builds may require DLLs shipped next to the executable.
        for dll in executable.parent.iterdir():
            if dll.is_file() and dll.suffix.lower() == '.dll':
                shutil.copy2(dll, isolated / dll.name)
        try:
            result = subprocess.run([str(candidate), '--gui-protocol-version', '--from_gui',
                                     '--work-dir', str(isolated)], cwd=isolated,
                                    input='!\n', stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    encoding='utf-8', errors='replace', timeout=10, check=False)
        except subprocess.TimeoutExpired as exc:
            raise ValueError('バージョン確認がタイムアウトしました。') from exc
        match = re.fullmatch(r'BookMinerCpp-GUI-Protocol ([0-9]+)\s*', result.stdout)
        if result.returncode != 0 or match is None:
            raise ValueError('GUI 対応バージョンを確認できません。古い実行ファイルの可能性があります。')
        version = int(match.group(1))
        if version < BOOK_MINER_CPP_MIN_GUI_PROTOCOL:
            raise ValueError(f'GUI 対応バージョン {version} は古すぎます（必要: {BOOK_MINER_CPP_MIN_GUI_PROTOCOL} 以上）。')
        return version


def auto_peta_schedule_text(next_backup: datetime | None, interval: int | None,
                            count: int, every: int, *, pending: bool = False,
                            running: bool = False, saving: bool = False) -> str:
    if pending:
        return "次回自動peta shock 開始待ち"
    if running:
        return "自動peta shock 実行中"
    if every == 0:
        return "自動peta shock 無効"
    if saving:
        return "次回自動peta shock 自動保存中"
    if next_backup is None or interval is None:
        return "次回自動peta shock -"
    remaining = max(1, every - count)
    try:
        scheduled = next_backup + timedelta(seconds=interval * (remaining - 1))
    except OverflowError:
        return f"次回自動peta shock 自動保存あと{remaining}回"
    return f"次回自動peta shock {scheduled:%Y/%m/%d %H:%M:%S}頃（自動保存あと{remaining}回）"


def load_mining_settings(path: Path) -> dict:
    if not path.exists():
        return dict(MINING_SETTING_DEFAULTS)
    with path.open(encoding="utf-8-sig") as file:
        raw = json5.load(file, allow_duplicate_keys=False)
    if not isinstance(raw, dict):
        raise ValueError("設定ファイルのルートはオブジェクトである必要があります。")
    result = {key: raw.get(key, value) for key, value in MINING_SETTING_DEFAULTS.items()}
    for key in ("auto_save_interval_seconds", "auto_peta_shock_every_n_saves", "max_book_ply", "peta_shock_threads"):
        value = result[key]
        minimum = 0 if key == "auto_peta_shock_every_n_saves" else 1
        maximum = 4294967295 if key == "peta_shock_threads" else 2147483647
        if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
            raise ValueError(f"{key} の値が不正です: {value}")
    if not isinstance(result["peta_next_start_sfens_path"], str) or not result["peta_next_start_sfens_path"].strip():
        raise ValueError("peta_next_start_sfens_path は空にできません。")
    ratio = result["consecutive_node_ratio"]
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not math.isfinite(ratio) or not 0 < ratio <= 100:
        raise ValueError("consecutive_node_ratio は 0 より大きく 100 以下で指定してください。")
    return result


_JSON5_TOKEN = re.compile(r'''\s+|//[^\r\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[{}\[\]:,]|[^\s{}\[\]:,]+''')


def save_mining_settings(path: Path, updates: dict, source: Path | None = None) -> None:
    """Update top-level scalar fields while preserving comments and unrelated settings."""
    source = path if path.exists() else source
    original = source.read_text(encoding="utf-8-sig") if source and source.exists() else "{}\n"
    parsed = json5.loads(original, allow_duplicate_keys=False)
    if not isinstance(parsed, dict):
        raise ValueError("設定ファイルのルートはオブジェクトである必要があります。")
    tokens = [m for m in _JSON5_TOKEN.finditer(original)
              if not m.group().isspace() and not m.group().startswith(("//", "/*"))]
    if not tokens or tokens[0].group() != "{":
        raise ValueError("設定ファイルの形式を認識できません。")
    depth = 0
    replacements = []
    found = set()
    closing = None
    for index, token in enumerate(tokens):
        text = token.group()
        if depth == 1 and index + 2 < len(tokens) and tokens[index + 1].group() == ":":
            try:
                key = next(iter(json5.loads("{" + text + ":null}")))
            except Exception:
                key = None
            if key in updates:
                value_token = tokens[index + 2]
                if value_token.group() in ("{", "[", "}", "]", ","):
                    raise ValueError(f"{key} は単一の値で指定してください。")
                replacements.append((value_token.start(), value_token.end(), json.dumps(updates[key], ensure_ascii=False)))
                found.add(key)
        if text in ("{", "["):
            depth += 1
        elif text in ("}", "]"):
            depth -= 1
            if depth == 0:
                closing = index
                break
    if closing is None:
        raise ValueError("設定ファイルの形式を認識できません。")
    missing = [key for key in updates if key not in found]
    if missing:
        previous = tokens[closing - 1].group()
        prefix = "" if previous in ("{", ",") else ","
        addition = prefix + "\n" + "".join(f"    {key}: {json.dumps(updates[key], ensure_ascii=False)},\n" for key in missing)
        replacements.append((tokens[closing].start(), tokens[closing].start(), addition))
    edited = original
    for start, end, value in sorted(replacements, reverse=True):
        edited = edited[:start] + value + edited[end:]
    verified = json5.loads(edited, allow_duplicate_keys=False)
    if any(verified.get(key) != value for key, value in updates.items()):
        raise ValueError("設定ファイルの更新を確認できません。")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False, newline="") as file:
            temporary = file.name
            file.write(edited)
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
GUI_SETTING_DEFAULTS = {
    "default_eval_diff": "30",
    "default_max_step": "99999",
    "peta_next_eval_diff": "",
    "peta_next_normal_fallback": "0",
    "peta_refutation_eval_diff": "",
    "peta_rejoin_eval_drop": "",
    "peta_rejoin_eval_diff": "",
    "peta_next_max_step": "",
    "peta_refutation_max_step": "",
    "peta_rejoin_max_step": "",
    "peta_refutation_eval_refu": "100",
    "peta_next_book_extend_ply": "",
    "peta_refutation_book_extend_ply": "",
    "peta_rejoin_book_extend_ply": "",
    "peta_unsolved_book_extend_ply": "",
    "peta_unsolved_min_depths": "10,8,6,4",
    "peta_unsolved_max_step": "",
    "peta_opponent_eval_diff": "",
    "peta_opponent_max_step": "",
    "peta_opponent_book_extend_ply": "",
    "eval_limit": "400",
    "game_ply_limit": "200",
    "enqueue_book_extend_ply": "6",
    "enqueue_branch_width": "0",
    "enqueue_branch_depth": "0",
    "peta_next_ply_limit": "",
    "peta_refutation_ply_limit": "",
    "peta_rejoin_ply_limit": "",
    "peta_unsolved_ply_limit": "",
    "peta_opponent_ply_limit": "",
    "peta_next_eval_limit": "",
    "peta_refutation_eval_limit": "",
    "peta_rejoin_eval_limit": "",
    "peta_unsolved_eval_limit": "",
    "peta_opponent_eval_limit": "",
    "auto_step2_peta_next": "1",
    "auto_step2_peta_refutation": "0",
    "auto_step2_peta_rejoin": "0",
    "auto_step2_peta_unsolved": "0",
    "auto_step2_peta_opponent": "0",
    "auto_enqueue_threshold": "1000",
    "log_view_mode": "2x2",
    "task_list_mode": "1",
    "step2_collapsed": "0",
}
BOOK_PROGRESS_RE = re.compile(r"\[Book(Read|Write)(Start|Progress|Done)\]\s+(\d+)/(\d+|\?)")
PETA_BOOK_POSITIONS_RE = re.compile(r"\[PetaBookPositions\]\s+positions=(\d+)")
TASK_QUEUE_PROGRESS_RE = re.compile(r"\[TaskQueue(Start|Progress|Done)\]\s+(\d+)/(\d+|\?)")
TASK_QUEUE_JOB_STATUS_RE = re.compile(r"\[TaskQueue(Start|Progress|JobDone|Done)\]\s+(\d+)/(\d+|\?)(.*)")
TASK_QUEUE_FIELD_RE = re.compile(r"\b([A-Za-z_]+)=([^\s]+)")
MINING_PROGRESS_RE = re.compile(r"\[MiningProgress\]")
STARTUP_STAGE_RE = re.compile(r"\[StartupStage\]\s+stage=(\S+)\s+message=(.*)")
ENGINE_INIT_RE = re.compile(r"\[EngineInit(Start|Progress|Done)\]\s+(\d+)/(\d+)")
ENGINE_READY_RE = re.compile(r"\[EngineReadyProgress\]\s+(\d+)/(\d+)")
ENGINE_ALIVE_RE = re.compile(r"\[EngineAlive\]\s+(\d+)/(\d+)")
BACKUP_STATUS_RE = re.compile(r"\[(BackupServiceStarted|BackupNext|BackupStart|BackupDone)\](.*)")
COMMAND_READY_RE = re.compile(r"\[CommandReady\]")
PETA_COMMAND_DONE_RE = re.compile(r"\[PetaCommandDone\]")
PETA_READ_DONE_RE = re.compile(r"\[PetaReadDone\]")
PETA_NEXT_DONE_RE = re.compile(r"\[PetaNextDone\]")
PETA_REFUTATION_DONE_RE = re.compile(r"\[(?:PetaRefutationDone|PetaNextRefutationDone)\]")
PETA_REJOIN_DONE_RE = re.compile(r"\[PetaRejoinDone\]")
PETA_UNSOLVED_DONE_RE = re.compile(r"\[PetaUnsolvedDone\]")
PETA_OPPONENT_DONE_RE = re.compile(r"\[PetaOpponentDone\]")
MANUAL_BACKUP_DONE_RE = re.compile(r"\[ManualBackupDone\]", re.IGNORECASE)
PETA_MAKEBOOK_START_RE = re.compile(r"start peta_shock makebook", re.IGNORECASE)
PETA_MAKEBOOK_DONE_RE = re.compile(r"\.\.peta_shock makebook has done|peta_shock makebook failed", re.IGNORECASE)
PETA_MAKEBOOK_CONTEXT_RE = re.compile(
    r"^\s*(?:\[[^\]]+\]\s*)?(engine path|source book|peta book|command)\s*=",
    re.IGNORECASE,
)
PETA_MAKEBOOK_LINE_RE = re.compile(
    r"retrograde analysis|read a book db|write a book db|makebook peta_shock",
    re.IGNORECASE,
)
PETA_COMMAND_LOG_MIRROR_RE = re.compile(
    r"start (?:p|pl) command|\.\.(?:p|pl) command has done|"
    r"read peta shocked book|reading the peta_book has done",
    re.IGNORECASE,
)
YANEURAOU_PROGRESS_BAR_RE = re.compile(r"^\s*0%\s+\[.*\]\s+100%\s*$")
STEP_BUTTON_WIDTH = 12
PETA_STEP_BUTTON_WIDTH = 16
PETA_BUTTON_STYLE = "PetaLeft.TButton"
DEFAULT_WINDOW_WIDTH = 1280
DEFAULT_WINDOW_HEIGHT = 640
MIN_WINDOW_WIDTH = 760
MIN_WINDOW_HEIGHT = 520
WINDOW_SCREEN_MARGIN = 48
LOG_MAX_LINES = 1000
LOG_TRIM_THRESHOLD = 1200
MINING_STATS_SAMPLE_INTERVAL_MS = 60 * 1000
MINING_STATS_WINDOW_SECONDS = 10 * 60
AUTO_ENQUEUE_IDLE = "idle"
AUTO_ENQUEUE_NEXT = "peta_next"
AUTO_ENQUEUE_ENQUEUE = "enqueue"
AUTO_STEP2_PETA_NEXT = "peta_next"
AUTO_STEP2_PETA_REFUTATION = "peta_refutation"
AUTO_STEP2_PETA_REJOIN = "peta_rejoin"
AUTO_STEP2_PETA_UNSOLVED = "peta_unsolved"
AUTO_STEP2_PETA_OPPONENT = "peta_opponent"
AUTO_STEP2_ORDER = [
    AUTO_STEP2_PETA_NEXT,
    AUTO_STEP2_PETA_REJOIN,
    AUTO_STEP2_PETA_OPPONENT,
    AUTO_STEP2_PETA_REFUTATION,
    AUTO_STEP2_PETA_UNSOLVED,
]
LOG_PANES = [
    ("other", "コマンドログ", "コマンド", 8),
    ("task", "タスク状況ログ", "タスク状況", 7),
    ("search", "探索ログ", "探索", 10),
    ("peta", "petaログ", "peta", 7),
]
LOG_GRID_HEIGHT = 8
LOG_VIEW_MODES = [
    ("4x1", "4×1"),
    ("1x4", "1×4"),
    ("2x2", "2×2"),
    ("tabs", "タブ化"),
]
LOG_VIEW_MODE_LABELS = {key: label for key, label in LOG_VIEW_MODES}
LOG_VIEW_MODE_KEYS = {label: key for key, label in LOG_VIEW_MODES}


@dataclass
class TaskJobListItem:
    job_id: int
    eval_limit: int | str | None
    game_ply_limit: int | str | None
    book_extend_ply: str | None
    branch: str | None
    deferred: int
    taken: int
    total: int | None
    remaining: int | None


@dataclass
class MiningSample:
    timestamp: float
    positions: int
    searched_positions: int | None
    nodes: int | None


@dataclass(frozen=True)
class ThinkSfenMetadata:
    book_extend_ply: int | None = None
    eval_limit: int | None = None
    game_ply_limit: int | None = None


def normalize_log_view_mode(value: str | None) -> str:
    if value in LOG_VIEW_MODE_LABELS:
        return value
    if value in LOG_VIEW_MODE_KEYS:
        return LOG_VIEW_MODE_KEYS[value]
    if value == "stack":
        return "4x1"
    if value == "tabbed":
        return "tabs"
    return GUI_SETTING_DEFAULTS["log_view_mode"]


def load_gui_settings() -> dict[str, str]:
    if not GUI_SETTINGS_PATH.is_file():
        return {}

    try:
        with open(GUI_SETTINGS_PATH, "rb") as f:
            data = pickle.load(f)
    except (OSError, pickle.PickleError, EOFError, AttributeError, TypeError):
        return {}

    if not isinstance(data, dict):
        return {}

    settings: dict[str, str] = {}
    for key in GUI_SETTING_DEFAULTS:
        value = data.get(key)
        if isinstance(value, str):
            settings[key] = value
        elif value is not None:
            settings[key] = str(value)

    legacy_eval_diff = data.get("eval_diff")
    if isinstance(legacy_eval_diff, str) and legacy_eval_diff.strip():
        settings.setdefault("peta_next_eval_diff", legacy_eval_diff)
        settings.setdefault("peta_refutation_eval_diff", legacy_eval_diff)

    legacy_eval_refu = data.get("eval_refutation_margin")
    if isinstance(legacy_eval_refu, str) and legacy_eval_refu.strip():
        settings.setdefault("peta_refutation_eval_refu", legacy_eval_refu)


    legacy_renamed_keys = {
        "peta_next_refutation_eval_diff": "peta_refutation_eval_diff",
        "peta_next_refutation_max_step": "peta_refutation_max_step",
        "peta_next_refutation_eval_refu": "peta_refutation_eval_refu",
        "peta_next_refutation_book_extend_ply": "peta_refutation_book_extend_ply",
        "peta_next_refutation_ply_limit": "peta_refutation_ply_limit",
        "auto_step2_peta_next_refutation": "auto_step2_peta_refutation",
    }
    for legacy_key, new_key in legacy_renamed_keys.items():
        value = data.get(legacy_key)
        if new_key not in settings and isinstance(value, str):
            settings[new_key] = value

    legacy_book_extend_ply = data.get("think_command_ply")
    if "enqueue_book_extend_ply" not in data and isinstance(legacy_book_extend_ply, str):
        settings["enqueue_book_extend_ply"] = legacy_book_extend_ply

    return settings


def settings_bool(value: str | None, default: str) -> bool:
    text = str(value if value is not None else default).strip().lower()
    return text in {"1", "true", "yes", "on"}


def split_think_sfen_metadata(line: str) -> tuple[str, ThinkSfenMetadata]:
    parts = line.split(",")
    position_cmd = parts[0].strip()
    book_extend_ply: int | None = None
    eval_limit: int | None = None
    game_ply_limit: int | None = None
    for raw_meta in parts[1:]:
        meta = raw_meta.strip()
        if not meta or "=" not in meta:
            continue
        key, value = [x.strip() for x in meta.split("=", 1)]
        if key == "book_extend_ply" and value.lower() != "none":
            try:
                parsed = int(value)
            except ValueError:
                continue
            if parsed >= 0:
                book_extend_ply = parsed
        elif key == "eval_limit" and value.lower() != "none":
            try:
                parsed = int(value)
            except ValueError:
                continue
            if parsed >= 0:
                eval_limit = parsed
        elif key == "game_ply_limit" and value.lower() != "none":
            try:
                parsed = int(value)
            except ValueError:
                continue
            if parsed > 0:
                game_ply_limit = parsed
    return position_cmd, ThinkSfenMetadata(book_extend_ply, eval_limit, game_ply_limit)


def merge_think_sfen_metadata(position: str, old: ThinkSfenMetadata, new: ThinkSfenMetadata) -> str:
    fields = []
    for name, first, second in (
        ("book_extend_ply", old.book_extend_ply, new.book_extend_ply),
        ("eval_limit", old.eval_limit, new.eval_limit),
        ("game_ply_limit", old.game_ply_limit, new.game_ply_limit),
    ):
        values = [value for value in (first, second) if value is not None]
        if values:
            fields.append(f"{name}={max(values)}")
    return position + (", " + ", ".join(fields) if fields else "")


def configure_initial_window_size(root: tk.Tk) -> None:
    root.update_idletasks()
    max_width = max(MIN_WINDOW_WIDTH, root.winfo_screenwidth() - WINDOW_SCREEN_MARGIN)
    max_height = max(MIN_WINDOW_HEIGHT, root.winfo_screenheight() - WINDOW_SCREEN_MARGIN)
    width = min(max(DEFAULT_WINDOW_WIDTH, root.winfo_reqwidth()), max_width)
    height = min(max(DEFAULT_WINDOW_HEIGHT, root.winfo_reqheight()), max_height)
    root.geometry(f"{width}x{height}")
    root.minsize(min(MIN_WINDOW_WIDTH, width), min(MIN_WINDOW_HEIGHT, height))


class Tooltip:
    def __init__(self, widget: tk.Widget, text: str) -> None:
        self.widget = widget
        self.text = text
        self.window: tk.Toplevel | None = None
        widget.bind("<Enter>", self.show)
        widget.bind("<Leave>", self.hide)

    def show(self, _event: tk.Event | None = None) -> None:
        if self.window is not None:
            return
        x = self.widget.winfo_rootx() + 20
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.window = tk.Toplevel(self.widget)
        self.window.wm_overrideredirect(True)
        self.window.wm_geometry(f"+{x}+{y}")
        label = ttk.Label(
            self.window,
            text=self.text,
            justify="left",
            padding=(8, 5),
            relief="solid",
            borderwidth=1,
            wraplength=420,
        )
        label.pack()

    def hide(self, _event: tk.Event | None = None) -> None:
        if self.window is not None:
            self.window.destroy()
            self.window = None


def configured_bookminer_cpp_path(base_dir: Path, settings_path: Path) -> tuple[Path, bool]:
    if not settings_path.is_file():
        return base_dir / "BookMinerCpp.exe", False
    with settings_path.open(encoding="utf-8-sig") as file:
        settings = json5.load(file)
    if not isinstance(settings, dict):
        raise ValueError(f"設定ファイルの内容はオブジェクトである必要があります: {settings_path}")
    if "bookminer_cpp_path" not in settings:
        return base_dir / "BookMinerCpp.exe", False
    value = settings["bookminer_cpp_path"]
    if not isinstance(value, str) or not value.strip():
        raise ValueError("bookminer_cpp_path は空でないパス文字列を指定してください。")
    path = Path(value.strip()).expanduser()
    return (path if path.is_absolute() else base_dir / path), True


def find_vscode() -> str | None:
    if os.name != "nt":
        return shutil.which("code")
    candidates = [shutil.which("Code.exe")]
    launcher = shutil.which("code")
    if launcher:
        candidates.append(str(Path(launcher).parent.parent / "Code.exe"))
    for variable in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(variable)
        if root:
            base = Path(root) / "Programs" if variable == "LOCALAPPDATA" else Path(root)
            candidates.append(str(base / "Microsoft VS Code" / "Code.exe"))
    return next((path for path in candidates if path and Path(path).is_file()), None)


class BookMinerGui(ttk.Frame):
    def __init__(self, master: tk.Tk, *, enable_shogidb: bool = False, use_cpp: bool = False,
                 cpp_executable: Path | None = None) -> None:
        super().__init__(master, padding=12)
        gui_settings = load_gui_settings()
        try:
            initial_settings_path = (BOOK_MINER_CPP_SETTINGS_PATH if use_cpp and not BOOK_MINER_SETTINGS_PATH.exists()
                                     and BOOK_MINER_CPP_SETTINGS_PATH.exists() else BOOK_MINER_SETTINGS_PATH)
            mining_settings = load_mining_settings(initial_settings_path)
        except Exception as exc:
            messagebox.showerror("設定エラー", f"BookMiner設定を読み込めません: {exc}")
            mining_settings = dict(MINING_SETTING_DEFAULTS)
        self.mining_settings = mining_settings
        self.setting_minutes = tk.StringVar(value=str(Decimal(str(mining_settings["auto_save_interval_seconds"])) / 60))
        self.setting_shock_every = tk.StringVar(value=str(mining_settings["auto_peta_shock_every_n_saves"]))
        self.setting_start_path = tk.StringVar(value=str(mining_settings["peta_next_start_sfens_path"]))
        self.setting_max_ply = tk.StringVar(value=str(mining_settings["max_book_ply"]))
        self.setting_threads = tk.StringVar(value=str(mining_settings["peta_shock_threads"]))
        self.setting_node_ratio = tk.StringVar(value=str(mining_settings["consecutive_node_ratio"]))
        self.setting_status = tk.StringVar(value="")
        self.auto_backup_count = 0
        self.manual_shock_auto_saves = 0
        self.auto_peta_pending = False
        self.backup_in_progress = False
        self.next_backup_at: datetime | None = None
        self.next_backup_interval: int | None = None
        self.ignore_current_backup = False
        self.settings_apply_pending = False
        self.settings_apply_outstanding = 0
        self.settings_apply_latest_sent = False
        self.master = master
        self.enable_shogidb = enable_shogidb
        self.use_cpp = use_cpp
        self.cpp_executable = cpp_executable or BOOK_MINER_CPP_EXE
        self.bookminer_name = self.cpp_executable.name if use_cpp else "BookMiner.py"
        self.process: subprocess.Popen[str] | None = None
        self.output_queue: queue.Queue[str | None] = queue.Queue()
        self.output_buffer = ""
        self.log_widgets: dict[str, list[scrolledtext.ScrolledText]] = {}
        log_view_mode = normalize_log_view_mode(gui_settings.get("log_view_mode"))
        self.log_view_mode = tk.StringVar(value=LOG_VIEW_MODE_LABELS[log_view_mode])
        self.log_view_frames: dict[str, ttk.Frame] = {}
        self.task_list_mode_enabled = tk.BooleanVar(
            value=settings_bool(
                gui_settings.get("task_list_mode"),
                GUI_SETTING_DEFAULTS["task_list_mode"],
            )
        )
        self.step2_collapsed = tk.BooleanVar(
            value=settings_bool(
                gui_settings.get("step2_collapsed"),
                GUI_SETTING_DEFAULTS["step2_collapsed"],
            )
        )
        self.task_job_items: dict[int, TaskJobListItem] = {}
        self.task_job_states: dict[int, str] = {}
        self.completed_task_jobs: set[int] = set()
        self.task_job_views: list[tuple[scrolledtext.ScrolledText, ttk.Frame, ttk.Treeview]] = []
        self.backup_status = tk.StringVar(value="次回自動保存 -")
        self.auto_peta_status = tk.StringVar(value="次回自動peta shock -")
        self.book_positions_text = "定跡局面数 -"
        self.peta_positions_count = 0
        self.peta_positions_text = "peta定跡局面数 0"
        self.reading_peta_book = False
        self.engine_status_text = "エンジン起動数 -"
        self.enqueue_status_text = "enqueue -"
        self.mining_status = tk.StringVar(value="")
        self.latest_mining_positions: int | None = None
        self.latest_mining_searched_positions: int | None = None
        self.latest_mining_nodes: int | None = None
        self.mining_samples: list[MiningSample] = []
        self._update_mining_status()
        self.command_ready = False
        self.command_buttons: list[ttk.Widget] = []
        self.auto_enqueue_enabled = tk.BooleanVar(value=False)
        self.auto_enqueue_threshold = tk.StringVar(
            value=gui_settings.get("auto_enqueue_threshold", GUI_SETTING_DEFAULTS["auto_enqueue_threshold"])
        )
        self.auto_enqueue_state = AUTO_ENQUEUE_IDLE
        self.auto_step2_queue: list[str] = []
        self.auto_current_step2: str | None = None
        self.auto_tmp_seen: dict[tuple[str, bool, bool, bool], str] = {}
        self.busy_action: str | None = None
        self.peta_next_cancel_pending = False
        self.peta_unsolved_cancel_pending = False
        self.peta_shock_cancel_pending = False
        self.enqueue_pending = False
        self.manual_backup_pending = False
        self.manual_backup_cancel_pending = False
        self.peta_makebook_active = False
        self.task_queue_remaining: int | None = None
        self.task_queue_total_highwater = 0
        self.task_queue_taken_highwater = 0

        self.default_eval_diff = tk.StringVar(
            value=gui_settings.get("default_eval_diff", GUI_SETTING_DEFAULTS["default_eval_diff"])
        )
        self.default_max_step = tk.StringVar(
            value=gui_settings.get("default_max_step", GUI_SETTING_DEFAULTS["default_max_step"])
        )

        self.peta_next_eval_diff = tk.StringVar(
            value=gui_settings.get(
                "peta_next_eval_diff",
                gui_settings.get("eval_diff", GUI_SETTING_DEFAULTS["peta_next_eval_diff"]),
            )
        )
        self.peta_refutation_eval_diff = tk.StringVar(
            value=gui_settings.get(
                "peta_refutation_eval_diff",
                gui_settings.get("eval_diff", GUI_SETTING_DEFAULTS["peta_refutation_eval_diff"]),
            )
        )
        self.peta_rejoin_eval_diff = tk.StringVar(
            value=gui_settings.get(
                "peta_rejoin_eval_diff",
                gui_settings.get("eval_diff", GUI_SETTING_DEFAULTS["peta_rejoin_eval_diff"]),
            )
        )
        self.peta_rejoin_eval_drop = tk.StringVar(
            value=gui_settings.get(
                "peta_rejoin_eval_drop",
                GUI_SETTING_DEFAULTS["peta_rejoin_eval_drop"],
            )
        )
        self.peta_next_max_step = tk.StringVar(
            value=gui_settings.get(
                "peta_next_max_step",
                gui_settings.get("max_step", GUI_SETTING_DEFAULTS["peta_next_max_step"]),
            )
        )
        self.peta_refutation_max_step = tk.StringVar(
            value=gui_settings.get(
                "peta_refutation_max_step",
                GUI_SETTING_DEFAULTS["peta_refutation_max_step"],
            )
        )
        self.peta_rejoin_max_step = tk.StringVar(
            value=gui_settings.get(
                "peta_rejoin_max_step",
                GUI_SETTING_DEFAULTS["peta_rejoin_max_step"],
            )
        )
        self.peta_refutation_eval_refu = tk.StringVar(
            value=gui_settings.get(
                "peta_refutation_eval_refu",
                GUI_SETTING_DEFAULTS["peta_refutation_eval_refu"],
            )
        )
        self.peta_next_book_extend_ply = tk.StringVar(
            value=gui_settings.get(
                "peta_next_book_extend_ply",
                GUI_SETTING_DEFAULTS["peta_next_book_extend_ply"],
            )
        )
        self.peta_refutation_book_extend_ply = tk.StringVar(
            value=gui_settings.get(
                "peta_refutation_book_extend_ply",
                GUI_SETTING_DEFAULTS["peta_refutation_book_extend_ply"],
            )
        )
        self.peta_rejoin_book_extend_ply = tk.StringVar(
            value=gui_settings.get(
                "peta_rejoin_book_extend_ply",
                GUI_SETTING_DEFAULTS["peta_rejoin_book_extend_ply"],
            )
        )
        self.peta_unsolved_book_extend_ply = tk.StringVar(
            value=gui_settings.get(
                "peta_unsolved_book_extend_ply",
                GUI_SETTING_DEFAULTS["peta_unsolved_book_extend_ply"],
            )
        )
        self.peta_unsolved_min_depths = tk.StringVar(
            value=gui_settings.get(
                "peta_unsolved_min_depths",
                GUI_SETTING_DEFAULTS["peta_unsolved_min_depths"],
            )
        )
        self.peta_unsolved_max_step = tk.StringVar(
            value=gui_settings.get(
                "peta_unsolved_max_step",
                GUI_SETTING_DEFAULTS["peta_unsolved_max_step"],
            )
        )
        self.peta_opponent_eval_diff = tk.StringVar(
            value=gui_settings.get(
                "peta_opponent_eval_diff",
                GUI_SETTING_DEFAULTS["peta_opponent_eval_diff"],
            )
        )
        self.peta_opponent_max_step = tk.StringVar(
            value=gui_settings.get(
                "peta_opponent_max_step",
                GUI_SETTING_DEFAULTS["peta_opponent_max_step"],
            )
        )
        self.peta_opponent_book_extend_ply = tk.StringVar(
            value=gui_settings.get(
                "peta_opponent_book_extend_ply",
                GUI_SETTING_DEFAULTS["peta_opponent_book_extend_ply"],
            )
        )
        self.eval_limit = tk.StringVar(value=gui_settings.get("eval_limit", GUI_SETTING_DEFAULTS["eval_limit"]))
        self.game_ply_limit = tk.StringVar(value=str(mining_settings["max_book_ply"]))
        self.enqueue_book_extend_ply = tk.StringVar(
            value=gui_settings.get("enqueue_book_extend_ply", GUI_SETTING_DEFAULTS["enqueue_book_extend_ply"])
        )
        self.enqueue_branch_width = tk.StringVar(
            value=gui_settings.get("enqueue_branch_width", GUI_SETTING_DEFAULTS["enqueue_branch_width"])
        )
        self.enqueue_branch_depth = tk.StringVar(
            value=gui_settings.get("enqueue_branch_depth", GUI_SETTING_DEFAULTS["enqueue_branch_depth"])
        )
        self.peta_next_ply_limit = tk.StringVar(
            value=gui_settings.get("peta_next_ply_limit", GUI_SETTING_DEFAULTS["peta_next_ply_limit"])
        )
        self.peta_refutation_ply_limit = tk.StringVar(
            value=gui_settings.get(
                "peta_refutation_ply_limit",
                GUI_SETTING_DEFAULTS["peta_refutation_ply_limit"],
            )
        )
        self.peta_rejoin_ply_limit = tk.StringVar(
            value=gui_settings.get(
                "peta_rejoin_ply_limit",
                GUI_SETTING_DEFAULTS["peta_rejoin_ply_limit"],
            )
        )
        self.peta_unsolved_ply_limit = tk.StringVar(
            value=gui_settings.get(
                "peta_unsolved_ply_limit",
                GUI_SETTING_DEFAULTS["peta_unsolved_ply_limit"],
            )
        )
        self.peta_opponent_ply_limit = tk.StringVar(
            value=gui_settings.get(
                "peta_opponent_ply_limit",
                GUI_SETTING_DEFAULTS["peta_opponent_ply_limit"],
            )
        )
        self.peta_next_eval_limit = tk.StringVar(
            value=gui_settings.get("peta_next_eval_limit", GUI_SETTING_DEFAULTS["peta_next_eval_limit"])
        )
        self.peta_refutation_eval_limit = tk.StringVar(
            value=gui_settings.get("peta_refutation_eval_limit", GUI_SETTING_DEFAULTS["peta_refutation_eval_limit"])
        )
        self.peta_rejoin_eval_limit = tk.StringVar(
            value=gui_settings.get("peta_rejoin_eval_limit", GUI_SETTING_DEFAULTS["peta_rejoin_eval_limit"])
        )
        self.peta_unsolved_eval_limit = tk.StringVar(
            value=gui_settings.get("peta_unsolved_eval_limit", GUI_SETTING_DEFAULTS["peta_unsolved_eval_limit"])
        )
        self.peta_opponent_eval_limit = tk.StringVar(
            value=gui_settings.get("peta_opponent_eval_limit", GUI_SETTING_DEFAULTS["peta_opponent_eval_limit"])
        )
        self.peta_next_normal_fallback = tk.BooleanVar(
            value=settings_bool(gui_settings.get("peta_next_normal_fallback"), GUI_SETTING_DEFAULTS["peta_next_normal_fallback"])
        )
        self.auto_step2_peta_next_enabled = tk.BooleanVar(
            value=settings_bool(gui_settings.get("auto_step2_peta_next"), GUI_SETTING_DEFAULTS["auto_step2_peta_next"])
        )
        self.auto_step2_peta_refutation_enabled = tk.BooleanVar(
            value=settings_bool(
                gui_settings.get("auto_step2_peta_refutation"),
                GUI_SETTING_DEFAULTS["auto_step2_peta_refutation"],
            )
        )
        self.auto_step2_peta_rejoin_enabled = tk.BooleanVar(
            value=settings_bool(
                gui_settings.get("auto_step2_peta_rejoin"),
                GUI_SETTING_DEFAULTS["auto_step2_peta_rejoin"],
            )
        )
        self.auto_step2_peta_unsolved_enabled = tk.BooleanVar(
            value=settings_bool(
                gui_settings.get("auto_step2_peta_unsolved"),
                GUI_SETTING_DEFAULTS["auto_step2_peta_unsolved"],
            )
        )
        self.auto_step2_peta_opponent_enabled = tk.BooleanVar(
            value=settings_bool(
                gui_settings.get("auto_step2_peta_opponent"),
                GUI_SETTING_DEFAULTS["auto_step2_peta_opponent"],
            )
        )

        self.grid(sticky="nsew")
        self._build()
        self._poll_output()
        self._poll_mining_stats()
        self.after(100, self.start_process)

    def _build_mining_settings(self, parent: ttk.Frame) -> None:
        rows = [
            ("DB自動保存の間隔", self.setting_minutes, "分ごと"),
            ("DB自動保存", self.setting_shock_every, "回ごとに peta shock化する（0で無効）"),
            ("peta nextの開始局面ファイル", self.setting_start_path, ""),
            ("定跡を掘るときの最大手数", self.setting_max_ply, "手目まで"),
            ("peta shock の並列数", self.setting_threads, "スレッド"),
            ("連続探索時のノード数", self.setting_node_ratio, "倍（初期値 0.8）"),
        ]
        parent.columnconfigure(4, weight=1)
        for row, (label, variable, suffix) in enumerate(rows):
            ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=7)
            controls = ttk.Frame(parent)
            controls.grid(row=row, column=1, columnspan=3, sticky="w", pady=7)
            ttk.Entry(controls, textvariable=variable, width=32).pack(side="left")
            if row == 2:
                ttk.Button(controls, text="選択", command=self._choose_start_sfens).pack(side="left", padx=(8, 0))
                ttk.Button(controls, text="編集", command=self._edit_start_sfens).pack(side="left", padx=(8, 0))
            else:
                ttk.Label(controls, text=suffix).pack(side="left", padx=(8, 0))
        files = ttk.LabelFrame(parent, text="ファイルをVS Codeで編集", padding=8)
        files.grid(row=7, column=0, columnspan=4, sticky="w", pady=(16, 0))
        for column, (label, path, initial) in enumerate((
            ("think_sfens.txt", BASE_DIR / "book" / "think_sfens.txt", ""),
            ("think_unsolved_sfens.txt", BASE_DIR / "book" / "think_unsolved_sfens.txt", ""),
            ("エンジン設定", BASE_DIR / "settings" / "engine_settings.json5", "[]\n"),
        )):
            ttk.Button(files, text=label, command=lambda p=path, value=initial: self._edit_file(p, value)).grid(
                row=0, column=column, padx=(0, 8), pady=2)
        ttk.Button(parent, text="適用", command=self.apply_mining_settings).grid(row=8, column=0, sticky="w", pady=(18, 0))
        ttk.Label(parent, textvariable=self.setting_status).grid(row=9, column=0, columnspan=4, sticky="w", pady=(8, 0))

    def _edit_start_sfens(self) -> None:
        value = self.setting_start_path.get().strip()
        if not value:
            messagebox.showerror("入力エラー", "開始局面ファイルのパスを指定してください。")
            return
        path = Path(value).expanduser()
        self._edit_file(path if path.is_absolute() else BASE_DIR / path, "startpos\n")

    def _edit_file(self, path: Path, initial_content: str) -> None:
        editor = find_vscode()
        if not editor:
            messagebox.showerror("VS Code", "VS Codeが見つかりません。インストールし、PATHを確認してください。")
            return
        if not path.exists():
            if not messagebox.askyesno("ファイル作成", f"ファイルがありません。作成して編集しますか？\n{path}"):
                return
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("x", encoding="utf-8", newline="\n") as file:
                    file.write(initial_content)
            except FileExistsError:
                pass
            except OSError as exc:
                messagebox.showerror("ファイル作成エラー", str(exc))
                return
        if not path.is_file():
            messagebox.showerror("ファイルエラー", f"通常のファイルではありません: {path}")
            return
        try:
            subprocess.Popen([editor, str(path)], cwd=BASE_DIR, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            messagebox.showerror("VS Codeの起動エラー", str(exc))

    def _choose_start_sfens(self) -> None:
        selected = filedialog.askopenfilename(parent=self.master, initialdir=BASE_DIR / "book",
                                              filetypes=[("テキスト", "*.txt"), ("すべて", "*.*")])
        if selected:
            path = Path(selected)
            try:
                path = path.relative_to(BASE_DIR)
            except ValueError:
                pass
            self.setting_start_path.set(str(path))

    def apply_mining_settings(self) -> None:
        try:
            seconds_decimal = Decimal(self.setting_minutes.get().strip()) * 60
            if (not seconds_decimal.is_finite()
                    or abs(seconds_decimal - seconds_decimal.to_integral_value()) > Decimal('0.000000001')):
                raise ValueError("自動保存の間隔は秒単位に換算できる正の数を指定してください。")
            seconds = int(seconds_decimal.to_integral_value())
            every = int(self.setting_shock_every.get().strip())
            max_ply = int(self.setting_max_ply.get().strip())
            threads = int(self.setting_threads.get().strip())
            ratio = float(self.setting_node_ratio.get().strip())
            path = self.setting_start_path.get().strip()
            if not 1 <= seconds <= 2147483647 or not 0 <= every <= 2147483647:
                raise ValueError("保存間隔は正の数、保存回数は0以上で指定してください。")
            if not 1 <= max_ply <= 2147483647 or not 1 <= threads <= 4294967295 or not path:
                raise ValueError("最大手数・並列数には正の整数、開始局面ファイルにはパスを指定してください。")
            if not math.isfinite(ratio) or not 0 < ratio <= 100:
                raise ValueError("連続探索時のノード数の倍率は 0 より大きく 100 以下で指定してください。")
            updates = {"auto_save_interval_seconds": seconds, "auto_peta_shock_every_n_saves": every,
                       "peta_next_start_sfens_path": path, "max_book_ply": max_ply, "peta_shock_threads": threads,
                       "consecutive_node_ratio": ratio}
            fallback = BOOK_MINER_CPP_SETTINGS_PATH if self.use_cpp else None
            save_mining_settings(BOOK_MINER_SETTINGS_PATH, updates, fallback)
        except (OSError, ValueError, InvalidOperation, OverflowError) as exc:
            messagebox.showerror("設定エラー", f"設定を適用できません: {exc}")
            return
        interval_changed = self.mining_settings.get('auto_save_interval_seconds') != seconds
        cadence_changed = self.mining_settings.get('auto_peta_shock_every_n_saves') != every
        self.mining_settings = updates
        self.game_ply_limit.set(str(max_ply))
        if cadence_changed:
            self.auto_backup_count = 0
            self.manual_shock_auto_saves = 0
            self.auto_peta_pending = False
            self.ignore_current_backup = self.backup_in_progress
        if interval_changed:
            self.next_backup_at = None
            self.next_backup_interval = None
        self._update_auto_peta_status()
        if self.is_running():
            if self.send_command("reload-settings"):
                self.settings_apply_outstanding += 1
                self.settings_apply_pending = True
                self.settings_apply_latest_sent = True
                self.setting_status.set("保存しました。実行中のBookMinerへの反映を待っています。")
                self.after(15000, self._settings_apply_timeout)
            else:
                self.settings_apply_latest_sent = False
                self.setting_status.set("保存しましたが、実行中のBookMinerには反映できませんでした。")
        else:
            self.setting_status.set("保存しました。次回起動時に反映されます。")

    def _settings_apply_timeout(self) -> None:
        if self.settings_apply_pending:
            self.setting_status.set("保存済みです。反映の応答待ちです（長時間の処理中なら完了後に反映）。")

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        ttk.Style(self).configure(PETA_BUTTON_STYLE, anchor="w")
        notebook = ttk.Notebook(self)
        notebook.grid(row=0, column=0, sticky="nsew")
        mining = ttk.Frame(notebook, padding=4)
        settings = ttk.Frame(notebook, padding=16)
        notebook.add(mining, text="採掘")
        notebook.add(settings, text="設定")
        mining.columnconfigure(0, weight=1)
        mining.rowconfigure(2, weight=1)
        self._build_mining_settings(settings)

        commands = ttk.Frame(mining)
        commands.grid(row=0, column=0, sticky="ew")
        commands.columnconfigure(15, weight=1)

        ttk.Label(commands, text="手順0.").grid(row=0, column=0, sticky="w", pady=3)
        self.kif_manager_button = ttk.Button(
            commands,
            text="棋譜抽出",
            width=STEP_BUTTON_WIDTH,
            command=self.start_kif_manager,
        )
        self.kif_manager_button.grid(row=0, column=1, sticky="w", padx=(8, 0), pady=3)
        Tooltip(
            self.kif_manager_button,
            "KifManager を起動します。手順1.～2.の代わりに book/think_sfens.txt を用意します。",
        )

        ttk.Label(commands, text="手順1.").grid(row=1, column=0, sticky="w", pady=3)
        self.peta_button = ttk.Button(
            commands,
            text=" peta_shock",
            width=PETA_STEP_BUTTON_WIDTH,
            style=PETA_BUTTON_STYLE,
            command=self.on_peta_shock_button,
        )
        self.peta_button.grid(row=1, column=1, sticky="w", padx=(8, 0), pady=3)
        Tooltip(self.peta_button, "未変更なら読み込み済みDBを再利用し、変更済みなら定跡DBを書き出して peta shock 化します。実行中は cancel で中止できます。")
        self.peta_latest_button = ttk.Button(
            commands,
            text=" peta_shock_latest",
            width=17,
            style=PETA_BUTTON_STYLE,
            command=self.on_peta_shock_latest_button,
        )
        self.peta_latest_button.grid(row=1, column=2, sticky="w", padx=(8, 0), pady=3)
        Tooltip(self.peta_latest_button, "DBを保存せず、book/backup/ にある最新の通常bookを peta shock 化して読み込みます。実行中は cancel で中止できます。")
        self.peta_read_button = ttk.Button(
            commands,
            text=" peta_read",
            width=STEP_BUTTON_WIDTH,
            style=PETA_BUTTON_STYLE,
            command=self.send_peta_read,
        )
        self.peta_read_button.grid(row=1, column=3, sticky="w", padx=(8, 0), pady=3)
        Tooltip(self.peta_read_button, "`r` を送信します。外部で peta shock 化して book/backup/ に置いた最新 peta_book を読み込みます。")

        self.step2_toggle_button = ttk.Button(
            commands,
            width=10,
            command=self.on_step2_collapsed_toggled,
        )
        self.step2_toggle_button.grid(row=2, column=0, sticky="w", pady=3)
        Tooltip(self.step2_toggle_button, "手順2の詳細行を折りたたみ/展開します。")

        ttk.Label(commands, text="デフォルト値").grid(row=2, column=1, sticky="w", padx=(8, 0), pady=3)
        ttk.Label(commands, text="eval_diff").grid(row=2, column=4, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.default_eval_diff, width=8).grid(row=2, column=5, sticky="w", pady=3)
        ttk.Label(commands, text="max step").grid(row=2, column=6, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.default_max_step, width=8).grid(row=2, column=7, sticky="w", pady=3)
        ttk.Label(commands, text="game ply limit").grid(row=2, column=8, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.game_ply_limit, width=8).grid(row=2, column=9, sticky="w", pady=3)
        ttk.Label(commands, text="book extend ply").grid(row=2, column=10, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.enqueue_book_extend_ply, width=8).grid(row=2, column=11, sticky="w", pady=3)
        ttk.Label(commands, text="eval_limit").grid(row=2, column=12, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.eval_limit, width=8).grid(row=2, column=13, sticky="w", pady=3)

        self.next_button = ttk.Button(
            commands,
            text=" peta next",
            width=PETA_STEP_BUTTON_WIDTH,
            style=PETA_BUTTON_STYLE,
            command=self.on_peta_next_button,
        )
        self.next_button.grid(row=3, column=1, sticky="w", padx=(8, 0), pady=3)
        fallback_check = ttk.Checkbutton(commands, text="通常DBも", variable=self.peta_next_normal_fallback)
        fallback_check.grid(row=3, column=2, columnspan=2, sticky="w", padx=(4, 0), pady=3)
        Tooltip(fallback_check, "peta book にない局面は通常DBも調べ、探索済みならその先まで辿ります。通常DBの評価値はペタショック化されていません。")
        Tooltip(self.next_button, "peta next で次に掘る局面を作ります。実行中は cancel ボタンで中止できます。空欄はデフォルト値行を使います。")
        ttk.Label(commands, text="eval_diff").grid(row=3, column=4, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_next_eval_diff, width=8).grid(row=3, column=5, sticky="w", pady=3)
        ttk.Label(commands, text="max step").grid(row=3, column=6, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_next_max_step, width=8).grid(row=3, column=7, sticky="w", pady=3)
        ttk.Label(commands, text="game ply limit").grid(row=3, column=8, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_next_ply_limit, width=8).grid(row=3, column=9, sticky="w", pady=3)
        ttk.Label(commands, text="book extend ply").grid(row=3, column=10, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_next_book_extend_ply, width=8).grid(row=3, column=11, sticky="w", pady=3)
        ttk.Label(commands, text="eval_limit").grid(row=3, column=12, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_next_eval_limit, width=8).grid(row=3, column=13, sticky="w", pady=3)
        ttk.Checkbutton(commands, text="自動", variable=self.auto_step2_peta_next_enabled).grid(
            row=3, column=14, sticky="w", padx=(12, 12), pady=3
        )

        ttk.Label(commands, text="").grid(row=6, column=0, sticky="w", pady=3)
        self.refutation_button = ttk.Button(
            commands,
            text=" peta refutation",
            width=PETA_STEP_BUTTON_WIDTH,
            style=PETA_BUTTON_STYLE,
            command=self.send_peta_refutation,
        )
        self.refutation_button.grid(row=6, column=1, sticky="w", padx=(8, 0), pady=3)
        Tooltip(
            self.refutation_button,
            "`pr eval_refutation_margin eval_diff max_step game_ply_limit book_extend_ply eval_limit` を送信します。peta next のleafのうち、元DBでbestでなかった反駁leafだけを抽出します。空欄はデフォルト値行を使います。",
        )
        ttk.Label(commands, text="eval refu.").grid(row=6, column=2, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_refutation_eval_refu, width=8).grid(row=6, column=3, sticky="w", pady=3)
        ttk.Label(commands, text="eval_diff").grid(row=6, column=4, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_refutation_eval_diff, width=8).grid(row=6, column=5, sticky="w", pady=3)
        ttk.Label(commands, text="max step").grid(row=6, column=6, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_refutation_max_step, width=8).grid(row=6, column=7, sticky="w", pady=3)
        ttk.Label(commands, text="game ply limit").grid(row=6, column=8, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_refutation_ply_limit, width=8).grid(row=6, column=9, sticky="w", pady=3)
        ttk.Label(commands, text="book extend ply").grid(row=6, column=10, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_refutation_book_extend_ply, width=8).grid(row=6, column=11, sticky="w", pady=3)
        ttk.Label(commands, text="eval_limit").grid(row=6, column=12, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_refutation_eval_limit, width=8).grid(row=6, column=13, sticky="w", pady=3)
        ttk.Checkbutton(commands, text="自動", variable=self.auto_step2_peta_refutation_enabled).grid(
            row=6, column=14, sticky="w", padx=(12, 12), pady=3
        )

        ttk.Label(commands, text="").grid(row=4, column=0, sticky="w", pady=3)
        self.rejoin_button = ttk.Button(
            commands,
            text=" peta rejoin",
            width=PETA_STEP_BUTTON_WIDTH,
            style=PETA_BUTTON_STYLE,
            command=self.send_peta_rejoin,
        )
        self.rejoin_button.grid(row=4, column=1, sticky="w", padx=(8, 0), pady=3)
        Tooltip(
            self.rejoin_button,
            "`pj eval_drop eval_diff max_step game_ply_limit book_extend_ply eval_limit` を送信します。eval_dropが空欄なら従来通り `pj eval_diff max_step game_ply_limit book_extend_ply eval_limit` を送信します。peta bookから抜けたleafのうち、合法手1手でpeta bookへ再合流する局面を抽出します。",
        )
        ttk.Label(commands, text="eval_drop").grid(row=4, column=2, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_rejoin_eval_drop, width=8).grid(row=4, column=3, sticky="w", pady=3)
        ttk.Label(commands, text="eval_diff").grid(row=4, column=4, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_rejoin_eval_diff, width=8).grid(row=4, column=5, sticky="w", pady=3)
        ttk.Label(commands, text="max step").grid(row=4, column=6, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_rejoin_max_step, width=8).grid(row=4, column=7, sticky="w", pady=3)
        ttk.Label(commands, text="game ply limit").grid(row=4, column=8, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_rejoin_ply_limit, width=8).grid(row=4, column=9, sticky="w", pady=3)
        ttk.Label(commands, text="book extend ply").grid(row=4, column=10, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_rejoin_book_extend_ply, width=8).grid(row=4, column=11, sticky="w", pady=3)
        ttk.Label(commands, text="eval_limit").grid(row=4, column=12, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_rejoin_eval_limit, width=8).grid(row=4, column=13, sticky="w", pady=3)
        ttk.Checkbutton(commands, text="自動", variable=self.auto_step2_peta_rejoin_enabled).grid(
            row=4, column=14, sticky="w", padx=(12, 12), pady=3
        )

        ttk.Label(commands, text="").grid(row=7, column=0, sticky="w", pady=3)
        self.unsolved_button = ttk.Button(
            commands,
            text=" peta unsolved",
            width=PETA_STEP_BUTTON_WIDTH,
            style=PETA_BUTTON_STYLE,
            command=self.on_peta_unsolved_button,
        )
        self.unsolved_button.grid(row=7, column=1, sticky="w", padx=(8, 0), pady=3)
        Tooltip(
            self.unsolved_button,
            "入力: book/think_unsolved_sfens.txt（棋譜）\n"
            "出力: book/think_sfens.txt（掘る局面）\n"
            "min_depths は指し手の順位ごとの最低depthです（例: 10,8,6,4）。\n"
            "`pu min_depths max_step game_ply_limit book_extend_ply eval_limit` を送信します。実行中は cancel で中止できます。",
        )
        ttk.Label(commands, text="min_depths").grid(row=7, column=2, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_unsolved_min_depths, width=12).grid(row=7, column=3, sticky="w", pady=3)
        ttk.Label(commands, text="max step").grid(row=7, column=6, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_unsolved_max_step, width=8).grid(row=7, column=7, sticky="w", pady=3)
        ttk.Label(commands, text="game ply limit").grid(row=7, column=8, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_unsolved_ply_limit, width=8).grid(row=7, column=9, sticky="w", pady=3)
        ttk.Label(commands, text="book extend ply").grid(row=7, column=10, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_unsolved_book_extend_ply, width=8).grid(row=7, column=11, sticky="w", pady=3)
        ttk.Label(commands, text="eval_limit").grid(row=7, column=12, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_unsolved_eval_limit, width=8).grid(row=7, column=13, sticky="w", pady=3)
        ttk.Checkbutton(commands, text="自動", variable=self.auto_step2_peta_unsolved_enabled).grid(
            row=7, column=14, sticky="w", padx=(12, 12), pady=3
        )

        ttk.Label(commands, text="").grid(row=5, column=0, sticky="w", pady=3)
        self.opponent_button = ttk.Button(
            commands,
            text=" peta opponent",
            width=PETA_STEP_BUTTON_WIDTH,
            style=PETA_BUTTON_STYLE,
            command=self.send_peta_opponent,
        )
        self.opponent_button.grid(row=5, column=1, sticky="w", padx=(8, 0), pady=3)
        Tooltip(
            self.opponent_button,
            "`po eval_diff max_step game_ply_limit book_extend_ply eval_limit` を送信します。book/book_opponent/ の相手bookと現行peta_bookのbest進行から、対策候補leafを抽出します。空欄はデフォルト値行を使います。",
        )
        ttk.Label(commands, text="eval_diff").grid(row=5, column=4, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_opponent_eval_diff, width=8).grid(row=5, column=5, sticky="w", pady=3)
        ttk.Label(commands, text="max step").grid(row=5, column=6, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_opponent_max_step, width=8).grid(row=5, column=7, sticky="w", pady=3)
        ttk.Label(commands, text="game ply limit").grid(row=5, column=8, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_opponent_ply_limit, width=8).grid(row=5, column=9, sticky="w", pady=3)
        ttk.Label(commands, text="book extend ply").grid(row=5, column=10, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_opponent_book_extend_ply, width=8).grid(row=5, column=11, sticky="w", pady=3)
        ttk.Label(commands, text="eval_limit").grid(row=5, column=12, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.peta_opponent_eval_limit, width=8).grid(row=5, column=13, sticky="w", pady=3)
        ttk.Checkbutton(commands, text="自動", variable=self.auto_step2_peta_opponent_enabled).grid(
            row=5, column=14, sticky="w", padx=(12, 12), pady=3
        )

        self.step2_widgets = [
            widget
            for widget in commands.grid_slaves()
            if widget is not self.step2_toggle_button
            and int(widget.grid_info().get("row", -1)) in {2, 3, 4, 5, 6, 7}
        ]
        self._refresh_step2_visibility()

        ttk.Label(commands, text="手順3.").grid(row=8, column=0, sticky="w", pady=3)
        self.enqueue_button = ttk.Button(
            commands,
            text="enqueue",
            width=STEP_BUTTON_WIDTH,
            command=self.send_enqueue,
        )
        self.enqueue_button.grid(row=8, column=1, sticky="w", padx=(8, 0), pady=3)
        Tooltip(self.enqueue_button,
                "book/think_sfens.txt の局面を探索キューに積みます。\n"
                "上位N手・M手先を指定した場合、M手先の各局面からさらにbook extend ply手だけbest lineを延長します。\n"
                "行にbook_extend_plyが書かれている場合は、その値がデフォルト値より優先されます。"
                "eval_limitやgame ply limit、千日手等により途中で止まることがあります。")
        ttk.Label(commands, text="上位N手").grid(row=8, column=2, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.enqueue_branch_width, width=6).grid(row=8, column=3, sticky="w", pady=3)
        ttk.Label(commands, text="M手先まで").grid(row=8, column=4, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.enqueue_branch_depth, width=6).grid(row=8, column=5, sticky="w", pady=3)

        ttk.Label(commands, text="手順4.").grid(row=9, column=0, sticky="w", pady=3)
        self.auto_check = ttk.Checkbutton(
            commands,
            text="自動enqueue",
            variable=self.auto_enqueue_enabled,
            command=self.on_auto_enqueue_toggled,
        )
        self.auto_check.grid(row=9, column=1, sticky="w", padx=(8, 0), pady=3)
        Tooltip(self.auto_check, "queueの残りが指定値より少なくなったら、手順2で自動チェックされた抽出を実行し、結果をまとめてenqueueします。")
        ttk.Label(commands, text="queueの残りが").grid(row=9, column=2, sticky="w", padx=(12, 6), pady=3)
        ttk.Entry(commands, textvariable=self.auto_enqueue_threshold, width=8).grid(row=9, column=3, sticky="w", pady=3)
        ttk.Label(commands, text="より少なくなったら、自動チェックされた手順2をまとめてenqueue").grid(
            row=9,
            column=4,
            columnspan=4,
            sticky="w",
            padx=(8, 0),
            pady=3,
        )

        ttk.Label(commands, text="手順5.").grid(row=10, column=0, sticky="w", pady=3)
        self.write_button = ttk.Button(
            commands,
            text="DB手動保存",
            width=STEP_BUTTON_WIDTH,
            command=self.on_backup_button,
        )
        self.write_button.grid(row=10, column=1, sticky="w", padx=(8, 0), pady=3)
        Tooltip(self.write_button, "現在の定跡DBを book/backup/ に保存します。保存中はcancelで中止できます。")
        ttk.Label(commands, textvariable=self.backup_status).grid(
            row=10,
            column=2,
            columnspan=6,
            sticky="w",
            padx=(12, 0),
            pady=3,
        )
        peta_schedule = ttk.Label(commands, textvariable=self.auto_peta_status)
        peta_schedule.grid(row=10, column=8, columnspan=7, sticky="w", padx=(12, 0), pady=3)
        Tooltip(peta_schedule, "自動保存が予定どおり完了した場合の目安です。保存時間や他の処理により遅れます。")
        self.command_buttons = [
            self.peta_button,
            self.peta_latest_button,
            self.peta_read_button,
            self.next_button,
            self.refutation_button,
            self.rejoin_button,
            self.unsolved_button,
            self.opponent_button,
            self.enqueue_button,
            self.auto_check,
            self.write_button,
        ]

        progress = ttk.Frame(mining)
        progress.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        ttk.Label(progress, textvariable=self.mining_status).grid(
            row=0,
            column=0,
            sticky="w",
        )

        log_area = ttk.Frame(mining)
        log_area.grid(row=2, column=0, sticky="nsew", pady=(8, 0))
        log_area.columnconfigure(0, weight=1)
        log_area.rowconfigure(1, weight=1)

        log_controls = ttk.Frame(log_area)
        log_controls.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        ttk.Label(log_controls, text="ログ表示").pack(side="left")
        log_view_combo = ttk.Combobox(
            log_controls,
            textvariable=self.log_view_mode,
            values=[label for _key, label in LOG_VIEW_MODES],
            state="readonly",
            width=8,
        )
        log_view_combo.pack(side="left", padx=(8, 0))
        log_view_combo.bind("<<ComboboxSelected>>", lambda _event: self._update_log_view())
        Tooltip(log_view_combo, "ログ欄の並べ方を 4×1、1×4、2×2、タブ化から選びます。")

        self._build_log_views(log_area)
        self._update_task_view_mode()
        self._update_log_view()

        self._update_buttons()

    def _reset_progress(self) -> None:
        self.peta_next_cancel_pending = False
        self.peta_unsolved_cancel_pending = False
        self.peta_shock_cancel_pending = False
        self.backup_status.set("次回自動保存 -")
        self.auto_peta_status.set("次回自動peta shock -")
        self.next_backup_at = None
        self.next_backup_interval = None
        self.book_positions_text = "定跡局面数 -"
        self.peta_positions_count = 0
        self.peta_positions_text = "peta定跡局面数 0"
        self.reading_peta_book = False
        self.engine_status_text = "エンジン起動数 -"
        self.enqueue_status_text = "enqueue -"
        self.latest_mining_positions = None
        self.latest_mining_searched_positions = None
        self.latest_mining_nodes = None
        self.mining_samples.clear()
        self.task_queue_remaining = None
        self.task_queue_total_highwater = 0
        self.task_queue_taken_highwater = 0
        self.task_job_items.clear()
        self.task_job_states.clear()
        self.completed_task_jobs.clear()
        self._refresh_task_job_views()
        self.auto_enqueue_state = AUTO_ENQUEUE_IDLE
        self.auto_backup_count = 0
        self.manual_shock_auto_saves = 0
        self.auto_peta_pending = False
        self.backup_in_progress = False
        self.ignore_current_backup = False
        self.busy_action = None
        self.manual_backup_pending = False
        self.manual_backup_cancel_pending = False
        self.command_ready = False
        self._update_mining_status()

    def _register_log_widget(self, key: str, text: scrolledtext.ScrolledText) -> None:
        self.log_widgets.setdefault(key, []).append(text)

    def _add_log_header(self, parent: ttk.Frame, title: str, key: str) -> None:
        header = ttk.Frame(parent)
        header.grid(row=0, column=0, sticky="ew", pady=(0, 3))
        ttk.Label(header, text=title).pack(side="left")
        if key != "task":
            return

        check = ttk.Checkbutton(
            header,
            text="タスク一覧",
            variable=self.task_list_mode_enabled,
            command=self.on_task_list_mode_toggled,
        )
        check.pack(side="left", padx=(12, 0))
        Tooltip(check, "jobごとの enqueue 進捗一覧に切り替えます。C++版では右クリックで一時停止・再開・削除できます。")

    def _add_log_content(self, parent: ttk.Frame, key: str, height: int) -> None:
        text = scrolledtext.ScrolledText(parent, wrap="word", height=height)
        text.grid(row=1, column=0, sticky="nsew")
        text.configure(state="disabled")
        self._register_log_widget(key, text)

        if key != "task":
            return

        list_frame = ttk.Frame(parent)
        list_frame.grid(row=1, column=0, sticky="nsew")
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)

        tree = ttk.Treeview(
            list_frame,
            columns=(
                "job",
                "state",
                "remaining",
                "total",
                "deferred",
                "eval_limit",
                "game_ply_limit",
                "book_extend_ply",
                "branch",
            ),
            show="headings",
            height=height,
        )
        tree.heading("job", text="job")
        tree.heading("state", text="状態")
        tree.heading("remaining", text="残り")
        tree.heading("total", text="総数")
        tree.heading("deferred", text="defer")
        tree.heading("eval_limit", text="eval_limit")
        tree.heading("game_ply_limit", text="game_ply")
        tree.heading("book_extend_ply", text="extend_ply")
        tree.heading("branch", text="branch")
        tree.column("job", width=58, minwidth=48, anchor="w", stretch=False)
        tree.column("state", width=75, minwidth=60, anchor="w", stretch=False)
        tree.column("remaining", width=64, minwidth=52, anchor="e", stretch=False)
        tree.column("total", width=64, minwidth=52, anchor="e", stretch=False)
        tree.column("deferred", width=56, minwidth=46, anchor="e", stretch=False)
        tree.column("eval_limit", width=76, minwidth=64, anchor="e", stretch=False)
        tree.column("game_ply_limit", width=78, minwidth=66, anchor="e", stretch=False)
        tree.column("book_extend_ply", width=82, minwidth=70, anchor="e", stretch=False)
        tree.column("branch", width=64, minwidth=52, anchor="e", stretch=True)

        yscroll = ttk.Scrollbar(list_frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=yscroll.set)
        tree.grid(row=0, column=0, sticky="nsew")
        tree.bind("<Button-3>", lambda event, t=tree: self._show_job_menu(event, t))
        yscroll.grid(row=0, column=1, sticky="ns")

        self.task_job_views.append((text, list_frame, tree))
        self._refresh_task_job_tree(tree)

    def _show_job_menu(self, event, tree: ttk.Treeview) -> None:
        row = tree.identify_row(event.y)
        if not row or not self.use_cpp or not self.is_running() or not self.command_ready:
            return
        job_id = int(row)
        tree.selection_set(row)
        state = self.task_job_states.get(job_id, "running")
        menu = tk.Menu(tree, tearoff=False)
        menu.add_command(label="再開" if state == "pause" else "一時停止",
                         command=lambda: self.send_command(f"job {'resume' if state == 'pause' else 'pause'} {job_id}"),
                         state="disabled" if state == "delete" else "normal")
        menu.add_command(label="削除", command=lambda: self.send_command(f"job delete {job_id}"),
                         state="disabled" if state == "delete" else "normal")
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _add_log_pane(self, paned: ttk.PanedWindow, title: str, key: str, height: int) -> None:
        frame = ttk.Frame(paned, padding=(0, 0, 0, 4))
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        self._add_log_header(frame, title, key)
        self._add_log_content(frame, key, height)
        paned.add(frame, weight=1)

    def _build_log_views(self, parent: ttk.Frame) -> None:
        for key, _label in LOG_VIEW_MODES:
            frame = ttk.Frame(parent)
            frame.grid(row=1, column=0, sticky="nsew")
            frame.columnconfigure(0, weight=1)
            frame.rowconfigure(0, weight=1)
            self.log_view_frames[key] = frame

        self._build_paned_logs(self.log_view_frames["4x1"], "vertical")
        self._build_paned_logs(self.log_view_frames["1x4"], "horizontal")
        self._build_grid_logs(self.log_view_frames["2x2"])
        self._build_tabbed_logs(self.log_view_frames["tabs"])

    def _build_paned_logs(self, parent: ttk.Frame, orient: str) -> None:
        logs = ttk.PanedWindow(parent, orient=orient)
        logs.grid(row=0, column=0, sticky="nsew")
        for key, title, _tab_title, height in LOG_PANES:
            self._add_log_pane(logs, title, key, height)

    def _build_grid_logs(self, parent: ttk.Frame) -> None:
        for row in range(2):
            parent.rowconfigure(row, weight=1, uniform="log-grid-row")
        for col in range(2):
            parent.columnconfigure(col, weight=1, uniform="log-grid-col")

        for index, (key, title, _tab_title, _height) in enumerate(LOG_PANES):
            row = index // 2
            col = index % 2
            frame = ttk.Frame(parent, padding=(0, 0, 6 if col == 0 else 0, 6 if row == 0 else 0))
            frame.grid(row=row, column=col, sticky="nsew")
            frame.columnconfigure(0, weight=1)
            frame.rowconfigure(1, weight=1)
            self._add_log_header(frame, title, key)
            self._add_log_content(frame, key, LOG_GRID_HEIGHT)

    def _build_tabbed_logs(self, parent: ttk.Frame) -> None:
        notebook = ttk.Notebook(parent)
        notebook.grid(row=0, column=0, sticky="nsew")
        self.log_notebook = notebook
        self.log_tab_keys: dict[str, ttk.Frame] = {}

        for key, title, tab_title, height in LOG_PANES:
            frame = ttk.Frame(notebook, padding=(0, 4, 0, 0))
            frame.columnconfigure(0, weight=1)
            frame.rowconfigure(1, weight=1)
            self._add_log_header(frame, title, key)
            self._add_log_content(frame, key, height)
            notebook.add(frame, text=tab_title)
            self.log_tab_keys[key] = frame

    def _update_task_view_mode(self) -> None:
        show_list = self.task_list_mode_enabled.get()
        for text, list_frame, _tree in self.task_job_views:
            if show_list:
                text.grid_remove()
                list_frame.grid()
            else:
                list_frame.grid_remove()
                text.grid()
                text.see("end")

    def on_task_list_mode_toggled(self) -> None:
        self._update_task_view_mode()
        self.save_gui_settings()

    def on_step2_collapsed_toggled(self) -> None:
        self.step2_collapsed.set(not self.step2_collapsed.get())
        self._refresh_step2_visibility()
        self.save_gui_settings()

    def _refresh_step2_visibility(self) -> None:
        if not hasattr(self, "step2_toggle_button"):
            return

        collapsed = self.step2_collapsed.get()
        self.step2_toggle_button.configure(text="手順2. ▶" if collapsed else "手順2. ▼")

        for widget in getattr(self, "step2_widgets", []):
            if collapsed:
                widget.grid_remove()
            else:
                widget.grid()

    def _refresh_task_job_views(self) -> None:
        for _text, _list_frame, tree in self.task_job_views:
            self._refresh_task_job_tree(tree)

    def _refresh_task_job_tree(self, tree: ttk.Treeview) -> None:
        children = tree.get_children()
        if children:
            tree.delete(*children)
        for job_id in sorted(self.task_job_items):
            item = self.task_job_items[job_id]
            eval_limit_display = str(item.eval_limit) if item.eval_limit is not None else "-"
            game_ply_limit_display = str(item.game_ply_limit) if item.game_ply_limit is not None else "-"
            book_extend_ply_display = item.book_extend_ply if item.book_extend_ply else "-"
            branch_display = item.branch if item.branch else "-"
            total_display = str(item.total) if item.total is not None else "?"
            remaining_display = str(item.remaining) if item.remaining is not None else "-"
            deferred_display = str(item.deferred)
            tree.insert(
                "",
                "end",
                iid=str(job_id),
                values=(
                    f"job {job_id}",
                    {"pause": "一時停止", "delete": "削除中"}.get(self.task_job_states.get(job_id), "実行中"),
                    remaining_display,
                    total_display,
                    deferred_display,
                    eval_limit_display,
                    game_ply_limit_display,
                    book_extend_ply_display,
                    branch_display,
                ),
            )

    def _update_log_view(self) -> None:
        mode = normalize_log_view_mode(LOG_VIEW_MODE_KEYS.get(self.log_view_mode.get()))
        self.log_view_mode.set(LOG_VIEW_MODE_LABELS[mode])

        for key, frame in self.log_view_frames.items():
            if key == mode:
                frame.grid()
                frame.tkraise()
            else:
                frame.grid_remove()

        for widgets in self.log_widgets.values():
            for log in widgets:
                log.see("end")

    def start_process(self) -> None:
        if self.is_running():
            return

        if self.use_cpp:
            if not self.cpp_executable.is_file():
                messagebox.showerror("起動失敗", f"BookMinerCpp の実行ファイルが見つかりません: {self.cpp_executable}")
                return
            try:
                check_bookminer_cpp_protocol(self.cpp_executable)
            except (OSError, ValueError) as exc:
                messagebox.showerror("起動失敗", f"BookMinerCpp の互換性を確認できません。再ビルドして実行ファイルを差し替えてください。\n\n{exc}")
                return
            args = [str(self.cpp_executable), "--from_gui", "--work-dir", str(BASE_DIR)]
            cwd = BASE_DIR
            command_text = f"{self.cpp_executable} --from_gui --work-dir {BASE_DIR}"
        else:
            if not BOOK_MINER_SCRIPT.is_file():
                messagebox.showerror("起動失敗", f"BookMiner.py が見つかりません: {BOOK_MINER_SCRIPT}")
                return
            args = [sys.executable, str(BOOK_MINER_SCRIPT), "--from_gui"]
            cwd = BASE_DIR
            command_text = f"{sys.executable} {BOOK_MINER_SCRIPT.name} --from_gui"

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        try:
            self.process = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=cwd,
                encoding="utf-8",
                errors="replace",
                bufsize=0,
                env=env,
            )
        except OSError as exc:
            self.process = None
            messagebox.showerror("起動失敗", str(exc))
            return

        self._reset_progress()
        self._append_log("other", f"$ {command_text}\n")
        threading.Thread(target=self._read_output, daemon=True).start()
        self._update_buttons()

    def start_kif_manager(self) -> None:
        if not KIF_MANAGER_SCRIPT.is_file():
            messagebox.showerror("起動失敗", f"KifManager が見つかりません: {KIF_MANAGER_SCRIPT}")
            return
        args = [sys.executable, str(KIF_MANAGER_SCRIPT), "--from_bookminer"]
        if self.enable_shogidb:
            args.append("--shogidb")
        try:
            subprocess.Popen(
                args,
                cwd=KIF_MANAGER_SCRIPT.parent,
            )
        except OSError as exc:
            messagebox.showerror("起動失敗", str(exc))

    def _read_output(self) -> None:
        process = self.process
        if process is None or process.stdout is None:
            return
        try:
            while True:
                chunk = process.stdout.read(1)
                if chunk == "":
                    break
                self.output_queue.put(chunk)
        finally:
            self.output_queue.put(None)

    def _poll_output(self) -> None:
        while True:
            try:
                item = self.output_queue.get_nowait()
            except queue.Empty:
                break
            if item is None:
                self._on_process_ended()
            else:
                self._handle_output(item)
        self._maybe_start_auto_peta()
        self.after(100, self._poll_output)

    def _maybe_start_auto_peta(self) -> None:
        if (not self.auto_peta_pending or not self.is_running() or not self.command_ready
                or self.busy_action is not None or self.enqueue_pending or self.peta_makebook_active
                or self.auto_enqueue_state != AUTO_ENQUEUE_IDLE):
            return
        self.auto_peta_pending = False
        self.busy_action = "auto_peta_shock"
        self._update_buttons()
        self._append_log("task", "[GUI] 自動保存済みDBの peta shock を開始します。\n")
        if not self.send_command("pl", origin="AUTO"):
            self.busy_action = None
            self._append_log("task", "[GUI] 自動 peta shock の開始に失敗しました。\n")
            self._update_buttons()
        self._update_auto_peta_status()

    def _update_auto_peta_status(self) -> None:
        self.auto_peta_status.set(auto_peta_schedule_text(
            self.next_backup_at, self.next_backup_interval, self.auto_backup_count,
            self.mining_settings["auto_peta_shock_every_n_saves"],
            pending=self.auto_peta_pending, running=self.busy_action == "auto_peta_shock",
            saving=self.backup_in_progress))

    def _on_process_ended(self) -> None:
        self._flush_output_buffer()
        process = self.process
        if process is not None:
            return_code = process.poll()
            self._append_log("other", f"\n[GUI] {self.bookminer_name} exited. return code = {return_code}\n")
        self.process = None
        self.next_backup_at = None
        self.next_backup_interval = None
        self.backup_status.set("次回自動保存 -")
        self.auto_peta_status.set("次回自動peta shock -")
        self.reading_peta_book = False
        self.peta_positions_count = 0
        self.peta_positions_text = "peta定跡局面数 -"
        if self.settings_apply_pending:
            self.setting_status.set("保存しましたが、反映の完了前にBookMinerが終了しました。")
        self.settings_apply_pending = False
        self.settings_apply_outstanding = 0
        self.settings_apply_latest_sent = False
        self.auto_enqueue_state = AUTO_ENQUEUE_IDLE
        self.auto_step2_queue = []
        self.auto_current_step2 = None
        self.auto_tmp_seen = {}
        self.busy_action = None
        self.manual_backup_pending = False
        self.manual_backup_cancel_pending = False
        self.command_ready = False
        self.engine_status_text = "エンジン起動数 -"
        self.enqueue_status_text = "enqueue -"
        self._update_mining_status()
        self._update_buttons()

    def _handle_output(self, text: str) -> None:
        self.output_buffer += text
        while True:
            line = self._take_output_line()
            if line is None:
                break
            self._handle_log_output_line(line)

        if self.output_buffer.endswith("> "):
            self._append_log("other", self.output_buffer)
            self.output_buffer = ""

    def _flush_output_buffer(self) -> None:
        if self.output_buffer:
            self._handle_log_output_line(self.output_buffer)
            self.output_buffer = ""

    def _take_output_line(self) -> str | None:
        newline_index = self.output_buffer.find("\n")
        carriage_index = self.output_buffer.find("\r")
        indexes = [index for index in (newline_index, carriage_index) if index != -1]
        if not indexes:
            return None

        index = min(indexes)
        separator = self.output_buffer[index]
        line = self.output_buffer[:index]
        self.output_buffer = self.output_buffer[index + 1 :]
        if separator == "\r" and self.output_buffer.startswith("\n"):
            self.output_buffer = self.output_buffer[1:]
        return line + "\n"

    def _handle_log_output_line(self, line: str) -> None:
        self._handle_progress_line(line)
        if not self._should_suppress_log_line(line):
            key = self._classify_log_line(line)
            self._append_log(key, line)
            if self._should_mirror_to_command_log(key, line):
                self._append_log("other", line)

    def _should_suppress_log_line(self, line: str) -> bool:
        return (
            YANEURAOU_PROGRESS_BAR_RE.fullmatch(line.strip()) is not None
            or "rejoin progress" in line.lower()
        )

    def _should_mirror_to_command_log(self, key: str, line: str) -> bool:
        if key != "peta":
            return False
        return (
            PETA_MAKEBOOK_START_RE.search(line) is not None
            or PETA_MAKEBOOK_DONE_RE.search(line) is not None
            or PETA_COMMAND_DONE_RE.search(line) is not None
            or PETA_READ_DONE_RE.search(line) is not None
            or PETA_COMMAND_LOG_MIRROR_RE.search(line) is not None
        )

    def _handle_progress_line(self, line: str) -> None:
        self._handle_peta_makebook_context_line(line)
        self._handle_startup_line(line)
        self._handle_book_progress_line(line)
        self._handle_task_job_list_line(line)
        self._handle_task_queue_progress_line(line)
        self._handle_mining_progress_line(line)
        self._handle_auto_enqueue_line(line)
        if any(marker in line for marker in ("[Backup", "auto save failed", "[PetaShock", "[PetaCommandDone]", "Exception :", "peta_shock")):
            self._update_auto_peta_status()

    def _handle_peta_makebook_context_line(self, line: str) -> None:
        if PETA_MAKEBOOK_START_RE.search(line):
            self.peta_makebook_active = True
            self._update_buttons()
            return
        if PETA_MAKEBOOK_DONE_RE.search(line) or PETA_COMMAND_DONE_RE.search(line):
            self.peta_makebook_active = False
            self._update_buttons()

    def _handle_startup_line(self, line: str) -> None:
        stage_match = STARTUP_STAGE_RE.search(line)
        if stage_match is not None:
            return

        engine_match = ENGINE_INIT_RE.search(line)
        if engine_match is not None:
            phase, count_text, total_text = engine_match.groups()
            count = int(count_text)
            total = int(total_text)
            self.engine_status_text = f"エンジン起動数 {count}/{total}"
            self._update_mining_status()
            return

        ready_match = ENGINE_READY_RE.search(line)
        if ready_match is not None:
            count_text, total_text = ready_match.groups()
            self.engine_status_text = f"エンジン起動数 {count_text}/{total_text}"
            self._update_mining_status()
            return

        alive_match = ENGINE_ALIVE_RE.search(line)
        if alive_match is not None:
            alive_text, total_text = alive_match.groups()
            alive = int(alive_text)
            total = int(total_text)
            self.engine_status_text = f"エンジン起動数 {alive}/{total}"
            self._update_mining_status()
            return

        backup_match = BACKUP_STATUS_RE.search(line)
        if backup_match is not None:
            tag, rest = backup_match.groups()
            next_match = re.search(r"\bnext=(\S+)", rest)
            if tag in ("BackupServiceStarted", "BackupNext") and next_match is not None:
                next_time = next_match.group(1).replace("_", " ")
                self.backup_status.set(f"次回自動保存 {next_time}")
                interval_match = re.search(r"\binterval=(\d+)", rest)
                try:
                    self.next_backup_at = datetime.strptime(next_time, "%Y/%m/%d %H:%M:%S")
                    self.next_backup_interval = int(interval_match.group(1)) if interval_match else None
                except ValueError:
                    self.next_backup_at = None
                    self.next_backup_interval = None
            return

        if COMMAND_READY_RE.search(line):
            if not self.command_ready:
                self._append_log("other", "[GUI] 状態: コマンド受付を開始しました。\n")
            self.command_ready = True
            self._update_buttons()

    def _handle_book_progress_line(self, line: str) -> None:
        lower = line.lower()
        if "read peta shocked book" in lower:
            self.reading_peta_book = True
        positions = PETA_BOOK_POSITIONS_RE.search(line)
        if positions is not None:
            self.peta_positions_count = int(positions.group(1))
            self.peta_positions_text = f"peta定跡局面数 {self.peta_positions_count:,}"
            self.reading_peta_book = False
            self._update_mining_status()
        if ("reading the peta_book has done" in lower or "exception : peta read failed" in lower
                or "[petashockcancelled]" in lower or "exception : peta shock failed" in lower):
            self.reading_peta_book = False
            self.peta_positions_text = f"peta定跡局面数 {self.peta_positions_count:,}"
            self._update_mining_status()
        match = BOOK_PROGRESS_RE.search(line)
        if match is None:
            return
        direction, phase, count_text, total_text = match.groups()
        key = "read" if direction == "Read" else "write"
        count = int(count_text)
        total = None if total_text == "?" else int(total_text)

        if key == "read":
            if self.reading_peta_book:
                if phase == "Done":
                    # Older backends do not report the number of loaded positions separately.
                    self.peta_positions_count = count
                    self.peta_positions_text = f"peta定跡局面数 {count:,}"
                else:
                    total_display = f"{total:,}" if total is not None else "?"
                    self.peta_positions_text = (f"peta定跡局面数 {self.peta_positions_count:,} "
                                                f"(読込中 {count:,}/{total_display})")
                self._update_mining_status()
                return
            if phase == "Done":
                self.book_positions_text = f"定跡局面数 {count:,}"
            else:
                total_display = f"{total:,}" if total is not None else "?"
                self.book_positions_text = f"定跡局面数 {count:,}/{total_display}"
            self._update_mining_status()

    def _handle_task_queue_progress_line(self, line: str) -> None:
        match = TASK_QUEUE_PROGRESS_RE.search(line)
        if match is None:
            return

        phase, count_text, total_text = match.groups()
        count = int(count_text)
        total = None if total_text == "?" else int(total_text)
        if total is not None:
            self.task_queue_total_highwater = max(self.task_queue_total_highwater, total)
            self.task_queue_taken_highwater = max(self.task_queue_taken_highwater, count)
            total = self.task_queue_total_highwater
            count = self.task_queue_taken_highwater
            remaining = max(total - count, 0)
        else:
            remaining = 0 if phase == "Done" else None

        total_display = f"{total:,}" if total is not None else "?"
        self.enqueue_status_text = f"enqueue {count:,}/{total_display}"
        self._update_mining_status()

        previous_remaining = self.task_queue_remaining
        self.task_queue_remaining = remaining
        state_changed = previous_remaining != self.task_queue_remaining
        if phase == "Done" or remaining == 0:
            state_changed = True

        if self.busy_action == "manual_enqueue" and phase == "Start":
            self.busy_action = None
            state_changed = True

        if self.enqueue_pending and phase == "Start":
            self.enqueue_pending = False
            state_changed = True

        if phase == "Done" and remaining == 0:
            if self.busy_action == "manual_enqueue":
                self.busy_action = None
                state_changed = True
            if self.enqueue_pending:
                self.enqueue_pending = False
                state_changed = True

        if self.auto_enqueue_state == AUTO_ENQUEUE_ENQUEUE and phase == "Start":
            self._append_log("task", "[GUI] auto enqueue sequence completed.\n")
            self.auto_enqueue_state = AUTO_ENQUEUE_IDLE
            self.busy_action = None
            self._update_buttons()
            self._maybe_start_auto_enqueue()
            return

        if state_changed:
            self._update_buttons()

        self._maybe_start_auto_enqueue()

    def _handle_task_job_list_line(self, line: str) -> None:
        control = re.search(r"\[JobControl\] job=(\d+) state=(pause|resume|delete)", line)
        if control:
            job_id = int(control.group(1))
            if job_id in self.task_job_items:
                self.task_job_states[job_id] = control.group(2)
                self._refresh_task_job_views()
            return
        match = TASK_QUEUE_JOB_STATUS_RE.search(line)
        if match is None:
            return

        phase, count_text, total_text, rest = match.groups()
        fields = dict(TASK_QUEUE_FIELD_RE.findall(rest))

        if phase == "Done":
            if total_text != "?" and (int(total_text) < self.task_queue_total_highwater
                                      or int(count_text) < self.task_queue_taken_highwater):
                return
            self.completed_task_jobs.update(self.task_job_items)
            job_text = fields.get("job")
            if job_text and job_text.isdigit():
                self.completed_task_jobs.add(int(job_text))
            self.task_job_items.clear()
            self.task_job_states.clear()
            self._refresh_task_job_views()
            return

        job_text = fields.get("job")
        if job_text is None:
            return

        try:
            job_id = int(job_text)
        except ValueError:
            return

        if phase == "JobDone":
            self.task_job_states.pop(job_id, None)
            self.completed_task_jobs.add(job_id)
            self.task_job_items.pop(job_id, None)
            self._refresh_task_job_views()
            return

        if job_id in self.completed_task_jobs:
            return

        progress_text = fields.get("job_progress")
        if progress_text is None:
            return

        progress_match = re.fullmatch(r"(\d+)/(\d+|\?)", progress_text)
        if progress_match is None:
            return

        taken_text, total_text = progress_match.groups()
        taken = int(taken_text)
        total = None if total_text == "?" else int(total_text)
        remaining = self._parse_task_job_remaining(fields.get("job_remaining"), taken, total)
        deferred = self._parse_task_job_deferred(fields.get("deferred"))
        previous = self.task_job_items.get(job_id)
        if previous is not None and total is not None and previous.total is not None:
            taken = max(taken, previous.taken)
            total = max(total, previous.total)
            remaining = max(total - taken, 0)
        if previous is not None and deferred is not None:
            deferred = max(deferred, previous.deferred)
        if deferred is None and job_id in self.task_job_items:
            deferred = self.task_job_items[job_id].deferred
        if deferred is None:
            deferred = 0
        eval_limit = self._parse_task_job_eval_limit(fields.get("eval_limit"))
        if eval_limit is None and job_id in self.task_job_items:
            eval_limit = self.task_job_items[job_id].eval_limit
        game_ply_limit = self._parse_task_job_eval_limit(fields.get("game_ply_limit"))
        if game_ply_limit is None and job_id in self.task_job_items:
            game_ply_limit = self.task_job_items[job_id].game_ply_limit
        book_extend_ply = fields.get("book_extend_ply")
        if book_extend_ply is None and job_id in self.task_job_items:
            book_extend_ply = self.task_job_items[job_id].book_extend_ply
        branch = fields.get("branch")
        if branch is None and job_id in self.task_job_items:
            branch = self.task_job_items[job_id].branch

        if total == 0 or remaining == 0 or (total is not None and taken >= total):
            self.task_job_items.pop(job_id, None)
            self.completed_task_jobs.add(job_id)
        else:
            self.task_job_items[job_id] = TaskJobListItem(
                job_id=job_id,
                eval_limit=eval_limit,
                game_ply_limit=game_ply_limit,
                book_extend_ply=book_extend_ply,
                branch=branch,
                deferred=deferred,
                taken=taken,
                total=total,
                remaining=remaining,
            )
        self._refresh_task_job_views()

    def _parse_task_job_eval_limit(self, eval_limit_text: str | None) -> int | str | None:
        if eval_limit_text is None:
            return None
        try:
            return int(eval_limit_text)
        except ValueError:
            return eval_limit_text

    def _parse_task_job_deferred(self, deferred_text: str | None) -> int | None:
        if deferred_text is None:
            return None
        try:
            return int(deferred_text)
        except ValueError:
            return None

    def _parse_task_job_remaining(
        self,
        remaining_text: str | None,
        taken: int,
        total: int | None,
    ) -> int | None:
        if remaining_text is not None:
            try:
                return int(remaining_text)
            except ValueError:
                return None
        if total is None:
            return None
        return max(total - taken, 0)

    def _handle_mining_progress_line(self, line: str) -> None:
        match = MINING_PROGRESS_RE.search(line)
        if match is None:
            return

        fields = dict(TASK_QUEUE_FIELD_RE.findall(line))
        positions_text = fields.get("positions")
        if positions_text is None:
            return

        try:
            positions = int(positions_text)
        except ValueError:
            return

        if self.latest_mining_positions is not None:
            positions = max(positions, self.latest_mining_positions)

        searched_positions = self._parse_optional_int_field(fields, "searched_positions")
        nodes = self._parse_optional_int_field(fields, "nodes")
        if (
            searched_positions is None
            and nodes is None
            and self.latest_mining_searched_positions is None
            and self.latest_mining_nodes is None
            and not self.mining_samples
        ):
            searched_positions = 0
            nodes = 0
        if searched_positions is not None:
            if self.latest_mining_searched_positions is not None:
                searched_positions = max(searched_positions, self.latest_mining_searched_positions)
            self.latest_mining_searched_positions = searched_positions
        if nodes is not None:
            if self.latest_mining_nodes is not None:
                nodes = max(nodes, self.latest_mining_nodes)
            self.latest_mining_nodes = nodes
        self.book_positions_text = f"定跡局面数 {positions:,}"

        self.latest_mining_positions = positions
        self._record_mining_sample(time.time())

    def _parse_optional_int_field(self, fields: dict[str, str], key: str) -> int | None:
        value = fields.get(key)
        if value is None:
            return None
        try:
            return int(value)
        except ValueError:
            return None

    def _poll_mining_stats(self) -> None:
        if self.is_running() and self.latest_mining_positions is not None:
            self._record_mining_sample(time.time())
        self.after(MINING_STATS_SAMPLE_INTERVAL_MS, self._poll_mining_stats)

    def _record_mining_sample(self, now: float) -> None:
        if self.latest_mining_positions is None:
            return

        sample = MiningSample(
            timestamp=now,
            positions=self.latest_mining_positions,
            searched_positions=self.latest_mining_searched_positions,
            nodes=self.latest_mining_nodes,
        )
        if self.mining_samples and self._mining_sample_went_backwards(sample, self.mining_samples[-1]):
            self.mining_samples.clear()

        self.mining_samples.append(sample)
        cutoff = now - MINING_STATS_WINDOW_SECONDS
        while len(self.mining_samples) > 1 and self.mining_samples[0].timestamp < cutoff:
            self.mining_samples.pop(0)

        self._update_mining_status()

    def _mining_sample_went_backwards(self, current: MiningSample, previous: MiningSample) -> bool:
        if current.positions < previous.positions:
            return True
        if (
            current.searched_positions is not None
            and previous.searched_positions is not None
            and current.searched_positions < previous.searched_positions
        ):
            return True
        if current.nodes is not None and previous.nodes is not None and current.nodes < previous.nodes:
            return True
        return False

    def _update_mining_status(self) -> None:
        speed_text = "-"
        avg_nodes_text = "-"
        current_nps_text = "-"
        if self.latest_mining_positions is not None and len(self.mining_samples) >= 2:
            start_sample = self.mining_samples[0]
            end_sample = self.mining_samples[-1]
            elapsed = end_sample.timestamp - start_sample.timestamp
            if elapsed > 0:
                added_positions = max(end_sample.positions - start_sample.positions, 0)
                positions_per_second = added_positions / elapsed
                speed = round(added_positions * 24 * 60 * 60 / elapsed)
                speed_text = f"{speed:,}"

                if (
                    start_sample.searched_positions is not None
                    and start_sample.nodes is not None
                    and end_sample.searched_positions is not None
                    and end_sample.nodes is not None
                ):
                    searched_positions = end_sample.searched_positions - start_sample.searched_positions
                    nodes = end_sample.nodes - start_sample.nodes
                    if searched_positions > 0 and nodes >= 0:
                        avg_nodes = nodes / searched_positions
                        avg_nodes_text = f"{round(avg_nodes):,}"
                        current_nps_text = f"{round(positions_per_second * avg_nodes):,}"

        self.mining_status.set(
            f"{self.book_positions_text}  {self.peta_positions_text}  {self.engine_status_text}  {self.enqueue_status_text}  "
            f"現在の採掘速度 {speed_text} 局面/日  "
            f"平均探索nodes {avg_nodes_text}  現在のnps {current_nps_text}"
        )

    def _handle_auto_enqueue_line(self, line: str) -> None:
        lower = line.lower()
        if '[ManualBackupCancelled]' in line:
            self.manual_backup_pending = False
            self.manual_backup_cancel_pending = False
            if self.busy_action == 'manual_backup':
                self.busy_action = None
            self._append_log('other', '[GUI] DB手動保存を中止しました。\n')
            self._update_buttons()
            return
        if '[ManualBackupCancelIgnored]' in line:
            # 完了通知とキャンセル要求が行き違った可能性がある。
            return
        if '[PetaShockCancelled]' in line:
            self.peta_shock_cancel_pending = False
            self.peta_makebook_active = False
            if self.busy_action in {'manual_peta_shock', 'manual_peta_shock_latest', 'auto_peta_shock'}:
                self.busy_action = None
            self._append_log('peta', '[GUI] peta shock を中止しました。\n')
            self._update_buttons()
            return
        if '[PetaShockCancelIgnored]' in line:
            self.peta_shock_cancel_pending = False
            self._update_buttons()
            return
        if 'exception : peta shock failed' in lower:
            self.peta_shock_cancel_pending = False
            self.peta_makebook_active = False
        if 'peta command failed' in lower:
            self.peta_unsolved_cancel_pending = False
        if ('peta command failed' in lower or
                re.search(r'command=(?:pn|peta_next)\s*:', lower) is not None):
            self.peta_next_cancel_pending = False
        if '[PetaUnsolvedCancelIgnored]' in line:
            self.peta_unsolved_cancel_pending = False
            self._update_buttons()
            return
        if '[PetaUnsolvedCancelled]' in line:
            self.peta_unsolved_cancel_pending = False
            if self.auto_enqueue_state == AUTO_ENQUEUE_NEXT and self.auto_current_step2 == AUTO_STEP2_PETA_UNSOLVED:
                self._abort_auto_enqueue('auto enqueue stopped: peta unsolved was cancelled.')
            elif self.busy_action == 'manual_peta_unsolved':
                self.busy_action = None
                self._update_buttons()
            return
        if '[PetaNextCancelIgnored]' in line:
            self.peta_next_cancel_pending = False
            self._update_buttons()
            return
        if '[PetaNextCancelled]' in line:
            self.peta_next_cancel_pending = False
            if self.auto_enqueue_state != AUTO_ENQUEUE_IDLE:
                self._abort_auto_enqueue('auto enqueue stopped: peta next was cancelled.')
            elif self.busy_action == 'manual_peta_next':
                self.busy_action = None
                self._update_buttons()
            return
        applied = "[SettingsApplied]" in line
        apply_failed = "unknown command: reload-settings" in lower or "command=reload-settings" in lower
        if self.settings_apply_pending and (applied or apply_failed):
            self.settings_apply_outstanding -= 1
            if self.settings_apply_outstanding == 0:
                self.settings_apply_pending = False
                if not self.settings_apply_latest_sent:
                    self.setting_status.set("保存しましたが、実行中のBookMinerには反映できませんでした。")
                elif applied:
                    self.setting_status.set("保存して実行中のBookMinerに反映しました。")
                else:
                    self.setting_status.set("保存しましたが反映に失敗しました。BookMinerを更新してください。")
        if apply_failed:
            return
        if "[BackupStart]" in line:
            self.backup_in_progress = True
            self.next_backup_at = None
        if "[BackupDone]" in line:
            self.backup_in_progress = False
            every = self.mining_settings["auto_peta_shock_every_n_saves"]
            if not self.ignore_current_backup and isinstance(every, int) and every > 0:
                if self.busy_action in {"manual_peta_shock", "manual_peta_shock_latest"}:
                    self.manual_shock_auto_saves += 1
                self.auto_backup_count += 1
                if self.auto_backup_count >= every:
                    self.auto_backup_count = 0
                    self.auto_peta_pending = True
                    self._append_log("task", "[GUI] 自動保存が指定回数に達しました。peta shock を予約します。\n")
            self.ignore_current_backup = False
        elif "[BackupSkipped]" in line or "auto save failed" in lower:
            self.backup_in_progress = False
            self.ignore_current_backup = False
        if "[taskworkererror]" in lower or "exception : task failed, job=" in lower:
            # Worker failures are reported separately and do not finish the active GUI command.
            return
        if "exception : command failed, command=w" in lower:
            self.manual_backup_pending = False
            self.manual_backup_cancel_pending = False
            if self.busy_action == "manual_backup":
                self.busy_action = None
            self._append_log("other", "[GUI] DB手動保存に失敗しました。\n")
            self._update_buttons()
            return
        if re.search(r"exception\s*:\s*command failed,\s*command=job\s*:", lower):
            # Job controls are independent of peta and auto-enqueue commands.
            return
        enqueue_failed = (
            "put position commands error" in lower
            or "error : task workers are not running" in lower
            or "usage : e" in lower
            or re.search(r"exception\s*:\s*command failed,\s*command=(?:e|eb)\s*:", lower) is not None
        )
        if self.auto_enqueue_state == AUTO_ENQUEUE_ENQUEUE and enqueue_failed:
            self._abort_auto_enqueue("auto enqueue stopped: BookMiner could not enqueue the positions.")
            return
        if enqueue_failed and (self.busy_action == "manual_enqueue" or self.enqueue_pending):
            self._append_log("other", "[GUI] enqueue failed. manual busy state was cleared.\n")
            if self.busy_action == "manual_enqueue":
                self.busy_action = None
            self.enqueue_pending = False
            self._update_buttons()
            return

        if "Exception :" in line and self.busy_action == "manual_backup":
            # The backup worker reports its own failures with command=w above.
            # Errors from independent commands must not end this backup's UI state.
            return

        if ("error : peta command is running" in lower
                or "error : peta book is loading" in lower):
            if self.auto_enqueue_state != AUTO_ENQUEUE_IDLE:
                self._abort_auto_enqueue("auto enqueue stopped: another peta command is running.")
            elif self.busy_action == "auto_peta_shock" or (
                    self.busy_action is not None and self.busy_action.startswith("manual_peta_")):
                self._append_log("other", "[GUI] peta command was rejected because another peta command is running.\n")
                self.busy_action = None
                self.peta_shock_cancel_pending = False
                self.peta_next_cancel_pending = False
                self.peta_unsolved_cancel_pending = False
                self._update_buttons()
                self._update_auto_peta_status()
            return

        if "Exception :" in line and "auto save failed" not in lower and self.auto_enqueue_state != AUTO_ENQUEUE_IDLE:
            self._abort_auto_enqueue("auto enqueue stopped: BookMiner.py reported an exception.")
            return
        if ("Exception :" in line and self.busy_action in
                {"manual_peta_shock", "manual_peta_shock_latest", "auto_peta_shock", "manual_peta_read"}
                and "peta shock failed" not in lower and "peta read failed" not in lower
                and re.search(r"command=(?:p|pl|peta_shock_latest|r)\s*:", lower) is None):
            # Independent commands can fail while this peta job is still running.
            return
        if "Exception :" in line and "auto save failed" not in lower and self.busy_action is not None:
            self._append_log("other", "[GUI] BookMiner command failed. busy state was cleared.\n")
            if self.busy_action == "manual_backup":
                self.manual_backup_pending = False
                self.manual_backup_cancel_pending = False
            self.busy_action = None
            self._update_buttons()
            return

        if MANUAL_BACKUP_DONE_RE.search(line):
            changed = False
            self.manual_backup_cancel_pending = False
            if self.busy_action == "manual_backup":
                self.busy_action = None
                changed = True
            if self.manual_backup_pending:
                self.manual_backup_pending = False
                changed = True
            if changed:
                self._update_buttons()
                return

        if PETA_COMMAND_DONE_RE.search(line):
            if self.busy_action == "auto_peta_shock":
                self.peta_shock_cancel_pending = False
                self.busy_action = None
                self._append_log("task", "[GUI] 自動 peta shock が完了しました。\n")
                self._update_buttons()
                self._maybe_start_auto_enqueue()
                return
            if self.busy_action in {"manual_peta_shock", "manual_peta_shock_latest"}:
                every = self.mining_settings["auto_peta_shock_every_n_saves"]
                saves = self.manual_shock_auto_saves
                self.auto_backup_count = saves % every if every > 0 else 0
                self.auto_peta_pending = every > 0 and saves >= every
                self.manual_shock_auto_saves = 0
                self._append_log("task", "[GUI] 手動 peta shock が完了しました。処理中の自動保存は次回分に数えます。\n")
                self.peta_shock_cancel_pending = False
                self.busy_action = None
                self._update_buttons()
                return

        if PETA_READ_DONE_RE.search(line):
            if self.busy_action == "manual_peta_read":
                self.busy_action = None
                self._update_buttons()
                return

        if PETA_NEXT_DONE_RE.search(line):
            self.peta_next_cancel_pending = False
            if self.busy_action == "manual_peta_next":
                self.busy_action = None
                self._update_buttons()
                return

            if self.auto_enqueue_state == AUTO_ENQUEUE_NEXT:
                self._complete_auto_step2(AUTO_STEP2_PETA_NEXT)
                return

        if PETA_REFUTATION_DONE_RE.search(line):
            if self.busy_action == "manual_peta_refutation":
                self.busy_action = None
                self._update_buttons()
                return
            if self.auto_enqueue_state == AUTO_ENQUEUE_NEXT:
                self._complete_auto_step2(AUTO_STEP2_PETA_REFUTATION)
                return

        if PETA_REJOIN_DONE_RE.search(line):
            if self.busy_action == "manual_peta_rejoin":
                self.busy_action = None
                self._update_buttons()
                return
            if self.auto_enqueue_state == AUTO_ENQUEUE_NEXT:
                self._complete_auto_step2(AUTO_STEP2_PETA_REJOIN)
                return

        if PETA_UNSOLVED_DONE_RE.search(line):
            self.peta_unsolved_cancel_pending = False
            if self.busy_action == "manual_peta_unsolved":
                self.busy_action = None
                self._update_buttons()
                return
            if self.auto_enqueue_state == AUTO_ENQUEUE_NEXT:
                self._complete_auto_step2(AUTO_STEP2_PETA_UNSOLVED)
                return

        if PETA_OPPONENT_DONE_RE.search(line):
            if self.busy_action == "manual_peta_opponent":
                self.busy_action = None
                self._update_buttons()
                return
            if self.auto_enqueue_state == AUTO_ENQUEUE_NEXT:
                self._complete_auto_step2(AUTO_STEP2_PETA_OPPONENT)
                return

    def on_auto_enqueue_toggled(self) -> None:
        if self.auto_enqueue_enabled.get():
            if self._get_auto_enqueue_threshold() is None:
                self.auto_enqueue_enabled.set(False)
                return
            if not self._selected_auto_step2_methods():
                messagebox.showerror("入力エラー", "自動enqueueで実行する手順2を1つ以上チェックしてください。")
                self.auto_enqueue_enabled.set(False)
                return
            self._maybe_start_auto_enqueue()
        elif self.auto_enqueue_state != AUTO_ENQUEUE_IDLE:
            self._append_log("task", "[GUI] auto enqueue disabled. current BookMiner command will not be interrupted.\n")

    def _get_auto_enqueue_threshold(self) -> int | None:
        value = self.auto_enqueue_threshold.get().strip()
        try:
            threshold = int(value)
        except ValueError:
            messagebox.showerror("入力エラー", "自動enqueueのqueue残り数には、1以上の整数を指定してください。")
            return None

        if threshold <= 0:
            messagebox.showerror("入力エラー", "自動enqueueのqueue残り数には、1以上の整数を指定してください。")
            return None

        return threshold

    def _maybe_start_auto_enqueue(self) -> None:
        if not self.auto_enqueue_enabled.get():
            return
        if not self.is_running():
            return
        if self.auto_enqueue_state != AUTO_ENQUEUE_IDLE:
            return
        if self.busy_action is not None:
            return
        if self.auto_peta_pending:
            return
        if self.task_queue_remaining is None:
            return

        threshold = self._get_auto_enqueue_threshold()
        if threshold is None:
            self.auto_enqueue_enabled.set(False)
            return
        if self.task_queue_remaining >= threshold:
            return

        selected_methods = self._selected_auto_step2_methods()
        if not selected_methods:
            self.auto_enqueue_enabled.set(False)
            self._append_log("task", "[GUI] auto enqueue disabled: no step 2 method is selected.\n")
            return

        if not self._reset_auto_think_sfens_tmp():
            self.auto_enqueue_enabled.set(False)
            return

        self.auto_step2_queue = selected_methods
        self.auto_current_step2 = None
        self.auto_tmp_seen = {}
        self.auto_enqueue_state = AUTO_ENQUEUE_NEXT
        self.busy_action = "auto_enqueue"
        self._update_buttons()
        self._append_log(
            "task",
            f"[GUI] auto enqueue started. remaining={self.task_queue_remaining}, "
            f"threshold={threshold}, step2={','.join(selected_methods)}\n",
        )
        self._start_next_auto_step2()

    def _abort_auto_enqueue(self, message: str) -> None:
        self._append_log("task", f"[GUI] {message}\n")
        self.auto_enqueue_state = AUTO_ENQUEUE_IDLE
        self.auto_step2_queue = []
        self.auto_current_step2 = None
        self.auto_tmp_seen = {}
        if self.busy_action == "auto_enqueue":
            self.busy_action = None
        self.auto_enqueue_enabled.set(False)
        self._update_buttons()

    def _selected_auto_step2_methods(self) -> list[str]:
        enabled = {
            AUTO_STEP2_PETA_NEXT: self.auto_step2_peta_next_enabled,
            AUTO_STEP2_PETA_REJOIN: self.auto_step2_peta_rejoin_enabled,
            AUTO_STEP2_PETA_OPPONENT: self.auto_step2_peta_opponent_enabled,
            AUTO_STEP2_PETA_REFUTATION: self.auto_step2_peta_refutation_enabled,
            AUTO_STEP2_PETA_UNSOLVED: self.auto_step2_peta_unsolved_enabled,
        }
        return [method for method in AUTO_STEP2_ORDER if enabled[method].get()]

    def _reset_auto_think_sfens_tmp(self) -> bool:
        try:
            AUTO_THINK_SFENS_PATH.parent.mkdir(parents=True, exist_ok=True)
            if AUTO_THINK_SFENS_PATH.exists():
                AUTO_THINK_SFENS_PATH.unlink()
        except OSError as exc:
            self._append_log("task", f"[GUI] auto enqueue stopped: failed to reset {AUTO_THINK_SFENS_COMMAND_PATH}: {exc}\n")
            return False
        return True

    def _append_auto_think_sfens_tmp(self, source_name: str) -> bool:
        if not THINK_SFENS_PATH.exists():
            self._append_log("task", f"[GUI] auto enqueue stopped: {THINK_SFENS_COMMAND_PATH} was not written by {source_name}.\n")
            return False

        added = 0
        skipped = 0
        updated = 0
        try:
            AUTO_THINK_SFENS_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(THINK_SFENS_PATH, "r", encoding="utf-8") as src:
                for raw_line in src:
                    line = raw_line.rstrip("\r\n")
                    if not line:
                        continue
                    position_cmd, metadata = split_think_sfen_metadata(line)
                    key = (position_cmd, metadata.book_extend_ply is None,
                           metadata.eval_limit is None, metadata.game_ply_limit is None)
                    old_line = self.auto_tmp_seen.get(key)
                    if old_line is None:
                        self.auto_tmp_seen[key] = line
                        added += 1
                        continue
                    _old_position_cmd, old_metadata = split_think_sfen_metadata(old_line)
                    merged = merge_think_sfen_metadata(position_cmd, old_metadata, metadata)
                    if merged != old_line:
                        self.auto_tmp_seen[key] = merged
                        updated += 1
                        continue
                    else:
                        skipped += 1
            with open(AUTO_THINK_SFENS_PATH, "w", encoding="utf-8") as dst:
                for line in self.auto_tmp_seen.values():
                    dst.write(line + "\n")
        except OSError as exc:
            self._append_log("task", f"[GUI] auto enqueue stopped: failed to append {source_name}: {exc}\n")
            return False

        self._append_log(
            "task",
            f"[GUI] auto enqueue appended {source_name}: added={added}, updated={updated}, duplicates={skipped}, total={len(self.auto_tmp_seen)}\n",
        )
        return True

    def _promote_auto_think_sfens_tmp(self) -> bool:
        try:
            if not AUTO_THINK_SFENS_PATH.exists():
                self._append_log("task", f"[GUI] auto enqueue stopped: {AUTO_THINK_SFENS_COMMAND_PATH} was not created.\n")
                return False
            THINK_SFENS_PATH.parent.mkdir(parents=True, exist_ok=True)
            os.replace(AUTO_THINK_SFENS_PATH, THINK_SFENS_PATH)
        except OSError as exc:
            self._append_log("task", f"[GUI] auto enqueue stopped: failed to prepare {THINK_SFENS_COMMAND_PATH}: {exc}\n")
            return False
        self._append_log("task", f"[GUI] auto enqueue prepared {THINK_SFENS_COMMAND_PATH}: total={len(self.auto_tmp_seen)}\n")
        return True

    def _start_next_auto_step2(self) -> None:
        if not self.auto_enqueue_enabled.get():
            self._abort_auto_enqueue("auto enqueue stopped: disabled before step 2.")
            return

        if not self.auto_step2_queue:
            self.auto_current_step2 = None
            if not self.auto_tmp_seen:
                self._abort_auto_enqueue("auto enqueue stopped: no positions were extracted.")
                return
            self.auto_enqueue_state = AUTO_ENQUEUE_ENQUEUE
            if not self._promote_auto_think_sfens_tmp():
                self._abort_auto_enqueue("auto enqueue stopped: failed to prepare enqueue input.")
                return
            if not self.send_enqueue(auto=True):
                self._abort_auto_enqueue("auto enqueue stopped: failed to send enqueue.")
                return
            return

        method = self.auto_step2_queue.pop(0)
        self.auto_current_step2 = method
        self._update_buttons()
        senders = {
            AUTO_STEP2_PETA_NEXT: self.send_peta_next,
            AUTO_STEP2_PETA_REFUTATION: self.send_peta_refutation,
            AUTO_STEP2_PETA_REJOIN: self.send_peta_rejoin,
            AUTO_STEP2_PETA_UNSOLVED: self.send_peta_unsolved,
            AUTO_STEP2_PETA_OPPONENT: self.send_peta_opponent,
        }
        sender = senders[method]
        if not sender(auto=True):
            self._abort_auto_enqueue(f"auto enqueue stopped: failed to send {method}.")

    def _complete_auto_step2(self, method: str) -> None:
        if self.auto_current_step2 != method:
            return
        if not self.auto_enqueue_enabled.get():
            self._abort_auto_enqueue(f"auto enqueue stopped: disabled after {method}.")
            return
        if not self._append_auto_think_sfens_tmp(method):
            self._abort_auto_enqueue(f"auto enqueue stopped: failed to append {method}.")
            return
        self.auto_current_step2 = None
        self._start_next_auto_step2()

    def _begin_manual_action(self, action: str) -> bool:
        if action == "manual_backup":
            if self.manual_backup_pending:
                messagebox.showinfo("実行中", "DB手動保存コマンドは送信済みです。完了してから再実行してください。")
                return False
            self.manual_backup_pending = True
            if self.busy_action is None and self.auto_enqueue_state == AUTO_ENQUEUE_IDLE:
                self.busy_action = action
            self._update_buttons()
            return True

        if self.auto_enqueue_state != AUTO_ENQUEUE_IDLE:
            messagebox.showinfo("実行中", "自動enqueueの処理中です。完了してから操作してください。")
            return False
        if action == "manual_enqueue" and self.busy_action in {"manual_peta_shock", "manual_peta_shock_latest", "manual_peta_read", "auto_peta_shock"}:
            if self.enqueue_pending:
                messagebox.showinfo("実行中", "enqueueコマンドは送信済みです。処理開始まで待ってください。")
                return False
            self.enqueue_pending = True
            self._update_buttons()
            return True
        if self.busy_action is not None:
            messagebox.showinfo("実行中", "BookMinerコマンドの実行中です。完了してから操作してください。")
            return False
        self.busy_action = action
        self._update_buttons()
        return True

    def _classify_log_line(self, line: str) -> str:
        lower = line.lower()
        if (
            "[startupstage]" in lower
            or "bookminer settings" in lower
            or "[engineinit" in lower
            or "[enginereadyprogress]" in lower
            or "[enginealive]" in lower
            or "[backupservice" in lower
            or "[backupnext]" in lower
            or "[backupstart]" in lower
            or "[backupdone]" in lower
            or "[commandready]" in lower
        ):
            return "other"
        if (
            "[taskqueue" in lower
            or "[taskworker" in lower
            or "[miningprogress]" in lower
            or "put position commands" in lower
            or re.search(r"\(\d+\) read \d+ position commands", line)
        ):
            return "task"
        book_progress_match = BOOK_PROGRESS_RE.search(line)
        if (
            book_progress_match is not None
            and book_progress_match.group(1) == "Read"
            and (
                self.peta_makebook_active
                or self.reading_peta_book
                or self.busy_action in {"manual_peta_shock", "manual_peta_shock_latest", "manual_peta_read", "auto_peta_shock"}
            )
        ):
            return "peta"
        if (
            "peta_shock" in lower
            or "p command" in lower
            or "[petacommanddone]" in lower
            or "[petareaddone]" in lower
            or "[petabookpositions]" in lower
            or "[petanextdone]" in lower
            or "[petarefutationdone]" in lower
            or "[petanextrefutationdone]" in lower
            or "[petarejoindone]" in lower
            or "[petaunsolveddone]" in lower
            or "[petaunsolvedprogress]" in lower
            or "[petaunsolvedcancelled]" in lower
            or "[petaopponentdone]" in lower
            or PETA_MAKEBOOK_CONTEXT_RE.search(line)
            or PETA_MAKEBOOK_LINE_RE.search(line)
            or "peta shocked book" in lower
            or "peta_next" in lower
            or "peta_refutation" in lower
            or "peta_rejoin" in lower
            or "peta_unsolved" in lower
            or "peta_opponent" in lower
            or "refutation step" in lower
            or "refutation progress" in lower
            or "unsolved progress" in lower
            or "opponent progress" in lower
            or "root sfen" in lower
            or "think_sfens" in lower
            or "write book path" in lower
        ):
            return "peta"
        if (
            "max_book_ply reached" in lower
            or "reached max_book_ply" in lower
            or "過去10分" in line
            or "all tasks completed" in lower
            or re.search(r"\[\d+\]\s+.+\s,\s*[0-9.]+", line)
        ):
            return "search"
        return "other"

    def send_command(self, command: str, origin: str = "GUI") -> bool:
        if not self.is_running() or self.process is None or self.process.stdin is None:
            if origin == "GUI":
                messagebox.showinfo("未起動", f"{self.bookminer_name} が起動していません。GUI を再起動してください。")
            else:
                self._append_log("task", f"[{origin}] {self.bookminer_name} is not running.\n")
            return False
        if not self.command_ready:
            if origin == "GUI":
                messagebox.showinfo("起動中", f"{self.bookminer_name} の起動処理が終わるまで待ってください。")
            else:
                self._append_log("task", f"[{origin}] {self.bookminer_name} is not ready for commands.\n")
            return False
        self._append_log("other", f"\n[{origin}] > {command}\n")
        try:
            self.process.stdin.write(command + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError) as exc:
            if origin == "GUI":
                messagebox.showerror("送信失敗", str(exc))
            else:
                self._append_log("task", f"[{origin}] send failed: {exc}\n")
            return False
        return True

    def save_gui_settings(self) -> bool:
        data = {
            "default_eval_diff": self.default_eval_diff.get(),
            "default_max_step": self.default_max_step.get(),
            "peta_next_eval_diff": self.peta_next_eval_diff.get(),
            "peta_next_normal_fallback": "1" if self.peta_next_normal_fallback.get() else "0",
            "peta_refutation_eval_diff": self.peta_refutation_eval_diff.get(),
            "peta_rejoin_eval_drop": self.peta_rejoin_eval_drop.get(),
            "peta_rejoin_eval_diff": self.peta_rejoin_eval_diff.get(),
            "peta_next_max_step": self.peta_next_max_step.get(),
            "peta_refutation_max_step": self.peta_refutation_max_step.get(),
            "peta_rejoin_max_step": self.peta_rejoin_max_step.get(),
            "peta_refutation_eval_refu": self.peta_refutation_eval_refu.get(),
            "peta_next_book_extend_ply": self.peta_next_book_extend_ply.get(),
            "peta_refutation_book_extend_ply": self.peta_refutation_book_extend_ply.get(),
            "peta_rejoin_book_extend_ply": self.peta_rejoin_book_extend_ply.get(),
            "peta_unsolved_book_extend_ply": self.peta_unsolved_book_extend_ply.get(),
            "peta_unsolved_min_depths": self.peta_unsolved_min_depths.get(),
            "peta_unsolved_max_step": self.peta_unsolved_max_step.get(),
            "peta_opponent_eval_diff": self.peta_opponent_eval_diff.get(),
            "peta_opponent_max_step": self.peta_opponent_max_step.get(),
            "peta_opponent_book_extend_ply": self.peta_opponent_book_extend_ply.get(),
            "eval_limit": self.eval_limit.get(),
            "game_ply_limit": self.game_ply_limit.get(),
            "enqueue_book_extend_ply": self.enqueue_book_extend_ply.get(),
            "enqueue_branch_width": self.enqueue_branch_width.get(),
            "enqueue_branch_depth": self.enqueue_branch_depth.get(),
            "peta_next_ply_limit": self.peta_next_ply_limit.get(),
            "peta_refutation_ply_limit": self.peta_refutation_ply_limit.get(),
            "peta_rejoin_ply_limit": self.peta_rejoin_ply_limit.get(),
            "peta_unsolved_ply_limit": self.peta_unsolved_ply_limit.get(),
            "peta_opponent_ply_limit": self.peta_opponent_ply_limit.get(),
            "peta_next_eval_limit": self.peta_next_eval_limit.get(),
            "peta_refutation_eval_limit": self.peta_refutation_eval_limit.get(),
            "peta_rejoin_eval_limit": self.peta_rejoin_eval_limit.get(),
            "peta_unsolved_eval_limit": self.peta_unsolved_eval_limit.get(),
            "peta_opponent_eval_limit": self.peta_opponent_eval_limit.get(),
            "auto_step2_peta_next": "1" if self.auto_step2_peta_next_enabled.get() else "0",
            "auto_step2_peta_refutation": "1" if self.auto_step2_peta_refutation_enabled.get() else "0",
            "auto_step2_peta_rejoin": "1" if self.auto_step2_peta_rejoin_enabled.get() else "0",
            "auto_step2_peta_unsolved": "1" if self.auto_step2_peta_unsolved_enabled.get() else "0",
            "auto_step2_peta_opponent": "1" if self.auto_step2_peta_opponent_enabled.get() else "0",
            "auto_enqueue_threshold": self.auto_enqueue_threshold.get(),
            "log_view_mode": normalize_log_view_mode(LOG_VIEW_MODE_KEYS.get(self.log_view_mode.get())),
            "task_list_mode": "1" if self.task_list_mode_enabled.get() else "0",
            "step2_collapsed": "1" if self.step2_collapsed.get() else "0",
        }
        try:
            with open(GUI_SETTINGS_PATH, "wb") as f:
                pickle.dump(data, f)
        except (OSError, pickle.PickleError) as exc:
            self._append_log("other", f"[GUI] settings save failed: {exc}\n")
            return False

        return True

    def _cancel_peta_shock(self) -> None:
        if not self.peta_shock_cancel_pending and self.send_command('cancel-peta-shock'):
            self.peta_shock_cancel_pending = True
            self._update_buttons()

    def on_peta_shock_button(self) -> None:
        if self.busy_action == 'manual_peta_shock':
            self._cancel_peta_shock()
        else:
            self.send_peta_shock()

    def on_peta_shock_latest_button(self) -> None:
        if self.busy_action in {'manual_peta_shock_latest', 'auto_peta_shock'}:
            self._cancel_peta_shock()
        else:
            self.send_peta_shock_latest()

    def send_peta_shock(self) -> bool:
        if not self._begin_manual_action("manual_peta_shock"):
            return False
        self.manual_shock_auto_saves = 0
        if self.send_command("p"):
            return True
        self.busy_action = None
        self._update_buttons()
        return False

    def send_peta_shock_latest(self) -> bool:
        if not self._begin_manual_action("manual_peta_shock_latest"):
            return False
        self.manual_shock_auto_saves = 0
        if self.send_command("pl"):
            return True
        self.busy_action = None
        self._update_buttons()
        return False

    def send_peta_read(self) -> bool:
        if not self._begin_manual_action("manual_peta_read"):
            return False
        if self.send_command("r"):
            return True
        self.busy_action = None
        self._update_buttons()
        return False

    def send_backup(self) -> bool:
        if not self._begin_manual_action("manual_backup"):
            return False
        if self.send_command("w"):
            return True
        if self.busy_action == "manual_backup":
            self.busy_action = None
        self.manual_backup_pending = False
        self.manual_backup_cancel_pending = False
        self._update_buttons()
        return False

    def on_backup_button(self) -> None:
        if self.manual_backup_pending:
            if not self.manual_backup_cancel_pending and self.send_command('cancel-manual-backup'):
                self.manual_backup_cancel_pending = True
                self._update_buttons()
        else:
            self.send_backup()

    def send_enqueue(self, auto: bool = False) -> bool:
        default_command = self._build_default_settings_command(auto)
        if default_command is None:
            return False
        enqueue_command = self._build_enqueue_command(auto)
        if enqueue_command is None:
            return False
        if not auto and not self._begin_manual_action("manual_enqueue"):
            return False
        origin = "AUTO" if auto else "GUI"
        if not self.send_command(default_command, origin=origin):
            if not auto:
                if self.enqueue_pending:
                    self.enqueue_pending = False
                else:
                    self.busy_action = None
                self._update_buttons()
            return False
        if self.send_command(enqueue_command, origin=origin):
            return True
        if not auto:
            if self.enqueue_pending:
                self.enqueue_pending = False
            else:
                self.busy_action = None
            self._update_buttons()
        return False

    def _build_enqueue_command(self, auto: bool = False) -> str | None:
        branch_width = self._get_enqueue_branch_int(
            self.enqueue_branch_width,
            "enqueue branch width",
            auto,
        )
        if branch_width is None:
            return None
        branch_depth = self._get_enqueue_branch_int(
            self.enqueue_branch_depth,
            "enqueue branch depth",
            auto,
        )
        if branch_depth is None:
            return None

        if branch_width == 0 and branch_depth == 0:
            return "e"
        if branch_width <= 0 or branch_depth <= 0:
            if auto:
                self._append_log("task", "[AUTO] enqueue branch width/depth must both be 0 or both be positive.\n")
            else:
                messagebox.showerror(
                    "入力エラー",
                    "branch指定は上位手数と手先までを両方0、または両方1以上にしてください。",
                )
            return None
        return f"eb {branch_width} {branch_depth}"

    def _get_enqueue_branch_int(
        self,
        variable: tk.StringVar,
        label: str,
        auto: bool = False,
    ) -> int | None:
        value = variable.get().strip()
        if not value:
            value = "0"
        try:
            parsed = int(value)
        except ValueError:
            if auto:
                self._append_log("task", f"[AUTO] {label} must be a non-negative integer.\n")
            else:
                messagebox.showerror("入力エラー", f"{label} には0以上の整数を指定してください。")
            return None
        if parsed < 0:
            if auto:
                self._append_log("task", f"[AUTO] {label} must be non-negative.\n")
            else:
                messagebox.showerror("入力エラー", f"{label} には0以上の整数を指定してください。")
            return None
        return parsed

    def on_peta_next_button(self) -> None:
        if self.busy_action == 'manual_peta_next' or (
                self.auto_enqueue_state == AUTO_ENQUEUE_NEXT and self.auto_current_step2 == AUTO_STEP2_PETA_NEXT):
            if not self.peta_next_cancel_pending and self.send_command('cancel-peta-next'):
                self.peta_next_cancel_pending = True
                self._update_buttons()
        else:
            self.send_peta_next()

    def send_peta_next(self, auto: bool = False) -> bool:
        eval_diff = self._get_step2_int_token(
            self.peta_next_eval_diff,
            self.default_eval_diff,
            "peta next eval diff",
            auto,
            non_negative=True,
        )
        if eval_diff is None:
            return False
        max_step = self._get_step2_int_token(
            self.peta_next_max_step,
            self.default_max_step,
            "peta next max step",
            auto,
            positive=True,
        )
        if max_step is None:
            return False
        game_ply_limit = self._get_step2_int_token(
            self.peta_next_ply_limit,
            self.game_ply_limit,
            "peta next game ply limit",
            auto,
            positive=True,
        )
        if game_ply_limit is None:
            return False
        book_extend_ply = self._get_step2_int_token(
            self.peta_next_book_extend_ply,
            self.enqueue_book_extend_ply,
            "peta next book extend ply",
            auto,
            non_negative=True,
        )
        if book_extend_ply is None:
            return False
        eval_limit = self._get_step2_int_token(
            self.peta_next_eval_limit,
            self.eval_limit,
            "peta next eval_limit",
            auto,
            non_negative=True,
        )
        if eval_limit is None:
            return False
        default_command = self._build_default_settings_command(auto)
        if default_command is None:
            return False
        if not auto and not self._begin_manual_action("manual_peta_next"):
            return False
        origin = "AUTO" if auto else "GUI"
        if not self.send_command(default_command, origin=origin):
            if not auto:
                self.busy_action = None
                self._update_buttons()
            return False
        if self.send_command(
            f"pn {eval_diff} {max_step} {game_ply_limit} {book_extend_ply} {eval_limit} {int(self.peta_next_normal_fallback.get())}",
            origin=origin,
        ):
            return True
        if not auto:
            self.busy_action = None
            self._update_buttons()
        return False

    def send_peta_refutation(self, auto: bool = False) -> bool:
        eval_diff = self._get_step2_int_token(
            self.peta_refutation_eval_diff,
            self.default_eval_diff,
            "peta refutation eval diff",
            auto,
            non_negative=True,
        )
        if eval_diff is None:
            return False
        eval_refutation_margin = self._get_optional_int_token(
            self.peta_refutation_eval_refu,
            "peta refutation eval refu.",
            auto,
            non_negative=True,
        )
        if eval_refutation_margin is None:
            return False
        max_step = self._get_step2_int_token(
            self.peta_refutation_max_step,
            self.default_max_step,
            "peta refutation max step",
            auto,
            positive=True,
        )
        if max_step is None:
            return False
        game_ply_limit = self._get_step2_int_token(
            self.peta_refutation_ply_limit,
            self.game_ply_limit,
            "peta refutation game ply limit",
            auto,
            positive=True,
        )
        if game_ply_limit is None:
            return False
        book_extend_ply = self._get_step2_int_token(
            self.peta_refutation_book_extend_ply,
            self.enqueue_book_extend_ply,
            "peta refutation book extend ply",
            auto,
            non_negative=True,
        )
        if book_extend_ply is None:
            return False
        eval_limit = self._get_step2_int_token(
            self.peta_refutation_eval_limit,
            self.eval_limit,
            "peta refutation eval_limit",
            auto,
            non_negative=True,
        )
        if eval_limit is None:
            return False
        default_command = self._build_default_settings_command(auto)
        if default_command is None:
            return False
        if not auto and not self._begin_manual_action("manual_peta_refutation"):
            return False
        origin = "AUTO" if auto else "GUI"
        if not self.send_command(default_command, origin=origin):
            if not auto:
                self.busy_action = None
                self._update_buttons()
            return False
        if self.send_command(f"pr {eval_refutation_margin} {eval_diff} {max_step} {game_ply_limit} {book_extend_ply} {eval_limit}", origin=origin):
            return True
        if not auto:
            self.busy_action = None
            self._update_buttons()
        return False

    def send_peta_rejoin(self, auto: bool = False) -> bool:
        eval_drop = None
        if self.peta_rejoin_eval_drop.get().strip():
            eval_drop = self._get_optional_int_token(
                self.peta_rejoin_eval_drop,
                "peta rejoin eval_drop",
                auto,
            )
            if eval_drop is None:
                return False
            if eval_drop == "None":
                eval_drop = None
        eval_diff = self._get_step2_int_token(
            self.peta_rejoin_eval_diff,
            self.default_eval_diff,
            "peta rejoin eval diff",
            auto,
            non_negative=True,
        )
        if eval_diff is None:
            return False
        max_step = self._get_step2_int_token(
            self.peta_rejoin_max_step,
            self.default_max_step,
            "peta rejoin max step",
            auto,
            positive=True,
        )
        if max_step is None:
            return False
        game_ply_limit = self._get_step2_int_token(
            self.peta_rejoin_ply_limit,
            self.game_ply_limit,
            "peta rejoin game ply limit",
            auto,
            positive=True,
        )
        if game_ply_limit is None:
            return False
        book_extend_ply = self._get_step2_int_token(
            self.peta_rejoin_book_extend_ply,
            self.enqueue_book_extend_ply,
            "peta rejoin book extend ply",
            auto,
            non_negative=True,
        )
        if book_extend_ply is None:
            return False
        eval_limit = self._get_step2_int_token(
            self.peta_rejoin_eval_limit,
            self.eval_limit,
            "peta rejoin eval_limit",
            auto,
            non_negative=True,
        )
        if eval_limit is None:
            return False
        default_command = self._build_default_settings_command(auto)
        if default_command is None:
            return False
        if not auto and not self._begin_manual_action("manual_peta_rejoin"):
            return False
        origin = "AUTO" if auto else "GUI"
        if not self.send_command(default_command, origin=origin):
            if not auto:
                self.busy_action = None
                self._update_buttons()
            return False
        command_args = [eval_diff, max_step, game_ply_limit, book_extend_ply, eval_limit]
        if eval_drop is not None:
            command_args.insert(0, eval_drop)
        if self.send_command(f"pj {' '.join(command_args)}", origin=origin):
            return True
        if not auto:
            self.busy_action = None
            self._update_buttons()
        return False

    def _build_default_settings_command(self, auto: bool = False) -> str | None:
        specs = [
            (self.default_eval_diff, "default eval_diff", GUI_SETTING_DEFAULTS["default_eval_diff"], False, True),
            (self.default_max_step, "default max step", GUI_SETTING_DEFAULTS["default_max_step"], True, False),
            (self.game_ply_limit, "default game ply limit", GUI_SETTING_DEFAULTS["game_ply_limit"], True, False),
            (self.enqueue_book_extend_ply, "default book extend ply", GUI_SETTING_DEFAULTS["enqueue_book_extend_ply"], False, True),
            (self.eval_limit, "default eval_limit", GUI_SETTING_DEFAULTS["eval_limit"], False, True),
        ]
        tokens: list[str] = []
        for variable, label, fallback, positive, non_negative in specs:
            value = variable.get().strip()
            if not value or value.lower() == "none":
                value = fallback
            try:
                parsed = int(value)
            except ValueError:
                if auto:
                    self._append_log("task", f"[AUTO] {label} must be an integer.\n")
                else:
                    messagebox.showerror("入力エラー", f"{label} には整数を指定してください。")
                return None
            if positive and parsed <= 0:
                if auto:
                    self._append_log("task", f"[AUTO] {label} must be positive.\n")
                else:
                    messagebox.showerror("入力エラー", f"{label} には正の整数を指定してください。")
                return None
            if non_negative and parsed < 0:
                if auto:
                    self._append_log("task", f"[AUTO] {label} must be non-negative.\n")
                else:
                    messagebox.showerror("入力エラー", f"{label} には0以上の整数を指定してください。")
                return None
            tokens.append(str(parsed))
        return "sd " + " ".join(tokens)

    def _get_game_ply_limit(self, auto: bool = False) -> str | None:
        return self._get_optional_int_token(self.game_ply_limit, "game ply limit", auto, positive=True)

    def _get_step2_int_token(
        self,
        variable: tk.StringVar,
        default_variable: tk.StringVar,
        label: str,
        auto: bool = False,
        *,
        positive: bool = False,
        non_negative: bool = False,
    ) -> str | None:
        if variable.get().strip():
            return self._get_optional_int_token(
                variable,
                label,
                auto,
                positive=positive,
                non_negative=non_negative,
            )
        return self._get_optional_int_token(
            default_variable,
            f"default {label}",
            auto,
            positive=positive,
            non_negative=non_negative,
        )

    def _get_optional_int_token(
        self,
        variable: tk.StringVar,
        label: str,
        auto: bool = False,
        *,
        positive: bool = False,
        non_negative: bool = False,
    ) -> str | None:
        value = variable.get().strip()
        if not value or value.lower() == "none":
            return "None"
        try:
            parsed = int(value)
        except ValueError:
            if auto:
                self._append_log("task", f"[AUTO] {label} must be an integer or empty.\n")
            else:
                messagebox.showerror("入力エラー", f"{label} には整数または空欄を指定してください。")
            return None
        if positive and parsed <= 0:
            if auto:
                self._append_log("task", f"[AUTO] {label} must be a positive integer or empty.\n")
            else:
                messagebox.showerror("入力エラー", f"{label} には1以上の整数または空欄を指定してください。")
            return None
        if non_negative and parsed < 0:
            if auto:
                self._append_log("task", f"[AUTO] {label} must be a non-negative integer or empty.\n")
            else:
                messagebox.showerror("入力エラー", f"{label} には0以上の整数または空欄を指定してください。")
            return None
        return str(parsed)

    def _get_optional_float_token(
        self,
        variable: tk.StringVar,
        label: str,
        auto: bool = False,
        *,
        non_negative: bool = False,
    ) -> str | None:
        value = variable.get().strip()
        if not value or value.lower() == "none":
            return "None"
        try:
            parsed = float(value)
        except ValueError:
            if auto:
                self._append_log("task", f"[AUTO] {label} must be a number or empty.\n")
            else:
                messagebox.showerror("入力エラー", f"{label} には数値または空欄を指定してください。")
            return None
        if non_negative and parsed < 0:
            if auto:
                self._append_log("task", f"[AUTO] {label} must be a non-negative number or empty.\n")
            else:
                messagebox.showerror("入力エラー", f"{label} には0以上の数値または空欄を指定してください。")
            return None
        return value

    def _get_positive_int(self, variable: tk.StringVar, label: str, auto: bool = False) -> str | None:
        value = variable.get().strip()
        if not value:
            if auto:
                self._append_log("task", f"[AUTO] {label} is empty.\n")
            else:
                messagebox.showerror("入力エラー", f"{label} を指定してください。")
            return None
        try:
            parsed = int(value)
        except ValueError:
            if auto:
                self._append_log("task", f"[AUTO] {label} must be a positive integer.\n")
            else:
                messagebox.showerror("入力エラー", f"{label} には1以上の整数を指定してください。")
            return None
        if parsed <= 0:
            if auto:
                self._append_log("task", f"[AUTO] {label} must be a positive integer.\n")
            else:
                messagebox.showerror("入力エラー", f"{label} には1以上の整数を指定してください。")
            return None
        return str(parsed)

    def on_peta_unsolved_button(self) -> None:
        if self.busy_action == 'manual_peta_unsolved' or (
                self.auto_enqueue_state == AUTO_ENQUEUE_NEXT and self.auto_current_step2 == AUTO_STEP2_PETA_UNSOLVED):
            if not self.peta_unsolved_cancel_pending and self.send_command('cancel-peta-unsolved'):
                self.peta_unsolved_cancel_pending = True
                self._update_buttons()
        else:
            self.send_peta_unsolved()

    def send_peta_unsolved(self, auto: bool = False) -> bool:
        min_depths = self.peta_unsolved_min_depths.get().strip()
        parts = min_depths.split(',')
        if not all(part.isascii() and part.isdecimal() and int(part) <= 2147483647 for part in parts):
            if auto:
                self._append_log("task", "[AUTO] min_depths must be comma-separated non-negative integers.\n")
            else:
                messagebox.showerror("入力エラー", "min_depths には 10,8,6,4 のように0以上の整数をカンマ区切りで指定してください。")
            return False
        max_step = self._get_step2_int_token(
            self.peta_unsolved_max_step,
            self.default_max_step,
            "peta unsolved max step",
            auto,
            positive=True,
        )
        if max_step is None:
            return False
        game_ply_limit = self._get_step2_int_token(
            self.peta_unsolved_ply_limit,
            self.game_ply_limit,
            "peta unsolved game ply limit",
            auto,
            positive=True,
        )
        if game_ply_limit is None:
            return False
        book_extend_ply = self._get_step2_int_token(
            self.peta_unsolved_book_extend_ply,
            self.enqueue_book_extend_ply,
            "peta unsolved book extend ply",
            auto,
            non_negative=True,
        )
        if book_extend_ply is None:
            return False
        eval_limit = self._get_step2_int_token(
            self.peta_unsolved_eval_limit,
            self.eval_limit,
            "peta unsolved eval_limit",
            auto,
            non_negative=True,
        )
        if eval_limit is None:
            return False
        default_command = self._build_default_settings_command(auto)
        if default_command is None:
            return False
        if not auto and not self._begin_manual_action("manual_peta_unsolved"):
            return False
        origin = "AUTO" if auto else "GUI"
        if not self.send_command(default_command, origin=origin):
            if not auto:
                self.busy_action = None
                self._update_buttons()
            return False
        if self.send_command(f"pu {min_depths} {max_step} {game_ply_limit} {book_extend_ply} {eval_limit}", origin=origin):
            return True
        if not auto:
            self.busy_action = None
            self._update_buttons()
        return False

    def send_peta_opponent(self, auto: bool = False) -> bool:
        eval_diff = self._get_step2_int_token(
            self.peta_opponent_eval_diff,
            self.default_eval_diff,
            "peta opponent eval_diff",
            auto,
            non_negative=True,
        )
        if eval_diff is None:
            return False
        max_step = self._get_step2_int_token(
            self.peta_opponent_max_step,
            self.default_max_step,
            "peta opponent max step",
            auto,
            positive=True,
        )
        if max_step is None:
            return False
        game_ply_limit = self._get_step2_int_token(
            self.peta_opponent_ply_limit,
            self.game_ply_limit,
            "peta opponent game ply limit",
            auto,
            positive=True,
        )
        if game_ply_limit is None:
            return False
        book_extend_ply = self._get_step2_int_token(
            self.peta_opponent_book_extend_ply,
            self.enqueue_book_extend_ply,
            "peta opponent book extend ply",
            auto,
            non_negative=True,
        )
        if book_extend_ply is None:
            return False
        eval_limit = self._get_step2_int_token(
            self.peta_opponent_eval_limit,
            self.eval_limit,
            "peta opponent eval_limit",
            auto,
            non_negative=True,
        )
        if eval_limit is None:
            return False
        default_command = self._build_default_settings_command(auto)
        if default_command is None:
            return False
        if not auto and not self._begin_manual_action("manual_peta_opponent"):
            return False
        origin = "AUTO" if auto else "GUI"
        if not self.send_command(default_command, origin=origin):
            if not auto:
                self.busy_action = None
                self._update_buttons()
            return False
        if self.send_command(f"po {eval_diff} {max_step} {game_ply_limit} {book_extend_ply} {eval_limit}", origin=origin):
            return True
        if not auto:
            self.busy_action = None
            self._update_buttons()
        return False

    def _append_log(self, key: str, text: str) -> None:
        logs = self.log_widgets.get(key) or self.log_widgets.get("other", [])
        for log in logs:
            log.configure(state="normal")
            log.insert("end", text)
            self._trim_log(log)
            log.see("end")
            log.configure(state="disabled")

    def _trim_log(self, log: scrolledtext.ScrolledText) -> None:
        line_count = int(log.index("end-1c").split(".", 1)[0])
        if line_count <= LOG_TRIM_THRESHOLD:
            return

        delete_to_line = line_count - LOG_MAX_LINES + 1
        log.delete("1.0", f"{delete_to_line}.0")

    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def _update_buttons(self) -> None:
        running = self.is_running()
        command_state = "normal" if running and self.command_ready else "disabled"

        if not hasattr(self, "next_button"):
            return

        command_enabled = command_state == "normal"
        enqueue_pending = getattr(self, "enqueue_pending", False)
        manual_backup_pending = getattr(self, "manual_backup_pending", False)
        auto_enqueue_state = getattr(self, "auto_enqueue_state", AUTO_ENQUEUE_IDLE)
        command_busy = (
            self.busy_action is not None
            or enqueue_pending
            or self.peta_makebook_active
            or auto_enqueue_state != AUTO_ENQUEUE_IDLE
        )
        peta_book_busy = (
            self.peta_makebook_active
            or enqueue_pending
            or self.busy_action in {
                "manual_peta_shock",
                "manual_peta_shock_latest",
                "manual_peta_read",
                "auto_peta_shock",
                "manual_peta_next",
                "manual_peta_refutation",
                "manual_peta_rejoin",
                "manual_peta_unsolved",
                "manual_peta_opponent",
                "auto_enqueue",
            }
        )
        any_busy = command_busy
        enqueue_allowed_during_peta = self.busy_action in {"manual_peta_shock", "manual_peta_shock_latest", "manual_peta_read", "auto_peta_shock"}

        def configure_state(name: str, state: str) -> None:
            widget = getattr(self, name, None)
            if widget is not None:
                widget.configure(state=state)

        shock_running = self.busy_action == 'manual_peta_shock'
        latest_running = self.busy_action in {'manual_peta_shock_latest', 'auto_peta_shock'}
        self.peta_button.configure(text='cancel' if shock_running else ' peta_shock')
        self.peta_latest_button.configure(text='cancel' if latest_running else ' peta_shock_latest')
        configure_state("peta_button", "normal" if command_enabled and (
            (shock_running and not self.peta_shock_cancel_pending) or (not shock_running and not any_busy)) else "disabled")
        configure_state("peta_latest_button", "normal" if command_enabled and (
            (latest_running and not self.peta_shock_cancel_pending) or (not latest_running and not any_busy)) else "disabled")
        configure_state("peta_read_button", "normal" if command_enabled and not any_busy else "disabled")
        next_running = self.busy_action == "manual_peta_next" or (
            auto_enqueue_state == AUTO_ENQUEUE_NEXT and self.auto_current_step2 == AUTO_STEP2_PETA_NEXT)
        self.next_button.configure(text="cancel" if next_running else " peta next")
        configure_state("next_button", "normal" if command_enabled and (
            (next_running and not self.peta_next_cancel_pending) or (not next_running and not peta_book_busy)) else "disabled")
        configure_state("refutation_button", "normal" if command_enabled and not peta_book_busy else "disabled")
        configure_state("rejoin_button", "normal" if command_enabled and not peta_book_busy else "disabled")
        unsolved_running = self.busy_action == "manual_peta_unsolved" or (
            auto_enqueue_state == AUTO_ENQUEUE_NEXT and self.auto_current_step2 == AUTO_STEP2_PETA_UNSOLVED)
        self.unsolved_button.configure(text="cancel" if unsolved_running else " peta unsolved")
        configure_state("unsolved_button", "normal" if command_enabled and (
            (unsolved_running and not self.peta_unsolved_cancel_pending) or
            (not unsolved_running and not peta_book_busy)) else "disabled")
        configure_state("opponent_button", "normal" if command_enabled and not peta_book_busy else "disabled")
        configure_state(
            "enqueue_button",
            (
                "normal"
                if command_enabled
                and not enqueue_pending
                and (self.busy_action is None or enqueue_allowed_during_peta)
                and auto_enqueue_state == AUTO_ENQUEUE_IDLE
                else "disabled"
            ),
        )
        configure_state("auto_check", "normal" if command_enabled and not command_busy else "disabled")
        self.write_button.configure(text="cancel" if manual_backup_pending else "DB手動保存")
        configure_state("write_button", "normal" if command_enabled and (
            not manual_backup_pending or not getattr(self, 'manual_backup_cancel_pending', False)) else "disabled")


def main() -> int:
    parser = argparse.ArgumentParser(description="BookMiner GUI")
    parser.add_argument("--shogidb", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--cpp",
        "--bookminer-cpp",
        action="store_true",
        help="force BookMinerCpp.exe instead of BookMiner.py",
    )
    args = parser.parse_args()
    try:
        cpp_executable, explicitly_configured = configured_bookminer_cpp_path(BASE_DIR, BOOK_MINER_SETTINGS_PATH)
    except (OSError, ValueError) as exc:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("設定エラー", f"BookMiner の設定を読み込めません: {exc}")
        root.destroy()
        return 1
    use_cpp = args.cpp or explicitly_configured or cpp_executable.is_file()

    root = tk.Tk()
    root.title("BookMiner GUI with BookMiner C++" if use_cpp else "BookMiner GUI with BookMiner Python")
    root.minsize(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)
    root.columnconfigure(0, weight=1)
    root.rowconfigure(0, weight=1)

    gui = BookMinerGui(root, enable_shogidb=args.shogidb, use_cpp=use_cpp, cpp_executable=cpp_executable)
    configure_initial_window_size(root)

    def on_close() -> None:
        if not messagebox.askyesno(
            "終了確認",
            "BookMinerを終了させます。\n"
            "DBを保存するには [DB手動保存] ボタンを押してから終了させてください。\n"
            "本当に終了させますか？",
        ):
            return

        gui.save_gui_settings()
        if gui.is_running():
            if gui.process is not None:
                gui.process.terminate()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
