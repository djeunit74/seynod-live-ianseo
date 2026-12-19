"""Avoid timestamp-only commits, keeping the discovery snapshot pair together."""
import json
import subprocess
from pathlib import Path

TIMES = {'generatedAtUtc', 'generated_at_utc', 'checked_at_utc', 'fetchedAtUtc', 'sourceFetchedAtUtc'}
DISCOVERY = {'competition_catalog.json', 'next_competition.json'}


def semantic(value):
    if isinstance(value, dict):
        return {k: semantic(v) for k, v in value.items() if k not in TIMES}
    if isinstance(value, list):
        return [semantic(v) for v in value]
    return value


def head_text(path):
    result = subprocess.run(['git', 'show', f'HEAD:{path.as_posix()}'], capture_output=True, text=True)
    return result.stdout if result.returncode == 0 else None


def restore_unchanged(paths):
    originals = {path: head_text(path) for path in paths}
    if any(old is None for old in originals.values()):
        return
    if all(semantic(json.loads(old)) == semantic(json.loads(path.read_text(encoding='utf-8'))) for path, old in originals.items()):
        # Do not restore an already inconsistent pair: repair it once.
        if len(paths) == 2 and len({json.loads(old).get('generated_at_utc') for old in originals.values()}) != 1:
            return
        for path, old in originals.items():
            path.write_text(old, encoding='utf-8')


if __name__ == '__main__':
    paths = list(Path('data').glob('*.json'))
    pair = [path for path in paths if path.name in DISCOVERY]
    if len(pair) == 2:
        restore_unchanged(pair)
    for path in paths:
        if path.name not in DISCOVERY:
            restore_unchanged([path])
