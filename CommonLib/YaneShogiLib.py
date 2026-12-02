import os
import random
import datetime
import math
from threading import Lock
import subprocess
from pathlib import Path
from contextlib import nullcontext

import numpy as np
from typing import Any

# ============================================================
#                         type alias
# ============================================================

# USIプロトコルのSFEN文字列。ただし先頭の"sfen "と末尾の手数は記されていないものとする。
Sfen = str

# USIプロトコルのposition文字列。
# USIのpositionコマンドの1行のうち"position "の文字を省いたもの。
# "startpos"とか"startpos moves ..."とか"sfen ..."みたいな文字列。
PositionStr = str

# 指し手文字列(USIプロトコルの形式)
Move  = str

# やねうら王形式の定跡DBファイルに書き出す時の指し手に対応する評価値
Eval  = int

# 無限大に相当する評価値
VALUE_INF                    =  1000000
# やねうら王のVALUE_MATE。pack出力ではscore mate Nをこの体系に写像する。
VALUE_MATE                   =    32000
VALUE_EVAL_CLAMP             =    30000
# その指し手の評価値が定まっていない時の定数(定跡として選択されないようにするために-INFみたいな値にしておく。-VALUE_INFは負けの指し手でそれよりはマシだろうから、9999にしておく。)
VALUE_NONE                   =   -99999

# 平手の開始局面
SFEN_START_PLY1              = "lnsgkgsnl/1r5b1/ppppppppp/9/9/9/PPPPPPPPP/1B5R1/LNSGKGSNL b - 1"

# ============================================================
#                    helper functions
# ============================================================

ENGINE_IO_LOG_MAX_LINES      = 4000
ENGINE_IO_LOG_DUMP_LIMIT     = 8

def mkdir(path:str):
    '''pathまでのフォルダを(なければすべて)作成する'''
    dirname = os.path.dirname(path)
    if dirname:
        os.makedirs(dirname, exist_ok=True)


# ログを書き出すかのフラグ
write_log : bool = False
# ログファイルのhandle
log_file : Any = None # _io.TextIOWrapper
# print_log() は複数の対局スレッドから呼ばれるので、コンソールとログファイルを
# まとめて保護する。タイムスタンプと本文を別々に print すると出力が混ざる。
_print_log_lock = Lock()
# tqdmを使うアプリはコンソール出力中に進捗表示を退避できる。
log_output_context = nullcontext

def print_log(*args:Any,end:str='\n'):
    ''' このスクリプト内で用いるprint関数。 '''
    log_message = make_time_stamp2() + ' '.join(map(str, args))
    with _print_log_lock:
        with log_output_context():
            print(log_message, end=end, flush=True)
        if write_log:
            log_file.write(log_message)
            log_file.write(end)
            log_file.flush()

def enable_print_log():
    '''print logを有効化する。'''        
    global log_file , write_log
    filename = f'log/log_{make_time_stamp()}.log'
    mkdir(filename)
    new_log_file = open(filename, 'a', encoding='utf-8')
    with _print_log_lock:
        old_log_file = log_file
        log_file = new_log_file
        write_log = True
        if old_log_file is not None:
            old_log_file.close()
    print_log(f"log file : {filename}")


def make_time_stamp()->str:
    '''現在時刻を文字列化したものを返す。ファイル名に付与するのに用いる。'''
    t_delta = datetime.timedelta(hours=9)
    JST = datetime.timezone(t_delta, 'JST')
    now = datetime.datetime.now(JST)
    d = now.strftime('%Y%m%d%H%M%S')
    return d

def make_time_stamp2()->str:
    '''現在時刻を文字列化したものを返す。ログに付与するのに用いる。'''
    t_delta = datetime.timedelta(hours=9)
    JST = datetime.timezone(t_delta, 'JST')
    now = datetime.datetime.now(JST)
    d = now.strftime('[%Y/%m/%d %H:%M:%S] ')
    return d


def trim_sfen(sfen:str)->Sfen:
    ''' "sfen"で開始される形式のsfen文字列(ただし先頭の"sfen"は含まず)に対して、末尾の手数を取り除いて返す。 '''
    s = sfen.split()

    # 先頭にsfenが含まれていたら除去
    if s[0] == 'sfen':
        del s[0]

    try:
        # 末尾が数字なのかテストする
        int(s[-1])
        del s[-1]
    except:
        # 数字が付与されてないんじゃ？
        pass

    return " ".join(s)


