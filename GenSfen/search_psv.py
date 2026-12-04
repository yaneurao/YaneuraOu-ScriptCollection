"""Collect search-tree PSV files from local self-play engines."""
import datetime
import math
import os
import threading
import time
from pathlib import Path

import cshogi
from YaneShogiLib import Engine, EngineConnectionError, board_from_position_string, print_log

RECORD_BYTES = 40


class SampleEngine(Engine):
    def __init__(self, path, thread_id, output, rate):
        self.search_lock = threading.Lock()
        self.searching = False
        self.stop_sent = False
        self.output = output
        self.sample_enabled = output is not None
        super().__init__(path, thread_id)
        try:
            self.send_usi('usi')
            options = set()
            while True:
                line = self.receive_usi()
                if line.startswith('option name '):
                    name = line[len('option name '):].split(' type ', 1)[0]
                    options.add(name)
                if line == 'usiok':
                    break
            missing = {'SearchTreeSampleFile', 'SearchTreeSampleRate'} - options
            if missing:
                raise ValueError(f'{path}: sampling options not available: {", ".join(sorted(missing))}')
            if output is not None:
                self.send_usi(f'setoption name SearchTreeSampleFile value {output}')
            self.send_usi(f'setoption name SearchTreeSampleRate value {rate if output is not None else 0}')
            self.send_usi('setoption name MultiPV value 1')
            self.isready()
        except BaseException:
            self.close()
            raise

    def send_usi(self, command):
        if command.startswith('go '):
            with self.search_lock:
                super().send_usi(command)
                self.searching = True
                self.stop_sent = False
        else:
            super().send_usi(command)

    def receive_usi(self):
        line = super().receive_usi()
        if ('info string failed to write SearchTreeSampleFile:' in line
                or 'info string cannot open SearchTreeSampleFile:' in line
                or 'info string invalid SearchTreeSampleRate' in line):
            raise RuntimeError(line)
        return line

    def go(self, sfen, nodes):
        # 停止直後はPVが出力されない場合があるので、bestmoveだけを用いる。
        self.search_sfen = sfen
        self.send_usi(f'position {sfen}')
        try:
            self.send_usi(f'go nodes {nodes}')
            while True:
                line = self.receive_usi()
                if line.startswith('bestmove '):
                    fields = line.split()
                    if len(fields) < 2:
                        raise ValueError(f'malformed bestmove: {line}')
                    return fields[1], 0
        finally:
            with self.search_lock:
                self.searching = False

    def stop_search(self):
        with self.search_lock:
            if self.searching and not self.stop_sent:
                super().send_usi('stop')
                self.stop_sent = True

    def disable_sampling(self):
        if self.sample_enabled:
            self.send_usi('setoption name SearchTreeSampleRate value 0')
            self.sample_enabled = False

    def close(self):
        # Quit only after search has returned bestmove; never kill while writing PSV.
        if self.engine.poll() is None:
            try:
                self.send_usi('quit')
            except (OSError, ValueError, EngineConnectionError):
                pass
            self.engine.wait()
        for stream in (self.engine.stdin, self.engine.stdout):
            if stream is not None:
                stream.close()


class SampleMatch:
    def __init__(self, manager, engines):
        self.manager = manager
        self.engines = engines
        self.thread = threading.Thread(target=self.run)

    def run(self):
        from gensfen import engine_position_with_moves, repetition_game_result
        try:
            while not self.manager.stop.is_set():
                if all(not engine.sample_enabled for engine in self.engines):
                    break
                start = self.manager.next_start().split(',', 1)[0].strip()
                board = board_from_position_string(start)
                position = engine_position_with_moves(start)
                for engine in self.engines:
                    engine.send_usi('usinewgame')
                while not self.manager.stop.is_set():
                    for engine in self.engines:
                        if engine.sample_enabled and self.manager.reached(engine):
                            engine.disable_sampling()
                            output = self.manager.output_path()
                            if output is not None:
                                engine.send_usi(f'setoption name SearchTreeSampleFile value {output}')
                                engine.send_usi(f'setoption name SearchTreeSampleRate value {self.manager.rate}')
                                engine.output = output
                                engine.sample_enabled = True
                                print_log(f'output psv file: {output}')
                    if all(not engine.sample_enabled for engine in self.engines):
                        break
                    if repetition_game_result(board) is not None or board.move_number > self.manager.max_ply:
                        break
                    engine = self.engines[board.turn]
                    move, _ = engine.go(position, self.manager.nodes)
                    if self.manager.stop.is_set():
                        break
                    if move in ('resign', 'win', 'none', '0000'):
                        break
                    parsed = board.move_from_usi(move)
                    if not parsed or not board.is_legal(parsed):
                        raise ValueError(f'Invalid bestmove {move}: {position}')
                    board.push_usi(move)
                    position += f' {move}'
        except BaseException as exc:
            self.manager.fail(exc)
        finally:
            for engine in self.engines:
                try:
                    engine.close()
                except BaseException as exc:
                    self.manager.fail(exc)


