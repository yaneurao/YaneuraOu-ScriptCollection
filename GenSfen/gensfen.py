import time
import argparse
import math
import os
import json5
import traceback
import random
import threading
import subprocess
import sys
from pathlib import Path
from tqdm import tqdm
import cshogi

from threading import Thread

COMMON_LIB_DIR = Path(__file__).resolve().parents[1] / "CommonLib"
sys.path.insert(0, str(COMMON_LIB_DIR))

import YaneShogiLib
from YaneShogiLib import *

# 進捗バーを一時的に消してからログを出し、重ならないようにする。
YaneShogiLib.log_output_context = tqdm.external_write_mode
from YaneuraOuBookLib import (YBB_HEADER_STRUCT, YBB_INDEX_STRUCT, YBB_MAGIC,
                              YBB_KNOWN_FLAGS, YBB_FLAG_MOVE_DEPTH, YBB_MOVE_STRUCT,
                              YBB_MOVE_DEPTH_STRUCT, board_from_packed_sfen)

# ============================================================
#                             定数
# ============================================================

# このスクリプトのバージョン
SCRIPT_VERSION             = "V0.04"

# 設定ファイル
SETTING_JSON_PATH          = "settings/gensfen-settings.json5"
SETTING_SAMPLE_JSON_PATH   = "settings/gensfen-settings-sample.json5"
STARTPOS_SFENS_SAMPLE_PATH = "settings/startpos-sfens-sample.txt"

# プログレスバーのフォーマット
BAR_FORMAT = "{desc:<15}: {percentage:3.0f}%|{bar:40}| {n_fmt}/{total_fmt}"


def engine_position_with_moves(start_position: str) -> str:
    """開始局面の手順を保持し、USI着手列を追記できる形にする。"""
    tokens = start_position.split()
    if tokens[0] not in ("startpos", "sfen"):
        tokens.insert(0, "sfen")
    if "moves" not in tokens:
        tokens.append("moves")
    return " ".join(tokens)


def repetition_game_result(board) -> int | None:
    """成立した千日手の結果を返す。0:引分、1:先手勝ち、2:後手勝ち。"""
    # 教師生成では同一局面が2回現れた時点で千日手扱いにする仕様。
    repetition = board.is_draw()
    if repetition == cshogi.REPETITION_DRAW:
        return 0
    if repetition == cshogi.REPETITION_WIN:
        return board.turn + 1
    if repetition == cshogi.REPETITION_LOSE:
        return (board.turn ^ 1) + 1
    return None

# ============================================================