def trim_sfen_ply(sfen:str)->tuple[Sfen,int]:
    '''
    "sfen"で開始される形式のsfen文字列(ただし先頭の"sfen"は含まず)に対して、末尾の手数を取り除いて返す。
    
    末尾の手数を返す。手数がついていなければ、ply=0として返す。 
    '''
    s = sfen.split()

    # 先頭にsfenが含まれていたら除去
    if s[0] == 'sfen':
        del s[0]

    try:
        # 末尾が数字なのかテストする
        ply = int(s[-1])
        del s[-1]
    except:
        # 数字が付与されてないんじゃ？
        ply = 0

    return " ".join(s) , ply


def rand(r:int)->int:
    '''0からr-1までの整数乱数を返す。'''
    return random.randint(0,r-1)


# 180°反転させる時のマス目文字列
FLIP = {'1':'9','2':'8','3':'7','4':'6','5':'5','6':'4','7':'3','8':'2','9':'1',
        'a':'i','b':'h','c':'g','d':'f','e':'e','f':'d','g':'c','h':'b','i':'a'}

def flipped_move(move:Move)->Move:
    '''flipさせた指し手を返す'''
    if not len(move) in [4,5]:
        raise Exception(f"moveが4,5文字でない{move}")
    is_drop = move[1] == '*'
    if is_drop:
        return f"{move[0]}*{FLIP[move[2]]}{FLIP[move[3]]}{move[4:]}"
    return f"{FLIP[move[0]]}{FLIP[move[1]]}{FLIP[move[2]]}{FLIP[move[3]]}{move[4:]}"

def flipped_sfen(sfen:str)->Sfen:
    """
    与えられたsfen文字列をflipしたsfen文字列にする。
    例) "lnsgkgsnl/1r5b1/3pppppp/9/9/7P1/PPPPPPP1P/1B5R1/LNSGKGSNL w P2p"
　　　→ "lnsgkgsnl/1r5b1/p1ppppppp/1p7/9/9/PPPPPP3/1B5R1/LNSGKGSNL b 2Pp"
    """

    # 余分なものを除去
    sfen = trim_sfen(sfen)
    # 手数は含まれていない。手駒はなしなら"-"だから、常にあるはず。
    sfen_board, turn, hands= sfen.split()
    # 逆順にして大文字小文字を入れ替えるだけ。
    # ただし成り駒は'+'が駒名の前につく。逆順にしているので、'+b' になるべきところが 'b+'になってしまう。
    # そこで、逆順にしたあと、"b+"を"+b"に修正する。
    # 逆順にする前にやるとboard[i]を見てboard[i+1]とswapすると、次のループでまたそれがswapされてまずい。
    l = list(sfen_board[::-1].swapcase())
    for i in range(1, len(l)):
        if l[i] == '+':
            l[i], l[i - 1] = l[i - 1], l[i]
    sfen_board = ''.join(l)
    # 手駒は後ろから見ていき、最初に大文字になるところをmとして、そこで区切って入れ替えてswapcase
    # Finding the index 'm' from the end where the first uppercase letter appears
    m = next((i for i in range(len(hands) - 1, -1, -1) if hands[i].isupper()), -1)
    hands = (hands[m+1:] + hands[:m+1]).swapcase()
    # 手番は反転
    turn = 'w' if turn == 'b' else 'b'

    return f"{sfen_board} {turn} {hands}" 

def is_black_sfen(sfen:Sfen)->bool:
    """
    先手のsfen表記であるかを判定する。
    (sfen文字列はwが含まれていれば後手番。)
    """
    return 'w' not in sfen


def index_of(a:list[Any] | str, x:Any):
    ''' 配列 a から xを探し、何番目の要素であるかを返す。見つからなければ-1が返る。'''

    # try～exceptで書くと例外が発生しうるのでデバッガで追いかけるときに
    # 邪魔になる可能性がある。
    return a.index(x) if x in a else -1


def usi_mate_to_yaneuraou_eval(mate_ply_str:str, mate_score:int = VALUE_MATE)->Eval:
    """USI score mate をやねうら王のmate scoreへ変換する。"""
    if mate_ply_str == '+' or mate_ply_str == '-':
        return mate_score - 1 if mate_ply_str == '+' else -mate_score + 1
    if mate_ply_str == '-0':
        return -mate_score

    mate_ply = int(mate_ply_str)
    if mate_ply > 0:
        return mate_score - mate_ply
    if mate_ply < 0:
        return -mate_score - mate_ply

    # mate 0は通常来ないが、来た場合は即詰み扱いにしておく。
    return mate_score

