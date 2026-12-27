"""Compare innerHTML reads in two release RV8 renderers and Chromium."""

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from statistics import median

from playwright.sync_api import sync_playwright

from compare import URL, rv8
from compare_overwrites import chromium, renderer_rss


SCRIPT = Path(__file__).with_name('inner_html.js').read_text(encoding='utf-8')
CASES = ('early', 'late', 'none', 'dense', 'mixed', 'script', 'style', 'unpaired', 'attrs', 'middle')
READS = 160


def sample(evaluate, pid, side, index, order, lengths):
    times = {}
    for case in CASES[index:] + CASES[:index]:
        before = renderer_rss(pid) if pid else None
        units, ms = json.loads(evaluate(f'{SCRIPT}({json.dumps(case)}, {READS})'))
        after = renderer_rss(pid) if pid else None
        if not 0 < ms < math.inf or units <= 0 or units != lengths.setdefault(case, units):
            raise ValueError(f'{case}: invalid output length or timing: {units}, {ms}')
        times[case] = ms * 1000 / READS
        print(json.dumps(dict(round=index, order=order, side=side, pid=pid, case=case,
                              units=units, us=times[case], rss_mib=[before, after])), flush=True)
    return times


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
    lengths = {}
    rows = {s: [] for s in 'ABC'}
    for i in range(1 if args.smoke else 10):
        order = 'BA' if i % 2 else 'AB'
        for side in order:
            with rv8(binaries[side]) as (pid, evaluate, _):
                rows[side].append(sample(evaluate, pid, side, i, order, lengths))

    with sync_playwright() as driver:
        for i in range(1 if args.smoke else 5):
            with chromium(driver, URL) as (renderer, evaluate, _, version):
                print('Chromium', version, file=sys.stderr)
                try:
                    pid = renderer()
                except ValueError:  # CDP did not identify a unique renderer.
                    pid = None
                rows['C'].append(sample(evaluate, pid, 'C', i, 'C', lengths))
                if pid and renderer() != pid:
                    raise RuntimeError('Chromium renderer changed')
    if args.smoke:
        print('Smoke passed: ten cases on all three engines.', file=sys.stderr)
        return

    print('case A_us B_us Chromium_us paired_B/A AB BA B_lower', file=sys.stderr)
    for case in CASES:
        a, b, c = [[r[case] for r in rows[s]] for s in 'ABC']
        ratios = [y / x for x, y in zip(a, b)]
        print(case, *map(median, (a, b, c, ratios, ratios[::2], ratios[1::2])),
              sum(r < 1 for r in ratios), file=sys.stderr)


if __name__ == '__main__':
    main()