class YbbStartPositions:
    """YBBをバイト列のまま保持し、取り出す局面だけSFENに変換する。"""
    def __init__(self, path):
        path = Path(path)
        with path.open("rb") as source:
            stat = os.fstat(source.fileno())
            if stat.st_size < YBB_HEADER_STRUCT.size:
                raise ValueError(f"broken ybb header: {path}")
            self.data = bytearray(stat.st_size)
            view = memoryview(self.data)
            try:
                with tqdm(total=stat.st_size, desc="Read Sfens", unit="B", unit_scale=True,
                          dynamic_ncols=True) as progress:
                    offset = 0
                    while offset < stat.st_size:
                        count = source.readinto(view[offset:min(offset + 8 * 1024 * 1024, stat.st_size)])
                        if not count:
                            raise ValueError(f"YBB was truncated while reading: {path}")
                        offset += count
                        progress.update(count)
                if source.read(1) or os.fstat(source.fileno()).st_mtime_ns != stat.st_mtime_ns:
                    raise ValueError(f"YBB changed while reading: {path}")
            finally:
                view.release()
        magic, self.count, flags = YBB_HEADER_STRUCT.unpack_from(self.data)
        if magic != YBB_MAGIC or flags & ~YBB_KNOWN_FLAGS:
            raise ValueError(f"invalid ybb header: {path}")
        self.moves_base = YBB_HEADER_STRUCT.size + self.count * YBB_INDEX_STRUCT.size
        if self.moves_base > len(self.data):
            raise ValueError(f"broken ybb index area: {path}")
        self.move_size = (YBB_MOVE_DEPTH_STRUCT if flags & YBB_FLAG_MOVE_DEPTH else YBB_MOVE_STRUCT).size
        self.reset()

    def reset(self):
        self.remaining = self.count
        # Feistel置換とcycle walkingで、追加の巨大な配列を使わず重複なく巡回する。
        self.half_bits = max(1, ((max(1, self.count) - 1).bit_length() + 1) // 2)
        self.mask = (1 << self.half_bits) - 1
        self.keys = [random.getrandbits(64) for _ in range(4)]

    def __len__(self):
        return self.remaining

    def position(self, index):
        offset = YBB_HEADER_STRUCT.size + index * YBB_INDEX_STRUCT.size
        packed, move_offset, ply, move_count = YBB_INDEX_STRUCT.unpack_from(self.data, offset)
        if move_offset + move_count * self.move_size > len(self.data) - self.moves_base:
            raise ValueError(f"YBB moves offset is out of range at record {index}")
        board = board_from_packed_sfen(packed)
        board.move_number = max(1, ply)
        return board.sfen()

    def __iter__(self):
        return (self.position(index) for index in range(self.count))

    def pop(self):
        if not self.remaining:
            raise IndexError("pop from empty YBB start positions")
        value = self.count - self.remaining
        self.remaining -= 1
        while True:
            left, right = value >> self.half_bits, value & self.mask
            for key in self.keys:
                left, right = right, (left ^ (((right ^ key) * 0x9e3779b97f4a7c15) >> 17)) & self.mask
            value = (left << self.half_bits) | right
            if value < self.count:
                return self.position(value)


class PositionLimitedWriter:
    """Serialize the limit check with saving a complete game."""
    def __init__(self, writer, limit, loop_count=1, writer_factory=None):
        self.writer = writer
        self.loop_count = loop_count
        self.writer_factory = writer_factory
        self.completed = 0
        self.error = None
        self.limit = limit
        self.reached = threading.Event()
        self.lock = threading.Lock()
        self.started_at = time.monotonic()
        self.writer.report_progress = False

    @property
    def position_num(self):
        return self.writer.position_num

    def write_game(self, game):
        with self.lock:
            if self.reached.is_set():
                return
            try:
                self.writer.write_game(game)
                if self.position_num >= self.limit:
                    self.completed += 1
                    print_log(f"Position target reached: file {self.completed}/{self.loop_count}, positions = {self.position_num}")
                    if self.completed == self.loop_count:
                        self.reached.set()
                    else:
                        self.writer.close()
                        self.writer = self.writer_factory()
                        self.started_at = time.monotonic()
                        self.writer.report_progress = False
            except Exception as exc:
                self.error = exc
                self.reached.set()
                raise

    def eta_suffix(self):
        elapsed = time.monotonic() - self.started_at
        remaining = max(0, self.limit - self.position_num)
        if remaining == 0:
            return ", ETA = 00:00:00"
        if self.position_num <= 0 or elapsed <= 0:
            return ", ETA = unknown"
        seconds = math.ceil(remaining * elapsed / self.position_num)
        hours, seconds = divmod(seconds, 3600)
        minutes, seconds = divmod(seconds, 60)
        return f", ETA = {hours:02d}:{minutes:02d}:{seconds:02d}"

    def close(self):
        self.writer.close()


# 全対局スレッドが共通で(同じものを参照で)持っている構造体
class SharedState:
    def __init__(self, settings, positions=None, loop_count=1):
        # コンストラクタで渡された設定
        self.settings = settings

        # 最大手数(これを超えると引き分けになる)
        self.max_game_ply = settings["MAX_GAME_PLY"]

        # 教師生成の1局面あたりの探索ノード数
        self.nodes = settings["NODES"]

        # 出力形式
        #   pack  : 従来形式。../teacher/convert_teacher.pyでHCPEへ変換する。
        #   hcpe3 : MultiPVから疑似訪問回数を作り、HCPE3を直接出力する。
        self.output_format = str(settings.get("OUTPUT_FORMAT", "pack")).lower()
        if self.output_format not in ["pack", "hcpe3"]:
            raise Exception(f"Unknown OUTPUT_FORMAT: {self.output_format}")

        # HCPE3出力用設定
        self.multipv = max(1, int(settings.get("MULTIPV", 1)))
        if self.output_format == "pack":
            self.multipv = 1
        self.hcpe3_visits_sum = max(1, int(settings.get("HCPE3_VISITS_SUM", 65535)))
        self.hcpe3_visit_smoothing = settings.get("HCPE3_VISIT_SMOOTHING", False)
        self.hcpe3_temperature = float(settings.get("HCPE3_TEMPERATURE", 100.0))
        self.hcpe3_mate_score = int(settings.get("HCPE3_MATE_SCORE", VALUE_MATE))
        self.hcpe3_policy_nodes = max(0, int(settings.get("HCPE3_POLICY_NODES", 0)))
        self.hcpe3_policy_multipv = max(1, int(settings.get("HCPE3_POLICY_MULTIPV", self.multipv)))
        self.hcpe3_resign_eval = settings.get("HCPE3_RESIGN_EVAL", None)
        if self.hcpe3_resign_eval is not None:
            self.hcpe3_resign_eval = int(self.hcpe3_resign_eval)

        # 教師保存用。ファイルの切り替え時にも既存ファイルを上書きしない。
        run_timestamp = make_time_stamp()
        part_number = 0
        def create_writer():
            nonlocal part_number
            part_number += 1
            name_options = dict(positions=positions, part=part_number, timestamp=run_timestamp)
            if self.output_format == "hcpe3":
                writer = Hcpe3Writer(self.nodes, **name_options)
                print_log(f"output hcpe3 file : {writer.get_hcpe3_filename()}")
            else:
                writer = KifWriter(self.nodes, **name_options)
                print_log(f"output pack file : {writer.get_kif_filename()}")
            return writer

        self.teacher_writer = create_writer()
        if positions is not None:
            self.teacher_writer = PositionLimitedWriter(self.teacher_writer, positions, loop_count, create_writer)
        self.kif_writer = self.teacher_writer
        
        # # 対局開始局面(互角局面集から読み込む)
        # self.root_sfens : list[Sfen] = self.read_start_sfens(settings["START_SFENS_PATH"])

        # エンジン設定
        self.engine_settings = settings["ENGINE_SETTING"]

        # 対局開始局面の集合
        self.startpos_sfens : list[str] = []
        self.startpos_lock = Lock()

        # pauseの設定
        # これがTrueだと生成を一時的にpauseする。
        self.pause_event = threading.Event()
        self.pause_event.set()

    def read_startpos_sfens(self)->list[str]:
        # 対局開始局面を読み込む。

        file_path = self.settings["START_SFENS_PATH"]

        # 対局開始局面の読み込み
        print_log(f"\nloading startpos sfens, PATH = {file_path}")

        if not Path(file_path).exists():
            raise FileNotFoundError(
                f"{file_path} not found. Copy {STARTPOS_SFENS_SAMPLE_PATH} "
                f"to settings/startpos-sfens.txt, then edit it for your environment."
            )

        startpos_sfens = []

        if Path(file_path).suffix.lower() == '.ybb':
            startpos_sfens = YbbStartPositions(file_path)
            print_log(f"..loaded {len(startpos_sfens):,} startpos sfens (YBB in memory).")
            if not startpos_sfens:
                raise Exception("No startpos sfens loaded.")
            return startpos_sfens
        else:
            file_size = os.path.getsize(file_path)
            # tell()で進捗を出力するためバイナリで開く。
            with open(file_path, "rb") as fb:
                with tqdm(total=file_size, unit='B', unit_scale=True, desc="Read Sfens",
                          dynamic_ncols=True) as pbar:
                    for raw_line in fb:
                        pos = fb.tell()
                        pbar.update(pos - pbar.n)

                        line = raw_line.decode("utf-8-sig").strip()
                        if line and not line.startswith(("#", "//")):
                            startpos_sfens.append(line)

        print_log("\n..random shuffling")
        random.shuffle(startpos_sfens)

        print_log(f"..loaded {len(startpos_sfens)} startpos sfens.")
        if not startpos_sfens:
            raise Exception("No startpos sfens loaded.")

        return startpos_sfens


    def get_next_startpos_sfen(self) -> str:
        """
        次の対局開始局面を取得する。
        position文字列が返る。
        """

        with self.startpos_lock:
            if not self.startpos_sfens:
                if isinstance(self.startpos_sfens, YbbStartPositions):
                    self.startpos_sfens.reset()
                else:
                    self.startpos_sfens = self.read_startpos_sfens()

            # ひとつpopして返す。
            sfen = self.startpos_sfens.pop()

            return sfen


class EngineSettings:
    '''探索スレッド固有の設定を集めた構造体'''

    def __init__(self):

        # エンジンのpath
        self.engine_path : str = ""

        # エンジンの表示名
        self.engine_name : str = ""

        # エンジンが開始できる状態になったのか？
        self.readyok : bool = False

        # スレッドid
        self.thread_id : int = 0


class ShogiMatch:
    """
    1対局分のエンジン同士の対局を管理するクラス。
    """
    def __init__(self, engine1:EngineSettings, engine2:EngineSettings, shared:"SharedState"):

        self.engine_settings = [engine1, engine2]
        self.shared  = shared
        self.quit = False
        self.progress_state = "starting"
        self.completed_searches = 0
        self.stop_event = threading.Event()
        self.engines = []
        self.open_engines()

        # 対局スレッド
        self.match_thread = None

    def close_engines(self):
        for engine in self.engines:
            engine.close()
        self.engines = []

    def open_engines(self):
        try:
            for settings in self.engine_settings:
                engine = Engine(settings.engine_path, settings.thread_id)
                self.engines.append(engine)
                initial_multipv = 1 if self.shared.hcpe3_policy_nodes > 0 else self.shared.multipv
                self.set_engine_multipv(engine, initial_multipv)
                engine.isready()
        except BaseException:
            self.close_engines()
            raise

    def start(self):
        """対局スレッドを開始させる"""

        self.match_thread = Thread(target=self.thread_worker)
        self.match_thread.start()

    def set_engine_multipv(self, engine:Engine, multipv:int):
        """必要なときだけエンジンのMultiPVを切り替える。"""
        if getattr(engine, "gensfen_multipv", None) == multipv:
            return
        engine.send_usi(f"setoption name MultiPV value {multipv}")
        engine.gensfen_multipv = multipv

    def thread_worker(self):
        """対局スレッドのメインループ"""

        # 対局開始
        # print_log(f"Game start between {self.engine_settings[0].engine_name} and {self.engine_settings[1].engine_name}")

        try:
            while not self.quit:
                # 対局処理1回分。
                try:
                    self.progress_state = "game"
                    kif = self.start_game()
                except EngineConnectionError as e:
                    if self.quit:
                        break
                    print_log(f"Worker {self.engine_settings[0].thread_id} stopped: engine disconnected; "
                              f"unfinished game discarded (no restart): {e}")
                    break
                self.progress_state = "saving"
                self.shared.teacher_writer.write_game(kif)

        except Exception as e:
            # quitするときの例外ではないならそれを出力する。
            if not self.quit:
                print_log(f"Worker {self.engine_settings[0].thread_id} stopped: "
                          f"{type(e).__name__}: {e}\n{traceback.format_exc()}")
        finally:
            self.progress_state = "stopped"
            self.close_engines()

        # print_log(f"Game end between {self.engine1.engine_name} and {self.engine2.engine_name}")

    def start_game(self):
        """
        1対局を開始させる
        """
        if self.shared.output_format == "hcpe3":
            return self.start_game_hcpe3()

        # 対局棋譜の保存用
        game_data = GameDataEncoder()

        # 対局開始局面を取得
        try:
            # BookMiner's comma-separated options are not part of the USI position.
            self.progress_state = "start-position"
            startpos_sfen = self.shared.get_next_startpos_sfen().split(",", 1)[0].strip()
            game_data.set_startsfen(startpos_sfen)
            board = game_data.board
            engine_position = engine_position_with_moves(startpos_sfen)

        except Exception as e:
            raise ValueError("Failed to load or parse a start position") from e

        # 対局前の初期化
        for engine in self.engines:
            engine.send_usi('usinewgame')

        while True:

            # pauseの処理(手抜き)
            self.shared.pause_event.wait()

            repetition_result = repetition_game_result(board)
            if repetition_result is not None:
                game_data.write_game_result(repetition_result)
                game_data.write_uint8(1 if repetition_result == 0 else 0)
                break

            if board.move_number > self.shared.max_game_ply:
                game_data.write_game_result(0)
                game_data.write_uint8(2) # 終局理由: draw by max moves
                break

            engine = self.engines[board.turn]  # 手番側のエンジンを取得
            self.progress_state = "searching"
            usi_move, eval_int = engine.go(engine_position, self.shared.nodes)
            self.completed_searches = getattr(self, "completed_searches", 0) + 1
            self.progress_state = "game"

            if usi_move == "resign" or (usi_move in ("none", "0000") and board.is_game_over()):
                # 投了または合法手がない局面
                winner = board.turn ^ 1  # 非手番側の勝ち black=0, white=1
                game_data.write_game_result(winner + 1)
                game_data.write_uint8(0) # 終局理由: resign
                break

            if usi_move == "win":
                # 入玉宣言勝ち
                winner = board.turn  # 手番側の勝ち black=0, white=1
                game_data.write_game_result(winner + 1)
                game_data.write_uint8(10) # 終局理由: win by csa_rule24
                break

            # 不正な応答を勝敗や教師指し手として保存しない。
            try:
                move = board.move_from_usi(usi_move)
            except Exception as exc:
                raise ValueError(f"Invalid bestmove: {usi_move} ({engine_position})") from exc
            if not move or not board.is_legal(move):
                raise ValueError(f"Illegal bestmove: {usi_move} ({engine_position})")
            move &= 0xffff

            # 棋譜データに追加
            game_data.write_uint16(move)
            game_data.write_eval(eval_int)

            # エンジンの指し手で局面を進める
            board.push_usi(usi_move)
            engine_position += f" {usi_move}"

            if self.quit:
                raise Exception("quit requested")

        return game_data

    def hcpe3_result_from_winner(self, winner:int)->int:
        if winner == cshogi.BLACK:
            return HCPE3_BLACK_WIN
        if winner == cshogi.WHITE:
            return HCPE3_WHITE_WIN
        return HCPE3_DRAW

    def make_hcpe3_candidate_visits(
        self,
        board,
        selected_move:int,
        selected_eval:int,
        multipv_candidates:list[tuple[Move, Eval]],
        max_candidates:int,
    )->tuple[int, list[tuple[int, int]]]:
        """
        USI MultiPV候補をHCPE3のMoveVisitsへ変換する。
        """
        candidates : list[tuple[int, int]] = []
        seen_moves = set()

        for usi_move, score in multipv_candidates:
            try:
                move = board.move_from_usi(usi_move)
            except Exception:
                continue

            if move in seen_moves or not board.is_legal(move):
                continue

            seen_moves.add(move)
            candidates.append((move, score))

        if selected_move not in seen_moves:
            candidates.insert(0, (selected_move, selected_eval))
            seen_moves.add(selected_move)

        if len(candidates) > max_candidates:
            truncated = candidates[:max_candidates]
            if selected_move not in [move for move, _score in truncated]:
                selected_candidate = next(
                    ((move, score) for move, score in candidates if move == selected_move),
                    (selected_move, selected_eval),
                )
                truncated = truncated[:max_candidates - 1] + [selected_candidate]
            candidates = truncated

        candidates = [
            (move, selected_eval if move == selected_move else min(score, selected_eval - 1))
            for move, score in candidates
        ]

        scores = [score for _move, score in candidates]
        visits = visits_from_scores(
            scores, self.shared.hcpe3_visits_sum, self.shared.hcpe3_temperature,
            smoothing=self.shared.hcpe3_visit_smoothing,
        )
        candidate_visits = [(move & 0xffff, visit) for (move, _score), visit in zip(candidates, visits)]

        return selected_eval, candidate_visits

    def start_game_hcpe3(self) -> Hcpe3GameData:
        """
        1対局を開始させ、HCPE3 1局分のデータを返す。
        """

        game_data = Hcpe3GameData()

        try:
            # Strip BookMiner options before both board decoding and engine commands.
            self.progress_state = "start-position"
            startpos_sfen = self.shared.get_next_startpos_sfen().split(",", 1)[0].strip()
            board = board_from_position_string(startpos_sfen)
            game_data = Hcpe3GameData(board_to_hcp_bytes(board))
            engine_position = engine_position_with_moves(startpos_sfen)

        except Exception as e:
            raise ValueError("Failed to load or parse a start position") from e

        for engine in self.engines:
            engine.send_usi('usinewgame')

        while True:

            self.shared.pause_event.wait()

            repetition_result = repetition_game_result(board)
            if repetition_result is not None:
                reason = HCPE3_RESULT_REPETITION if repetition_result == 0 else 0
                game_data.set_result(repetition_result, reason)
                break

            if board.move_number > self.shared.max_game_ply:
                game_data.set_result(HCPE3_DRAW, HCPE3_RESULT_MAX_MOVES)
                break

            engine = self.engines[board.turn]
            self.progress_state = "searching"
            if self.shared.hcpe3_policy_nodes > 0:
                self.set_engine_multipv(engine, self.shared.hcpe3_policy_multipv)
                _policy_move, _policy_eval, multipv_candidates = engine.go_multipv(
                    engine_position,
                    self.shared.hcpe3_policy_nodes,
                    self.shared.hcpe3_mate_score,
                )
                max_candidates = self.shared.hcpe3_policy_multipv
                self.set_engine_multipv(engine, 1)
                usi_move, eval_int, _ = engine.go_multipv(
                    engine_position,
                    self.shared.nodes,
                    self.shared.hcpe3_mate_score,
                )
            else:
                usi_move, eval_int, multipv_candidates = engine.go_multipv(
                    engine_position,
                    self.shared.nodes,
                    self.shared.hcpe3_mate_score,
                )
                max_candidates = self.shared.multipv

            self.completed_searches = getattr(self, "completed_searches", 0) + 1
            self.progress_state = "game"
            if usi_move == "resign" or (usi_move in ("none", "0000") and board.is_game_over()):
                winner = board.turn ^ 1
                game_data.set_result(self.hcpe3_result_from_winner(winner))
                break

            if usi_move == "win":
                winner = board.turn
                game_data.set_result(self.hcpe3_result_from_winner(winner), HCPE3_RESULT_NYUGYOKU)
                break

            try:
                selected_move = board.move_from_usi(usi_move)
            except Exception as exc:
                raise ValueError(f"Invalid bestmove: {usi_move} ({engine_position})") from exc
            if not selected_move or not board.is_legal(selected_move):
                raise ValueError(f"Illegal bestmove: {usi_move} ({engine_position})")

            selected_eval, candidate_visits = self.make_hcpe3_candidate_visits(
                board,
                selected_move,
                eval_int,
                multipv_candidates,
                max_candidates,
            )
            game_data.add_record(selected_move & 0xffff, selected_eval, candidate_visits)

            mover = board.turn
            board.push_usi(usi_move)
            engine_position += f" {usi_move}"

            if self.shared.hcpe3_resign_eval is not None and selected_eval <= -abs(self.shared.hcpe3_resign_eval):
                winner = mover ^ 1
                game_data.set_result(self.hcpe3_result_from_winner(winner))
                break

            if self.quit:
                raise Exception("quit requested")

        return game_data


    def join(self):
        """対局スレッドの終了を待つ"""

        self.quit = True
        self.stop_event.set()
        if self.match_thread and self.match_thread.ident is not None:
            self.match_thread.join()
            self.match_thread = None

class GameMatcher:
    """
    GameMatchを並列対局数分だけ起動して対局を開始させる。
    """
    def __init__(self, shared:"SharedState"):

        engine_settings = shared.engine_settings
        engine_threads = []
        thread_id = 0

        max_instance = sum(engine_setting["multi"] for engine_setting in engine_settings)
        pbar = tqdm(total=max_instance, desc=f"{'Launching':<12}", ncols=80, bar_format=BAR_FORMAT)

        for engine_setting in engine_settings:
            threads = []

            # {
            #     "path":"D:/doc/VSCodeProject/YaneuraOu/ShogiBookMiner2025/engines/suisho10/YO860kai_AVX2.exe",
            #     "name":"suisho10",
            #     "multi":32 // 32個起動する。
            # },

            for _ in range(engine_setting["multi"]):
                t = EngineSettings()
                t.engine_path  = engine_setting["path"] 
                t.engine_name  = engine_setting["name"]
                t.thread_id = thread_id
                thread_id += 1
                threads.append(t)

                # print_log(f"engine {len(threads)} : name = {t.engine_name}, path = {t.engine_path} , thread_id = {t.thread_id}")
                pbar.update()

            engine_threads.extend(threads)

        pbar.close()

        # 対局情報を格納
        self.shared         = shared
        self.engine_threads = engine_threads

        self.shogi_matches = []

    def start_games(self):
        """すべての並列対局を開始させる"""

        shared = self.shared
        if shared.output_format == "hcpe3" and shared.hcpe3_policy_nodes > 0:
            print_log(
                "Start GenSfen, "
                f"OUTPUT_FORMAT = {shared.output_format}, "
                f"NODES = {shared.nodes}, "
                "BEST_MULTIPV = 1, "
                f"HCPE3_POLICY_NODES = {shared.hcpe3_policy_nodes}, "
                f"HCPE3_POLICY_MULTIPV = {shared.hcpe3_policy_multipv}, "
                f"MAX_GAME_PLY = {shared.max_game_ply}"
            )
        else:
            print_log(
                "Start GenSfen, "
                f"OUTPUT_FORMAT = {shared.output_format}, "
                f"NODES = {shared.nodes}, "
                f"MULTIPV = {shared.multipv}, "
                f"MAX_GAME_PLY = {shared.max_game_ply}"
            )

        # 並列対局数
        num = len(self.engine_threads)

        shogi_matches = self.shogi_matches

        max_instances = len(self.engine_threads)
        with tqdm(total=max_instances, desc=f"{'Game Match':<12}", ncols=80, bar_format=BAR_FORMAT,
                  position=0) as pbar:

            for i, t in enumerate(self.engine_threads, 1):
                if isinstance(shared.teacher_writer, PositionLimitedWriter) and shared.teacher_writer.reached.is_set():
                    break
                # print_log(f"game match No. {i}, {t.engine_path} is starting..")

                # 同じエンジンインスタンス同士で対局させる。
                shogi_match = ShogiMatch(t,t,self.shared)
                shogi_matches.append(shogi_match)

                # ここで小さなsleepがないとネットワーク越しだと、その初期化に時間がかかり、
                # networkがtime outになる可能性がある。
                # time.sleep(0.3)
                # → ShogiMatchで`readyok`待ってるから大丈夫か…。

                pbar.update()

        self.shogi_matches = shogi_matches
        for shogi_match in shogi_matches:
            shogi_match.start()

        print_log("\nAll shogi games have started. Please wait.")

    def update_generation_progress(self, bar, previous_file):
        """ファイル単位の保存済み局面数と対局中の状態をバーに反映する。"""
        writer = self.shared.teacher_writer
        with writer.lock:
            file_number = min(writer.completed + 1, writer.loop_count)
            positions = writer.position_num
        if previous_file != file_number:
            bar.reset(total=writer.limit)
        bar.set_description_str(f"Generate {file_number}/{writer.loop_count}", refresh=False)
        bar.update(max(0, positions - bar.n))
        bar.refresh()
        return file_number

    def monitor_generation(self, stop_event, bar):
        previous_file = None
        while True:
            previous_file = self.update_generation_progress(bar, previous_file)
            if stop_event.wait(1):
                self.update_generation_progress(bar, previous_file)
                break

    def wait_all_threads(self):
        """すべての対局スレッドの終了を待つ。"""

        print_log("\nWaiting for all threads to finish...")

        with tqdm(total=len(self.shogi_matches), desc=f"{'Join':<12}", ncols=80, bar_format=BAR_FORMAT) as pbar:
            for shogi_match in self.shogi_matches:
                shogi_match.join()
                pbar.update()

        print()

    def stop_all_threads(self):
        """Stop unfinished games without waiting for their searches to complete."""
        self.shared.pause_event.set()
        for match in self.shogi_matches:
            match.quit = True
            match.stop_event.set()
        engines = [engine for match in self.shogi_matches for engine in list(match.engines)]
        # 全エンジンに先に停止を伝える。1台ずつ終了待ちすると台数分だけ待ち時間が増える。
        for engine in engines:
            try:
                engine.send_usi("stop")
                engine.send_usi("quit")
            except (OSError, ValueError):
                pass
        deadline = time.monotonic() + 5
        for engine in engines:
            try:
                engine.engine.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                try:
                    engine.engine.kill()
                except OSError:
                    pass
        for engine in engines:
            engine.engine.wait()
        self.wait_all_threads()
        for match in self.shogi_matches:
            if match.engines:
                match.close_engines()


# ============================================================
#                             main
# ============================================================

def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Generate shogi teacher data.")
    parser.add_argument("--positions", type=int,
                        help="Target positions (per engine for search_psv; whole games for pack/hcpe3).")
    parser.add_argument("--loop", type=int, help="Number of separate position-limited files to generate.")
    parser.add_argument("--output-format", choices=("pack", "hcpe3", "search_psv"),
                        help="Override OUTPUT_FORMAT in the settings file.")
    parser.add_argument("--search_psv", action="store_true", help="Generate search-tree PSV files.")
    parser.add_argument("--nodes", type=int, help="Override NODES (or SEARCH_PSV_NODES in search_psv mode).")
    parser.add_argument("--multipv", type=int, help="Override MULTIPV in the settings file.")
    args = parser.parse_args(argv)
    for name in ("positions", "nodes", "multipv", "loop"):
        value = getattr(args, name)
        if value is not None and value <= 0:
            parser.error(f"--{name} must be a positive integer")
    if args.loop is not None and args.positions is None:
        parser.error("--loop requires --positions")
    if args.search_psv and args.output_format not in (None, "search_psv"):
        parser.error("--search_psv conflicts with --output-format")
    return args


def user_input(argv=None):
    """
    ユーザーからの入力受付。
    """

    args = parse_args(argv)
    # ログ記録を自動的に開始する。
    enable_print_log()

    print_log(f"GenSfen Script, Version = {SCRIPT_VERSION}")
    print_log(f"Loading setting JSON, SETTING_JSON_PATH = {SETTING_JSON_PATH}")

    # 設定ファイルの読み込み
    if not Path(SETTING_JSON_PATH).exists():
        raise FileNotFoundError(
            f"{SETTING_JSON_PATH} not found. Copy {SETTING_SAMPLE_JSON_PATH} "
            f"to {SETTING_JSON_PATH}, then edit it for your environment."
        )
    with open(SETTING_JSON_PATH, "r", encoding="utf-8") as f:
        settings = json5.load(f)

    if args.search_psv or args.output_format is not None:
        settings["OUTPUT_FORMAT"] = "search_psv" if args.search_psv else args.output_format
        print_log(f"Command-line override: OUTPUT_FORMAT = {settings['OUTPUT_FORMAT']}")
    sampling = str(settings.get("OUTPUT_FORMAT", "pack")).lower() == "search_psv"
    if args.nodes is not None:
        node_key = "SEARCH_PSV_NODES" if sampling else "NODES"
        settings[node_key] = args.nodes
        print_log(f"Command-line override: {node_key} = {args.nodes}")
    if args.multipv is not None:
        settings["MULTIPV"] = args.multipv
        print_log(f"Command-line override: MULTIPV = {args.multipv}")

    # エンジンを起動する前に開始局面ファイルを確認する。
    start_path = Path(settings["START_SFENS_PATH"])
    try:
        with start_path.open("rb"):
            pass
    except OSError as exc:
        raise OSError(f"Cannot open start positions file: {start_path}: {exc}") from exc
    print_log(f"Start positions file found: {start_path.resolve()}")

    if sampling:
        if args.multipv is not None:
            raise ValueError("--multipv is not supported in search_psv mode")
        from search_psv import SampleManager
        starts = SharedState.__new__(SharedState)
        starts.settings = settings
        starts.startpos_lock = Lock()
        starts.startpos_sfens = starts.read_startpos_sfens()
        SampleManager(settings, starts, args.positions, args.loop).run()
        return

    # これは全対局スレッドが同じものを指す。
    shared = SharedState(settings, args.positions, args.loop or 1)

    # 最初の対局が始まってから読み込むと、エンジンの起動状況表示と重なる。
    try:
        shared.startpos_sfens = shared.read_startpos_sfens()
    except BaseException:
        shared.teacher_writer.close()
        raise

    # 並列対局管理用
    matcher = GameMatcher(shared)

    if args.positions is not None:
        monitor_stop = threading.Event()
        monitor = None
        bar = None
        try:
            print_log(f"Automatic generation: target positions per file = {args.positions}, files = {args.loop or 1}")
            matcher.start_games()
            bar = tqdm(total=args.positions, desc=f"Generate 1/{args.loop or 1}", unit="pos",
                       unit_scale=True, dynamic_ncols=True, position=0, smoothing=0)
            monitor = Thread(target=matcher.monitor_generation, args=(monitor_stop, bar), daemon=True)
            monitor.start()
            while not shared.teacher_writer.reached.wait(0.2):
                if not any(m.match_thread and m.match_thread.is_alive() for m in matcher.shogi_matches):
                    raise RuntimeError("All game workers stopped before the position target was reached.")
            if shared.teacher_writer.error is not None:
                raise RuntimeError("Teacher file write failed") from shared.teacher_writer.error
        except KeyboardInterrupt:
            print_log("Interrupted; stopping generation.")
        finally:
            monitor_stop.set()
            if monitor is not None:
                monitor.join()
            if bar is not None:
                bar.close()
            try:
                matcher.stop_all_threads()
            finally:
                shared.teacher_writer.close()
        return

    while True:
        try:
            print_log("[Q]uit [G]ensfen [P]ause [H]elp> ", end='')
            inp = input().split()
            if not inp:
                continue
            i = inp[0].lower()

            if i == 'h':
                print_log("Help : ")
                print_log("  Q or ! : Quit")
                print_log("  G : GenSfen [nodes]")
                print_log("  P : Pause")

            elif i == 'g':
                # まだ対局が組まれていなければ開始する。
                if not matcher.shogi_matches:
                    matcher.start_games()

            elif i == 'q' or i == '!':
                # pause解除
                if not shared.pause_event.is_set():
                    shared.pause_event.set()     # resume にする
                    print_log("Resumed")

                # 終了時には自動セーブ
                print_log("quit")
                break

            elif i == 'p':
                if shared.pause_event.is_set():
                    shared.pause_event.clear()   # pause にする
                    print_log("Paused")
                else:
                    shared.pause_event.set()     # resume にする
                    print_log("Resumed")

        except KeyboardInterrupt:
            print_log("Interrupted; stopping generation.")
            matcher.stop_all_threads()
            break
        except EOFError:
            print_log("Input closed; stopping generation.")
            if not shared.pause_event.is_set():
                shared.pause_event.set()
            break
        except Exception as e:
            print_log(f"Exception :{type(e).__name__}{e}\n{traceback.format_exc()}")

    # 全スレッドの終了を待つ..
    try:
        matcher.wait_all_threads()
    except KeyboardInterrupt:
        print_log("Interrupted; stopping generation.")
        matcher.stop_all_threads()
    finally:
        shared.teacher_writer.close()


if __name__ == '__main__':
    # 設定、開始局面、エンジン、出力先の相対パスはGenSfenフォルダを基準にする。
    os.chdir(Path(__file__).resolve().parent)
    user_input()