def evalstr_to_int(s1:str,s2:str, mate_score:int | None = None)->Eval:
    ''' cp 100 なら 100。mate 1 なら 31999 を返す。'''
    if s1 == 'cp':
        return clamp_eval(int(s2))
    if s1 == "mate":
        return usi_mate_to_yaneuraou_eval(s2, VALUE_MATE if mate_score is None else mate_score)
    raise Exception(f"Error! : parse error {s1},{s2}")

def clamp_eval(x:int)->int:
    """定跡用評価値として扱う範囲へ丸める。"""
    return min(VALUE_EVAL_CLAMP, max(-VALUE_EVAL_CLAMP, int(x)))

def clamp_int16(x:int)->int:
    """signed int16に収まる範囲へ丸める。"""
    return min(32767, max(-32767, int(x)))

def clamp_uint16(x:int)->int:
    """uint16に収まる範囲へ丸める。"""
    return min(65535, max(0, int(x)))

def visits_from_scores(scores:list[int], visits_sum:int, temperature:float, smoothing:bool = False)->list[int]:
    """
    MultiPVの評価値をHCPE3のvisitNumへ変換する。

    評価値softmaxから疑似訪問回数を作る。
    smoothing=Trueの場合だけ、すべての候補に最低1visitを与える。
    """
    if not scores:
        return []

    min_visit = 1 if smoothing else 0
    visits_sum = min(max(visits_sum, 1, min_visit * len(scores)), 65535)

    if temperature <= 0:
        visits = [min_visit] * len(scores)
        best = max(range(len(scores)), key=lambda i: scores[i])
        visits[best] += visits_sum - min_visit * len(scores)
        return visits

    max_score = max(scores)
    weights = [math.exp(max(-700.0, min(700.0, (score - max_score) / temperature))) for score in scores]
    total = sum(weights)

    base = [min_visit] * len(scores)
    remaining = visits_sum - min_visit * len(scores)
    raw = [weight / total * remaining for weight in weights]
    extra = [int(math.floor(x)) for x in raw]
    visits = [b + e for b, e in zip(base, extra)]

    residue = visits_sum - sum(visits)
    order = sorted(range(len(scores)), key=lambda i: raw[i] - extra[i], reverse=True)
    for i in order[:residue]:
        visits[i] += 1

    return [min(65535, max(min_visit, v)) for v in visits]

# ============================================================
#                        Engine
# ============================================================

class KifManager:
    """ 棋譜を保存する時に用いる。write_kif()で一局分の棋譜を書き出す。 """

    def __init__(self):
        # 棋譜ファイルに書き出す時のlock
        self.lock : Lock = Lock()

        # 棋譜ファイルのhandle
        self.kif_file = None

        # 棋譜保存フォルダ
        self.kif_folder : str = "kif"


    def write_kif(self, kif:str):
        '棋譜を一行書き出す'
        with self.lock:
            if self.kif_file is None:
                kif_filename = os.path.join(self.kif_folder , f'{make_time_stamp()}.txt')
                mkdir(kif_filename)
                self.kif_file = open(kif_filename, 'w', encoding='utf-8')
            self.kif_file.write(kif + '\n')
            self.kif_file.flush()

class EngineConnectionError(ConnectionError):
    """The engine's USI transport was disconnected."""


