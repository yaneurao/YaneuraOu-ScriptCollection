"""Work around cshogi's handling of CSA evaluation comments before any move."""

import re


_MOVE = re.compile(r"^[+-][0-9]{4}[A-Z]{2}")


def remove_pre_move_eval_comments(text: str) -> str:
    """Keep the original for analysis; only sanitize the copy passed to cshogi."""
    has_move = False
    result = []
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped == '/':
            has_move = False
        elif _MOVE.match(stripped):
            has_move = True
        elif not has_move and stripped.startswith("'**"):
            continue
        result.append(line)
    return ''.join(result)
