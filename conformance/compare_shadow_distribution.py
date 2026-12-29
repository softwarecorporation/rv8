"""Compare manual and named shadow distribution in two RV8 release builds."""

import argparse
import hashlib
import json
import math
import os
import sys
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from compare import rv8


PAGE = Path(__file__).with_name('shadow_distribution.js').read_text(encoding='utf-8')
CASES = [('feed', 256), ('host', 1024), ('reassign', 1024), ('edit', 8192)]


def sample(evaluate, pair, check):
    times = {}
    shift = pair % len(CASES)
    modes = ('manual', 'named') if pair % 4 in (0, 3) else ('named', 'manual')
    for mode in modes:
        # Separate evaluations let slotchange run before each subsequent check.
        if evaluate(f'{PAGE}("{mode}")') != '11':
            raise ValueError(f'{mode}: incomplete setup')
        for step in range(11):
            if evaluate(f'step({step})') != str(step):
                raise ValueError(f'{mode}: failed step {step}')
        for case, count in CASES[shift:] + CASES[:shift]:
            for n in ((4,) if check else (count // 8, count)):
                values = json.loads(evaluate(f'batch("{case}",{n})'))
                keys = {'insert', 'remove'} if case == 'feed' else {case}
                if set(values) != keys or evaluate(f'verify("{case}")') != 'ok':
                    raise ValueError(f'{mode}: incomplete {case}')
            for key, ms in values.items():
                if type(ms) not in (int, float) or not math.isfinite(ms) or ms < 0 or (not check and not ms):
                    raise ValueError(f'{mode}.{key}: invalid time {ms}')
                times[f'{mode}.{key}'] = ms
        if evaluate('dispose()') != 'ok':
            raise ValueError(f'{mode}: cleanup failed')
    return times


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--check', action='store_true', help='two short pairs without timing output')
    args = parser.parse_args()
    paths = {'A': args.baseline.resolve(), 'B': args.candidate.resolve()}
    hashes = {side: hashlib.sha256(path.read_bytes()).hexdigest() for side, path in paths.items()}
    if hashes['A'] == hashes['B']:
        parser.error('choose different renderer builds')
    print(json.dumps(hashes), file=sys.stderr)
    pairs = []
    for i in range(2 if args.check else 12):
        pair = {}
        for side in ('AB', 'BA')[i % 2]:
            with TemporaryDirectory() as tmp:
                env = dict(os.environ, HOME=tmp, TMPDIR=tmp, XDG_CACHE_HOME=tmp)
                with rv8(paths[side], env=env) as (_, evaluate, _):
                    pair[side] = sample(evaluate, i, args.check)
            print(json.dumps(dict(pair=i + 1, side=side, ms=None if args.check else pair[side])), flush=True)
        pairs.append(pair)
    if args.check:
        return
    for key in pairs[0]['A']:
        a, b = zip(*[(p['A'][key], p['B'][key]) for p in pairs])
        ratios = [y / x for x, y in zip(a, b)]
        print(f'{key}: {median(a):.3f} -> {median(b):.3f} ms; paired B/A {median(ratios):.4f} '
              f'[{min(ratios):.4f}, {max(ratios):.4f}]', file=sys.stderr)


if __name__ == '__main__':
    main()