class Engine:
    """エンジン操作class"""

    def __init__(self, engine_path, thread_id: int):
        """
        path : エンジンの実行ファイルのpath
        thread_id : 0から連番なスレッドID
        """
        # 探索中のsfen
        self.searching_sfen = ""

        # エンジンの実行ファイルへのpath
        path : str = engine_path

        # スレッドID
        self.thread_id = thread_id

        # 異常時に原因調査できるよう、直近のUSI入出力だけを保持する。
        self.engine_path = engine_path
        self.engine_io_log : list[str] = []
        self.engine_io_log_dump_count = 0

        # readyokをエンジンから受け取ったか。
        self.readyok = False

        # 現在探索中のsfen
        self.search_sfen = ""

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
            path = os.path.abspath(os.path.normpath(path))

            if not os.path.isfile(path):
                self.raise_exception(f"Engine not Found , path = {path}")

            # 思考エンジンの実行ファイルが存在するフォルダをworking directoryとして
            # 指定しておかないと評価関数ファイルなど、実行ファイル相対で配置するファイルが
            # 思考エンジンから読み込めなくてエラーになるのでworking directorを指定する。
            working_directory = os.path.dirname(path)

            self.engine = subprocess.Popen(path, stdin=subprocess.PIPE,
                                                stdout=subprocess.PIPE,
                                                cwd=working_directory,
                                                encoding="UTF-8",
                                                errors="replace")

        # "isready"を送信して"readyok"が返ってくるのを待つ。
        try:
            self.isready()
        except BaseException:
            self.close()
            raise

    def shutdown_process(self):
        """Ask the remote engine to quit before terminating its local transport."""
        if self.engine.poll() is None:
            try:
                self.send_usi("stop")
                self.send_usi("quit")
            except (OSError, ValueError):
                pass
            try:
                self.engine.wait(timeout=5)
            except subprocess.TimeoutExpired:
                print_log(f"Engine shutdown timed out: {self.engine_path}; remote exit is unconfirmed.")
                try:
                    self.engine.kill()
                except ProcessLookupError:
                    pass
        self.engine.wait()

    def close(self):
        """Release the engine and its pipes."""
        self.shutdown_process()
        for stream in (self.engine.stdin, self.engine.stdout):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


    def isready(self):
        self.search_sfen = ""

        # 思考エンジンに対してisreadyコマンドを送信して、
        # エンジン側からreadyokが返ってくるのを待つ。
        self.send_usi("isready")
        self.wait_usi("readyok") # readyokを待つ

    def send_usi(self, command:str):
        ''' 思考エンジンに対してUSIコマンドを送信する。 '''

        # デバッグモードならエンジンへの入出力をすべて標準出力へ。
        # if self.global_settings.debug_engine:
        #     print_log(f'[{self.thread_settings.thread_id}]<{command}')

        self.append_engine_io_log("<", command)
        try:
            self.engine.stdin.write(command+"\n") # type:ignore
            self.engine.stdin.flush()             # type:ignore
        except OSError as e:
            raise EngineConnectionError(f"Engine write failed: {e}") from e

    def receive_usi(self)->str:
        ''' 思考エンジンから1行もらう。改行は取り除いて返す。'''
        try:
            line = self.engine.stdout.readline() # type:ignore
        except OSError as e:
            raise EngineConnectionError(f"Engine read failed: {e}") from e
        mes = line.strip()
        self.append_engine_io_log(">", mes)

        # デバッグモードならエンジンへの入出力をすべて標準出力へ。
        # if self.global_settings.debug_engine:
        #     print_log(f'[{self.thread_settings.thread_id}]>{mes}')

        # エンジンのprocessが死んでたら例外を出す。
        if not line:
            self.dump_engine_io_log("engine_terminated")
            raise EngineConnectionError(
                f"Engine is disconnected (exit code={self.engine.poll()}). , search_sfen : {self.search_sfen}")
        return mes

    def append_engine_io_log(self, direction:str, message:str):
        '''直近のUSI入出力をメモリに保持する。'''
        self.engine_io_log.append(f"{make_time_stamp2()}{direction} {message}")
        if len(self.engine_io_log) > ENGINE_IO_LOG_MAX_LINES:
            del self.engine_io_log[:len(self.engine_io_log) - ENGINE_IO_LOG_MAX_LINES]

    def dump_engine_io_log(self, reason:str)->str:
        '''異常時に直近のUSI入出力をファイルへ保存する。'''
        if self.engine_io_log_dump_count >= ENGINE_IO_LOG_DUMP_LIMIT:
            return ""
        self.engine_io_log_dump_count += 1

        timestamp = datetime.datetime.now().strftime('%Y%m%d%H%M%S%f')
        safe_reason = ''.join(c if c.isalnum() or c in ('-', '_') else '_' for c in reason)
        filename = f"log/engine/engine_{timestamp}_thread{self.thread_id}_{safe_reason}.log"
        mkdir(filename)

        with open(filename, 'w', encoding='utf-8') as f:
            f.write(f"reason: {reason}\n")
            f.write(f"thread_id: {self.thread_id}\n")
            f.write(f"engine_path: {self.engine_path}\n")
            f.write(f"search_sfen: {self.search_sfen}\n")
            f.write("\n")
            for line in self.engine_io_log:
                f.write(line)
                f.write("\n")

        return filename

    def wait_usi(self, wait_text:str):
        ''' 指定したコマンドが来るまで待つ '''
        while True:
            mes = self.receive_usi()
            # エンジンから送られてきたメッセージにErrorの文字列があるなら、
            # これは致命的なエラーなので例外を出して終了。
            if 'Error' in mes or 'No such option' in mes:
                self.dump_engine_io_log("engine_error")
                self.raise_exception(f"Engine Error! : '{mes}'")
            if mes==wait_text:
                break

    def go(self, sfen:PositionStr, nodes:int)->tuple[Move, Eval]:
        """Return bestmove and its score from a single-PV search."""
        bestmove, score, _ = self.go_multipv(sfen, nodes, VALUE_MATE)
        return bestmove, score

    def go_multipv(self, sfen:PositionStr, nodes:int, mate_score:int)->tuple[Move, Eval, list[tuple[Move, Eval]]]:
        """Return bestmove, its score, and the latest PV for each MultiPV rank."""
        self.search_sfen = sfen
        self.send_usi(f"position {sfen}")
        self.send_usi(f"go nodes {nodes}")

        multipv_infos : dict[int, tuple[Move, Eval]] = {}
        score_without_pv : Eval | None = None

        while True:
            ret = self.receive_usi()
            rets = ret.split()
            if not rets:
                continue

            if rets[0] == "bestmove":
                if len(rets) < 2:
                    self._search_result_error("bestmove_parse_error", f"malformed bestmove line: '{ret}'")
                bestmove = rets[1]
                candidates = [multipv_infos[k] for k in sorted(multipv_infos)]
                # These terminal results do not create a scored move record.
                if bestmove in ("resign", "win", "none", "0000"):
                    return bestmove, 0, candidates
                for move, score in candidates:
                    if move == bestmove:
                        return bestmove, score, candidates
                # Some engines send only a score and bestmove, without PV.
                if not candidates and score_without_pv is not None:
                    return bestmove, score_without_pv, candidates
                self._search_result_error("bestmove_without_matching_score",
                                          f"no score for bestmove '{bestmove}'")

            if rets[0] != "info" or (len(rets) > 1 and rets[1] == "string"):
                continue
            score_idx = index_of(rets, 'score')
            if score_idx == -1 or score_idx + 2 >= len(rets):
                continue
            multipv_idx = index_of(rets, 'multipv')
            try:
                if multipv_idx != -1 and multipv_idx + 1 >= len(rets):
                    continue
                multipv = int(rets[multipv_idx + 1]) if multipv_idx != -1 else 1
                if multipv < 1:
                    continue
                score = evalstr_to_int(rets[score_idx + 1], rets[score_idx + 2], mate_score)
            except (ValueError, OverflowError):
                continue
            pv_idx = index_of(rets, 'pv')
            if pv_idx != -1 and pv_idx + 1 < len(rets):
                multipv_infos[multipv] = (rets[pv_idx + 1], score)
            elif multipv == 1:
                score_without_pv = score

    def _search_result_error(self, reason:str, message:str):
        log_path = self.dump_engine_io_log(reason)
        suffix = f" Engine log saved: {log_path}" if log_path else ""
        raise Exception(f"Error! : {message}.{suffix}")

    def raise_exception(self, error_message:str):
        ''' 例外を発生させる。エンジンの詳細を出力する。'''
        raise Exception(f"{error_message} , search_sfen : {self.search_sfen}")

