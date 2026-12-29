"""Compare composed event dispatch in two release RV8 builds and three reference engines."""

import argparse
import hashlib
import json
import math
import sys
from contextlib import redirect_stdout
from pathlib import Path
from statistics import median

from playwright.sync_api import sync_playwright

from compare import reference, rv8, tree_rss
from compare_overwrites import renderer_rss


SCRIPT = Path(__file__).with_name('event_path.js').read_text(encoding='utf-8')
SIDES = ('A', 'B', 'chromium', 'webkit', 'firefox')
CASES = [(depth, mode, reads) for depth in (64, 1024)
         for mode in ('light', 'open', 'closed') for reads in (0, 16)]


def sample(evaluate, index):
    rows = {}
    for depth, mode, reads in CASES[index:] + CASES[:index]:
        count = 256 if depth == 1024 else (512 if reads else 4096)
        case = f'{depth}/{mode}/{reads}'
        script = f'{SCRIPT}({depth}, {json.dumps(mode)}, {reads}, {count})'
        calls, checksum, ms = json.loads(evaluate(script))
        length = 5 if mode == 'closed' else depth + 5 + (mode == 'open')
        if calls != count or checksum != count * reads * length or not 0 < ms < math.inf:
            raise ValueError(f'{case}: invalid calls, checksum or page time: {calls}, {checksum}, {ms}')
        rows[case] = dict(calls=calls, checksum=checksum, ms=ms, us=ms * 1000 / count)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--smoke', action='store_true', help='one full round without comparison')
    args = parser.parse_args()
    binaries = {'A': args.baseline.resolve(), 'B': args.candidate.resolve()}
    hashes = {s: hashlib.sha256(path.read_bytes()).hexdigest() for s, path in binaries.items()}
    if hashes['A'] == hashes['B']:
        parser.error('choose different renderer builds')
    print(hashes, file=sys.stderr)
    rounds = []
    with sync_playwright() as driver:
        for i in range(1 if args.smoke else 6):
            order = SIDES[::-1] if i % 2 else SIDES
            results = {}
            for side in order:
                local = side in binaries
                engine = rv8(binaries[side]) if local else reference(getattr(driver, side))
                with redirect_stdout(sys.stderr), engine as (pid, evaluate, _):
                    before = renderer_rss(pid) if local else tree_rss(pid)[0] if pid else None
                    rows = sample(evaluate, i)
                    after = renderer_rss(pid) if local else tree_rss(pid)[0] if pid else None
                results[side] = rows
                print(json.dumps(dict(round=i, order=order, side=side, pid=pid, cases=rows,
                                      renderer_mib=[before, after] if local else None,
                                      browser_tree_mib=[before, after] if not local and pid else None)), flush=True)
            rounds.append(results)
    if args.smoke:
        print('Smoke passed: twelve cases on all five sides.', file=sys.stderr)
        return

    print('case A_us B_us chromium_us webkit_us firefox_us paired_B/A AB BA B_lower', file=sys.stderr)
    for case in rounds[0]['A']:
        times = [[r[s][case]['us'] for r in rounds] for s in SIDES]
        ratios = [b / a for a, b in zip(*times[:2])]
        print(case, *map(median, times), median(ratios), median(ratios[::2]), median(ratios[1::2]),
              sum(r < 1 for r in ratios), file=sys.stderr)


if __name__ == '__main__':
    main()
