"""Compare detached fragment moves in two RV8 builds and Playwright Chromium.

Each case starts a new process. Page ms cover moves only. Host ms include
fixture setup, moves, checks, transport and JSON decoding. Tree RSS is a
post-check snapshot with jobs retained, not growth, peak or private memory.
Only the six checked batches run here, not the separate selection/iterator tests.
"""

import argparse
import hashlib
import json
import math
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path
from statistics import median

from compare import reference, rv8, tree_rss


SCRIPT = Path(__file__).with_name('fragment_batch.js').read_text(encoding='utf-8')
CASES = ['plain', 'plainReplace', 'append', 'replace', 'old', 'parent']


def schedule(rounds):
    # Match the original rotation: A precedes B in eight of twelve rounds.
    for i in range(rounds):
        k = i % len(CASES)
        for case in CASES[k:] + CASES[:k]:
            for side in ('ABC', 'BCA', 'CAB')[i % 3]:
                yield i, case, side


def batch(evaluate, case, n, batches):
    source = f'({SCRIPT})("{case}",{n},{batches})'
    start = time.perf_counter()
    ms, moved, checked = json.loads(evaluate(source))
    host = (time.perf_counter() - start) * 1000
    if moved != n * batches or checked != (0 if case.startswith('plain') else moved):
        raise ValueError(f'{case}: wrong node or range count: {moved}, {checked}')
    if type(ms) not in (int, float) or not 0 <= ms < math.inf:
        raise ValueError(f'{case}: invalid page time: {ms}')
    return ms, host, moved, checked


def measure(binaries, rounds):
    from playwright.sync_api import sync_playwright

    hashes = {s: hashlib.sha256(path.read_bytes()).hexdigest() for s, path in binaries.items()}
    if hashes['A'] == hashes['B']:
        raise ValueError('choose different renderer builds')
    print(hashes, file=sys.stderr)
    with sync_playwright() as driver:
        for i, case, side in schedule(rounds):
            engine = reference(driver.chromium, channel='chromium') if side == 'C' else rv8(binaries[side].resolve())
            # compare.reference prints the browser version. Keep stdout JSONL only.
            with redirect_stdout(sys.stderr), engine as (pid, evaluate, _):
                batch(evaluate, case, 96, 2)
                ms, host, moved, checked = batch(evaluate, case, 768, 64 if case.startswith('plain') else 32)
                mib, processes = tree_rss(pid)
                if ms < 1 or mib <= 0:
                    raise ValueError(f'{case} {side}: sub-ms batch or missing RSS')
            yield dict(round=i, case=case, side=side, pid=pid, ms=ms, host=host, moved=moved,
                       checked=checked, MiB=mib, processes=processes)


def span(xs):
    return f'{median(xs):.3f}[{min(xs):.3f},{max(xs):.3f}]'


def report(rows):
    print('case metric A B Chromium paired_B-A_MiB_or_pct', file=sys.stderr)
    for case in CASES:
        for metric in ('ms', 'host', 'MiB'):
            a, b, c = [[r[metric] for r in rows if r['case'] == case and r['side'] == s] for s in 'ABC']
            delta = [y - x if metric == 'MiB' else 100 * (y / x - 1) for x, y in zip(a, b, strict=True)]
            print(case, metric, *map(span, (a, b, c, delta)), file=sys.stderr)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--smoke', action='store_true', help='one full-size round, no comparison')
    args = parser.parse_args()
    rows = []
    for row in measure({'A': args.baseline, 'B': args.candidate}, 1 if args.smoke else 12):
        print(json.dumps(row, allow_nan=False), flush=True)
        rows.append(row)
    if args.smoke:
        print('Smoke passed: six cases per engine.', file=sys.stderr)
    else:
        report(rows)