# ============================================================
#                      cshogi wrapper
# ============================================================

import cshogi

class Board:
    '''
    cshogiがCythonで書かれていてPylacnceが機能しないのでwrapperを書く。
    cshogi.Boardとだいたい等価。
    '''
    def __init__(self,position_str:str=''):
        self.board = cshogi.Board() # type:ignore
        if position_str:
            self.board.set_position(position_str)

    def to_svg(self)->str:
        '''局面をSVG化した文字列を返す。'''
        return self.board.to_svg()
    
    def set_position(self,position_str:str):
        '''局面を設定する。'''
        self.board.set_position(position_str)

    @property
    def turn(self)->int:
        return self.board.turn

    def push_usi(self,move:str)->int:
        '''
        指し手で局面を進める。
        move = USIプロトコルの指し手文字列
        '''
        return self.board.push_usi(move)

    def pop(self):
        '''局面を1つ戻す。'''
        self.board.pop()

    def is_draw(self)->int:
        '''千日手になっているかの判定。'''
        return self.board.is_draw()

    @property
    def legal_moves(self)->list[int]:
        '''
        合法手をすべて返す。型は32bit整数なので注意。
        これはmove_to_usi()でUSIの指し手文字列に変換できる。
        '''
        return self.board.legal_moves
    
    def sfen(self)->str:
        '''
        sfen文字列を返す。末尾に手数がついているので注意。
        '''
        return self.board.sfen()

    def ply(self)->int:
        '''
        開始からの手数を返す。
        '''
        # cshogiにこのmethodはないのでsfen化して末尾の数字を返す。
        return int(self.sfen().split()[-1])