class SampleManager:
    def __init__(self, settings, starts, positions=None, loop_count=None):
        self.nodes = int(settings['SEARCH_PSV_NODES'])
        self.max_ply = int(settings['MAX_GAME_PLY'])
        self.target = int(positions if positions is not None else settings['SEARCH_PSV_POSITIONS_PER_ENGINE'])
        self.rate = float(settings['SEARCH_PSV_SAMPLE_RATE'])
        if self.nodes <= 0 or self.target <= 0 or not math.isfinite(self.rate) or not 0 < self.rate <= 1:
            raise ValueError('SEARCH_PSV_NODES and SEARCH_PSV_POSITIONS_PER_ENGINE must be positive; SEARCH_PSV_SAMPLE_RATE must be in (0, 1]')
        self.definitions = settings['SEARCH_PSV_ENGINE_SETTING']
        if not self.definitions:
            raise ValueError('SEARCH_PSV_ENGINE_SETTING must not be empty')
        for definition in self.definitions:
            if definition['path'].lstrip().lower().startswith('ssh'):
                raise ValueError('search_psv does not support SSH engines')
            if not isinstance(definition['multi'], int) or isinstance(definition['multi'], bool) or definition['multi'] <= 0:
                raise ValueError('engine multi must be a positive number of games')
        self.file_limit = loop_count if loop_count is not None else 2 * sum(d['multi'] for d in self.definitions)
        if self.file_limit <= 0:
            raise ValueError('loop count must be positive')
        self.output_files = []
        self.output_lock = threading.Lock()
        self.directory = Path(settings['SEARCH_PSV_OUTPUT_DIR']).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.basename = settings['SEARCH_PSV_BASE_NAME']
        if not self.basename or self.basename in ('.', '..') or Path(self.basename).name != self.basename or '/' in self.basename or '\\' in self.basename:
            raise ValueError('SEARCH_PSV_BASE_NAME must be a simple filename')
        self.timestamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
        self.next_number = 1
        self.starts = starts
        self.start_lock = threading.Lock()
        self.stop = threading.Event()
        self.error = None
        self.error_lock = threading.Lock()
        self.matches = []
        self.engines = []

    def next_start(self):
        with self.start_lock:
            return self.starts.get_next_startpos_sfen()

    def output_path(self):
        with self.output_lock:
            if len(self.output_files) >= self.file_limit:
                return None
            while True:
                path = self.directory / f'{self.basename}-{self.timestamp}-{self.next_number:04d}.psv'
                self.next_number += 1
                try:
                    with path.open('xb'):
                        pass
                    self.output_files.append(path)
                    return path
                except FileExistsError:
                    continue

    def reached(self, engine):
        return engine.output.stat().st_size >= self.target * RECORD_BYTES

    def fail(self, exc):
        with self.error_lock:
            if self.error is None:
                self.error = exc
        self.stop.set()

    def run(self):
        completed = False
        try:
            # 全エンジンのUSIオプションを確認してから対局を開始する。
            for definition in self.definitions:
                for _ in range(definition['multi']):
                    if len(self.output_files) >= self.file_limit:
                        break
                    pair = []
                    for _ in range(2):
                        path = self.output_path()
                        if path is not None:
                            print_log(f'output psv file: {path}')
                        engine = SampleEngine(definition['path'], len(self.engines), path, self.rate)
                        self.engines.append(engine)
                        pair.append(engine)
                    self.matches.append(SampleMatch(self, pair))
            for match in self.matches:
                match.thread.start()
            while any(match.thread.is_alive() for match in self.matches):
                for engine in self.engines:
                    if self.stop.is_set() or (engine.sample_enabled and self.reached(engine)):
                        engine.stop_search()
                time.sleep(0.2)
            completed = self.error is None and not self.stop.is_set()
        except KeyboardInterrupt:
            print_log('Interrupted; stopping searches and flushing PSV files.')
            self.stop.set()
        except BaseException as exc:
            self.fail(exc)
        finally:
            self.stop.set()
            for engine in self.engines:
                try:
                    engine.stop_search()
                except (OSError, ValueError, EngineConnectionError):
                    pass
            for match in self.matches:
                if match.thread.ident is not None:
                    match.thread.join()
            # 初期化途中のエンジンも終了する。
            for engine in self.engines:
                if engine.engine.poll() is None:
                    engine.close()
            if completed and len(self.output_files) != self.file_limit:
                self.fail(ValueError('PSV file count did not reach the requested total'))
            for path in self.output_files:
                size = path.stat().st_size
                if completed and size < self.target * RECORD_BYTES:
                    self.fail(ValueError(f'PSV file did not reach the requested position count: {path}'))
                if size % RECORD_BYTES:
                    self.fail(ValueError(f'PSV file size is not a multiple of {RECORD_BYTES}: {path}'))
                print_log(f'output psv: {path} ({size // RECORD_BYTES:,} positions)')
        if self.error is not None:
            raise RuntimeError('search_psv generation failed') from self.error
