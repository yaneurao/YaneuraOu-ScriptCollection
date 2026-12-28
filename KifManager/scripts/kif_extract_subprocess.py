#!/usr/bin/env python3
"""Run a GUI extraction in a separate process and report its result as JSON."""
import json
import sys
from dataclasses import asdict
from pathlib import Path

from kif_extractor_common import run_extractor


def main() -> None:
    options = json.load(sys.stdin)
    for key in ('input_dir', 'output_path', 'original_output_path', 'both_player_list', 'either_player_list'):
        if options.get(key) is not None:
            options[key] = Path(options[key])
    stats = run_extractor(**options)
    print('KIF_MANAGER_RESULT ' + json.dumps(asdict(stats)), flush=True)


if __name__ == '__main__':
    main()