class NonStandardBoard:
    """
    cshogiで扱えない55将棋などの特殊将棋向けに、Board相当の最小interfaceを提供する。
    合法手生成や千日手判定は行わず、position文字列に指し手を追記していく。
    """
    def __init__(self, position_str:str='startpos'):
        self.position_str, self.game_ply = trim_sfen_ply(position_str)
        self.new_position = True

    def set_position(self, position_str:str):
        self.position_str, self.game_ply = trim_sfen_ply(position_str)
        self.new_position = True

    def sfen(self)->str:
        return self.position_str

    def push_usi(self, move:str):
        if self.new_position:
            self.position_str += " moves"
            self.new_position = False
        self.position_str += ' ' + move
        self.game_ply += 1

    def is_draw(self)->bool:
        return False

    def ply(self)->int:
        return self.game_ply


# HCPE3の勝敗・終局理由flag
HCPE3_DRAW                = 0
HCPE3_BLACK_WIN           = 1
HCPE3_WHITE_WIN           = 2
HCPE3_RESULT_REPETITION   = 4
HCPE3_RESULT_NYUGYOKU     = 8
HCPE3_RESULT_MAX_MOVES    = 16

# ============================================================

def board_to_hcp_bytes(board)->bytes:
    """cshogi.BoardをHuffmanCodedPosの32 bytesへ変換する。"""
    hcps = np.empty(1, dtype=cshogi.HuffmanCodedPos) # type:ignore
    board.to_hcp(hcps) # type:ignore
    return bytes(hcps)

def board_from_position_string(s : PositionStr)->cshogi.Board: # type:ignore
    """
    positionコマンドで指定する文字列
        startpos
        startpos moves ..
        SFEN文字列
        SFEN文字列 moves..
    をdecodeして、通常のSfen文字列(plyつき)に変換する。
    """
    if 'moves' in s:
        sfen , moves = s.split('moves')
        moves = moves.split()
    else:
        sfen, moves = s, []

    sfen = sfen.strip()
    if sfen.startswith('sfen '):
        sfen = sfen[5:].strip()
    if sfen == 'startpos':
        sfen = SFEN_START_PLY1

    board = cshogi.Board(sfen) # type:ignore
    for move in moves:
        board.push_usi(move)
    
    return board

def decode_position_string(s : PositionStr)->Sfen:
    """
    positionコマンドで指定する文字列を、手数つきSFENに変換する。

    入力は "position " を除いたUSI position文字列を想定する。
    例: "startpos", "startpos moves 7g7f", "sfen ... moves ..."
    """
    return board_from_position_string(s).sfen()

class Hcpe3GameData:
    """
    1局分のHCPE3データ。

    HCPE3は開始局面HCPと手順列で1局を表すため、対局中はMoveInfo/MoveVisits相当の
    recordだけを保持し、終局後にHcpe3Writerがまとめて書き出す。
    """
    def __init__(self, start_hcp:bytes | None = None):
        self.start_hcp = start_hcp
        self.records : list[tuple[int, int, list[tuple[int, int]]]] = []
        self.result = HCPE3_DRAW
        self.position_num = 0

    def is_valid(self)->bool:
        return self.start_hcp is not None

    def set_result(self, result:int, reason:int = 0):
        self.result = result | reason

    def add_record(self, selected_move16:int, eval16:int, candidates:list[tuple[int, int]]):
        self.records.append((
            selected_move16 & 0xffff,
            clamp_int16(eval16),
            [(move16 & 0xffff, clamp_uint16(visit)) for move16, visit in candidates],
        ))
        if candidates:
            self.position_num += 1

