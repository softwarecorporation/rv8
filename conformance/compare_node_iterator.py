"""Compare sibling removal with retained NodeIterators in two RV8 builds and Chromium."""

import argparse
import hashlib
import json
import math
import sys
from contextlib import redirect_stdout
from pathlib import Path
from statistics import median

from playwright.sync_api import sync_playwright

from compare import reference, rv8


SCRIPT = Path(__file__).with_name('node_iterator.js').read_text(encoding='utf-8')
STATES = ('empty', 'idle', 'active', 'reset')
ORDERS = ('ABC', 'BAC', 'CAB', 'CBA', 'ACB', 'BCA')


def sample(evaluate):
    result = json.loads(evaluate(SCRIPT))
    raw = result.pop('ms')
    if result != dict(operations=8192, resumed=1024, final='after b') or tuple(raw) != STATES:
        raise ValueError('incomplete NodeIterator workload')
    medians = {}
    for state, times in raw.items():
        if not isinstance(times, list) or len(times) != 5 or not all(
            type(t) in (int, float) and 0 < t < math.inf for t in times
        ):
            raise ValueError(f'{state}: invalid samples {times}')
        medians[state] = median(times)
    return dict(**result, ms=raw, median_ms=medians)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--smoke', action='store_true', help='one full-size round without comparison')
    args = parser.parse_args()
    binaries = {'A': args.baseline.resolve(), 'B': args.candidate.resolve()}
    hashes = {s: hashlib.sha256(path.read_bytes()).hexdigest() for s, path in binaries.items()}
    if hashes['A'] == hashes['B']:
        parser.error('choose different renderer builds')
    print(hashes, file=sys.stderr)
    rounds = []
    with sync_playwright() as driver:
        for i, order in enumerate(ORDERS):
            pair = {}
            for side in order:
                engine = reference(driver.chromium, channel='chromium') if side == 'C' else rv8(binaries[side])
                with redirect_stdout(sys.stderr), engine as (pid, evaluate, _):
                    row = sample(evaluate)
                print(json.dumps(dict(round=i, order=order, side=side, pid=pid, **row), allow_nan=False), flush=True)
                pair[side] = row['median_ms']
            if args.smoke:
                print('Smoke passed: four states and re-entry on all three engines.', file=sys.stderr)
                return
            rounds.append(pair)

    print('state A_ms B_ms Chromium_ms paired_B/A AB BA B_lower', file=sys.stderr)
    for state in STATES:
        a, b, c = [[r[s][state] for r in rounds] for s in 'ABC']
        ratios = [y / x for x, y in zip(a, b)]
        print(state, *map(median, (a, b, c, ratios, ratios[::2], ratios[1::2])),
              sum(r < 1 for r in ratios), file=sys.stderr)


if __name__ == '__main__':
    main()
