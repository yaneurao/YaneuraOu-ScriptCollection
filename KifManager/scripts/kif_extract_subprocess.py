#!/usr/bin/env python3
"""Run a GUI extraction in a separate process and report its result as JSON."""
import json
import sys
from dataclasses import asdict
from pathlib import Path

from kif_extractor_common import run_extractor, validate_extractor_output


def main() -> None:
    options = json.load(sys.stdin)
    original_output = Path(options.pop('original_output_path'))
    for key in ('input_dir', 'output_path', 'both_player_list', 'either_player_list'):
        if options.get(key) is not None:
            options[key] = Path(options[key])
    validate_extractor_output(options['input_dir'], original_output,
                              (options.get('both_player_list'), options.get('either_player_list')))
    stats = run_extractor(**options)
    print('KIF_MANAGER_RESULT ' + json.dumps(asdict(stats)), flush=True)


if __name__ == '__main__':
    main()