# 1局の対局データ
class GameDataEncoder:
    """
    1対局分の棋譜データを格納する構造体
    """
    def __init__(self):
        # 棋譜データ本体
        self.data : bytearray = bytearray()
        # 書き出した局面数
        self.position_num = 0

    def get_bytes(self) -> bytearray:
        return self.data

    def set_startsfen(self, position_str:str):
        """
          対局開始局面をself.dataに追加する。
          また、self.boardには、この局面のcshogi.Boardが設定される。
        """

        # 盤面
        self.board = board_from_position_string(position_str)

        if self.board.sfen() == SFEN_START_PLY1:
            self.data.append(1) # startpos
            return

        self.data.append(0) # 任意局面。

        # byte列に
        hcps = np.empty(1, dtype=cshogi.HuffmanCodedPos) # type:ignore
        self.board.to_hcp(hcps) # type:ignore

        self.data.extend(bytes(hcps))

        game_ply = self.board.move_number
        self.write_uint16(game_ply)

    def write_uint8(self, b:int):
        """ 無符号8bit整数を追加する """
        self.data.append(b)

    def write_uint16(self, b:int):
        """ 無符号16bit整数を追加する。(指し手もこれで追加する) """
        self.data.extend(b.to_bytes(2, byteorder='little', signed=False))

    def write_int16(self, eval16:int):
        """ 符号つき16bit整数を追加する。"""
        self.data.extend(eval16.to_bytes(2, byteorder='little', signed=True))

    def write_eval(self, eval_int:int):
        """ 評価値の追加用 """

        # これはevalの書き出し用なので、clampしとくか…。
        if eval_int < -32000:
            eval_int = -32000
        elif eval_int > 32000:
            eval_int = 32000

        self.write_int16(eval_int)

        # 書き出した局面数をインクリメント
        self.position_num += 1

    def write_game_result(self, b:int):
        """ ゲーム結果を書き出す。0:引き分け, 1:先手勝ち, 2:後手勝ち """
        self.write_uint16(b + (b << 7))

class GameDataDecoder:
    """
    1対局分の棋譜データを読み取るクラス
    """
    def __init__(self, data:bytearray, pos:int=0):
        """
        棋譜のbytearrayと、読み取り開始位置を指定して初期化する。
        """
        self.data = data
        self.pos = pos

    def get_sfen(self)->str:
        state = self.read_uint8()
        if state == 1:
            # 平手の開始局面
            return SFEN_START_PLY1

        if state != 0:
            raise Exception("GameDataDecoder: get_sfen: 不明な開始局面形式です。")

        # hcp形式の任意局面
        b = self.read_bytes(32)
        board = cshogi.Board() # type:ignore
        board.set_hcp(np.frombuffer(b, dtype=cshogi.HuffmanCodedPos)) # type:ignore
        ply = self.read_uint16()
        board.move_number = ply
        return board.sfen() # type:ignore

    def get_pos(self)->int:
        """現在の読み取り位置を返す"""
        return self.pos

    def read_bytes(self, size:int) -> bytearray:
        """sizeバイト読み取って返す"""
        if len(self.data) < self.pos + size:
            raise Exception("GameDataDecoder: read_bytes: 読み取り範囲外です。")

        b = self.data[self.pos:self.pos+size]
        self.pos += size
        return b

    def read_uint8(self) -> int:
        """1バイト読み取ってuint8として返す"""
        b = self.read_bytes(1)
        return int.from_bytes(b, byteorder='little')

    def read_uint16(self)->int:
        """指し手(Move16)を2バイト読み取ってuint16として返す"""
        b = self.read_bytes(2)
        return int.from_bytes(b, byteorder='little', signed=False)
    
    def read_int16(self)->int:
        """評価値(符号つき16bit整数)を2バイト読み取ってint16として返す"""
        b = self.read_bytes(2)
        return int.from_bytes(b, byteorder='little', signed=True)

    # データの末尾までreadしたのか。
    def eof(self)->bool:
        return len(self.data) == self.pos


def open_unique_teacher_file(filename: str):
    """Create a teacher file without overwriting an existing one."""
    mkdir(filename)
    path = Path(filename)
    suffix = 0
    while True:
        candidate = path if suffix == 0 else path.with_name(f'{path.stem}_{suffix}{path.suffix}')
        try:
            return str(candidate), open(candidate, 'xb', buffering=8192)
        except FileExistsError:
            suffix += 1


