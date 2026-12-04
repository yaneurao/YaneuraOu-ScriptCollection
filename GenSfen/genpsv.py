"""探索中に評価した局面をPSVとして収集する。"""
import argparse
import os
from pathlib import Path

import json5

from gensfen import Lock, SharedState, enable_print_log, print_log
from search_psv import SampleManager

SETTING_JSON_PATH = 'settings/genpsv-settings.json5'
SETTING_SAMPLE_JSON_PATH = 'settings/genpsv-settings-sample.json5'


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description='Generate search-tree PSV positions.')
    parser.add_argument('--positions', type=int, help='Target position count per file.')
    parser.add_argument('--nodes', type=int, help='Override NODES in the settings file.')
    parser.add_argument('--loop', type=int, help='Total number of PSV files to generate.')
    args = parser.parse_args(argv)
    for name in ('positions', 'nodes', 'loop'):
        value = getattr(args, name)
        if value is not None and value <= 0:
            parser.error(f'--{name} must be a positive integer')
    if args.loop is not None and args.positions is None:
        parser.error('--loop requires --positions')
    return args


def main(argv=None):
    args = parse_args(argv)
    enable_print_log()
    if not Path(SETTING_JSON_PATH).exists():
        raise FileNotFoundError(f'{SETTING_JSON_PATH} not found. Copy {SETTING_SAMPLE_JSON_PATH} '
                                f'to {SETTING_JSON_PATH}, then edit it for your environment.')
    with open(SETTING_JSON_PATH, encoding='utf-8') as f:
        settings = json5.load(f)
    if args.nodes is not None:
        settings['NODES'] = args.nodes
        print_log(f'Command-line override: NODES = {args.nodes}')
    starts = SharedState.__new__(SharedState)
    starts.settings = settings
    starts.startpos_lock = Lock()
    starts.startpos_sfens = starts.read_startpos_sfens()
    SampleManager(settings, starts, args.positions, args.loop).run()


if __name__ == '__main__':
    os.chdir(Path(__file__).resolve().parent)
    main()