def teacher_output_name(prefix: str, nodes: int, extension: str, *, positions=None, part=None, timestamp=None):
    timestamp = timestamp or make_time_stamp()
    stem = f'{prefix}_{timestamp}_{nodes}'
    if positions is not None:
        count = f'{positions // 1000000}M' if positions % 1000000 == 0 else str(positions)
        stem += f'-{count}pos'
        if part is not None:
            stem += f'-part{part}'
    return f'{prefix}/{stem}.{extension}'


class KifWriter:
    """
    棋譜保存用クラス
    binaryで保存する。
    """
    def __init__(self, nodes:int, *, positions=None, part=None, timestamp=None):
        # 書き出すファイル名。自動生成。
        # nodes : ノード数。これをファイル名に付与する。
        self.kif_filename, self.kif_file = open_unique_teacher_file(teacher_output_name('kif', nodes, 'pack', positions=positions, part=part, timestamp=timestamp))

        # 書き出した対局数
        self.game_count = 0

        # 書き出した局面数
        self.position_num = 0

        # ファイル書き出し時のlock
        self.lock = Lock()

    def get_kif_filename(self) -> str:
        """棋譜ファイル名を返す"""
        return self.kif_filename

    def write_game(self, game_data:GameDataEncoder):
        """
        1つの対局棋譜を書き出す。
        📝 GameDataEncoder.get_bytes()で得られたbytearrayを渡す。
        """
        with self.lock:
            self.kif_file.write(game_data.data)
            self.kif_file.flush()

            # 書き出した対局数
            self.game_count += 1
            self.position_num += game_data.position_num
            if self.game_count % 100 == 0 and getattr(self, "report_progress", True):
                suffix = self.progress_suffix() if getattr(self, "progress_suffix", None) else ""
                print_log(f"total games written: {self.game_count}, position_num = {self.position_num}{suffix}")

    def close(self):
        """ファイルを閉じる"""
        self.kif_file.close()

class Hcpe3Writer:
    """
    HCPE3保存用クラス。

    複数の対局スレッドから呼ばれるので、1局分の書き出し全体をlockで保護する。
    """
    def __init__(self, nodes:int, *, positions=None, part=None, timestamp=None):
        self.hcpe3_filename, self.hcpe3_file = open_unique_teacher_file(
            teacher_output_name('hcpe3', nodes, 'hcpe3', positions=positions, part=part, timestamp=timestamp))
        self.game_count = 0
        self.position_num = 0
        self.lock = Lock()

    def get_hcpe3_filename(self)->str:
        return self.hcpe3_filename

    def write_game(self, game_data:Hcpe3GameData):
        if not game_data.is_valid():
            return

        with self.lock:
            start_hcp = game_data.start_hcp
            if start_hcp is None:
                return
            if len(start_hcp) != 32:
                raise Exception(f"invalid HCP size: {len(start_hcp)}")

            self.hcpe3_file.write(start_hcp)
            self.hcpe3_file.write(len(game_data.records).to_bytes(2, byteorder='little', signed=False))
            self.hcpe3_file.write((game_data.result & 0xff).to_bytes(1, byteorder='little', signed=False))
            self.hcpe3_file.write((0).to_bytes(1, byteorder='little', signed=False)) # opponent: self-play

            for selected_move16, eval16, candidates in game_data.records:
                self.hcpe3_file.write(selected_move16.to_bytes(2, byteorder='little', signed=False))
                self.hcpe3_file.write(eval16.to_bytes(2, byteorder='little', signed=True))
                self.hcpe3_file.write(len(candidates).to_bytes(2, byteorder='little', signed=False))
                for move16, visit_num in candidates:
                    self.hcpe3_file.write(move16.to_bytes(2, byteorder='little', signed=False))
                    self.hcpe3_file.write(visit_num.to_bytes(2, byteorder='little', signed=False))

            self.hcpe3_file.flush()
            os.fsync(self.hcpe3_file.fileno())

            self.game_count += 1
            self.position_num += game_data.position_num
            if self.game_count % 100 == 0 and getattr(self, "report_progress", True):
                suffix = self.progress_suffix() if getattr(self, "progress_suffix", None) else ""
                print_log(f"total hcpe3 games written: {self.game_count}, position_num = {self.position_num}{suffix}")

    def close(self):
        self.hcpe3_file.close()
